//! CDEF, standardens 7.15. Tar bort ringningar kring kanter: varje block om
//! 8x8 lumapunkter får en riktning, och punkterna jämnas ut längs den och,
//! svagare, tvärs emot.
//!
//! Standarden kopierar först hela bilden och skriver sedan över de block som
//! filtreras. Här filtreras bilden på plats: bara det som ska filtreras och
//! punkterna närmast runt om hämtas, till ett litet fönster som ryms i den
//! närmaste cachen.
use super::consts::*;
#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
use super::cpu;
#[cfg(any(test, target_arch = "aarch64"))]
use super::cpu::Level;
use super::plane::{Pixel, PlaneMut, PlaneRef};
use super::tables::{CDEF_DIRECTIONS, CDEF_PRI_TAPS, CDEF_SEC_TAPS, CDEF_UV_DIR, DIV_TABLE};
use super::types::{GridRef, MiView};

#[cfg(target_arch = "aarch64")]
#[path = "cdef_neon.rs"]
mod neon;
#[cfg(target_arch = "x86_64")]
#[path = "cdef_x86.rs"]
mod x86;
/// `x86` för processorer utan AVX2, se build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/cdef_sse.rs"));
}

/// Det 7.15 behöver veta om bilden.
pub struct CdefFrame<'a> {
    /// Skips per ruta.
    pub mi: MiView<'a>,
    /// cdef_idx för varje block om 64x64 lumapunkter:
    /// `at(MiRow >> 4, MiCol >> 4)`. Allt utom 0 till 7 betyder av (-1).
    pub cdef_idx: GridRef<'a, i8>,
    pub mi_rows: usize,
    pub mi_cols: usize,
    pub subsampling_x: u8,
    pub subsampling_y: u8,
    /// NumPlanes: 1 eller 3.
    pub num_planes: usize,
    pub bit_depth: u8,
    /// CdefDamping, alltså cdef_damping_minus_3 + 3.
    pub cdef_damping: u8,
    pub cdef_y_pri_strength: [u8; 8],
    /// Som i cdef_params, där 3 har blivit 4.
    pub cdef_y_sec_strength: [u8; 8],
    pub cdef_uv_pri_strength: [u8; 8],
    pub cdef_uv_sec_strength: [u8; 8],
}

/// Ett plans förminskning, och det av planet som finns: rutorna i bilden
/// (is_inside_filter_region), dock aldrig mer än vyerna rymmer.
#[derive(Clone, Copy, Default)]
struct Area {
    sub_x: usize,
    sub_y: usize,
    width: usize,
    height: usize,
}

/// Planens ytor i `CdefFrame`, och hur många plan som finns: 1 eller 3.
fn areas<P: Pixel>(f: &CdefFrame, src: &[PlaneRef<P>; 3], dst: &[PlaneMut<P>; 3]) -> ([Area; 3], usize) {
    let planes = if f.num_planes > 1 { 3 } else { 1 };
    let mut areas = [Area::default(); 3];
    for (plane, area) in areas.iter_mut().enumerate().take(planes) {
        let (sub_x, sub_y) =
            if plane == 0 { (0, 0) } else { (usize::from(f.subsampling_x.min(1)), usize::from(f.subsampling_y.min(1))) };
        let fit = |mi: usize, sub: usize, a: usize, b: usize| (mi.saturating_mul(MI_SIZE) >> sub).min(a).min(b);
        *area = Area {
            sub_x,
            sub_y,
            width: fit(f.mi_cols, sub_x, src[plane].width(), dst[plane].width()),
            height: fit(f.mi_rows, sub_y, src[plane].height(), dst[plane].height()),
        };
    }
    (areas, planes)
}

/// Så långt utanför sig själv läser ett block.
const REACH: usize = 2;
/// Sidan på ett block om 64x64 punkter med det som läses runt om, och
/// radlängden i `Window`.
const WINDOW: usize = 64 + 2 * REACH;
const WINDOW_STRIDE: usize = 72;

/// Ett block om 64x64 lumapunkter så som det var före CDEF, i ett plan, med
/// två punkter runt om där de finns i bilden.
struct Window<P> {
    data: Box<[P; WINDOW * WINDOW_STRIDE]>,
    /// De två sista kolumnerna i blocket till vänster så som de var, om det
    /// blocket är filtrerat. Annars står de kvar i bilden.
    left: Option<[[P; REACH]; WINDOW]>,
}

/// Det som följer med från en rad av block om 64x64 till nästa, och
/// arbetsminnet. Ett per bild.
pub struct CdefLines<P> {
    /// För varje plan de två raderna ovanför raden `row`, före CDEF.
    above: [Vec<P>; 3],
    below: [Vec<P>; 3],
    row: usize,
    windows: [Window<P>; 3],
    places: Places,
}

impl<P: Pixel> CdefLines<P> {
    pub fn new() -> Self {
        let window = || Window { data: Box::new([P::default(); WINDOW * WINDOW_STRIDE]), left: None };
        Self { above: Default::default(), below: Default::default(), row: usize::MAX, windows: [window(), window(), window()], places: places() }
    }
}

/// Lägger de två raderna ovanför raden `y` i `to`.
fn keep_above<P: Pixel>(src: &PlaneRef<P>, area: &Area, y: usize, to: &mut Vec<P>) {
    to.clear();
    if y >= REACH && y <= area.height {
        for y in y - REACH..y {
            to.extend_from_slice(&src.row(y)[..area.width]);
        }
    }
}

/// Kopierar en rad om högst `WINDOW` punkter utan anrop.
#[inline(always)]
fn copy_row<P: Pixel>(to: &mut [P], from: &[P]) {
    let (len, from) = (to.len(), &from[..to.len()]);
    if len < 16 {
        for (to, from) in to.iter_mut().zip(from) {
            *to = *from;
        }
        return;
    }
    for (to, from) in to.as_chunks_mut::<16>().0.iter_mut().zip(from.as_chunks::<16>().0) {
        *to = *from;
    }
    // Det som blev över tas med en bit som går in över den förra.
    copy_whole::<P, 16>(&mut to[len - 16..], &from[len - 16..]);
}

impl<P: Pixel> Window<P> {
    /// Hämtar raderna `rows` (i planet) runt blocket med hörnet i (x, y), och
    /// sparar det som blocket till höger behöver. `above` är de två raderna
    /// ovanför `y`. Ger platsen i planet för fönstrets hörn och dess mått.
    fn load(&mut self, src: &PlaneRef<P>, area: &Area, above: &[P], (x, y): (usize, usize), (first, end): (usize, usize)) -> (usize, usize, usize, usize) {
        let (from_x, from_y) = (x.saturating_sub(REACH), y.saturating_sub(REACH));
        let next = x + (64 >> area.sub_x);
        let end_x = (next + REACH).min(area.width);
        let end_y = (y + (64 >> area.sub_y) + REACH).min(area.height);
        let line = |row: usize| if row < y { &above[(row - from_y) * area.width..][..area.width] } else { src.row(row) };
        let width = end_x - from_x;
        let known = self.left.take();
        let mut left = [[P::default(); REACH]; WINDOW];
        let more = next + REACH <= area.width;
        for (i, row) in (from_y..end_y).enumerate() {
            let line = line(row);
            if (first..end).contains(&row) {
                let to = &mut self.data[i * WINDOW_STRIDE..][..width];
                copy_row(to, &line[from_x..end_x]);
                if let Some(known) = &known {
                    copy_whole::<P, REACH>(to, &known[i]);
                }
            }
            if more {
                copy_whole::<P, REACH>(&mut left[i], &line[next - REACH..]);
            }
        }
        if more {
            self.left = Some(left);
        }
        (from_x, from_y, width, end_y - from_y)
    }
}

/// 7.15: CDEF för raden `fb_row` av block om 64x64 lumapunkter. Läser `src`,
/// bilden efter kantfiltret, och skriver i `dst` de block som CDEF ändrar.
/// Allt annat i `dst` lämnas som det är.
///
/// `src` och `dst` får vara samma minne, och är det i avkodaren: det som
/// läses hämtas till ett litet fönster före varje block om 64x64. Raderna ska
/// då tas uppifrån och ned med samma `lines`, som minns hur de två raderna
/// ovanför såg ut.
///
/// Planen ska täcka alla rutor: `(MiCols * 4) >> sub_x` gånger
/// `(MiRows * 4) >> sub_y` punkter. Det som ligger utanför rutorna rörs inte.
///
/// Läser två rader över och två under raderna som skrivs, i varje plan, där
/// de finns i bilden. De ska vara färdiga från kantfiltret.
pub fn cdef_row<P: Pixel>(f: &CdefFrame, src: &[PlaneRef<P>; 3], dst: &mut [PlaneMut<P>; 3], lines: &mut CdefLines<P>, fb_row: usize) {
    let (areas, planes) = areas(f, src, dst);
    let bits = u32::from(f.bit_depth.clamp(8, 16)) - 8;
    // Rutor som har någon lumapunkt.
    let mi_rows = areas[0].height.div_ceil(MI_SIZE);
    let mi_cols = areas[0].width.div_ceil(MI_SIZE);
    if fb_row >= mi_rows.div_ceil(16) {
        return;
    }
    let CdefLines { above, below, row, windows, places } = lines;
    for (plane, area) in areas.iter().enumerate().take(planes) {
        let (y, next) = ((fb_row * 64) >> area.sub_y, ((fb_row + 1) * 64) >> area.sub_y);
        if *row != fb_row {
            keep_above(&src[plane], area, y, &mut above[plane]);
        }
        keep_above(&src[plane], area, next, &mut below[plane]);
        windows[plane].left = None;
    }

    for fb_col in 0..mi_cols.div_ceil(16) {
        // cdef_idx för blocket, eller inget där CDEF är av.
        let known = fb_row < f.cdef_idx.rows() && fb_col < f.cdef_idx.cols();
        let idx = usize::try_from(if known { *f.cdef_idx.at(fb_row, fb_col) } else { -1 }).ok().filter(|&idx| idx < 8);
        let strengths = idx.map(|idx| Strengths::new(f, idx, bits)).filter(|s| s.luma != (0, 0) || s.chroma != (0, 0));
        let (first, end) = (fb_col * 16, (fb_col * 16 + 16).min(mi_cols));
        // Blocken som hoppas över, en rad om 8 lumapunkter i taget.
        let mut skips = [u32::MAX; 8];
        if strengths.is_some() {
            for (i, r) in (fb_row * 16..(fb_row * 16 + 16).min(mi_rows)).step_by(2).enumerate() {
                skips[i] = skipped(f, &areas[0], r, first, end);
            }
        }
        let some = skips.iter().position(|&skips| skips != u32::MAX);
        let (Some(strengths), Some(top)) = (strengths, some) else {
            windows.iter_mut().for_each(|window| window.left = None);
            continue;
        };
        let bottom = 8 - skips.iter().rev().take_while(|&&skips| skips == u32::MAX).count();
        // Vyer över det hämtade och över samma del av `dst`.
        let mut from = [PlaneRef::from_slice(&[], 0, 0, 0); 3];
        let mut to = *dst;
        let mut parts = areas;
        for (plane, (area, window)) in areas.iter().zip(windows.iter_mut()).enumerate().take(planes) {
            // Ett plan utan styrka är redan klart.
            let strength = if plane == 0 { strengths.luma } else { strengths.chroma };
            let (x, y) = ((fb_col * 64) >> area.sub_x, (fb_row * 64) >> area.sub_y);
            if strength == (0, 0) || x >= area.width || y >= area.height {
                window.left = None;
                (parts[plane].width, parts[plane].height) = (0, 0);
                continue;
            }
            let rows = ((y + ((top * 8) >> area.sub_y)).saturating_sub(REACH), y + ((bottom * 8) >> area.sub_y) + REACH);
            let (from_x, from_y, width, height) = window.load(&src[plane], area, &above[plane], (x, y), rows);
            from[plane] = PlaneRef::from_slice(&window.data[..], WINDOW_STRIDE, width, height);
            to[plane] = dst[plane].part(from_x, from_y, width, height);
            parts[plane] = Area { width, height, ..*area };
        }
        let margin = (if fb_col > 0 { REACH } else { 0 }, if fb_row > 0 { REACH } else { 0 });
        for (i, skips) in skips.into_iter().enumerate() {
            let mut left = !skips;
            while left != 0 {
                let k = left.trailing_zeros() as usize;
                left &= left - 1;
                let at = (fb_col * 64 + k * 8, fb_row * 64 + i * 8);
                cdef_block(places, &parts[..planes], (&src[0], at), &from, &mut to, margin, (k * 8, i * 8), &strengths, bits);
            }
        }
    }
    std::mem::swap(above, below);
    *row = fb_row + 1;
}

/// Styrkorna för ett block om 64x64 lumapunkter, skiftade till bitdjupet:
/// den primära och den sekundära.
struct Strengths {
    luma: (i32, i32),
    chroma: (i32, i32),
    damping: i32,
}

