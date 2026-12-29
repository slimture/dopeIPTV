//! Makroblocken i en skiva (ITU-T H.264, 7.3.4 och 7.3.5): var de
//! ligger, vilka grannar de har och vad som står i strömmen om dem.
use std::rc::Rc;

use super::inter::PATCH;
use super::intra::{self, Avail};
use super::picture::{Frame, SliceCtx};
use super::pixel::{Coef, Pixel};
use super::recon::{Edges, Origin, per_line};
use super::surface::{self, Live, MbInfo, Surface};
use super::syntax::{CHROMA_AC, CHROMA_DC, CbpCtx, Hint, LARGE, LUMA_4X4, LUMA_AC, LUMA_DC, PLANES, Source, UNFLAGGED};
use super::transform::{self, SCAN4, SCAN8, Scaler, Spread};
use crate::video::h264::bits::{Fault, Res};
use crate::video::lanes;

pub const SKIP: u16 = 1;
pub const INTRA: u16 = 2;
pub const I16: u16 = 4;
pub const PCM: u16 = 8;
/// Intra_4x4 eller Intra_8x8.
pub const INXN: u16 = 16;
pub const T8: u16 = 32;
/// Ett fält i en bild med både fält och helbilder.
pub const FIELD: u16 = 64;
/// B_Skip eller B_Direct_16x16.
pub const DIRECT: u16 = 128;

/// luma4x4BlkIdx till plats rad för rad (figur 6-10).
pub const RASTER: [u8; 16] = [0, 1, 4, 5, 2, 3, 6, 7, 8, 9, 12, 13, 10, 11, 14, 15];

/// Det grannarna behöver veta om ett makroblock medan skivan tolkas. Två
/// cacherader: då räcker ett skift för att hitta det.
#[derive(Clone, Copy)]
#[repr(align(64))]
pub struct MbCtx {
    /// Skivans nummer i bilden, från 1. Noll: inte avkodat.
    pub slice: u16,
    pub flags: u16,
    /// coded_block_pattern: luma i bit 0 till 3, kroma i bit 4 och 5.
    pub cbp: u8,
    pub chroma_mode: u8,
    /// coded_block_flag för DC: luma, Cb och Cr.
    pub dc: u8,
    /// Per lista: 8x8-block med ref_idx över 0 i bit 0 till 3, och över
    /// 1 i bit 4 till 7.
    pub refs: [u8; 2],
    /// TotalCoeff med CAVLC, coded_block_flag med CABAC: luma rad för
    /// rad, sedan Cb och Cr med två block per rad, eller fyra i 4:4:4.
    pub nnz: [u8; 48],
    /// Läget för varje 4x4-block. -1: tvingar fram DC hos grannen.
    pub intra: [i8; 16],
    /// |mvd| för understa raden och sedan högra kolumnen, per lista.
    pub mvd: [[[u8; 2]; 8]; 2],
}

/// Det som sparas om makroblocken, bara för de senaste raderna: så ligger det
/// nära processorn, och ingen bild behöver nytt minne av systemet.
///
/// Den som frågar efter en granne läser högst tre rader upp (paret ovanför,
/// i en bild med både fält och helbilder). En plats kan ha kvar ett
/// makroblock från längre upp, men då har den ett annat nummer på skivan:
/// numren återkommer inte i en bild, och en skiva är en obruten följd.
pub struct Ring(Vec<MbCtx>);

impl Ring {
    fn new(mbw: usize) -> Self {
        Self(vec![MbCtx::default(); (4 * mbw).next_power_of_two()])
    }
}

impl std::ops::Index<usize> for Ring {
    type Output = MbCtx;

    #[inline(always)]
    fn index(&self, n: usize) -> &MbCtx {
        &self.0[n & (self.0.len() - 1)]
    }
}

impl std::ops::IndexMut<usize> for Ring {
    #[inline(always)]
    fn index_mut(&mut self, n: usize) -> &mut MbCtx {
        let last = self.0.len() - 1;
        &mut self.0[n & last]
    }
}

impl Default for MbCtx {
    fn default() -> Self {
        Self { slice: 0, flags: 0, cbp: 0, chroma_mode: 0, dc: 0, refs: [0; 2], nnz: [0; 48], intra: [0; 16], mvd: [[[0; 2]; 8]; 2] }
    }
}

/// Var makroblocket ligger.
#[derive(Clone, Copy, Default)]
pub struct Place {
    pub x: usize,
    /// Plats i `Work::ctx` och bland ytans `MbInfo`.
    pub index: usize,
    /// Första lumaprovet och första kromaprovet, räknat i hela planet.
    pub luma: usize,
    pub chroma: usize,
    /// Planets rader mellan två rader i makroblocket: 2 för ett fält.
    pub step: usize,
    /// Översta lumaraden i den bild eller det fält makroblocket hör till.
    pub y: i32,
    /// Makroblocket är ett fält i en bild med både fält och helbilder.
    pub field: bool,
    /// Det nedre i sitt par.
    pub bottom: bool,
    /// Raderna hör till ett fält, i en fältbild eller som fältmakroblock.
    pub interlaced: bool,
    /// Och det fältet är det nedre.
    pub parity: bool,
}

/// Ett makroblock och en rad av 4x4-block i det, i ett enda tal: då flyttas
/// alla på en gång när nästa makroblock tar vid.
#[derive(Clone, Copy, Default)]
pub struct Spot(u64);

impl Spot {
    #[inline(always)]
    fn new(index: usize, row: usize) -> Self {
        Self((row as u64) << 32 | u64::from(index as u32))
    }

    /// Makroblocket.
    #[inline(always)]
    pub fn mb(self) -> usize {
        self.0 as u32 as usize
    }

    #[inline(always)]
    pub fn both(self) -> (usize, usize) {
        (self.mb(), (self.0 >> 32) as usize)
    }
}

/// Grannarna (6.4.11 och 6.4.12, med tabell 6-4 för bilder som blandar
/// fält och helbilder).
#[derive(Clone, Copy, Default)]
pub struct Around {
    /// A för varje rad av 4x4-block: makroblock och rad i det.
    pub left: [Spot; 4],
    /// D för samma rader. Den första är makroblocket snett upp till vänster.
    pub dleft: [Spot; 4],
    pub top: usize,
    pub tr: usize,
    /// Om de finns i samma skiva.
    pub has_left: bool,
    pub has_top: bool,
    pub has_tr: bool,
    pub has_tl: bool,
    /// Alla som finns är fält eller helbild som vi: då räknar de höjd och
    /// referenser likadant, och till vänster ligger ett enda makroblock.
    pub alike: bool,
}

/// Rörelsen i makroblocket och hos grannarna, med en ram runt de sexton
/// blocken: rad 0 är grannarna ovanför och kolumn 0 de till vänster.
pub struct Motion {
    pub mv: [[[i16; 2]; 40]; 2],
    /// -1: listan används inte. -2: blocket finns inte.
    pub rf: [[i8; 40]; 2],
    /// D för blocken i vänstra kolumnen, rad 1 till 3.
    pub corner_mv: [[[i16; 2]; 4]; 2],
    pub corner_rf: [[i8; 4]; 2],
    /// |mvd| på samma platser, för CABAC.
    pub mvd: [[[u8; 2]; 40]; 2],
}

/// Så många index kan en lista ha: 32, och dubbelt för fält i par.
const KEYS: usize = 64;

pub const NONE: i8 = -2;
pub const UNUSED: i8 = -1;

/// Platsen i `Motion` för blocket i kolumn `bx` och rad `by`.
#[inline(always)]
pub const fn cell(bx: usize, by: usize) -> usize {
    (by + 1) * 8 + bx + 1
}

/// Det som just nu skrivs i ytan.
pub struct Canvas<'a, P: Pixel> {
    pub planes: [Live<'a, P>; 3],
    pub info: Live<'a, MbInfo>,
}

impl<P: Pixel> Canvas<'_, P> {
    #[inline(always)]
    pub fn mb(&self, index: usize) -> &MbInfo {
        &self.info.data[index - self.info.start]
    }
}

/// Makroblocket som avkodas.
#[derive(Clone, Copy)]
pub struct Cur {
    pub at: Place,
    pub around: Around,
    pub flags: u16,
    pub cbp: u8,
    pub i16_mode: u8,
    pub chroma_mode: u8,
    /// Läget för varje 4x4-block, rad för rad.
    pub intra: [u8; 16],
    /// 0 för 16x16, 1 för 16x8, 2 för 8x16 och 3 för fyra 8x8.
    pub shape: u8,
    /// Hur varje 8x8 är delat: 0 för 8x8, 1 för 8x4, 2 för 4x8, 3 för 4x4.
    pub sub: [u8; 4],
    /// 8x8-block med direkt förutsägelse.
    pub direct: u8,
    /// Lumablock med koefficienter, per luma4x4BlkIdx, och de som har
    /// fler än den första. Med 8x8-transform gäller blockets första bit.
    /// Cb och Cr har egna i 4:4:4.
    pub coded: [u16; 3],
    pub full: [u16; 3],
    /// Samma för Cb och Cr i 4:2:0 och 4:2:2.
    pub chroma_coded: [u8; 2],
    pub chroma_full: [u8; 2],
    /// Lumablock med koefficienter rad för rad, som kantfiltret vill ha dem.
    pub nz: u16,
    /// Vilka bildpunkter intill som får användas inom bilden.
    pub edge: Edge,
    /// TotalCoeff eller coded_block_flag för makroblockets egna block.
    pub nnz: [u8; 48],
    pub dc: u8,
    pub refs: [u8; 2],
    /// Nivåerna är proven själva (TransformBypassModeFlag).
    pub plain: bool,
}

