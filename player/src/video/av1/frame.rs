//! The memory a picture is decoded in: the planes with pixels and the grids with what
//! is known about each cell. Several threads work in the same picture, each in
//! its own part, so the memory is behind pointers and is handed out as views.
use std::mem::ManuallyDrop;
use std::ptr::NonNull;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};

use super::cdf::Cdfs;
use super::lf::Cell;
use super::lr::LrUnit;
use super::mvpred::{MfMv, SavedMv};
use super::plane::{Pixel, PlaneMut, PlaneRef};
use super::types::{BLANK, GridMut, GridRef, Mi, MiMut, MiView, blocks_in};
use crate::video::budget::{self, Charge, Ledger};

/// Pictures are decoded in whole superblocks, and the largest is 128 pixels.
pub(super) const ALIGN: usize = 128;

pub(super) fn align(value: usize, to: usize) -> usize {
    value.div_ceil(to) * to
}

/// How many places each array has beyond those requested, so that the
/// first one can be at an even cache line. They are not counted in the memory.
const SPARE: usize = 64;

/// An array that several threads read and write through views. Everything in it is
/// always valid values; the promises of the views only concern who touches what.
///
/// The first place is at an even 64-byte cache line: otherwise every
/// other wide load and store in the planes is split between two cache lines.
pub(super) struct RawBuf<T> {
    ptr: NonNull<T>,
    len: usize,
    /// The array that the memory came from: start, length and what is reserved.
    whole: (NonNull<T>, usize, usize),
}

// SAFETY: the array owns its memory, and it is reached only through views whose creators
// promise that no one reads what someone else writes.
unsafe impl<T: Send + Sync> Send for RawBuf<T> {}
unsafe impl<T: Send + Sync> Sync for RawBuf<T> {}

impl<T> RawBuf<T> {
    /// `len` places in `vec`, which must have at least `SPARE` more.
    pub fn from_vec(vec: Vec<T>, len: usize) -> Self {
        assert!(vec.len() >= len + SPARE);
        let mut vec = ManuallyDrop::new(vec);
        let start = vec.as_mut_ptr();
        // If a cache line cannot be hit with whole places it is from the start.
        let skip = (0..SPARE).find(|&i| (start as usize + i * size_of::<T>()).is_multiple_of(64)).unwrap_or(0);
        // SAFETY: the pointer in a Vec is never null, and `skip` is below `SPARE`.
        unsafe {
            Self { ptr: NonNull::new_unchecked(start.add(skip)), len, whole: (NonNull::new_unchecked(start), vec.len(), vec.capacity()) }
        }
    }

    pub fn into_vec(self) -> Vec<T> {
        let this = ManuallyDrop::new(self);
        // SAFETY: the parts came from a Vec in `from_vec` and are handed out once.
        unsafe { this.whole() }
    }

    /// # Safety
    /// May be called only once, and the array must not be used afterwards.
    unsafe fn whole(&self) -> Vec<T> {
        // SAFETY: the parts came from a Vec in `from_vec`.
        unsafe { Vec::from_raw_parts(self.whole.0.as_ptr(), self.whole.1, self.whole.2) }
    }

    /// How many places are counted in the memory.
    fn counted(&self) -> usize {
        self.whole.2 - SPARE
    }

    pub fn len(&self) -> usize {
        self.len
    }

    pub fn ptr(&self) -> *mut T {
        self.ptr.as_ptr()
    }

    /// # Safety
    /// No one may write to the array while the slice lives.
    pub unsafe fn as_slice(&self) -> &[T] {
        // SAFETY: the array is `len` valid values; the caller promises the rest.
        unsafe { std::slice::from_raw_parts(self.ptr.as_ptr(), self.len) }
    }

    /// # Safety
    /// No one else may touch the array while the slice lives.
    #[allow(clippy::mut_from_ref)]
    pub unsafe fn as_mut_slice(&self) -> &mut [T] {
        // SAFETY: the array is `len` valid values; the caller promises the rest.
        unsafe { std::slice::from_raw_parts_mut(self.ptr.as_ptr(), self.len) }
    }
}

