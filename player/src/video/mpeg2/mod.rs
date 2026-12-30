//! MPEG-2 video (ISO 13818-2), 4:2:0, what older TV and DVD have, and MPEG-1 (ISO 11172-2),
//! which is the same thing with fewer choices. Written from the standards.
pub(crate) mod bits;
mod crew;
mod frame;
mod idct;
mod motion;
mod slice;
pub(super) mod tables;

use bits::Bits;
use crew::Crew;
use frame::{Canvas, Frame, Planes, Stock};
pub(super) use idct::idct;
use slice::{SliceContext, Surface};
use std::collections::VecDeque;
use std::ops::Range;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};
use tables::{INTRA_MATRIX, Tables};

static TABLES: LazyLock<Tables> = LazyLock::new(Tables::new);

/// The height of a pixel to its width in MPEG-1, in ten-thousandths.
const SHAPES: [u32; 15] =
    [0, 10_000, 6_735, 7_031, 7_615, 8_055, 8_437, 8_935, 9_157, 9_815, 10_255, 10_695, 10_950, 11_575, 12_015];

/// A start without an end must not eat the memory.
const MAX_UNIT: usize = 8 << 20;

use super::lanes::Path;
pub use super::{Kind, Picture, Plane, VideoFormat};

#[derive(Clone)]
struct Sequence {
    format: VideoFormat,
    low_delay: bool,
    supported: bool,
    /// MPEG-1.
    first: bool,
    /// Width and height in macroblocks.
    mb: (usize, usize),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Structure {
    Top,
    Bottom,
    Frame,
}

#[derive(Clone)]
struct PictureHeader {
    kind: Kind,
    /// [forward, backward][horizontal, vertical]
    f_code: [[u32; 2]; 2],
    dc_precision: u32,
    structure: Structure,
    frame_only: bool,
    concealment: bool,
    non_linear: bool,
    intra_vlc: bool,
    alternate_scan: bool,
    /// MPEG-1, where the vectors can be counted in whole pixels: forward and backward.
    first: bool,
    whole: [bool; 2],
}

/// A picture that others build on.
struct Reference {
    picture: Arc<Picture>,
    frame: Arc<Frame>,
}

struct Current {
    /// Gets its pixels when it is done.
    picture: Picture,
    canvas: Canvas,
    /// Which field of the pair is first; None for a frame.
    first_field: Option<Structure>,
    second: bool,
    /// Macroblocks that have come.
    done: usize,
    /// The latest row.
    row: usize,
}

/// A row of macroblocks, or a part of one, waiting to be decoded.
struct Slice {
    row: usize,
    /// Where in the buffer it is, after the start code.
    data: Range<usize>,
    /// Bits that have already been read.
    read: u32,
}

/// Each helper must have at least this many macroblocks, otherwise it costs more to wake it
/// than it has time to do.
const LEAST: usize = 1500;

pub struct Decoder {
    tables: &'static Tables,
    buffer: Vec<u8>,
    /// Where in `buffer` the search for the next start code continues.
    searched: usize,
    /// Times waiting for a picture: from which byte they apply.
    times: VecDeque<(usize, u64)>,
    matrices: [[u8; 64]; 2],
    /// The beginning of a description, and the number of the pixel shape: in MPEG-2 more follows.
    pending: Option<(VideoFormat, usize)>,
    sequence: Option<Sequence>,
    closed_gop: bool,
    header: Option<(Kind, Option<u64>)>,
    coding: Option<PictureHeader>,
    current: Option<Current>,
    /// The second latest and the latest picture that others build on.
    references: [Option<Reference>; 2],
    /// The latest reference has not been shown yet.
    held: bool,
    damaged: bool,
    /// The pictures before the latest I picture in display order build on something damaged.
    leading: bool,
    /// The packet being parsed now has a gap.
    tearing: bool,
    /// The memory that the pictures take turns with.
    stock: Stock,
    path: Path,
    /// The rows that have come but are not decoded. They are decoded before anything else happens,
    /// and at the latest when everything fed in has been gone through.
    slices: Vec<Slice>,
    threads: usize,
    crew: Crew,
    /// When the one feeding in last got the thread back, and how long it then took with the next
    /// one.
    left: Instant,
    idle: Duration,
    /// What the latest picture took, on all threads together.
    cost: Duration,
    out: VecDeque<Arc<Picture>>,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

impl Decoder {
    pub fn new() -> Self {
        Self::with_threads(1)
    }

