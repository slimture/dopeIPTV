//! A finished picture: what the pixels mean, and where they are.
use super::dolby::Dolby;
use crate::demux::{ColourInfo, Mastering};
use std::any::Any;
use std::fmt;
use std::io::Write;
use std::sync::Arc;

/// A plane of our own in memory.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Plane<T = u8> {
    pub data: Vec<T>,
    pub stride: usize,
}

/// The pixels in a plane.
#[derive(Debug, Clone, Copy)]
pub enum Samples<'a> {
    U8(&'a [u8]),
    /// The values are in the low bits.
    U16(&'a [u16]),
}

/// A plane to read, or a part of it.
#[derive(Debug, Clone, Copy)]
pub struct View<'a> {
    pub samples: Samples<'a>,
    /// The distance between the rows, in pixels.
    pub stride: usize,
    pub width: usize,
    pub height: usize,
}

impl<'a> View<'a> {
    /// The same plane but only the window, as far as the plane reaches.
    fn window(self, (x, y): (usize, usize), (width, height): (usize, usize)) -> Self {
        let (width, height) = (width.min(self.width.saturating_sub(x)), height.min(self.height.saturating_sub(y)));
        let from = if width == 0 || height == 0 { 0 } else { y * self.stride + x };
        let samples = match self.samples {
            Samples::U8(s) => Samples::U8(&s[from..]),
            Samples::U16(s) => Samples::U16(&s[from..]),
        };
        View { samples, width, height, ..self }
    }
}

/// Whoever owns the pixels, usually the decoder. It takes back its memory when nobody holds the
/// picture any longer, so that nothing has to be copied.
pub trait Memory: Send + Sync {
    /// The whole plane. The chroma planes are empty in a monochrome picture.
    fn plane(&self, index: usize) -> View<'_>;
}

/// A surface on the GPU. `plane` fetches it the first time, and then remembers it.
pub trait Card: Memory {
    /// So that a renderer can see whether it is a kind of surface it can accept.
    fn any(&self) -> &dyn Any;

    /// This many finished pictures may wait in advance without the decoder running out.
    fn spare(&self) -> usize {
        0
    }

    /// The picture has reached the screen, for those that draw in the window themselves.
    fn present(&self) {}

    /// True when the pixels can never be read, because the picture is copy protected.
    fn is_sealed(&self) -> bool {
        false
    }
}

macro_rules! own_planes {
    ($($sample:ty => $kind:ident),*) => {$(
        impl Memory for [Plane<$sample>; 3] {
            fn plane(&self, index: usize) -> View<'_> {
                let Plane { data, stride } = &self[index];
                View { samples: Samples::$kind(data), stride: *stride, width: *stride, height: data.len() / (*stride).max(1) }
            }
        }

        impl From<[Plane<$sample>; 3]> for Pixels {
            fn from(planes: [Plane<$sample>; 3]) -> Self {
                Self::Memory { owner: Arc::new(planes), at: (0, 0) }
            }
        }
    )*};
}
own_planes!(u8 => U8, u16 => U16);

/// Where the picture's pixels are.
#[derive(Clone)]
pub enum Pixels {
    /// In the computer's memory. The visible picture starts at `at`, counted in luma pixels.
    Memory { owner: Arc<dyn Memory>, at: (usize, usize) },
    /// On the GPU. Those that can, draw the surface as it is; for others the pixels are fetched to
    /// the computer's memory when they are read.
    Card { owner: Arc<dyn Card>, at: (usize, usize) },
}

impl Pixels {
    /// The same pixels, with the visible picture from `at`.
    pub(super) fn at(self, at: (usize, usize)) -> Self {
        match self {
            Self::Memory { owner, .. } => Self::Memory { owner, at },
            Self::Card { owner, .. } => Self::Card { owner, at },
        }
    }
}

impl fmt::Debug for Pixels {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        match self {
            Self::Memory { at, .. } => write!(f, "Memory({at:?})"),
            Self::Card { at, .. } => write!(f, "Card({at:?})"),
        }
    }
}

