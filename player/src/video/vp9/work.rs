//! The work on a picture, divided into pieces that several threads can take.
//!
//! The parsing goes picture by picture, because each picture builds on probabilities
//! and motion from the previous one. The tile columns are independent and are taken
//! simultaneously. The pixels are then computed in rows of 64x64 squares. The rows
//! are handed out strictly in order, the oldest picture first, and a row waits
//! only for rows that were handed out before it. Therefore no one can get stuck.
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};

use crate::video::budget::Charge;
use super::filter;
use super::frame::{Format, FrameBuf, Pixel, Progress};
use super::header::Header;
use super::pool::Work;
use super::probs::{self, Counts, Modes, Probs};
use super::recon::{self, Cursor, Recon, Reference};
use super::simd::{self, Engine, Kind, Portable, Simd};
use super::tile::{Block, Chunk, Context, Derived, Mi, Tile, tile_offset};

/// What the parsing of a picture leaves to the next.
pub struct Entropy {
    contexts: [Arc<Probs>; 4],
    /// Which segment each 8x8 unit belongs to.
    segments: Arc<Vec<u8>>,
    motion: Arc<Vec<Mi>>,
    tainted: Taint,
}

/// What of the above may be wrong, because something earlier was broken.
#[derive(Clone, Copy)]
struct Taint {
    /// One bit for each context.
    contexts: u8,
    segments: bool,
    motion: bool,
}

const ALL: Taint = Taint { contexts: 0xf, segments: true, motion: true };

impl Default for Entropy {
    fn default() -> Self {
        let probs = Arc::new(Probs::default());
        Self { contexts: std::array::from_fn(|_| probs.clone()), segments: Arc::default(), motion: Arc::default(), tainted: ALL }
    }
}

pub type Slot = Arc<OnceLock<Entropy>>;

/// What the parsing needs, after the compressed header.
struct Ready {
    modes: Modes,
    contexts: [Arc<Probs>; 4],
    probs: Probs,
    segments: Arc<Vec<u8>>,
    motion: Option<Arc<Vec<Mi>>>,
    /// Where each tile is in the data, row by row.
    tiles: Vec<(usize, usize)>,
    /// What applies after the reset, and whether the picture itself is affected.
    taint: Taint,
    tainted: bool,
}

/// What a column gave.
struct Column {
    counts: Box<Counts>,
    grid: Vec<Mi>,
    map: Vec<u8>,
}

