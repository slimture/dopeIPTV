//! The uncompressed header (6.2 and 7.2).
use crate::video::budget::MAX_AREA;
use super::bits::Bits;
use super::frame::Format;

/// `Header::filter` when the filter is given at each block.
pub const SWITCHABLE: u8 = 4;

/// The largest picture we accept, in pixels: level 6.2 in the standard.
const MAX_SIDE: usize = 16_384;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fault {
    /// Not a picture, or a broken one.
    Broken,
    /// Correctly written, but something we do not accept.
    Unsupported(&'static str),
    /// Refers to a picture that has never come.
    MissingReference,
}

/// color_space in the standard.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum ColourSpace {
    #[default]
    Unknown,
    Bt601,
    Bt709,
    Smpte170,
    Smpte240,
    Bt2020,
    Reserved,
    Rgb,
}

impl ColourSpace {
    /// The matrix with the numbers in ITU-T H.273, or 2 when it is unknown.
    pub fn matrix(self) -> u8 {
        match self {
            Self::Unknown | Self::Reserved => 2,
            Self::Bt601 => 5,
            Self::Bt709 => 1,
            Self::Smpte170 => 6,
            Self::Smpte240 => 7,
            Self::Bt2020 => 9,
            Self::Rgb => 0,
        }
    }
}

/// Properties for a segment of the picture (6.2.11).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Segment {
    pub quant: Option<i16>,
    pub filter: Option<i16>,
    pub reference: Option<u8>,
    pub skip: bool,
}

#[derive(Debug, Clone, Default)]
pub struct Segmentation {
    pub enabled: bool,
    pub update_map: bool,
    pub temporal: bool,
    pub tree: [u8; 7],
    pub predicted: [u8; 3],
    /// The values apply as they are, and are not differences.
    pub absolute: bool,
    /// The values came in this picture.
    pub new_values: bool,
    pub segments: [Segment; 8],
}

#[derive(Debug, Clone, Default)]
pub struct LoopFilter {
    pub level: u8,
    pub sharpness: u8,
    pub deltas: bool,
    pub reference: [i8; 4],
    pub mode: [i8; 2],
    /// Which of the differences came in this picture: four bits and two.
    /// `None` when none could come.
    pub changed: Option<(u8, u8)>,
}

/// The references when a block may have two: the fixed one and the two to choose from.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Compound {
    pub fixed: u8,
    pub variable: [u8; 2],
}

#[derive(Debug, Clone)]
pub struct Header {
    pub profile: u8,
    pub key: bool,
    pub show: bool,
    pub error_resilient: bool,
    /// Only blocks that do not refer to other pictures.
    pub intra: bool,
    pub format: Format,
    pub colour: ColourSpace,
    pub full_range: bool,
    /// The size the picture is meant to be shown at.
    pub render: (u32, u32),
    /// The slots that are to get this picture, one bit each.
    pub refresh: u8,
    pub refs: [u8; 3],
    /// By reference, 0 is none.
    pub sign_bias: [bool; 4],
    pub compound: Option<Compound>,
    pub high_precision: bool,
    pub filter: u8,
    pub refresh_context: bool,
    pub parallel: bool,
    pub context: u8,
    /// reset_frame_context as it is written in the stream.
    pub reset_code: u8,
    /// All contexts (3) or only the chosen one (2) are to be reset.
    pub reset_contexts: u8,
    pub loop_filter: LoopFilter,
    pub base_quant: u8,
    pub y_dc: i8,
    pub uv_dc: i8,
    pub uv_ac: i8,
    pub lossless: bool,
    pub segmentation: Segmentation,
    /// Log2 of the number of columns and rows of tiles.
    pub tiles: (u8, u8),
    /// Where the compressed header begins, and where the rest begins.
    pub compressed: usize,
    pub payload: usize,
}

impl Header {
    /// Independent of everything before (setup_past_independence).
    pub fn independent(&self) -> bool {
        self.intra || self.error_resilient
    }

    /// The picture in 8x8 units, width and height.
    pub fn mi(&self) -> (usize, usize) {
        (self.format.width.div_ceil(8), self.format.height.div_ceil(8))
    }

    /// get_qindex for a segment (8.6.1).
    pub fn quant_index(&self, segment: usize) -> i32 {
        let base = i32::from(self.base_quant);
        match self.segmentation.segments[segment].quant.filter(|_| self.segmentation.enabled) {
            Some(value) if self.segmentation.absolute => i32::from(value).clamp(0, 255),
            Some(value) => (base + i32::from(value)).clamp(0, 255),
            None => base,
        }
    }
}

pub enum Parsed {
    Frame(Box<Header>),
    /// A picture that already exists is to be shown.
    Existing(u8),
}