impl Default for Cur {
    fn default() -> Self {
        Self {
            at: Default::default(),
            around: Default::default(),
            flags: 0,
            cbp: 0,
            i16_mode: 0,
            chroma_mode: 0,
            intra: Default::default(),
            shape: 0,
            sub: Default::default(),
            direct: 0,
            coded: Default::default(),
            full: Default::default(),
            chroma_coded: Default::default(),
            chroma_full: Default::default(),
            nz: 0,
            edge: Default::default(),
            nnz: [0; 48],
            dc: 0,
            refs: Default::default(),
            plain: false,
        }
    }
}

/// Bildpunkterna runt makroblocket som förutsägelse inom bilden får ta.
#[derive(Clone, Copy, Default)]
pub struct Edge {
    /// Kolumnen till vänster, för varje rad av 4x4-block.
    pub left: [bool; 4],
    /// Punkten snett upp till vänster om varje sådan rad.
    pub corner: [bool; 4],
    pub top: bool,
    pub top_right: bool,
}

/// Vad som har förekommit i strömmen, för att kunna säga vad proven täcker.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Coverage {
    pub counts: [u64; COVERAGE],
}

impl Default for Coverage {
    fn default() -> Self {
        Self { counts: [0; COVERAGE] }
    }
}

pub const COVERAGE: usize = 48;

pub mod seen {
    pub const I4X4: usize = 0;
    pub const I8X8: usize = 1;
    pub const I16X16: usize = 2;
    pub const PCM: usize = 3;
    pub const P_SKIP: usize = 4;
    pub const P_16X16: usize = 5;
    pub const P_16X8: usize = 6;
    pub const P_8X16: usize = 7;
    pub const P_8X8: usize = 8;
    pub const B_SKIP: usize = 9;
    pub const B_DIRECT: usize = 10;
    pub const B_16X16: usize = 11;
    pub const B_16X8: usize = 12;
    pub const B_8X16: usize = 13;
    pub const B_8X8: usize = 14;
    pub const SUB_8X4: usize = 15;
    pub const SUB_4X8: usize = 16;
    pub const SUB_4X4: usize = 17;
    pub const SUB_DIRECT: usize = 18;
    pub const SPATIAL: usize = 19;
    pub const TEMPORAL: usize = 20;
    pub const BI: usize = 21;
    pub const T8X8: usize = 22;
    pub const FIELD_MB: usize = 23;
    pub const FRAME_MB_IN_MBAFF: usize = 24;
    pub const MIXED_PAIRS: usize = 25;
    pub const EXPLICIT: usize = 26;
    pub const IMPLICIT: usize = 27;
    pub const CABAC: usize = 28;
    pub const CAVLC: usize = 29;
    pub const FIELD_PICTURE: usize = 30;
    pub const MBAFF_PICTURE: usize = 31;
    pub const FRAME_PICTURE: usize = 32;
    pub const INTRA_IN_INTER: usize = 33;
    pub const MULTI_SLICE: usize = 34;
    pub const LONG_TERM: usize = 35;
    pub const MULTI_REF: usize = 36;
    pub const CONCEALED: usize = 37;
    pub const OWN_FIELD: usize = 38;
    pub const HIGH_DEPTH: usize = 39;
    pub const CHROMA_422: usize = 40;
    pub const MONOCHROME: usize = 41;
    pub const SCALING_LISTS: usize = 42;
    pub const CONSTRAINED_INTRA: usize = 43;
    pub const OUTSIDE: usize = 44;
    pub const CHROMA_444: usize = 45;
    pub const LOSSLESS: usize = 46;
    pub const NAMES: [&str; super::COVERAGE] = [
        "I 4x4", "I 8x8", "I 16x16", "I_PCM", "P_Skip", "P 16x16", "P 16x8", "P 8x16", "P 8x8", "B_Skip",
        "B_Direct_16x16", "B 16x16", "B 16x8", "B 8x16", "B 8x8", "del 8x4", "del 4x8", "del 4x4",
        "del direkt", "direkt i rummet", "direkt i tiden", "två listor", "8x8-transform", "fältmakroblock",
        "helbildsmakroblock i MBAFF", "grannpar av olika slag", "uttalade vikter", "underförstådda vikter",
        "CABAC-bilder", "CAVLC-bilder", "fältbilder", "MBAFF-bilder", "helbilder", "intra i P och B",
        "bilder med flera skivor", "långtidsreferens", "ref_idx över 0", "dolda makroblock",
        "eget första fält som referens", "mer än 8 bitar", "4:2:2", "utan färg", "egna skalningslistor",
        "constrained_intra_pred", "rörelse utanför bilden", "4:4:4", "förlustfria makroblock", "",
    ];
}

impl Coverage {
    pub fn add(&mut self, other: &Coverage) {
        for (a, b) in self.counts.iter_mut().zip(&other.counts) {
            *a += b;
        }
    }
}

/// En bild under avkodning: allt som lever längre än ett makroblock men
/// inte längre än bilden.
pub struct Work<'a, P: Pixel> {
    pub frame: &'a Frame<P>,
    /// Ytan vi skriver i, för det som redan är fryst.
    pub own: &'a Surface<P>,
    pub ctx: Ring,
    /// Skivorna hittills, i ordning: `MbCtx::slice` minus ett är platsen.
    pub slices: Vec<Rc<SliceCtx>>,
    /// Ingen skiva hittills är en B-skiva: lista 1 används inte.
    pub single: bool,
    /// Nästa makroblock i skivan, som adress.
    pub next: usize,
    /// QPY för det förra makroblocket i skivan.
    pub qp: i32,
    /// Det förra makroblocket hade mb_qp_delta skilt från noll.
    pub last_dqp: bool,
    pub cur: Cur,
    /// Den adress som följer på det senaste makroblocket, och dess skiva.
    pub placed: (usize, u16),
    /// Det senaste paret, och dess plats: se `pair_place`.
    paired: (usize, (usize, usize)),
    pub motion: Motion,
    /// Skalade koefficienter: luma per luma4x4BlkIdx, sedan Cb och Cr. De
    /// har 128 var, men 256 i 4:4:4.
    pub coef: [P::Coef; 768],
    /// Direkt förutsagd rörelse för makroblocket: vektor per 4x4-block
    /// rad för rad och referens per 8x8-block.
    pub direct_mv: [[[i16; 2]; 16]; 2],
    pub direct_rf: [[i8; 4]; 2],
    pub seen: Coverage,
    /// Referenser som saknades har använts.
    pub missing: bool,
    /// Hur illa raderna ovanför det som saknas stämde: utan rörelse, och med
    /// den på samma plats i bilden som lånas ut.
    pub fit: [u64; 2],
    /// Arbetsytor för förutsägelse från andra bilder.
    pub patch: [[P; PATCH]; 3],
    pub second: [P; 768],
    /// En för varje lista.
    pub edges: [Edges<P>; 2],
    /// Var skivans referenser ligger, se `Origin::place`.
    pub origins: Vec<Origin<'a, P>>,
    /// `MbInfo::ref_key` för varje plats i skivans listor, och om bilden är en
    /// långtidsreferens. Först för helbilder, sedan för övre och undre fält.
    keys: [[[(u32, bool); KEYS]; 2]; 3],
}

/// För den som skriver: så stora får talen vara på vägen genom skalning
/// och transform (8.5.10 till 8.5.13), med lite marginal.
fn span(depth: u8) -> i32 {
    (1 << (7 + depth)) - 64
}

/// Så stor summa av nivåer ryms i `share` av det, när 1024 i nivå blir
/// `scaled`.
fn room(share: i32, scaled: i32) -> i32 {
    if scaled > 0 { (share * 1024 / scaled).min(share) } else { share }
}

fn largest(scales: &[u16]) -> u16 {
    scales.iter().copied().max().unwrap_or(0)
}

/// Samma för ett 8x8-block när QP'Y är `qp`. En koefficient väger upp
/// till 2,25 gånger sig själv i 8x8-transformen (8-358 till 8-381).
pub(super) fn room8<P: Pixel>(frame: &Frame<P>, list: usize, qp: i32) -> i32 {
    let scales = &frame.scales.l8[list][(qp % 6) as usize];
    room(span(frame.geometry.depth), 3 * Scaler::new(qp, 6).apply(1024, largest(scales)))
}

