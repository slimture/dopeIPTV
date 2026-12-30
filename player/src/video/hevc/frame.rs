//! Decoded pictures and the memory they are in.
//!
//! A picture being decoded is shared between threads: the thread that decodes writes, and
//! threads that decode later pictures read the rows that are finished. That is why
//! the pixels are behind raw pointers. The order is kept by `Progress`: nobody
//! reads a row before it is handed out, and nobody writes to it afterwards.
use std::alloc::{Layout, alloc_zeroed, dealloc, handle_alloc_error};
use std::io::Write;
use std::mem::ManuallyDrop;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, Weak};

use super::picture::{Colour, Kind, Shown, Trust};
use super::sei::PicTiming;
use crate::demux::{ColourInfo, Mastering};
use crate::video::budget::{self, Charge, Ledger, Shelf};
use crate::video::{self as shared, Memory as Owner, Pixels, Sampling};

pub use crate::video::{Samples, View as Plane};

/// The numbers that the interpolation computes in (8.5.3.3.3).
pub trait Wide: Copy + Default {
    fn from_tap(tap: i8) -> Self;
    /// self + tap * sample
    fn mul_add(self, tap: Self, sample: Self) -> Self;
    /// self >> shift, which fits in 16 bits.
    fn narrow(self, shift: u32) -> i16;
}

impl Wide for i16 {
    #[inline(always)]
    fn from_tap(tap: i8) -> Self {
        i16::from(tap)
    }
    #[inline(always)]
    fn mul_add(self, tap: Self, sample: Self) -> Self {
        self.wrapping_add(tap.wrapping_mul(sample))
    }
    #[inline(always)]
    fn narrow(self, shift: u32) -> i16 {
        self >> shift
    }
}

impl Wide for i32 {
    #[inline(always)]
    fn from_tap(tap: i8) -> Self {
        i32::from(tap)
    }
    #[inline(always)]
    fn mul_add(self, tap: Self, sample: Self) -> Self {
        self + tap * sample
    }
    #[inline(always)]
    fn narrow(self, shift: u32) -> i16 {
        (self >> shift) as i16
    }
}

/// A pixel: one byte up to eight bits, otherwise two.
pub trait Pixel: Copy + Default + PartialEq + Send + Sync + 'static {
    const BYTES: usize;
    /// The sum of eight pixels times the filter's coefficients fits in 16
    /// bits when the pixels have eight.
    type Sum: Wide;
    /// The value must already be within the bit depth.
    fn from_i32(value: i32) -> Self;
    fn to_i32(self) -> i32;
    fn to_sum(self) -> Self::Sum;
    /// The pixels as bytes, when they are.
    fn bytes(from: &[Self]) -> Option<&[u8]>;
    fn bytes_mut(from: &mut [Self]) -> Option<&mut [u8]>;
}

impl Pixel for u8 {
    const BYTES: usize = 1;
    type Sum = i16;
    #[inline(always)]
    fn from_i32(value: i32) -> Self {
        value as u8
    }
    #[inline(always)]
    fn to_i32(self) -> i32 {
        i32::from(self)
    }
    #[inline(always)]
    fn to_sum(self) -> i16 {
        i16::from(self)
    }
    #[inline(always)]
    fn bytes(from: &[Self]) -> Option<&[u8]> {
        Some(from)
    }
    #[inline(always)]
    fn bytes_mut(from: &mut [Self]) -> Option<&mut [u8]> {
        Some(from)
    }
}

impl Pixel for u16 {
    const BYTES: usize = 2;
    type Sum = i32;
    #[inline(always)]
    fn from_i32(value: i32) -> Self {
        value as u16
    }
    #[inline(always)]
    fn to_i32(self) -> i32 {
        i32::from(self)
    }
    #[inline(always)]
    fn to_sum(self) -> i32 {
        i32::from(self)
    }
    #[inline(always)]
    fn bytes(_: &[Self]) -> Option<&[u8]> {
        None
    }
    #[inline(always)]
    fn bytes_mut(_: &mut [Self]) -> Option<&mut [u8]> {
        None
    }
}

