//! MPEG-2-bild (ISO 13818-2), 4:2:0, det som äldre tv och DVD har, och MPEG-1
//! (ISO 11172-2), som är samma sak med färre val. Skriven efter standarderna.
pub(crate) mod bits;
mod frame;
mod idct;
mod slice;
pub(super) mod tables;

use bits::Bits;
use frame::{Canvas, Frame, Stock};
pub(super) use idct::idct;
use slice::SliceContext;
use std::collections::VecDeque;
use std::sync::{Arc, LazyLock};
use tables::{INTRA_MATRIX, Tables};

static TABLES: LazyLock<Tables> = LazyLock::new(Tables::new);

/// En bildpunkts höjd mot bredden i MPEG-1, i tiotusendelar.
const SHAPES: [u32; 15] =
    [0, 10_000, 6_735, 7_031, 7_615, 8_055, 8_437, 8_935, 9_157, 9_815, 10_255, 10_695, 10_950, 11_575, 12_015];

/// En start utan slut får inte äta minnet.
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
    /// Bredd och höjd i makroblock.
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
    /// [framåt, bakåt][vågrätt, lodrätt]
    f_code: [[u32; 2]; 2],
    dc_precision: u32,
    structure: Structure,
    frame_only: bool,
    concealment: bool,
    non_linear: bool,
    intra_vlc: bool,
    alternate_scan: bool,
    /// MPEG-1, där vektorerna kan räknas i hela punkter: framåt och bakåt.
    first: bool,
    whole: [bool; 2],
}

/// En bild som andra bygger på.
struct Reference {
    picture: Arc<Picture>,
    frame: Arc<Frame>,
}

struct Current {
    /// Får sina punkter när den är klar.
    picture: Picture,
    canvas: Canvas,
    /// Vilket halvbildspar som är först; None för en hel bild.
    first_field: Option<Structure>,
    second: bool,
    /// Makroblock som har kommit.
    done: usize,
    /// Den senaste raden.
    row: usize,
}

pub struct Decoder {
    tables: &'static Tables,
    buffer: Vec<u8>,
    /// Var i `buffer` sökandet efter nästa startkod fortsätter.
    searched: usize,
    /// Tider som väntar på en bild: från vilken byte de gäller.
    times: VecDeque<(usize, u64)>,
    matrices: [[u8; 64]; 2],
    /// Början på en beskrivning, och numret på formen: i MPEG-2 kommer det mer.
    pending: Option<(VideoFormat, usize)>,
    sequence: Option<Sequence>,
    closed_gop: bool,
    header: Option<(Kind, Option<u64>)>,
    coding: Option<PictureHeader>,
    current: Option<Current>,
    /// Näst senaste och senaste bilden som andra bygger på.
    references: [Option<Reference>; 2],
    /// Den senaste referensen har inte visats än.
    held: bool,
    damaged: bool,
    /// Bilderna före den senaste I-bilden i visningsordning bygger på något skadat.
    leading: bool,
    /// Paketet som tolkas nu har en lucka.
    tearing: bool,
    /// Minnet som bilderna turas om med.
    stock: Stock,
    path: Path,
    out: VecDeque<Arc<Picture>>,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

impl Decoder {
    pub fn new() -> Self {
        Self {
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

    /// Något gick förlorat. Bilder märks som skadade fram till nästa I-bild.
    pub fn discontinuity(&mut self) {
        self.buffer.clear();
        self.searched = 0;
        self.times.clear();
        self.damaged = true;
        if let Some(current) = &mut self.current {
            current.picture.damaged = true;
        }
    }

    /// Som `push`, för ett paket med en lucka i. Raderna som kom fram är bra.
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
        self.units();
        if self.buffer.len() > MAX_UNIT {
            self.discontinuity();
        }
    }

    /// Inget mer kommer: lämna ut det som finns kvar.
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

    /// Tar varje bit mellan två startkoder.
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
                self.unit(&buffer[start + 3..next], start);
            }
            start = Some(next);
            at = next + 3;
        }
        let keep = start.unwrap_or(buffer.len().saturating_sub(2));
        self.buffer = buffer[keep..].to_vec();
        self.searched = self.buffer.len().saturating_sub(2);
        for time in &mut self.times {
            time.0 = time.0.saturating_sub(keep);
        }
    }

    fn unit(&mut self, unit: &[u8], position: usize) {
        let mut bits = Bits::new(&unit[1..]);
        match unit[0] {
            0x01..=0xaf => return self.slice(unit[0], &unit[1..]),
            0xb5 => return self.extension(&mut bits),
            0xb2 => return,
            _ => {}
        }
        // Allt annat börjar något nytt, så bilden före är klar.
        self.picture_done();
        if matches!(unit[0], 0x00 | 0xb8) {
            self.first_sequence();
        }
        match unit[0] {
            0x00 => {
                let mut pts = None;
                while self.times.front().is_some_and(|t| t.0 <= position) {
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

    /// En bild direkt efter beskrivningen: det är MPEG-1, som inte har något mer.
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
                // Större än så finns inte i någon nivå; trasig data ska inte ta minne.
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
                // Den andra kan bygga på den första, så den ska vara hel.
                let bottom = current.first_field == Some(Structure::Bottom);
                current.canvas.fill(self.references[1].as_ref().map(|r| &*r.frame), true, Some(bottom));
                current.second = true;
                current.row = 0;
                self.coding = Some(coding);
                return;
            }
            // Andra halvan kom aldrig.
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

    fn slice(&mut self, code: u8, data: &[u8]) {
        let (Some(current), Some(coding), Some(sequence)) =
            (&mut self.current, &self.coding, &self.sequence)
        else {
            return;
        };
        let mut bits = Bits::new(data);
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
        // Raderna börjar om fast ingen ny bild har börjat: början av nästa
        // bild låg i luckan, och den här är redan klar.
        if self.tearing && row < current.row {
            return;
        }
        current.row = row;
        let [older, newer] = &self.references;
        let (forward, backward) = match coding.kind {
            Kind::B => (older.as_ref().or(newer.as_ref()), newer.as_ref()),
            _ => (newer.as_ref(), None),
        };
        let context = SliceContext {
            tables: self.tables,
            matrices: &self.matrices,
            header: coding,
            top_first: current.picture.top_first,
            second_field: current.second,
            references: [forward.map(|p| &p.frame.planes), backward.map(|p| &p.frame.planes)],
            mb_width: sequence.mb.0,
            rows,
            path: self.path,
        };
        match context.decode(&mut bits, row, &mut current.canvas) {
            Some(count) => current.done += count,
            None => current.picture.damaged = true,
        }
    }

    /// Alla delar av en bild eller halvbild har kommit.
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
            self.damaged = true; // Felet följer med till nästa I-bild.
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

    /// Visar den senaste referensen, om den inte redan är visad.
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