impl Strengths {
    fn new(f: &CdefFrame, idx: usize, bits: u32) -> Self {
        let pair = |pri: u8, sec: u8| (i32::from(pri) << bits, i32::from(sec) << bits);
        Self {
            luma: pair(f.cdef_y_pri_strength[idx], f.cdef_y_sec_strength[idx]),
            chroma: pair(f.cdef_uv_pri_strength[idx], f.cdef_uv_sec_strength[idx]),
            damping: i32::from(f.cdef_damping) + bits as i32,
        }
    }
}

/// Vilka block om 8x8 lumapunkter vid raden r som bara ska kopieras: bit k
/// för blocket vid rutan `first + 2 * k`, för rutorna fram till `end` (högst
/// sexton). Ett block hoppas över när alla fyra rutorna har Skips, eller när
/// det inte ryms helt, vilket bara händer om planen är för små.
#[inline]
fn skipped(f: &CdefFrame, luma: &Area, r: usize, first: usize, end: usize) -> u32 {
    let mut skips = u32::MAX;
    let end = end.min(luma.width / MI_SIZE).min(f.mi.cols());
    if r * MI_SIZE + 8 > luma.height || r + 1 >= f.mi.rows() || end < first + 2 {
        return skips;
    }
    let (upper, lower) = (f.mi.ids(r, first, end - first), f.mi.ids(r + 1, first, end - first));
    // De flesta blocken är större än 8x8: då är alla fyra rutorna desamma,
    // och ofta också de bredvid.
    let (mut last, mut skip) = (upper[0], f.mi.block(upper[0]).skip());
    for (k, (a, b)) in upper.as_chunks::<2>().0.iter().zip(lower.as_chunks::<2>().0).enumerate() {
        let all = if (a[0] ^ a[1]) | (b[0] ^ b[1]) | (a[0] ^ b[0]) != 0 {
            [a[0], a[1], b[0], b[1]].iter().all(|&id| f.mi.block(id).skip())
        } else {
            if a[0] != last {
                (last, skip) = (a[0], f.mi.block(a[0]).skip());
            }
            skip
        };
        skips &= !(u32::from(!all) << k);
    }
    skips
}

/// 7.15.1 för blocket om 8x8 lumapunkter vid lumapunkten (x, y) i sitt block
/// om 64x64, som har något att filtrera (se `skipped`). `margin` är hur många
/// punkter vyerna har till vänster om och ovanför det större blocket. Ett plan
/// helt utan styrka rörs inte. `luma` är hela lumaplanet, där blocket ligger
/// vid `at` och inte är filtrerat än.
#[allow(clippy::too_many_arguments)]
fn cdef_block<P: Pixel>(
    places: &Places,
    areas: &[Area],
    (luma, at): (&PlaneRef<P>, (usize, usize)),
    src: &[PlaneRef<P>; 3],
    dst: &mut [PlaneMut<P>; 3],
    margin: (usize, usize),
    (x, y): (usize, usize),
    strengths: &Strengths,
    bits: u32,
) {
    let &Strengths { luma: (y_pri, y_sec), chroma: (uv_pri, uv_sec), damping } = strengths;

    // Riktningen behövs bara där en primär styrka använder den.
    let (y_dir, var) = if y_pri != 0 || (areas.len() > 1 && uv_pri != 0) {
        cdef_direction(luma, at.0, at.1, bits)
    } else {
        (0, 0)
    };
    let var_str = if var >> 6 != 0 { floor_log2(var >> 6).min(12) } else { 0 };
    let pri = if var != 0 { (y_pri * (4 + var_str) + 8) >> 4 } else { 0 };
    // Utan styrka ger filtret punkten själv, och den står redan där.
    if pri != 0 || y_sec != 0 {
        let taps = Taps::new(places, pri, y_sec, damping, if y_pri == 0 { 0 } else { y_dir }, bits);
        cdef_filter(&src[0], &mut dst[0], &areas[0], margin.0 + x, margin.1 + y, 8, 8, &taps);
    }

    // Båda färgplanen filtreras lika.
    if let ([_, first, ..], true) = (areas, (uv_pri, uv_sec) != (0, 0)) {
        let dir = if uv_pri == 0 { 0 } else { usize::from(CDEF_UV_DIR[first.sub_x][first.sub_y][y_dir]) };
        let taps = Taps::new(places, uv_pri, uv_sec, damping - 1, dir, bits);
        let (x, y) = (margin.0 + (x >> first.sub_x), margin.1 + (y >> first.sub_y));
        #[cfg(target_arch = "x86_64")]
        {
            let ([_, u, v], [_, to_u, to_v]) = (src, &mut *dst);
            // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
            cpu::on_x86!(cpu::level(), k => if unsafe { k::both_colours([u, v], to_u, to_v, first, x, y, &taps) } {
                return;
            });
        }
        for (plane, area) in areas.iter().enumerate().skip(1) {
            cdef_filter(&src[plane], &mut dst[plane], area, x, y, 8 >> area.sub_x, 8 >> area.sub_y, &taps);
        }
    }
}

#[inline(always)]
fn copy_whole<P: Pixel, const N: usize>(to: &mut [P], from: &[P]) {
    if let (Some(to), Some(from)) = (to.first_chunk_mut::<N>(), from.first_chunk::<N>()) {
        *to = *from;
    }
}

/// FloorLog2 för tal från 1 och uppåt.
fn floor_log2(value: i32) -> i32 {
    31 - value.max(1).leading_zeros() as i32
}

/// 7.15.2: riktning (yDir) och varians (var) för blocket om 8x8 lumapunkter
/// vid (x0, y0).
fn cdef_direction<P: Pixel>(src: &PlaneRef<P>, x0: usize, y0: usize, bits: u32) -> (usize, i32) {
    let rows: [&[P; 8]; 8] = std::array::from_fn(|i| eight(&src.row(y0 + i)[x0..]));
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::direction(&rows, bits) });
    #[cfg(target_arch = "aarch64")]
    if cpu::level() == Level::Neon {
        // SAFETY: NEON finns på alla aarch64.
        return unsafe { neon::direction(&rows, bits) };
    }
    direction(&rows, bits)
}

/// De åtta första punkterna i en rad.
#[inline(always)]
fn eight<P>(row: &[P]) -> &[P; 8] {
    row.first_chunk().expect("blocket ryms i planet")
}

/// 7.15.2 för åtta rader om åtta punkter.
///
/// Summorna längs varje riktning byggs rad för rad, i 16 bitar: de är högst
/// åtta punkter om högst 128. partial[ 3 ] och partial[ 4 ] ligger
/// spegelvända, vilket inte ändrar kostnaden.
fn direction<P: Pixel>(px: &[&[P; 8]; 8], bits: u32) -> (usize, i32) {
    let mut rows = [0i16; 8];
    let mut cols = [0i16; 16];
    let mut diagonal = [[0i16; 16]; 2];
    let mut steep = [[0i16; 16]; 4];
    for (i, sum) in rows.iter_mut().enumerate() {
        // Inom bitdjupet är talet redan högst 255.
        let x: [i16; 8] = px[i].map(|from| ((from.to_i32() >> bits).min(255) - 128) as i16);
        let pairs: [i16; 4] = std::array::from_fn(|j| x[2 * j] + x[2 * j + 1]);
        *sum = pairs.iter().sum();
        add_at(&mut cols, 0, &x);
        add_at(&mut diagonal[0], i, &x);
        add_at(&mut diagonal[1], 7 - i, &x);
        add_at(&mut steep[0], i, &pairs);
        add_at(&mut steep[1], 7 - i, &pairs);
        add_at(&mut steep[2], 3 - i / 2, &x);
        add_at(&mut steep[3], i / 2, &x);
    }

    let square = |value: i16| i32::from(value) * i32::from(value);
    let div = |i: usize| i32::from(DIV_TABLE[i]);
    let mut cost = [0i32; 8];
    cost[2] = rows.iter().map(|&value| square(value)).sum::<i32>() * div(8);
    cost[6] = cols[..8].iter().map(|&value| square(value)).sum::<i32>() * div(8);
    for (partial, direction) in diagonal.iter().zip([0, 4]) {
        cost[direction] = square(partial[7]) * div(8)
            + (0..7).map(|i| (square(partial[i]) + square(partial[14 - i])) * div(i + 1)).sum::<i32>();
    }
    for (partial, direction) in steep.iter().zip([1, 3, 5, 7]) {
        cost[direction] = (3..8).map(|j| square(partial[j])).sum::<i32>() * div(8)
            + (0..3).map(|j| (square(partial[j]) + square(partial[10 - j])) * div(2 * j + 2)).sum::<i32>();
    }
    strongest(&cost)
}

/// Riktningen med störst kostnad, den första om flera är lika, och variansen.
#[inline(always)]
fn strongest(cost: &[i32; 8]) -> (usize, i32) {
    let mut best_cost = 0;
    let mut y_dir = 0;
    for (i, &value) in cost.iter().enumerate() {
        if value > best_cost {
            best_cost = value;
            y_dir = i;
        }
    }
    (y_dir, (best_cost - cost[(y_dir + 4) & 7]) >> 10)
}

/// partial[ at + j ] += values[ j ]
#[inline(always)]
fn add_at<const N: usize>(partial: &mut [i16; 16], at: usize, values: &[i16; N]) {
    if let Some(window) = partial.get_mut(at..).and_then(|rest| rest.first_chunk_mut::<N>()) {
        for (to, value) in window.iter_mut().zip(values) {
            *to += value;
        }
    }
}

/// Radlängden i ett `Block`.
const STRIDE: usize = 16;

/// Ett block mitt i bilden och de två närmaste punkterna runt om, i 16
/// bitar, lagt så att åtta punkter i följd alltid filtreras ihop.
///
/// Breda block (åtta punkter per rad): rad `r` här är bildens rad
/// `y0 - 2 + r` från `x0 - 2`. Smala block (fyra punkter per rad): rad `r` är
/// bildens rader `y0 - 2 + r` och nästa, varvade punkt för punkt, så att
/// åtta platser i följd är fyra punkter ur vardera raden.
type Block = [i16; 12 * STRIDE];

/// Står i ett `Block` för en punkt utanför bilden (CdefAvailable är 0). En
/// riktig punkt är aldrig negativ.
const MISSING: i16 = i16::MIN;

/// Var en av de tolv punkterna runt den som filtreras ligger (7.15.3),
/// räknat i platser i ett `Block`: först för breda block, sedan för smala.
type Place = [isize; 2];

/// Punkterna för varje riktning. Först de fyra primära, längs riktningen:
/// de två närmaste (k = 0) och sedan de två längre bort (k = 1). Sedan de
/// åtta sekundära, längs riktningarna två steg åt var sida, i samma ordning.
type Places = [[Place; 12]; 8];

fn places() -> Places {
    let place = |direction: usize, k: usize, sign: isize| -> Place {
        let [dy, dx] = CDEF_DIRECTIONS[direction & 7][k];
        let (dy, dx) = (sign * isize::from(dy), sign * isize::from(dx));
        [dy * STRIDE as isize + dx, dy * STRIDE as isize + 2 * dx]
    };
    std::array::from_fn(|dir| {
        std::array::from_fn(|i| match i {
            0..4 => place(dir, i / 2, [-1, 1][i % 2]),
            _ => place(dir + [6, 2][i % 2], (i - 4) / 4, [-1, 1][(i / 2) % 2]),
        })
    })
}

/// Styrkan för de primära eller de sekundära punkterna.
#[derive(Clone, Copy)]
struct Strength {
    /// priStr eller secStr. Med 0 ger constrain alltid 0.
    threshold: i16,
    /// dampingAdj i constrain.
    shift: u32,
    /// Cdef_Pri_Taps eller Cdef_Sec_Taps för k = 0 och k = 1.
    weights: [i16; 2],
}

/// De tolv punkterna för ett block.
struct Taps<'a> {
    places: &'a [Place; 12],
    /// Riktningen som `places` hör till, 0 till 7.
    #[cfg_attr(not(target_arch = "x86_64"), allow(dead_code))]
    dir: usize,
    primary: Strength,
    secondary: Strength,
}

impl<'a> Taps<'a> {
    fn new(places: &'a Places, pri: i32, sec: i32, damping: i32, dir: usize, bits: u32) -> Self {
        let parity = ((pri >> bits) & 1) as usize;
        let strength = |threshold: i32, weights: [u8; 2]| Strength {
            threshold: threshold.clamp(0, i32::from(i16::MAX)) as i16,
            shift: if threshold == 0 { 0 } else { (damping - floor_log2(threshold)).clamp(0, 15) as u32 },
            weights: weights.map(i16::from),
        };
        Self {
            places: &places[dir & 7],
            dir: dir & 7,
            primary: strength(pri, CDEF_PRI_TAPS[parity]),
            secondary: strength(sec, CDEF_SEC_TAPS[parity]),
        }
    }
}

