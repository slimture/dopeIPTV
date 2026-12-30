//! The surface a picture is decoded to. Other threads may read the part that is
//! finished while the rest is still being written.
use std::marker::PhantomData;
use std::mem::ManuallyDrop;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};

use super::pixel::Pixel;
use crate::video::budget::{self, Charge, Ledger, Shelf};
use crate::video::{Memory, View};

/// A part of the surface memory with a finished beginning that everyone may read and a
/// remainder that only the writer touches. The boundary only moves forward.
struct Shared<T> {
    /// A pointer, so that no reference to everything at once needs to exist.
    pointer: *mut T,
    length: usize,
    frozen: AtomicUsize,
}

// SAFETY: the only thing shared between threads is the finished beginning, which
// is never written again. The rest is reached only through the one `Writer` that exists,
// and it lends it out with `&mut self`.
unsafe impl<T: Send> Send for Shared<T> {}
unsafe impl<T: Send + Sync> Sync for Shared<T> {}

impl<T> Shared<T> {
    fn pointer(&self) -> (*mut T, usize) {
        (self.pointer, self.length)
    }

    /// The finished part.
    fn frozen(&self) -> &[T] {
        let count = self.frozen.load(Ordering::Acquire);
        // SAFETY: the boundary is never greater than the length (see `publish`), and
        // what lies before it is never written again.
        unsafe { std::slice::from_raw_parts(self.pointer, count.min(self.length)) }
    }
}

/// The planes and the macroblocks in a single run. In pieces of 16 bytes, so that
/// the system hands out zeroed pages without them being written, and a run long enough
/// that it can give large pages.
type Block = Vec<u128>;

/// Lays out `length` values in the block, from `at` onwards.
fn part<T>(block: &mut Block, at: &mut usize, length: usize) -> Shared<T> {
    const { assert!(align_of::<T>() <= align_of::<u128>()) };
    let size = (length * size_of::<T>()).div_ceil(size_of::<u128>());
    assert!(*at + size <= block.len());
    // SAFETY: the part fits in the block, by the check above, and the parts do not overlap.
    let pointer = unsafe { block.as_mut_ptr().add(*at) }.cast();
    *at += size;
    Shared { pointer, length, frozen: AtomicUsize::new(0) }
}

/// What is stored about each macroblock in a finished picture: what the
/// deblocking filter and the direct prediction of later pictures need.
#[derive(Clone, Copy)]
pub struct MbInfo {
    /// Motion vector for each 4x4 block, row by row, per list.
    pub mv: [[[i16; 2]; 16]; 2],
    /// Reference index for each 8x8 block, -1 where the list is not used.
    pub ref_idx: [[i8; 4]; 2],
    /// Which picture the index points to, see `ref_key`.
    pub ref_key: [[u32; 4]; 2],
    /// 4x4 blocks that have coefficients, one bit per block row by row.
    pub nz: u16,
    pub flags: u8,
    /// QPY, or 0 for I_PCM.
    pub qp: i8,
    /// The number of the slice in the picture, from 1. Zero: never decoded.
    pub slice: u16,
}

pub const INTRA: u8 = 1;
/// The macroblock is a field in a picture with both fields and frames.
pub const FIELD: u8 = 2;
pub const T8X8: u8 = 4;
/// There was nothing to decode: the content is borrowed from another picture.
pub const CONCEALED: u8 = 8;

/// A single motion applies to the whole macroblock.
pub const WHOLE: u8 = 16;

pub const NO_REF: u32 = u32::MAX;

/// A picture or field as a reference: the number of the surface and the part, 0 for
/// the whole picture, 1 for the top field and 2 for the bottom.
pub fn ref_key(id: u32, part: u8) -> u32 {
    (id & 0x3fff_ffff) << 2 | u32::from(part)
}

impl Default for MbInfo {
    fn default() -> Self {
        Self { mv: [[[0; 2]; 16]; 2], ref_idx: [[-1; 4]; 2], ref_key: [[NO_REF; 4]; 2], nz: 0, flags: 0, qp: 0, slice: 0 }
    }
}

/// How the picture in a surface is coded, which decides how `MbInfo` is laid out.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Layout {
    /// A frame: the macroblocks row by row.
    Frame,
    /// Pairs of macroblocks that are frame or field individually. The position
    /// is still row by row, with the upper one of the pair on an even row.
    Mbaff,
    /// Two fields with interleaved rows: the macroblocks of the top field on
    /// even rows and those of the bottom on odd ones.
    Fields,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Geometry {
    /// Width and height in macroblocks, for the whole picture.
    pub mbw: usize,
    pub mbh: usize,
    /// chroma_format_idc: 0, 1, 2 or 3.
    pub chroma: u8,
    pub depth: u8,
}