impl<'a, P: Pixel> Work<'a, P> {
    pub fn new(frame: &'a Frame<P>, own: &'a Surface<P>) -> Self {
        let g = frame.geometry;
        Self {
            frame,
            own,
            ctx: Ring::new(g.mbw),
            slices: Vec::new(),
            single: true,
            next: 0,
            qp: 0,
            last_dqp: false,
            cur: Cur::default(),
            placed: (0, 0),
            paired: (usize::MAX, (0, 0)),
            motion: Motion { mv: [[[0; 2]; 40]; 2], rf: [[NONE; 40]; 2], corner_mv: [[[0; 2]; 4]; 2], corner_rf: [[NONE; 4]; 2], mvd: [[[0; 2]; 40]; 2] },
            coef: [P::Coef::default(); 768],
            direct_mv: [[[0; 2]; 16]; 2],
            direct_rf: [[UNUSED; 4]; 2],
            seen: Coverage::default(),
            missing: false,
            fit: [0; 2],
            patch: [[P::default(); PATCH]; 3],
            second: [P::default(); 768],
            edges: [Edges::new(), Edges::new()],
            origins: Vec::new(),
            keys: [[[(surface::NO_REF, false); KEYS]; 2]; 3],
        }
    }

    /// Makroblock per rad i avkodningsordning: ett par räknas som två.
    pub fn row_length(&self) -> usize {
        if self.frame.mbaff { 2 * self.frame.mbw } else { self.frame.mbw }
    }

    /// Alla makroblock i det som avkodas.
    pub fn total(&self) -> usize {
        self.frame.mbw * self.frame.rows
    }

    /// Paret som makroblocket hör till: kolumnen, och raden av par.
    #[inline(always)]
    fn pair_place(&self, addr: usize) -> (usize, usize) {
        if self.paired.0 == addr / 2 {
            return self.paired.1;
        }
        // I 32 bitar går divisionen mycket fortare.
        let (pair, mbw) = (addr as u32 / 2, self.frame.mbw as u32);
        ((pair % mbw) as usize, (pair / mbw) as usize)
    }

    /// Var makroblocket med en viss adress ligger, om det i en bild med
    /// både fält och helbilder är ett fält eller inte.
    pub fn place(&self, addr: usize, field: bool) -> Place {
        let frame = self.frame;
        let g = frame.geometry;
        let (mbw, stride, cstride, cw, ch) = (g.mbw, g.stride(0), g.stride(1), g.chroma_width(), g.chroma_height());
        if frame.mbaff {
            let bottom = addr & 1 == 1;
            let (x, py) = self.pair_place(addr);
            let index = (2 * py + usize::from(bottom)) * mbw + x;
            if field {
                Place {
                    x,
                    index,
                    luma: (32 * py + usize::from(bottom)) * stride + 16 * x,
                    chroma: (2 * ch * py + usize::from(bottom)) * cstride + cw * x,
                    step: 2,
                    y: 16 * py as i32,
                    field: true,
                    bottom,
                    interlaced: true,
                    parity: bottom,
                }
            } else {
                let row = 2 * py + usize::from(bottom);
                Place {
                    x,
                    index,
                    luma: 16 * row * stride + 16 * x,
                    chroma: ch * row * cstride + cw * x,
                    step: 1,
                    y: 16 * row as i32,
                    field: false,
                    bottom,
                    interlaced: false,
                    parity: false,
                }
            }
        } else {
            // I 32 bitar går divisionen mycket fortare.
            let (x, y) = ((addr as u32 % mbw as u32) as usize, (addr as u32 / mbw as u32) as usize);
            match frame.field {
                None => Place {
                    x,
                    index: addr,
                    luma: 16 * y * stride + 16 * x,
                    chroma: ch * y * cstride + cw * x,
                    step: 1,
                    y: 16 * y as i32,
                    field: false,
                    bottom: false,
                    interlaced: false,
                    parity: false,
                },
                Some(parity) => Place {
                    x,
                    index: (2 * y + usize::from(parity)) * mbw + x,
                    luma: (32 * y + usize::from(parity)) * stride + 16 * x,
                    chroma: (2 * ch * y + usize::from(parity)) * cstride + cw * x,
                    step: 2,
                    y: 16 * y as i32,
                    field: false,
                    bottom: false,
                    interlaced: true,
                    parity,
                },
            }
        }
    }

    /// Grannarna till ett makroblock, bland dem som hör till skivan `id`.
    pub fn around(&self, at: &Place, id: u16) -> Around {
        let mbw = self.frame.mbw;
        let same = |n: usize| self.ctx[n].slice == id;
        let mut a = Around { left: [Spot::new(at.index, 0); 4], dleft: [Spot::new(at.index, 0); 4], top: at.index, tr: at.index, alike: true, ..Default::default() };
        if !self.frame.mbaff {
            let step = if self.frame.field.is_some() { 2 * mbw } else { mbw };
            let (left, top) = (at.x > 0, at.index >= step);
            if left && same(at.index - 1) {
                let n = at.index - 1;
                a.has_left = true;
                a.left = [Spot::new(n, 0), Spot::new(n, 1), Spot::new(n, 2), Spot::new(n, 3)];
                a.dleft = [Spot::new(n, 0), Spot::new(n, 0), Spot::new(n, 1), Spot::new(n, 2)];
            }
            if top {
                let n = at.index - step;
                if same(n) {
                    a.has_top = true;
                    a.top = n;
                }
                if left && same(n - 1) {
                    a.has_tl = true;
                    a.dleft[0] = Spot::new(n - 1, 3);
                }
                if at.x + 1 < mbw && same(n + 1) {
                    a.has_tr = true;
                    a.tr = n + 1;
                }
            }
            return a;
        }
        // Paren runt om, med det övre makroblockets plats.
        let pair = at.index - if at.bottom { mbw } else { 0 };
        let above = pair >= 2 * mbw;
        let is_field = |n: usize| self.ctx[n].flags & FIELD != 0;
        if at.x > 0 && same(pair - 1) {
            let n = pair - 1;
            let m = n + mbw;
            a.has_left = true;
            a.alike = is_field(n) == at.field;
            if a.alike {
                let n = if at.bottom { m } else { n };
                a.left = [Spot::new(n, 0), Spot::new(n, 1), Spot::new(n, 2), Spot::new(n, 3)];
                a.dleft = [Spot::new(n, 0), Spot::new(n, 0), Spot::new(n, 1), Spot::new(n, 2)];
            } else if !at.field {
                // Helbild med fält till vänster: varannan rad ur vart fält.
                if at.bottom {
                    a.left = [Spot::new(n, 2), Spot::new(n, 2), Spot::new(n, 3), Spot::new(n, 3)];
                    a.dleft = [Spot::new(m, 1), Spot::new(m, 2), Spot::new(m, 2), Spot::new(m, 3)];
                } else {
                    a.left = [Spot::new(n, 0), Spot::new(n, 0), Spot::new(n, 1), Spot::new(n, 1)];
                    a.dleft = [Spot::new(m, 0), Spot::new(m, 0), Spot::new(m, 0), Spot::new(m, 1)];
                }
            } else {
                // Fält med helbilder till vänster: varannan rad ur hela paret.
                a.left = [Spot::new(n, 0), Spot::new(n, 2), Spot::new(m, 0), Spot::new(m, 2)];
                a.dleft = [Spot::new(n, 0), Spot::new(n, 1), Spot::new(n, 3), Spot::new(m, 1)];
            }
            // Hörnet för det nedre makroblocket i en helbild ligger i
            // paret till vänster, och är redan satt ovan för fält där.
            if at.bottom && !at.field {
                a.has_tl = true;
                if !is_field(n) {
                    a.dleft[0] = Spot::new(n, 3);
                }
            }
        }
        if at.bottom && !at.field {
            // Det övre i paret ligger rakt ovanför.
            a.has_top = true;
            a.top = pair;
            return a;
        }
        if above {
            let n = pair - 2 * mbw;
            // Bara ett övre fält under ett par av fält ser parets övre.
            let pick = |n: usize| if at.field && !at.bottom && is_field(n) { n } else { n + mbw };
            if same(n) {
                a.has_top = true;
                a.top = pick(n);
                a.alike &= is_field(n) == at.field;
            }
            if at.x > 0 && same(n - 1) {
                a.has_tl = true;
                a.dleft[0] = Spot::new(pick(n - 1), 3);
                a.alike &= is_field(n - 1) == at.field;
            }
            if at.x + 1 < mbw && same(n + 1) {
                a.has_tr = true;
                a.tr = pick(n + 1);
                a.alike &= is_field(n + 1) == at.field;
            }
        }
        a
    }

