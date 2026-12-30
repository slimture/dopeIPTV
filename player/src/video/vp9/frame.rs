//! Decoded pictures and the memory they are in.
//!
//! A picture is shared between threads: some write to it, while others read
//! the rows that are finished for later pictures. That is why the pixels are behind
//! raw pointers. Who may touch what is governed by `Progress` here and by
//! the order of the rows in `work.rs`.
use crate::demux::ColourInfo;
use crate::video::budget::{self, Charge, Ledger, Shelf};
use crate::video::{Colour, Kind, Memory, Picture, Pixels, Sampling, VideoFormat};
use std::alloc::{Layout, alloc_zeroed, dealloc, handle_alloc_error};
use std::io::Write;
use std::mem::ManuallyDrop;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, Weak};

use super::header::ColourSpace;

pub use crate::video::{Samples, View as Plane};

/// A pixel: one byte for eight bits, otherwise two.
pub trait Pixel: Copy + Default + Send + Sync + 'static {
    const BYTES: usize;
    fn from_i32(value: i32) -> Self;
    fn to_i32(self) -> i32;
    /// Adds the same number to all pixels in the row, stopping at 0 and `max`.
    fn lift(row: &mut [Self], by: i32, max: i32);
    /// `to.len()` pixels below each other. They are gathered in a register and written at
    /// once: otherwise whoever reads them together has to wait for them.
    ///
    /// # Safety
    /// The pixels must be readable.
    unsafe fn column(from: *const Self, stride: usize, to: &mut [Self]);
}

macro_rules! column {
    ($each:literal) => {
        #[inline(always)]
        unsafe fn column(from: *const Self, stride: usize, to: &mut [Self]) {
            for (part, to) in to.chunks_mut($each).enumerate() {
                let mut all = 0;
                for i in 0..to.len() {
                    // SAFETY: promised by the caller.
                    let one = u64::from(unsafe { *from.add((part * $each + i) * stride) });
                    all |= one << (Self::BITS as usize * i);
                }
                for (i, to) in to.iter_mut().enumerate() {
                    *to = (all >> (Self::BITS as usize * i)) as Self;
                }
            }
        }
    };
}

impl Pixel for u8 {
    const BYTES: usize = 1;
    #[inline(always)]
    fn from_i32(value: i32) -> Self {
        value as u8
    }
    #[inline(always)]
    fn to_i32(self) -> i32 {
        i32::from(self)
    }
    #[inline(always)]
    fn lift(row: &mut [Self], by: i32, _: i32) {
        // One of them is zero.
        let (up, down) = (by.clamp(0, 255) as u8, by.saturating_neg().clamp(0, 255) as u8);
        row.iter_mut().for_each(|p| *p = p.saturating_add(up).saturating_sub(down));
    }
    column!(8);
}

impl Pixel for u16 {
    const BYTES: usize = 2;
    #[inline(always)]
    fn from_i32(value: i32) -> Self {
        value as u16
    }
    #[inline(always)]
    fn to_i32(self) -> i32 {
        i32::from(self)
    }
    #[inline(always)]
    fn lift(row: &mut [Self], by: i32, max: i32) {
        // The pixels have at most twelve bits, so the sum fits.
        let (by, max) = (by.clamp(-max, max) as i16, max as i16);
        row.iter_mut().for_each(|p| *p = (*p as i16).wrapping_add(by).clamp(0, max) as u16);
    }
    column!(4);
}

/// The picture's shape.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Format {
    pub width: usize,
    pub height: usize,
    /// Bits per pixel.
    pub depth: u8,
    /// Log2 of how much the chroma planes are reduced: 1, 1 is 4:2:0.
    pub sx: u8,
    pub sy: u8,
}

impl Format {
    pub fn plane(&self, index: usize) -> (usize, usize) {
        if index == 0 {
            (self.width, self.height)
        } else {
            (self.width.div_ceil(1 << self.sx), self.height.div_ceil(1 << self.sy))
        }
    }