/// The motion in a 16x16 square, saved for later pictures (8.5.3.2.9).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(super) struct ColMv {
    pub mv: [[i16; 2]; 2],
    /// The picture order count of the picture that each list pointed to.
    pub poc: [i32; 2],
    /// Bits 0 and 1: the list is used. Bits 2 and 3: it pointed to a long-term reference.
    pub flags: u8,
}

/// The shape of the picture: what must match for a picture to be possible to build on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Format {
    /// Coded size in luma pixels, before cropping.
    pub width: usize,
    pub height: usize,
    /// chroma_format_idc: 0 is black and white, 1 is 4:2:0, 2 is 4:2:2 and 3 is 4:4:4.
    pub chroma: u8,
    pub depth_luma: u8,
    pub depth_chroma: u8,
}

impl Format {
    /// Log2 of how much the color planes are reduced, horizontally and vertically.
    pub fn shift(&self) -> (usize, usize) {
        match self.chroma {
            1 => (1, 1),
            2 => (1, 0),
            _ => (0, 0),
        }
    }

    /// Bytes per pixel in memory.
    pub fn bytes(&self) -> usize {
        if self.depth_luma > 8 || self.depth_chroma > 8 { 2 } else { 1 }
    }

    /// The size of plane `index`.
    pub fn plane(&self, index: usize) -> (usize, usize) {
        let (sx, sy) = self.shift();
        match (index, self.chroma) {
            (0, _) => (self.width, self.height),
            (_, 0) => (0, 0),
            _ => (self.width >> sx, self.height >> sy),
        }
    }

    /// This many bytes are used by a picture in memory, with the motion.
    pub fn memory(&self) -> usize {
        let planes: usize = [0, 1, 2].map(|i| self.plane(i)).iter().map(|(w, h)| w.next_multiple_of(32) * h * self.bytes()).sum();
        planes + self.width.div_ceil(16) * self.height.div_ceil(16) * size_of::<ColMv>()
    }
}

struct Store {
    data: *mut u8,
    /// In pixels.
    stride: usize,
    width: usize,
    height: usize,
}

/// The planes in a single run, long enough that the system can give large pages.
struct Block {
    data: *mut u8,
    layout: Layout,
}

impl Block {
    fn new(sizes: [usize; 3]) -> (Self, [*mut u8; 3]) {
        let sizes = sizes.map(|size| size.next_multiple_of(64));
        let layout = Layout::from_size_align(sizes.iter().sum::<usize>().max(64), 64).expect("the size of the picture");
        // SAFETY: the size is not zero.
        let data = unsafe { alloc_zeroed(layout) };
        if data.is_null() {
            handle_alloc_error(layout);
        }
        // SAFETY: the planes fit one after another.
        let planes = [0, sizes[0], sizes[0] + sizes[1]].map(|at| unsafe { data.add(at) });
        (Self { data, layout }, planes)
    }
}

impl Drop for Block {
    fn drop(&mut self) {
        // SAFETY: the same pointer and layout as at the allocation, and nobody uses it any longer.
        unsafe {
            budget::empty(self.data, self.layout.size());
            dealloc(self.data, self.layout);
        }
    }
}

/// How far a picture has got, for those that build on it.
struct Progress {
    rows: AtomicUsize,
    lock: Mutex<()>,
    wake: Condvar,
}

/// The memory under a picture: the pixels and the motion.
struct Memory {
    format: Format,
    planes: [Store; 3],
    _block: Block,
    col: Box<[std::cell::UnsafeCell<ColMv>]>,
}

// SAFETY: the memory is owned by one at a time, and the pointers go with the owner.
unsafe impl Send for Memory {}

impl Memory {
    fn new(format: Format) -> Self {
        let bytes = format.bytes();
        let size = |i| format.plane(i);
        let (block, data) = Block::new([0, 1, 2].map(|i| size(i).0.next_multiple_of(32) * size(i).1 * bytes));
        let planes = [0, 1, 2].map(|i| Store { data: data[i], stride: size(i).0.next_multiple_of(32), width: size(i).0, height: size(i).1 });
        let col = (0..format.width.div_ceil(16) * format.height.div_ceil(16)).map(|_| Default::default()).collect();
        Self { format, planes, _block: block, col }
    }
}

