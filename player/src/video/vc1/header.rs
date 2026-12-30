//! What comes before the macroblocks: the sequence, the entry point and the picture.
use super::vlc::short;
use crate::demux::ColourInfo;
use crate::video::budget;
use crate::video::mpeg2::bits::Bits;

/// What applies to the whole film, or until the next entry point.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Sequence {
    pub advanced: bool,
    pub simple: bool,
    pub width: usize,
    pub height: usize,
    /// The largest size that may come, which applies when the entry point says nothing.
    most: (usize, usize),
    pub loop_filter: bool,
    pub multires: bool,
    pub fast_chroma: bool,
    pub extended: bool,
    pub extended_difference: bool,
    pub dquant: u32,
    pub variable: bool,
    pub overlap: bool,
    pub sync: bool,
    pub range_reduction: bool,
    pub b_frames: bool,
    pub quantizer: u32,
    interpolated: bool,
    /// From an encoder that is older than the standard.
    pub early: bool,
    pub interlaced: bool,
    segmented: bool,
    pulldown: bool,
    counter: bool,
    postproc: bool,
    pan_scan: bool,
    pub distance: bool,
    /// The number of buffer values that follow in the entry point.
    buckets: Option<u32>,
    /// How much the luma and the chroma are to be expanded when the picture is done.
    pub range: [Option<u32>; 2],
    pub aspect: Option<(u32, u32)>,
    pub rate: Option<(u32, u32)>,
    pub colour: Option<ColourInfo>,
    /// An entry point has arrived.
    pub entered: bool,
}

const ASPECTS: [(u32, u32); 13] = [
    (1, 1), (12, 11), (10, 11), (16, 11), (40, 33), (24, 11), (20, 11), (32, 11), (80, 33), (18, 11), (15, 11), (64, 33), (160, 99),
];

impl Sequence {
    /// Simple and Main: the description is in the container (annex J).
    pub fn windows(width: usize, height: usize, data: &[u8]) -> Option<Self> {
        if data.len() < 4 || width > 8192 || height > 8192 || !budget::is_size(width, height) {
            return None;
        }
        let bits = &mut Bits::new(data);
        let profile = bits.take(4);
        if profile != 0 && profile != 4 {
            return None;
        }
        bits.skip(8);
        let mut this = Self { simple: profile == 0, width, height, entered: true, ..Self::default() };
        this.loop_filter = bits.flag();
        bits.skip(1);
        this.multires = bits.flag();
        bits.skip(1);
        this.fast_chroma = bits.flag();
        this.extended = bits.flag();
        this.dquant = bits.take(2);
        this.variable = bits.flag();
        bits.skip(1);
        this.overlap = bits.flag();
        this.sync = bits.flag();
        this.range_reduction = bits.flag();
        this.b_frames = bits.take(3) > 0;
        this.quantizer = bits.take(2);
        this.interpolated = bits.flag();
        this.early = !bits.flag();
        Some(this)
    }

    /// Advanced: table 3.
    pub fn parse(bits: &mut Bits) -> Option<Self> {
        if bits.take(2) != 3 {
            return None;
        }
        bits.skip(3);
        if bits.take(2) != 1 {
            return None;
        }
        bits.skip(8);
        let mut this = Self { advanced: true, b_frames: true, ..Self::default() };
        this.postproc = bits.flag();
        let mut size = || 2 * bits.take(12) as usize + 2;
        this.most = (size(), size());
        (this.width, this.height) = this.most;
        this.pulldown = bits.flag();
        this.interlaced = bits.flag();
        this.counter = bits.flag();
        this.interpolated = bits.flag();
        bits.skip(1);
        this.segmented = bits.flag();
        if bits.flag() {
            let shown = (bits.take(14) + 1, bits.take(14) + 1);
            if bits.flag() {
                this.aspect = match bits.take(4) {
                    n @ 1..=13 => Some(ASPECTS[n as usize - 1]),
                    15 => Some((bits.take(8) + 1, bits.take(8) + 1)),
                    _ => None,
                };
            } else if shown.0 > 1 && shown.1 > 1 {
                // The picture is to fill the stated area.
                this.aspect = Some((shown.0 * this.height as u32, shown.1 * this.width as u32));
            }
            if bits.flag() {
                this.rate = if bits.flag() {
                    Some((bits.take(16) + 1, 32))
                } else {
                    let over = [0, 24, 25, 30, 50, 60, 48, 72].get(bits.take(8) as usize).copied().unwrap_or(0) * 1000;
                    let under = [0, 1000, 1001].get(bits.take(4) as usize).copied().unwrap_or(0);
                    (over > 0 && under > 0).then_some((over, under))
                };
            }
            if bits.flag() {
                let mut code = || bits.take(8) as u8;
                this.colour = Some(ColourInfo { primaries: code(), transfer: code(), matrix: code(), ..ColourInfo::default() });
            }
        }
        if bits.flag() {
            let count = bits.take(5);
            bits.skip(8);
            (0..count).for_each(|_| bits.skip(32));
            this.buckets = Some(count);
        }
        (!bits.overrun()).then_some(this)
    }