    pub fn bytes(&self) -> usize {
        if self.depth > 8 { 2 } else { 1 }
    }

    /// Width and height in memory for a plane: whole squares, with what reading and
    /// the deblocking filter need beside them.
    fn room(&self, index: usize) -> (usize, usize, usize) {
        let (sx, sy) = if index == 0 { (0, 0) } else { (self.sx, self.sy) };
        let blocks = self.height.div_ceil(BLOCK);
        let stride = (self.width.next_multiple_of(BLOCK) >> sx).next_multiple_of(BLOCK) + PAD;
        let rows = (blocks * BLOCK) >> sy;
        (stride, rows, stride * (rows + blocks) * self.bytes() + 2 * PAD)
    }

    /// This many bytes a picture takes in memory.
    pub fn memory(&self) -> usize {
        (0..3).map(|i| self.room(i).2).sum()
    }

    /// Can a picture of that shape be used as a reference? (8.5.2.3)
    pub fn can_use(&self, reference: &Self) -> bool {
        2 * self.width >= reference.width
            && 2 * self.height >= reference.height
            && self.width <= 16 * reference.width
            && self.height <= 16 * reference.height
    }
}

/// The 64x64 squares that the picture covers.
const BLOCK: usize = 64;

/// SIMD reads may go this far past a row.
const PAD: usize = 64;

struct Store {
    data: *mut u8,
    layout: Layout,
    /// In pixels, like the rest.
    stride: usize,
    /// The height of the memory: whole squares.
    rows: usize,
    width: usize,
    height: usize,
}

impl Store {
    fn new(format: &Format, index: usize) -> Self {
        let (width, height) = format.plane(index);
        let (stride, rows, bytes) = format.room(index);
        let layout = Layout::from_size_align(bytes, 64).expect("the size of the picture");
        // SAFETY: the size is not zero.
        let data = unsafe { alloc_zeroed(layout) };
        if data.is_null() {
            handle_alloc_error(layout);
        }
        Self { data, layout, stride, rows, width, height }
    }
}

impl Drop for Store {
    fn drop(&mut self) {
        // SAFETY: the same pointer and layout as at the allocation, and nobody uses it any longer.
        unsafe {
            budget::empty(self.data, self.layout.size());
            dealloc(self.data, self.layout);
        }
    }
}

struct Block {
    format: Format,
    planes: [Store; 3],
}

// SAFETY: the memory is owned by one at a time, and the pointers go with the owner.
unsafe impl Send for Block {}

/// Picture memory to use again. A picture returns its own when the
/// last one holding it lets go.
#[derive(Default)]
pub struct Recycler {
    spare: Mutex<Shelf<Block>>,
}

impl Recycler {
    /// A picture to decode into. The pixels in it are anything.
    pub fn frame(self: &Arc<Self>, format: Format, lent: &Ledger) -> FrameBuf {
        let (memory, idle) = self.spare.lock().unwrap_or_else(|e| e.into_inner()).take(|memory| memory.format == format);
        drop(idle);
        let memory = memory.unwrap_or_else(|| Block { format, planes: [0, 1, 2].map(|i| Store::new(&format, i)) });
        FrameBuf {
            format,
            memory: ManuallyDrop::new(memory),
            home: Arc::downgrade(self),
            _charge: lent.charge(format.memory()),
            rows: Progress::default(),
            damaged: AtomicBool::new(false),
        }
    }

    /// At most `most` bytes stay free.
    pub fn shrink(&self, most: usize) {
        budget::shrink(&mut self.spare.lock().unwrap_or_else(|e| e.into_inner()).free, most, |memory| memory.format.memory());
    }
}

/// How far something has come. Other threads can wait for it.
#[derive(Default)]
pub struct Progress {
    at: AtomicUsize,
    waiting: AtomicU32,
    lock: Mutex<()>,
    wake: Condvar,
}

