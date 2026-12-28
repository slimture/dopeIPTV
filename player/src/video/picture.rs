//! En färdig bild: vad punkterna betyder, och var de ligger.
use super::dolby::Dolby;
use crate::demux::{ColourInfo, Mastering};
use std::any::Any;
use std::fmt;
use std::io::Write;
use std::sync::Arc;

/// Ett eget plan i minnet.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Plane<T = u8> {
    pub data: Vec<T>,
    pub stride: usize,
}

/// Punkterna i ett plan.
#[derive(Debug, Clone, Copy)]
pub enum Samples<'a> {
    U8(&'a [u8]),
    /// Värdena ligger i de låga bitarna.
    U16(&'a [u16]),
}

/// Ett plan att läsa, eller en del av det.
#[derive(Debug, Clone, Copy)]
pub struct View<'a> {
    pub samples: Samples<'a>,
    /// Avståndet mellan raderna, i bildpunkter.
    pub stride: usize,
    pub width: usize,
    pub height: usize,
}

impl<'a> View<'a> {
    /// Samma plan men bara fönstret, så långt planet räcker.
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

/// Den som äger punkterna, oftast avkodaren. Den tar tillbaka sitt minne när
/// ingen längre håller bilden, så att inget behöver kopieras.
pub trait Memory: Send + Sync {
    /// Hela planet. Färgplanen är tomma i en svartvit bild.
    fn plane(&self, index: usize) -> View<'_>;
}

/// En yta på grafikkortet. `plane` hämtar den första gången, och minns den sedan.
pub trait Card: Memory {
    /// Så att den som ritar kan se om det är en sorts yta den kan ta emot.
    fn any(&self) -> &dyn Any;

    /// Så många färdiga bilder får vänta i förväg utan att avkodaren blir utan.
    fn spare(&self) -> usize {
        0
    }

    /// Bilden är framme på skärmen, för den som själv ritar i fönstret.
    fn present(&self) {}

    /// Sant när punkterna aldrig går att läsa, för att bilden är kopieringsskyddad.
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

/// Var bildens punkter ligger.
#[derive(Clone)]
pub enum Pixels {
    /// I datorns minne. Den synliga bilden börjar vid `at`, räknat i
    /// ljusstyrkans punkter.
    Memory { owner: Arc<dyn Memory>, at: (usize, usize) },
    /// På grafikkortet. Den som kan ritar ytan som den är; för andra hämtas
    /// punkterna till datorns minne när de läses.
    Card { owner: Arc<dyn Card>, at: (usize, usize) },
}

impl Pixels {
    /// Samma punkter, med den synliga bilden från `at`.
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

/// Vilka tal som gör ljushet och färg till rött, grönt och blått.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Matrix {
    /// Strömmen säger inget: den som visar får gå efter bildens storlek.
    #[default]
    Unspecified,
    Bt601,
    Bt709,
    Bt2020,
    /// Planen är redan grönt, blått och rött.
    Rgb,
    /// Dolby Vision profil 5: `Picture::dolby` säger hur.
    Ipt,
}

/// Vilket rött, grönt och blått som menas.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Primaries {
    #[default]
    Unspecified,
    /// BT.709, och BT.601 som är så nära att den visas likadant.
    Bt709,
    Bt2020,
    /// P3 med vanligt vitt (D65).
    P3,
}

/// Hur värdena blir ljus.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Transfer {
    /// Vanlig bild, eller inget sagt.
    #[default]
    Sdr,
    /// SMPTE ST 2084, som i HDR10.
    Pq,
    /// Hybrid log-gamma, som i sänd HDR.
    Hlg,
}

/// Vad färgvärdena betyder.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Colour {
    pub matrix: Matrix,
    /// Hela skalan 0 till 255 används, inte bara 16 till 235.
    pub full_range: bool,
    pub primaries: Primaries,
    pub transfer: Transfer,
    /// Var färgens punkter ligger i 4:2:0, som chroma_sample_loc_type i
    /// H.273: 0 är till vänster mellan två rader, 2 är i övre vänstra hörnet.
    pub place: u8,
    pub mastering: Option<Mastering>,
    /// Ljusaste punkten, och ljusaste bilden i genomsnitt, i cd/m².
    pub light: Option<(u16, u16)>,
    /// Vad Dolby Vision säger om just den här scenen. Byts ofta, så den som ställer om en skärm ska inte gå
    /// efter det.
    pub vision: Option<Vision>,
}

/// Dolby Vision i en bild.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Vision {
    /// 5, 7 eller 8.
    pub profile: u8,
    /// Scenens ljusaste punkt i cd/m², eller noll när den inte är känd.
    pub brightest: u16,
}

impl Colour {
    /// Ur talen i H.273.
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