pub struct Picture {
    pub header: Header,
    pub data: Vec<u8>,
    pub frame: Arc<FrameBuf>,
    pub refs: [Option<Arc<FrameBuf>>; 3],
    /// References that may be wrong because data has been missing, one bit each.
    pub stale: u8,
    /// Data has been missing since the previous picture.
    pub lost: bool,
    /// The motion in the previous picture may be used.
    pub use_motion: bool,
    /// The previous picture was the same size.
    pub same_size: bool,
    pub after_key: bool,
    pub simd: Simd,
    pub before: Slot,
    pub after: Slot,
    derived: Derived,
    ready: OnceLock<Ready>,
    columns: Vec<Mutex<Option<Column>>>,
    columns_left: AtomicUsize,
    damaged: AtomicBool,
    used: AtomicU8,
    /// [row][tile column]
    chunks: Vec<Mutex<Chunk>>,
    /// How many of the columns are parsed in each row.
    parsed: Vec<AtomicUsize>,
    recon: Vec<Progress>,
    filtered: Vec<Progress>,
    rows_left: AtomicUsize,
    /// The parsed data, as long as the picture exists.
    pub charge: Option<Charge>,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

/// Memory that is used over and over.
#[derive(Default)]
pub struct Spare {
    chunks: Mutex<Vec<Chunk>>,
}

/// Working memory for a thread.
#[derive(Default)]
pub struct Bench {
    small: recon::Bench<u8>,
    large: recon::Bench<u16>,
    filter: filter::Rows,
}

/// What distinguishes the kinds of pixels.
trait Pick: Pixel {
    fn pick(bench: &mut Bench) -> (&mut recon::Bench<Self>, &mut filter::Rows);
    /// Runs `row_with` in the way the picture says.
    fn row(picture: &Picture, row: usize, bench: &mut Bench, spare: &Spare);
}

macro_rules! pick {
    ($pixel:ty, $field:ident, $avx2:ident) => {
        impl Pick for $pixel {
            fn pick(bench: &mut Bench) -> (&mut recon::Bench<Self>, &mut filter::Rows) {
                (&mut bench.$field, &mut bench.filter)
            }

            fn row(picture: &Picture, row: usize, bench: &mut Bench, spare: &Spare) {
                // SAFETY: the row is handed out once, and `Simd` gives only what
                // the processor supports.
                unsafe {
                    match picture.simd.kind() {
                        Kind::Portable => picture.row_with::<$pixel, Portable>(row, bench, spare),
                        #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
                        Kind::Base => picture.row_with::<$pixel, simd::Base>(row, bench, spare),
                        #[cfg(target_arch = "x86_64")]
                        Kind::Avx2 => $avx2(picture, row, bench, spare),
                    }
                }
            }
        }

        #[cfg(target_arch = "x86_64")]
        #[target_feature(enable = "avx2")]
        unsafe fn $avx2(picture: &Picture, row: usize, bench: &mut Bench, spare: &Spare) {
            // SAFETY: promised by the caller.
            unsafe { picture.row_with::<$pixel, super::x86::Avx2>(row, bench, spare) }
        }
    };
}

pick!(u8, small, small_avx2);
pick!(u16, large, large_avx2);

/// Pieces larger than this are not kept: the whole reserve is then at most 64 MB.
const SPARE: usize = 256 << 10;

impl Picture {
    /// The most bytes the parsed data of a picture takes, with `data` bytes in the stream. Each
    /// coefficient is four bytes here and at least one bit there: its sign.
    pub fn parsed(format: &Format, data: usize) -> usize {
        let blocks = format.width.div_ceil(8) * format.height.div_ceil(8);
        let samples: usize = (0..3).map(|i| format.plane(i)).map(|(w, h)| w * h).sum();
        blocks * (size_of::<Block>() + 2 * size_of::<Mi>()) + samples / 4 + (4 * samples).min(data.saturating_mul(32)) + data
    }

    #[allow(clippy::too_many_arguments)]
    pub fn new(header: Header, data: Vec<u8>, frame: Arc<FrameBuf>, refs: [Option<Arc<FrameBuf>>; 3], before: Slot) -> Self {
        let rows = header.format.height.div_ceil(64);
        let columns = 1 << header.tiles.0;
        Self {
            derived: Derived::new(&header),
            header,
            data,
            frame,
            refs,
            stale: 0,
            lost: false,
            use_motion: false,
            same_size: false,
            after_key: false,
            simd: Simd::default(),
            before,
            after: Slot::default(),
            ready: OnceLock::new(),
            columns: (0..columns).map(|_| Mutex::default()).collect(),
            columns_left: AtomicUsize::new(columns),
            damaged: AtomicBool::new(false),
            used: AtomicU8::new(0),
            chunks: (0..rows * columns).map(|_| Mutex::default()).collect(),
            parsed: (0..rows).map(|_| AtomicUsize::new(0)).collect(),
            recon: (0..rows).map(|_| Progress::default()).collect(),
            filtered: (0..rows).map(|_| Progress::default()).collect(),
            rows_left: AtomicUsize::new(rows),
            charge: None,
        }
    }

    /// The parsing went wrong, so what the next picture inherits is also wrong. Errors
    /// that concern only the pixels go directly to the picture.
    fn damage(&self) {
        self.damaged.store(true, Ordering::Relaxed);
    }