    /// mb_field_decoding_flag när den inte står i strömmen (7.4.4): som
    /// paret till vänster, annars som paret ovanför, annars helbild. Och
    /// ctxIdxInc för den när den gör det (9.3.3.1.1.1).
    fn pair_beside(&self, addr: usize, id: u16) -> (bool, usize) {
        let mbw = self.frame.mbw;
        let (x, py) = self.pair_place(addr);
        let index = 2 * py * mbw + x;
        let pair = |has: bool, n: usize| if has { Some(&self.ctx[n]).filter(|n| n.slice == id).map(|n| n.flags & FIELD != 0) } else { None };
        let (left, above) = (pair(x > 0, index.wrapping_sub(1)), pair(py > 0, index.wrapping_sub(2 * mbw)));
        (left.or(above).unwrap_or(false), usize::from(left == Some(true)) + usize::from(above == Some(true)))
    }

    /// Ställer in sig på nästa makroblock i en bild utan par. Oftast ligger
    /// det till höger om det förra, i samma skiva, och då räcker det att gå ett
    /// steg åt höger.
    #[inline(always)]
    fn advance(&mut self, addr: usize, s: &SliceCtx) {
        let mbw = self.frame.mbw;
        let Cur { at, around: a, .. } = &mut self.cur;
        if self.placed != (addr, s.id) || at.x + 1 >= mbw || !a.has_left {
            self.locate(addr, false, s);
        } else {
            at.x += 1;
            at.index += 1;
            at.luma += 16;
            at.chroma += if self.frame.geometry.chroma == 3 { 16 } else { 8 };
            for row in 0..4 {
                a.left[row].0 += 1;
                a.dleft[row].0 += 1;
            }
            // Ovanför har alla flyttats ett steg: det som var till höger är nu
            // rakt upp, och det som var rakt upp är nu till vänster.
            let step = mbw * at.step;
            (a.has_tl, a.has_top) = (a.has_top, a.has_tr);
            let up = at.index.wrapping_sub(step);
            // Platserna läses bara när grannen finns.
            a.dleft[0] = Spot::new(up.wrapping_sub(1), 3);
            a.top = up;
            a.tr = up.wrapping_add(1);
            a.has_tr = at.index >= step && at.x + 1 < mbw && self.ctx[a.tr].slice == s.id;
            // Raden ovanför ligger längre bort än de närmaste.
            let soon = std::ptr::from_ref(&self.ctx[up.wrapping_add(3)]).cast::<u8>();
            lanes::fetch(soon);
            lanes::fetch(soon.wrapping_add(64));
        }
        self.placed = (addr + 1, s.id);
    }

    /// Ställer in sig på ett makroblock.
    fn locate(&mut self, addr: usize, field: bool, s: &SliceCtx) {
        let at = self.place(addr, field);
        self.cur.around = self.around(&at, s.id);
        self.cur.at = at;
    }

    /// Går från det övre makroblocket i ett par till det nedre, som är av samma
    /// slag. När grannarna också är det ligger de lika, fast en rad ner.
    #[inline(always)]
    fn descend(&mut self, addr: usize, s: &SliceCtx) {
        let mbw = self.frame.mbw;
        let g = self.frame.geometry;
        if !self.cur.around.alike || self.cur.at.bottom {
            return self.locate(addr, self.cur.at.field, s);
        }
        let Cur { at, around: a, .. } = &mut self.cur;
        let pair = at.index;
        at.index += mbw;
        at.bottom = true;
        let down = if at.field { 1 } else { 16 };
        at.luma += down * g.stride(0);
        at.chroma += if at.field { 1 } else { g.chroma_height() } * g.stride(1);
        if a.has_left {
            for row in 0..4 {
                a.left[row].0 += mbw as u64;
                a.dleft[row].0 += mbw as u64;
            }
        }
        if at.field {
            // Det nedre fältet i paren ovanför.
            at.parity = true;
            if a.has_top {
                a.top += mbw;
            }
            if a.has_tl {
                a.dleft[0].0 += if a.has_left { 0 } else { mbw as u64 };
            }
            if a.has_tr {
                a.tr += mbw;
            }
        } else {
            // Det övre i paret ligger rakt ovanför, och det till vänster om det
            // är hörnet. Till höger är inget avkodat.
            at.y += 16;
            (a.has_top, a.top) = (true, pair);
            (a.has_tl, a.has_tr) = (a.has_left, false);
            if a.has_left {
                a.dleft[0] = Spot::new(pair - 1, 3);
            }
        }
    }

    /// ctxIdxInc för mb_skip_flag (9.3.3.1.1.1).
    fn skip_inc(&self) -> usize {
        let a = &self.cur.around;
        usize::from(a.has_left && self.ctx[a.left[0].mb()].flags & SKIP == 0) + usize::from(a.has_top && self.ctx[a.top].flags & SKIP == 0)
    }

    /// Börjar en skiva.
    pub fn begin(&mut self, slice: Rc<SliceCtx>) {
        self.next = slice.first_mb;
        self.qp = slice.qp;
        self.last_dqp = false;
        self.single &= slice.kind != 1;
        self.find_origins(&slice);
        self.find_keys(&slice);
        self.slices.push(slice);
    }

    /// Räknar ut nyckeln för varje plats i skivans listor.
    fn find_keys(&mut self, s: &SliceCtx) {
        for (way, lists) in self.keys.iter_mut().enumerate().take(if self.frame.mbaff { 3 } else { 1 }) {
            for (list, keys) in lists.iter_mut().enumerate() {
                for (index, out) in keys.iter_mut().enumerate() {
                    let field = way > 0;
                    *out = if index >> u32::from(field) < s.lists[list].len() {
                        let entry = s.target(list, index, field, way == 2);
                        (s.key(self.frame, entry), entry.long_term)
                    } else {
                        (surface::NO_REF, false)
                    };
                }
            }
        }
    }

    /// Avkodar makroblock till slutet av raden eller skivan. Svaret är
    /// sant när skivan är slut.
    pub fn run<S: Source>(&mut self, src: &mut S, s: &SliceCtx, canvas: &mut Canvas<P>) -> Res<bool> {
        let row = self.row_length();
        // Där raden tar slut: divisionen är långsam, så den görs en gång.
        let border = self.next - self.next % row + row;
        loop {
            if self.next >= s.limit {
                // Skivan går in i nästa, eller ut ur bilden.
                return Err(Fault::Invalid("skivan tar inte slut"));
            }
            if S::WRITES && self.next + if self.frame.mbaff { 2 } else { 1 } >= s.limit {
                src.hint(Hint::Last);
            }
            let end = if self.frame.mbaff { self.pair(src, s, canvas)? } else { self.single(src, s, canvas)? };
            if src.overrun() {
                return Err(Fault::End);
            }
            if end {
                return Ok(true);
            }
            if self.next >= border {
                return Ok(false);
            }
        }
    }

    /// Hämtar det av bilden som makroblocken längre fram på raden ska skriva i,
    /// så att det inte blir kö dit. En cacherad räcker till flera makroblock, så
    /// vart och ett tar sin del av raderna. I en bild med par gäller det hela
    /// paret.
    #[inline(always)]
    fn soon<const ROWS: usize>(&self, canvas: &Canvas<P>, x: usize, luma_at: usize, chroma_at: usize, step: usize) {
        const LINE: usize = 64;
        let share = per_line::<P>();
        let g = &self.frame.geometry;
        let (stride, cstride) = (g.stride(0) * step, g.stride(1) * step);
        let [luma, cb, cr] = &canvas.planes;
        let from = luma.data.as_ptr().wrapping_add(luma_at.wrapping_sub(luma.start) + x % share * (ROWS / share) * stride).wrapping_byte_add(LINE * size_of::<P>());
        for row in 0..ROWS / share {
            lanes::fetch_to_write(from.wrapping_add(row * stride));
        }
        if g.chroma != 0 {
            for out in [cb, cr] {
                let from = out.data.as_ptr().wrapping_add(chroma_at.wrapping_sub(out.start) + x % (2 * share) * (ROWS / 4 / share) * cstride).wrapping_byte_add(2 * LINE);
                for row in 0..ROWS / 4 / share {
                    lanes::fetch_to_write(from.wrapping_add(row * cstride));
                }
            }
        }
    }

    /// Ett makroblock i en bild utan par.
    fn single<S: Source>(&mut self, src: &mut S, s: &SliceCtx, canvas: &mut Canvas<P>) -> Res<bool> {
        self.advance(self.next, s);
        let Place { x, luma, chroma, step, .. } = self.cur.at;
        self.soon::<16>(canvas, x, luma, chroma, step);
        if S::WRITES && s.kind == 1 && !s.direct_spatial {
            src.hint(Hint::Direct(self.direct_fits(s, canvas)));
        }
        if s.kind != 2 && src.skip(s.kind == 1, self.skip_inc())? {
            self.skipped(s, canvas);
        } else {
            self.macroblock(src, s, canvas)?;
        }
        self.next += 1;
        src.end()
    }