impl Geometry {
    pub fn stride(&self, plane: usize) -> usize {
        if plane == 0 { self.mbw * 16 } else { self.mbw * self.chroma_width() }
    }

    /// Rows in a plane.
    pub fn rows(&self, plane: usize) -> usize {
        match (plane, self.chroma) {
            (0, _) | (_, 2 | 3) => self.mbh * 16,
            (_, 1) => self.mbh * 8,
            _ => 0,
        }
    }

    /// This many bytes are used by a surface.
    pub fn memory<P>(&self) -> usize {
        let samples: usize = (0..3).map(|i| self.stride(i) * self.rows(i)).sum();
        samples * size_of::<P>() + self.mbw * self.mbh * size_of::<MbInfo>()
    }

    /// Chroma rows per macroblock.
    pub fn chroma_height(&self) -> usize {
        if self.chroma >= 2 { 16 } else { 8 }
    }

    /// Chroma columns per macroblock.
    pub fn chroma_width(&self) -> usize {
        if self.chroma == 3 { 16 } else { 8 }
    }

    /// Chroma is sparser than luma and has its own ways of being coded. In 4:4:4
    /// Cb and Cr are coded exactly like luma.
    pub fn sparse(&self) -> bool {
        matches!(self.chroma, 1 | 2)
    }
}

#[derive(Debug, Clone, Copy)]
pub struct Progress {
    /// Luma rows that are finished, from the top.
    pub rows: usize,
    /// Macroblocks whose `MbInfo` is finished, from the start of the list.
    pub mbs: usize,
    pub done: bool,
    pub layout: Layout,
    /// Something in the picture was missing or could not be decoded.
    pub damaged: bool,
    /// The latest damage the picture carries, its own or inherited: the number
    /// of the picture where the damage arose.
    pub taint: Option<u64>,
    /// Which fields are decoded and not just filled in.
    pub fields: [bool; 2],
}

pub struct Surface<P: Pixel> {
    pub geometry: Geometry,
    planes: [Shared<P>; 3],
    info: Shared<MbInfo>,
    /// The memory that the parts above point into. Not touched until the surface is released.
    block: ManuallyDrop<Block>,
    progress: Mutex<Progress>,
    changed: Condvar,
    pool: Arc<Pool<P>>,
    _charge: Charge,
}

/// Memory blocks to use again, so that each picture need not request new ones.
pub struct Pool<P> {
    free: Mutex<Shelf<(Geometry, Block)>>,
    lent: Ledger,
    _samples: PhantomData<P>,
}

impl<P: Pixel> Pool<P> {
    pub fn new(lent: Ledger) -> Arc<Self> {
        Arc::new(Self { free: Mutex::default(), lent, _samples: PhantomData })
    }

    /// At most `most` bytes are kept free. Returns how many are left.
    pub fn shrink(&self, most: usize) -> usize {
        budget::shrink(&mut self.free.lock().unwrap_or_else(|e| e.into_inner()).free, most, |(g, _)| g.memory::<P>())
    }
}

/// Releases a block that is no longer needed, so that the system gets the memory back.
fn release(block: Option<(Geometry, Block)>) {
    if let Some((_, mut block)) = block {
        // SAFETY: the block is ours and is dropped here. Zeros are valid numbers.
        unsafe { budget::empty(block.as_mut_ptr().cast(), size_of_val(&block[..])) };
    }
}

impl<P: Pixel> Surface<P> {
    /// A new surface and the only one that may write to it.
    pub fn new(geometry: Geometry, pool: &Arc<Pool<P>>) -> Writer<P> {
        let (recycled, idle) = pool.free.lock().unwrap_or_else(|e| e.into_inner()).take(|(g, _)| *g == geometry);
        release(idle);
        let sizes = [0, 1, 2].map(|i| geometry.stride(i) * geometry.rows(i));
        let mbs = geometry.mbw * geometry.mbh;
        let fresh = recycled.is_none();
        let mut block = recycled.map_or_else(
            || {
                let units = |bytes: usize| bytes.div_ceil(size_of::<u128>());
                vec![0; sizes.iter().map(|n| units(n * size_of::<P>())).sum::<usize>() + units(mbs * size_of::<MbInfo>())]
            },
            |(_, block)| block,
        );
        let mut at = 0;
        let planes = sizes.map(|length| part::<P>(&mut block, &mut at, length));
        let info = part::<MbInfo>(&mut block, &mut at, mbs);
        if fresh {
            for i in 0..mbs {
                // SAFETY: the position exists in the block, and nobody else has it yet.
                unsafe { info.pointer.add(i).write(MbInfo::default()) };
            }
        }
        let progress =
            Progress { rows: 0, mbs: 0, done: false, layout: Layout::Frame, damaged: false, taint: None, fields: [false; 2] };
        let surface = Arc::new(Self {
            geometry,
            planes,
            info,
            block: ManuallyDrop::new(block),
            progress: Mutex::new(progress),
            changed: Condvar::new(),
            pool: pool.clone(),
            _charge: pool.lent.charge(geometry.memory::<P>()),
        });
        Writer { surface, frozen: [0; 3], info_frozen: 0, closed: false }
    }