    /// With at most this many threads. The pictures are the same, and come just as soon.
    pub fn with_threads(threads: usize) -> Self {
        Self {
            slices: Vec::new(),
            threads: threads.max(1),
            crew: Crew::default(),
            left: Instant::now(),
            idle: Duration::ZERO,
            cost: Duration::ZERO,
            tables: &TABLES,
            buffer: Vec::new(),
            searched: 0,
            times: VecDeque::new(),
            matrices: [INTRA_MATRIX, [16; 64]],
            pending: None,
            sequence: None,
            closed_gop: false,
            header: None,
            coding: None,
            current: None,
            references: [None, None],
            held: false,
            damaged: false,
            leading: false,
            tearing: false,
            stock: Stock::default(),
            path: Path::chosen(),
            out: VecDeque::new(),
        }
    }

    /// Something was lost. Pictures are marked as damaged until the next I picture.
    pub fn discontinuity(&mut self) {
        self.buffer.clear();
        self.searched = 0;
        self.times.clear();
        self.damaged = true;
        if let Some(current) = &mut self.current {
            current.picture.damaged = true;
        }
    }

    /// Like `push`, for a packet with a gap in it. The rows that arrived are good.
    pub fn push_torn(&mut self, data: &[u8], pts: Option<u64>) {
        self.tearing = true;
        self.push(data, pts);
        self.tearing = false;
        self.damaged = true;
        if let Some(current) = &mut self.current {
            current.picture.damaged = true;
        }
    }

    pub fn push(&mut self, data: &[u8], pts: Option<u64>) {
        if let Some(pts) = pts {
            self.times.push_back((self.buffer.len(), pts));
        }
        self.buffer.extend_from_slice(data);
        self.idle = self.left.elapsed();
        self.units();
        self.left = Instant::now();
        if self.buffer.len() > MAX_UNIT {
            self.discontinuity();
        }
    }

    /// Nothing more is coming: hand out what is left.
    pub fn finish(&mut self) {
        self.buffer.extend_from_slice(&[0, 0, 1, 0xb7]);
        self.units();
        self.buffer.clear();
        self.searched = 0;
        self.times.clear();
        self.complete();
        self.release();
    }

    pub fn next_picture(&mut self) -> Option<Arc<Picture>> {
        self.out.pop_front()
    }

    /// Takes each piece between two start codes.
    fn units(&mut self) {
        let buffer = std::mem::take(&mut self.buffer);
        let mut start = None;
        let mut at = 0;
        if buffer.starts_with(&[0, 0, 1]) {
            start = Some(0);
            at = self.searched.max(3);
        }
        while let Some(next) = find_start(&buffer, at) {
            if let Some(start) = start
                && next > start + 3
            {
                self.unit(&buffer, start + 3..next);
            }
            start = Some(next);
            at = next + 3;
        }
        self.decode(&buffer);
        let keep = start.unwrap_or(buffer.len().saturating_sub(2));
        self.buffer = buffer[keep..].to_vec();
        self.searched = self.buffer.len().saturating_sub(2);
        for time in &mut self.times {
            time.0 = time.0.saturating_sub(keep);
        }
    }

    fn unit(&mut self, buffer: &[u8], at: Range<usize>) {
        let unit = &buffer[at.clone()];
        let mut bits = Bits::new(&unit[1..]);
        if let code @ 0x01..=0xaf = unit[0] {
            return self.slice(code, bits, at.start + 1..at.end);
        }
        self.decode(buffer);
        match unit[0] {
            0xb5 => return self.extension(&mut bits),
            0xb2 => return,
            _ => {}
        }
        // Everything else starts something new, so the picture before is done.
        self.picture_done();
        if matches!(unit[0], 0x00 | 0xb8) {
            self.first_sequence();
        }
        match unit[0] {
            0x00 => {
                let mut pts = None;
                while self.times.front().is_some_and(|t| t.0 + 3 <= at.start) {
                    pts = self.times.pop_front().map(|t| t.1);
                }
                bits.skip(10);
                let kind = match bits.take(3) {
                    1 => Kind::I,
                    2 => Kind::P,
                    3 => Kind::B,
                    _ => return self.header = None,
                };
                self.header = Some((kind, pts));
                if self.sequence.as_ref().is_some_and(|s| s.first) {
                    self.first_picture(kind, &mut bits);
                }
            }
            0xb3 => self.sequence_header(&mut bits),
            0xb8 => {
                bits.skip(25);
                self.closed_gop = bits.flag();
            }
            _ => {}
        }
    }