/// What lives on from picture to picture.
#[derive(Default)]
pub struct State {
    loop_filter: LoopFilter,
    segmentation: Segmentation,
    colour: (ColourSpace, bool),
    /// Bit depth and subsampling from the latest independent picture.
    sampling: Option<(u8, bool, bool)>,
}

impl State {
    /// `slots` is the shape of the pictures available as references.
    pub fn parse(&mut self, data: &[u8], slots: &[Option<Format>; 8]) -> Result<Parsed, Fault> {
        let r = &mut Bits::new(data);
        if r.read(2) != 2 {
            return Err(Fault::Broken);
        }
        let profile = r.read(1) | r.read(1) << 1;
        if profile == 3 && r.bit() {
            return Err(Fault::Unsupported("unknown profile"));
        }
        if r.bit() {
            let slot = r.read(3) as u8;
            return if r.overrun() { Err(Fault::Broken) } else { Ok(Parsed::Existing(slot)) };
        }
        let key = !r.bit();
        let show = r.bit();
        let error_resilient = r.bit();
        let mut intra = key;
        let mut reset_contexts = 3;
        let mut refresh = 0xff;
        let mut refs = [0; 3];
        let mut sign_bias = [false; 4];
        let mut high_precision = false;
        let mut filter = 0;
        let (width, height, render);
        if key {
            sync(r)?;
            self.colour_config(r, profile)?;
            (width, height) = size(r);
            render = render_size(r, width, height);
        } else {
            intra = !show && r.bit();
            reset_contexts = if error_resilient { 3 } else { r.read(2) as u8 };
            if intra {
                sync(r)?;
                if profile > 0 {
                    self.colour_config(r, profile)?;
                } else {
                    self.colour = (ColourSpace::Bt601, false);
                    self.sampling = Some((8, true, true));
                }
                refresh = r.read(8) as u8;
                (width, height) = size(r);
                render = render_size(r, width, height);
            } else {
                refresh = r.read(8) as u8;
                for i in 0..3 {
                    refs[i] = r.read(3) as u8;
                    sign_bias[i + 1] = r.bit();
                }
                let mut found = None;
                for slot in refs {
                    if r.bit() {
                        found = Some(slots[usize::from(slot)].ok_or(Fault::MissingReference)?);
                        break;
                    }
                }
                (width, height) = found.map_or_else(|| size(r), |f| (f.width, f.height));
                render = render_size(r, width, height);
                high_precision = r.bit();
                filter = if r.bit() { SWITCHABLE } else { [1, 0, 2, 3][r.read(2) as usize] };
            }
        }
        let (refresh_context, parallel) = if error_resilient { (false, true) } else { (r.bit(), r.bit()) };
        let mut context = r.read(2) as u8;
        if intra || error_resilient {
            self.segmentation = Segmentation::default();
            // Then there are no blocks with two references either.
            sign_bias = [false; 4];
            self.loop_filter = LoopFilter { deltas: true, reference: [1, 0, -1, -1], ..LoopFilter::default() };
        }
        let saved = context;
        if intra || error_resilient {
            context = 0;
        }
        self.loop_filter(r);
        let base_quant = r.read(8) as u8;
        let mut delta = || if r.bit() { r.signed(4) as i8 } else { 0 };
        let (y_dc, uv_dc, uv_ac) = (delta(), delta(), delta());
        self.segmentation(r);
        if width > MAX_SIDE || height > MAX_SIDE || width * height > MAX_AREA {
            return Err(Fault::Unsupported("too large a picture"));
        }
        let columns = width.div_ceil(64);
        let mut tile_columns = 0;
        while 64 << tile_columns < columns {
            tile_columns += 1;
        }
        while columns >> (tile_columns + 1) >= 4 && r.bit() {
            tile_columns += 1;
        }
        let tile_rows = if r.bit() { 1 + r.read(1) as u8 } else { 0 };
        let compressed_size = r.read(16) as usize;
        let compressed = r.bytes();
        let payload = compressed + compressed_size;
        if r.overrun() || compressed_size == 0 || payload >= data.len() || tile_columns > 6 {
            return Err(Fault::Broken);
        }
        let (depth, sx, sy) = self.sampling.ok_or(Fault::MissingReference)?;
        let format = Format { width, height, depth, sx: sx.into(), sy: sy.into() };
        if !intra {
            // All three must exist and have the same kind of pixels (7.2).
            for slot in refs {
                let reference = slots[usize::from(slot)].ok_or(Fault::MissingReference)?;
                if (reference.depth, reference.sx, reference.sy) != (format.depth, format.sx, format.sy) {
                    return Err(Fault::Broken);
                }
            }
            if !refs.iter().any(|&slot| slots[usize::from(slot)].is_some_and(|reference| format.can_use(&reference))) {
                return Err(Fault::Broken);
            }
        }
        let compound = (!intra).then(|| compound(&sign_bias)).flatten();
        Ok(Parsed::Frame(Box::new(Header {
            profile: profile as u8,
            key,
            show,
            error_resilient,
            intra,
            format,
            colour: self.colour.0,
            full_range: self.colour.1,
            render,
            refresh,
            refs,
            sign_bias,
            compound,
            high_precision,
            filter,
            refresh_context,
            parallel,
            context,
            reset_code: if key || error_resilient { 0 } else { reset_contexts },
            reset_contexts: match reset_contexts {
                3 if intra || error_resilient => 0xf,
                2 if intra => 1 << saved,
                _ => 0,
            },
            loop_filter: self.loop_filter.clone(),
            base_quant,
            y_dc,
            uv_dc,
            uv_ac,
            lossless: base_quant == 0 && y_dc == 0 && uv_dc == 0 && uv_ac == 0,
            segmentation: self.segmentation.clone(),
            tiles: (tile_columns, tile_rows),
            compressed,
            payload,
        })))
    }