    fn parse_column(&self, column: usize, spare: &Spare, deliver: &dyn Fn(usize, Chunk)) -> Option<Column> {
        let ready = self.ready.get()?;
        let context = Context {
            header: &self.header,
            derived: &self.derived,
            modes: ready.modes,
            probs: &ready.probs,
            motion: ready.motion.as_deref().map(|motion| &motion[..]),
            segments: &ready.segments,
        };
        let mut tile = Tile::new(context, column);
        let (_, mi_rows) = self.header.mi();
        for part in 0..1usize << self.header.tiles.1 {
            let (from, to) = ready.tiles[part * self.columns() + column];
            let rows = tile_offset(part, mi_rows, self.header.tiles.1)..tile_offset(part + 1, mi_rows, self.header.tiles.1);
            if rows.is_empty() {
                continue;
            }
            tile.begin(&self.data[from..to]);
            for row in rows.step_by(8) {
                let recycled = lock(&spare.chunks).pop().unwrap_or_default();
                let chunk = tile.row(row, recycled);
                // Before the row, so that no one manages to finish without knowing.
                if tile.damaged {
                    self.damage();
                }
                self.used.fetch_or(tile.used, Ordering::Relaxed);
                deliver(row / 8, chunk);
            }
        }
        Some(Column { counts: tile.counts, grid: tile.grid, map: tile.map })
    }

    /// Merges the columns into what the next picture needs.
    fn hand_over(&self) -> Entropy {
        let Some(ready) = self.ready.get() else { return Entropy::default() };
        let h = &self.header;
        let (mi_cols, mi_rows) = h.mi();
        let columns: Vec<Column> = self.columns.iter().filter_map(|column| lock(column).take()).collect();
        let mut contexts = ready.contexts.clone();
        if columns.len() < self.columns() {
            self.damage();
            return Entropy { contexts, segments: Arc::default(), motion: Arc::default(), tainted: ALL };
        }
        if h.refresh_context {
            let mut probs = ready.probs.clone();
            if !h.error_resilient && !h.parallel {
                let mut counts = Counts::default();
                for column in &columns {
                    counts.add(&column.counts);
                }
                let before = &ready.contexts[usize::from(h.context)];
                let factor = if self.after_key && !h.intra { 128 } else { 112 };
                probs::adapt_coefs(&mut probs, before, &counts, factor);
                if !h.intra {
                    probs::adapt_rest(&mut probs, before, &counts, h, &ready.modes);
                }
            }
            contexts[usize::from(h.context)] = Arc::new(probs);
        }
        let mut motion = Vec::with_capacity(mi_cols * mi_rows);
        let mut segments = Vec::new();
        for row in 0..mi_rows {
            for (i, column) in columns.iter().enumerate() {
                let width = tile_offset(i + 1, mi_cols, h.tiles.0) - tile_offset(i, mi_cols, h.tiles.0);
                motion.extend_from_slice(&column.grid[row * width..(row + 1) * width]);
                if !column.map.is_empty() {
                    segments.extend_from_slice(&column.map[row * width..(row + 1) * width]);
                }
            }
        }
        let segments = if segments.is_empty() { ready.segments.clone() } else { Arc::new(segments) };
        let wrong = ready.tainted || self.damaged.load(Ordering::Relaxed);
        let mut tainted = ready.taint;
        if h.refresh_context {
            tainted.contexts = tainted.contexts & !(1 << h.context) | u8::from(wrong) << h.context;
        }
        if h.segmentation.enabled && h.segmentation.update_map {
            tainted.segments = wrong;
        }
        tainted.motion = wrong;
        Entropy { contexts, segments, motion: Arc::new(motion), tainted }
    }