impl<T> Drop for RawBuf<T> {
    fn drop(&mut self) {
        // SAFETY: the array is not used again.
        drop(unsafe { self.whole() });
    }
}

/// Used memory for planes and grids, so that each picture does not need new:
/// new memory costs both zeros and page faults, and is never in the cache.
pub(super) struct Pool<T> {
    free: Mutex<Vec<Vec<T>>>,
    lent: Ledger,
}

/// More free arrays than this are not kept.
const POOL_KEEP: usize = 48;

impl<T: Copy + Default> Pool<T> {
    pub fn new(lent: Ledger) -> Arc<Self> {
        Arc::new(Self { free: Mutex::new(Vec::new()), lent })
    }

    /// An array with at least `len` places and `SPARE` more.
    fn take(&self, len: usize) -> RawBuf<T> {
        let mut free = self.free.lock().unwrap_or_else(|e| e.into_inner());
        // An array of a suitable size; much larger arrays are kept for larger pictures.
        // The one that came back last is most likely still in the cache.
        let found = free.iter().rposition(|v| v.len() >= len + SPARE && v.len() <= len + len / 2 + SPARE);
        let old = found.map(|at| free.remove(at));
        drop(free);
        RawBuf::from_vec(old.unwrap_or_else(|| vec![T::default(); len + SPARE]), len)
    }

    fn give(&self, vec: Vec<T>) {
        let mut free = self.free.lock().unwrap_or_else(|e| e.into_inner());
        if free.len() >= POOL_KEEP {
            // The oldest is usually from another picture size.
            free.remove(0);
        }
        free.push(vec);
    }

    /// Releases everything free, when the picture size changes.
    pub fn clear(&self) {
        self.free.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }

    /// Releases the oldest free ones until at most `most` bytes are left. Gives how
    /// many bytes are left.
    fn shrink(&self, most: usize) -> usize {
        let mut free = self.free.lock().unwrap_or_else(|e| e.into_inner());
        budget::shrink(&mut free, most, |vec| (vec.capacity() - SPARE) * size_of::<T>())
    }
}

/// A plane of pixels. What was in the memory before stays until
/// something is written: decoding writes every pixel that is later read.
pub(super) struct PlaneBuf<P: Pixel> {
    data: Option<RawBuf<P>>,
    pool: Option<Arc<Pool<P>>>,
    _charge: Option<Charge>,
    pub stride: usize,
    pub width: usize,
    pub height: usize,
}

impl<P: Pixel> PlaneBuf<P> {
    /// A plane of `width` times `height` pixels.
    pub fn new(pool: &Arc<Pool<P>>, width: usize, height: usize) -> Self {
        let data = (width * height > 0).then(|| pool.take(width * height));
        let charge = data.as_ref().map(|data| pool.lent.charge(data.counted() * size_of::<P>()));
        Self { data, pool: Some(pool.clone()), _charge: charge, stride: width, width, height }
    }

    pub fn empty() -> Self {
        Self { data: None, pool: None, _charge: None, stride: 0, width: 0, height: 0 }
    }

    /// # Safety
    /// No one may write to the pixels read through the view for as long as it lives.
    pub unsafe fn view(&self) -> PlaneRef<'_, P> {
        match &self.data {
            // SAFETY: the array has `stride * height` pixels.
            Some(data) => unsafe { PlaneRef::new(data.ptr(), self.stride, self.width, self.height) },
            None => PlaneRef::from_slice(&[], 0, 0, 0),
        }
    }

    /// # Safety
    /// No one else may read what is written through the view, or write what is
    /// read through it, for as long as it lives.
    pub unsafe fn view_mut(&self) -> PlaneMut<'_, P> {
        match &self.data {
            // SAFETY: the array has `stride * height` pixels.
            Some(data) => unsafe { PlaneMut::new(data.ptr(), self.stride, self.width, self.height) },
            None => PlaneMut::from_slice(&mut [], 0, 0, 0),
        }
    }

    /// # Safety
    /// No one may write to the plane while the slice lives.
    pub unsafe fn as_slice(&self) -> &[P] {
        match &self.data {
            // SAFETY: the caller's promise.
            Some(data) => unsafe { data.as_slice() },
            None => &[],
        }
    }
}