    /// Ett par i en bild med både fält och helbilder (7.3.4).
    fn pair<S: Source>(&mut self, src: &mut S, s: &SliceCtx, canvas: &mut Canvas<P>) -> Res<bool> {
        let addr = self.next;
        self.paired = (addr / 2, self.pair_place(addr));
        let (inferred, inc) = self.pair_beside(addr, s.id);
        let mut field = inferred;
        let mut top_skipped = false;
        let g = &self.frame.geometry;
        let (x, row) = self.pair_place(addr);
        self.soon::<32>(canvas, x, 32 * row * g.stride(0) + 16 * x, 2 * g.chroma_height() * row * g.stride(1) + g.chroma_width() * x, 1);
        if S::WRITES && s.kind == 1 && !s.direct_spatial {
            // Det ska gå för båda makroblocken, som fält och som helbild.
            let mut fits = true;
            for (part, as_field) in [(0, false), (1, false), (0, true), (1, true)] {
                self.locate(addr + part, as_field, s);
                fits &= self.direct_fits(s, canvas);
            }
            src.hint(Hint::Direct(fits));
        }
        if s.kind != 2 {
            self.locate(addr, inferred, s);
            top_skipped = src.skip(s.kind == 1, self.skip_inc())?;
        }
        let between = |src: &mut S| -> Res<()> {
            // Med CAVLC kan skivan ta slut här, men ett halvt par får
            // inte finnas.
            if !S::CABAC && src.end()? { Err(Fault::Invalid("skivan slutar mitt i ett par")) } else { Ok(()) }
        };
        if !top_skipped {
            field = src.field(inc)?;
            if s.kind == 2 || field != inferred {
                self.locate(addr, field, s);
            }
            self.macroblock(src, s, canvas)?;
            between(src)?;
            self.descend(addr + 1, s);
            if s.kind != 2 && src.skip(s.kind == 1, self.skip_inc())? {
                self.skipped(s, canvas);
            } else {
                self.macroblock(src, s, canvas)?;
            }
        } else {
            between(src)?;
            // Det nedre ska se att det övre är överhoppat, fast det inte
            // är avkodat än.
            let top = self.cur.at.index;
            let first = (self.cur.at, self.cur.around);
            (self.ctx[top].slice, self.ctx[top].flags) = (s.id, SKIP | if inferred { FIELD } else { 0 });
            // Flaggan är inte läst än: det nedre makroblockets grannar
            // räknas ut med den gissade (7.3.4).
            self.descend(addr + 1, s);
            let second = (self.cur.at, self.cur.around);
            let bottom_skipped = src.skip(s.kind == 1, self.skip_inc())?;
            if !bottom_skipped {
                field = src.field(inc)?;
            }
            if field == inferred {
                (self.cur.at, self.cur.around) = first;
            } else {
                self.locate(addr, field, s);
            }
            self.skipped(s, canvas);
            if field == inferred {
                (self.cur.at, self.cur.around) = second;
            } else {
                self.locate(addr + 1, field, s);
            }
            if bottom_skipped {
                self.skipped(s, canvas);
            } else {
                self.macroblock(src, s, canvas)?;
            }
        }
        self.seen.counts[if field { seen::FIELD_MB } else { seen::FRAME_MB_IN_MBAFF }] += 2;
        let a = &self.cur.around;
        let other = |has: bool, n: usize| has && (self.ctx[n].flags & FIELD != 0) != field;
        if other(a.has_left, a.left[0].mb()) || (!(self.cur.at.bottom && !field) && other(a.has_top, a.top)) {
            self.seen.counts[seen::MIXED_PAIRS] += 1;
        }
        self.next += 2;
        src.end()
    }

    /// Ett makroblock som står i strömmen (7.3.5).
    fn macroblock<S: Source>(&mut self, src: &mut S, s: &SliceCtx, canvas: &mut Canvas<P>) -> Res<()> {
        let a = &self.cur.around;
        let (left, top) = (&self.ctx[a.left[0].mb()], &self.ctx[a.top]);
        let other = |has: bool, n: &MbCtx, flag: u16| usize::from(has && n.flags & flag == 0);
        let inc = match s.kind {
            2 => other(a.has_left, left, INXN) + other(a.has_top, top, INXN),
            1 => other(a.has_left, left, DIRECT) + other(a.has_top, top, DIRECT),
            _ => 0,
        };
        self.cur.flags = if self.cur.at.field { FIELD } else { 0 };
        if S::WRITES {
            let e = self.edge();
            src.hint(Hint::Around([e.left[0], e.left[3]], e.top, e.corner[0], e.corner[2] != e.left[2]));
        }
        let kind = src.mb_type(s.kind, inc)?;
        let intra = match s.kind {
            0 => kind.checked_sub(5),
            1 => kind.checked_sub(23),
            _ => Some(kind),
        };
        match intra {
            Some(25) => self.pcm(src, s, canvas),
            Some(kind) => self.intra(src, s, canvas, kind),
            None => self.inter(src, s, canvas, kind),
        }
    }

    /// Vilka bildpunkter runt makroblocket som förutsägelse inom bilden
    /// får använda: de ska höra till skivan, och med
    /// constrained_intra_pred till makroblock som själva är intra.
    fn edge(&self) -> Edge {
        let a = &self.cur.around;
        let at = &self.cur.at;
        let constrained = self.frame.picture.pps.constrained_intra_pred;
        let usable = |n: usize| !constrained || self.ctx[n].flags & INTRA != 0;
        let mut e = Edge::default();
        if a.has_left {
            // Paret till vänster, om bilden har par.
            let pair = at.index - if at.bottom { self.frame.mbw } else { 0 } - 1;
            if self.frame.mbaff && (self.ctx[pair].flags & FIELD != 0) != at.field {
                let (upper, lower) = (usable(pair), usable(pair + self.frame.mbw));
                // Ett fält har parets övre intill sin övre halva. En
                // helbild har vartannat prov ur vart fält.
                e.left = if at.field { [upper, upper, lower, lower] } else { [upper && lower; 4] };
            } else {
                e.left = [usable(a.left[0].mb()); 4];
            }
            for row in 1..4 {
                e.corner[row] = usable(a.dleft[row].mb());
            }
        }
        e.corner[0] = a.has_tl && usable(a.dleft[0].mb());
        e.top = a.has_top && usable(a.top);
        e.top_right = a.has_tr && usable(a.tr);
        e
    }

    /// Grannarna för ett 4x4-block i Intra_4x4.
    pub fn avail4(&self, bx: usize, by: usize) -> Avail {
        let e = &self.cur.edge;
        // Blocket snett upp till höger inom makroblocket är avkodat
        // bara på de här platserna.
        const INSIDE: u16 = 0b0101_0111_0101_0000;
        Avail {
            left: bx > 0 || e.left[by],
            top: by > 0 || e.top,
            top_left: match (bx > 0, by > 0) {
                (true, true) => true,
                (true, false) => e.top,
                (false, _) => e.corner[by],
            },
            top_right: if by == 0 {
                if bx < 3 { e.top } else { e.top_right }
            } else {
                INSIDE >> (by * 4 + bx) & 1 != 0
            },
        }
    }

    /// Grannarna för ett 8x8-block i Intra_8x8.
    pub fn avail8(&self, bx: usize, by: usize) -> Avail {
        let e = &self.cur.edge;
        Avail {
            left: bx > 0 || (e.left[2 * by] && e.left[2 * by + 1]),
            top: by > 0 || e.top,
            top_left: match (bx > 0, by > 0) {
                (true, true) => true,
                (true, false) => e.top,
                (false, _) => e.corner[2 * by],
            },
            top_right: match (bx, by) {
                (0, 0) => e.top,
                (1, 0) => e.top_right,
                (0, _) => true,
                _ => false,
            },
        }
    }

    /// mb_qp_delta och det nya QPY (7-37).
    pub(super) fn qp_delta<S: Source>(&mut self, src: &mut S) -> Res<()> {
        let offset = self.frame.qp_offset;
        if S::WRITES {
            src.hint(Hint::Qp { now: self.qp, lowest: -offset });
        }
        let delta = src.qp_delta(usize::from(self.last_dqp))?;
        let range = 26 + offset / 2;
        if delta < -range || delta >= range {
            return Err(Fault::Invalid("mb_qp_delta"));
        }
        self.last_dqp = delta != 0;
        self.qp = (self.qp + delta + 52 + 2 * offset) % (52 + offset) - offset;
        Ok(())
    }

    /// ctxIdxInc för transform_size_8x8_flag (9.3.3.1.1.10).
    pub(super) fn transform8_inc(&self) -> usize {
        let a = &self.cur.around;
        usize::from(a.has_left && self.ctx[a.left[0].mb()].flags & T8 != 0) + usize::from(a.has_top && self.ctx[a.top].flags & T8 != 0)
    }