    /// # Safety
    /// Each row is computed once, and the processor supports `E`.
    #[inline(always)]
    unsafe fn row_with<P: Pick, E: Engine<P>>(&self, row: usize, bench: &mut Bench, spare: &Spare) {
        let h = &self.header;
        let (bench, filter) = P::pick(bench);
        let columns = self.columns();
        let (mi_cols, _) = h.mi();
        let squares = mi_cols.div_ceil(8);
        let planes = [0, 1, 2].map(|i| self.frame.raw::<P>(i));
        let refs = [0, 1, 2].map(|i| self.refs[i].as_deref().and_then(|buf| Reference::new(buf, h)));
        let mut recon = Recon { header: h, planes, refs, start: 0 };
        let filtering = h.loop_filter.level > 0;
        if filtering {
            filter.begin(h, row * 8);
        }
        // This many squares have been filtered.
        let mut filtered = 0;
        // The deblocking filter follows one square behind, while the pixels are close: the square
        // to the right is predicted from them as they are before. If the row
        // above has not come far enough yet, it has to wait.
        let mut follow = |filter: &filter::Rows, ready: usize, wait: bool| {
            while filtered < ready {
                // The square diagonally above to the right changes pixels above this one.
                let need = (filtered + 2).min(squares);
                if row > 0 {
                    if wait {
                        self.filtered[row - 1].wait(need);
                    } else if self.filtered[row - 1].get() < need {
                        return;
                    }
                }
                // SAFETY: thus only this thread touches the square.
                unsafe { filter.block::<P, E>(&planes, filtered * 8) };
                filtered += 1;
                self.filtered[row].reach(filtered);
            }
        };
        for column in 0..columns {
            let chunk = std::mem::take(&mut *lock(&self.chunks[row * columns + column]));
            let mut cursor = Cursor::default();
            recon.start = tile_offset(column, mi_cols, h.tiles.0);
            for col in (recon.start..tile_offset(column + 1, mi_cols, h.tiles.0)).step_by(8) {
                if row > 0 {
                    self.recon[row - 1].wait(col / 8 + 1);
                }
                let first = cursor.block();
                // SAFETY: the square above is done, and the one to the left
                // was just made.
                unsafe {
                    if !recon.square::<E>(&chunk, &mut cursor, col, bench) {
                        self.frame.set_damaged();
                    }
                    recon.save(row * 8, col);
                }
                self.recon[row].reach(col / 8 + 1);
                if filtering {
                    chunk.blocks[first..cursor.block()].iter().for_each(|b| filter.add(b));
                    follow(filter, col / 8, false);
                }
            }
            let mut chunks = lock(&spare.chunks);
            if chunks.len() < 256 && chunk.coefs.capacity() * size_of::<u32>() <= SPARE {
                chunks.push(chunk);
            }
        }
        if row > 0 && !filtering {
            self.filtered[row - 1].wait(squares);
        }
        if filtering {
            follow(filter, squares, true);
        }
        self.filtered[row].reach(squares);
        // The next row filters eight pixels into this one.
        let margin = if filtering { 8 << h.format.sy } else { 0 };
        self.frame.publish((row + 1) * 64 - margin);
    }
}

impl Work for Picture {
    type Bench = Bench;
    type Spare = Spare;

    fn may_start(&self) -> bool {
        self.before.get().is_some()
    }

    fn columns(&self) -> usize {
        self.columns.len()
    }

    fn rows(&self) -> usize {
        self.parsed.len()
    }

    fn row_ready(&self, row: usize) -> bool {
        self.parsed[row].load(Ordering::Acquire) >= self.columns()
    }

