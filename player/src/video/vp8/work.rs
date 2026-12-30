//! The work on a picture, divided for threads. The parsing is a single part,
//! but several pictures are parsed while the previous ones are computed. The pixels are computed in
//! rows of macroblocks, strictly in order and the oldest picture first, so that a row
//! only waits for rows that were handed out before it.
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};

use super::filter;
use super::header::Header;
use super::parse::{Macroblock, Parser, Row};
use super::recon::{Around, Lines, Recon};
use crate::video::budget::Charge;
use crate::video::vp9::frame::{Format, FrameBuf, Progress, Raw};
use crate::video::vp9::pool::Work;
use crate::video::vp9::simd::{self, Engine, Kind, Portable, Simd};

/// The segment for each macroblock, which the next picture can inherit.
#[derive(Clone, Default)]
pub struct Map {
    segments: Vec<u8>,
    tainted: bool,
}

impl Map {
    fn empty(blocks: usize) -> Self {
        Self { segments: vec![0; blocks], tainted: false }
    }
}

pub type Slot = Arc<OnceLock<Map>>;

pub struct Picture {
    header: Header,
    data: Vec<u8>,
    frame: Arc<FrameBuf>,
    /// The previous picture, golden and altref.
    refs: [Option<Arc<FrameBuf>>; 3],
    simd: Simd,
    before: Slot,
    pub after: Slot,
    damaged: AtomicBool,
    /// References that were used, one bit each.
    used: AtomicU8,
    rows: Vec<Mutex<Option<Row>>>,
    parsed: AtomicUsize,
    lines: Lines,
    recon: Vec<Progress>,
    filtered: Vec<Progress>,
    rows_left: AtomicUsize,
    /// The parsed data, as long as the picture exists.
    pub charge: Option<Charge>,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

/// This often, in macroblocks, a row tells how far it has come.
const STRIDE: usize = 4;

/// Rows larger than this are not kept: the whole reserve is then at most 64 MB.
const SPARE: usize = 256 << 10;

impl Picture {
    /// The most bytes the parsed data of a picture takes, with `data` bytes in the stream. A
    /// block is 32 bytes here and at least one bit there: the sign of its only coefficient.
    pub fn parsed(format: &Format, data: usize) -> usize {
        let blocks = format.width.div_ceil(16) * format.height.div_ceil(16);
        blocks * (size_of::<Macroblock>() + 1) + (blocks * 25 * 32).min(data.saturating_mul(256)) + data
    }

    /// `damaged` when something before the picture is missing.
    pub fn new(header: Header, data: Vec<u8>, frame: Arc<FrameBuf>, refs: [Option<Arc<FrameBuf>>; 3], before: Slot, simd: Simd, damaged: bool) -> Self {
        let (columns, rows) = header.blocks();
        // The map stays until it is replaced, or until the next key frame.
        let after = match (header.segmentation.update_map, header.key) {
            (false, false) => before.clone(),
            (false, true) => Arc::new(OnceLock::from(Map::empty(columns * rows))),
            _ => Slot::default(),
        };
        Self {
            damaged: AtomicBool::new(damaged || header.short),
            header,
            data,
            frame,
            refs,
            simd,
            before,
            after,
            used: AtomicU8::new(0),
            rows: (0..rows).map(|_| Mutex::default()).collect(),
            parsed: AtomicUsize::new(0),
            lines: Lines::new(columns, rows),
            recon: (0..rows).map(|_| Progress::default()).collect(),
            filtered: (0..rows).map(|_| Progress::default()).collect(),
            rows_left: AtomicUsize::new(rows),
            charge: None,
        }
    }

    /// Is the map from an earlier picture needed?
    fn inherits(&self) -> bool {
        let s = &self.header.segmentation;
        s.enabled && !s.update_map && !self.header.key
    }

    fn damage(&self) {
        self.damaged.store(true, Ordering::Relaxed);
    }

    fn deliver(&self, row: usize, content: Row, row_done: &dyn Fn()) {
        *lock(&self.rows[row]) = Some(content);
        self.parsed.store(row + 1, Ordering::Release);
        row_done();
    }

    /// Tells how the map of segments turned out.
    fn parse_all(&self, spare: &Mutex<Vec<Row>>, row_done: &dyn Fn()) -> Map {
        let h = &self.header;
        let (columns, rows) = h.blocks();
        let kept = self.before.get().filter(|map| self.inherits() && map.segments.len() == columns * rows);
        let mut map = kept.cloned().unwrap_or_else(|| Map::empty(columns * rows));
        if map.tainted {
            self.damage();
        }
        let mut parser = Parser::new(h, &self.data);
        for (row, segments) in map.segments.chunks_exact_mut(columns).enumerate() {
            let recycled = lock(spare).pop().unwrap_or_default();
            let content = parser.row(row, segments, recycled);
            // Before the row, so that no one manages to finish without knowing.
            if parser.overrun() {
                self.damage();
            }
            let used = content.blocks.iter().filter(|mb| mb.reference > 0).fold(0, |used, mb| used | 1 << (mb.reference - 1));
            self.used.fetch_or(used, Ordering::Relaxed);
            self.deliver(row, content, row_done);
        }
        map.tainted = parser.overrun();
        map
    }