/// The picture memories that can be used again. A picture gives back its
/// memory when the last holder lets go of it.
#[derive(Default)]
pub(super) struct Recycler {
    spare: Mutex<Shelf<Memory>>,
}

impl Recycler {
    /// A picture to decode into. The pixels in it are arbitrary.
    pub fn frame(self: &Arc<Self>, format: Format, lent: &Ledger) -> FrameBuf {
        // After a change of format the old memories are of no use.
        let (memory, idle) = self.spare.lock().unwrap_or_else(|e| e.into_inner()).take(|memory| memory.format == format);
        drop(idle);
        FrameBuf::with(memory.unwrap_or_else(|| Memory::new(format)), Arc::downgrade(self), lent)
    }

    /// At most `most` bytes are kept free.
    pub fn shrink(&self, most: usize) {
        budget::shrink(&mut self.spare.lock().unwrap_or_else(|e| e.into_inner()).free, most, |memory| memory.format.memory());
    }
}

pub(super) struct FrameBuf {
    pub format: Format,
    memory: ManuallyDrop<Memory>,
    home: Weak<Recycler>,
    _charge: Charge,
    /// Number of 16x16 squares across.
    pub col_width: usize,
    progress: Progress,
    /// The decoder found errors in the picture, or had to fill in parts of it.
    damaged: AtomicBool,
    /// The picture builds on something damaged.
    inherited: AtomicBool,
}

// SAFETY: see the introduction of the module. Everything shared is either immutable,
// atomic, or protected by the order in `Progress`.
unsafe impl Send for FrameBuf {}
unsafe impl Sync for FrameBuf {}

impl Drop for FrameBuf {
    fn drop(&mut self) {
        // SAFETY: the memory is only taken here, and nobody uses the picture afterwards.
        let memory = unsafe { ManuallyDrop::take(&mut self.memory) };
        if let Some(home) = self.home.upgrade() {
            // Whatever does not fit is released once the lock is.
            let left = home.spare.lock().unwrap_or_else(|e| e.into_inner()).give(memory);
            drop(left);
        }
    }
}

impl Owner for FrameBuf {
    fn plane(&self, index: usize) -> Plane<'_> {
        self.view(index)
    }
}

impl FrameBuf {
    fn with(memory: Memory, home: Weak<Recycler>, lent: &Ledger) -> Self {
        let format = memory.format;
        let progress = Progress { rows: AtomicUsize::new(0), lock: Mutex::new(()), wake: Condvar::new() };
        let col_width = format.width.div_ceil(16);
        Self { format, memory: ManuallyDrop::new(memory), home, _charge: lent.charge(format.memory()), col_width, progress, damaged: AtomicBool::new(false), inherited: AtomicBool::new(false) }
    }

    /// A gray picture without motion, to build on when the right one is missing (8.3.3.2).
    pub fn grey(format: Format, lent: &Ledger) -> Self {
        let frame = Self::with(Memory::new(format), Weak::new(), lent);
        for (index, store) in frame.memory.planes.iter().enumerate() {
            let depth = if index == 0 { format.depth_luma } else { format.depth_chroma };
            let value = 1u16 << (depth - 1);
            let count = store.stride * store.height;
            // SAFETY: nobody else has the picture yet, and the memory holds `count` pixels.
            unsafe {
                if format.bytes() == 1 {
                    std::slice::from_raw_parts_mut(store.data, count).fill(value as u8);
                } else {
                    std::slice::from_raw_parts_mut(store.data.cast::<u16>(), count).fill(value);
                }
            }
        }
        frame.damaged.store(true, Ordering::Relaxed);
        frame.finish();
        frame
    }