    /// 6.2.2
    fn colour_config(&mut self, r: &mut Bits, profile: u32) -> Result<(), Fault> {
        let depth = if profile < 2 {
            8
        } else if r.bit() {
            12
        } else {
            10
        };
        use ColourSpace::*;
        let space = [Unknown, Bt601, Bt709, Smpte170, Smpte240, Bt2020, Reserved, Rgb][r.read(3) as usize];
        let odd = profile & 1 != 0;
        let (mut range, mut sx, mut sy) = (true, false, false);
        if space != Rgb {
            range = r.bit();
            (sx, sy) = if odd { (r.bit(), r.bit()) } else { (true, true) };
            if odd && sx && sy {
                return Err(Fault::Broken);
            }
        } else if !odd {
            return Err(Fault::Broken);
        }
        if odd && r.bit() {
            return Err(Fault::Unsupported("reserved bit"));
        }
        self.colour = (space, range);
        self.sampling = Some((depth, sx, sy));
        Ok(())
    }

    /// 6.2.8
    fn loop_filter(&mut self, r: &mut Bits) {
        let f = &mut self.loop_filter;
        f.level = r.read(6) as u8;
        f.sharpness = r.read(3) as u8;
        f.deltas = r.bit();
        f.changed = None;
        if f.deltas && r.bit() {
            let mut changed = 0;
            for (i, delta) in f.reference.iter_mut().chain(&mut f.mode).enumerate() {
                if r.bit() {
                    *delta = r.signed(6) as i8;
                    changed |= 1 << i;
                }
            }
            f.changed = Some((changed & 15, changed >> 4));
        }
    }

    /// 6.2.11
    fn segmentation(&mut self, r: &mut Bits) {
        let s = &mut self.segmentation;
        s.enabled = r.bit();
        s.update_map = false;
        s.temporal = false;
        s.new_values = false;
        if !s.enabled {
            return;
        }
        let prob = |r: &mut Bits| if r.bit() { r.read(8) as u8 } else { 255 };
        s.update_map = r.bit();
        if s.update_map {
            s.tree.fill_with(|| prob(r));
            s.temporal = r.bit();
            s.predicted.fill_with(|| if s.temporal { prob(r) } else { 255 });
        }
        if r.bit() {
            s.new_values = true;
            s.absolute = r.bit();
            for segment in &mut s.segments {
                *segment = Segment {
                    quant: r.bit().then(|| r.signed(8) as i16),
                    filter: r.bit().then(|| r.signed(6) as i16),
                    reference: r.bit().then(|| r.read(2) as u8),
                    skip: r.bit(),
                };
            }
        }
    }
}

fn sync(r: &mut Bits) -> Result<(), Fault> {
    if r.read(24) == 0x49_83_42 { Ok(()) } else { Err(Fault::Broken) }
}

fn size(r: &mut Bits) -> (usize, usize) {
    (r.read(16) as usize + 1, r.read(16) as usize + 1)
}

fn render_size(r: &mut Bits, width: usize, height: usize) -> (u32, u32) {
    let (w, h) = if r.bit() { size(r) } else { (width, height) };
    (w as u32, h as u32)
}

/// 6.3.18
fn compound(bias: &[bool; 4]) -> Option<Compound> {
    let [_, last, golden, altref] = *bias;
    if last == golden && last == altref {
        None
    } else if last == golden {
        Some(Compound { fixed: 3, variable: [1, 2] })
    } else if last == altref {
        Some(Compound { fixed: 2, variable: [1, 3] })
    } else {
        Some(Compound { fixed: 1, variable: [2, 3] })
    }
}