    /// Grannarnas bidrag till coded_block_pattern (9.3.3.1.1.4). I_PCM
    /// sparas med alla bitar satta, och överhoppade med alla nollade.
    pub(super) fn cbp_ctx(&self) -> CbpCtx {
        let a = &self.cur.around;
        let mut c = CbpCtx::default();
        if a.has_left {
            for k in 0..2 {
                let (n, row) = a.left[2 * k].both();
                c.a[k] = self.ctx[n].cbp >> ((row >> 1) * 2 + 1) & 1 == 0;
            }
            let chroma = self.ctx[a.left[0].mb()].cbp >> 4;
            c.chroma_a = [chroma != 0, chroma == 2];
        }
        if a.has_top {
            let n = &self.ctx[a.top];
            c.b = [n.cbp >> 2 & 1 == 0, n.cbp >> 3 & 1 == 0];
            c.chroma_b = [n.cbp >> 4 != 0, n.cbp >> 4 == 2];
        }
        c
    }

    /// I_PCM: proven står som de är.
    fn pcm<S: Source>(&mut self, src: &mut S, s: &SliceCtx, canvas: &mut Canvas<P>) -> Res<()> {
        let g = self.frame.geometry;
        let count = 256 + if g.chroma == 0 { 0 } else { 2 * g.chroma_width() * g.chroma_height() };
        let mut dots = [0; 768];
        let result = src.pcm(u32::from(g.depth), &mut dots[..count]);
        let at = self.cur.at;
        if result.is_ok() {
            let stride = g.stride(0) * at.step;
            let luma = &mut canvas.planes[0];
            for (y, row) in dots[..256].chunks_exact(16).enumerate() {
                let out = &mut luma.data[at.luma - luma.start + y * stride..][..16];
                for (o, &v) in out.iter_mut().zip(row) {
                    *o = P::put(v);
                }
            }
            if g.chroma != 0 {
                let (stride, w, h) = (g.stride(1) * at.step, g.chroma_width(), g.chroma_height());
                for plane in 0..2 {
                    let out = &mut canvas.planes[1 + plane];
                    for (y, row) in dots[256 + plane * w * h..][..w * h].chunks_exact(w).enumerate() {
                        let line = &mut out.data[at.chroma - out.start + y * stride..][..w];
                        for (o, &v) in line.iter_mut().zip(row) {
                            *o = P::put(v);
                        }
                    }
                }
            }
        }
        result?;
        self.cur.flags |= INTRA | PCM;
        self.cur.cbp = 0x2f;
        self.cur.nnz = [if S::CABAC { 1 } else { 16 }; 48];
        self.cur.dc = 7;
        self.cur.nz = 0xffff;
        self.cur.intra = [2; 16];
        self.cur.chroma_mode = 0;
        self.last_dqp = false;
        self.seen.counts[seen::PCM] += 1;
        // Filtret räknar I_PCM som QPY 0 (8.7.2.2), och det gör också
        // standardens egen avkodare. Vid fler än 8 bitar räknar libx264
        // och FFmpeg i stället med det lägsta steget, −QpBdOffset.
        self.store(s, canvas, 0);
        Ok(())
    }

    /// Ett makroblock som förutsägs inom bilden.
    fn intra<S: Source>(&mut self, src: &mut S, s: &SliceCtx, canvas: &mut Canvas<P>, kind: u32) -> Res<()> {
        let frame = self.frame;
        let pps = &frame.picture.pps;
        self.cur.flags |= INTRA;
        if s.kind != 2 {
            self.seen.counts[seen::INTRA_IN_INTER] += 1;
        }
        self.cur.edge = self.edge();
        let e = self.cur.edge;
        let (whole_left, corner) = (e.left.iter().all(|&l| l), e.corner[0]);
        if kind == 0 {
            self.cur.flags |= INXN;
            if pps.transform_8x8_mode && src.transform8(self.transform8_inc())? {
                self.cur.flags |= T8;
            }
            self.intra_modes(src)?;
            self.seen.counts[if self.cur.flags & T8 != 0 { seen::I8X8 } else { seen::I4X4 }] += 1;
        } else {
            self.cur.flags |= I16;
            self.cur.i16_mode = ((kind - 1) % 4) as u8;
            self.cur.cbp = ((((kind - 1) / 4) % 3) << 4) as u8 | if kind >= 13 { 15 } else { 0 };
            self.cur.intra = [2; 16];
            if !intra::large_mode_allowed(self.cur.i16_mode, false, whole_left, e.top, corner) {
                return Err(Fault::Invalid("Intra_16x16 utan grannar"));
            }
            self.seen.counts[seen::I16X16] += 1;
        }
        self.cur.chroma_mode = 0;
        if frame.geometry.sparse() {
            let a = &self.cur.around;
            let term = |has: bool, n: &MbCtx| usize::from(has && n.flags & INTRA != 0 && n.flags & PCM == 0 && n.chroma_mode != 0);
            let inc = term(a.has_left, &self.ctx[a.left[0].mb()]) + term(a.has_top, &self.ctx[a.top]);
            let mut allowed = 0u8;
            if S::WRITES {
                for mode in 0..4 {
                    allowed |= u8::from(intra::large_mode_allowed(mode, true, whole_left, e.top, corner)) << mode;
                }
            }
            let mode = src.chroma_mode(inc, allowed)?;
            if !intra::large_mode_allowed(mode, true, whole_left, e.top, corner) {
                return Err(Fault::Invalid("intra_chroma_pred_mode utan grannar"));
            }
            self.cur.chroma_mode = mode;
        }
        if kind == 0 {
            let ctx = self.cbp_ctx();
            self.cur.cbp = src.cbp(true, frame.geometry.sparse(), &ctx)?;
        }
        if self.cur.cbp != 0 || kind != 0 {
            self.qp_delta(src)?;
            self.residual(src)?;
        } else {
            self.last_dqp = false;
            self.no_residual();
        }
        self.reconstruct_intra(canvas);
        self.store(s, canvas, self.qp);
        Ok(())
    }

    /// Lägena för Intra_4x4 eller Intra_8x8 (8.3.1.1 och 8.3.2.1).
    fn intra_modes<S: Source>(&mut self, src: &mut S) -> Res<()> {
        let a = self.cur.around;
        let large = self.cur.flags & T8 != 0;
        // Grannarnas lägen: kolumnen till vänster och raden ovanför.
        let mut left = [-1i8; 4];
        let mut top = [-1i8; 4];
        if a.has_left {
            for (by, out) in left.iter_mut().enumerate() {
                let (n, row) = a.left[by].both();
                // Ett 8x8-block ser 4x4-blocket överst i grannens 8x8. En
                // helbild bredvid ett fält ser i stället det nedersta
                // för sitt nedre vänstra block (8.3.2.1, n lika med 3).
                let below = by == 2 && !self.cur.at.field && self.ctx[n].flags & FIELD != 0;
                let row = if !large { row } else if below { row | 1 } else { row & !1 };
                *out = self.ctx[n].intra[row * 4 + 3];
            }
        }
        if a.has_top {
            for (bx, out) in top.iter_mut().enumerate() {
                // Och det till vänster i grannens 8x8.
                let col = if large { bx & !1 } else { bx };
                *out = self.ctx[a.top].intra[12 + col];
            }
        }
        let (count, size) = if large { (4, 2) } else { (16, 1) };
        for block in 0..count {
            let raster = usize::from(RASTER[if large { block * 4 } else { block }]);
            let (bx, by) = (raster % 4, raster / 4);
            let beside = if bx > 0 { self.cur.intra[raster - 1] as i8 } else { left[by] };
            let above = if by > 0 { self.cur.intra[raster - 4] as i8 } else { top[bx] };
            let predicted = if beside < 0 || above < 0 { 2 } else { beside.min(above) as u8 };
            let avail = if large { self.avail8(bx / 2, by / 2) } else { self.avail4(bx, by) };
            let mut allowed = 0u16;
            if S::WRITES {
                for mode in 0..9 {
                    allowed |= u16::from(intra::mode_allowed(mode, avail)) << mode;
                }
            }
            let mode = src.intra_mode(predicted, allowed)?;
            if !intra::mode_allowed(mode, avail) {
                return Err(Fault::Invalid("läge inom bilden utan grannar"));
            }
            for y in 0..size {
                for x in 0..size {
                    self.cur.intra[raster + y * 4 + x] = mode;
                }
            }
        }
        Ok(())
    }

    /// Inget står om koefficienter.
    pub(super) fn no_residual(&mut self) {
        let c = &mut self.cur;
        (c.coded, c.full, c.nz, c.dc, c.plain) = ([0; 3], [0; 3], 0, 0, false);
        (c.chroma_coded, c.chroma_full) = ([0; 2], [0; 2]);
        c.nnz = [0; 48];
    }