/// Which numbers turn luma and chroma into red, green and blue.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Matrix {
    /// The stream says nothing: whoever shows it may go by the size of the picture.
    #[default]
    Unspecified,
    Bt601,
    Bt709,
    Bt2020,
    /// The planes are already green, blue and red.
    Rgb,
    /// Dolby Vision profile 5: `Picture::dolby` says how.
    Ipt,
}

/// Which red, green and blue are meant.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Primaries {
    #[default]
    Unspecified,
    /// BT.709, and BT.601, which is so close that it is shown the same way.
    Bt709,
    Bt2020,
    /// P3 with ordinary white (D65).
    P3,
}

/// How the values become light.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Transfer {
    /// Ordinary picture, or nothing said.
    #[default]
    Sdr,
    /// SMPTE ST 2084, as in HDR10.
    Pq,
    /// Hybrid log-gamma, as in broadcast HDR.
    Hlg,
}

/// What the color values mean.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Colour {
    pub matrix: Matrix,
    /// The full range 0 to 255 is used, not only 16 to 235.
    pub full_range: bool,
    pub primaries: Primaries,
    pub transfer: Transfer,
    /// Where the chroma samples are in 4:2:0, as chroma_sample_loc_type in H.273: 0 is to the left
    /// between two rows, 2 is in the top left corner.
    pub place: u8,
    pub mastering: Option<Mastering>,
    /// The brightest pixel, and the brightest picture on average, in cd/m².
    pub light: Option<(u16, u16)>,
    /// What Dolby Vision says about this particular scene. Changes often, so whoever switches the
    /// mode of a screen should not go by it.
    pub vision: Option<Vision>,
}

/// Dolby Vision in a picture.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Vision {
    /// 5, 7 or 8.
    pub profile: u8,
    /// The scene's brightest pixel in cd/m², or zero when it is not known.
    pub brightest: u16,
}

impl Colour {
    /// From the numbers in H.273.
    pub fn new(info: ColourInfo, place: u8) -> Self {
        Self {
            matrix: match info.matrix {
                0 => Matrix::Rgb,
                1 => Matrix::Bt709,
                5 | 6 => Matrix::Bt601,
                9 | 10 => Matrix::Bt2020,
                _ => Matrix::Unspecified,
            },
            full_range: info.full_range.unwrap_or(false),
            primaries: match info.primaries {
                1 | 5..=7 => Primaries::Bt709,
                9 => Primaries::Bt2020,
                11 | 12 => Primaries::P3,
                _ => Primaries::Unspecified,
            },
            transfer: match info.transfer {
                16 => Transfer::Pq,
                18 => Transfer::Hlg,
                _ => Transfer::Sdr,
            },
            place,
            mastering: info.mastering,
            light: info.light.filter(|light| *light != (0, 0)),
            vision: None,
        }
    }

    /// With what the stream leaves unsaid filled in from what it does say, and from the height of
    /// the picture.
    pub fn resolved(self, height: usize) -> Self {
        let wide = self.transfer != Transfer::Sdr || self.matrix == Matrix::Bt2020 || self.primaries == Primaries::Bt2020;
        let matrix = match self.matrix {
            Matrix::Unspecified if wide => Matrix::Bt2020,
            // Older resolutions have other colors than HD.
            Matrix::Unspecified if height >= 720 => Matrix::Bt709,
            Matrix::Unspecified => Matrix::Bt601,
            said => said,
        };
        let primaries = match self.primaries {
            Primaries::Unspecified if wide => Primaries::Bt2020,
            Primaries::Unspecified => Primaries::Bt709,
            said => said,
        };
        Self { matrix, primaries, ..self }
    }
}

/// How densely the chroma samples are placed.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Sampling {
    /// Monochrome: the chroma planes are empty.
    Mono,
    #[default]
    C420,
    C422,
    C444,
}