    /// The compressed header and where each tile is. `before` must
    /// be filled in.
    fn prepare(&self) {
        let h = &self.header;
        let fresh = Entropy::default();
        let before = self.before.get().unwrap_or(&fresh);
        let mut contexts = before.contexts.clone();
        for (i, context) in contexts.iter_mut().enumerate() {
            if h.reset_contexts >> i & 1 != 0 {
                *context = Arc::new(Probs::default());
            }
        }
        let mut taint = if self.lost { ALL } else { before.tainted };
        taint.contexts &= !h.reset_contexts;
        let mut probs = (*contexts[usize::from(h.context)]).clone();
        let modes = catch_unwind(AssertUnwindSafe(|| probs::read_compressed(&self.data[h.compressed..h.payload], h, &mut probs)));
        let modes = modes.ok().flatten().unwrap_or_else(|| {
            self.damage();
            Modes::default()
        });
        let (mi_cols, mi_rows) = h.mi();
        let cells = mi_cols * mi_rows;
        let keep = !h.independent() && self.same_size && before.segments.len() == cells;
        let segments = if keep { before.segments.clone() } else { Arc::new(vec![0; cells]) };
        let motion = (self.use_motion && before.motion.len() == cells).then(|| before.motion.clone());
        taint.segments &= keep;
        taint.motion &= motion.is_some();
        let old_segments = h.segmentation.enabled && !h.intra && (!h.segmentation.update_map || h.segmentation.temporal);
        let tainted = taint.contexts >> h.context & 1 != 0 || (taint.motion && !h.intra) || (taint.segments && old_segments);
        let mut tiles = Vec::new();
        let mut at = h.payload;
        let count = self.columns() << h.tiles.1;
        for i in 0..count {
            let rest = self.data.len() - at;
            let mut size = rest;
            if i + 1 < count {
                size = self.data[at..].first_chunk::<4>().map_or(0, |b| u32::from_be_bytes(*b) as usize);
                at = (at + 4).min(self.data.len());
                if size > self.data.len() - at {
                    self.damage();
                    size = self.data.len() - at;
                }
            }
            tiles.push((at, at + size));
            at += size;
        }
        let _ = self.ready.set(Ready { modes, contexts, probs, segments, motion, tiles, taint, tainted });
    }

    /// Parses a tile column. `row_done` is called when a row may be
    /// ready.
    fn parse(&self, column: usize, spare: &Spare, row_done: &dyn Fn()) {
        let done = AtomicUsize::new(0);
        let deliver = |row: usize, chunk: Chunk| {
            *lock(&self.chunks[row * self.columns() + column]) = chunk;
            done.store(row + 1, Ordering::Relaxed);
            if self.parsed[row].fetch_add(1, Ordering::AcqRel) + 1 == self.columns() {
                row_done();
            }
        };
        let result = catch_unwind(AssertUnwindSafe(|| self.parse_column(column, spare, &deliver)));
        for row in done.load(Ordering::Relaxed)..self.rows() {
            self.damage();
            deliver(row, Chunk::default());
        }
        if let Ok(Some(parsed)) = result {
            *lock(&self.columns[column]) = Some(parsed);
        }
        if self.columns_left.fetch_sub(1, Ordering::AcqRel) == 1 {
            let after = catch_unwind(AssertUnwindSafe(|| self.hand_over())).unwrap_or_else(|_| {
                self.damage();
                Entropy::default()
            });
            let _ = self.after.set(after);
            row_done();
        }
    }

    /// Computes the pixels in a row of 64x64 squares, and filters what
    /// it can. Tells whether the picture was finished.
    fn row(&self, row: usize, bench: &mut Bench, spare: &Spare) -> bool {
        let done = catch_unwind(AssertUnwindSafe(|| {
            if self.header.format.depth == 8 { u8::row(self, row, bench, spare) } else { u16::row(self, row, bench, spare) }
        }));
        if done.is_err() {
            self.frame.set_damaged();
            *bench = Bench::default();
        }
        // No one may be left waiting, whatever happened.
        self.recon[row].reach(usize::MAX);
        self.filtered[row].reach(usize::MAX);
        if self.rows_left.fetch_sub(1, Ordering::AcqRel) > 1 {
            return false;
        }
        // A picture is no more intact than those it refers to.
        let used = self.used.load(Ordering::Relaxed);
        for (i, reference) in self.refs.iter().enumerate().filter(|(i, _)| used >> i & 1 != 0) {
            let whole = reference.as_ref().is_some_and(|reference| {
                reference.wait(usize::MAX);
                !reference.damaged()
            });
            if !whole || self.stale >> i & 1 != 0 {
                self.frame.set_damaged();
            }
        }
        if self.damaged.load(Ordering::Relaxed) || self.ready.get().is_none_or(|ready| ready.tainted) {
            self.frame.set_damaged();
        }
        self.frame.finish();
        true
    }
}