    /// A plane to write in.
    ///
    /// # Safety
    /// Only the thread that decodes the picture may hold writable planes, and it must
    /// not touch rows that are already handed out with `publish`.
    pub unsafe fn plane_mut<P: Pixel>(&self, index: usize) -> PlaneMut<'_, P> {
        assert_eq!(P::BYTES, self.format.bytes());
        let store = &self.memory.planes[index];
        let shift = if index == 0 { 0 } else { self.format.shift().1 };
        PlaneMut { data: store.data.cast(), stride: store.stride, width: store.width, height: store.height, published: &self.progress.rows, shift }
    }

    /// A plane to read. The reader first waits for the rows with `wait`.
    pub fn plane<P: Pixel>(&self, index: usize) -> PlaneRef<'_, P> {
        assert_eq!(P::BYTES, self.format.bytes());
        let store = &self.memory.planes[index];
        let shift = if index == 0 { 0 } else { self.format.shift().1 };
        PlaneRef { data: store.data.cast(), stride: store.stride, width: store.width, height: store.height, published: &self.progress.rows, shift }
    }

    /// This many luma rows are finished, counted from the top.
    pub fn publish(&self, rows: usize) {
        if rows > self.progress.rows.load(Ordering::Relaxed) {
            self.progress.rows.store(rows, Ordering::Release);
            drop(self.progress.lock.lock());
            self.progress.wake.notify_all();
        }
    }

    /// The picture is finished: all rows, and what is said about it.
    pub fn finish(&self) {
        self.publish(usize::MAX);
    }

    pub fn finished(&self) -> bool {
        self.progress.rows.load(Ordering::Acquire) == usize::MAX
    }

    /// Waits until the top `rows` luma rows are finished.
    #[inline]
    pub fn wait(&self, rows: usize) {
        if self.progress.rows.load(Ordering::Acquire) < rows {
            self.wait_slow(rows);
        }
    }

    #[cold]
    fn wait_slow(&self, rows: usize) {
        let mut guard = self.progress.lock.lock().unwrap_or_else(|e| e.into_inner());
        while self.progress.rows.load(Ordering::Acquire) < rows {
            guard = self.progress.wake.wait(guard).unwrap_or_else(|e| e.into_inner());
        }
    }

    pub fn set_damaged(&self) {
        self.damaged.store(true, Ordering::Relaxed);
    }

    pub fn inherit(&self) {
        self.inherited.store(true, Ordering::Relaxed);
    }

    pub fn damaged(&self) -> bool {
        self.torn() || self.inherited.load(Ordering::Relaxed)
    }

    /// Something is missing in the picture itself, and not just in those it builds on.
    pub fn torn(&self) -> bool {
        self.damaged.load(Ordering::Relaxed)
    }

    /// A plane of a finished picture.
    pub fn view(&self, index: usize) -> Plane<'_> {
        assert!(self.finished());
        self.samples(index)
    }

    /// A plane where all rows are handed out, although the picture need not
    /// be finished otherwise.
    pub fn samples(&self, index: usize) -> Plane<'_> {
        let store = &self.memory.planes[index];
        let count = if store.height == 0 { 0 } else { (store.height - 1) * store.stride + store.width };
        // SAFETY: the rows are handed out, so nobody writes to them.
        let samples = unsafe {
            if self.format.bytes() == 1 {
                Samples::U8(std::slice::from_raw_parts(store.data, count))
            } else {
                Samples::U16(std::slice::from_raw_parts(store.data.cast(), count))
            }
        };
        Plane { samples, stride: store.stride, width: store.width, height: store.height }
    }

    /// Saves the motion for a 16x16 square. Only the decoding thread.
    pub fn set_col(&self, index: usize, value: ColMv) {
        // SAFETY: the square belongs to rows that are not handed out yet.
        unsafe { *self.memory.col[index].get() = value }
    }

    /// Reads the motion in a square, after the rows have been waited for.
    pub fn col(&self, index: usize) -> ColMv {
        let rows = ((index / self.col_width + 1) * 16).min(self.format.height);
        debug_assert!(self.progress.rows.load(Ordering::Acquire) >= rows, "the rows have not been published");
        // SAFETY: nobody writes to rows that are handed out.
        unsafe { *self.memory.col[index].get() }
    }
}

/// A plane in a picture being decoded.
pub(super) struct PlaneMut<'a, P> {
    data: *mut P,
    pub stride: usize,
    pub width: usize,
    pub height: usize,
    /// The luma rows of the picture that are handed out, and how many luma rows a row here
    /// corresponds to, as a shift.
    published: &'a AtomicUsize,
    shift: usize,
}