impl<P: Pixel> Drop for PlaneBuf<P> {
    fn drop(&mut self) {
        if let (Some(data), Some(pool)) = (self.data.take(), &self.pool) {
            pool.give(data.into_vec());
        }
    }
}

/// Three planes. Without color the last two are empty.
pub(super) struct Picture<P: Pixel> {
    pub planes: [PlaneBuf<P>; 3],
}

impl<P: Pixel> Picture<P> {
    /// `width` and `height` are the dimensions of the luma plane; the chroma planes become as much
    /// smaller as `sub` says, rounded up.
    pub fn new(pool: &Arc<Pool<P>>, width: usize, height: usize, sub: (u8, u8), mono: bool) -> Self {
        let chroma = |_| {
            if mono {
                PlaneBuf::empty()
            } else {
                PlaneBuf::new(pool, (width + usize::from(sub.0)) >> sub.0, (height + usize::from(sub.1)) >> sub.1)
            }
        };
        Self { planes: [PlaneBuf::new(pool, width, height), chroma(1), chroma(2)] }
    }

    /// # Safety
    /// Like `PlaneBuf::view`.
    pub unsafe fn views(&self) -> [PlaneRef<'_, P>; 3] {
        // SAFETY: the caller's promise.
        unsafe { [self.planes[0].view(), self.planes[1].view(), self.planes[2].view()] }
    }

    /// # Safety
    /// Like `PlaneBuf::view_mut`.
    pub unsafe fn views_mut(&self) -> [PlaneMut<'_, P>; 3] {
        // SAFETY: the caller's promise.
        unsafe { [self.planes[0].view_mut(), self.planes[1].view_mut(), self.planes[2].view_mut()] }
    }
}

/// A grid that several threads share.
pub(super) struct Grid<T: Copy + Default> {
    /// Missing only while the grid is being dropped.
    data: Option<RawBuf<T>>,
    home: Option<Arc<Pool<T>>>,
    pub stride: usize,
    pub rows: usize,
    pub cols: usize,
}

impl<T: Copy + Default> Drop for Grid<T> {
    fn drop(&mut self) {
        if let (Some(data), Some(home)) = (self.data.take(), &self.home) {
            home.give(data.into_vec());
        }
    }
}

impl<T: Copy + Default> Grid<T> {
    pub fn new(rows: usize, cols: usize, value: T) -> Self {
        Self { data: Some(RawBuf::from_vec(vec![value; rows * cols + SPARE], rows * cols)), home: None, stride: cols, rows, cols }
    }

    /// A grid from the pool. The cells have valid but old values: each one
    /// must be written before it is read.
    pub fn used(pool: &Arc<Pool<T>>, rows: usize, cols: usize) -> Self {
        Self { data: Some(pool.take(rows * cols)), home: Some(pool.clone()), stride: cols, rows, cols }
    }

    fn buf(&self) -> &RawBuf<T> {
        self.data.as_ref().expect("the grid exists until it is released")
    }

    /// # Safety
    /// No one may write to the cells read through the view for as long as it lives.
    pub unsafe fn view(&self) -> GridRef<'_, T> {
        if self.buf().len() == 0 {
            return GridRef::from_slice(&[], 0, 0, 0);
        }
        // SAFETY: the array has `rows * cols` cells.
        unsafe { GridRef::new(self.buf().ptr(), self.stride, self.rows, self.cols) }
    }

    /// # Safety
    /// No one else may read what is written through the view, or write what is
    /// read through it, for as long as it lives.
    pub unsafe fn view_mut(&self) -> GridMut<'_, T> {
        if self.buf().len() == 0 {
            return GridMut::from_slice(&mut [], 0, 0, 0);
        }
        // SAFETY: the array has `rows * cols` cells.
        unsafe { GridMut::new(self.buf().ptr(), self.stride, self.rows, self.cols) }
    }

    /// The whole grid row by row.
    ///
    /// # Safety
    /// No one else may touch the grid while the slice lives.
    #[allow(clippy::mut_from_ref)]
    pub unsafe fn as_mut_slice(&self) -> &mut [T] {
        // SAFETY: the caller's promise.
        unsafe { self.buf().as_mut_slice() }
    }
}