impl Sampling {
    /// Log2 of how much the chroma planes are reduced, horizontally and vertically.
    pub fn shift(self) -> (usize, usize) {
        match self {
            Self::C420 => (1, 1),
            Self::C422 => (1, 0),
            Self::Mono | Self::C444 => (0, 0),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VideoFormat {
    /// The width and height of the visible picture.
    pub width: usize,
    pub height: usize,
    /// The shape of the picture on the screen; 0 means square pixels.
    pub aspect: (u32, u32),
    /// Pictures per second, as a fraction.
    pub rate: (u32, u32),
    pub progressive: bool,
    pub sampling: Sampling,
    /// Bits per sample, in luma and in chroma.
    pub depth: (u8, u8),
    pub colour: Colour,
}

impl Default for VideoFormat {
    fn default() -> Self {
        Self {
            width: 0, height: 0, aspect: (0, 0), rate: (25, 1), progressive: true, sampling: Sampling::C420, depth: (8, 8), colour: Colour::default(),
        }
    }
}

impl VideoFormat {
    /// The colors as they are to be shown. RGB only works with full chroma (H.264 E.2.1), but there
    /// are channels in 4:2:0 that say so anyway. If they are believed, black becomes purple.
    pub fn colours(&self) -> Colour {
        let mut colour = self.colour;
        if colour.matrix == Matrix::Rgb && self.sampling != Sampling::C444 {
            colour.matrix = Matrix::Unspecified;
        }
        colour.resolved(self.height)
    }

    /// The visible size of a plane.
    pub fn plane(&self, index: usize) -> (usize, usize) {
        match (index, self.sampling) {
            (0, _) => (self.width, self.height),
            (_, Sampling::Mono) => (0, 0),
            (_, sampling) => {
                let (sx, sy) = sampling.shift();
                (self.width.div_ceil(1 << sx), self.height.div_ceil(1 << sy))
            }
        }
    }

    /// Bits per sample in a plane.
    pub fn bits(&self, index: usize) -> u32 {
        u32::from(if index == 0 { self.depth.0 } else { self.depth.1 })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    I,
    P,
    B,
}

/// A finished picture, as the decoder made it. It costs nothing to copy: the pixels are shared.
#[derive(Debug, Clone)]
pub struct Picture {
    pub format: VideoFormat,
    pub kind: Kind,
    pub pixels: Pixels,
    pub pts: Option<u64>,
    /// The picture is a single point in time, not two fields.
    pub progressive: bool,
    /// Of two fields the top one is shown first.
    pub top_first: bool,
    /// The first field is shown once more after the second.
    pub repeat_first: bool,
    /// Something is missing in it, or in a picture it builds on.
    pub damaged: bool,
    /// The way from the picture's own colors to HDR, when it has any. See `is_odd`.
    pub dolby: Option<Arc<Dolby>>,
}

impl Picture {
    /// The visible part of a plane. Empty for the chroma in monochrome.
    pub fn plane(&self, index: usize) -> View<'_> {
        let (sx, sy) = if index == 0 { (0, 0) } else { self.format.sampling.shift() };
        let (plane, at) = match &self.pixels {
            Pixels::Memory { owner, at } => (owner.plane(index), at),
            Pixels::Card { owner, at } => (owner.plane(index), at),
        };
        plane.window((at.0 >> sx, at.1 >> sy), self.format.plane(index))
    }

    /// Is it copy protected? Then the system draws it itself, and it has no pixels.
    pub fn is_sealed(&self) -> bool {
        matches!(&self.pixels, Pixels::Card { owner, .. } if owner.is_sealed())
    }

    /// Does the picture have colors that only `dolby` can sort out? Otherwise it is ordinary HDR,
    /// and `dolby` only makes it finer.
    pub fn is_odd(&self) -> bool {
        self.dolby.as_ref().is_some_and(|dolby| !dolby.over)
    }

    fn is_plain(&self) -> bool {
        !self.is_odd() && self.format.sampling == Sampling::C420 && (0..3).all(|i| matches!(self.plane(i).samples, Samples::U8(_)))
    }

    /// The picture with eight bits in 4:2:0, for those that can only handle that. If it is already
    /// like that, it is the same picture. Otherwise the bits are rounded, denser chroma becomes
    /// averages and monochrome gets gray chroma. HDR looks pale this way.
    pub fn plain(self: &Arc<Self>) -> Arc<Self> {
        if self.is_plain() { self.clone() } else { Arc::new(self.narrowed()) }
    }

    fn narrowed(&self) -> Self {
        let (sx, sy) = self.format.sampling.shift();
        let format = VideoFormat { sampling: Sampling::C420, depth: (8, 8), ..self.format };
        let planes = [0, 1, 2].map(|index| {
            let (w, h) = format.plane(index);
            let mut data = Vec::with_capacity(w * h);
            if index == 0 || self.format.sampling != Sampling::Mono {
                let fold = if index == 0 { (1, 1) } else { (2 >> sx, 2 >> sy) };
                let shift = self.format.bits(index).saturating_sub(8);
                let view = self.plane(index);
                match view.samples {
                    Samples::U8(samples) => narrow(samples, &view, fold, shift, &mut data),
                    Samples::U16(samples) => narrow(samples, &view, fold, shift, &mut data),
                }
            }
            data.resize(w * h, 128);
            Plane { data, stride: w.max(1) }
        });
        let mut narrow = Self { format, pixels: planes.into(), ..self.clone() };
        if let Some(dolby) = narrow.dolby.take().filter(|dolby| !dolby.over) {
            (narrow.format.colour, narrow.pixels) = dolby.plain(&narrow);
        }
        narrow
    }

    /// The rows of two pictures of the same format alternating, with this one at the top.
    pub(super) fn weave(&self, other: &Self) -> Pixels {
        fn plane<T: Copy>(a: &[T], b: &[T], [top, bottom]: [View; 2]) -> Plane<T> {
            let mut data = Vec::with_capacity(2 * top.width * top.height);
            for y in 0..top.height {
                data.extend_from_slice(&a[y * top.stride..][..top.width]);
                data.extend_from_slice(&b[y * bottom.stride..][..top.width]);
            }
            Plane { data, stride: top.width.max(1) }
        }
        macro_rules! all {
            ($kind:ident) => {
                [0, 1, 2].map(|i| {
                    let views = [self.plane(i), other.plane(i)];
                    match (views[0].samples, views[1].samples) {
                        (Samples::$kind(a), Samples::$kind(b)) => plane(a, b, views),
                        _ => unreachable!("the same format"),
                    }
                })
            };
        }
        match self.plane(0).samples {
            Samples::U8(_) => all!(U8).into(),
            Samples::U16(_) => all!(U16).into(),
        }
    }

    /// Writes the visible part with eight bits in 4:2:0, one plane at a time.
    pub fn write(&self, out: &mut impl Write) -> std::io::Result<()> {
        if !self.is_plain() {
            return self.narrowed().write(out);
        }
        for index in 0..3 {
            let (data, stride) = self.bytes(index);
            let (w, h) = self.format.plane(index);
            for y in 0..h {
                out.write_all(&data[y * stride..][..w])?;
            }
        }
        Ok(())
    }

    /// A plane from a picture from `plain`, and the distance between the rows.
    pub fn bytes(&self, index: usize) -> (&[u8], usize) {
        let view = self.plane(index);
        match view.samples {
            Samples::U8(samples) => (samples, view.stride),
            Samples::U16(_) => (&[], view.stride),
        }
    }
}

/// To eight bits, row by row without gaps. `fold` is how many pixels in each direction become
/// one, one or two, by averaging.
fn narrow<T: Copy + Into<u32>>(samples: &[T], view: &View, fold: (usize, usize), shift: u32, out: &mut Vec<u8>) {
    let round = |sum: u32, bits: u32| ((sum + (1 << bits >> 1)) >> bits).min(255) as u8;
    let (w, h) = (view.width, view.height);
    let row = |y: usize| &samples[y * view.stride..][..w];
    if fold == (1, 1) {
        for y in 0..h {
            out.extend(row(y).iter().map(|&v| round(v.into(), shift)));
        }
        return;
    }
    let mut sums = vec![0u32; w.div_ceil(fold.0)];
    for top in (0..h).step_by(fold.1) {
        let rows = fold.1.min(h - top);
        sums.fill(0);
        for y in top..top + rows {
            for (sum, group) in sums.iter_mut().zip(row(y).chunks(fold.0)) {
                *sum += group.iter().map(|&v| v.into()).sum::<u32>();
            }
        }
        for (i, &sum) in sums.iter().enumerate() {
            // At the edge fewer pixels are combined: one, two or four.
            let count = rows * fold.0.min(w - i * fold.0);
            out.push(round(sum, shift + count.trailing_zeros()));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fler_bitar_och_tatare_farg() {
        let picture = |format: VideoFormat, planes: Pixels| Picture {
            format, kind: Kind::I, pixels: planes, pts: None, progressive: true, top_first: true, repeat_first: false, damaged: false, dolby: None,
        };
        let format = VideoFormat { width: 3, height: 2, sampling: Sampling::C444, depth: (10, 8), ..VideoFormat::default() };
        let luma = Plane { data: vec![4u16, 1023, 513, 7, 514, 0, 9, 7], stride: 4 };
        let chroma = Plane { data: vec![10u16, 20, 30, 40, 50, 60], stride: 3 };
        let deep = Arc::new(picture(format, [luma, chroma.clone(), chroma].into()));
        let plain = deep.plain();
        assert_eq!(plain.bytes(0), (&[1, 255, 128, 129, 0, 2][..], 3));
        assert_eq!(plain.bytes(1), (&[30, 45][..], 2));
        assert!(Arc::ptr_eq(&plain, &plain.plain()), "samma bild när inget behövs");
        // Only the visible part: a window in 4:2:0.
        let plane = |w: usize, h: usize| Plane { data: (0..w * h).map(|n| n as u8).collect(), stride: w };
        let format = VideoFormat { width: 2, height: 2, ..VideoFormat::default() };
        let owner = Arc::new([plane(6, 6), plane(3, 3), plane(3, 3)]);
        let mut out = Vec::new();
        picture(format, Pixels::Memory { owner, at: (2, 4) }).write(&mut out).unwrap();
        assert_eq!(out, [26, 27, 32, 33, 7, 7]);
    }

    #[test]
    fn rgb_galler_bara_med_full_farg() {
        let colour = Colour::new(ColourInfo { matrix: 0, ..ColourInfo::default() }, 0);
        let seen = |sampling, height| VideoFormat { height, sampling, colour, ..VideoFormat::default() }.colours().matrix;
        assert_eq!(seen(Sampling::C420, 1080), Matrix::Bt709);
        assert_eq!(seen(Sampling::C420, 576), Matrix::Bt601);
        assert_eq!(seen(Sampling::C422, 1080), Matrix::Bt709);
        assert_eq!(seen(Sampling::C444, 1080), Matrix::Rgb);
    }

    #[test]
    fn det_osagda_fylls_i() {
        let colour = |matrix, primaries, transfer| Colour::new(ColourInfo { matrix, primaries, transfer, ..ColourInfo::default() }, 0);
        let seen = |c: Colour, height| (c.resolved(height).matrix, c.resolved(height).primaries);
        assert_eq!(seen(colour(2, 2, 2), 576), (Matrix::Bt601, Primaries::Bt709));
        assert_eq!(seen(colour(2, 2, 2), 1080), (Matrix::Bt709, Primaries::Bt709));
        assert_eq!(seen(colour(2, 2, 16), 2160), (Matrix::Bt2020, Primaries::Bt2020));
        assert_eq!(seen(colour(9, 2, 2), 2160), (Matrix::Bt2020, Primaries::Bt2020));
        assert_eq!(seen(colour(1, 12, 16), 2160), (Matrix::Bt709, Primaries::P3));
    }
}