impl<P: Pixel> PlaneMut<'_, P> {
    /// The rows from `y` and `count` rows onwards, as one piece where each
    /// row is `stride` long except the last.
    #[inline(always)]
    pub fn rows_mut(&mut self, y: usize, count: usize) -> &mut [P] {
        assert!(count > 0 && y + count <= self.height);
        debug_assert!(self.published.load(Ordering::Relaxed) <= y << self.shift, "the rows have already been published");
        // SAFETY: within the plane, and `&mut self` prevents two pieces at the same time.
        unsafe { std::slice::from_raw_parts_mut(self.data.add(y * self.stride), (count - 1) * self.stride + self.width) }
    }

    #[inline(always)]
    pub fn rows(&self, y: usize, count: usize) -> &[P] {
        assert!(count > 0 && y + count <= self.height);
        // SAFETY: within the plane.
        unsafe { std::slice::from_raw_parts(self.data.add(y * self.stride), (count - 1) * self.stride + self.width) }
    }

    #[inline(always)]
    pub fn row(&self, y: usize) -> &[P] {
        self.rows(y, 1)
    }

    #[inline(always)]
    pub fn get(&self, x: usize, y: usize) -> P {
        assert!(x < self.width && y < self.height);
        // SAFETY: within the plane.
        unsafe { *self.data.add(y * self.stride + x) }
    }
}

/// A plane in a picture that others build on.
#[derive(Clone, Copy)]
pub(super) struct PlaneRef<'a, P> {
    data: *const P,
    pub stride: usize,
    pub width: usize,
    pub height: usize,
    /// The luma rows of the picture that are handed out, and how many luma rows a row here
    /// corresponds to, as a shift.
    published: &'a AtomicUsize,
    shift: usize,
}

impl<'a, P: Pixel> PlaneRef<'a, P> {
    #[inline(always)]
    pub fn rows(&self, y: usize, count: usize) -> &'a [P] {
        assert!(count > 0 && y + count <= self.height);
        debug_assert!(self.published.load(Ordering::Acquire) >= (y + count) << self.shift, "the rows have not been published");
        // SAFETY: within the plane, and the rows are handed out.
        unsafe { std::slice::from_raw_parts(self.data.add(y * self.stride), (count - 1) * self.stride + self.width) }
    }

    #[inline(always)]
    pub fn row(&self, y: usize) -> &'a [P] {
        self.rows(y, 1)
    }
}

/// A finished picture. The planes can be larger than what is to be shown, see `crop`.
#[derive(Clone)]
pub struct Frame {
    buf: Arc<FrameBuf>,
    /// In 90 kHz.
    pub pts: Option<u64>,
    pub poc: i32,
    pub kind: Kind,
    /// IRAP picture or recovery point: it is possible to start here.
    pub key: bool,
    /// How safe the picture is according to the stream: what has been lost.
    pub trust: Trust,
    /// The decoder found errors in the picture or in one it builds on, or
    /// the picture's checksum did not match.
    pub damaged: bool,
    /// The error is the picture's own, and not just inherited.
    pub torn: bool,
    /// What is to be shown: x, y, width and height in luma pixels.
    pub crop: (usize, usize, usize, usize),
    pub colour: Colour,
    pub pic_timing: Option<PicTiming>,
    /// Pictures per second as a fraction, if the stream says so.
    pub rate: Option<(u32, u32)>,
    /// The shape of the pixels as a fraction, if the stream says so.
    pub aspect: Option<(u32, u32)>,
    /// The stream says that the source is interlaced: the fields are stored
    /// separately, or two by two in each picture.
    pub interlaced: bool,
}

pub(in crate::video) struct FrameInfo {
    pub pts: Option<u64>,
    pub poc: i32,
    pub kind: Kind,
    pub key: bool,
    pub trust: Trust,
    pub crop: (usize, usize, usize, usize),
    pub colour: Colour,
    pub pic_timing: Option<PicTiming>,
    pub rate: Option<(u32, u32)>,
    pub aspect: Option<(u32, u32)>,
    pub interlaced: bool,
}