/// The picture's dimensions as decoding needs them.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Layout {
    /// FrameWidth and FrameHeight: what is decoded, before upscaling.
    pub frame_width: usize,
    pub frame_height: usize,
    /// UpscaledWidth.
    pub upscaled_width: usize,
    pub mi_rows: usize,
    pub mi_cols: usize,
    pub sub: (u8, u8),
    pub mono: bool,
    pub bit_depth: u8,
    /// The side of a superblock in 4x4 cells: 16 or 32.
    pub sb4: usize,
}

impl Layout {
    pub fn planes(&self) -> usize {
        if self.mono { 1 } else { 3 }
    }

    /// The dimensions of the grids: whole superblocks, so that blocks that stick out fit.
    pub fn grid_rows(&self) -> usize {
        align(self.mi_rows, ALIGN / 4)
    }

    pub fn grid_cols(&self) -> usize {
        align(self.mi_cols, ALIGN / 4)
    }

    /// The dimensions of the luma plane while the picture is decoded.
    pub fn work_size(&self) -> (usize, usize) {
        (self.grid_cols() * 4, self.grid_rows() * 4)
    }

    /// The dimensions of the luma plane in the finished picture.
    pub fn final_size(&self) -> (usize, usize) {
        (align(self.upscaled_width, ALIGN).max(self.grid_cols() * 4), self.grid_rows() * 4)
    }

    /// Bytes in a picture with those dimensions.
    pub fn picture_bytes(&self, (width, height): (usize, usize)) -> usize {
        let (sx, sy) = self.sub_of(1);
        let chroma = if self.mono { 0 } else { 2 * ((width + sx) >> sx) * ((height + sy) >> sy) };
        (width * height + chroma) * if self.bit_depth == 8 { 1 } else { 2 }
    }

    /// Bytes in the grids that come along while the picture is decoded: `Grids` and
    /// the motion field. The units for loop restoration are too few to count.
    pub fn grid_bytes(&self) -> usize {
        let cell = size_of::<Cell>();
        let cells = if self.mono { cell } else { cell + 2 * (cell >> (self.sub.0 + self.sub.1)) };
        self.grid_rows() * self.grid_cols() * (size_of::<Mi>() + size_of::<u32>() + cells) + self.mi_rows * self.mi_cols / 4 * size_of::<MfMv>()
    }

    /// Bytes in `Parsed`, which stays as long as the picture is a reference.
    pub fn parsed_bytes(&self) -> usize {
        size_of::<Cdfs>() + self.mi_rows * self.mi_cols * (4 + size_of::<SavedMv>()) / 4
    }

    pub fn sub_of(&self, plane: usize) -> (usize, usize) {
        if plane == 0 { (0, 0) } else { (usize::from(self.sub.0), usize::from(self.sub.1)) }
    }

    /// Number of superblock rows.
    pub fn sb_rows(&self) -> usize {
        self.mi_rows.div_ceil(self.sb4)
    }
}

/// The room for one `Mi`. There is room for one block per cell but most pictures have far fewer, and
/// memory that starts as zeros takes nothing until it is written. Zeros are a valid `Mi`.
type MiBytes = [u64; 2];

const _: () = assert!(size_of::<Mi>() == size_of::<MiBytes>());

/// What parsing writes about the picture's cells and the filters then read.
pub(super) struct Grids {
    mi_ids: Grid<u32>,
    mi_blocks: Grid<MiBytes>,
    /// What the deblocking filter reads per plane, in the plane's own 4x4 cells.
    pub lf_cells: [Grid<Cell>; 3],
    /// cdef_idx per 64x64 luma pixels.
    pub cdef_idx: Grid<i8>,
    /// The units for loop restoration per plane.
    pub lr_units: [Grid<LrUnit>; 3],
}