    fn lock(&self) -> MutexGuard<'_, Progress> {
        self.progress.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn progress(&self) -> Progress {
        *self.lock()
    }

    /// Waits until luma row `row` is finished. The answer is the state at that time.
    pub fn wait_row(&self, row: usize) -> Progress {
        let mut progress = self.lock();
        while progress.rows <= row && !progress.done {
            progress = self.changed.wait(progress).unwrap_or_else(|e| e.into_inner());
        }
        *progress
    }

    /// Waits until macroblock number `index` in the list is finished.
    pub fn wait_mb(&self, index: usize) -> Progress {
        let mut progress = self.lock();
        while progress.mbs <= index && !progress.done {
            progress = self.changed.wait(progress).unwrap_or_else(|e| e.into_inner());
        }
        *progress
    }

    pub fn wait_done(&self) -> Progress {
        let mut progress = self.lock();
        while !progress.done {
            progress = self.changed.wait(progress).unwrap_or_else(|e| e.into_inner());
        }
        *progress
    }

    /// The finished part of a plane.
    pub fn plane(&self, index: usize) -> &[P] {
        self.planes[index].frozen()
    }

    /// Where a plane starts. Only what is finished may be read, see `wait_row`.
    pub fn start(&self, index: usize) -> *const P {
        self.planes[index].pointer.cast_const()
    }

    /// The macroblocks that are finished.
    pub fn info(&self) -> &[MbInfo] {
        self.info.frozen()
    }
}

impl<P: Pixel> Memory for Surface<P> {
    fn plane(&self, index: usize) -> View<'_> {
        let width = self.geometry.stride(index);
        View { samples: P::samples(self.planes[index].frozen()), stride: width, width, height: self.geometry.rows(index) }
    }
}

impl<P: Pixel> Drop for Surface<P> {
    fn drop(&mut self) {
        // SAFETY: the surface is being released, so nobody else reaches the parts, and the block
        // is only taken here.
        let block = unsafe { ManuallyDrop::take(&mut self.block) };
        // Whatever does not fit is released once the lock is.
        let left = self.pool.free.lock().unwrap_or_else(|e| e.into_inner()).give((self.geometry, block));
        release(left);
    }
}

/// What can be written to right now, and where in memory it starts.
pub struct Live<'a, T> {
    pub start: usize,
    pub data: &'a mut [T],
}

/// The right to write to a surface. There is only one per surface.
pub struct Writer<P: Pixel> {
    surface: Arc<Surface<P>>,
    frozen: [usize; 3],
    info_frozen: usize,
    closed: bool,
}

impl<P: Pixel> Writer<P> {
    pub fn surface(&self) -> &Arc<Surface<P>> {
        &self.surface
    }