impl FrameInfo {
    pub fn new(shown: &Shown) -> Self {
        let sps = &shown.sps;
        let (x, y, w, h) = sps.visible();
        let aspect = sps.vui.as_ref().filter(|vui| vui.aspect_ratio_info_present && vui.sar.0 != 0 && vui.sar.1 != 0);
        Self {
            pts: shown.pts,
            poc: shown.poc,
            kind: shown.kind,
            key: shown.key,
            trust: shown.trust,
            crop: (x as usize, y as usize, w as usize, h as usize),
            colour: shown.colour.clone(),
            pic_timing: shown.pic_timing,
            rate: sps.frame_rate(),
            aspect: aspect.map(|vui| (u32::from(vui.sar.0), u32::from(vui.sar.1))),
            interlaced: sps.vui.as_ref().is_some_and(|vui| vui.field_seq) || (sps.ptl.interlaced_source && !sps.ptl.progressive_source),
        }
    }

    /// Is the picture a lone field, and if so the top one? That is the case when
    /// the stream stores the fields separately (table D.2).
    pub fn field(&self) -> Option<bool> {
        match self.pic_timing?.pic_struct {
            1 | 9 | 11 => Some(true),
            2 | 10 | 12 => Some(false),
            _ => None,
        }
    }

    /// Pictures per second as a fraction. If the stream says nothing it is 25 pictures,
    /// or 50 fields.
    pub fn pace(&self) -> (u32, u32) {
        self.rate.unwrap_or(if self.field().is_some() { (50, 1) } else { (25, 1) })
    }

    /// What the stream says about the colors.
    pub fn colour_info(&self) -> ColourInfo {
        let colour = &self.colour;
        let silent = (colour.primaries, colour.matrix, colour.full_range) == (2, 2, false);
        ColourInfo {
            primaries: colour.primaries,
            transfer: colour.transfer(),
            matrix: colour.matrix,
            full_range: (!silent).then_some(colour.full_range),
            mastering: colour.mastering_display.map(|m| {
                let [green, blue, red] = m.primaries;
                Mastering { primaries: [red, green, blue], white: m.white_point, brightest: m.max_luminance, darkest: m.min_luminance }
            }),
            light: colour.content_light.map(|l| (l.max_content_light_level, l.max_pic_average_light_level)),
        }
    }

    /// The picture as the player uses it. `pixels` is told where in the coded
    /// picture the visible part begins.
    pub fn picture(&self, format: Format, pixels: impl FnOnce((usize, usize)) -> Pixels, damaged: bool, file: Option<ColourInfo>) -> shared::Picture {
        let (x, y, width, height) = self.crop;
        let aspect = self.aspect.filter(|sar| sar.0 > 0 && sar.1 > 0).map_or((0, 0), |sar| {
            let (a, b) = (width as u64 * u64::from(sar.0), height as u64 * u64::from(sar.1));
            let common = gcd(a, b).max(1);
            ((a / common) as u32, (b / common) as u32)
        });
        let sampling = match format.chroma {
            0 => Sampling::Mono,
            1 => Sampling::C420,
            2 => Sampling::C422,
            _ => Sampling::C444,
        };
        let place = self.colour.chroma_loc.map_or(0, |loc| loc.0);
        let colour = shared::Colour::new(self.colour_info().or(file), place);
        let told = self.colour.dolby.as_ref();
        let colour = shared::Colour { vision: told.map(|t| t.vision), ..colour };
        let dolby = told.and_then(|t| t.dolby.clone()).filter(|_| sampling != Sampling::Mono);
        let structure = self.pic_timing.map(|timing| timing.pic_struct);
        shared::Picture {
            format: shared::VideoFormat {
                width,
                height,
                aspect,
                rate: self.pace(),
                progressive: !self.interlaced,
                sampling,
                depth: (format.depth_luma, format.depth_chroma),
                colour: dolby.as_ref().map_or(colour, |d| d.colour(colour)),
            },
            kind: match self.kind {
                Kind::I => shared::Kind::I,
                Kind::P => shared::Kind::P,
                Kind::B => shared::Kind::B,
            },
            pixels: pixels((x, y)),
            pts: self.pts,
            // Two fields in the same picture, the top one first if nothing else is said.
            progressive: !matches!(structure, Some(3..=6)),
            top_first: !matches!(structure, Some(4 | 6)),
            repeat_first: matches!(structure, Some(5 | 6)),
            damaged,
            dolby,
        }
    }
}