impl Grids {
    /// `lr` is the number of rows and columns of units per plane, zero where
    /// the plane is not filtered.
    ///
    /// `mi` and `lf_cells` come from the pool: parsing writes every cell in
    /// the picture before anyone reads it.
    pub fn new(pools: &Pools, layout: &Layout, lr: [(usize, usize); 3]) -> Self {
        let (rows, cols) = (layout.grid_rows(), layout.grid_cols());
        let cells = |plane: usize| {
            if plane >= layout.planes() {
                return Grid::new(0, 0, Cell::default());
            }
            let (sx, sy) = layout.sub_of(plane);
            Grid::used(&pools.cells, rows >> sy, cols >> sx)
        };
        let blocks = Grid::used(&pools.mi, 1, blocks_in(rows, cols));
        let first = blocks.buf().ptr().cast::<Mi>();
        // `RawBuf` starts at an even cache line, also where a `u64` needs less than a `Mi`.
        assert!(first.is_aligned());
        // SAFETY: the grid is still only ours, and `BLANK` is one of its places. The rest are valid but
        // old blocks.
        unsafe { first.add(BLANK as usize).write(Mi::default()) };
        let units = |plane: usize| Grid::new(lr[plane].0, lr[plane].1, LrUnit::default());
        Self {
            mi_ids: Grid::used(&pools.ids, rows, cols),
            mi_blocks: blocks,
            lf_cells: [cells(0), cells(1), cells(2)],
            cdef_idx: Grid::new(rows.div_ceil(16), cols.div_ceil(16), -1i8),
            lr_units: [units(0), units(1), units(2)],
        }
    }
}

impl Grids {
    /// # Safety
    /// No one may write to the cells read through the view for as long as it lives.
    pub unsafe fn mi(&self) -> MiView<'_> {
        let blocks = self.mi_blocks.buf();
        // SAFETY: the caller's promise. A block is written before its number.
        unsafe { MiView::new(self.mi_ids.view(), blocks.ptr().cast(), blocks.len()) }
    }

    /// # Safety
    /// No one else may read what is written through the view, or write what is
    /// read through it, for as long as it lives.
    pub unsafe fn mi_mut(&self) -> MiMut<'_> {
        let blocks = self.mi_blocks.buf();
        // SAFETY: the caller's promise.
        unsafe { MiMut::new(self.mi_ids.view_mut(), blocks.ptr().cast(), blocks.len()) }
    }
}

/// `rows_done` when the whole picture is finished.
pub(super) const ALL_ROWS: usize = usize::MAX;

/// What a fully parsed picture leaves behind for later pictures, besides
/// the pixels (save_cdfs, 7.19 and save_segment_ids in 7.20).
pub(super) struct Parsed {
    pub cdfs: Box<Cdfs>,
    /// SavedRefFrames and SavedMvs: `mi_rows >> 1` times `mi_cols >> 1`,
    /// or empty for a picture without motion vectors.
    pub saved_mvs: Arc<Grid<SavedMv>>,
    /// SavedSegmentIds: `mi_rows` times `mi_cols`. `None` is all zeros.
    pub segment_ids: Option<Arc<Vec<u8>>>,
}

/// A decoded picture, or one being decoded: it can be pointed to
/// as a reference from the moment it has begun.
pub(super) struct Decoded<P: Pixel> {
    pub layout: Layout,
    /// The finished picture (LrFrame).
    pub pic: Arc<Picture<P>>,
    /// How many luma rows from the top are finished and no longer change.
    pub rows_done: AtomicUsize,
    /// Set when all tiles are parsed.
    pub parsed: OnceLock<Parsed>,
    /// Something in the picture, or in one it builds on, could not be decoded.
    pub damaged: AtomicBool,
    /// The first thing that went wrong in the picture itself.
    pub why: OnceLock<&'static str>,
    /// `parsed` is counted from the start, so that the space is reserved when it is filled.
    _charge: Charge,
}

impl<P: Pixel> Decoded<P> {
    pub fn new(layout: Layout, pic: Arc<Picture<P>>, lent: &Ledger) -> Self {
        let charge = lent.charge(layout.parsed_bytes());
        Self { _charge: charge, layout, pic, rows_done: AtomicUsize::new(0), parsed: OnceLock::new(), damaged: AtomicBool::new(false), why: OnceLock::new() }
    }