/// 7.15.3 för `w` gånger `h` punkter vid (x0, y0) i ett plan.
#[allow(clippy::too_many_arguments)]
fn cdef_filter<P: Pixel>(
    src: &PlaneRef<P>,
    dst: &mut PlaneMut<P>,
    area: &Area,
    x0: usize,
    y0: usize,
    w: usize,
    h: usize,
    taps: &Taps,
) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::cdef_filter(src, dst, area, x0, y0, w, h, taps) });
    #[cfg(target_arch = "aarch64")]
    if cpu::level() == Level::Neon {
        // SAFETY: NEON finns på alla aarch64.
        return unsafe { neon::cdef_filter(src, dst, area, x0, y0, w, h, taps) };
    }
    cdef_filter_with(src, dst, area, x0, y0, w, h, taps, build_inside, filter_block, write_whole)
}

/// `cdef_filter` med stegen som finns i flera utföranden: `build` lägger upp
/// ett block mitt i bilden, `kernel` filtrerar det och `write` skriver ett
/// helt block.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn cdef_filter_with<P: Pixel>(
    src: &PlaneRef<P>,
    dst: &mut PlaneMut<P>,
    area: &Area,
    x0: usize,
    y0: usize,
    w: usize,
    h: usize,
    taps: &Taps,
    build: impl Fn(&PlaneRef<P>, usize, usize, bool, usize, &mut Block),
    kernel: impl Fn(bool, &Block, bool, usize, &Taps, &mut [[i16; 8]; 8]),
    write: impl Fn(&mut PlaneMut<P>, usize, usize, bool, usize, &[[i16; 8]; 8]),
) {
    if x0 >= area.width || y0 >= area.height || !matches!((w, h), (4 | 8, 4 | 8)) {
        return;
    }
    // Mitt i bilden finns alla punkter runt blocket: de ligger högst två bort.
    let inside = x0 >= 2 && y0 >= 2 && x0 + w + 2 <= area.width && y0 + h + 2 <= area.height;
    let wide = w == 8;
    let mut block: Block = [0; 12 * STRIDE];
    if inside {
        build(src, x0, y0, wide, h, &mut block);
    } else {
        build_at_edge(src, area, x0, y0, wide, h, &mut block);
    }
    let mut out = [[0i16; 8]; 8];
    kernel(inside, &block, wide, if wide { h } else { h / 2 }, taps, &mut out);
    let (width, height) = (w.min(area.width - x0), h.min(area.height - y0));
    if (width, height) == (w, h) {
        write(dst, x0, y0, wide, h, &out);
    } else {
        write_block(dst, x0, y0, wide, width, height, &out);
    }
}

/// Lägger upp ett block mitt i bilden: det vid (x0, y0), `h` rader högt,
/// med punkterna runt om. `block` är nollat, och skrivs på plats: det är för
/// stort för att lämnas tillbaka för varje block.
fn build_inside<P: Pixel>(src: &PlaneRef<P>, x0: usize, y0: usize, wide: bool, h: usize, block: &mut Block) {
    build_block(wide, h, |r| widen(src, x0 - 2, y0 - 2 + r), |r| widen(src, x0 - 2, y0 - 2 + r), block);
}

/// Som `build_inside` för ett block som kan ha punkter utanför bilden.
fn build_at_edge<P: Pixel>(src: &PlaneRef<P>, area: &Area, x0: usize, y0: usize, wide: bool, h: usize, block: &mut Block) {
    build_block(wide, h, |r| widen_at_edge(src, area, x0, y0 + r), |r| widen_at_edge(src, area, x0, y0 + r), block);
}

/// Lägger upp ett block ur sina rader: `row12(r)` eller `row8(r)` är bildens
/// rad `y0 - 2 + r` från `x0 - 2`.
#[inline(always)]
fn build_block(wide: bool, h: usize, row12: impl Fn(usize) -> [i16; 12], row8: impl Fn(usize) -> [i16; 8], block: &mut Block) {
    if wide {
        for (r, to) in block.chunks_exact_mut(STRIDE).take(h + 4).enumerate() {
            to[..12].copy_from_slice(&row12(r));
        }
    } else {
        let mut rows = [[0i16; 8]; 12];
        for (r, to) in rows.iter_mut().enumerate().take(h + 4) {
            *to = row8(r);
        }
        for (r, to) in block.chunks_exact_mut(STRIDE).take(h + 3).enumerate() {
            for c in 0..8 {
                to[2 * c] = rows[r][c];
                to[2 * c + 1] = rows[r + 1][c];
            }
        }
    }
}

/// Skriver ett helt filtrerat block, `h` rader högt.
fn write_whole<P: Pixel>(dst: &mut PlaneMut<P>, x0: usize, y0: usize, wide: bool, h: usize, out: &[[i16; 8]; 8]) {
    write_block(dst, x0, y0, wide, if wide { 8 } else { 4 }, h, out);
}

/// Skriver de `width` gånger `height` första punkterna av ett filtrerat block.
#[inline(always)]
fn write_block<P: Pixel>(dst: &mut PlaneMut<P>, x0: usize, y0: usize, wide: bool, width: usize, height: usize, out: &[[i16; 8]; 8]) {
    if wide {
        for (g, out) in out.iter().enumerate().take(height) {
            narrow(dst.row_mut(x0, y0 + g, width), *out);
        }
    } else {
        for i in 0..height {
            let row = &out[i / 2];
            narrow(dst.row_mut(x0, y0 + i, width), [row[i % 2], row[2 + i % 2], row[4 + i % 2], row[6 + i % 2]]);
        }
    }
}

/// Punkterna i `to` ur början av `values`. En hel rad har en längd som är
/// känd i förväg.
#[inline(always)]
fn narrow<P: Pixel, const N: usize>(to: &mut [P], values: [i16; N]) {
    match to.first_chunk_mut::<N>() {
        Some(to) => *to = values.map(|value| P::from_i32(i32::from(value))),
        None => {
            for (to, value) in to.iter_mut().zip(values) {
                *to = P::from_i32(i32::from(value));
            }
        }
    }
}

/// Rad `y` från `x`, `LEN` punkter, i 16 bitar.
#[inline(always)]
fn widen<P: Pixel, const LEN: usize>(src: &PlaneRef<P>, x: usize, y: usize) -> [i16; LEN] {
    let mut out = [0i16; LEN];
    for (to, from) in out.iter_mut().zip(&src.row(y)[x..x + LEN]) {
        *to = from.to_i32() as i16;
    }
    out
}

/// Som `widen` för raden `y - 2` från `x - 2`, där en del kan ligga utanför
/// bilden och blir `MISSING`.
#[inline(always)]
fn widen_at_edge<P: Pixel, const LEN: usize>(src: &PlaneRef<P>, area: &Area, x: usize, y: usize) -> [i16; LEN] {
    let mut out = [MISSING; LEN];
    if let Some(y) = y.checked_sub(2).filter(|&y| y < area.height) {
        // Platserna j där punkten x + j - 2 finns i bilden.
        let first = 2usize.saturating_sub(x).min(LEN);
        let end = (area.width + 2).saturating_sub(x).min(LEN);
        if first < end {
            for (to, from) in out[first..end].iter_mut().zip(&src.row(y)[x + first - 2..x + end - 2]) {
                *to = from.to_i32() as i16;
            }
        }
    }
    out
}

/// Väljer kärna för ett block med `groups` grupper om åtta punkter: breda
/// block (`wide`) eller smala. Mitt i bilden hoppas en klass utan styrka
/// över: dess punkter ger inget till summan. Standarden räknar dem ändå till
/// största och minsta värde, men det märks aldrig, för vikterna i den andra
/// klassen är tillsammans 12 av 16, så svaret hamnar redan mellan punkten
/// själv och den klassens punkter.
fn filter_block(inside: bool, block: &Block, wide: bool, groups: usize, taps: &Taps, out: &mut [[i16; 8]; 8]) {
    let (first, step, layout) = if wide { (WIDE_FIRST, STRIDE, 0) } else { (NARROW_FIRST, 2 * STRIDE, 1) };
    match (inside, taps.primary.threshold != 0, taps.secondary.threshold != 0) {
        (false, ..) => filter_groups::<true, true, true>(block, first, step, groups, layout, taps, out),
        (true, true, true) => filter_groups::<false, true, true>(block, first, step, groups, layout, taps, out),
        (true, true, false) => filter_groups::<false, true, false>(block, first, step, groups, layout, taps, out),
        (true, false, _) => filter_groups::<false, false, true>(block, first, step, groups, layout, taps, out),
    }
}

/// Platsen i ett `Block` för blockets första punkt: i breda block ligger
/// två punkter före den i raden, i smala två ur vardera av två rader.
const WIDE_FIRST: usize = 2 * STRIDE + 2;
const NARROW_FIRST: usize = 2 * STRIDE + 4;

/// 7.15.3 för `groups` grupper om åtta punkter. Grupp `g` börjar på plats
/// `first + g * step` i blocket, och `layout` är 0 för breda block och 1 för
/// smala. Med `EDGE` kan blocket ha punkter som är `MISSING`. `PRI` och `SEC`
/// säger om de primära och de sekundära punkterna ska räknas.
fn filter_groups<const EDGE: bool, const PRI: bool, const SEC: bool>(
    block: &Block,
    first: usize,
    step: usize,
    groups: usize,
    layout: usize,
    taps: &Taps,
    out: &mut [[i16; 8]; 8],
) {
    let (primary, secondary) = taps.places.split_at(4);
    for (g, out) in out.iter_mut().enumerate().take(groups) {
        let centre = first + g * step;
        let Some(x) = lanes(block, centre) else { return };
        let mut all = Lanes::new(*x);
        if PRI && all.class::<EDGE>(block, centre, layout, primary, &taps.primary).is_none() {
            return;
        }
        if SEC && all.class::<EDGE>(block, centre, layout, secondary, &taps.secondary).is_none() {
            return;
        }
        *out = all.finish();
    }
}

/// Åtta punkter i följd i ett block.
#[inline(always)]
fn lanes(block: &Block, at: usize) -> Option<&[i16; 8]> {
    block.get(at..)?.first_chunk()
}

/// Åtta punkter som filtreras ihop.
struct Lanes {
    x: [i16; 8],
    sum: [i16; 8],
    max: [i16; 8],
    min: [i16; 8],
}

impl Lanes {
    #[inline(always)]
    fn new(x: [i16; 8]) -> Self {
        Self { x, sum: [0; 8], max: x, min: x }
    }

    /// De primära eller de sekundära punkterna: de närmaste i första halvan
    /// av `places` och de längre bort i andra.
    #[inline(always)]
    fn class<const EDGE: bool>(
        &mut self,
        block: &Block,
        centre: usize,
        layout: usize,
        places: &[Place],
        strength: &Strength,
    ) -> Option<()> {
        let at = |place: &Place| lanes(block, centre.wrapping_add_signed(place[layout]));
        let (near, far) = places.split_at(places.len() / 2);
        for place in near {
            self.add::<EDGE>(at(place)?, strength, strength.weights[0]);
        }
        for place in far {
            self.add::<EDGE>(at(place)?, strength, strength.weights[1]);
        }
        Some(())
    }

    /// `p` är punkterna en viss bit ifrån var och en av de åtta:
    /// `sum += weight * constrain(p - x)`, och största och minsta värde.
    ///
    /// Räknar i 16 bitar: punkterna är högst 12 bitar, och summan av tolv
    /// begränsade skillnader ryms med god marginal.
    ///
    /// En punkt utanför bilden får värdet i mitten: då ger den inget till
    /// summan och ändrar varken största eller minsta värde.
    #[inline(always)]
    fn add<const EDGE: bool>(&mut self, p: &[i16; 8], strength: &Strength, weight: i16) {
        for j in 0..8 {
            let p = if EDGE && p[j] == MISSING { self.x[j] } else { p[j] };
            let diff = p.wrapping_sub(self.x[j]);
            // 0 eller -1: Abs(diff) och tecknet utan grenar.
            let sign = diff >> 15;
            let size = (diff ^ sign).wrapping_sub(sign);
            let limited = strength.threshold.wrapping_sub(size >> strength.shift).max(0).min(size);
            self.sum[j] = self.sum[j].wrapping_add(weight.wrapping_mul((limited ^ sign).wrapping_sub(sign)));
            self.max[j] = self.max[j].max(p);
            self.min[j] = self.min[j].min(p);
        }
    }

    /// Clip3( min, max, x + ((8 + sum - (sum < 0)) >> 4) )
    #[inline(always)]
    fn finish(&self) -> [i16; 8] {
        std::array::from_fn(|j| {
            let sum = self.sum[j];
            let value = self.x[j].wrapping_add(sum.wrapping_add(8 - i16::from(sum < 0)) >> 4);
            value.max(self.min[j]).min(self.max[j])
        })
    }
}