    fn sequence_header(&mut self, bits: &mut Bits) {
        let (width, height) = (bits.take(12) as usize, bits.take(12) as usize);
        let shape = bits.take(4) as usize;
        let rate = [
            (25, 1), (24_000, 1001), (24, 1), (25, 1), (30_000, 1001), (30, 1), (50, 1), (60_000, 1001), (60, 1),
        ].get(bits.take(4) as usize).copied().unwrap_or((25, 1));
        bits.skip(30);
        self.matrices = [INTRA_MATRIX, [16; 64]];
        self.load_matrices(bits);
        self.pending = Some((VideoFormat { width, height, rate, ..VideoFormat::default() }, shape));
    }

    /// A picture right after the description: it is MPEG-1, which has nothing more.
    fn first_sequence(&mut self) {
        let Some((mut format, shape)) = self.pending.take() else { return };
        format.progressive = true;
        format.aspect = match SHAPES.get(shape) {
            Some(&shape) if shape > 0 && shape != 10_000 => (format.width as u32 * 10_000, format.height as u32 * shape),
            _ => (0, 0),
        };
        let sane = (1..=4096).contains(&format.width) && (1..=2304).contains(&format.height);
        let mb = (format.width.div_ceil(16), format.height.div_ceil(16));
        self.begin(Sequence { format, low_delay: false, supported: sane, first: true, mb });
    }

    fn first_picture(&mut self, kind: Kind, bits: &mut Bits) {
        bits.skip(16);
        let (mut f_code, mut whole) = ([[1; 2]; 2], [false; 2]);
        for way in 0..kind as usize {
            whole[way] = bits.flag();
            f_code[way] = [bits.take(3); 2];
        }
        let coding = PictureHeader {
            kind, f_code, dc_precision: 0, structure: Structure::Frame, frame_only: true, concealment: false, non_linear: false,
            intra_vlc: false, alternate_scan: false, first: true, whole,
        };
        self.start(coding, true, false, true);
    }

    fn begin(&mut self, sequence: Sequence) {
        if self.sequence.as_ref().is_some_and(|old| old.mb != sequence.mb || old.format != sequence.format) {
            self.release();
            self.references = [None, None];
            self.current = None;
        }
        self.sequence = Some(sequence);
    }

    fn load_matrices(&mut self, bits: &mut Bits) {
        for matrix in 0..2 {
            if bits.flag() {
                for i in 0..64 {
                    let value = bits.take(8) as u8;
                    self.matrices[matrix][usize::from(self.tables.scans[0][i])] = value.max(1);
                }
            }
        }
    }

    fn extension(&mut self, bits: &mut Bits) {
        match bits.take(4) {
            1 => {
                let Some((mut format, shape)) = self.pending.take() else { return };
                format.aspect = [(0, 0), (0, 0), (4, 3), (16, 9), (221, 100)].get(shape).copied().unwrap_or((0, 0));
                bits.skip(8);
                format.progressive = bits.flag();
                let chroma = bits.take(2);
                format.width |= (bits.take(2) as usize) << 12;
                format.height |= (bits.take(2) as usize) << 12;
                bits.skip(21);
                let low_delay = bits.flag();
                format.rate.0 *= bits.take(2) + 1;
                format.rate.1 *= bits.take(5) + 1;
                let mb_height =
                    if format.progressive { format.height.div_ceil(16) } else { format.height.div_ceil(32) * 2 };
                // Nothing larger than this exists in any level; broken data must not take memory.
                let sane = (16..=4096).contains(&format.width) && (16..=2304).contains(&format.height);
                self.begin(Sequence {
                    format,
                    low_delay,
                    supported: chroma == 1 && sane,
                    first: false,
                    mb: (format.width.div_ceil(16), mb_height),
                });
            }
            3 => self.load_matrices(bits),
            8 => {
                let Some((kind, _)) = self.header else { return };
                let mut f_code = [[0; 2]; 2];
                for code in f_code.iter_mut().flatten() {
                    *code = bits.take(4);
                }
                let dc_precision = bits.take(2);
                let structure = match bits.take(2) {
                    1 => Structure::Top,
                    2 => Structure::Bottom,
                    3 => Structure::Frame,
                    _ => return self.header = None,
                };
                let top_first = bits.flag();
                let coding = PictureHeader {
                    kind,
                    f_code,
                    dc_precision,
                    structure,
                    frame_only: bits.flag(),
                    concealment: bits.flag(),
                    non_linear: bits.flag(),
                    intra_vlc: bits.flag(),
                    alternate_scan: bits.flag(),
                    first: false,
                    whole: [false; 2],
                };
                let repeat_first = bits.flag();
                bits.skip(1);
                let progressive = bits.flag();
                self.start(coding, top_first, repeat_first, progressive);
            }
            _ => {}
        }
    }