impl Progress {
    pub fn get(&self) -> usize {
        self.at.load(Ordering::Acquire)
    }

    pub fn reach(&self, at: usize) {
        self.at.fetch_max(at, Ordering::SeqCst);
        if self.waiting.load(Ordering::SeqCst) > 0 {
            drop(self.lock.lock());
            self.wake.notify_all();
        }
    }

    #[inline(always)]
    pub fn wait(&self, at: usize) {
        if self.get() < at {
            self.wait_slow(at);
        }
    }

    #[cold]
    fn wait_slow(&self, at: usize) {
        // Usually it is almost done.
        for _ in 0..200 {
            std::hint::spin_loop();
            if self.get() >= at {
                return;
            }
        }
        let mut guard = self.lock.lock().unwrap_or_else(|e| e.into_inner());
        self.waiting.fetch_add(1, Ordering::SeqCst);
        while self.at.load(Ordering::SeqCst) < at {
            guard = self.wake.wait(guard).unwrap_or_else(|e| e.into_inner());
        }
        self.waiting.fetch_sub(1, Ordering::SeqCst);
    }
}

pub struct FrameBuf {
    pub format: Format,
    memory: ManuallyDrop<Block>,
    home: Weak<Recycler>,
    _charge: Charge,
    /// This many luma rows are finished, counted from the top.
    rows: Progress,
    damaged: AtomicBool,
}

// SAFETY: see the introduction of the module.
unsafe impl Send for FrameBuf {}
unsafe impl Sync for FrameBuf {}

impl Drop for FrameBuf {
    fn drop(&mut self) {
        // SAFETY: the memory is taken only here, and no one uses the picture afterwards.
        let memory = unsafe { ManuallyDrop::take(&mut self.memory) };
        if let Some(home) = self.home.upgrade() {
            // Whatever does not fit is released once the lock is.
            let left = home.spare.lock().unwrap_or_else(|e| e.into_inner()).give(memory);
            drop(left);
        }
    }
}

/// A plane as raw pointers.
#[derive(Clone, Copy)]
pub struct Raw<P> {
    pub data: *mut P,
    pub stride: usize,
    /// The height of the memory: whole squares.
    pub rows: usize,
    /// The picture's size.
    pub width: usize,
    pub height: usize,
}

impl FrameBuf {
    pub fn raw<P: Pixel>(&self, index: usize) -> Raw<P> {
        assert_eq!(P::BYTES, self.format.bytes());
        let store = &self.memory.planes[index];
        Raw {
            data: store.data.cast(),
            stride: store.stride,
            rows: store.rows,
            width: store.width,
            height: store.height,
        }
    }

    /// The rows down to `rows` do not change anymore.
    pub fn publish(&self, rows: usize) {
        self.rows.reach(rows);
    }

    /// The picture is finished.
    pub fn finish(&self) {
        self.rows.reach(usize::MAX);
    }

    pub fn finished(&self) -> bool {
        self.rows.get() == usize::MAX
    }

    /// Waits for the rows above `rows`.
    #[inline(always)]
    pub fn wait(&self, rows: usize) {
        self.rows.wait(rows);
    }

    pub fn set_damaged(&self) {
        self.damaged.store(true, Ordering::Relaxed);
    }

    pub fn damaged(&self) -> bool {
        self.damaged.load(Ordering::Relaxed)
    }
}

impl Memory for FrameBuf {
    fn plane(&self, index: usize) -> Plane<'_> {
        self.wait(usize::MAX);
        let store = &self.memory.planes[index];
        let count = (store.height - 1) * store.stride + store.width;
        // SAFETY: the picture is finished, so no one writes to it.
        let samples = unsafe {
            if self.format.bytes() == 1 {
                Samples::U8(std::slice::from_raw_parts(store.data, count))
            } else {
                Samples::U16(std::slice::from_raw_parts(store.data.cast(), count))
            }
        };
        Plane { samples, stride: store.stride, width: store.width, height: store.height }
    }
}