    /// The picture is damaged, and this is how it happened.
    pub fn fail(&self, why: &'static str) {
        self.damaged.store(true, Ordering::Relaxed);
        let _ = self.why.set(why);
    }

    pub fn complete(&self) -> bool {
        self.rows_done.load(Ordering::Acquire) == ALL_ROWS
    }

    pub fn is_damaged(&self) -> bool {
        self.damaged.load(Ordering::Relaxed)
    }
}

/// A decoded picture with eight bits or more.
#[derive(Clone)]
pub(super) enum AnyDecoded {
    U8(Arc<Decoded<u8>>),
    U16(Arc<Decoded<u16>>),
}

impl AnyDecoded {
    pub fn complete(&self) -> bool {
        match self {
            AnyDecoded::U8(d) => d.complete(),
            AnyDecoded::U16(d) => d.complete(),
        }
    }

    pub fn is_damaged(&self) -> bool {
        match self {
            AnyDecoded::U8(d) => d.is_damaged(),
            AnyDecoded::U16(d) => d.is_damaged(),
        }
    }

    pub fn why(&self) -> Option<&'static str> {
        match self {
            AnyDecoded::U8(d) => d.why.get().copied(),
            AnyDecoded::U16(d) => d.why.get().copied(),
        }
    }

    pub fn layout(&self) -> &Layout {
        match self {
            AnyDecoded::U8(d) => &d.layout,
            AnyDecoded::U16(d) => &d.layout,
        }
    }
}

/// A picture to hand out.
#[derive(Clone)]
pub(super) enum AnyPicture {
    U8(Arc<Picture<u8>>),
    U16(Arc<Picture<u16>>),
}

/// The pools, one per type of pixel.
pub(super) struct Pools {
    pub u8: Arc<Pool<u8>>,
    pub u16: Arc<Pool<u16>>,
    /// For the grids.
    pub ids: Arc<Pool<u32>>,
    pub mi: Arc<Pool<MiBytes>>,
    pub cells: Arc<Pool<Cell>>,
    pub field: Arc<Pool<MfMv>>,
    pub saved: Arc<Pool<SavedMv>>,
    /// What the pictures and their grids take, in both types.
    pub lent: Ledger,
}

impl Pools {
    pub fn new(lent: Ledger) -> Self {
        Self {
            u8: Pool::new(lent.clone()),
            u16: Pool::new(lent.clone()),
            ids: Pool::new(lent.clone()),
            mi: Pool::new(lent.clone()),
            cells: Pool::new(lent.clone()),
            field: Pool::new(lent.clone()),
            saved: Pool::new(lent.clone()),
            lent,
        }
    }

    /// At most `most` bytes stay free.
    pub fn shrink(&self, most: usize) {
        let mut left = most;
        left -= self.ids.shrink(left);
        left -= self.mi.shrink(left);
        left -= self.cells.shrink(left);
        left -= self.field.shrink(left);
        left -= self.saved.shrink(left);
        left -= self.u8.shrink(left);
        self.u16.shrink(left);
    }

    pub fn clear(&self) {
        self.u8.clear();
        self.u16.clear();
        self.ids.clear();
        self.mi.clear();
        self.cells.clear();
        self.field.clear();
        self.saved.clear();
    }
}

/// The two types of pixels, so that the rest can be written once.
pub(super) trait Depth: Pixel {
    fn any(decoded: Arc<Decoded<Self>>) -> AnyDecoded;
    fn of(any: &AnyDecoded) -> Option<&Arc<Decoded<Self>>>;
    fn any_picture(picture: Arc<Picture<Self>>) -> AnyPicture;
    fn pool(pools: &Pools) -> &Arc<Pool<Self>>;
}

impl Depth for u8 {
    fn any(decoded: Arc<Decoded<Self>>) -> AnyDecoded {
        AnyDecoded::U8(decoded)
    }

    fn of(any: &AnyDecoded) -> Option<&Arc<Decoded<Self>>> {
        match any {
            AnyDecoded::U8(d) => Some(d),
            AnyDecoded::U16(_) => None,
        }
    }

    fn any_picture(picture: Arc<Picture<Self>>) -> AnyPicture {
        AnyPicture::U8(picture)
    }