fn gcd(a: u64, b: u64) -> u64 {
    if b == 0 { a } else { gcd(b, a % b) }
}

impl Frame {
    /// The picture must be finished.
    pub(super) fn new(buf: Arc<FrameBuf>, info: FrameInfo) -> Self {
        debug_assert!(buf.finished());
        let (damaged, torn) = (buf.damaged(), buf.torn());
        Self {
            buf,
            pts: info.pts,
            poc: info.poc,
            kind: info.kind,
            key: info.key,
            trust: info.trust,
            damaged,
            torn,
            crop: info.crop,
            colour: info.colour,
            pic_timing: info.pic_timing,
            rate: info.rate,
            aspect: info.aspect,
            interlaced: info.interlaced,
        }
    }

    fn info(&self) -> FrameInfo {
        FrameInfo {
            pts: self.pts,
            poc: self.poc,
            kind: self.kind,
            key: self.key,
            trust: self.trust,
            crop: self.crop,
            colour: self.colour.clone(),
            pic_timing: self.pic_timing,
            rate: self.rate,
            aspect: self.aspect,
            interlaced: self.interlaced,
        }
    }

    /// Is the picture a lone field, and if so the top one? That is the case when
    /// the stream stores the fields separately (table D.2).
    pub fn field(&self) -> Option<bool> {
        self.info().field()
    }

    /// Pictures per second as a fraction. If the stream says nothing it is 25 pictures,
    /// or 50 fields.
    pub fn pace(&self) -> (u32, u32) {
        self.info().pace()
    }

    /// What the stream says about the colors.
    pub fn colour_info(&self) -> ColourInfo {
        self.info().colour_info()
    }

    /// The picture as the player uses it: only the visible part, in the same
    /// memory. A lone field becomes a picture of half the height.
    pub fn picture(&self) -> shared::Picture {
        self.described(None)
    }

    /// The same, with what the file says about the colors when the stream says nothing.
    pub fn described(&self, file: Option<ColourInfo>) -> shared::Picture {
        let owner = self.buf.clone();
        self.info().picture(self.buf.format, |at| Pixels::Memory { owner, at }, self.damaged, file)
    }

    pub fn format(&self) -> Format {
        self.buf.format
    }

    /// Plane 0 is luma, 1 is Cb and 2 is Cr. Black and white pictures have empty color planes.
    pub fn plane(&self, index: usize) -> Plane<'_> {
        self.buf.view(index)
    }

    pub(super) fn buf(&self) -> &FrameBuf {
        &self.buf
    }

    /// Writes the picture row by row, plane by plane, with two bytes per pixel
    /// (low byte first) when it has more than eight bits. `crop` chooses between
    /// what is to be shown and the whole coded picture.
    pub fn write(&self, out: &mut impl Write, crop: bool) -> std::io::Result<()> {
        let format = self.buf.format;
        let (sx, sy) = format.shift();
        let mut line = Vec::new();
        for index in 0..3 {
            let plane = self.plane(index);
            if plane.height == 0 {
                continue;
            }
            let (x, y, w, h) = match (crop, index) {
                (false, _) => (0, 0, plane.width, plane.height),
                (true, 0) => self.crop,
                (true, _) => {
                    let (x, y, w, h) = self.crop;
                    (x >> sx, y >> sy, (x + w).div_ceil(1 << sx) - (x >> sx), (y + h).div_ceil(1 << sy) - (y >> sy))
                }
            };
            for row in y..y + h {
                let at = row * plane.stride + x;
                match plane.samples {
                    Samples::U8(samples) => out.write_all(&samples[at..at + w])?,
                    Samples::U16(samples) => {
                        line.clear();
                        line.extend(samples[at..at + w].iter().flat_map(|s| s.to_le_bytes()));
                        out.write_all(&line)?;
                    }
                }
            }
        }
        Ok(())
    }
}