    /// # Safety
    /// Each row is computed once, and the processor supports `E`.
    #[inline(always)]
    unsafe fn row_with<E: Engine<u8>>(&self, row: usize, around: &mut Around, spare: &Mutex<Vec<Row>>) {
        let h = &self.header;
        let (columns, rows) = h.blocks();
        let planes = whole(&self.frame, columns, rows);
        let refs = [0, 1, 2].map(|i| self.refs[i].as_deref().filter(|buf| buf.format == self.frame.format).map(|buf| (buf, whole(buf, columns, rows))));
        let recon = Recon { header: h, planes, refs, lines: &self.lines };
        let content = lock(&self.rows[row]).take().unwrap_or_default();
        let mut coefs = content.coefs.iter();
        for (column, mb) in content.blocks.iter().enumerate() {
            if row > 0 {
                self.recon[row - 1].wait((column + 2).min(columns));
            }
            // SAFETY: the row above has come past, and the block to
            // the left was just done.
            if !unsafe { recon.macroblock::<E>(row, column, mb, &mut coefs, around) } {
                self.frame.set_damaged();
            }
            if column % STRIDE == STRIDE - 1 {
                self.recon[row].reach(column + 1);
            }
        }
        self.recon[row].reach(columns);
        for (column, mb) in content.blocks.iter().enumerate() {
            if row > 0 {
                self.filtered[row - 1].wait((column + 2).min(columns));
            }
            if h.level > 0 {
                // SAFETY: as above, for the filter.
                unsafe { filter::macroblock::<E::Eight>(&planes, column, row, mb, h.sharpness, h.key, h.simple_filter, E::WIDE) };
            }
            if column % STRIDE == STRIDE - 1 {
                self.filtered[row].reach(column + 1);
            }
        }
        self.filtered[row].reach(columns);
        // The next row filters three pixels into this one, in chroma six lines.
        self.frame.publish((row + 1) * 16 - if h.level > 0 { 8 } else { 0 });
        let mut spare = lock(spare);
        if spare.len() < 256 && content.coefs.capacity() * size_of::<[i16; 16]>() <= SPARE {
            spare.push(content);
        }
    }
}

/// The planes in whole macroblocks: what is outside the picture is used by the next picture.
fn whole(buf: &FrameBuf, columns: usize, rows: usize) -> [Raw<u8>; 3] {
    [0, 1, 2].map(|plane| {
        let size = if plane == 0 { 16 } else { 8 };
        Raw { width: columns * size, height: rows * size, ..buf.raw(plane) }
    })
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn row_avx2(picture: &Picture, row: usize, around: &mut Around, spare: &Mutex<Vec<Row>>) {
    // SAFETY: promised by the caller.
    unsafe { picture.row_with::<crate::video::vp9::x86::Avx2>(row, around, spare) }
}

impl Work for Picture {
    type Bench = Around;
    type Spare = Mutex<Vec<Row>>;

    fn may_start(&self) -> bool {
        !self.inherits() || self.before.get().is_some()
    }

    fn columns(&self) -> usize {
        1
    }

    fn rows(&self) -> usize {
        self.rows.len()
    }

    fn row_ready(&self, row: usize) -> bool {
        self.parsed.load(Ordering::Acquire) > row
    }

    fn prepare(&self) {}

    fn parse(&self, _: usize, spare: &Self::Spare, row_done: &dyn Fn()) {
        let map = catch_unwind(AssertUnwindSafe(|| self.parse_all(spare, row_done)));
        for row in self.parsed.load(Ordering::Relaxed)..self.rows() {
            self.damage();
            self.deliver(row, Row::default(), row_done);
        }
        if self.header.segmentation.update_map {
            let _ = self.after.set(map.unwrap_or(Map { segments: Vec::new(), tainted: true }));
        }
        row_done();
    }

    fn row(&self, row: usize, bench: &mut Around, spare: &Self::Spare) -> bool {
        let done = catch_unwind(AssertUnwindSafe(|| {
            // SAFETY: the row is handed out once, and `Simd` gives only what
            // the processor supports.
            unsafe {
                match self.simd.kind() {
                    Kind::Portable => self.row_with::<Portable>(row, bench, spare),
                    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
                    Kind::Base => self.row_with::<simd::Base>(row, bench, spare),
                    #[cfg(target_arch = "x86_64")]
                    Kind::Avx2 => row_avx2(self, row, bench, spare),
                }
            }
        }));
        if done.is_err() {
            self.frame.set_damaged();
        }
        // No one may be left waiting, whatever happened.
        self.recon[row].reach(usize::MAX);
        self.filtered[row].reach(usize::MAX);
        if self.rows_left.fetch_sub(1, Ordering::AcqRel) > 1 {
            return false;
        }
        // A picture is no more intact than those it refers to.
        let used = self.used.load(Ordering::Relaxed);
        for (_, reference) in self.refs.iter().enumerate().filter(|(i, _)| used >> i & 1 != 0) {
            let whole = reference.as_ref().is_some_and(|reference| {
                reference.wait(usize::MAX);
                !reference.damaged()
            });
            if !whole {
                self.frame.set_damaged();
            }
        }
        if self.damaged.load(Ordering::Relaxed) {
            self.frame.set_damaged();
        }
        self.frame.finish();
        true
    }
}