    fn pool(pools: &Pools) -> &Arc<Pool<Self>> {
        &pools.u8
    }
}

impl Depth for u16 {
    fn any(decoded: Arc<Decoded<Self>>) -> AnyDecoded {
        AnyDecoded::U16(decoded)
    }

    fn of(any: &AnyDecoded) -> Option<&Arc<Decoded<Self>>> {
        match any {
            AnyDecoded::U8(_) => None,
            AnyDecoded::U16(d) => Some(d),
        }
    }

    fn any_picture(picture: Arc<Picture<Self>>) -> AnyPicture {
        AnyPicture::U16(picture)
    }

    fn pool(pools: &Pools) -> &Arc<Pool<Self>> {
        &pools.u16
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn minnet_bokförs_så_länge_det_är_utlånat() {
        let pools = Pools::new(Ledger::default());
        let small = PlaneBuf::new(&pools.u8, 64, 32);
        let large = PlaneBuf::new(&pools.u16, 64, 32);
        assert_eq!(pools.lent.bytes(), 3 * 64 * 32);
        drop(small);
        assert_eq!(pools.lent.bytes(), 2 * 64 * 32);
        drop(large);
        assert_eq!(pools.lent.bytes(), 0);
        pools.shrink(64 * 32);
        assert_eq!((pools.u8.free.lock().unwrap().len(), pools.u16.free.lock().unwrap().len()), (1, 0));
        pools.shrink(0);
        assert!(pools.u8.free.lock().unwrap().is_empty());
    }

    #[test]
    fn fälten_börjar_på_en_jämn_cacherad() {
        let pools = Pools::new(Ledger::default());
        for (rows, cols) in [(1, 1), (32, 32), (270, 480)] {
            let small = PlaneBuf::new(&pools.u8, 4 * cols, 4 * rows);
            let large = PlaneBuf::new(&pools.u16, 4 * cols, 4 * rows);
            let mi = Grid::used(&pools.mi, rows, cols);
            let cells = Grid::used(&pools.cells, rows, cols);
            let ptrs = [
                small.data.as_ref().unwrap().ptr() as usize,
                large.data.as_ref().unwrap().ptr() as usize,
                mi.buf().ptr() as usize,
                cells.buf().ptr() as usize,
            ];
            assert!(ptrs.iter().all(|ptr| ptr.is_multiple_of(64)), "{ptrs:?}");
        }
    }

    #[test]
    fn minnet_går_runt_i_förrådet() {
        let pool = Pool::<u8>::new(Ledger::default());
        let first = PlaneBuf::new(&pool, 64, 32);
        let ptr = first.data.as_ref().unwrap().ptr();
        drop(first);
        let second = PlaneBuf::new(&pool, 64, 32);
        assert_eq!(second.data.as_ref().unwrap().ptr(), ptr);
        // A much smaller plane does not take the large array.
        drop(second);
        let small = PlaneBuf::new(&pool, 8, 8);
        assert_ne!(small.data.as_ref().unwrap().ptr(), ptr);
    }

    #[test]
    fn måtten_rundas_till_hela_superblock() {
        let layout = Layout {
            frame_width: 226,
            frame_height: 130,
            upscaled_width: 300,
            mi_rows: 34,
            mi_cols: 58,
            sub: (1, 1),
            mono: false,
            bit_depth: 8,
            sb4: 16,
        };
        assert_eq!((layout.grid_rows(), layout.grid_cols()), (64, 64));
        assert_eq!(layout.work_size(), (256, 256));
        assert_eq!(layout.final_size(), (384, 256));
        assert_eq!(layout.sb_rows(), 3);
        let grids = Grids::new(&Pools::new(Ledger::default()), &layout, [(1, 2), (0, 0), (0, 0)]);
        assert_eq!((grids.lf_cells[1].rows, grids.lf_cells[1].cols), (32, 32));
        assert_eq!((grids.cdef_idx.rows, grids.cdef_idx.cols), (4, 4));
        let picture = Picture::<u16>::new(&Pool::new(Default::default()), 256, 256, (1, 0), false);
        assert_eq!((picture.planes[1].width, picture.planes[1].height), (128, 256));
    }
}