#[cfg(test)]
mod tests {
    use super::super::tables::NUM_4X4_BLOCKS_WIDE;
    use super::super::types::{Mi, MI_SKIP};
    use super::*;

    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
            let mut z = self.0;
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
            z ^ (z >> 31)
        }

        fn below(&mut self, n: usize) -> usize {
            (self.next() % n as u64) as usize
        }

        fn range(&mut self, lo: i32, hi: i32) -> i32 {
            lo + self.below((hi - lo + 1) as usize) as i32
        }

        fn chance(&mut self, one_in: usize) -> bool {
            self.below(one_in) == 0
        }

        fn pick<T: Copy>(&mut self, from: &[T]) -> T {
            from[self.below(from.len())]
        }
    }

    /// Storlek och format för en påhittad bild.
    #[derive(Clone, Copy, Debug)]
    struct Shape {
        width: usize,
        height: usize,
        sub_x: usize,
        sub_y: usize,
        planes: usize,
        bit_depth: u8,
    }

    const SHAPES: [(usize, usize, usize); 4] = [(1, 1, 3), (1, 0, 3), (0, 0, 3), (1, 1, 1)];

    fn random_shape(rng: &mut Rng, max_width: usize, max_height: usize) -> Shape {
        let (sub_x, sub_y, planes) = rng.pick(&SHAPES);
        Shape {
            width: 1 + rng.below(max_width),
            height: 1 + rng.below(max_height),
            sub_x,
            sub_y,
            planes,
            bit_depth: rng.pick(&[8, 10, 12]),
        }
    }

    /// Det av en påhittad bild som CDEF läser.
    struct Stream {
        mi: Vec<Mi>,
        idx: Vec<i8>,
        mi_rows: usize,
        mi_cols: usize,
        sub_x: usize,
        sub_y: usize,
        planes: usize,
        bit_depth: u8,
        damping: u8,
        y_pri: [u8; 8],
        y_sec: [u8; 8],
        uv_pri: [u8; 8],
        uv_sec: [u8; 8],
    }

    impl Stream {
        fn size(&self, plane: usize) -> (usize, usize) {
            match plane {
                0 => (self.mi_cols * 4, self.mi_rows * 4),
                _ if plane < self.planes => ((self.mi_cols * 4) >> self.sub_x, (self.mi_rows * 4) >> self.sub_y),
                _ => (0, 0),
            }
        }

        fn sizes(&self) -> [(usize, usize); 3] {
            std::array::from_fn(|plane| self.size(plane))
        }

        fn fb_rows(&self) -> usize {
            self.mi_rows.div_ceil(16)
        }

        fn frame(&self) -> CdefFrame<'_> {
            let fb_cols = self.mi_cols.div_ceil(16);
            CdefFrame {
                mi: MiView::from_slice(&self.mi, self.mi_cols, self.mi_rows, self.mi_cols),
                cdef_idx: GridRef::from_slice(&self.idx, fb_cols, self.fb_rows(), fb_cols),
                mi_rows: self.mi_rows,
                mi_cols: self.mi_cols,
                subsampling_x: self.sub_x as u8,
                subsampling_y: self.sub_y as u8,
                num_planes: self.planes,
                bit_depth: self.bit_depth,
                cdef_damping: self.damping,
                cdef_y_pri_strength: self.y_pri,
                cdef_y_sec_strength: self.y_sec,
                cdef_uv_pri_strength: self.uv_pri,
                cdef_uv_sec_strength: self.uv_sec,
            }
        }
    }

    fn random_stream(rng: &mut Rng, shape: Shape) -> Stream {
        let mi_cols = 2 * ((shape.width + 7) >> 3);
        let mi_rows = 2 * ((shape.height + 7) >> 3);
        let mut mi = vec![Mi::default(); mi_rows * mi_cols];
        // Hoppade block: hela 8x8, inget, eller en blandning.
        for r in (0..mi_rows).step_by(2) {
            for c in (0..mi_cols).step_by(2) {
                let kind = rng.below(4);
                for (dr, dc) in [(0, 0), (0, 1), (1, 0), (1, 1)] {
                    if kind == 0 || (kind == 1 && rng.chance(2)) {
                        mi[(r + dr) * mi_cols + c + dc].flags = MI_SKIP;
                    }
                }
            }
        }
        let pri = |rng: &mut Rng| if rng.chance(4) { 0 } else { rng.below(16) as u8 };
        let sec = |rng: &mut Rng| rng.pick(&[0, 1, 2, 4]);
        Stream {
            mi,
            idx: (0..mi_rows.div_ceil(16) * mi_cols.div_ceil(16)).map(|_| rng.range(-1, 7) as i8).collect(),
            mi_rows,
            mi_cols,
            sub_x: shape.sub_x,
            sub_y: shape.sub_y,
            planes: shape.planes,
            bit_depth: shape.bit_depth,
            damping: rng.range(3, 6) as u8,
            y_pri: std::array::from_fn(|_| pri(rng)),
            y_sec: std::array::from_fn(|_| sec(rng)),
            uv_pri: std::array::from_fn(|_| pri(rng)),
            uv_sec: std::array::from_fn(|_| sec(rng)),
        }
    }

    /// Tre plan med var sin buffert. `margin` punkter runt varje plan hör
    /// inte till bilden.
    #[derive(Clone, PartialEq, Debug)]
    struct Image<P> {
        data: [Vec<P>; 3],
        size: [(usize, usize); 3],
        margin: usize,
    }

    impl<P: Pixel> Image<P> {
        fn new(size: [(usize, usize); 3], margin: usize, fill: P) -> Self {
            let data = size.map(|(w, h)| vec![fill; (w + 2 * margin) * (h + 2 * margin)]);
            Self { data, size, margin }
        }

        fn noise(rng: &mut Rng, size: [(usize, usize); 3], margin: usize, bit_depth: u8) -> Self {
            let mut image = Self::new(size, margin, P::default());
            for value in image.data.iter_mut().flatten() {
                *value = P::from_i32(rng.below(1 << bit_depth) as i32);
            }
            image
        }

        fn stride(&self, plane: usize) -> usize {
            self.size[plane].0 + 2 * self.margin
        }

        fn at(&self, plane: usize, x: usize, y: usize) -> P {
            self.data[plane][(y + self.margin) * self.stride(plane) + x + self.margin]
        }

        fn put(&mut self, plane: usize, x: usize, y: usize, value: P) {
            let at = (y + self.margin) * self.stride(plane) + x + self.margin;
            self.data[plane][at] = value;
        }

        /// Vyer som är `extra` punkter större än planen åt höger och nedåt.
        fn views(&self, extra: usize) -> [PlaneRef<'_, P>; 3] {
            std::array::from_fn(|plane| {
                let ((w, h), stride) = (self.size[plane], self.stride(plane));
                if w == 0 || h == 0 {
                    return PlaneRef::from_slice(&[], stride, 0, 0);
                }
                PlaneRef::from_slice(&self.data[plane][self.margin * stride + self.margin..], stride, w + extra, h + extra)
            })
        }

        fn views_mut(&mut self, extra: usize) -> [PlaneMut<'_, P>; 3] {
            let (size, margin) = (self.size, self.margin);
            let mut plane = 0;
            self.data.each_mut().map(|data| {
                let (w, h) = size[plane];
                plane += 1;
                let stride = w + 2 * margin;
                if w == 0 || h == 0 {
                    return PlaneMut::from_slice(&mut data[..0], stride, 0, 0);
                }
                PlaneMut::from_slice(&mut data[margin * stride + margin..], stride, w + extra, h + extra)
            })
        }
    }

    /// Kopierar det av rutan som finns i planet.
    fn copy<P: Pixel>(src: &PlaneRef<P>, dst: &mut PlaneMut<P>, area: &Area, x0: usize, y0: usize, w: usize, h: usize) {
        if x0 >= area.width {
            return;
        }
        let w = w.min(area.width - x0);
        for y in y0..y0.saturating_add(h).min(area.height) {
            let (to, from) = (dst.row_mut(x0, y, w), &src.row(y)[x0..x0 + w]);
            to.copy_from_slice(from);
        }
    }
    /// Flera rader med det som inte ändras kopierat, så att hela raderna i
    /// `dst` går att jämföra med texten.
    fn cdef_rows<P: Pixel>(f: &CdefFrame, src: &[PlaneRef<P>; 3], dst: &mut [PlaneMut<P>; 3], start: usize, end: usize) {
        let (areas, planes) = areas(f, src, dst);
        let mut lines = CdefLines::new();
        for row in start..end.min(areas[0].height.div_ceil(64)) {
            for (plane, area) in areas.iter().enumerate().take(planes) {
                copy(&src[plane], &mut dst[plane], area, 0, (row * 64) >> area.sub_y, area.width, 64 >> area.sub_y);
            }
            cdef_row(f, src, dst, &mut lines, row);
        }
    }

    /// På plats i samma bild, som i avkodaren, blir det detsamma som i texten.
    #[test]
    fn pa_plats_ger_samma_som_texten() {
        fn compare<P: Pixel>(rng: &mut Rng, shape: Shape) {
            let s = random_stream(rng, shape);
            let f = s.frame();
            let mut image: Image<P> = random_image(rng, &s, 0);
            let mut reference = Reference::new(&f, &image);
            reference.cdef();
            let mut lines = CdefLines::new();
            let mut views = image.views_mut(0);
            let src = views.map(|view| view.as_ref());
            for row in 0..s.fb_rows() {
                cdef_row(&f, &src, &mut views, &mut lines, row);
            }
            assert_same(&reference, &image, &format!("på plats, {shape:?}"));
        }
        let mut rng = Rng(21);
        for _ in 0..200 {
            let shape = random_shape(&mut rng, 280, 280);
            if shape.bit_depth == 8 { compare::<u8>(&mut rng, shape) } else { compare::<u16>(&mut rng, shape) }
        }
    }

    /// En bild med ränder åt alla håll, från svaga till svart mot vitt, brus
    /// och enstaka avvikande punkter.
    fn random_image<P: Pixel>(rng: &mut Rng, s: &Stream, margin: usize) -> Image<P> {
        let mut image = Image::new(s.sizes(), margin, P::default());
        let scale = 1 << (s.bit_depth - 8);
        let max = (1 << s.bit_depth) - 1;
        for plane in 0..s.planes {
            let (w, h) = s.size(plane);
            let middle = match rng.below(8) {
                0 => rng.range(0, 6),
                1 => rng.range(249, 255),
                _ => rng.range(30, 225),
            };
            let regions_across = w.div_ceil(16);
            // Per yta: grund, rändernas riktning, period och höjd, och brus.
            let regions: Vec<[i32; 6]> = (0..regions_across * h.div_ceil(16))
                .map(|_| {
                    let (ux, uy) = rng.pick(&[(1, 0), (0, 1), (1, 1), (1, -1), (2, 1), (1, 2), (2, -1), (1, -2)]);
                    let height = rng.pick(&[0, 2, 6, 20, 60, 255]);
                    [rng.range(-10, 10), ux, uy, rng.range(3, 12), height, rng.pick(&[0, 0, 1, 3, 12])]
                })
                .collect();
            let fine = rng.chance(2);
            for y in 0..h {
                for x in 0..w {
                    let [base, ux, uy, period, height, noise] = regions[(y / 16) * regions_across + x / 16];
                    let phase = (ux * x as i32 + uy * y as i32).rem_euclid(2 * period);
                    let stripe = height * (phase - period).abs() / period;
                    let outlier = if rng.chance(40) { rng.range(-30, 30) } else { 0 };
                    let value = (middle + base + stripe + rng.range(-noise, noise) + outlier) * scale
                        + if fine { rng.range(0, scale - 1) } else { 0 };
                    image.put(plane, x, y, P::from_i32(value.clamp(0, max)));
                }
            }
        }
        image
    }

    /// Standardens text så rakt det går.
    struct Reference<'a> {
        f: &'a CdefFrame<'a>,
        curr_frame: [Vec<i32>; 3],
        cdef_frame: [Vec<i32>; 3],
        size: [(usize, usize); 3],
        cdef_available: bool,
        /// Hur ofta varje riktning valdes, hur många punkter som låg
        /// utanför, och hur ofta svaret fick hållas inom min och max.
        directions: [usize; 8],
        unavailable: usize,
        clipped: usize,
        changed: usize,
    }

    impl<'a> Reference<'a> {
        fn new<P: Pixel>(f: &'a CdefFrame<'a>, image: &Image<P>) -> Self {
            let curr_frame: [Vec<i32>; 3] = std::array::from_fn(|plane| {
                let (w, h) = image.size[plane];
                (0..w * h).map(|i| image.at(plane, i % w, i / w).to_i32()).collect()
            });
            // CdefFrame börjar som skräp: allt ska skrivas.
            let cdef_frame = curr_frame.clone().map(|plane| plane.iter().map(|_| -1).collect());
            Self {
                f,
                curr_frame,
                cdef_frame,
                size: image.size,
                cdef_available: false,
                directions: [0; 8],
                unavailable: 0,
                clipped: 0,
                changed: 0,
            }
        }

        fn at(&self, plane: usize, y: i32, x: i32) -> usize {
            let (w, h) = self.size[plane];
            assert!(x >= 0 && (x as usize) < w && y >= 0 && (y as usize) < h, "texten läser utanför rutorna");
            y as usize * w + x as usize
        }

        fn curr(&self, plane: usize, y: i32, x: i32) -> i32 {
            self.curr_frame[plane][self.at(plane, y, x)]
        }

        /// 7.15
        fn cdef(&mut self) {
            let step4 = usize::from(NUM_4X4_BLOCKS_WIDE[BLOCK_8X8 as usize]);
            let cdef_size4 = usize::from(NUM_4X4_BLOCKS_WIDE[BLOCK_64X64 as usize]);
            let cdef_mask4 = !(cdef_size4 - 1);
            for r in (0..self.f.mi_rows).step_by(step4) {
                for c in (0..self.f.mi_cols).step_by(step4) {
                    let base_r = r & cdef_mask4;
                    let base_c = c & cdef_mask4;
                    let idx = *self.f.cdef_idx.at(base_r / cdef_size4, base_c / cdef_size4);
                    self.cdef_block(r as i32, c as i32, i32::from(idx));
                }
            }
        }

        /// 7.15.1
        fn cdef_block(&mut self, r: i32, c: i32, idx: i32) {
            let f = self.f;
            let (subsampling_x, subsampling_y) = (i32::from(f.subsampling_x), i32::from(f.subsampling_y));
            let mi_size = MI_SIZE as i32;
            let mut start_y = r * mi_size;
            let mut end_y = start_y + mi_size * 2;
            let mut start_x = c * mi_size;
            let mut end_x = start_x + mi_size * 2;
            for y in start_y..end_y {
                for x in start_x..end_x {
                    let at = self.at(0, y, x);
                    self.cdef_frame[0][at] = self.curr_frame[0][at];
                }
            }
            if f.num_planes > 1 {
                start_y >>= subsampling_y;
                end_y >>= subsampling_y;
                start_x >>= subsampling_x;
                end_x >>= subsampling_x;
                for y in start_y..end_y {
                    for x in start_x..end_x {
                        let at = self.at(1, y, x);
                        self.cdef_frame[1][at] = self.curr_frame[1][at];
                        self.cdef_frame[2][at] = self.curr_frame[2][at];
                    }
                }
            }
            if idx == -1 {
                return;
            }
            let idx = idx as usize;
            let coeff_shift = i32::from(f.bit_depth) - 8;
            let skips = |r: i32, c: i32| f.mi.at(r as usize, c as usize).skip();
            let skip = skips(r, c) && skips(r + 1, c) && skips(r, c + 1) && skips(r + 1, c + 1);
            if !skip {
                let (y_dir, var) = self.cdef_direction(r, c);
                self.directions[y_dir] += 1;
                let mut pri_str = i32::from(f.cdef_y_pri_strength[idx]) << coeff_shift;
                let mut sec_str = i32::from(f.cdef_y_sec_strength[idx]) << coeff_shift;
                let mut dir = if pri_str == 0 { 0 } else { y_dir as i32 };
                let var_str = if (var >> 6) != 0 { floor_log2_by_the_text(var >> 6).min(12) } else { 0 };
                pri_str = if var != 0 { (pri_str * (4 + var_str) + 8) >> 4 } else { 0 };
                let mut damping = i32::from(f.cdef_damping) + coeff_shift;
                self.cdef_filter(0, r, c, pri_str, sec_str, damping, dir);
                if f.num_planes == 1 {
                    return;
                }
                pri_str = i32::from(f.cdef_uv_pri_strength[idx]) << coeff_shift;
                sec_str = i32::from(f.cdef_uv_sec_strength[idx]) << coeff_shift;
                let uv_dir = CDEF_UV_DIR[subsampling_x as usize][subsampling_y as usize][y_dir];
                dir = if pri_str == 0 { 0 } else { i32::from(uv_dir) };
                damping = i32::from(f.cdef_damping) + coeff_shift - 1;
                self.cdef_filter(1, r, c, pri_str, sec_str, damping, dir);
                self.cdef_filter(2, r, c, pri_str, sec_str, damping, dir);
            }
        }

        /// 7.15.2
        fn cdef_direction(&self, r: i32, c: i32) -> (usize, i32) {
            let bit_depth = i32::from(self.f.bit_depth);
            let mut cost = [0i32; 8];
            let mut partial = [[0i32; 15]; 8];
            let mut best_cost = 0;
            let mut y_dir = 0;
            let x0 = c << MI_SIZE_LOG2;
            let y0 = r << MI_SIZE_LOG2;
            for i in 0..8usize {
                for j in 0..8usize {
                    let x = (self.curr(0, y0 + i as i32, x0 + j as i32) >> (bit_depth - 8)) - 128;
                    partial[0][i + j] += x;
                    partial[1][i + j / 2] += x;
                    partial[2][i] += x;
                    partial[3][3 + i - j / 2] += x;
                    partial[4][7 + i - j] += x;
                    partial[5][3 - i / 2 + j] += x;
                    partial[6][j] += x;
                    partial[7][i / 2 + j] += x;
                }
            }
            let div_table = |i: usize| i32::from(DIV_TABLE[i]);
            for i in 0..8 {
                cost[2] += partial[2][i] * partial[2][i];
                cost[6] += partial[6][i] * partial[6][i];
            }
            cost[2] *= div_table(8);
            cost[6] *= div_table(8);
            for i in 0..7 {
                cost[0] += (partial[0][i] * partial[0][i] + partial[0][14 - i] * partial[0][14 - i]) * div_table(i + 1);
                cost[4] += (partial[4][i] * partial[4][i] + partial[4][14 - i] * partial[4][14 - i]) * div_table(i + 1);
            }
            cost[0] += partial[0][7] * partial[0][7] * div_table(8);
            cost[4] += partial[4][7] * partial[4][7] * div_table(8);
            for i in (1..8).step_by(2) {
                for j in 0..4 + 1 {
                    cost[i] += partial[i][3 + j] * partial[i][3 + j];
                }
                cost[i] *= div_table(8);
                for j in 0..4 - 1 {
                    cost[i] += (partial[i][j] * partial[i][j] + partial[i][10 - j] * partial[i][10 - j]) * div_table(2 * j + 2);
                }
            }
            for i in 0..8 {
                if cost[i] > best_cost {
                    best_cost = cost[i];
                    y_dir = i;
                }
            }
            let var = (best_cost - cost[(y_dir + 4) & 7]) >> 10;
            (y_dir, var)
        }

        /// 7.15.3
        #[allow(clippy::too_many_arguments)]
        fn cdef_filter(&mut self, plane: usize, r: i32, c: i32, pri_str: i32, sec_str: i32, damping: i32, dir: i32) {
            let f = self.f;
            let coeff_shift = i32::from(f.bit_depth) - 8;
            let sub_x = if plane > 0 { i32::from(f.subsampling_x) } else { 0 };
            let sub_y = if plane > 0 { i32::from(f.subsampling_y) } else { 0 };
            let x0 = (c * MI_SIZE as i32) >> sub_x;
            let y0 = (r * MI_SIZE as i32) >> sub_y;
            let w = 8 >> sub_x;
            let h = 8 >> sub_y;
            for i in 0..h {
                for j in 0..w {
                    let mut sum = 0;
                    let x = self.curr(plane, y0 + i, x0 + j);
                    let mut max = x;
                    let mut min = x;
                    for k in 0..2 {
                        for sign in [-1, 1] {
                            let p = self.cdef_get_at(plane, x0, y0, i, j, dir, k, sign, sub_x, sub_y);
                            if self.cdef_available {
                                sum += i32::from(CDEF_PRI_TAPS[((pri_str >> coeff_shift) & 1) as usize][k])
                                    * constrain_by_the_text(p - x, pri_str, damping);
                                max = p.max(max);
                                min = p.min(min);
                            }
                            for dir_off in [-2, 2] {
                                let s = self.cdef_get_at(plane, x0, y0, i, j, (dir + dir_off) & 7, k, sign, sub_x, sub_y);
                                if self.cdef_available {
                                    sum += i32::from(CDEF_SEC_TAPS[((pri_str >> coeff_shift) & 1) as usize][k])
                                        * constrain_by_the_text(s - x, sec_str, damping);
                                    max = s.max(max);
                                    min = s.min(min);
                                }
                            }
                        }
                    }
                    let unclipped = x + ((8 + sum - i32::from(sum < 0)) >> 4);
                    let value = unclipped.clamp(min, max);
                    self.clipped += usize::from(value != unclipped);
                    self.changed += usize::from(value != x);
                    let at = self.at(plane, y0 + i, x0 + j);
                    self.cdef_frame[plane][at] = value;
                }
            }
        }

        #[allow(clippy::too_many_arguments)]
        fn cdef_get_at(
            &mut self,
            plane: usize,
            x0: i32,
            y0: i32,
            i: i32,
            j: i32,
            dir: i32,
            k: usize,
            sign: i32,
            sub_x: i32,
            sub_y: i32,
        ) -> i32 {
            let y = y0 + i + sign * i32::from(CDEF_DIRECTIONS[dir as usize][k][0]);
            let x = x0 + j + sign * i32::from(CDEF_DIRECTIONS[dir as usize][k][1]);
            let candidate_r = (y << sub_y) >> MI_SIZE_LOG2;
            let candidate_c = (x << sub_x) >> MI_SIZE_LOG2;
            if self.is_inside_filter_region(candidate_r, candidate_c) {
                self.cdef_available = true;
                self.curr(plane, y, x)
            } else {
                self.cdef_available = false;
                self.unavailable += 1;
                0
            }
        }

        fn is_inside_filter_region(&self, candidate_r: i32, candidate_c: i32) -> bool {
            let col_start = 0;
            let col_end = self.f.mi_cols as i32;
            let row_start = 0;
            let row_end = self.f.mi_rows as i32;
            candidate_c >= col_start && candidate_c < col_end && candidate_r >= row_start && candidate_r < row_end
        }
    }

    fn constrain_by_the_text(diff: i32, threshold: i32, damping: i32) -> i32 {
        if threshold == 0 {
            return 0;
        }
        let damping_adj = 0.max(damping - floor_log2_by_the_text(threshold));
        let sign = if diff < 0 { -1 } else { 1 };
        sign * (threshold - (diff.abs() >> damping_adj)).clamp(0, diff.abs())
    }

    fn floor_log2_by_the_text(mut x: i32) -> i32 {
        let mut s = 0;
        while x != 0 {
            x >>= 1;
            s += 1;
        }
        s - 1
    }

    fn assert_same<P: Pixel>(reference: &Reference, image: &Image<P>, what: &str) {
        for plane in 0..3 {
            let (w, h) = image.size[plane];
            for y in 0..h {
                for x in 0..w {
                    let (want, got) = (reference.cdef_frame[plane][y * w + x], image.at(plane, x, y).to_i32());
                    assert_eq!(want, got, "{what}: plan {plane}, punkt ({x}, {y})");
                }
            }
        }
    }

    fn compare_with_text<P: Pixel>(rng: &mut Rng, shape: Shape, seen: &mut [usize; 11]) {
        let s = random_stream(rng, shape);
        let f = s.frame();
        let src: Image<P> = random_image(rng, &s, 0);
        let mut reference = Reference::new(&f, &src);
        reference.cdef();
        // Det som står i `dst` från början ska inte synas efteråt.
        let mut dst: Image<P> = Image::noise(rng, s.sizes(), 0, s.bit_depth);
        cdef_rows(&f, &src.views(0), &mut dst.views_mut(0), 0, s.fb_rows());
        assert_same(&reference, &dst, &format!("{shape:?}"));
        for (total, count) in seen.iter_mut().zip(reference.directions) {
            *total += count;
        }
        seen[8] += reference.unavailable;
        seen[9] += reference.clipped;
        seen[10] += reference.changed;
    }

    #[test]
    fn samma_som_texten() {
        let mut rng = Rng(11);
        let mut seen = [0; 11];
        for round in 0..150 {
            let mut shape = random_shape(&mut rng, if round % 8 == 0 { 300 } else { 150 }, 150);
            if round < 2 {
                (shape.width, shape.height) = (128, 64);
            }
            if shape.bit_depth == 8 {
                compare_with_text::<u8>(&mut rng, shape, &mut seen);
            } else {
                compare_with_text::<u16>(&mut rng, shape, &mut seen);
            }
        }
        // Alla riktningar, punkter utanför bilden, klippta svar och ändrade punkter ska ha förekommit.
        assert!(seen.iter().all(|&count| count > 500), "{seen:?}");
    }

    /// Raderna av block var för sig, i slumpad ordning och i två trådar.
    fn rows_in_any_order<P: Pixel>(rng: &mut Rng, shape: Shape) {
        let s = random_stream(rng, shape);
        let f = s.frame();
        let src: Image<P> = random_image(rng, &s, 0);
        let mut reference = Reference::new(&f, &src);
        reference.cdef();

        let mut order: Vec<usize> = (0..s.fb_rows()).collect();
        for i in (1..order.len()).rev() {
            order.swap(i, rng.below(i + 1));
        }
        let mut dst: Image<P> = Image::noise(rng, s.sizes(), 0, s.bit_depth);
        let mut views = dst.views_mut(0);
        for &row in &order {
            cdef_rows(&f, &src.views(0), &mut views, row, row + 1);
        }
        assert_same(&reference, &dst, "slumpad ordning");

        let mut dst: Image<P> = Image::noise(rng, s.sizes(), 0, s.bit_depth);
        let views = dst.views_mut(0);
        std::thread::scope(|scope| {
            for thread in 0..2 {
                let (f, src, rows) = (&f, &src, s.fb_rows());
                let mut views = views;
                scope.spawn(move || {
                    for row in (thread..rows).step_by(2) {
                        cdef_rows(f, &src.views(0), &mut views, row, row + 1);
                    }
                });
            }
        });
        assert_same(&reference, &dst, "två trådar");

        // Fler rader än som finns gör inget.
        let mut dst: Image<P> = Image::noise(rng, s.sizes(), 0, s.bit_depth);
        let mut views = dst.views_mut(0);
        cdef_rows(&f, &src.views(0), &mut views, 0, 1);
        cdef_rows(&f, &src.views(0), &mut views, 1, usize::MAX);
        cdef_rows(&f, &src.views(0), &mut views, s.fb_rows(), usize::MAX);
        assert_same(&reference, &dst, "till slutet");
    }

    #[test]
    fn rad_for_rad_ger_samma_som_hela_bilden() {
        let mut rng = Rng(12);
        for _ in 0..30 {
            let shape = random_shape(&mut rng, 200, 330);
            if shape.bit_depth == 8 {
                rows_in_any_order::<u8>(&mut rng, shape);
            } else {
                rows_in_any_order::<u16>(&mut rng, shape);
            }
        }
    }

    /// Ett anrop för en rad av block skriver bara sina egna rader, och läser
    /// dessutom bara två rader över och två under dem, i varje plan.
    #[test]
    fn ett_anrop_haller_sig_till_sina_rader() {
        let mut rng = Rng(19);
        // Om raden längst bort över och under lästes någon gång.
        let mut read_far = [false; 2];
        for _ in 0..60 {
            let shape = Shape { bit_depth: 8, ..random_shape(&mut rng, 150, 330) };
            let s = random_stream(&mut rng, shape);
            let f = s.frame();
            let fb_row = rng.below(s.fb_rows());
            let src: Image<u8> = random_image(&mut rng, &s, 0);
            let before: Image<u8> = Image::noise(&mut rng, s.sizes(), 0, 8);
            let run = |src: &Image<u8>| {
                let mut dst = before.clone();
                cdef_rows(&f, &src.views(0), &mut dst.views_mut(0), fb_row, fb_row + 1);
                dst
            };
            // Raderna som skrivs och raderna som läses i ett plan.
            let rows = |plane: usize| {
                let (h, sub_y) = (s.size(plane).1, if plane == 0 { 0 } else { s.sub_y });
                let writes = ((fb_row * 64) >> sub_y)..(((fb_row + 1) * 64) >> sub_y).min(h);
                (writes.clone(), writes.start.saturating_sub(2)..(writes.end + 2).min(h))
            };
            let noise = |rng: &mut Rng, image: &mut Image<u8>, plane: usize, y: usize| {
                (0..s.size(plane).0).for_each(|x| image.put(plane, x, y, rng.below(256) as u8));
            };

            let dst = run(&src);
            for plane in 0..s.planes {
                let (w, h) = s.size(plane);
                let (writes, _) = rows(plane);
                for y in (0..h).filter(|y| !writes.contains(y)) {
                    for x in 0..w {
                        assert_eq!(dst.at(plane, x, y), before.at(plane, x, y), "{shape:?}: skrev utanför");
                    }
                }
            }
            // Samma bild med annat i alla rader som inte ska läsas.
            let mut other = src.clone();
            for plane in 0..s.planes {
                let (_, reads) = rows(plane);
                for y in (0..s.size(plane).1).filter(|y| !reads.contains(y)) {
                    noise(&mut rng, &mut other, plane, y);
                }
            }
            assert!(run(&other) == dst, "{shape:?}: läste utanför");
            // Gränserna är inte för vida: raden längst bort används.
            for plane in 0..s.planes {
                let (writes, reads) = rows(plane);
                for (side, y) in [(0, reads.start), (1, reads.end - 1)] {
                    if !writes.contains(&y) {
                        let mut other = src.clone();
                        noise(&mut rng, &mut other, plane, y);
                        read_far[side] |= run(&other) != dst;
                    }
                }
            }
        }
        assert!(read_far == [true; 2], "{read_far:?}");
    }

    #[test]
    fn platt_bild_ar_oforandrad() {
        let mut rng = Rng(13);
        for round in 0..40 {
            let shape = random_shape(&mut rng, 150, 150);
            let s = random_stream(&mut rng, shape);
            let max = (1 << shape.bit_depth) - 1;
            let value = [0, max, max / 2, rng.range(0, max)][round % 4];
            if shape.bit_depth == 8 {
                let src = Image::new(s.sizes(), 0, value as u8);
                let mut dst = Image::noise(&mut rng, s.sizes(), 0, 8);
                cdef_rows(&s.frame(), &src.views(0), &mut dst.views_mut(0), 0, s.fb_rows());
                assert!(dst == src, "{shape:?}");
            } else {
                let src = Image::new(s.sizes(), 0, value as u16);
                let mut dst = Image::noise(&mut rng, s.sizes(), 0, shape.bit_depth);
                cdef_rows(&s.frame(), &src.views(0), &mut dst.views_mut(0), 0, s.fb_rows());
                assert!(dst == src, "{shape:?}");
            }
        }
    }

    #[test]
    fn styrka_noll_kopierar() {
        let mut rng = Rng(14);
        for round in 0..40 {
            let shape = Shape { bit_depth: 10, ..random_shape(&mut rng, 150, 150) };
            let mut s = random_stream(&mut rng, shape);
            match round % 3 {
                // Alla styrkor noll.
                0 => (s.y_pri, s.y_sec, s.uv_pri, s.uv_sec) = ([0; 8], [0; 8], [0; 8], [0; 8]),
                // CDEF av i varje block om 64x64.
                1 => s.idx.fill(-1),
                // Alla block hoppade.
                _ => s.mi.iter_mut().for_each(|mi| mi.flags = MI_SKIP),
            }
            let src: Image<u16> = random_image(&mut rng, &s, 0);
            let mut dst = Image::noise(&mut rng, s.sizes(), 0, 10);
            cdef_rows(&s.frame(), &src.views(0), &mut dst.views_mut(0), 0, s.fb_rows());
            assert!(dst == src, "{shape:?}, varv {round}");
        }
    }

    /// Bara luma har styrka: färgplanen kopieras. Och tvärtom.
    #[test]
    fn plan_utan_styrka_kopieras() {
        let mut rng = Rng(15);
        for round in 0..20 {
            let (sub_x, sub_y, planes) = SHAPES[round % 3];
            let shape = Shape { width: 100, height: 70, sub_x, sub_y, planes, bit_depth: 8 };
            let mut s = random_stream(&mut rng, shape);
            let luma = round % 2 == 0;
            if luma {
                (s.uv_pri, s.uv_sec) = ([0; 8], [0; 8]);
            } else {
                (s.y_pri, s.y_sec) = ([0; 8], [0; 8]);
            }
            let src: Image<u8> = random_image(&mut rng, &s, 0);
            let mut dst = Image::noise(&mut rng, s.sizes(), 0, 8);
            cdef_rows(&s.frame(), &src.views(0), &mut dst.views_mut(0), 0, s.fb_rows());
            if luma {
                assert!(dst.data[1] == src.data[1] && dst.data[2] == src.data[2]);
                assert!(dst.data[0] != src.data[0]);
            } else {
                assert!(dst.data[0] == src.data[0]);
                assert!(dst.data[1] != src.data[1] && dst.data[2] != src.data[2]);
            }
        }
    }

    /// Planen ligger mitt i större buffertar, och vyerna är ibland större
    /// än rutorna. Inget utanför rutorna får läsas eller skrivas.
    #[test]
    fn inget_utanfor_rutorna_lases_eller_skrivs() {
        let mut rng = Rng(16);
        for round in 0..60 {
            let shape = Shape { bit_depth: 10, ..random_shape(&mut rng, 150, 150) };
            let s = random_stream(&mut rng, shape);
            let f = s.frame();
            let plain: Image<u16> = random_image(&mut rng, &s, 0);
            let mut reference = Reference::new(&f, &plain);
            reference.cdef();

            let margin = 5;
            let mut src = Image::noise(&mut rng, s.sizes(), margin, 10);
            for plane in 0..3 {
                let (w, h) = plain.size[plane];
                for y in 0..h {
                    for x in 0..w {
                        src.put(plane, x, y, plain.at(plane, x, y));
                    }
                }
            }
            let mut dst: Image<u16> = Image::noise(&mut rng, s.sizes(), margin, 10);
            let before = dst.clone();
            let extra = if round % 2 == 0 { 0 } else { margin };
            cdef_rows(&f, &src.views(extra), &mut dst.views_mut(extra), 0, usize::MAX);
            for plane in 0..3 {
                let (w, h) = plain.size[plane];
                let stride = dst.stride(plane);
                for (i, (&now, &was)) in dst.data[plane].iter().zip(&before.data[plane]).enumerate() {
                    let (x, y) = (i % stride, i / stride);
                    if (margin..margin + w).contains(&x) && (margin..margin + h).contains(&y) {
                        let want = reference.cdef_frame[plane][(y - margin) * w + x - margin];
                        assert_eq!(i32::from(now), want, "{shape:?} plan {plane}");
                    } else {
                        assert_eq!(now, was, "{shape:?}: skrev utanför i plan {plane} vid ({x}, {y})");
                    }
                }
            }
        }
    }

    /// Vilka värden som helst, också omöjliga: inget får krascha eller
    /// hamna utanför planen.
    #[test]
    fn skrap_kraschar_inte() {
        let mut rng = Rng(17);
        for _ in 0..400 {
            let mi_rows = rng.below(40);
            let mi_cols = rng.below(40);
            let mi: Vec<Mi> = (0..mi_rows * mi_cols).map(|_| Mi { flags: rng.next() as u8, ..Mi::default() }).collect();
            let (idx_rows, idx_cols) = (rng.below(4), rng.below(4));
            let any_idx = |rng: &mut Rng| if rng.chance(2) { rng.next() as i8 } else { rng.range(-1, 7) as i8 };
            let idx: Vec<i8> = (0..idx_rows * idx_cols).map(|_| any_idx(&mut rng)).collect();
            let mut any = || rng.next();
            let f = CdefFrame {
                mi: MiView::from_slice(&mi, mi_cols, mi_rows, mi_cols),
                cdef_idx: GridRef::from_slice(&idx, idx_cols, idx_rows, idx_cols),
                mi_rows: [mi_rows, any() as usize % 60, usize::MAX][any() as usize % 3],
                mi_cols: [mi_cols, any() as usize % 60, usize::MAX][any() as usize % 3],
                subsampling_x: any() as u8 % 3,
                subsampling_y: any() as u8 % 3,
                num_planes: any() as usize % 5,
                bit_depth: any() as u8,
                cdef_damping: any() as u8,
                cdef_y_pri_strength: std::array::from_fn(|_| any() as u8),
                cdef_y_sec_strength: std::array::from_fn(|_| any() as u8),
                cdef_uv_pri_strength: std::array::from_fn(|_| any() as u8),
                cdef_uv_sec_strength: std::array::from_fn(|_| any() as u8),
            };
            let margin = 3;
            let src_size = std::array::from_fn(|_| (rng.below(170), rng.below(170)));
            let dst_size = std::array::from_fn(|_| (rng.below(170), rng.below(170)));
            let src: Image<u16> = Image::noise(&mut rng, src_size, margin, 16);
            let mut dst: Image<u16> = Image::noise(&mut rng, dst_size, margin, 16);
            let before = dst.clone();
            let mut views = dst.views_mut(0);
            for _ in 0..4 {
                let (start, end) = (rng.below(4), [rng.below(5), usize::MAX][rng.below(2)]);
                cdef_rows(&f, &src.views(0), &mut views, start, end);
            }
            for plane in 0..3 {
                let (w, h) = dst_size[plane];
                let stride = dst.stride(plane);
                for (i, (&now, &was)) in dst.data[plane].iter().zip(&before.data[plane]).enumerate() {
                    let (x, y) = (i % stride, i / stride);
                    let inside = (margin..margin + w).contains(&x) && (margin..margin + h).contains(&y);
                    assert!(inside || now == was, "skrev utanför i plan {plane} vid ({x}, {y})");
                }
            }
        }
    }

    fn one_plane(data: &[u8], width: usize) -> PlaneRef<'_, u8> {
        PlaneRef::from_slice(data, width, width, data.len() / width)
    }

    /// Räknat för hand efter 7.15.2: fyra rader med 120 över fyra med 136.
    #[test]
    fn riktning_for_hand() {
        let mut data = [120u8; 64];
        data[32..].fill(136);
        // Kostnaderna är 1355776, 2365440, 3440640, 2365440, 1355776, 716800, 0 och 716800.
        assert_eq!(cdef_direction(&one_plane(&data, 8), 0, 0, 0), (2, 3360));

        // Samma bild vriden ett kvarts varv ger riktningen tvärs emot.
        let turned: Vec<u8> = (0..64).map(|i| data[(i % 8) * 8 + i / 8]).collect();
        assert_eq!(cdef_direction(&one_plane(&turned, 8), 0, 0, 0), (6, 3360));

        // En punkt som sticker ut i en platt bild: riktning 0 vinner med
        // 3388800 mot 3388560, och variansen blir 240 >> 10.
        let mut data = [120u8; 64];
        data[3 * 8 + 3] = 124;
        assert_eq!(cdef_direction(&one_plane(&data, 8), 0, 0, 0), (0, 0));

        // Platt bild: alla kostnader lika, och den första vinner.
        assert_eq!(cdef_direction(&one_plane(&[77u8; 64], 8), 0, 0, 0), (0, 0));
    }

    fn filter_one(src: &[u8; 64], pri: i32, sec: i32, damping: i32, dir: usize) -> [u8; 64] {
        let mut out = [0u8; 64];
        let area = Area { sub_x: 0, sub_y: 0, width: 8, height: 8 };
        let mut dst = PlaneMut::from_slice(&mut out, 8, 8, 8);
        cdef_filter(&one_plane(src, 8), &mut dst, &area, 0, 0, 8, 8, &Taps::new(&places(), pri, sec, damping, dir, 0));
        out
    }

    /// Räknat för hand efter 7.15.3: en punkt på 124 bland 120.
    #[test]
    fn filter_for_hand() {
        let mut src = [120u8; 64];
        src[3 * 8 + 3] = 124;

        // Summan är -24, så punkten sänks med 2. Grannarna får högst 4 och rörs inte.
        let mut want = [120u8; 64];
        want[3 * 8 + 3] = 122;
        assert_eq!(filter_one(&src, 2, 1, 3, 2), want);

        // Starkare, med udda priStr: summan är -72 och svaret 119 hålls vid
        // minsta grannen 120. Grannarna längs raden får 12 och höjs med 1.
        let mut want = [120u8; 64];
        for x in [1, 2, 4, 5] {
            want[3 * 8 + x] = 121;
        }
        assert_eq!(filter_one(&src, 15, 4, 3, 2), want);
    }

    /// Samma punkt genom hela CDEF: variansen är 0, så bara de sekundära
    /// punkterna verkar. Summan är -12 och punkten sänks med 1.
    #[test]
    fn ett_block_for_hand() {
        let mi = [Mi::default(); 4];
        let idx = [0i8];
        let f = CdefFrame {
            mi: MiView::from_slice(&mi, 2, 2, 2),
            cdef_idx: GridRef::from_slice(&idx, 1, 1, 1),
            mi_rows: 2,
            mi_cols: 2,
            subsampling_x: 1,
            subsampling_y: 1,
            num_planes: 1,
            bit_depth: 8,
            cdef_damping: 3,
            cdef_y_pri_strength: [4; 8],
            cdef_y_sec_strength: [2; 8],
            cdef_uv_pri_strength: [0; 8],
            cdef_uv_sec_strength: [0; 8],
        };
        let mut src = Image::new([(8, 8), (0, 0), (0, 0)], 0, 120u8);
        src.put(0, 3, 3, 124);
        let mut dst = Image::new(src.size, 0, 0u8);
        cdef_rows(&f, &src.views(0), &mut dst.views_mut(0), 0, 1);
        let mut want = src.clone();
        want.put(0, 3, 3, 123);
        assert!(dst == want);
    }

    /// Åtta rader om åtta punkter för riktningssökningen: brus, ränder åt alla
    /// håll, platta block och enstaka avvikande punkter. `wild` ger alla
    /// värden som sorten rymmer.
    fn direction_block<P: Pixel>(rng: &mut Rng, bit_depth: u8, wild: bool) -> [[P; 8]; 8] {
        let max = if wild { (1i32 << (8 * P::BYTES)) - 1 } else { (1 << bit_depth) - 1 };
        let any = rng.range(0, max);
        let base = rng.pick(&[0, max / 2, max, any]);
        let (ux, uy) = rng.pick(&[(1, 0), (0, 1), (1, 1), (1, -1), (2, 1), (1, 2), (2, -1), (1, -2)]);
        let period = rng.range(2, 9);
        let height = rng.pick(&[0, 0, 1, max / 100 + 1, max / 4, max]) * rng.pick(&[-1, 1]);
        let noise = rng.pick(&[0, 0, 1, max / 50 + 1, max]);
        let kind = rng.below(6);
        std::array::from_fn(|y| {
            std::array::from_fn(|x| {
                let value = match kind {
                    0 => rng.range(0, max),
                    1 => base + if rng.chance(30) { rng.range(-3, 3) } else { 0 },
                    _ => {
                        let phase = (ux * x as i32 + uy * y as i32).rem_euclid(2 * period);
                        base + height * (phase - period).abs() / period + rng.range(-noise, noise)
                    }
                };
                P::from_i32(value.clamp(0, max))
            })
        })
    }

    /// En riktningssökning mot den enkla, för punkter av sorten `P`.
    fn check_direction<P: Pixel>(seed: u64, kernel: impl Fn(&[&[P; 8]; 8], u32) -> (usize, i32)) {
        let mut rng = Rng(seed);
        let mut seen = [0usize; 8];
        let mut varied = 0;
        for round in 0..6000 {
            let wild = round % 5 == 4;
            let bit_depth = if P::BYTES == 1 { 8 } else { rng.pick(&[10, 12]) };
            // Också skift som inte hör till bitdjupet: talen ska ändå bli desamma.
            let bits = if wild { rng.below(9) as u32 } else { u32::from(bit_depth) - 8 };
            let block: [[P; 8]; 8] = direction_block(&mut rng, bit_depth, wild);
            let rows: [&[P; 8]; 8] = std::array::from_fn(|i| &block[i]);
            let want = direction(&rows, bits);
            assert_eq!(kernel(&rows, bits), want, "varv {round}, skift {bits}: {block:?}");
            seen[want.0] += 1;
            varied += usize::from(want.1 > 0);
        }
        assert!(seen.iter().all(|&count| count > 100) && varied > 1000, "{seen:?} {varied}");
    }

    /// Ett upplagt block med vad som helst i: punkter inom ett bitdjup, alla
    /// tal som ryms i 16 bitar, ytterkanter, och här och där `MISSING`.
    fn random_block(rng: &mut Rng) -> Block {
        let kind = rng.below(5);
        let missing = rng.pick(&[0, 0, 4, 20]);
        let base = rng.range(0, 4095);
        let spread = rng.pick(&[1, 4, 30, 300]);
        std::array::from_fn(|_| {
            if missing != 0 && rng.chance(missing) {
                return MISSING;
            }
            match kind {
                0 => rng.range(0, 255) as i16,
                1 => rng.range(0, 4095) as i16,
                2 => (base + rng.range(-spread, spread)).clamp(0, 4095) as i16,
                3 => rng.pick(&[0, 1, 255, 1023, 4095, i16::MAX, i16::MIN, -1]),
                _ => rng.next() as i16,
            }
        })
    }

    /// Styrkor som en ström kan ge, eller vilka som helst som `Strength` rymmer.
    fn random_taps<'a>(rng: &mut Rng, all_places: &'a Places) -> Taps<'a> {
        let bits = rng.pick(&[0u32, 2, 4]);
        let dir = rng.below(8);
        if !rng.chance(3) {
            let pri = if rng.chance(5) { 0 } else { rng.range(1, 15) << bits };
            let sec = rng.pick(&[0, 1, 2, 4]) << bits;
            return Taps::new(all_places, pri, sec, rng.range(2, 6) + bits as i32, dir, bits);
        }
        let strength = |rng: &mut Rng| {
            let any = rng.range(0, 32767) as i16;
            Strength {
                threshold: rng.pick(&[0, 1, 15, 240, i16::MAX, any]),
                shift: rng.below(16) as u32,
                weights: if rng.chance(2) { [rng.range(1, 4) as i16, rng.range(1, 4) as i16] } else { [rng.next() as i16, rng.next() as i16] },
            }
        };
        Taps { places: &all_places[dir], dir, primary: strength(rng), secondary: strength(rng) }
    }

    /// En kärna mot den enkla, för alla slags block och styrkor.
    fn check_filter(seed: u64, kernel: impl Fn(bool, &Block, bool, usize, &Taps, &mut [[i16; 8]; 8])) {
        let mut rng = Rng(seed);
        let all_places = places();
        let mut kinds = [0usize; 8];
        for round in 0..20000 {
            let block = random_block(&mut rng);
            let taps = random_taps(&mut rng, &all_places);
            let (inside, wide) = (rng.chance(2), rng.chance(2));
            let groups = if wide { rng.pick(&[4, 8]) } else { rng.pick(&[2, 4]) };
            // Det som står i `out` sedan förut ska inte spela någon roll, och resten ska stå kvar.
            let before: [[i16; 8]; 8] = std::array::from_fn(|_| std::array::from_fn(|_| rng.next() as i16));
            let (mut want, mut got) = (before, before);
            filter_block(inside, &block, wide, groups, &taps, &mut want);
            kernel(inside, &block, wide, groups, &taps, &mut got);
            assert_eq!(got, want, "varv {round}: mitt i {inside}, brett {wide}, {groups} grupper");
            assert_eq!(want[groups..], before[groups..]);
            let strengths = usize::from(taps.primary.threshold != 0) + 2 * usize::from(taps.secondary.threshold != 0);
            kinds[usize::from(inside) * 4 + strengths] += 1;
        }
        assert!(kinds.iter().all(|&count| count > 200), "{kinds:?}");
    }

    /// Ett plan med brus, så stort att block ryms både mitt i och vid kanterna.
    fn noise_plane<P: Pixel>(rng: &mut Rng, width: usize, height: usize, bit_depth: u8) -> Vec<P> {
        (0..width * height).map(|_| P::from_i32(rng.below(1 << bit_depth) as i32)).collect()
    }

    /// Uppläggningen av ett block mitt i bilden mot den enkla.
    fn check_build<P: Pixel>(seed: u64, bit_depth: u8, kernel: impl Fn(&PlaneRef<P>, usize, usize, bool, usize, &mut Block)) {
        let mut rng = Rng(seed);
        for round in 0..3000 {
            let (width, height) = (rng.range(12, 40) as usize, rng.range(12, 30) as usize);
            let data: Vec<P> = noise_plane(&mut rng, width, height, bit_depth);
            let src = PlaneRef::from_slice(&data, width, width, height);
            let (wide, h) = (rng.chance(2), rng.pick(&[4, 8]));
            let w = if wide { 8 } else { 4 };
            // Blocket ligger ofta precis vid högra kanten och ofta på sista raden.
            let x0 = if rng.chance(2) { width - w - 2 } else { rng.range(2, (width - w - 2) as i32) as usize };
            let y0 = if rng.chance(3) { height - h - 2 } else { rng.range(2, (height - h - 2) as i32) as usize };
            let (mut want, mut got): (Block, Block) = ([0; 12 * STRIDE], [0; 12 * STRIDE]);
            build_inside(&src, x0, y0, wide, h, &mut want);
            kernel(&src, x0, y0, wide, h, &mut got);
            assert!(got == want, "varv {round}: {width}x{height} vid ({x0}, {y0}), brett {wide}, höjd {h}");
        }
    }

    /// Utskriften av ett helt block mot den enkla: samma punkter, och inget
    /// annat rört.
    fn check_write<P: Pixel>(seed: u64, kernel: impl Fn(&mut PlaneMut<P>, usize, usize, bool, usize, &[[i16; 8]; 8])) {
        let mut rng = Rng(seed);
        for round in 0..3000 {
            let (width, height) = (rng.range(8, 30) as usize, rng.range(8, 30) as usize);
            let before: Vec<P> = noise_plane(&mut rng, width, height, 8 * P::BYTES as u8);
            let (wide, h) = (rng.chance(2), rng.pick(&[4, 8]));
            let w = if wide { 8 } else { 4 };
            let (x0, y0) = (rng.below(width - w + 1), rng.below(height - h + 1));
            // Också tal som inget filter ger: de låga bitarna ska fram som i den enkla.
            let wild = rng.chance(2);
            let out: [[i16; 8]; 8] = std::array::from_fn(|_| std::array::from_fn(|_| if wild { rng.next() as i16 } else { rng.range(0, 255) as i16 }));
            let (mut want, mut got) = (before.clone(), before);
            write_whole(&mut PlaneMut::from_slice(&mut want, width, width, height), x0, y0, wide, h, &out);
            kernel(&mut PlaneMut::from_slice(&mut got, width, width, height), x0, y0, wide, h, &out);
            assert!(got == want, "varv {round}: {width}x{height} vid ({x0}, {y0}), brett {wide}, höjd {h}");
        }
    }

    /// Hela filtret för ett block mot den enkla koden, också vid bildens
    /// kanter och för block som bara delvis ryms.
    #[allow(clippy::type_complexity)]
    fn check_whole<P: Pixel>(
        seed: u64,
        bit_depth: u8,
        kernel: impl Fn(&PlaneRef<P>, &mut PlaneMut<P>, &Area, usize, usize, usize, usize, &Taps),
    ) {
        let mut rng = Rng(seed);
        let all_places = places();
        let bits = u32::from(bit_depth) - 8;
        for round in 0..4000 {
            let (width, height) = (rng.range(4, 40) as usize, rng.range(4, 40) as usize);
            let data: Vec<P> = noise_plane(&mut rng, width, height, bit_depth);
            let src = PlaneRef::from_slice(&data, width, width, height);
            // Rutorna är ibland mindre än planet.
            let area = Area { sub_x: 0, sub_y: 0, width: width - rng.below(3).min(width - 1), height: height - rng.below(3).min(height - 1) };
            let (w, h) = (rng.pick(&[4, 8]), rng.pick(&[4, 8]));
            let (x0, y0) = (rng.below(width / w + 1) * w, rng.below(height / h + 1) * h);
            let pri = if rng.chance(4) { 0 } else { rng.range(1, 15) << bits };
            let sec = rng.pick(&[0, 1, 2, 4]) << bits;
            let taps = Taps::new(&all_places, pri, sec, rng.range(3, 6) + bits as i32, rng.below(8), bits);
            let before: Vec<P> = noise_plane(&mut rng, width, height, bit_depth);
            let (mut want, mut got) = (before.clone(), before);
            let mut dst = PlaneMut::from_slice(&mut want, width, width, height);
            cdef_filter_with(&src, &mut dst, &area, x0, y0, w, h, &taps, build_inside, filter_block, write_whole);
            kernel(&src, &mut PlaneMut::from_slice(&mut got, width, width, height), &area, x0, y0, w, h, &taps);
            assert!(got == want, "varv {round}: {width}x{height}, block {w}x{h} vid ({x0}, {y0}), styrkor {pri} och {sec}");
        }
    }

    /// Den handskrivna koden för AVX2 mot den enkla, steg för steg.
    #[cfg(target_arch = "x86_64")]
    #[test]
    fn avx2_ger_samma_som_den_enkla() {
        if !std::arch::is_x86_feature_detected!("avx2") {
            return;
        }
        // SAFETY: AVX2 finns, det är just prövat. Det gäller alla anrop nedan.
        unsafe {
            check_direction::<u8>(31, |px, bits| x86::direction(px, bits));
            check_direction::<u16>(32, |px, bits| x86::direction(px, bits));
            check_filter(33, |inside, block, wide, groups, taps, out| x86::filter_block(inside, block, wide, groups, taps, out));
            check_build::<u8>(34, 8, |src, x0, y0, wide, h, block| x86::build_inside(src, x0, y0, wide, h, block));
            check_build::<u16>(35, 12, |src, x0, y0, wide, h, block| x86::build_inside(src, x0, y0, wide, h, block));
            check_write::<u8>(36, |dst, x0, y0, wide, h, out| x86::write_whole(dst, x0, y0, wide, h, out));
            check_write::<u16>(37, |dst, x0, y0, wide, h, out| x86::write_whole(dst, x0, y0, wide, h, out));
            check_whole::<u8>(38, 8, |src, dst, area, x0, y0, w, h, taps| x86::cdef_filter(src, dst, area, x0, y0, w, h, taps));
            // Två färgplan ihop: samma plan två gånger ska ge samma svar i båda.
            check_whole::<u8>(41, 8, |src, dst, area, x0, y0, w, h, taps| {
                let mut twin: Vec<u8> = (0..dst.height()).flat_map(|y| dst.row(0, y, dst.width()).to_vec()).collect();
                let mut other = PlaneMut::from_slice(&mut twin, dst.width(), dst.width(), dst.height());
                let half = Area { sub_x: 1, sub_y: 1, ..*area };
                if (w, h) == (4, 4) && x86::both_colours([src, src], dst, &mut other, &half, x0, y0, taps) {
                    for y in 0..dst.height() {
                        assert_eq!(dst.row(0, y, dst.width()), other.row(0, y, dst.width()));
                    }
                } else {
                    x86::cdef_filter(src, dst, area, x0, y0, w, h, taps);
                }
            });
            check_whole::<u16>(39, 10, |src, dst, area, x0, y0, w, h, taps| x86::cdef_filter(src, dst, area, x0, y0, w, h, taps));
            check_whole::<u16>(40, 12, |src, dst, area, x0, y0, w, h, taps| x86::cdef_filter(src, dst, area, x0, y0, w, h, taps));
        }
    }

    /// Den handskrivna koden för NEON mot den enkla, steg för steg.
    #[cfg(target_arch = "aarch64")]
    #[test]
    fn neon_ger_samma_som_den_enkla() {
        // SAFETY: NEON finns på alla aarch64. Det gäller alla anrop nedan.
        unsafe {
            check_direction::<u8>(31, |px, bits| neon::direction(px, bits));
            check_direction::<u16>(32, |px, bits| neon::direction(px, bits));
            check_filter(33, |inside, block, wide, groups, taps, out| neon::filter_block(inside, block, wide, groups, taps, out));
            check_build::<u8>(34, 8, |src, x0, y0, wide, h, block| neon::build_inside(src, x0, y0, wide, h, block));
            check_build::<u16>(35, 12, |src, x0, y0, wide, h, block| neon::build_inside(src, x0, y0, wide, h, block));
            check_write::<u8>(36, |dst, x0, y0, wide, h, out| neon::write_whole(dst, x0, y0, wide, h, out));
            check_write::<u16>(37, |dst, x0, y0, wide, h, out| neon::write_whole(dst, x0, y0, wide, h, out));
            check_whole::<u8>(38, 8, |src, dst, area, x0, y0, w, h, taps| neon::cdef_filter(src, dst, area, x0, y0, w, h, taps));
            check_whole::<u16>(39, 10, |src, dst, area, x0, y0, w, h, taps| neon::cdef_filter(src, dst, area, x0, y0, w, h, taps));
            check_whole::<u16>(40, 12, |src, dst, area, x0, y0, w, h, taps| neon::cdef_filter(src, dst, area, x0, y0, w, h, taps));
        }
    }

    /// Hur lång tid en bild om 1920x1080 tar. Kör med
    /// `cargo test --release cdef::tests::fart -- --ignored --nocapture`.
    #[test]
    #[ignore]
    fn fart() {
        let mut rng = Rng(18);
        for (sub_x, sub_y, planes) in SHAPES {
            let shape = Shape { width: 1920, height: 1080, sub_x, sub_y, planes, bit_depth: 8 };
            let mut s = random_stream(&mut rng, shape);
            // Det tyngsta fallet: allt filtreras, med alla styrkor.
            s.mi.iter_mut().for_each(|mi| mi.flags = 0);
            s.idx.fill(0);
            (s.y_pri, s.y_sec, s.uv_pri, s.uv_sec) = ([9; 8], [2; 8], [5; 8], [1; 8]);
            let f = s.frame();
            let src: Image<u8> = random_image(&mut rng, &s, 0);
            let mut dst = Image::new(s.sizes(), 0, 0u8);
            let mut best = std::time::Duration::MAX;
            for _ in 0..10 {
                let start = std::time::Instant::now();
                cdef_rows(&f, &src.views(0), &mut dst.views_mut(0), 0, s.fb_rows());
                best = best.min(start.elapsed());
            }
            println!("{sub_x}{sub_y} {planes} plan: {best:?}");
        }
    }

    /// Tiden för vart och ett av stegen, i nanosekunder per block om 8x8,
    /// för den enkla koden och för den som processorn väljer. Kör med
    /// `cargo test --release cdef::tests::fart_per_steg -- --ignored --nocapture`.
    #[test]
    #[ignore]
    fn fart_per_steg() {
        fn measure<P: Pixel>(bit_depth: u8) {
            let mut rng = Rng(21);
            let shape = Shape { width: 1920, height: 1080, sub_x: 1, sub_y: 1, planes: 1, bit_depth };
            let s = random_stream(&mut rng, shape);
            let image: Image<P> = random_image(&mut rng, &s, 0);
            let views = image.views(0);
            let src = &views[0];
            let area = Area { sub_x: 0, sub_y: 0, width: 1920, height: 1080 };
            let all_places = places();
            let blocks: Vec<(usize, usize)> = (1..134).flat_map(|r| (1..239).map(move |c| (c * 8, r * 8))).collect();
            let time = |what: &str, run: &mut dyn FnMut(usize, usize) -> usize| {
                let mut best = f64::MAX;
                for _ in 0..7 {
                    let start = std::time::Instant::now();
                    let mut sum = 0;
                    for &(x0, y0) in &blocks {
                        sum += run(x0, y0);
                    }
                    std::hint::black_box(sum);
                    best = best.min(start.elapsed().as_secs_f64() * 1e9 / blocks.len() as f64);
                }
                println!("{bit_depth:2} bitar {what:<28} {best:7.1} ns");
            };
            let bits = u32::from(bit_depth) - 8;
            time("riktning, enkel", &mut |x0, y0| {
                let rows: [&[P; 8]; 8] = std::array::from_fn(|i| eight(&src.row(y0 + i)[x0..]));
                direction(&rows, bits).0
            });
            time("riktning", &mut |x0, y0| cdef_direction(src, x0, y0, bits).0);
            for wide in [true, false] {
                let name = if wide { "brett" } else { "smalt" };
                let mut block: Block = [0; 12 * STRIDE];
                time(&format!("lägga upp {name}, enkel"), &mut |x0, y0| {
                    build_inside(src, x0, y0, wide, 8, std::hint::black_box(&mut block));
                    block[40] as usize
                });
                #[cfg(target_arch = "x86_64")]
                if cpu::level() == Level::Avx2 {
                    time(&format!("lägga upp {name}"), &mut |x0, y0| {
                        // SAFETY: AVX2 finns.
                        unsafe { x86::build_inside(src, x0, y0, wide, 8, std::hint::black_box(&mut block)) };
                        block[40] as usize
                    });
                }
                for (pri, sec) in [(5 << bits, 0), (0, 2 << bits), (5 << bits, 2 << bits)] {
                    let taps = Taps::new(&all_places, pri, sec, 5 + bits as i32, 3, bits);
                    let mut block: Block = [0; 12 * STRIDE];
                    build_inside(src, 800, 400, wide, 8, &mut block);
                    let groups = if wide { 8 } else { 4 };
                    let mut out = [[0i16; 8]; 8];
                    time(&format!("kärna {name} {pri}/{sec}, enkel"), &mut |_, _| {
                        filter_block(true, std::hint::black_box(&block), wide, groups, &taps, &mut out);
                        out[3][3] as usize
                    });
                    #[cfg(target_arch = "x86_64")]
                    if cpu::level() == Level::Avx2 {
                        time(&format!("kärna {name} {pri}/{sec}"), &mut |_, _| {
                            // SAFETY: AVX2 finns.
                            unsafe { x86::filter_block(true, std::hint::black_box(&block), wide, groups, &taps, &mut out) };
                            out[3][3] as usize
                        });
                    }
                }
                let out: [[i16; 8]; 8] = std::array::from_fn(|i| std::array::from_fn(|j| (i * 8 + j) as i16));
                let mut dst: Image<P> = Image::new(s.sizes(), 0, P::default());
                let mut dst_views = dst.views_mut(0);
                time(&format!("skriva {name}, enkel"), &mut |x0, y0| {
                    write_whole(&mut dst_views[0], x0, y0, wide, 8, std::hint::black_box(&out));
                    0
                });
                #[cfg(target_arch = "x86_64")]
                if cpu::level() == Level::Avx2 {
                    time(&format!("skriva {name}"), &mut |x0, y0| {
                        // SAFETY: AVX2 finns.
                        unsafe { x86::write_whole(&mut dst_views[0], x0, y0, wide, 8, std::hint::black_box(&out)) };
                        0
                    });
                }
                let taps = Taps::new(&all_places, 5 << bits, 2 << bits, 5 + bits as i32, 3, bits);
                let (w, h) = if wide { (8, 8) } else { (4, 8) };
                time(&format!("hela filtret {name}, enkel"), &mut |x0, y0| {
                    cdef_filter_with(src, &mut dst_views[0], &area, x0, y0, w, h, &taps, build_inside, filter_block, write_whole);
                    0
                });
                time(&format!("hela filtret {name}"), &mut |x0, y0| {
                    cdef_filter(src, &mut dst_views[0], &area, x0, y0, w, h, &taps);
                    0
                });
                time(&format!("kopiera {name}"), &mut |x0, y0| {
                    copy(src, &mut dst_views[0], &area, x0, y0, w, h);
                    0
                });
            }
        }
        measure::<u8>(8);
        measure::<u16>(10);
    }
}