    /// Everything that is not frozen: the three planes and the macroblocks.
    pub fn live(&mut self) -> ([Live<'_, P>; 3], Live<'_, MbInfo>) {
        let part = |shared: &Shared<P>, start: usize| {
            let (pointer, length) = shared.pointer();
            // SAFETY: only this writer reaches what lies after
            // the boundary, and `&mut self` makes the borrow exclusive. The readers stay
            // before the boundary, which does not move while the borrow lives.
            let data = unsafe { std::slice::from_raw_parts_mut(pointer.add(start), length - start) };
            Live { start, data }
        };
        let s = &self.surface;
        let planes = [part(&s.planes[0], self.frozen[0]), part(&s.planes[1], self.frozen[1]), part(&s.planes[2], self.frozen[2])];
        let (pointer, length) = s.info.pointer();
        // SAFETY: as above.
        let info = unsafe { std::slice::from_raw_parts_mut(pointer.add(self.info_frozen), length - self.info_frozen) };
        (planes, Live { start: self.info_frozen, data: info })
    }

    /// The whole surface to read, also what is not frozen.
    #[cfg(test)]
    pub fn all(&self) -> ([&[P]; 3], &[MbInfo]) {
        let part = |shared: &Shared<P>| {
            let (pointer, length) = shared.pointer();
            // SAFETY: as long as this borrow lives `live` cannot be
            // called, and nobody else writes.
            unsafe { std::slice::from_raw_parts(pointer.cast_const(), length) }
        };
        let s = &self.surface;
        let (pointer, length) = s.info.pointer();
        // SAFETY: as above.
        let info = unsafe { std::slice::from_raw_parts(pointer.cast_const(), length) };
        ([part(&s.planes[0]), part(&s.planes[1]), part(&s.planes[2])], info)
    }

    /// How the picture is coded. Set before anything is handed out.
    pub fn set_layout(&mut self, layout: Layout) {
        self.surface.lock().layout = layout;
    }

    /// Hands out the first `rows` luma rows and the first `mbs`
    /// macroblocks: they are not written any more.
    pub fn publish(&mut self, rows: usize, mbs: usize) {
        let g = self.surface.geometry;
        let rows = rows.min(g.rows(0));
        let chroma_rows = match g.chroma {
            1 => rows / 2,
            2 | 3 => rows,
            _ => 0,
        };
        let mbs = mbs.min(g.mbw * g.mbh);
        for (plane, rows) in [rows, chroma_rows, chroma_rows].into_iter().enumerate() {
            self.frozen[plane] = self.frozen[plane].max(rows * g.stride(plane));
            // Never backwards, and never past the end: what is being frozen
            // this thread has finished writing.
            self.surface.planes[plane].frozen.store(self.frozen[plane], Ordering::Release);
        }
        self.info_frozen = self.info_frozen.max(mbs);
        self.surface.info.frozen.store(self.info_frozen, Ordering::Release);
        let mut progress = self.surface.lock();
        progress.rows = progress.rows.max(rows);
        progress.mbs = progress.mbs.max(mbs);
        drop(progress);
        self.surface.changed.notify_all();
    }

    /// Marks the picture as damaged, or as carrying an older damage.
    pub fn taint(&mut self, damaged: bool, origin: Option<u64>) {
        let mut progress = self.surface.lock();
        progress.damaged |= damaged;
        progress.taint = progress.taint.max(origin);
    }

    pub fn set_field(&mut self, bottom: bool) {
        self.surface.lock().fields[usize::from(bottom)] = true;
    }

    /// The picture is done: everything is handed out.
    pub fn finish(mut self) {
        self.close();
    }

    fn close(&mut self) {
        let g = self.surface.geometry;
        self.publish(g.rows(0), g.mbw * g.mbh);
        self.surface.lock().done = true;
        self.surface.changed.notify_all();
        self.closed = true;
    }
}

impl<P: Pixel> Drop for Writer<P> {
    fn drop(&mut self) {
        // Whoever waits for the picture must not be left hanging if decoding
        // was interrupted, but the picture is then not to be trusted.
        if !self.closed {
            let mut progress = self.surface.lock();
            progress.damaged = true;
            progress.taint = Some(u64::MAX);
            drop(progress);
            self.close();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SMALL: Geometry = Geometry { mbw: 2, mbh: 2, chroma: 1, depth: 8 };

    #[test]
    fn det_frysta_gar_att_lasa_medan_resten_skrivs() {
        let pool = Pool::<u8>::new(Ledger::default());
        let mut writer = Surface::new(SMALL, &pool);
        let surface = writer.surface().clone();
        assert_eq!((surface.plane(0).len(), surface.info().len()), (0, 0));
        {
            let (planes, info) = writer.live();
            planes[0].data[..32 * 16].fill(7);
            planes[1].data[..16 * 8].fill(9);
            info.data[0].qp = 30;
        }
        writer.publish(16, 2);
        assert_eq!(surface.plane(0).len(), 32 * 16);
        assert_eq!(surface.plane(1).len(), 16 * 8);
        assert!(surface.plane(0).iter().all(|&p| p == 7));
        assert_eq!(surface.info().len(), 2);
        // The remainder starts where the frozen part ends.
        let reader = std::thread::spawn(move || {
            let progress = surface.wait_row(31);
            // The row is done. That the whole picture is done is said shortly after, and `wait_done` waits for that.
            (progress.rows > 31, surface.plane(0)[32 * 16 + 5], surface.info()[3].qp)
        });
        {
            let (planes, info) = writer.live();
            assert_eq!((planes[0].start, info.start), (32 * 16, 2));
            planes[0].data[5] = 99;
            info.data[1].qp = 11;
            assert_eq!(writer.all().0[0][32 * 16 + 5], 99);
        }
        writer.finish();
        assert_eq!(reader.join().unwrap(), (true, 99, 11));
    }

    #[test]
    fn en_tappad_skrivare_slapper_dem_som_vantar() {
        let pool = Pool::<u16>::new(Ledger::default());
        let writer = Surface::new(SMALL, &pool);
        let surface = writer.surface().clone();
        let reader = std::thread::spawn(move || surface.wait_done());
        drop(writer);
        let progress = reader.join().unwrap();
        assert!(progress.done && progress.damaged && progress.taint.is_some());
        // The memory comes back when the last owner releases the surface.
        assert_eq!(pool.free.lock().unwrap().free.len(), 1);
        let again = Surface::new(SMALL, &pool);
        assert_eq!(pool.free.lock().unwrap().free.len(), 0);
        assert!(!again.surface().progress().done);
    }
}