    /// Med det som strömmen lämnar osagt ifyllt efter det den säger, och
    /// efter bildens höjd.
    pub fn resolved(self, height: usize) -> Self {
        let wide = self.transfer != Transfer::Sdr || self.matrix == Matrix::Bt2020 || self.primaries == Primaries::Bt2020;
        let matrix = match self.matrix {
            Matrix::Unspecified if wide => Matrix::Bt2020,
            // Äldre upplösningar har andra färger än HD.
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

/// Hur tätt färgens punkter ligger.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Sampling {
    /// Svartvitt: färgplanen är tomma.
    Mono,
    #[default]
    C420,
    C422,
    C444,
}

impl Sampling {
    /// Log2 av hur mycket färgplanen är förminskade, vågrätt och lodrätt.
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
    /// Den synliga bildens bredd och höjd.
    pub width: usize,
    pub height: usize,
    /// Bildens form på skärmen; 0 betyder kvadratiska bildpunkter.
    pub aspect: (u32, u32),
    /// Bilder per sekund, som bråk.
    pub rate: (u32, u32),
    pub progressive: bool,
    pub sampling: Sampling,
    /// Bitar per punkt, i ljusstyrka och i färg.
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
    /// Färgerna som de ska visas. RGB går bara med full färg (H.264 E.2.1), men det
    /// finns kanaler i 4:2:0 som säger så ändå. Tror man dem blir svart till lila.
    pub fn colours(&self) -> Colour {
        let mut colour = self.colour;
        if colour.matrix == Matrix::Rgb && self.sampling != Sampling::C444 {
            colour.matrix = Matrix::Unspecified;
        }
        colour.resolved(self.height)
    }

    /// Den synliga storleken på ett plan.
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

    /// Bitar per punkt i ett plan.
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

/// En färdig bild, som avkodaren gjorde den. Den kostar inget att kopiera:
/// punkterna delas.
#[derive(Debug, Clone)]
pub struct Picture {
    pub format: VideoFormat,
    pub kind: Kind,
    pub pixels: Pixels,
    pub pts: Option<u64>,
    /// Bilden är en enda tidpunkt, inte två fält.
    pub progressive: bool,
    /// Av två fält visas det övre först.
    pub top_first: bool,
    /// Första fältet visas en gång till efter det andra.
    pub repeat_first: bool,
    /// Något saknas i den, eller i en bild den bygger på.
    pub damaged: bool,
    /// Vägen från bildens egna färger till HDR, när den har några. Se `is_odd`.
    pub dolby: Option<Arc<Dolby>>,
}

impl Picture {
    /// Den synliga delen av ett plan. Tom för färgen i svartvitt.
    pub fn plane(&self, index: usize) -> View<'_> {
        let (sx, sy) = if index == 0 { (0, 0) } else { self.format.sampling.shift() };
        let (plane, at) = match &self.pixels {
            Pixels::Memory { owner, at } => (owner.plane(index), at),
            Pixels::Card { owner, at } => (owner.plane(index), at),
        };
        plane.window((at.0 >> sx, at.1 >> sy), self.format.plane(index))
    }

    /// Är den kopieringsskyddad? Då ritar systemet den själv, och den har inga punkter.
    pub fn is_sealed(&self) -> bool {
        matches!(&self.pixels, Pixels::Card { owner, .. } if owner.is_sealed())
    }

    /// Har bilden färger som bara `dolby` kan reda ut? Annars är den vanlig HDR, och `dolby` bara gör den finare.
    pub fn is_odd(&self) -> bool {
        self.dolby.as_ref().is_some_and(|dolby| !dolby.over)
    }

    fn is_plain(&self) -> bool {
        !self.is_odd() && self.format.sampling == Sampling::C420 && (0..3).all(|i| matches!(self.plane(i).samples, Samples::U8(_)))
    }

    /// Bilden med åtta bitar i 4:2:0, för dem som bara klarar det. Är den
    /// redan sådan är det samma bild. Annars avrundas bitarna, tätare färg blir
    /// medelvärden och svartvitt får grå färg. HDR ser blek ut så här.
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

    /// Raderna i två bilder av samma format om vartannat, med den här överst.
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
                        _ => unreachable!("samma format"),
                    }
                })
            };
        }
        match self.plane(0).samples {
            Samples::U8(_) => all!(U8).into(),
            Samples::U16(_) => all!(U16).into(),
        }
    }

    /// Skriver den synliga delen med åtta bitar i 4:2:0, ett plan i taget.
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

    /// Ett plan ur en bild från `plain`, och avståndet mellan raderna.
    pub fn bytes(&self, index: usize) -> (&[u8], usize) {
        let view = self.plane(index);
        match view.samples {
            Samples::U8(samples) => (samples, view.stride),
            Samples::U16(_) => (&[], view.stride),
        }
    }
}

/// Till åtta bitar, rad för rad utan mellanrum. `fold` är hur många punkter
/// åt varje håll som blir en, en eller två, genom medelvärde.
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
            // Vid kanten är det färre punkter som går ihop: en, två eller fyra.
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
        // Bara den synliga delen: ett fönster i 4:2:0.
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