    /// residual() i 7.3.5.3: koefficienterna läses, skalas och läggs på
    /// plats i `coef` (8.5.6 till 8.5.12).
    pub(super) fn residual<S: Source>(&mut self, src: &mut S) -> Res<()> {
        self.no_residual();
        // Ett förlustfritt makroblock har varken skalning eller transform (8.5).
        self.cur.plain = self.frame.lossless && self.qp + self.frame.qp_offset == 0;
        self.seen.counts[seen::LOSSLESS] += u64::from(self.cur.plain);
        self.residual_whole::<S, 0>(src)?;
        match self.frame.geometry.chroma {
            0 => Ok(()),
            // I 4:4:4 följer Cb och Cr, kodade precis som luman.
            3 => {
                self.residual_whole::<S, 1>(src)?;
                self.residual_whole::<S, 2>(src)
            }
            _ => self.residual_sparse(src),
        }
    }

    /// Grannarnas bidrag till coded_block_flag eller nC, för två grannar.
    #[inline(always)]
    fn context<S: Source>(a: u8, b: u8) -> u32 {
        let (a, b) = (u32::from(a), u32::from(b));
        if S::CABAC {
            a + 2 * b
        } else if a < 64 && b < 64 {
            (a + b + 1) >> 1
        } else {
            (a + b) & 63
        }
    }

    /// residual_luma() för luman, eller för Cb eller Cr i 4:4:4.
    fn residual_whole<S: Source, const PLANE: usize>(&mut self, src: &mut S) -> Res<()> {
        let plane = PLANE;
        let frame = self.frame;
        let g = frame.geometry;
        let plain = self.cur.plain;
        let flags = self.cur.flags;
        let (intra, field, cbp) = (flags & INTRA != 0, self.cur.at.interlaced, self.cur.cbp);
        let a = self.cur.around;
        // Grannarnas antal eller flaggor. Den som saknas räknas olika.
        let none: u8 = if S::CABAC { u8::from(intra) } else { 64 };
        let context = Self::context::<S>;
        // Planets egen del av det som sparas.
        let (base, coefs, term) = (16 * plane, 256 * plane, 1u8 << plane);
        let mut left = [none; 4];
        let mut top = [none; 4];
        if a.has_left {
            for (by, out) in left.iter_mut().enumerate() {
                let (n, row) = a.left[by].both();
                *out = self.ctx[n].nnz[base + row * 4 + 3];
            }
        }
        if a.has_top {
            top.copy_from_slice(&self.ctx[a.top].nnz[base + 12..base + 16]);
        }
        let qp = if plane == 0 { self.qp } else { frame.qpc(plane - 1, self.qp) } + frame.qp_offset;
        let rem = (qp % 6) as usize;
        let list = if intra { plane } else { 3 + plane };
        let scan = &SCAN4[usize::from(field)];
        let limit = span(g.depth);
        if flags & I16 != 0 {
            // Intra16x16DCLevel, med grannarna till block 0 (9.2.1).
            let ctx = if S::CABAC {
                let term = |has: bool, n: &MbCtx| if has { u32::from(n.dc & term != 0) } else { u32::from(none) };
                term(a.has_left, &self.ctx[a.left[0].mb()]) + 2 * term(a.has_top, &self.ctx[a.top])
            } else {
                context(left[0], top[0])
            };
            if S::WRITES {
                // DC och resten delar på utrymmet i varje block.
                src.hint(Hint::Step(room(limit / 2, Scaler::new(qp, 6).apply(1024, frame.scales.l4[plane][rem][0]))));
            }
            let mut c = [0i32; 16];
            let found = src.block(LUMA_DC + PLANES[plane], ctx, 16, field, |k, level| c[transform::turn4(usize::from(scan[k]))] = level)?;
            if found != 0 {
                self.cur.dc |= term;
                let (f, scaler, scale) =
                    if plain { (c, Scaler::PLAIN, 1) } else { (transform::luma_dc(&c), Scaler::new(qp, 6), frame.scales.l4[plane][rem][0]) };
                for (block, &raster) in RASTER.iter().enumerate() {
                    let value = scaler.apply(f[usize::from(raster)], scale);
                    self.coef[coefs + block * 16] = P::Coef::put(value);
                    self.cur.coded[plane] |= u16::from(value != 0) << block;
                }
            }
        }
        let (scaler4, scales4): (_, &[u16]) = if plain { (Scaler::PLAIN, &transform::ONES[..16]) } else { (Scaler::new(qp, 4), &frame.scales.l4[list][rem]) };
        let scales4: &[u16; 16] = scales4.try_into().unwrap();
        if flags & T8 == 0 {
            let dc_apart = flags & I16 != 0;
            let cat = PLANES[plane] + if dc_apart { LUMA_AC } else { LUMA_4X4 };
            let place = Spread { scan, scaler: scaler4, scales: scales4, skip: usize::from(dc_apart) };
            for block in 0..16 {
                if cbp >> (block / 4) & 1 == 0 {
                    continue;
                }
                let raster = usize::from(RASTER[block]);
                let (bx, by) = (raster % 4, raster / 4);
                let beside = if bx > 0 { self.cur.nnz[base + raster - 1] } else { left[by] };
                let above = if by > 0 { self.cur.nnz[base + raster - 4] } else { top[bx] };
                let out = self.coef[coefs + block * 16..].first_chunk_mut().unwrap();
                if S::WRITES {
                    let share = if flags & I16 != 0 { limit / 2 } else { limit };
                    src.hint(Hint::Step(room(share, scaler4.apply(1024, largest(scales4)))));
                }
                let (found, last) = src.spread(cat, context(beside, above), field, place, out)?;
                self.cur.nnz[base + raster] = found;
                if found != 0 {
                    self.cur.coded[plane] |= 1 << block;
                    self.cur.full[plane] |= u16::from(last != 0) << block;
                    self.cur.nz |= u16::from(plane == 0) << raster;
                }
            }
        } else {
            let large = 2 * plane + usize::from(!intra);
            let (scaler8, scales8) = if plain { (Scaler::PLAIN, &transform::ONES) } else { (Scaler::new(qp, 6), &frame.scales.l8[large][rem]) };
            let scan8 = &SCAN8[usize::from(field)];
            for block in 0..4 {
                if cbp >> block & 1 == 0 {
                    continue;
                }
                let corner = usize::from(RASTER[block * 4]);
                let out = &mut self.coef[coefs + block * 64..][..64];
                let mut last = 0;
                let mut any = false;
                if S::WRITES {
                    src.hint(Hint::Step(room8(frame, large, qp)));
                }
                if S::CABAC {
                    // coded_block_flag står bara i 4:4:4, och då räknas bara grannar
                    // som själva har 8x8-transform, och I_PCM (9.3.3.1.1.9).
                    let ctx = if g.chroma != 3 {
                        UNFLAGGED
                    } else {
                        let (bx, by) = (corner % 4, corner / 4);
                        let same = |has: bool, n: usize, value: u8| if has && self.ctx[n].flags & (T8 | PCM) == 0 { 0 } else { value };
                        let beside = if bx > 0 { self.cur.nnz[base + corner - 1] } else { same(a.has_left, a.left[by].mb(), left[by]) };
                        let above = if by > 0 { self.cur.nnz[base + corner - 4] } else { same(a.has_top, a.top, top[bx]) };
                        context(beside, above)
                    };
                    let found = src.block(LARGE[plane], ctx, 64, field, |k, level| {
                        let at = usize::from(scan8[k]);
                        out[at] = P::Coef::put(scaler8.apply(level, scales8[at]));
                        last |= k;
                    })?;
                    any = found != 0;
                    for part in 0..4 {
                        self.cur.nnz[base + corner + (part / 2) * 4 + part % 2] = found;
                    }
                } else {
                    // Fyra block om sexton som flätas ihop till ett om 64.
                    for part in 0..4 {
                        let raster = corner + (part / 2) * 4 + part % 2;
                        let (bx, by) = (raster % 4, raster / 4);
                        let beside = if bx > 0 { self.cur.nnz[base + raster - 1] } else { left[by] };
                        let above = if by > 0 { self.cur.nnz[base + raster - 4] } else { top[bx] };
                        let found = src.block(LUMA_4X4 + PLANES[plane], context(beside, above), 16, field, |k, level| {
                            let at = usize::from(scan8[4 * k + part]);
                            out[at] = P::Coef::put(scaler8.apply(level, scales8[at]));
                            last |= 4 * k + part;
                        })?;
                        self.cur.nnz[base + raster] = found;
                        any |= found != 0;
                    }
                }
                if any {
                    self.cur.coded[plane] |= 1 << (block * 4);
                    self.cur.full[plane] |= u16::from(last != 0) << (block * 4);
                    self.cur.nz |= if plane == 0 { 0x33 << corner } else { 0 };
                }
            }
        }
        Ok(())
    }