    fn start(&mut self, coding: PictureHeader, top_first: bool, repeat_first: bool, progressive: bool) {
        let Some((kind, pts)) = self.header.take() else { return };
        let Some(sequence) = self.sequence.clone().filter(|s| s.supported) else { return };
        if let Some(current) = &mut self.current {
            let pair = coding.structure != Structure::Frame
                && current.first_field.is_some_and(|f| f != coding.structure)
                && (current.picture.kind == Kind::B) == (kind == Kind::B);
            if pair {
                // The second can build on the first, so it must be whole.
                let bottom = current.first_field == Some(Structure::Bottom);
                current.canvas.fill(self.references[1].as_ref().map(|r| &*r.frame), true, Some(bottom));
                current.second = true;
                current.row = 0;
                self.coding = Some(coding);
                return;
            }
            // The second field never came.
            current.picture.damaged = true;
            self.complete();
        }
        let [older, newer] = &self.references;
        let usable = match kind {
            Kind::I => true,
            Kind::P => newer.is_some(),
            Kind::B => newer.is_some() && (older.is_some() || self.closed_gop),
        };
        if !usable {
            return;
        }
        if kind != Kind::B {
            self.leading = kind == Kind::I && self.damaged;
            self.damaged &= kind != Kind::I;
        }
        let field = coding.structure != Structure::Frame;
        self.current = Some(Current {
            picture: Picture {
                format: sequence.format,
                kind,
                pixels: [0; 3].map(|stride| Plane::<u8> { data: Vec::new(), stride }).into(),
                pts,
                progressive,
                top_first: if field { coding.structure == Structure::Top } else { top_first },
                repeat_first,
                damaged: self.damaged || kind == Kind::B && self.leading,
                dolby: None,
            },
            canvas: Canvas::new(&self.stock, sequence.mb),
            first_field: field.then_some(coding.structure),
            second: false,
            done: 0,
            row: 0,
        });
        self.coding = Some(coding);
    }

    /// A row has come. It is decoded together with the others.
    fn slice(&mut self, code: u8, mut bits: Bits, data: Range<usize>) {
        let (Some(current), Some(coding), Some(sequence)) =
            (&mut self.current, &self.coding, &self.sequence)
        else {
            return;
        };
        let mut row = usize::from(code) - 1;
        if sequence.format.height > 2800 {
            row += (bits.take(3) as usize) << 7;
        }
        let field = coding.structure != Structure::Frame;
        let rows = sequence.mb.1 >> usize::from(field);
        if row >= rows {
            current.picture.damaged = true;
            return;
        }
        // The rows start over although no new picture has started: the beginning of the next picture
        // was in the gap, and this one is already done.
        if self.tearing && row < current.row {
            return;
        }
        current.row = row;
        self.slices.push(Slice { row, data, read: bits.position() as u32 });
    }