    /// The entry point: table 14. False when it is broken.
    pub fn enter(&mut self, bits: &mut Bits) -> bool {
        let mut this = self.clone();
        bits.skip(2);
        this.pan_scan = bits.flag();
        this.distance = bits.flag();
        this.loop_filter = bits.flag();
        this.fast_chroma = bits.flag();
        this.extended = bits.flag();
        this.dquant = bits.take(2);
        this.variable = bits.flag();
        this.overlap = bits.flag();
        this.quantizer = bits.take(2);
        (0..this.buckets.unwrap_or(0)).for_each(|_| bits.skip(8));
        (this.width, this.height) = this.most;
        if bits.flag() {
            let mut size = || 2 * bits.take(12) as usize + 2;
            (this.width, this.height) = (size(), size());
        }
        this.extended_difference = this.extended && bits.flag();
        this.range = std::array::from_fn(|_| bits.flag().then(|| bits.take(3)));
        this.entered = true;
        let fine = !bits.overrun() && budget::is_size(this.width, this.height);
        if fine {
            *self = this;
        }
        fine
    }

    /// The same sequence header, regardless of what the entry point has said since.
    pub fn like(&self, new: &Self) -> bool {
        let told = |s: &Self| {
            let on = (s.interlaced, s.segmented, s.pulldown, s.counter, s.postproc, s.interpolated);
            (s.advanced, s.most, on, s.buckets, s.aspect, s.rate, s.colour)
        };
        told(self) == told(new)
    }

    pub fn mbs(&self) -> (usize, usize) {
        (self.width.div_ceil(16), self.height.div_ceil(16))
    }