/// A picture to show. It can be shown several times.
#[derive(Clone)]
pub struct Frame {
    pub(crate) buf: Arc<FrameBuf>,
    /// In 90 kHz, from the packet that showed the picture.
    pub pts: Option<u64>,
    /// A key frame: it is possible to start here.
    pub key: bool,
    /// Something was wrong in it, or in a picture it refers to.
    pub damaged: bool,
    /// The size the picture is meant to be shown at.
    pub render: (u32, u32),
    pub colour: ColourSpace,
    /// The full range is used, not just 16 to 235.
    pub full_range: bool,
    /// What the file says about the colors, from `Decoder::described`.
    pub described: Option<ColourInfo>,
}

/// What the picture says about how it is to be shown, without the pixels.
pub struct Look {
    pub format: Format,
    pub render: (u32, u32),
    pub colour: ColourSpace,
    pub full_range: bool,
    pub described: Option<ColourInfo>,
}

impl Look {
    /// Everything known about the colors. VP9 itself gives only matrix and
    /// range; PQ, HLG and luminances are in the file.
    fn colour_info(&self) -> ColourInfo {
        let mut info = self.described.unwrap_or_default();
        if self.colour.matrix() != 2 {
            info.matrix = self.colour.matrix();
        }
        info.full_range = Some(self.full_range);
        info
    }

    /// The picture for the player. The frame rate is unknown.
    pub fn picture(&self, pixels: Pixels, pts: Option<u64>, key: bool, damaged: bool) -> Picture {
        let format = self.format;
        let (width, height) = (format.width, format.height);
        let render = (self.render.0 as usize, self.render.1 as usize);
        let aspect = if render == (width, height) || render.0 == 0 || render.1 == 0 { (0, 0) } else { self.render };
        let sampling = match (format.sx, format.sy) {
            (0, 0) => Sampling::C444,
            (1, 0) => Sampling::C422,
            _ => Sampling::C420,
        };
        let depth = (format.depth, format.depth);
        Picture {
            format: VideoFormat { width, height, aspect, rate: (0, 1), progressive: true, sampling, depth, colour: Colour::new(self.colour_info(), 0) },
            kind: if key { Kind::I } else { Kind::P },
            pixels,
            pts,
            progressive: true,
            top_first: false,
            repeat_first: false,
            damaged,
            dolby: None,
        }
    }
}

impl Frame {
    fn look(&self) -> Look {
        Look { format: self.format(), render: self.render, colour: self.colour, full_range: self.full_range, described: self.described }
    }

    pub fn picture(&self) -> Picture {
        self.look().picture(Pixels::Memory { owner: self.buf.clone(), at: (0, 0) }, self.pts, self.key, self.damaged)
    }

    /// Everything known about the colors.
    pub fn colour_info(&self) -> ColourInfo {
        self.look().colour_info()
    }

    pub fn format(&self) -> Format {
        self.buf.format
    }

    /// Plane 0 is luma, 1 is Cb and 2 is Cr.
    pub fn plane(&self, index: usize) -> Plane<'_> {
        self.buf.plane(index)
    }

    /// Row by row, plane by plane, with two bytes per pixel (low byte
    /// first) when it has more than eight bits.
    pub fn write(&self, out: &mut impl Write) -> std::io::Result<()> {
        let mut line = Vec::new();
        for index in 0..3 {
            let plane = self.plane(index);
            for y in 0..plane.height {
                let row = y * plane.stride..y * plane.stride + plane.width;
                match plane.samples {
                    Samples::U8(samples) => out.write_all(&samples[row])?,
                    Samples::U16(samples) => {
                        line.clear();
                        line.extend(samples[row].iter().flat_map(|s| s.to_le_bytes()));
                        out.write_all(&line)?;
                    }
                }
            }
        }
        Ok(())
    }
}