    /// Decodes the rows that are waiting. `buffer` is the one they point into.
    fn decode(&mut self, buffer: &[u8]) {
        let slices = std::mem::take(&mut self.slices);
        let (Some(current), Some(coding), Some(sequence), false) =
            (&mut self.current, &self.coding, &self.sequence, slices.is_empty())
        else {
            return;
        };
        let rows = sequence.mb.1 >> usize::from(coding.structure != Structure::Frame);
        let [older, newer] = &self.references;
        let (forward, backward) = match coding.kind {
            Kind::B => (older.as_ref().or(newer.as_ref()), newer.as_ref()),
            _ => (newer.as_ref(), None),
        };
        let (width, height) = sequence.mb;
        let Canvas { planes, arrived, .. } = &mut current.canvas;
        let fits = |planes: &Planes| {
            planes.iter().zip([256, 64, 64]).all(|(p, size)| p.data.len() == width * height * size)
                && planes.iter().zip([16, 8, 8]).all(|(p, size)| p.stride == width * size)
        };
        let whole = |p: &Reference| fits(&p.frame.planes).then(|| [0, 1, 2].map(|i| p.frame.planes[i].data.as_ptr()));
        // This is always true, but the rows are written through pointers.
        assert!(fits(planes) && arrived.len() == width * height);
        let context = SliceContext {
            tables: self.tables,
            matrices: &self.matrices,
            header: coding,
            top_first: current.picture.top_first,
            second_field: current.second,
            references: [forward.and_then(whole), backward.and_then(whole)],
            mb_width: width,
            rows,
            path: self.path,
            surface: Surface {
                planes: planes.each_mut().map(|p| p.data.as_mut_ptr()),
                size: (width * 16, height * 16),
                arrived: arrived.as_mut_ptr(),
            },
        };
        let (done, damaged) = (AtomicUsize::new(0), AtomicBool::new(false));
        let work = |slices: &[Slice]| {
            for slice in slices {
                let mut bits = Bits::new(&buffer[slice.data.clone()]);
                bits.skip(slice.read);
                // SAFETY: the sizes are checked above, `row` is below `rows`, and the picture is our own. A
                // reference is lent out for that long and never changes. The same row never goes to two
                // threads.
                match unsafe { context.decode(bits, slice.row) } {
                    Some(count) => _ = done.fetch_add(count, Ordering::Relaxed),
                    None => damaged.store(true, Ordering::Relaxed),
                }
            }
        };
        // In MPEG-1 a slice can span several rows, and in broken streams the rows can come in any
        // order. Then they are decoded in the order they came.
        let apart = !coding.first && slices.is_sorted_by_key(|s| s.row);
        let blocks = (slices[slices.len() - 1].row + 1).saturating_sub(slices[0].row) * width;
        // Waking helpers costs more than it is worth when one thread keeps up anyway. It does if we
        // waited longer for the picture than it is likely to take. At start, when seeking and on a
        // computer that cannot keep up the wait is short.
        let needed = self.idle <= self.cost;
        let helpers = if apart && needed { (blocks / LEAST).min(self.threads) } else { 1 }.saturating_sub(1);
        let start = Instant::now();
        if helpers == 0 {
            work(&slices);
        } else {
            let same: Vec<&[Slice]> = slices.chunk_by(|a, b| a.row == b.row).collect();
            // A few rows at a time, so that the threads rarely take each other's.
            let (next, step) = (AtomicUsize::new(0), same.len().div_ceil(4 * (helpers + 1)));
            self.crew.run(helpers, &|| {
                while let Some(part) = same.get(next.fetch_add(step, Ordering::Relaxed)..) {
                    if part.is_empty() {
                        break;
                    }
                    part.iter().take(step).for_each(|slices| work(slices));
                }
            });
        }
        if blocks >= 2 * LEAST {
            self.cost = start.elapsed() * (helpers as u32 + 1);
        }
        current.done += done.into_inner();
        current.picture.damaged |= damaged.into_inner();
        // The memory of the list is reused.
        self.slices = slices;
        self.slices.clear();
    }

    /// All parts of a picture or field have come.
    fn picture_done(&mut self) {
        self.coding = None;
        if self.current.as_ref().is_some_and(|c| c.first_field.is_none() || c.second) {
            self.complete();
        }
    }

    fn complete(&mut self) {
        let Some(mut current) = self.current.take() else { return };
        if current.done < current.canvas.arrived.len() {
            current.picture.damaged = true;
        }
        let before = self.references[1].as_ref().map(|r| &*r.frame);
        current.canvas.fill(before, current.first_field.is_some(), None);
        let is_reference = current.picture.kind != Kind::B;
        if is_reference && current.picture.damaged {
            self.damaged = true; // The error carries over until the next I picture.
        }
        let frame = Arc::new(Frame::new(current.canvas.planes, self.stock.clone()));
        current.picture.pixels = frame.clone().pixels();
        let picture = Arc::new(current.picture);
        if !is_reference {
            self.out.push_back(picture);
            return;
        }
        self.release();
        self.references[0] = self.references[1].take();
        self.references[1] = Some(Reference { picture, frame });
        self.held = true;
        if self.sequence.as_ref().is_some_and(|s| s.low_delay) {
            self.release();
        }
    }

    /// Shows the latest reference, if it is not already shown.
    fn release(&mut self) {
        if std::mem::take(&mut self.held)
            && let Some(Reference { picture, .. }) = &self.references[1]
        {
            self.out.push_back(picture.clone());
        }
    }
}

fn find_start(data: &[u8], mut at: usize) -> Option<usize> {
    while at + 3 <= data.len() {
        match data[at + 2] {
            0 => at += 1,
            1 if data[at] == 0 && data[at + 1] == 0 => return Some(at),
            _ => at += 3,
        }
    }
    None
}