    /// The macroblocks in a field.
    pub fn field_mbs(&self) -> (usize, usize) {
        (self.width.div_ceil(16), self.height.div_ceil(32))
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Kind {
    #[default]
    I,
    P,
    B,
    /// Like an I picture, but no other refers to it.
    BI,
    /// The previous one once more.
    Skipped,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Mode {
    #[default]
    Progressive,
    /// The whole picture at once, with lines from two points in time.
    Frame,
    Fields,
}

/// One number per macroblock, given for the whole picture or in each macroblock.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub enum BitPlane {
    #[default]
    None,
    Raw,
    Known(Vec<bool>),
}

impl BitPlane {
    /// 8.7.
    fn parse(bits: &mut Bits, (width, height): (usize, usize)) -> Option<Self> {
        let invert = bits.flag();
        let mode = short(bits, &[("10", 0), ("11", 1), ("010", 2), ("011", 3), ("001", 4), ("0001", 5), ("0000", 6)])?;
        if mode == 6 {
            return Some(Self::Raw);
        }
        let mut plane = vec![false; width * height];
        match mode {
            0 | 4 => {
                let odd = plane.len() % 2;
                if odd == 1 {
                    plane[0] = bits.flag();
                }
                for pair in plane[odd..].chunks_exact_mut(2) {
                    if bits.flag() {
                        (pair[0], pair[1]) = if bits.flag() { (true, true) } else if bits.flag() { (false, true) } else { (true, false) };
                    }
                }
            }
            1 | 5 => {
                let mut tile = |x: usize, y: usize, wide: usize, high: usize| {
                    debug_assert!(wide * high == 6);
                    let six = six(bits)?;
                    for n in 0..6 {
                        plane[(y + n / wide) * width + x + n % wide] = six >> n & 1 != 0;
                    }
                    Some(())
                };
                let (left, top) = if height.is_multiple_of(3) && !width.is_multiple_of(3) {
                    for y in (0..height).step_by(3) {
                        for x in (width % 2..width).step_by(2) {
                            tile(x, y, 2, 3)?;
                        }
                    }
                    (width % 2, 0)
                } else {
                    for y in (height % 2..height).step_by(2) {
                        for x in (width % 3..width).step_by(3) {
                            tile(x, y, 3, 2)?;
                        }
                    }
                    (width % 3, height % 2)
                };
                (0..left).for_each(|x| column(bits, &mut plane, width, x, 0));
                if top == 1 {
                    row(bits, &mut plane[left..width]);
                }
            }
            2 => plane.chunks_exact_mut(width).for_each(|line| row(bits, line)),
            _ => (0..width).for_each(|x| column(bits, &mut plane, width, x, 0)),
        }
        if mode >= 4 {
            for at in 0..plane.len() {
                let (x, y) = (at % width, at / width);
                let left = (x > 0).then(|| plane[at - 1]);
                let above = (y > 0).then(|| plane[at - width]);
                let guess = match (left, above) {
                    (None, None) => invert,
                    (Some(left), Some(above)) if left != above => invert,
                    (Some(left), None) => left,
                    (_, Some(above)) => above,
                };
                plane[at] ^= guess;
            }
        } else if invert {
            plane.iter_mut().for_each(|b| *b = !*b);
        }
        (!bits.overrun()).then_some(Self::Known(plane))
    }

    #[inline]
    pub fn at(&self, bits: &mut Bits, index: usize) -> bool {
        match self {
            Self::None => false,
            Self::Raw => bits.flag(),
            Self::Known(plane) => plane[index],
        }
    }
}

fn row(bits: &mut Bits, line: &mut [bool]) {
    if bits.flag() {
        line.iter_mut().for_each(|b| *b = bits.flag());
    }
}

fn column(bits: &mut Bits, plane: &mut [bool], width: usize, x: usize, from: usize) {
    if bits.flag() {
        plane.iter_mut().skip(from * width + x).step_by(width).for_each(|b| *b = bits.flag());
    }
}

/// Six numbers at once (table 81).
fn six(bits: &mut Bits) -> Option<u32> {
    if bits.peek(4) != 1 {
        return few(bits);
    }
    bits.skip(4);
    if bits.flag() {
        // More than half are set: the same codeword as for those that are not.
        return few(bits).map(|k| k ^ 63);
    }
    let low = bits.take(5);
    match low.count_ones() {
        3 => Some(low),
        2 => Some(low | 32),
        _ => None,
    }
}

/// At most two of the six are set.
fn few(bits: &mut Bits) -> Option<u32> {
    if bits.flag() {
        return Some(0);
    }
    match bits.take(3) {
        0 => {
            let place = bits.take(4) as usize;
            (0..64u32).filter(|k| k.count_ones() == 2).nth(place)
        }
        1 => None,
        n => Some(1 << (n - 2)),
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Vectors {
    /// One per macroblock, in half steps between the pixels, with the simple filter.
    HalfBilinear,
    Half,
    #[default]
    One,
    /// One or four.
    Mixed,
}

impl Vectors {
    pub fn half(self) -> bool {
        matches!(self, Self::Half | Self::HalfBilinear)
    }
}

/// Which macroblocks have a different quantization from the picture.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Quants {
    #[default]
    Same,
    /// Those at the edges: left, top, right and bottom.
    Edges([bool; 4]),
    /// One of two, given in each macroblock.
    Either,
    /// Given in each macroblock.
    Any,
}

/// The picture header, with everything that is the same for the whole picture.
#[derive(Debug, Clone, Default)]
pub struct Head {
    pub mode: Mode,
    pub kind: Kind,
    pub reduced: bool,
    pub quant: u32,
    pub index: u32,
    pub half_step: bool,
    pub uniform: bool,
    pub range: usize,
    /// Half the width and half the height.
    pub small: (bool, bool),
    pub rounding: i32,
    pub top_first: bool,
    pub repeat_first: bool,
    pub fraction: (u32, u32),
    /// The types of the two fields.
    pub pair: [Kind; 2],
    pub vectors: Vectors,
    /// Scale and shift for the luma in the picture it refers to: even and odd lines.
    pub fade: [Option<(u32, u32)>; 2],
    pub four: BitPlane,
    pub skip: BitPlane,
    pub direct: BitPlane,
    pub predict: BitPlane,
    /// Which macroblocks are smoothed against each other when the quantization is low.
    pub overlaps: Overlaps,
    pub vector_table: usize,
    pub pattern_table: usize,
    pub quants: Quants,
    pub other_quant: u32,
    /// How the blocks are split, if it is the same in the whole picture.
    pub transform: Option<u32>,
    /// Which tables the coefficients have, in the chroma and the luma.
    pub sets: [usize; 2],
    pub dc: usize,
    // Only when interlaced.
    /// The second of two fields, and whether it has the odd lines.
    pub second: bool,
    pub odd: bool,
    /// The field fetches from two others. Otherwise `far` says that it is the
    /// farther one of them.
    pub two: bool,
    pub far: bool,
    /// The number of pictures to the one it refers to.
    pub distance: u32,
    /// The motion differences are larger, horizontally and vertically.
    pub longer: [bool; 2],
    pub mode_table: usize,
    pub two_table: usize,
    pub four_table: usize,
    /// There can be four motions in a macroblock.
    pub fours: bool,
    pub forward: BitPlane,
    /// Which macroblocks have the lines of the fields in separate blocks.
    pub fields: BitPlane,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub enum Overlaps {
    #[default]
    None,
    All,
    Some(BitPlane),
}

/// Table 35.
const KINDS: [(&str, Kind); 5] = [("0", Kind::P), ("10", Kind::B), ("110", Kind::I), ("1110", Kind::BI), ("1111", Kind::Skipped)];

/// Table 36.
const IMPLICIT: [u8; 32] =
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 27, 29, 31];

impl Head {
    /// Only what type the picture is, from the first bits. For two fields,
    /// the type that applies to both.
    pub fn kind(seq: &Sequence, bits: &mut Bits) -> Option<Kind> {
        if !seq.advanced {
            bits.skip(2 + u32::from(seq.interpolated) + u32::from(seq.range_reduction));
            return Some(if bits.flag() {
                Kind::P
            } else if !seq.b_frames || bits.flag() {
                Kind::I
            } else {
                Kind::B
            });
        }
        if seq.interlaced && bits.flag() && bits.flag() {
            return Some(match bits.take(3) {
                0 | 1 => Kind::I,
                2 | 3 => Kind::P,
                _ => Kind::B,
            });
        }
        short(bits, &KINDS)
    }

    /// Simple and Main: tables 16, 17, 19 and 21.
    pub fn windows(seq: &Sequence, bits: &mut Bits) -> Option<Self> {
        let mut this = Self { top_first: true, ..Self::default() };
        if seq.interpolated {
            bits.skip(1);
        }
        bits.skip(2);
        this.reduced = seq.range_reduction && bits.flag();
        this.kind = if bits.flag() {
            Kind::P
        } else if !seq.b_frames || bits.flag() {
            Kind::I
        } else {
            Kind::B
        };
        if this.kind == Kind::B {
            match fraction(bits)? {
                (0, _) => this.kind = Kind::BI,
                told => this.fraction = told,
            }
        }
        if matches!(this.kind, Kind::I | Kind::BI) {
            bits.skip(7);
        }
        this.quantiser(seq, bits)?;
        if seq.extended {
            this.range = range(bits);
        }
        if seq.multires && matches!(this.kind, Kind::I | Kind::P) {
            let code = bits.take(2);
            this.small = (code & 1 != 0, code & 2 != 0);
        }
        let mbs = Self::size(seq, this.small).1;
        this.rest(seq, bits, mbs)?;
        (!bits.overrun()).then_some(this)
    }

    /// The picture's size when it is reduced, and how many macroblocks that makes.
    pub fn size(seq: &Sequence, small: (bool, bool)) -> ((usize, usize), (usize, usize)) {
        let one = |size: usize, small: bool| if small { (size.div_ceil(2), (size.div_ceil(16) * 8).div_ceil(16)) } else { (size, size.div_ceil(16)) };
        let (w, h) = (one(seq.width, small.0), one(seq.height, small.1));
        ((w.0, h.0), (w.1, h.1))
    }

    /// Advanced: tables 18, 20, 22 and 23.
    pub fn advanced(seq: &Sequence, bits: &mut Bits) -> Option<Self> {
        let mut this = Self { top_first: true, ..Self::default() };
        if seq.interlaced && bits.flag() {
            this.mode = if bits.flag() { Mode::Fields } else { Mode::Frame };
        }
        let mut pair = 0;
        if this.mode == Mode::Fields {
            pair = bits.take(3);
        } else {
            this.kind = short(bits, &KINDS)?;
        }
        if seq.counter && this.kind != Kind::Skipped {
            bits.skip(8);
        }
        this.shown(seq, bits);
        if this.kind == Kind::Skipped {
            return Some(this);
        }
        this.rounding = i32::from(bits.flag());
        if seq.interlaced {
            bits.skip(1);
        }
        if this.mode == Mode::Fields {
            // Tables 105 and 85.
            if pair < 4 {
                if seq.distance {
                    this.distance = match bits.take(2) {
                        3 => 3 + (0..14).find(|_| !bits.flag())?,
                        n => n,
                    };
                }
            } else {
                this.fraction = fraction(bits).filter(|f| f.0 > 0)?;
            }
            this.kind = if pair < 4 { Kind::I } else { Kind::BI };
            this.pair = [pair & 2 != 0, pair & 1 != 0].map(|on| match (pair < 4, on) {
                (true, false) => Kind::I,
                (true, true) => Kind::P,
                (false, false) => Kind::B,
                (false, true) => Kind::BI,
            });
            return (!bits.overrun()).then_some(this);
        }
        if seq.interpolated && this.mode == Mode::Progressive {
            bits.skip(1);
        }
        if this.kind == Kind::B && this.mode == Mode::Progressive {
            this.fraction = fraction(bits).filter(|f| f.0 > 0)?;
        }
        this.quantiser(seq, bits)?;
        if seq.postproc {
            bits.skip(2);
        }
        if this.kind == Kind::B && this.mode == Mode::Frame {
            this.fraction = fraction(bits).filter(|f| f.0 > 0)?;
        }
        if matches!(this.kind, Kind::P | Kind::B) {
            this.reach(seq, bits);
        }
        if this.mode == Mode::Frame {
            this.woven(seq, bits)?;
        } else {
            this.rest(seq, bits, seq.mbs())?;
        }
        (!bits.overrun()).then_some(this)
    }

    /// One field's own header, after the common one: tables 87 to 89.
    pub fn field(&self, seq: &Sequence, bits: &mut Bits, second: bool) -> Option<Self> {
        let mut this = Self { kind: self.pair[usize::from(second)], second, odd: second == self.top_first, ..self.clone() };
        let mbs = seq.field_mbs();
        this.quantiser(seq, bits)?;
        if seq.postproc {
            bits.skip(2);
        }
        if matches!(this.kind, Kind::I | Kind::BI) {
            this.rest(seq, bits, mbs)?;
            return (!bits.overrun()).then_some(this);
        }
        this.two = true;
        if this.kind == Kind::P {
            this.smooth(seq);
            this.two = bits.flag();
            this.far = !this.two && bits.flag();
        }
        this.reach(seq, bits);
        this.vectors(bits)?;
        this.fours = this.vectors == Vectors::Mixed;
        if this.kind == Kind::B {
            this.forward = BitPlane::parse(bits, mbs)?;
        }
        this.mode_table = bits.take(3) as usize;
        this.vector_table = bits.take(if this.two { 3 } else { 2 }) as usize;
        this.pattern_table = bits.take(3) as usize;
        if this.fours {
            this.four_table = bits.take(2) as usize;
        }
        this.last(seq, bits)?;
        (!bits.overrun()).then_some(this)
    }

    /// How far the motion and the differences in it reach.
    fn reach(&mut self, seq: &Sequence, bits: &mut Bits) {
        if seq.extended {
            self.range = range(bits);
        }
        if self.mode != Mode::Progressive && seq.extended_difference {
            // Table 97.
            self.longer = match (0..3).find(|_| !bits.flag()) {
                Some(0) => [false; 2],
                Some(1) => [true, false],
                Some(_) => [false, true],
                None => [true; 2],
            };
        }
    }

    /// A frame with lines from two points in time: tables 82 to 84.
    fn woven(&mut self, seq: &Sequence, bits: &mut Bits) -> Option<()> {
        let mbs = seq.mbs();
        if matches!(self.kind, Kind::I | Kind::BI) {
            self.fields = BitPlane::parse(bits, mbs)?;
            return self.rest(seq, bits, mbs);
        }
        if self.kind == Kind::P {
            self.smooth(seq);
            self.fours = bits.flag();
        }
        if bits.flag() {
            self.fade = [Some((bits.take(6), bits.take(6))); 2];
        }
        if self.kind == Kind::B {
            self.direct = BitPlane::parse(bits, mbs)?;
        }
        self.skip = BitPlane::parse(bits, mbs)?;
        self.mode_table = bits.take(2) as usize;
        self.vector_table = bits.take(2) as usize;
        self.pattern_table = bits.take(3) as usize;
        self.two_table = bits.take(2) as usize;
        if self.fours || self.kind == Kind::B {
            self.four_table = bits.take(2) as usize;
        }
        self.last(seq, bits)
    }

    /// The end of the header in pictures with motion.
    fn last(&mut self, seq: &Sequence, bits: &mut Bits) -> Option<()> {
        self.differences(seq, bits)?;
        self.transforms(seq, bits);
        self.sets = [set(bits); 2];
        self.dc = usize::from(bits.flag());
        Some(())
    }

    /// How the picture is to be shown.
    fn shown(&mut self, seq: &Sequence, bits: &mut Bits) {
        let mut windows = 1;
        if !seq.interlaced || seq.segmented {
            if seq.pulldown {
                windows += bits.take(2);
            }
        } else {
            windows = 2;
            if seq.pulldown {
                self.top_first = bits.flag();
                self.repeat_first = bits.flag();
                windows += u32::from(self.repeat_first);
            }
        }
        if seq.pan_scan && bits.flag() {
            (0..windows).for_each(|_| bits.skip(64));
        }
    }

    fn quantiser(&mut self, seq: &Sequence, bits: &mut Bits) -> Option<()> {
        self.index = bits.take(5);
        if self.index == 0 {
            return None;
        }
        self.half_step = self.index <= 8 && bits.flag();
        self.uniform = match seq.quantizer {
            0 => self.index <= 8,
            1 => bits.flag(),
            2 => false,
            _ => true,
        };
        self.quant = if seq.quantizer == 0 { IMPLICIT[self.index as usize].into() } else { self.index };
        Some(())
    }

    /// What is the same in all profiles, in pictures without lines from two points in time.
    fn rest(&mut self, seq: &Sequence, bits: &mut Bits, mbs: (usize, usize)) -> Option<()> {
        if matches!(self.kind, Kind::I | Kind::BI) {
            if seq.advanced {
                self.predict = BitPlane::parse(bits, mbs)?;
                self.conditional(seq, bits, mbs)?;
            } else {
                self.predict = BitPlane::Raw;
                self.smooth(seq);
            }
            self.sets = [set(bits), set(bits)];
            self.dc = usize::from(bits.flag());
            if seq.advanced {
                self.differences(seq, bits)?;
            }
            return Some(());
        }
        if self.kind == Kind::B {
            self.vectors = if bits.flag() { Vectors::One } else { Vectors::HalfBilinear };
            self.direct = BitPlane::parse(bits, mbs)?;
        } else {
            self.smooth(seq);
            self.vectors(bits)?;
            if self.vectors == Vectors::Mixed {
                self.four = BitPlane::parse(bits, mbs)?;
            }
        }
        self.skip = BitPlane::parse(bits, mbs)?;
        self.vector_table = bits.take(2) as usize;
        self.pattern_table = bits.take(2) as usize;
        self.last(seq, bits)
    }

    fn smooth(&mut self, seq: &Sequence) {
        if seq.overlap && self.quant >= 9 {
            self.overlaps = Overlaps::All;
        }
    }

    pub(super) fn conditional(&mut self, seq: &Sequence, bits: &mut Bits, mbs: (usize, usize)) -> Option<()> {
        self.smooth(seq);
        if seq.overlap && self.quant <= 8 && bits.flag() {
            self.overlaps = if bits.flag() { Overlaps::Some(BitPlane::parse(bits, mbs)?) } else { Overlaps::All };
        }
        Some(())
    }

    fn transforms(&mut self, seq: &Sequence, bits: &mut Bits) {
        self.transform = if !seq.variable {
            Some(0)
        } else {
            bits.flag().then(|| bits.take(2))
        };
    }

    /// Tables 46 to 50.
    fn vectors(&mut self, bits: &mut Bits) -> Option<()> {
        let order = if self.quant > 12 {
            [Vectors::HalfBilinear, Vectors::One, Vectors::Half, Vectors::Mixed]
        } else {
            [Vectors::One, Vectors::Mixed, Vectors::Half, Vectors::HalfBilinear]
        };
        let ones = |bits: &mut Bits| (0..3).find(|_| bits.flag()).unwrap_or(3);
        let mut mode = ones(bits);
        if mode == 3 && self.kind == Kind::P && bits.flag() {
            mode = ones(bits);
            // Table 109.
            let which = match self.mode {
                Mode::Fields if !bits.flag() => if bits.flag() { [false, true] } else { [true, false] },
                _ => [true; 2],
            };
            let mut told = || Some((bits.take(6), bits.take(6)));
            let first = told();
            let second = if self.mode == Mode::Fields && which == [true; 2] { told() } else { first };
            self.fade = [first.filter(|_| which[0]), second.filter(|_| which[1])];
        }
        self.vectors = order[mode];
        Some(())
    }

    /// Table 24.
    fn differences(&mut self, seq: &Sequence, bits: &mut Bits) -> Option<()> {
        self.quants = match seq.dquant {
            0 => return Some(()),
            2 => Quants::Edges([true; 4]),
            _ if !bits.flag() => return Some(()),
            _ => match bits.take(2) {
                0 => Quants::Edges([true; 4]),
                1 => {
                    let first = bits.take(2) as usize;
                    Quants::Edges(std::array::from_fn(|n| n == first || n == (first + 1) % 4))
                }
                2 => {
                    let only = bits.take(2) as usize;
                    Quants::Edges(std::array::from_fn(|n| n == only))
                }
                _ if bits.flag() => Quants::Either,
                _ => {
                    self.quants = Quants::Any;
                    return Some(());
                }
            },
        };
        self.other_quant = match bits.take(3) {
            7 => bits.take(5),
            n => self.quant + n + 1,
        };
        (1..32).contains(&self.other_quant).then_some(())
    }

    /// The quantization can differ between macroblocks.
    pub fn varies(&self) -> bool {
        self.quants != Quants::Same
    }
}

/// Table 39.
fn set(bits: &mut Bits) -> usize {
    if bits.flag() { 1 + usize::from(bits.flag()) } else { 0 }
}

/// How far the motion reaches (table 37).
fn range(bits: &mut Bits) -> usize {
    (0..3).find(|_| !bits.flag()).unwrap_or(3)
}

/// How far between the pictures it refers to a B picture is (table 40). Zero
/// is a picture that does not refer to any.
fn fraction(bits: &mut Bits) -> Option<(u32, u32)> {
    const SHORT: [(u32, u32); 7] = [(1, 2), (1, 3), (2, 3), (1, 4), (3, 4), (1, 5), (2, 5)];
    const LONG: [(u32, u32); 14] =
        [(3, 5), (4, 5), (1, 6), (5, 6), (1, 7), (2, 7), (3, 7), (4, 7), (5, 7), (6, 7), (1, 8), (3, 8), (5, 8), (7, 8)];
    match bits.take(3) {
        7 => match bits.take(4) {
            15 => Some((0, 1)),
            n => LONG.get(n as usize).copied(),
        },
        n => Some(SHORT[n as usize]),
    }
}