    /// Kromat i 4:2:0 och 4:2:2.
    fn residual_sparse<S: Source>(&mut self, src: &mut S) -> Res<()> {
        let frame = self.frame;
        let g = frame.geometry;
        let (flags, plain) = (self.cur.flags, self.cur.plain);
        let (intra, field, cbp) = (flags & INTRA != 0, self.cur.at.interlaced, self.cur.cbp);
        let a = self.cur.around;
        let none: u8 = if S::CABAC { u8::from(intra) } else { 64 };
        let context = Self::context::<S>;
        let list = if intra { 0 } else { 3 };
        let scan = &SCAN4[usize::from(field)];
        let limit = span(g.depth);
        if cbp >> 4 == 0 {
            return Ok(());
        }
        // Kroma: först DC för Cb och Cr, sedan resten.
        let rows = g.chroma_height() / 4;
        let blocks = 2 * rows;
        for plane in 0..2 {
            let qpc = frame.qpc(plane, self.qp) + frame.qp_offset;
            let ctx = if S::CABAC {
                let bit = 2 << plane;
                let term = |has: bool, n: &MbCtx| if has { u32::from(n.dc & bit != 0) } else { u32::from(none) };
                term(a.has_left, &self.ctx[a.left[0].mb()]) + 2 * term(a.has_top, &self.ctx[a.top])
            } else {
                0
            };
            if S::WRITES {
                let scaled = if rows == 2 {
                    Scaler::chroma_dc(qpc).apply(1024, frame.scales.l4[list + 1 + plane][(qpc % 6) as usize][0])
                } else {
                    Scaler::new(qpc + 3, 6).apply(1024, frame.scales.l4[list + 1 + plane][((qpc + 3) % 6) as usize][0])
                };
                src.hint(Hint::Step(room(limit / 2, scaled)));
            }
            let mut c = [0i32; 8];
            let found = src.block(CHROMA_DC, ctx, blocks, field, |k, level| c[k] = level)?;
            if found == 0 {
                continue;
            }
            self.cur.dc |= 2 << plane;
            let out = &mut self.coef[256 + plane * 128..];
            let mut coded = 0u8;
            if rows == 2 {
                let c = [c[0], c[1], c[2], c[3]];
                let (f, scaler, scale) = if plain {
                    (c, Scaler::PLAIN, 1)
                } else {
                    (transform::chroma_dc_420(c), Scaler::chroma_dc(qpc), frame.scales.l4[list + 1 + plane][(qpc % 6) as usize][0])
                };
                for (block, &value) in f.iter().enumerate() {
                    out[block * 16] = P::Coef::put(scaler.apply(value, scale));
                    coded |= u8::from(out[block * 16].get() != 0) << block;
                }
            } else {
                // 4:2:2 skalar DC med ett eget qP (8.5.11.1).
                let (f, scaler, scale) = if plain {
                    // Platserna i 8-305, rad för rad.
                    ([0, 2, 1, 5, 3, 6, 4, 7].map(|k| c[k]), Scaler::PLAIN, 1)
                } else {
                    let scale = frame.scales.l4[list + 1 + plane][((qpc + 3) % 6) as usize][0];
                    (transform::chroma_dc_422(c), Scaler::new(qpc + 3, 6), scale)
                };
                for (block, &value) in f.iter().enumerate() {
                    out[block * 16] = P::Coef::put(scaler.apply(value, scale));
                    coded |= u8::from(out[block * 16].get() != 0) << block;
                }
            }
            self.cur.chroma_coded[plane] = coded;
        }
        if cbp >> 4 != 2 {
            return Ok(());
        }
        for plane in 0..2 {
            let qpc = frame.qpc(plane, self.qp) + frame.qp_offset;
            let (scaler, scales): (_, &[u16]) =
                if plain { (Scaler::PLAIN, &transform::ONES[..16]) } else { (Scaler::new(qpc, 4), &frame.scales.l4[list + 1 + plane][(qpc % 6) as usize]) };
            let scales: &[u16; 16] = scales.try_into().unwrap();
            let place = Spread { scan, scaler, scales, skip: 1 };
            let base = 16 + plane * 8;
            let mut left = [none; 4];
            let mut top = [none; 2];
            if a.has_left {
                for (by, out) in left.iter_mut().take(rows).enumerate() {
                    // I 4:2:0 svarar en kromarad mot två lumarader.
                    let (n, row) = if rows == 2 { (a.left[2 * by].mb(), a.left[2 * by].both().1 >> 1) } else { a.left[by].both() };
                    *out = self.ctx[n].nnz[base + row * 2 + 1];
                }
            }
            if a.has_top {
                top.copy_from_slice(&self.ctx[a.top].nnz[base + blocks - 2..base + blocks]);
            }
            for block in 0..blocks {
                let (bx, by) = (block % 2, block / 2);
                let beside = if bx > 0 { self.cur.nnz[base + block - 1] } else { left[by] };
                let above = if by > 0 { self.cur.nnz[base + block - 2] } else { top[bx] };
                let out = self.coef[256 + plane * 128 + block * 16..].first_chunk_mut().unwrap();
                if S::WRITES {
                    src.hint(Hint::Step(room(limit / 2, scaler.apply(1024, largest(scales)))));
                }
                let (found, _) = src.spread(CHROMA_AC, context(beside, above), field, place, out)?;
                self.cur.nnz[base + block] = found;
                if found != 0 {
                    self.cur.chroma_coded[plane] |= 1 << block;
                    self.cur.chroma_full[plane] |= 1 << block;
                }
            }
        }
        Ok(())
    }

    /// Sparar det grannarna och senare bilder behöver. `qp` är det
    /// kantfiltret ska räkna med.
    pub fn store(&mut self, s: &SliceCtx, canvas: &mut Canvas<P>, qp: i32) {
        let frame = self.frame;
        let c = &self.cur;
        let index = c.at.index;
        let inter = c.flags & INTRA == 0;
        let out = &mut self.ctx[index];
        out.slice = s.id;
        out.flags = c.flags;
        out.cbp = c.cbp;
        out.chroma_mode = c.chroma_mode;
        out.dc = c.dc;
        out.nnz = c.nnz;
        out.refs = if inter { c.refs } else { [0; 2] };
        if c.flags & INXN != 0 {
            for (out, &mode) in out.intra.iter_mut().zip(&c.intra) {
                *out = mode as i8;
            }
        } else {
            // Grannen ser DC, eller inget alls om vi inte får användas.
            out.intra = [if inter && frame.picture.pps.constrained_intra_pred { -1 } else { 2 }; 16];
        }
        // Bildens minne är kallt, så det som strax ska skrivas hämtas nu.
        let next = canvas.info.data.as_ptr().wrapping_add(index - canvas.info.start + 4);
        for line in 0..3 {
            lanes::fetch_to_write(next.cast::<u8>().wrapping_add(64 * line));
        }
        let info = &mut canvas.info.data[index - canvas.info.start];
        info.nz = c.nz;
        info.qp = qp as i8;
        info.slice = s.id;
        info.flags = if inter { 0 } else { surface::INTRA }
            | if c.at.field { surface::FIELD } else { 0 }
            | if c.flags & T8 != 0 { surface::T8X8 } else { 0 }
            | if inter && c.shape == 0 { surface::WHOLE } else { 0 };
        for list in 0..2 {
            if !inter || (list == 1 && s.kind != 1) {
                info.mv[list] = [[0; 2]; 16];
                info.ref_idx[list] = [UNUSED; 4];
                info.ref_key[list] = [surface::NO_REF; 4];
                out.mvd[list] = [[0; 2]; 8];
                continue;
            }
            let (mv, mvd) = (&self.motion.mv[list], &self.motion.mvd[list]);
            // Index och nyckel för blocket på en plats i `Motion`.
            let mut reference = |at: usize| {
                let rf = self.motion.rf[list][at];
                if rf < 0 {
                    return (UNUSED, surface::NO_REF);
                }
                let way = if c.at.field { 1 + usize::from(c.at.bottom) } else { 0 };
                let (key, long_term) = self.keys[way][list][rf as usize % KEYS];
                self.seen.counts[seen::LONG_TERM] += u64::from(long_term);
                (rf, key)
            };
            // Överhoppat, eller direkt: ingen skillnad stod i strömmen.
            let still = c.flags & SKIP != 0 || c.direct == 15;
            if c.shape == 0 {
                // Allt står i det första blocket.
                const AT: usize = cell(0, 0);
                let (index, key) = reference(AT);
                (info.mv[list], info.ref_idx[list], info.ref_key[list]) = ([mv[AT]; 16], [index; 4], [key; 4]);
                out.mvd[list] = [if still { [0; 2] } else { mvd[AT] }; 8];
                continue;
            }
            for by in 0..4 {
                let at = cell(0, by);
                info.mv[list][by * 4..by * 4 + 4].copy_from_slice(&mv[at..at + 4]);
                // Högra kolumnen av |mvd|, och understa raden före den.
                out.mvd[list][4 + by] = mvd[at + 3];
            }
            out.mvd[list][..4].copy_from_slice(&mvd[cell(0, 3)..cell(0, 3) + 4]);
            if still {
                out.mvd[list] = [[0; 2]; 8];
            }
            for block in 0..4 {
                (info.ref_idx[list][block], info.ref_key[list][block]) = reference(cell(2 * (block % 2), 2 * (block / 2)));
            }
        }
    }
}
