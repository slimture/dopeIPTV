//! Loop restoration (standardens 7.17): Wienerfiltret och det självstyrda
//! filtret, som sista steg efter CDEF och uppskalningen.
//!
//! Texten går igenom bilden i rutor om 4x4 lumapunkter. Här räknas i stället
//! varje bit av en rand (stripe) som hör till en och samma enhet för sig, i
//! stycken om högst `CHUNK` punkter på bredden, med raderna i små ringar av
//! mellanresultat. Varje punkt blir densamma som i texten, för den beror bara
//! på var den ligger, på sin enhet och på sin rand.
use super::consts::*;
#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
use super::cpu;
#[cfg(target_arch = "aarch64")]
use super::cpu::Level;
use super::plane::{Pixel, PlaneMut, PlaneRef, same};
use super::tables::SGR_PARAMS;
use super::types::GridRef;

#[cfg(target_arch = "aarch64")]
#[path = "lr_neon.rs"]
mod neon;
#[cfg(target_arch = "x86_64")]
#[path = "lr_x86.rs"]
mod x86;
/// `x86` för processorer utan AVX2, se build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/lr_sse.rs"));
}

/// Så många punkter på bredden räknas i taget. Det håller arbetsminnet litet
/// och lika stort för alla bilder.
const CHUNK: usize = 256;
/// Filtren når tre punkter utanför det de räknar.
const PAD: usize = 3;
/// Så många rader har en rand som mest.
const HELD: usize = 64;
/// A och B i 7.17.3 finns för en punkt extra på var sida.
const SUMS: usize = CHUNK + 2;

/// En restoration unit, som tile-avkodningen fyller i (read_lr_unit, 5.11.58).
#[derive(Clone, Copy, Default, Debug, PartialEq, Eq)]
pub struct LrUnit {
    /// LrType: RESTORE_NONE, RESTORE_WIENER eller RESTORE_SGRPROJ.
    pub kind: u8,
    /// LrWiener[pass][j]. Pass 0 är det lodräta filtret och pass 1 det vågräta.
    pub wiener: [[i8; 3]; 2],
    /// LrSgrSet.
    pub sgr_set: u8,
    /// LrSgrXqd.
    pub sgr_xqd: [i8; 2],
}

/// Ett plans del av lr_params (5.9.20) och enheterna som hör till det.
#[derive(Clone, Copy)]
pub struct LrPlane<'a> {
    /// FrameRestorationType[plane]. Med RESTORE_NONE kopieras planet.
    pub frame_restoration_type: u8,
    /// LoopRestorationSize[plane]: enhetens sida i planets egna punkter.
    pub loop_restoration_size: usize,
    /// LrType, LrWiener, LrSgrSet och LrSgrXqd som `units.at(unitRow, unitCol)`,
    /// minst `LrFrame::unit_rows` gånger `LrFrame::unit_cols`.
    pub units: GridRef<'a, LrUnit>,
}

impl LrPlane<'_> {
    /// Ett plan som inte filtreras.
    pub fn none() -> Self {
        Self { frame_restoration_type: RESTORE_NONE, loop_restoration_size: 0, units: GridRef::from_slice(&[], 0, 0, 0) }
    }
}

/// Det 7.17 läser om bilden.
#[derive(Clone, Copy)]
pub struct LrFrame<'a> {
    /// FrameHeight, i lumapunkter.
    pub frame_height: usize,
    /// UpscaledWidth, i lumapunkter.
    pub upscaled_width: usize,
    pub subsampling_x: u8,
    pub subsampling_y: u8,
    /// BitDepth: 8, 10 eller 12.
    pub bit_depth: u8,
    /// Y, U och V. Med bara luma fylls de andra med `LrPlane::none()`.
    pub planes: [LrPlane<'a>; 3],
}

impl LrFrame<'_> {
    /// subX och subY för planet.
    fn subsampling(&self, plane: usize) -> (usize, usize) {
        if plane == 0 { (0, 0) } else { (usize::from(self.subsampling_x != 0), usize::from(self.subsampling_y != 0)) }
    }

    /// Round2(UpscaledWidth, subX): planets bredd, PlaneEndX + 1.
    pub fn plane_width(&self, plane: usize) -> usize {
        let sub_x = self.subsampling(plane).0;
        self.upscaled_width.saturating_add(sub_x) >> sub_x
    }

    /// Round2(FrameHeight, subY): planets höjd, PlaneEndY + 1.
    pub fn plane_height(&self, plane: usize) -> usize {
        let sub_y = self.subsampling(plane).1;
        self.frame_height.saturating_add(sub_y) >> sub_y
    }

    /// Raderna i randen (stripe) som raden `y` i planet hör till, utan hänsyn
    /// till bildens kanter: StripeStartY ..= StripeEndY i 7.17.1.
    fn stripe_of(&self, plane: usize, y: usize) -> (isize, isize) {
        let sub_y = self.subsampling(plane).1;
        let luma_y = (y << sub_y) / MI_SIZE * MI_SIZE;
        let stripe_num = (luma_y + 8) / 64;
        let start = (stripe_num as isize * 64 - 8) >> sub_y;
        (start, start + (64 >> sub_y) - 1)
    }

    /// Raderna i planet som hör till samma rand som raden `y`. Ränderna är
    /// 64 >> subY rader höga, och den första är 8 >> subY rader kortare.
    pub fn stripe(&self, plane: usize, y: usize) -> std::ops::Range<usize> {
        let (start, end) = self.stripe_of(plane, y.min(isize::MAX as usize >> 2));
        let start = start.max(0) as usize;
        start..(end as usize + 1).min(self.plane_height(plane)).max(start)
    }

    /// unitRows för planet (5.11.57 och 7.17.1).
    pub fn unit_rows(&self, plane: usize) -> usize {
        let size = self.planes.get(plane).map_or(0, |p| p.loop_restoration_size);
        count_units_in_frame(size, self.plane_height(plane))
    }

    /// unitCols för planet.
    pub fn unit_cols(&self, plane: usize) -> usize {
        let size = self.planes.get(plane).map_or(0, |p| p.loop_restoration_size);
        count_units_in_frame(size, self.plane_width(plane))
    }
}

/// count_units_in_frame ur 5.11.57. En enhet utan storlek räknas som en enda.
pub fn count_units_in_frame(unit_size: usize, frame_size: usize) -> usize {
    if unit_size == 0 {
        return 1;
    }
    (frame_size.saturating_add(unit_size >> 1) / unit_size).max(1)
}

/// Arbetsminne för `restore_rows`, ett per tråd. Allt tas i `new`, och
/// storleken beror inte på bilden.
pub struct LrScratch {
    /// En rad ur källan med tre punkter extra på var sida.
    row: Vec<u16>,
    /// Wiener: de sju senaste raderna efter det vågräta steget.
    mid: Vec<i16>,
    /// De fem senaste radernas summor längs raden över tre och fem punkter,
    /// av värdena och av deras kvadrater.
    sum3: Vec<u32>,
    sq3: Vec<u32>,
    sum5: Vec<u32>,
    sq5: Vec<u32>,
    /// Summorna över en hel ruta, och A och B ur dem.
    box_sum: Vec<u32>,
    box_sq: Vec<u32>,
    a: Vec<u32>,
    b: Vec<u32>,
    /// Pass 0: A och B viktade 5, 6, 5 för de två senaste udda raderna.
    a565: Vec<u32>,
    b565: Vec<u32>,
    /// Pass 1: A och B viktade 3, 4, 3 och 4, 4, 4 för de tre senaste raderna.
    a343: Vec<u32>,
    a444: Vec<u32>,
    b343: Vec<u32>,
    b444: Vec<u32>,
    /// flt0 och flt1 i 7.17.2 för en rad.
    flt0: Vec<i32>,
    flt1: Vec<i32>,
    /// De sista kolumnerna i en bit, som de var och som de ska bli.
    kept: Box<[[u16; PAD]; HELD]>,
    held: Box<[[u16; PAD]; HELD]>,
}

impl LrScratch {
    pub fn new() -> Self {
        Self {
            row: vec![0; CHUNK + 2 * PAD],
            mid: vec![0; 7 * CHUNK],
            sum3: vec![0; 5 * SUMS],
            sq3: vec![0; 5 * SUMS],
            sum5: vec![0; 5 * SUMS],
            sq5: vec![0; 5 * SUMS],
            box_sum: vec![0; SUMS],
            box_sq: vec![0; SUMS],
            a: vec![0; SUMS],
            b: vec![0; SUMS],
            a565: vec![0; 2 * CHUNK],
            b565: vec![0; 2 * CHUNK],
            a343: vec![0; 3 * CHUNK],
            a444: vec![0; 3 * CHUNK],
            b343: vec![0; 3 * CHUNK],
            b444: vec![0; 3 * CHUNK],
            flt0: vec![0; CHUNK],
            flt1: vec![0; CHUNK],
            kept: Box::new([[0; PAD]; HELD]),
            held: Box::new([[0; PAD]; HELD]),
        }
    }
}

impl Default for LrScratch {
    fn default() -> Self {
        Self::new()
    }
}

/// Så många gränser mellan ränder ligger kvar i `Deblocked`.
pub const EDGES: usize = 4;
/// Rader som sparas runt varje gräns, hälften på var sida.
pub const EDGE_ROWS: usize = 4;

/// UpscaledCurrFrame: bilden före CDEF. Av den läser filtren bara två rader på
/// var sida om varje gräns mellan ränder, så bara de sparas.
#[derive(Clone, Copy)]
pub struct Deblocked<'a, P: Pixel> {
    plane: PlaneRef<'a, P>,
    /// subY om bara raderna runt gränserna finns, annars är `plane` hela planet.
    edges: Option<usize>,
}

impl<'a, P: Pixel> Deblocked<'a, P> {
    #[cfg(test)]
    fn whole(plane: PlaneRef<'a, P>) -> Self {
        Self { plane, edges: None }
    }

    /// `plane` har `EDGE_ROWS` rader för var och en av de `EDGES` senaste
    /// gränserna, på platsen som `edge_slot` säger.
    pub fn edges(plane: PlaneRef<'a, P>, sub_y: usize) -> Self {
        Self { plane, edges: Some(sub_y) }
    }

    /// Raden `y`, högst två rader från gränsen före raden `edge`.
    #[inline(always)]
    fn row(&self, y: isize, edge: isize) -> &'a [P] {
        match self.edges {
            None => self.plane.row(y as usize),
            Some(sub_y) => self.plane.row(edge_slot(((edge << sub_y) as usize + 8) / 64) + (y + 2 - edge) as usize),
        }
    }

    fn height(&self) -> usize {
        if self.edges.is_some() { usize::MAX } else { self.plane.height() }
    }
}

/// Första raden för gräns nummer `number`, den mellan rand `number - 1` och
/// `number`.
pub fn edge_slot(number: usize) -> usize {
    number % EDGES * EDGE_ROWS
}

/// 7.17 för raderna y0..y1 (i planets egna punkter) i ett plan. `cdef` är
/// UpscaledCdefFrame, `deblocked` är UpscaledCurrFrame och `dst` är LrFrame.
/// Varje punkt i raderna skrivs: filtrerad, eller kopierad ur `cdef` där
/// enheten är RESTORE_NONE eller planet inte filtreras.
///
/// Det som läses för raderna y0..y1: för varje rand s..e (`LrFrame::stripe`)
/// som har rader bland dem, med a = max(y0, s) och b = min(y1, e),
/// - ur `cdef`: raderna max(a - 3, s) .. min(b + 3, e),
/// - ur `deblocked`: raderna max(a - 3, s - 2) .. s om randen inte är den
///   översta, och raderna e .. min(b + 3, e + 2) om den inte är den understa.
///
/// Alltså aldrig något utanför y0 - 3 .. y1 + 3, ur `deblocked` bara de två
/// raderna närmast över och under en rand, och aldrig rader utanför bilden:
/// den närmaste i bilden tas i stället.
///
/// `dst` får vara samma plan som `cdef`, och är det i avkodaren. Då ska hela
/// ränder tas, för en rand läser bara sig själv ur `cdef`, och enheterna ska
/// börja vid en rand, som de alltid gör i en ström. Det som inte filtreras
/// rörs då inte.
///
/// Förutsättningar: `cdef`, `deblocked` och `dst` är minst så stora som planet
/// (`f.plane_width` gånger `f.plane_height`). Är en vy mindre räknas bara det som ryms i alla tre, och då
/// är resultatet inte standardens vid kanten. Stämmer inte planets enheter
/// (ingen storlek eller för litet rutnät) kopieras raderna.
#[allow(clippy::too_many_arguments)]
pub fn restore_rows<P: Pixel>(
    f: &LrFrame,
    plane: usize,
    cdef: PlaneRef<P>,
    deblocked: Deblocked<P>,
    dst: &mut PlaneMut<P>,
    y0: usize,
    y1: usize,
    scratch: &mut LrScratch,
) {
    let width = f.plane_width(plane).min(cdef.width()).min(deblocked.plane.width()).min(dst.width());
    let height = f.plane_height(plane).min(cdef.height()).min(deblocked.height()).min(dst.height());
    let y1 = y1.min(height);
    if width == 0 || y0 >= y1 {
        return;
    }
    let in_place = std::ptr::eq(cdef.ptr(0, y0), dst.ptr(0, y0));
    let (unit_rows, unit_cols) = (f.unit_rows(plane), f.unit_cols(plane));
    let units = f.planes.get(plane).filter(|p| {
        p.frame_restoration_type != RESTORE_NONE
            && p.loop_restoration_size != 0
            && p.units.rows() >= unit_rows
            && p.units.cols() >= unit_cols
    });
    let Some(lr) = units else {
        if !in_place {
            copy_rect(cdef, dst, (0, width), (y0, y1));
        }
        return;
    };
    let unit_size = lr.loop_restoration_size;
    let (sub_x, sub_y) = f.subsampling(plane);
    // En ruta om 4x4 lumapunkter, i planets punkter.
    let (block_w, block_h) = (MI_SIZE >> sub_x, MI_SIZE >> sub_y);
    let bit_depth: u32 = match f.bit_depth {
        0..=8 => 8,
        9..=10 => 10,
        _ => 12,
    };
    let mut source = Source {
        cdef,
        deblocked,
        width,
        height,
        stripe_start: 0,
        stripe_end: 0,
        bit_depth,
        pixel_max: (1 << bit_depth) - 1,
    };

    let mut y = y0;
    while y < y1 {
        // 7.17.1 för rutan som raden ligger i.
        (source.stripe_start, source.stripe_end) = f.stripe_of(plane, y);
        let luma_y = (y << sub_y) / MI_SIZE * MI_SIZE;
        let unit_row = (((luma_y + 8) >> sub_y) / unit_size).min(unit_rows - 1);
        // Raderna härifrån som har samma rand och samma rad av enheter.
        let mut end = y1.min((source.stripe_end + 1) as usize);
        if unit_row + 1 < unit_rows {
            let next = (unit_row + 1).saturating_mul(unit_size).saturating_sub(8 >> sub_y);
            end = end.min(next.div_ceil(block_h).saturating_mul(block_h));
        }
        let end = end.max(y + 1);

        // Kolumnerna strax till vänster om `x` väntar i `held`.
        let mut waiting = false;
        let mut x = 0;
        while x < width {
            let unit_col = (x / block_w * block_w / unit_size).min(unit_cols - 1);
            let mut x_end = width;
            if unit_col + 1 < unit_cols {
                let next = (unit_col + 1).saturating_mul(unit_size);
                x_end = x_end.min(next.div_ceil(block_w).saturating_mul(block_w));
            }
            let x_end = x_end.max(x + 1);
            let unit = lr.units.at(unit_row, unit_col);
            match unit.kind {
                RESTORE_WIENER | RESTORE_SGRPROJ => {
                    let mut from = x;
                    while from < x_end {
                        let to = x_end.min(from + CHUNK);
                        // På plats: nästa bit läser de sista kolumnerna i den
                        // här som de var, så de får sina nya värden sedan.
                        let hold = in_place && to < width && to - from >= PAD && end - y <= HELD;
                        if hold {
                            columns(dst, to, (y, end), |row, i| scratch.kept[i] = row.map(|px| px.to_i32() as u16));
                        }
                        if unit.kind == RESTORE_WIENER {
                            wiener_rect(&source, unit, dst, (from, to), (y, end), scratch);
                        } else {
                            sgr_rect(&source, unit, dst, (from, to), (y, end), scratch);
                        }
                        if waiting {
                            columns(dst, from, (y, end), |row, i| *row = scratch.held[i].map(|px| P::from_i32(px.into())));
                        }
                        if hold {
                            columns(dst, to, (y, end), |row, i| {
                                scratch.held[i] = row.map(|px| px.to_i32() as u16);
                                *row = scratch.kept[i].map(|px| P::from_i32(px.into()));
                            });
                        }
                        waiting = hold;
                        from = to;
                    }
                }
                _ => {
                    if waiting {
                        columns(dst, x, (y, end), |row, i| *row = scratch.held[i].map(|px| P::from_i32(px.into())));
                        waiting = false;
                    }
                    if !in_place {
                        copy_rect(cdef, dst, (x, x_end), (y, end));
                    }
                }
            }
            x = x_end;
        }
        y = end;
    }
}

/// Kör `each` för de `PAD` kolumnerna till vänster om `x` i raderna y0..y1.
#[inline(always)]
fn columns<P: Pixel>(dst: &mut PlaneMut<P>, x: usize, (y0, y1): (usize, usize), mut each: impl FnMut(&mut [P; PAD], usize)) {
    for (i, y) in (y0..y1).enumerate() {
        if let Some(row) = dst.row_mut(x - PAD, y, PAD).first_chunk_mut() {
            each(row, i);
        }
    }
}

fn copy_rect<P: Pixel>(src: PlaneRef<P>, dst: &mut PlaneMut<P>, (x0, x1): (usize, usize), (y0, y1): (usize, usize)) {
    for y in y0..y1 {
        dst.row_mut(x0, y, x1 - x0).copy_from_slice(&src.row(y)[x0..x1]);
    }
}

/// Det filtren läser: de två bilderna, planets mått och randen som gäller.
struct Source<'a, P: Pixel> {
    cdef: PlaneRef<'a, P>,
    deblocked: Deblocked<'a, P>,
    /// PlaneEndX + 1 och PlaneEndY + 1.
    width: usize,
    height: usize,
    /// StripeStartY och StripeEndY.
    stripe_start: isize,
    stripe_end: isize,
    bit_depth: u32,
    pixel_max: i32,
}

impl<'a, P: Pixel> Source<'a, P> {
    /// 7.17.6 på höjden: i randen tas raden ur bilden efter CDEF, och utanför
    /// den ur bilden före CDEF, högst två rader bort.
    #[inline(always)]
    fn row(&self, y: isize) -> &'a [P] {
        let y = y.clamp(0, self.height as isize - 1);
        let row = if y < self.stripe_start {
            self.deblocked.row(y.max(self.stripe_start - 2), self.stripe_start)
        } else if y > self.stripe_end {
            self.deblocked.row(y.min(self.stripe_end + 2), self.stripe_end + 1)
        } else {
            self.cdef.row(y as usize)
        };
        &row[..self.width]
    }

    /// 7.17.6 på bredden: punkterna x0 - PAD .. x1 + PAD i raden `y`, där de
    /// utanför planet är kopior av den närmaste i det. `out` har precis så
    /// många platser. Värdena hålls inom bitdjupet, så att summorna längre
    /// fram har sina gränser också för en trasig bild.
    fn load(&self, y: isize, xs: (usize, usize), out: &mut [u16]) {
        #[cfg(target_arch = "x86_64")]
        // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
        cpu::on_x86!(cpu::level(), k => return unsafe { k::load(self, y, xs, out) });
        self.load_plain(y, xs, out)
    }

    /// Punkterna som `load` ger, utan att kopiera dem där de redan ligger så:
    /// 16 bitar, och hela biten inne i planet. `room` används annars.
    #[inline]
    fn line<'r>(&self, y: isize, (x0, x1): (usize, usize), room: &'r mut [u16]) -> &'r [u16]
    where
        'a: 'r,
    {
        if x0 >= PAD
            && x1 + PAD <= self.width
            && let Some(row) = same::<P, u16>(self.row(y))
        {
            let line = &row[x0 - PAD..x1 + PAD];
            debug_assert!(line.iter().all(|&px| i32::from(px) <= self.pixel_max));
            return line;
        }
        self.load(y, (x0, x1), room);
        room
    }

    #[inline(always)]
    fn load_plain(&self, y: isize, (x0, x1): (usize, usize), out: &mut [u16]) {
        let row = self.row(y);
        let from = x0.saturating_sub(PAD);
        let to = (x1 + PAD).min(self.width);
        let (left, rest) = out.split_at_mut(PAD - (x0 - from));
        let (inner, right) = rest.split_at_mut(to - from);
        // Gränsen prövas i 16 bitar, så att kompilatorn slipper räkna i 32.
        let max = self.pixel_max as u16;
        for (o, px) in inner.iter_mut().zip(&row[from..to]) {
            *o = (px.to_i32() as u16).min(max);
        }
        left.fill(inner[0]);
        right.fill(inner[inner.len() - 1]);
    }
}

/// 7.17.5.
fn wiener_coefficients(coeff: [i8; 3]) -> [i32; 7] {
    let mut filter = [0; 7];
    filter[3] = 128;
    for (i, &c) in coeff.iter().enumerate() {
        let c = i32::from(c);
        filter[i] = c;
        filter[6 - i] = c;
        filter[3] -= 2 * c;
    }
    filter
}

/// 7.17.4 för en bit av en rand: kolumnerna x0..x1 (högst CHUNK) och raderna
/// y0..y1, som alla hör till enheten `unit`.
fn wiener_rect<P: Pixel>(
    src: &Source<P>,
    unit: &LrUnit,
    dst: &mut PlaneMut<P>,
    (x0, x1): (usize, usize),
    (y0, y1): (usize, usize),
    scratch: &mut LrScratch,
) {
    let w = x1 - x0;
    let vfilter = wiener_coefficients(unit.wiener[0]);
    let hfilter = wiener_coefficients(unit.wiener[1]);
    // 7.11.3.2 med isCompound = 0.
    let (round0, round1) = if src.bit_depth == 12 { (5, 9) } else { (3, 11) };
    let offset = 1 << (src.bit_depth + FILTER_BITS as u32 - round0 - 1);
    let limit = (1 << (src.bit_depth + 1 + FILTER_BITS as u32 - round0)) - 1;
    let row = &mut scratch.row[..w + 2 * PAD];
    for k in 0..y1 - y0 + 6 {
        let row = src.line(y0 as isize + k as isize - 3, (x0, x1), row);
        wiener_h(row, &hfilter, round0, (-offset, limit - offset), &mut scratch.mid[k % 7 * CHUNK..][..w]);
        if k >= 6 {
            // Ringen håller raderna k - 6 ..= k, och den äldsta ligger efter den nyaste.
            let rows = std::array::from_fn(|t| &scratch.mid[(k + 1 + t) % 7 * CHUNK..][..w]);
            wiener_v(rows, &vfilter, round1, src.pixel_max, dst.row_mut(x0, y0 + k - 6, w));
        }
    }
}

/// 7.17.4, det vågräta steget för en rad. `src` har tre punkter mer än `out`
/// på var sida. Resultatet ryms i 16 bitar genom klippningen.
fn wiener_h(src: &[u16], filter: &[i32; 7], round0: u32, range: (i32, i32), out: &mut [i16]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::wiener_h(src, filter, round0, range, out) });
    #[cfg(target_arch = "aarch64")]
    if cpu::level() == Level::Neon {
        // SAFETY: NEON finns på alla aarch64.
        return unsafe { neon::wiener_h(src, filter, round0, range, out) };
    }
    wiener_h_plain(src, filter, round0, range, out)
}

#[inline(always)]
fn wiener_h_plain(src: &[u16], filter: &[i32; 7], round0: u32, (low, high): (i32, i32), out: &mut [i16]) {
    let half = 1 << (round0 - 1);
    for (o, t) in out.iter_mut().zip(src.windows(7)) {
        let s = filter[3] * i32::from(t[3])
            + filter[0] * (i32::from(t[0]) + i32::from(t[6]))
            + filter[1] * (i32::from(t[1]) + i32::from(t[5]))
            + filter[2] * (i32::from(t[2]) + i32::from(t[4]));
        *o = ((s + half) >> round0).clamp(low, high) as i16;
    }
}

/// 7.17.4, det lodräta steget för en rad. `rows` är de sju raderna efter det
/// vågräta steget, uppifrån och ned, och var och en är minst så lång som `out`.
fn wiener_v<P: Pixel>(rows: [&[i16]; 7], filter: &[i32; 7], round1: u32, pixel_max: i32, out: &mut [P]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::wiener_v(rows, filter, round1, pixel_max, out) });
    #[cfg(target_arch = "aarch64")]
    if cpu::level() == Level::Neon {
        // SAFETY: NEON finns på alla aarch64.
        return unsafe { neon::wiener_v(rows, filter, round1, pixel_max, out) };
    }
    wiener_v_plain(rows, filter, round1, pixel_max, out)
}

#[inline(always)]
fn wiener_v_plain<P: Pixel>(rows: [&[i16]; 7], filter: &[i32; 7], round1: u32, pixel_max: i32, out: &mut [P]) {
    let w = out.len();
    let rows = [&rows[0][..w], &rows[1][..w], &rows[2][..w], &rows[3][..w], &rows[4][..w], &rows[5][..w], &rows[6][..w]];
    let half = 1 << (round1 - 1);
    for (c, o) in out.iter_mut().enumerate() {
        let s = filter[3] * i32::from(rows[3][c])
            + filter[0] * (i32::from(rows[0][c]) + i32::from(rows[6][c]))
            + filter[1] * (i32::from(rows[1][c]) + i32::from(rows[5][c]))
            + filter[2] * (i32::from(rows[2][c]) + i32::from(rows[4][c]));
        *o = P::from_i32(((s + half) >> round1).clamp(0, pixel_max));
    }
}

/// Det 7.17.3 räknar ut en gång för en enhet och ett pass.
#[derive(Clone, Copy)]
struct BoxPass {
    n: u32,
    s: u32,
    one_over_n: u32,
}

impl BoxPass {
    /// Inget om passet är avstängt (r = 0). I Sgr_Params har pass 0 annars
    /// alltid radien 2 och pass 1 radien 1, och det bygger `sgr_rect` på.
    fn new(set: usize, pass: usize) -> Option<Self> {
        let r = u32::from(SGR_PARAMS[set][pass * 2]);
        let eps = u32::from(SGR_PARAMS[set][pass * 2 + 1]);
        if r == 0 {
            return None;
        }
        let n = (2 * r + 1) * (2 * r + 1);
        let n2e = n * n * eps;
        Some(Self {
            n,
            s: ((1 << SGRPROJ_MTABLE_BITS) + n2e / 2) / n2e,
            one_over_n: ((1 << SGRPROJ_RECIP_BITS) + n / 2) / n,
        })
    }
}

/// 7.17.2 och 7.17.3 för en bit av en rand: kolumnerna x0..x1 (högst CHUNK)
/// och raderna y0..y1, som alla hör till enheten `unit`.
///
/// A och B räknas rad för rad, från raden över biten till raden under den,
/// och viktas genast längs raden. En rad i bilden blir färdig när A och B
/// finns för raden under den.
fn sgr_rect<P: Pixel>(
    src: &Source<P>,
    unit: &LrUnit,
    dst: &mut PlaneMut<P>,
    (x0, x1): (usize, usize),
    (y0, y1): (usize, usize),
    scratch: &mut LrScratch,
) {
    let set = usize::from(unit.sgr_set) % SGR_PARAMS.len();
    let (pass0, pass1) = (BoxPass::new(set, 0), BoxPass::new(set, 1));
    let w0 = i32::from(unit.sgr_xqd[0]);
    let w1 = i32::from(unit.sgr_xqd[1]);
    let w2 = (1 << SGRPROJ_PRJ_BITS) - w0 - w1;
    let (w, h) = (x1 - x0, y1 - y0);
    let n = w + 2;
    // Så många rader över och under den egna som summorna tar med.
    let reach = if pass0.is_some() { 2 } else { 1 };
    let LrScratch { row, sum3, sq3, sum5, sq5, box_sum, box_sq, a, b, a565, b565, a343, a444, b343, b444, flt0, flt1, .. } =
        scratch;
    let row = &mut row[..w + 2 * PAD];
    let (box_sum, box_sq, a, b) = (&mut box_sum[..n], &mut box_sq[..n], &mut a[..n], &mut b[..n]);
    let (flt0, flt1) = (&mut flt0[..w], &mut flt1[..w]);
    let mut line = [P::default(); CHUNK];

    // Rad k av A och B hör till bildens rad y0 - 1 + k, och rad m av summorna
    // längs raden till bildens rad y0 - 1 - reach + m.
    let mut loaded = 0;
    for k in 0..h + 2 {
        while loaded <= k + 2 * reach {
            let row = src.line(y0 as isize + loaded as isize - 1 - reach as isize, (x0, x1), row);
            let at = loaded % 5 * SUMS;
            if pass0.is_some() {
                box_h5(row, &mut sum5[at..][..n], &mut sq5[at..][..n]);
            }
            if pass1.is_some() {
                box_h3(&row[1..], &mut sum3[at..][..n], &mut sq3[at..][..n]);
            }
            loaded += 1;
        }
        // Pass 0 använder bara de udda raderna av A och B. Rutornas översta
        // rad är alltid jämn, så det är radens läge i bilden som avgör.
        let odd = (y0 + k) % 2 == 0;
        if let Some(pass) = pass0.filter(|_| odd) {
            add5(sum5, k, box_sum);
            add5(sq5, k, box_sq);
            sgr_ab(box_sq, box_sum, &pass, src.bit_depth, a, b);
            let at = k / 2 % 2 * CHUNK;
            weigh_565(a, &mut a565[at..][..w]);
            weigh_565(b, &mut b565[at..][..w]);
        }
        if let Some(pass) = pass1 {
            add3(sum3, k + reach - 1, box_sum);
            add3(sq3, k + reach - 1, box_sq);
            sgr_ab(box_sq, box_sum, &pass, src.bit_depth, a, b);
            let at = k % 3 * CHUNK;
            weigh_343_444(a, &mut a343[at..][..w], &mut a444[at..][..w]);
            weigh_343_444(b, &mut b343[at..][..w], &mut b444[at..][..w]);
        }
        if k < 2 {
            continue;
        }

        // Raderna k - 2, k - 1 och k av A och B ligger över, på och under den
        // här raden i bilden.
        let y = y0 + k - 2;
        // Raden skrivs på samma plats, så den läses ur en kopia.
        line[..w].copy_from_slice(&src.cdef.row(y)[x0..x1]);
        let px = &line[..w];
        if pass0.is_some() {
            if odd {
                let (above, below) = ((k - 2) / 2 % 2 * CHUNK, k / 2 % 2 * CHUNK);
                let rows_a = [&a565[above..][..w], &a565[below..][..w]];
                let rows_b = [&b565[above..][..w], &b565[below..][..w]];
                sgr_flt(rows_a, rows_b, px, 5, flt0);
            } else {
                let at = (k - 1) / 2 % 2 * CHUNK;
                sgr_flt([&a565[at..][..w]], [&b565[at..][..w]], px, 4, flt0);
            }
        }
        if pass1.is_some() {
            let (above, at, below) = ((k - 2) % 3 * CHUNK, (k - 1) % 3 * CHUNK, k % 3 * CHUNK);
            let rows_a = [&a343[above..][..w], &a444[at..][..w], &a343[below..][..w]];
            let rows_b = [&b343[above..][..w], &b444[at..][..w], &b343[below..][..w]];
            sgr_flt(rows_a, rows_b, px, 5, flt1);
        }
        let flt = (pass0.map(|_| &*flt0), pass1.map(|_| &*flt1));
        sgr_mix(px, flt, [w0, w1, w2], src.pixel_max, dst.row_mut(x0, y, w));
    }
}

// Kärnorna i det självstyrda filtret är skrivna så att kompilatorn räknar dem
// i vektorer. Var och en finns i två byggen av samma kod: det enkla, och i
// `x86` ett med AVX2 påslaget.

/// Summor längs raden över fem punkter, av värdena och av deras kvadrater.
/// `src` har två punkter mer än resultatet på var sida.
fn box_h5(src: &[u16], sum: &mut [u32], sq: &mut [u32]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::box_h5(src, sum, sq) });
    box_h5_plain(src, sum, sq)
}

#[inline(always)]
fn box_h5_plain(src: &[u16], sum: &mut [u32], sq: &mut [u32]) {
    for ((sum, sq), t) in sum.iter_mut().zip(sq.iter_mut()).zip(src.windows(5)) {
        let t = [u32::from(t[0]), u32::from(t[1]), u32::from(t[2]), u32::from(t[3]), u32::from(t[4])];
        *sum = t[0] + t[1] + t[2] + t[3] + t[4];
        *sq = t[0] * t[0] + t[1] * t[1] + t[2] * t[2] + t[3] * t[3] + t[4] * t[4];
    }
}

/// Som `box_h5` över tre punkter. `src` har en punkt mer på var sida.
fn box_h3(src: &[u16], sum: &mut [u32], sq: &mut [u32]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::box_h3(src, sum, sq) });
    box_h3_plain(src, sum, sq)
}

#[inline(always)]
fn box_h3_plain(src: &[u16], sum: &mut [u32], sq: &mut [u32]) {
    for ((sum, sq), t) in sum.iter_mut().zip(sq.iter_mut()).zip(src.windows(3)) {
        let t = [u32::from(t[0]), u32::from(t[1]), u32::from(t[2])];
        *sum = t[0] + t[1] + t[2];
        *sq = t[0] * t[0] + t[1] * t[1] + t[2] * t[2];
    }
}

/// Summan av fem rader i följd ur ringen, från rad `first`.
fn add5(ring: &[u32], first: usize, out: &mut [u32]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::add5(ring, first, out) });
    add5_plain(ring, first, out)
}

#[inline(always)]
fn add5_plain(ring: &[u32], first: usize, out: &mut [u32]) {
    let n = out.len();
    let rows: [&[u32]; 5] = std::array::from_fn(|t| &ring[(first + t) % 5 * SUMS..][..n]);
    for (c, o) in out.iter_mut().enumerate() {
        *o = rows[0][c] + rows[1][c] + rows[2][c] + rows[3][c] + rows[4][c];
    }
}

/// Summan av tre rader i följd ur ringen, från rad `first`.
fn add3(ring: &[u32], first: usize, out: &mut [u32]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::add3(ring, first, out) });
    add3_plain(ring, first, out)
}

#[inline(always)]
fn add3_plain(ring: &[u32], first: usize, out: &mut [u32]) {
    let n = out.len();
    let rows: [&[u32]; 3] = std::array::from_fn(|t| &ring[(first + t) % 5 * SUMS..][..n]);
    for (c, o) in out.iter_mut().enumerate() {
        *o = rows[0][c] + rows[1][c] + rows[2][c];
    }
}

/// a2 i 7.17.3 ur z, där allt från 255 räknas som 255: 1 för noll, 256 för
/// 255 och däremellan ((z << 8) + z / 2) / (z + 1).
///
/// Divisionen görs med flyttal, för då räknar kompilatorn hela raden i
/// vektorer. Det blir samma tal: täljare och nämnare är små heltal som
/// flyttalen har precis, och kvoten är antingen ett heltal eller minst 1/255
/// ifrån ett, långt mer än avrundningen kan flytta den.
#[inline(always)]
fn sgr_a2(z: u32) -> u32 {
    let z = z.min(255);
    let quotient = ((z << SGRPROJ_SGR_BITS) + z / 2) as i32 as f32 / (z + 1) as i32 as f32;
    // SAFETY: z är högst 255, så kvoten ligger mellan 0 och 65407. Den vanliga
    // omvandlingen prövar gränserna för varje tal och går då inte i vektorer.
    let quotient = unsafe { quotient.to_int_unchecked::<i32>() } as u32;
    quotient.max(1) + u32::from(z == 255)
}

/// 7.17.3: A och B för en rad ur summorna över rutan runt varje punkt.
///
/// Med värden inom bitdjupet ryms allt i 32 bitar: b2 blir som mest
/// 255 * 25 * 4095 * 164, strax under två upphöjt till 32, och p * s hålls
/// där genom att p klipps vid ett värde som ändå ger z = 255.
fn sgr_ab(sq: &[u32], sum: &[u32], pass: &BoxPass, bit_depth: u32, a_out: &mut [u32], b_out: &mut [u32]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::sgr_ab(sq, sum, pass, bit_depth, a_out, b_out) });
    sgr_ab_plain(sq, sum, pass, bit_depth, a_out, b_out)
}

#[inline(always)]
fn sgr_ab_plain(sq: &[u32], sum: &[u32], pass: &BoxPass, bit_depth: u32, a_out: &mut [u32], b_out: &mut [u32]) {
    let shift = bit_depth - 8;
    // Round2 med n = 0 lägger inte till något.
    let (half_a, half_d) = ((1 << (2 * shift)) >> 1, (1 << shift) >> 1);
    let half_z = 1 << (SGRPROJ_MTABLE_BITS - 1);
    let p_max = (u32::MAX - half_z) / pass.s.max(1);
    for (((&sq, &sum), a_out), b_out) in sq.iter().zip(sum).zip(a_out.iter_mut()).zip(b_out.iter_mut()) {
        let a = (sq + half_a) >> (2 * shift);
        let d = (sum + half_d) >> shift;
        let p = (a * pass.n).saturating_sub(d * d);
        let a2 = sgr_a2((p.min(p_max) * pass.s + half_z) >> SGRPROJ_MTABLE_BITS);
        let b2 = ((1 << SGRPROJ_SGR_BITS) - a2) * sum * pass.one_over_n;
        *a_out = a2;
        *b_out = (b2 + (1 << (SGRPROJ_RECIP_BITS - 1))) >> SGRPROJ_RECIP_BITS;
    }
}

/// Vikterna 5, 6, 5 längs raden: de udda raderna i pass 0. `v` har en punkt
/// mer än `out` på var sida.
fn weigh_565(v: &[u32], out: &mut [u32]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::weigh_565(v, out) });
    weigh_565_plain(v, out)
}

#[inline(always)]
fn weigh_565_plain(v: &[u32], out: &mut [u32]) {
    for (o, t) in out.iter_mut().zip(v.windows(3)) {
        *o = 5 * (t[0] + t[2]) + 6 * t[1];
    }
}

/// Vikterna i pass 1: 3, 4, 3 för raden över och raden under, och 4, 4, 4
/// för raden själv.
fn weigh_343_444(v: &[u32], out343: &mut [u32], out444: &mut [u32]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::weigh_343_444(v, out343, out444) });
    weigh_343_444_plain(v, out343, out444)
}

#[inline(always)]
fn weigh_343_444_plain(v: &[u32], out343: &mut [u32], out444: &mut [u32]) {
    for ((o343, o444), t) in out343.iter_mut().zip(out444.iter_mut()).zip(v.windows(3)) {
        *o343 = 3 * (t[0] + t[2]) + 4 * t[1];
        *o444 = 4 * (t[0] + t[1] + t[2]);
    }
}

/// F i 7.17.3 för en rad: de viktade raderna av A och B läggs ihop, och
/// `shift` är 5 när vikterna summerar till 32 och 4 när de summerar till 16.
fn sgr_flt<P: Pixel, const N: usize>(a: [&[u32]; N], b: [&[u32]; N], px: &[P], shift: i32, out: &mut [i32]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::sgr_flt(a, b, px, shift, out) });
    sgr_flt_plain(a, b, px, shift, out)
}

#[inline(always)]
fn sgr_flt_plain<P: Pixel, const N: usize>(a: [&[u32]; N], b: [&[u32]; N], px: &[P], shift: i32, out: &mut [i32]) {
    let bits = SGRPROJ_SGR_BITS + shift - SGRPROJ_RST_BITS;
    let half = 1 << (bits - 1);
    let w = out.len();
    let (a, b, px) = (a.map(|row| &row[..w]), b.map(|row| &row[..w]), &px[..w]);
    for c in 0..w {
        let a: u32 = a.iter().map(|row| row[c]).sum();
        let b: u32 = b.iter().map(|row| row[c]).sum();
        out[c] = ((a * px[c].to_i32() as u32 + b + half) >> bits) as i32;
    }
}

/// 7.17.2: punkten vägs ihop med de filtrerade raderna som finns.
fn sgr_mix<P: Pixel>(px: &[P], flt: (Option<&[i32]>, Option<&[i32]>), w: [i32; 3], pixel_max: i32, out: &mut [P]) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::sgr_mix(px, flt, w, pixel_max, out) });
    sgr_mix_plain(px, flt, w, pixel_max, out)
}

#[inline(always)]
fn sgr_mix_plain<P: Pixel>(px: &[P], flt: (Option<&[i32]>, Option<&[i32]>), w: [i32; 3], pixel_max: i32, out: &mut [P]) {
    let bits = SGRPROJ_RST_BITS + SGRPROJ_PRJ_BITS;
    let finish = |v: i32| P::from_i32(((v + (1 << (bits - 1))) >> bits).clamp(0, pixel_max));
    let u = |px: &P| px.to_i32() << SGRPROJ_RST_BITS;
    match flt {
        (Some(flt0), Some(flt1)) => {
            for (((o, px), &f0), &f1) in out.iter_mut().zip(px).zip(flt0).zip(flt1) {
                *o = finish(w[1] * u(px) + w[0] * f0 + w[2] * f1);
            }
        }
        (Some(flt0), None) => {
            for ((o, px), &f0) in out.iter_mut().zip(px).zip(flt0) {
                *o = finish((w[1] + w[2]) * u(px) + w[0] * f0);
            }
        }
        (None, Some(flt1)) => {
            for ((o, px), &f1) in out.iter_mut().zip(px).zip(flt1) {
                *o = finish((w[1] + w[0]) * u(px) + w[2] * f1);
            }
        }
        (None, None) => {
            for (o, px) in out.iter_mut().zip(px) {
                *o = finish((w[0] + w[1] + w[2]) * u(px));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use super::super::tables::{SGRPROJ_XQD_MAX, SGRPROJ_XQD_MIN, WIENER_TAPS_MAX, WIENER_TAPS_MIN};

    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 7;
            self.0 ^= self.0 << 17;
            self.0
        }

        fn below(&mut self, n: usize) -> usize {
            (self.next() >> 11) as usize % n
        }

        /// Ett tal i low..=high.
        fn between(&mut self, low: i32, high: i32) -> i32 {
            low + self.below((high - low + 1) as usize) as i32
        }
    }

    /// Ett plan för prov. Steget är bredare än planet, och vyerna är precis
    /// så stora som planet: en läsning utanför ger panik.
    #[derive(Clone)]
    struct Picture<P: Pixel> {
        data: Vec<P>,
        width: usize,
        height: usize,
    }

    impl<P: Pixel> Picture<P> {
        fn new(width: usize, height: usize) -> Self {
            Self { data: vec![P::default(); (width + 3) * height], width, height }
        }

        fn from_values(width: usize, height: usize, values: &[u16]) -> Self {
            let mut picture = Self::new(width, height);
            for y in 0..height {
                for x in 0..width {
                    picture.data[y * (width + 3) + x] = P::from_i32(i32::from(values[y * width + x]));
                }
            }
            picture
        }

        fn view(&self) -> PlaneRef<'_, P> {
            PlaneRef::from_slice(&self.data, self.width + 3, self.width, self.height)
        }

        fn view_mut(&mut self) -> PlaneMut<'_, P> {
            PlaneMut::from_slice(&mut self.data, self.width + 3, self.width, self.height)
        }

        fn rows(&self) -> Vec<Vec<i64>> {
            let at = |x: usize, y: usize| i64::from(self.data[y * (self.width + 3) + x].to_i32());
            (0..self.height).map(|y| (0..self.width).map(|x| at(x, y)).collect()).collect()
        }
    }

    /// Lutningar, kanter och brus av olika styrka, så att det självstyrda
    /// filtret får både lugna och oroliga ytor.
    fn values(rng: &mut Rng, width: usize, height: usize, bit_depth: u8) -> Vec<u16> {
        let max = (1i64 << bit_depth) - 1;
        let noise = [0, 1, 2, 3, 8, 40, max][rng.below(7)];
        let (slope_x, slope_y) = (rng.between(-4, 4) as i64, rng.between(-4, 4) as i64);
        let base = rng.below(max as usize + 1) as i64;
        let step = [0, 0, max / 16, max / 3][rng.below(4)];
        let seed = rng.next();
        let mut out = Vec::with_capacity(width * height);
        for y in 0..height {
            for x in 0..width {
                let block = (x as u64 / 13).wrapping_mul(0x9e37_79b9).wrapping_add((y as u64 / 11).wrapping_mul(0x85eb_ca6b)) ^ seed;
                let level = if block.wrapping_mul(0x2545_f491_4f6c_dd1d) >> 62 == 0 { step } else { 0 };
                let value = base + slope_x * x as i64 + slope_y * y as i64 + level + rng.between(-(noise as i32), noise as i32) as i64;
                out.push(value.clamp(0, max) as u16);
            }
        }
        out
    }

    /// En bild att filtrera: måtten, enheterna och de två bilderna för ett plan.
    #[derive(Clone)]
    struct Case {
        frame_height: usize,
        upscaled_width: usize,
        subsampling: (u8, u8),
        bit_depth: u8,
        plane: usize,
        frame_restoration_type: u8,
        unit_size: usize,
        units: Vec<LrUnit>,
        grid: (usize, usize),
        cdef: Vec<u16>,
        deblocked: Vec<u16>,
    }

    impl Case {
        fn frame(&self) -> LrFrame<'_> {
            let mut planes = [LrPlane::none(); 3];
            planes[self.plane] = LrPlane {
                frame_restoration_type: self.frame_restoration_type,
                loop_restoration_size: self.unit_size,
                units: GridRef::from_slice(&self.units, self.grid.1, self.grid.0, self.grid.1),
            };
            LrFrame {
                frame_height: self.frame_height,
                upscaled_width: self.upscaled_width,
                subsampling_x: self.subsampling.0,
                subsampling_y: self.subsampling.1,
                bit_depth: self.bit_depth,
                planes,
            }
        }

        fn size(&self) -> (usize, usize) {
            let f = self.frame();
            (f.plane_width(self.plane), f.plane_height(self.plane))
        }

        /// Filtrera raderna i de bitar som `pieces` säger, i den ordningen.
        fn run<P: Pixel>(&self, pieces: &[(usize, usize)]) -> Vec<Vec<i64>> {
            let (width, height) = self.size();
            let cdef = Picture::<P>::from_values(width, height, &self.cdef);
            let deblocked = Picture::<P>::from_values(width, height, &self.deblocked);
            let mut out = Picture::<P>::new(width, height);
            let mut scratch = LrScratch::new();
            for &(y0, y1) in pieces {
                restore_rows(&self.frame(), self.plane, cdef.view(), Deblocked::whole(deblocked.view()), &mut out.view_mut(), y0, y1, &mut scratch);
            }
            out.rows()
        }

        fn run_whole<P: Pixel>(&self) -> Vec<Vec<i64>> {
            self.run::<P>(&[(0, self.size().1)])
        }

        fn by_the_text(&self) -> Vec<Vec<i64>> {
            let (width, height) = self.size();
            let rows = |values: &[u16]| -> Vec<Vec<i64>> {
                (0..height).map(|y| values[y * width..][..width].iter().map(|&v| i64::from(v)).collect()).collect()
            };
            let (cdef, curr) = (rows(&self.cdef), rows(&self.deblocked));
            let f = self.frame();
            let mut text = ByTheText {
                f: &f,
                upscaled_cdef_frame: &cdef,
                upscaled_curr_frame: &curr,
                lr_frame: cdef.clone(),
                stripe_start_y: 0,
                stripe_end_y: 0,
                plane_end_x: 0,
                plane_end_y: 0,
            };
            text.loop_restoration(self.plane);
            text.lr_frame
        }
    }

    fn random_unit(rng: &mut Rng, plane: usize, wild: bool) -> LrUnit {
        let mut unit = LrUnit { kind: [RESTORE_NONE, RESTORE_WIENER, RESTORE_SGRPROJ][rng.below(3)], ..LrUnit::default() };
        if wild && rng.below(8) == 0 {
            unit.kind = [RESTORE_SWITCHABLE, 77, 255][rng.below(3)];
        }
        for pass in 0..2 {
            for j in 0..3 {
                unit.wiener[pass][j] = if wild {
                    rng.between(-128, 127) as i8
                } else if plane > 0 && j == 0 {
                    0
                } else {
                    rng.between(i32::from(WIENER_TAPS_MIN[j]), i32::from(WIENER_TAPS_MAX[j])) as i8
                };
            }
        }
        unit.sgr_set = rng.below(if wild { 256 } else { 16 }) as u8;
        for i in 0..2 {
            unit.sgr_xqd[i] = if wild {
                rng.between(-128, 127) as i8
            } else {
                rng.between(i32::from(SGRPROJ_XQD_MIN[i]), i32::from(SGRPROJ_XQD_MAX[i])) as i8
            };
        }
        unit
    }

    fn random_case(rng: &mut Rng) -> Case {
        let wild = rng.below(4) == 0;
        let subsampling = [(0, 0), (1, 1), (1, 0), (0, 1)][rng.below(4)];
        let bit_depth = [8, 10, 12][rng.below(3)];
        let plane = rng.below(3);
        let (frame_height, upscaled_width) = match rng.below(6) {
            0 => (1 + rng.below(12), 1 + rng.below(12)),
            1 => (1 + rng.below(40), 200 + rng.below(250)),
            2 => (100 + rng.below(160), 1 + rng.below(40)),
            _ => (1 + rng.below(150), 1 + rng.below(180)),
        };
        let unit_size = if wild { [1, 3, 5, 7, 12, 50, 100, 1000][rng.below(8)] } else { [32, 64, 128, 256][rng.below(4)] };
        let mut case = Case {
            frame_height,
            upscaled_width,
            subsampling,
            bit_depth,
            plane,
            frame_restoration_type: [RESTORE_WIENER, RESTORE_SGRPROJ, RESTORE_SWITCHABLE][rng.below(3)],
            unit_size,
            units: Vec::new(),
            grid: (0, 0),
            cdef: Vec::new(),
            deblocked: Vec::new(),
        };
        let f = case.frame();
        let (unit_rows, unit_cols) = (f.unit_rows(plane), f.unit_cols(plane));
        let (width, height) = (f.plane_width(plane), f.plane_height(plane));
        case.grid = (unit_rows, unit_cols);
        case.units = (0..unit_rows * unit_cols).map(|_| random_unit(rng, plane, wild)).collect();
        case.cdef = values(rng, width, height, bit_depth);
        case.deblocked = values(rng, width, height, bit_depth);
        case
    }

    /// Texten i 7.17 bokstavligt: ruta för ruta och punkt för punkt, med
    /// stora tal och utan genvägar.
    struct ByTheText<'a> {
        f: &'a LrFrame<'a>,
        upscaled_cdef_frame: &'a [Vec<i64>],
        upscaled_curr_frame: &'a [Vec<i64>],
        lr_frame: Vec<Vec<i64>>,
        stripe_start_y: i64,
        stripe_end_y: i64,
        plane_end_x: i64,
        plane_end_y: i64,
    }

    fn round2(x: i64, n: i64) -> i64 {
        if n == 0 { x } else { (x + (1 << (n - 1))) >> n }
    }

    impl ByTheText<'_> {
        /// 7.17.
        fn loop_restoration(&mut self, plane: usize) {
            let mi_size = MI_SIZE as i64;
            let mut y = 0;
            while y < self.f.frame_height as i64 {
                let mut x = 0;
                while x < self.f.upscaled_width as i64 {
                    if self.f.planes[plane].frame_restoration_type != RESTORE_NONE {
                        let row = y >> MI_SIZE_LOG2;
                        let col = x >> MI_SIZE_LOG2;
                        self.loop_restore_block(plane, row, col);
                    }
                    x += mi_size;
                }
                y += mi_size;
            }
        }

        fn clip1(&self, x: i64) -> i64 {
            x.clamp(0, (1 << self.f.bit_depth) - 1)
        }

        /// 7.17.1.
        fn loop_restore_block(&mut self, plane: usize, row: i64, col: i64) {
            let mi_size = MI_SIZE as i64;
            let luma_y = row * mi_size;
            let stripe_num = (luma_y + 8) / 64;
            let (sub_x, sub_y) = if plane == 0 { (0, 0) } else { (i64::from(self.f.subsampling_x), i64::from(self.f.subsampling_y)) };
            self.stripe_start_y = (-8 + stripe_num * 64) >> sub_y;
            self.stripe_end_y = self.stripe_start_y + (64 >> sub_y) - 1;
            let unit_size = self.f.planes[plane].loop_restoration_size as i64;
            let count_units_in_frame = |unit_size: i64, frame_size: i64| ((frame_size + (unit_size >> 1)) / unit_size).max(1);
            let unit_rows = count_units_in_frame(unit_size, round2(self.f.frame_height as i64, sub_y));
            let unit_cols = count_units_in_frame(unit_size, round2(self.f.upscaled_width as i64, sub_x));
            let unit_row = (unit_rows - 1).min(((row * mi_size + 8) >> sub_y) / unit_size);
            let unit_col = (unit_cols - 1).min(((col * mi_size) >> sub_x) / unit_size);
            self.plane_end_x = round2(self.f.upscaled_width as i64, sub_x) - 1;
            self.plane_end_y = round2(self.f.frame_height as i64, sub_y) - 1;
            let x = (col * mi_size) >> sub_x;
            let y = (row * mi_size) >> sub_y;
            let w = (mi_size >> sub_x).min(self.plane_end_x - x + 1);
            let h = (mi_size >> sub_y).min(self.plane_end_y - y + 1);
            let unit = *self.f.planes[plane].units.at(unit_row as usize, unit_col as usize);
            let r_type = unit.kind;
            if r_type == RESTORE_WIENER {
                self.wiener_filter(&unit, x, y, w, h);
            } else if r_type == RESTORE_SGRPROJ {
                self.self_guided_filter(&unit, x, y, w, h);
            }
        }

        /// 7.17.2.
        fn self_guided_filter(&mut self, unit: &LrUnit, x: i64, y: i64, w: i64, h: i64) {
            let set = usize::from(unit.sgr_set) % 16;
            let flt0 = self.box_filter(x, y, w, h, set, 0);
            let flt1 = self.box_filter(x, y, w, h, set, 1);
            let w0 = i64::from(unit.sgr_xqd[0]);
            let w1 = i64::from(unit.sgr_xqd[1]);
            let w2 = (1 << SGRPROJ_PRJ_BITS) - w0 - w1;
            let r0 = SGR_PARAMS[set][0];
            let r1 = SGR_PARAMS[set][2];
            for i in 0..h {
                for j in 0..w {
                    let u = self.upscaled_cdef_frame[(y + i) as usize][(x + j) as usize] << SGRPROJ_RST_BITS;
                    let mut v = w1 * u;
                    if r0 != 0 {
                        v += w0 * flt0[i as usize][j as usize];
                    } else {
                        v += w0 * u;
                    }
                    if r1 != 0 {
                        v += w2 * flt1[i as usize][j as usize];
                    } else {
                        v += w2 * u;
                    }
                    let s = round2(v, i64::from(SGRPROJ_RST_BITS + SGRPROJ_PRJ_BITS));
                    self.lr_frame[(y + i) as usize][(x + j) as usize] = self.clip1(s);
                }
            }
        }

        /// 7.17.3. A och B har en punkt extra runt om: plats [i + 1][j + 1].
        fn box_filter(&self, x: i64, y: i64, w: i64, h: i64, set: usize, pass: usize) -> Vec<Vec<i64>> {
            let bit_depth = i64::from(self.f.bit_depth);
            let r = i64::from(SGR_PARAMS[set][pass * 2]);
            if r == 0 {
                return Vec::new();
            }
            let eps = i64::from(SGR_PARAMS[set][pass * 2 + 1]);
            let mut a_array = vec![vec![0i64; (w + 2) as usize]; (h + 2) as usize];
            let mut b_array = a_array.clone();
            let n = (2 * r + 1) * (2 * r + 1);
            let n2e = n * n * eps;
            let s = ((1 << SGRPROJ_MTABLE_BITS) + n2e / 2) / n2e;
            for i in -1..h + 1 {
                for j in -1..w + 1 {
                    let mut a = 0;
                    let mut b = 0;
                    for dy in -r..=r {
                        for dx in -r..=r {
                            let c = self.get_source_sample(x + j + dx, y + i + dy);
                            a += c * c;
                            b += c;
                        }
                    }
                    a = round2(a, 2 * (bit_depth - 8));
                    let d = round2(b, bit_depth - 8);
                    let p = (a * n - d * d).max(0);
                    let z = round2(p * s, i64::from(SGRPROJ_MTABLE_BITS));
                    let a2 = if z >= 255 {
                        256
                    } else if z == 0 {
                        1
                    } else {
                        ((z << SGRPROJ_SGR_BITS) + (z / 2)) / (z + 1)
                    };
                    let one_over_n = ((1 << SGRPROJ_RECIP_BITS) + (n / 2)) / n;
                    let b2 = ((1 << SGRPROJ_SGR_BITS) - a2) * b * one_over_n;
                    a_array[(i + 1) as usize][(j + 1) as usize] = a2;
                    b_array[(i + 1) as usize][(j + 1) as usize] = round2(b2, i64::from(SGRPROJ_RECIP_BITS));
                }
            }
            let mut f = vec![vec![0i64; w as usize]; h as usize];
            for i in 0..h {
                let mut shift = 5;
                if pass == 0 && (i & 1) != 0 {
                    shift = 4;
                }
                for j in 0..w {
                    let mut a = 0;
                    let mut b = 0;
                    for dy in -1..=1 {
                        for dx in -1..=1 {
                            let weight = if pass == 0 {
                                if ((i + dy) & 1) != 0 {
                                    if dx == 0 { 6 } else { 5 }
                                } else {
                                    0
                                }
                            } else if dx == 0 || dy == 0 {
                                4
                            } else {
                                3
                            };
                            a += weight * a_array[(i + dy + 1) as usize][(j + dx + 1) as usize];
                            b += weight * b_array[(i + dy + 1) as usize][(j + dx + 1) as usize];
                        }
                    }
                    let v = a * self.upscaled_cdef_frame[(y + i) as usize][(x + j) as usize] + b;
                    f[i as usize][j as usize] = round2(v, i64::from(SGRPROJ_SGR_BITS) + shift - i64::from(SGRPROJ_RST_BITS));
                }
            }
            f
        }

        /// 7.17.4, med 7.11.3.2 för isCompound = 0.
        fn wiener_filter(&mut self, unit: &LrUnit, x: i64, y: i64, w: i64, h: i64) {
            let bit_depth = i64::from(self.f.bit_depth);
            let filter_bits = i64::from(FILTER_BITS);
            let mut inter_round0 = 3;
            let mut inter_round1 = 11;
            if bit_depth == 12 {
                inter_round0 += 2;
                inter_round1 -= 2;
            }
            let vfilter = Self::wiener_coefficient(unit.wiener[0]);
            let hfilter = Self::wiener_coefficient(unit.wiener[1]);
            let offset = 1 << (bit_depth + filter_bits - inter_round0 - 1);
            let limit = (1 << (bit_depth + 1 + filter_bits - inter_round0)) - 1;
            let mut intermediate = vec![vec![0i64; w as usize]; (h + 6) as usize];
            for r in 0..h + 6 {
                for c in 0..w {
                    let mut s = 0;
                    for t in 0..7 {
                        s += hfilter[t as usize] * self.get_source_sample(x + c + t - 3, y + r - 3);
                    }
                    let v = round2(s, inter_round0);
                    intermediate[r as usize][c as usize] = v.clamp(-offset, limit - offset);
                }
            }
            for r in 0..h {
                for c in 0..w {
                    let mut s = 0;
                    for t in 0..7 {
                        s += vfilter[t as usize] * intermediate[(r + t) as usize][c as usize];
                    }
                    let v = round2(s, inter_round1);
                    self.lr_frame[(y + r) as usize][(x + c) as usize] = self.clip1(v);
                }
            }
        }

        /// 7.17.5.
        fn wiener_coefficient(coeff: [i8; 3]) -> [i64; 7] {
            let mut filter = [0i64; 7];
            filter[3] = 128;
            for i in 0..3 {
                let c = i64::from(coeff[i]);
                filter[i] = c;
                filter[6 - i] = c;
                filter[3] -= 2 * c;
            }
            filter
        }

        /// 7.17.6.
        fn get_source_sample(&self, x: i64, y: i64) -> i64 {
            let x = self.plane_end_x.min(x);
            let x = x.max(0);
            let y = self.plane_end_y.min(y);
            let y = y.max(0);
            if y < self.stripe_start_y {
                let y = (self.stripe_start_y - 2).max(y);
                self.upscaled_curr_frame[y as usize][x as usize]
            } else if y > self.stripe_end_y {
                let y = (self.stripe_end_y + 2).min(y);
                self.upscaled_curr_frame[y as usize][x as usize]
            } else {
                self.upscaled_cdef_frame[y as usize][x as usize]
            }
        }
    }

    fn assert_same(got: &[Vec<i64>], want: &[Vec<i64>], case: &Case, what: &str) {
        for (y, (got, want)) in got.iter().zip(want).enumerate() {
            for (x, (got, want)) in got.iter().zip(want).enumerate() {
                assert!(
                    got == want,
                    "{what}: ({x}, {y}) är {got} men ska vara {want}; plan {} av {}x{}, subsampling {:?}, {} bitar, enhet {}",
                    case.plane, case.upscaled_width, case.frame_height, case.subsampling, case.bit_depth, case.unit_size
                );
            }
        }
        assert_eq!(got.len(), want.len());
    }

    #[test]
    fn tabellerna_ar_som_koden_raknar_med() {
        for set in &SGR_PARAMS {
            assert!(set[0] == 0 || (set[0] == 2 && set[1] > 0));
            assert!(set[2] == 0 || (set[2] == 1 && set[3] > 0));
        }
        assert_eq!(wiener_coefficients([3, -7, 15]), [3, -7, 15, 106, 15, -7, 3]);
    }

    /// a2 i 7.17.3 med textens heltal, för varje z.
    #[test]
    fn a2_ar_textens_for_varje_z() {
        for z in 0..=1000u32 {
            let want = if z >= 255 {
                256
            } else if z == 0 {
                1
            } else {
                ((z << SGRPROJ_SGR_BITS) + z / 2) / (z + 1)
            };
            assert_eq!(sgr_a2(z), want, "z = {z}");
        }
        assert_eq!((sgr_a2(1), sgr_a2(2), sgr_a2(254), sgr_a2(u32::MAX)), (128, 171, 255, 256));
    }

    #[test]
    fn enheterna_raknas_som_i_texten() {
        assert_eq!(count_units_in_frame(64, 1), 1);
        assert_eq!(count_units_in_frame(64, 95), 1);
        assert_eq!(count_units_in_frame(64, 96), 2);
        assert_eq!(count_units_in_frame(256, 1080), 4);
        assert_eq!(count_units_in_frame(0, 1080), 1);
    }

    #[test]
    fn samma_som_texten_for_slumpade_bilder() {
        let mut rng = Rng(0x5eed);
        for _ in 0..260 {
            let case = random_case(&mut rng);
            let want = case.by_the_text();
            assert_same(&case.run_whole::<u16>(), &want, &case, "u16");
            if case.bit_depth == 8 {
                assert_same(&case.run_whole::<u8>(), &want, &case, "u8");
            }
        }
    }

    #[test]
    fn rader_i_godtyckliga_bitar_ger_samma() {
        let mut rng = Rng(0xb17);
        for _ in 0..120 {
            let case = random_case(&mut rng);
            let height = case.size().1;
            let mut pieces = Vec::new();
            let mut y = 0;
            while y < height {
                let longest = if rng.below(3) == 0 { 70 } else { 9 };
                let end = (y + 1 + rng.below(longest)).min(height);
                pieces.push((y, end));
                y = end;
            }
            for i in (1..pieces.len()).rev() {
                pieces.swap(i, rng.below(i + 1));
            }
            assert_same(&case.run::<u16>(&pieces), &case.run_whole::<u16>(), &case, "bitar");
        }
    }

    fn flat_case(kind: u8, bit_depth: u8, value: u16, rng: &mut Rng) -> Case {
        let (upscaled_width, frame_height, plane) = (150, 90, rng.below(3));
        let mut case = Case {
            frame_height,
            upscaled_width,
            subsampling: [(0, 0), (1, 1), (1, 0)][rng.below(3)],
            bit_depth,
            plane,
            frame_restoration_type: RESTORE_SWITCHABLE,
            unit_size: 64,
            units: Vec::new(),
            grid: (0, 0),
            cdef: Vec::new(),
            deblocked: Vec::new(),
        };
        let f = case.frame();
        let grid = (f.unit_rows(plane), f.unit_cols(plane));
        let (width, height) = (f.plane_width(plane), f.plane_height(plane));
        case.grid = grid;
        case.units = (0..grid.0 * grid.1).map(|_| LrUnit { kind, ..random_unit(rng, plane, false) }).collect();
        case.cdef = vec![value; width * height];
        case.deblocked = vec![value; width * height];
        case
    }

    #[test]
    fn platt_bild_ar_oforandrad_av_wiener() {
        let mut rng = Rng(11);
        for (bit_depth, max) in [(8u8, 255u16), (10, 1023), (12, 4095)] {
            for value in [0, 1, max / 2, max - 1, max] {
                let mut case = flat_case(RESTORE_WIENER, bit_depth, value, &mut rng);
                assert!(case.run_whole::<u16>().iter().flatten().all(|&v| v == i64::from(value)));
                // Också med koefficienter som strömmen inte kan ge.
                for unit in &mut case.units {
                    *unit = LrUnit { kind: RESTORE_WIENER, ..random_unit(&mut rng, 0, true) };
                }
                assert!(case.run_whole::<u16>().iter().flatten().all(|&v| v == i64::from(value)));
            }
        }
    }

    /// Med 8 bitar är en platt bild precis oförändrad. Med 10 och 12 bitar
    /// ger texten en liten avvikelse för ljusa bilder, eftersom n * oneOverN
    /// inte är precis 4096: där prövas bara att felet är litet och att det
    /// är textens.
    #[test]
    fn platt_bild_ar_oforandrad_av_det_sjalvstyrda_filtret() {
        let mut rng = Rng(12);
        for round in 0..40 {
            for value in [0, 1, 100, 128, 254, 255] {
                let case = flat_case(RESTORE_SGRPROJ, 8, value, &mut rng);
                assert!(case.run_whole::<u8>().iter().flatten().all(|&v| v == i64::from(value)), "varv {round}");
            }
        }
        for (bit_depth, max, slack) in [(10u8, 1023u16, 2), (12, 4095, 8)] {
            for value in [0, 1, max / 2, max] {
                let case = flat_case(RESTORE_SGRPROJ, bit_depth, value, &mut rng);
                let got = case.run_whole::<u16>();
                assert!(got.iter().flatten().all(|&v| (v - i64::from(value)).abs() <= slack));
                assert_same(&got, &case.by_the_text(), &case, "platt");
            }
        }
    }

    #[test]
    fn restore_none_kopierar() {
        let mut rng = Rng(13);
        for round in 0..30 {
            let mut case = random_case(&mut rng);
            match round % 3 {
                0 => case.frame_restoration_type = RESTORE_NONE,
                1 => case.units.iter_mut().for_each(|unit| unit.kind = RESTORE_NONE),
                // Ett rutnät som inte räcker till: planet kopieras.
                _ => case.grid = (case.grid.0 - 1, case.grid.1),
            }
            let (width, height) = case.size();
            let want: Vec<Vec<i64>> =
                (0..height).map(|y| case.cdef[y * width..][..width].iter().map(|&v| i64::from(v)).collect()).collect();
            assert_same(&case.run_whole::<u16>(), &want, &case, "kopia");
        }
    }

    /// En bildpunkt som säger ifrån om den läses fast den inte får.
    #[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
    struct Guarded(u16);

    const FORBIDDEN: u16 = 0x8000;

    impl Pixel for Guarded {
        const BYTES: usize = 2;

        fn from_i32(value: i32) -> Self {
            Self(value as u16)
        }

        fn to_i32(self) -> i32 {
            assert!(self.0 & FORBIDDEN == 0, "läste en rad som inte skulle läsas");
            i32::from(self.0)
        }
    }

    /// Raderna som får läsas enligt beskrivningen vid `restore_rows`.
    fn rows_read(f: &LrFrame, plane: usize, y0: usize, y1: usize) -> (Vec<bool>, Vec<bool>) {
        let height = f.plane_height(plane);
        let (mut cdef, mut deblocked) = (vec![false; height], vec![false; height]);
        let mut y = y0;
        while y < y1.min(height) {
            let stripe = f.stripe(plane, y);
            assert!(stripe.contains(&y));
            let (from, to) = (y, y1.min(stripe.end));
            for row in from.saturating_sub(3).max(stripe.start)..(to + 3).min(stripe.end) {
                cdef[row] = true;
            }
            if stripe.start > 0 && from < stripe.start + 3 {
                for row in from.saturating_sub(3).max(stripe.start - 2)..stripe.start {
                    deblocked[row] = true;
                }
            }
            if stripe.end < height && to + 3 > stripe.end {
                for row in stripe.end..(to + 3).min(stripe.end + 2).min(height) {
                    deblocked[row] = true;
                }
            }
            y = to;
        }
        (cdef, deblocked)
    }

    #[test]
    fn laser_bara_raderna_som_beskrivningen_sager() {
        let mut rng = Rng(0xfade);
        for _ in 0..150 {
            let mut case = random_case(&mut rng);
            case.bit_depth = 12;
            for v in case.cdef.iter_mut().chain(case.deblocked.iter_mut()) {
                *v &= 0xfff;
            }
            let (width, height) = case.size();
            let y0 = rng.below(height);
            let longest = if rng.below(2) == 0 { 6 } else { 90 };
            let y1 = (y0 + 1 + rng.below(longest)).min(height);
            let f = case.frame();
            let (cdef_rows, deblocked_rows) = rows_read(&f, case.plane, y0, y1);
            let guard = |values: &[u16], allowed: &[bool]| {
                let mut guarded = values.to_vec();
                for (y, row) in guarded.chunks_mut(width).enumerate() {
                    if !allowed[y] {
                        row.iter_mut().for_each(|v| *v |= FORBIDDEN);
                    }
                }
                Picture::<Guarded>::from_values(width, height, &guarded)
            };
            let (cdef, deblocked) = (guard(&case.cdef, &cdef_rows), guard(&case.deblocked, &deblocked_rows));
            let mut out = Picture::<Guarded>::new(width, height);
            restore_rows(&f, case.plane, cdef.view(), Deblocked::whole(deblocked.view()), &mut out.view_mut(), y0, y1, &mut LrScratch::new());
            let want = case.run_whole::<u16>();
            for y in y0..y1 {
                for x in 0..width {
                    assert_eq!(i64::from(out.data[y * (width + 3) + x].0), want[y][x]);
                }
            }
        }
    }

    /// Facit från dav1d. Två små nyckelbilder kodades med aomenc och
    /// avkodades i tre steg: bara kantfiltret (`deblocked`), utan loop
    /// restoration (`cdef`) och allt (`want`). Enhetens värden står inne i
    /// strömmen och är framletade: de enda som ger dav1d:s bild. Här finns
    /// bara raderna runt randgränsen vid rad 56, i hexadecimala tal, och allt
    /// annat är förbjudet att läsa.
    struct FromDav1d {
        size: (usize, usize),
        unit: LrUnit,
        /// Raderna i `cdef` som finns med.
        cdef_rows: std::ops::Range<usize>,
        cdef: &'static str,
        /// Raderna 54..58.
        deblocked: &'static str,
        /// Raderna 48..64.
        want: &'static str,
    }

    const WIENER_FROM_DAV1D: FromDav1d = FromDav1d {
        size: (16, 64),
        unit: LrUnit { kind: RESTORE_WIENER, wiener: [[0, -1, 2], [0, -6, 9]], sgr_set: 0, sgr_xqd: [0, 0] },
        cdef_rows: 45..64,
        cdef: "\
            7a897b370d24051a6f8c2a08272f11061c204c672c531c44616b200d21201818191828385381416e2b1408101307187c\
            7a1a7177859e2e4121180f1215121d9a1a1b1d20258227801f1b666768141a2f1a1b6d207323211e1e1c656769196c24\
            1a1b1d1d201d206e1e1b1b1a681a6a6f6a6a6b1d1e1e6d1b1d1d1b1a1b1b6a1d1a1a1b1c1c6c1c6c1c6c1b1a1b6a6a1d\
            6a1a1b1c1c1c1c1c1c6b1b1a1b1b1c1c1a1a6a6a6a6a6ababa6a1b1b1b1b691c6a1a6a1a1a6a6ababa691b1b1b1b691b\
            1a1a1a1a1a1a6a6a6a69691a6a1a691a6a1a1a1a1a1a1a1a6a1a1a1a1a1a691a1a1a1a1a1a6a6a1a1a1a691a1a1a6a1a\
            6a1a1a6a1a6a6a1a691a691a1a696a1a1a1a1a1a1a1a1a1a1a1b1a1a1b691a1a1a6a6a6a1a1a1a1a6a1a1a1a1a1a1a6a\
            1a1a1a1a1a1a6a6a1a1a6a1a1a1a6a1a",
        deblocked: "\
            6a1a1a1b1c1c1b1c1c6c1b1c1c1c1c1d1a1a6a6a6a6a6ababa6a1a1a1a1a6a1b6a1a6a1a1a6a6ababa6a1a1a1a1a6a1b\
            1a1a1a1a1a1a6a6a6a6a6a1a6a1a6a1a",
        want: "\
            721e6878899b343d23160f13150c1f971b1b1f1d2e7a34752218646e6515172f1520632a6a291d201b1e636e6520642a\
            1b1c1f1e211926682317182060216571686c671f16256823191e1a19182267241c1b1c182163285e266421131c6b6b1e\
            661b171d1d1e1c1b236820161b1c1d1c191c686d69666bbbbf6a1917172064216221631d196471bdc06a1a1718216621\
            1c1a1a19161c676e6b6c62215e256220661c16191a1a18206420181a171f65201c1a1a171c6c6b1b141f651f12206720\
            66181b61216868215c25621c186b6b1b1b1b1b1c1a1b1a191c1b1a16206520181b6770661c161620651f161a1a171c67\
            1a1b1b1b161c6b6b191c6620131f6621",
    };

    const SGR_FROM_DAV1D: FromDav1d = FromDav1d {
        size: (24, 72),
        unit: LrUnit { kind: RESTORE_SGRPROJ, wiener: [[0; 3]; 2], sgr_set: 9, sgr_xqd: [-58, 29] },
        cdef_rows: 45..67,
        cdef: "\
            4e514f5e82919aa6cbd8cdb0502e2d2f5a63636b797868614f504f6083919aa6cbd9cdb0502e2d2f5c6466748a887162\
            4e504f6184929aa6cbd9ceb0502e2c2f5d646679949377624d4f4f6185929aa7ccd9cfb04f2d2c2f5b64677997977f73\
            4d4f4f60859299a7ccdad0b04f2d2b30596467789c9f8d884c4f4f60859299a7ccdad0b04f2d2b3057646677a1aa9f9f\
            4c4f4f60859299a7ccdad1b04f2d2b3056656777a4b1abae4c4f4f60859299a7ccdad1b04f2d2b305667697aa4b1acae\
            4c4f4f60859299a7ccdad1b04f2d2b30576a6d7da1b1acae4c4f4f60859299a7ccdad1b04f2d2b30586b6e7e9fb1acad\
            4c4f4f60859299a7ccdad1b04f2d2b30576a6d7e9fb1adad4c4f4f60859299a7ccdad1b04f2d2b3057676b7ea1b1adad\
            4c4f4f60859299a7ccdad1b04f2d2b305766697ea3b0adad4c4f4f60859299a7ccdad1b04f2d2b305765697ea3b0adad\
            4c4f4f60859299a7ccdad1b04f2d2b305765697ea3b0adad4c4f4f60859299a7ccdad1b04f2d2b305765697ea3b0adad\
            4c4f4f60859299a7ccdad1b04f2d2a305765697ea3b0adad4c4f4f60859299a7ccdad1b04f2d2a2f58666a7ea2b0adae\
            4c4e4e5f849198a6cbd9d0af4e2c2a2f58666a7ea2afadae4b4e4e5f849198a6cbd9d0af4e2c292f58676a7da1afadaf\
            4b4d4d5e849197a5cbd8cfae4d2b292e59676b7da1aeadaf4b4e4e5f849198a6cbd9d0af4e2c2a2f59686b7da0aeadaf",
        deblocked: "\
            4c4f4f60859299a7ccdad1b04f2d2a30586b6f7e9eb1acad4c4f4f60859299a7ccdad1b04f2d2a30576a6e7e9eb1adad\
            4c4f4f60859299a7ccdad1b04f2d2a3057676b7ea1b1adad4c4f4f60859299a7ccdad1b04f2d2a305765697ea3b1adad",
        want: "\
            4d4e4f6086929aa6cdd8d0b14e2d2c2e5c64667997977f734d4e4f5f869299a6cdd9d1b14e2d2c2f5a6467789c9f8e88\
            4d4e4f5f869299a6cdd9d1b04e2d2c2f58646676a1aaa0a04d4e4f5f869299a6cdd9d1b04e2d2c2f57656776a5b0acae\
            4d4e4f5f869299a6cdd9d1b04e2d2c2f57676979a5b0adae4d4e4f5f869299a6cdd9d1b04e2d2c2f586a6d7ca2b0adae\
            4d4e4f5f869299a6cdd9d1b04e2d2c2f596b6e7da0b0adae4d4e4f5f869299a6cdd9d1b04e2d2c2f586a6d7da0b0aead\
            4d4e4f5f869299a6cdd9d1b04e2d2c2f58676b7da2b0aead4d4e4f5f869299a6cdd9d1b04e2d2c2f5866697ea4b0aead\
            4d4e4f5f869299a6cdd9d1b04e2d2c2f5865697ea4afaead4d4e4f5f869299a6cdd9d1b04e2d2c2f5865697ea4afadad\
            4d4e4f5f869299a6cdd9d1b04e2d2c2f5865697ea4afadad4c4e4f5f869299a6cdd9d1b04e2d2b2e5865697ea4afaeae\
            4c4e4f5f869299a6cdd9d1b04e2d2b2e59666a7ea3afaeae4c4d4e5e859198a5ccd8d0af4d2c2b2e59666a7ea3afaeae",
    };

    #[test]
    fn samma_som_dav1d_runt_en_randgrans() {
        let hex = |text: &str| -> Vec<u16> {
            text.as_bytes().chunks(2).map(|pair| u16::from_str_radix(std::str::from_utf8(pair).unwrap(), 16).unwrap()).collect()
        };
        for known in [&WIENER_FROM_DAV1D, &SGR_FROM_DAV1D] {
            let (width, height) = known.size;
            // Rader som inte finns med får inte läsas.
            let picture = |rows: std::ops::Range<usize>, text: &str| {
                let mut values = vec![FORBIDDEN; width * height];
                let given = hex(text);
                assert_eq!(given.len(), rows.len() * width);
                values[rows.start * width..rows.end * width].copy_from_slice(&given);
                Picture::<Guarded>::from_values(width, height, &values)
            };
            let (cdef, deblocked) = (picture(known.cdef_rows.clone(), known.cdef), picture(54..58, known.deblocked));
            let units = [known.unit];
            let mut planes = [LrPlane::none(); 3];
            planes[0] = LrPlane {
                frame_restoration_type: RESTORE_SWITCHABLE,
                loop_restoration_size: 256,
                units: GridRef::from_slice(&units, 1, 1, 1),
            };
            let f = LrFrame { frame_height: height, upscaled_width: width, subsampling_x: 1, subsampling_y: 1, bit_depth: 8, planes };
            assert_eq!((f.stripe(0, 55), f.stripe(0, 56)), (0..56, 56..height));
            let mut out = Picture::<Guarded>::new(width, height);
            let mut scratch = LrScratch::new();
            // Rand för rand, som en avkodare gör det.
            restore_rows(&f, 0, cdef.view(), Deblocked::whole(deblocked.view()), &mut out.view_mut(), 48, 56, &mut scratch);
            restore_rows(&f, 0, cdef.view(), Deblocked::whole(deblocked.view()), &mut out.view_mut(), 56, 64, &mut scratch);
            let want = hex(known.want);
            for y in 48..64 {
                let got: Vec<u16> = (0..width).map(|x| out.data[y * (width + 3) + x].0).collect();
                assert_eq!(got, want[(y - 48) * width..][..width], "{:?}, rad {y}", known.unit);
            }
        }
    }

    /// Som i avkodaren: på plats, rand för rand, med bara raderna runt
    /// gränserna kvar av bilden före CDEF.
    #[test]
    fn pa_plats_ger_samma_som_texten() {
        fn compare<P: Pixel>(case: &Case) {
            let (width, height) = case.size();
            let f = case.frame();
            let mut picture = Picture::<P>::from_values(width, height, &case.cdef);
            let deblocked = Picture::<P>::from_values(width, height, &case.deblocked);
            let mut edges = Picture::<P>::new(width, EDGES * EDGE_ROWS);
            let sub_y = f.subsampling(case.plane).1;
            let mut scratch = LrScratch::new();
            let (mut y, mut number) = (0, 0);
            while y < height {
                let end = f.stripe(case.plane, y).end;
                number += 1;
                for i in (0..EDGE_ROWS).filter(|i| (2..height + 2).contains(&(end + i))) {
                    let from = deblocked.view().row(end + i - 2).to_vec();
                    edges.view_mut().row_mut(0, edge_slot(number) + i, width).copy_from_slice(&from);
                }
                let mut dst = picture.view_mut();
                restore_rows(&f, case.plane, dst.as_ref(), Deblocked::edges(edges.view(), sub_y), &mut dst, y, end, &mut scratch);
                y = end;
            }
            assert!(picture.rows() == case.by_the_text(), "{width}x{height}, plan {}", case.plane);
        }
        let mut rng = Rng(0xbeef);
        let mut count = 0;
        while count < 300 {
            let case = random_case(&mut rng);
            // Enheter som en ström kan ha: gränserna mellan dem går mellan ränder.
            if case.unit_size % (64 >> case.frame().subsampling(case.plane).1) != 0 {
                continue;
            }
            count += 1;
            if case.bit_depth == 8 { compare::<u8>(&case) } else { compare::<u16>(&case) }
        }
    }

    #[test]
    fn randen_ar_den_i_texten() {
        let frame = |frame_height, subsampling_y| LrFrame {
            frame_height,
            upscaled_width: 16,
            subsampling_x: 1,
            subsampling_y,
            bit_depth: 8,
            planes: [LrPlane::none(); 3],
        };
        let f = frame(200, 1);
        assert_eq!((f.stripe(0, 0), f.stripe(0, 55), f.stripe(0, 56), f.stripe(0, 199)), (0..56, 0..56, 56..120, 184..200));
        assert_eq!((f.stripe(1, 0), f.stripe(1, 27), f.stripe(1, 28), f.stripe(1, 99)), (0..28, 0..28, 28..60, 92..100));
        assert_eq!(frame(57, 0).stripe(2, 56), 56..57);
        assert!(f.stripe(0, usize::MAX).is_empty());
    }

    #[test]
    fn konstiga_varden_kraschar_inte() {
        let mut rng = Rng(99);
        let units = vec![random_unit(&mut rng, 0, true); 12];
        let data = vec![513u16; 40 * 40];
        let mut out = vec![0u16; 40 * 40];
        let mut scratch = LrScratch::default();
        for round in 0..3000 {
            let size = [0, 1, 2, 7, 64, usize::MAX / 2, usize::MAX][rng.below(7)];
            let (rows, cols) = (rng.below(4), rng.below(4));
            let plane = LrPlane {
                frame_restoration_type: rng.below(5) as u8,
                loop_restoration_size: size,
                units: GridRef::from_slice(&units, 3, rows, cols),
            };
            let f = LrFrame {
                frame_height: [0, 1, 5, 39, 40, 41, 1 << 40, usize::MAX][rng.below(8)],
                upscaled_width: [0, 1, 5, 39, 40, 41, 1 << 40, usize::MAX][rng.below(8)],
                subsampling_x: rng.below(4) as u8,
                subsampling_y: rng.below(4) as u8,
                bit_depth: [0, 8, 9, 10, 11, 12, 16, 255][rng.below(8)],
                planes: [plane; 3],
            };
            let (width, height) = ([0, 1, 13, 40][rng.below(4)], [0, 1, 13, 40][rng.below(4)]);
            let view = |w: usize, h: usize| PlaneRef::from_slice(&data, 40, w, h);
            let (cdef, deblocked) = if round % 2 == 0 {
                (view(width, height), view(width, height))
            } else {
                (view(rng.below(41), rng.below(41)), view(rng.below(41), rng.below(41)))
            };
            let mut dst = PlaneMut::from_slice(&mut out, 40, width, height);
            let y0 = rng.below(45);
            let y1 = [y0 + rng.below(45), usize::MAX, 0][rng.below(3)];
            restore_rows(&f, rng.below(5), cdef, Deblocked::whole(deblocked), &mut dst, y0, y1, &mut scratch);
            let _ = (f.stripe(1, y1), f.unit_rows(7), f.unit_cols(2));
        }
    }

    /// Fyller med slump mellan gränserna, eller bara med gränserna själva.
    fn fill<T>(rng: &mut Rng, out: &mut [T], low: i32, high: i32, from: impl Fn(i32) -> T) {
        let kind = rng.below(6);
        for o in out.iter_mut() {
            *o = from(match kind {
                0 => low,
                1 => high,
                2 => [low, high][rng.below(2)],
                _ => rng.between(low, high),
            });
        }
    }

    /// Filtertal som strömmen kan ge, och ibland vilka som helst som ryms i
    /// dess fält.
    fn random_filter(rng: &mut Rng) -> [i32; 7] {
        let coeff: [i8; 3] = match rng.below(6) {
            0 => [-128; 3],
            1 => [127; 3],
            2 => std::array::from_fn(|_| rng.between(-128, 127) as i8),
            _ => std::array::from_fn(|j| rng.between(i32::from(WIENER_TAPS_MIN[j]), i32::from(WIENER_TAPS_MAX[j])) as i8),
        };
        wiener_coefficients(coeff)
    }

    /// round0, round1 och gränserna efter det vågräta steget, som
    /// `wiener_rect` räknar dem.
    fn wiener_rounding(bit_depth: u32) -> (u32, u32, (i32, i32)) {
        let (round0, round1) = if bit_depth == 12 { (5, 9) } else { (3, 11) };
        let offset = 1 << (bit_depth + FILTER_BITS as u32 - round0 - 1);
        let limit = (1 << (bit_depth + 1 + FILTER_BITS as u32 - round0)) - 1;
        (round0, round1, (-offset, limit - offset))
    }

    /// Bredderna 0..200 en gång var, sedan slumpade.
    fn width(rng: &mut Rng, round: usize) -> usize {
        if round < 200 { round } else { rng.below(CHUNK + 1) }
    }

    /// Det vågräta steget i `kernel` mot det enkla: alla bredder, alla
    /// bitdjup, de största och minsta värdena och filtertalen, och längder
    /// som inte stämmer.
    fn check_wiener_h(kernel: impl Fn(&[u16], &[i32; 7], u32, (i32, i32), &mut [i16])) {
        let mut rng = Rng(0x51de);
        for round in 0..3000 {
            let bit_depth = [8, 10, 12][rng.below(3)];
            let (round0, _, range) = wiener_rounding(bit_depth);
            let w = width(&mut rng, round);
            let len = match rng.below(8) {
                0 => rng.below(w + 7),
                1 => w + 6 + rng.below(9),
                _ => w + 6,
            };
            let mut src = vec![0u16; len];
            fill(&mut rng, &mut src, 0, (1 << bit_depth) - 1, |v| v as u16);
            let filter = random_filter(&mut rng);
            let (mut want, mut got) = (vec![i16::MIN; w], vec![i16::MIN; w]);
            wiener_h_plain(&src, &filter, round0, range, &mut want);
            kernel(&src, &filter, round0, range, &mut got);
            assert_eq!(got, want, "{bit_depth} bitar, bredd {w}, {len} i källan, filter {filter:?}");
        }
    }

    /// Det lodräta steget i `kernel` mot det enkla. Det vågräta steget ger
    /// bara värden inom sina gränser, men här prövas alla som ryms.
    fn check_wiener_v<P: Pixel>(kernel: impl Fn([&[i16]; 7], &[i32; 7], u32, i32, &mut [P])) {
        let mut rng = Rng(0x7e47);
        for round in 0..3000 {
            let bit_depth = [8, 10, 12][rng.below(3)];
            let (_, round1, range) = wiener_rounding(bit_depth);
            let w = width(&mut rng, round);
            let (low, high) = if rng.below(2) == 0 { range } else { (i32::from(i16::MIN), i32::from(i16::MAX)) };
            let rows: [Vec<i16>; 7] = std::array::from_fn(|_| {
                let mut row = vec![0i16; w + rng.below(3)];
                fill(&mut rng, &mut row, low, high, |v| v as i16);
                row
            });
            let rows: [&[i16]; 7] = std::array::from_fn(|t| &rows[t][..]);
            let filter = random_filter(&mut rng);
            let pixel_max = (1 << bit_depth) - 1;
            let (mut want, mut got) = (vec![P::default(); w], vec![P::default(); w]);
            wiener_v_plain(rows, &filter, round1, pixel_max, &mut want);
            kernel(rows, &filter, round1, pixel_max, &mut got);
            assert_eq!(got, want, "{bit_depth} bitar, bredd {w}, filter {filter:?}");
        }
    }

    /// 7.17.3 för A och B med textens ord, i 64 bitar.
    fn ab_by_the_text(sq: &[u32], sum: &[u32], pass: &BoxPass, bit_depth: u32) -> (Vec<u32>, Vec<u32>) {
        let (mut a_out, mut b_out) = (Vec::new(), Vec::new());
        for (&sq, &sum) in sq.iter().zip(sum) {
            let (a, b) = (i64::from(sq), i64::from(sum));
            let a = round2(a, 2 * (i64::from(bit_depth) - 8));
            let d = round2(b, i64::from(bit_depth) - 8);
            let p = (a * i64::from(pass.n) - d * d).max(0);
            let z = round2(p * i64::from(pass.s), i64::from(SGRPROJ_MTABLE_BITS));
            let a2 = if z >= 255 {
                256
            } else if z == 0 {
                1
            } else {
                ((z << SGRPROJ_SGR_BITS) + z / 2) / (z + 1)
            };
            let b2 = ((1 << SGRPROJ_SGR_BITS) - a2) * b * i64::from(pass.one_over_n);
            a_out.push(a2 as u32);
            b_out.push(round2(b2, i64::from(SGRPROJ_RECIP_BITS)) as u32);
        }
        (a_out, b_out)
    }

    /// En rad bildpunkter med tre extra på var sida, som `Source::load` ger
    /// den: platt, brusig av olika styrka, eller bara svart och vitt.
    fn padded_row(rng: &mut Rng, w: usize, bit_depth: u32) -> Vec<u16> {
        let max = (1i32 << bit_depth) - 1;
        let noise = [0, 1, 3, 12, 60, max][rng.below(6)];
        let base = [0, max, rng.between(0, max)][rng.below(3)];
        let extremes = rng.below(5) == 0;
        (0..w + 2 * PAD)
            .map(|_| if extremes { [0, max][rng.below(2)] } else { (base + rng.between(-noise, noise)).clamp(0, max) } as u16)
            .collect()
    }

    /// Kärnorna i det självstyrda filtret, steg för steg på slumpade rader,
    /// med `sgr_ab` mot textens ord. `other` får varje stegs indata och den
    /// enkla kodens svar, och kan pröva ett annat bygge av samma steg.
    fn check_sgr_steps(mut other: impl FnMut(&SgrStep)) {
        let mut rng = Rng(0xab);
        for round in 0..1500 {
            let bit_depth = [8, 10, 12][rng.below(3)];
            let w = if round < 140 { round.min(CHUNK) } else { 1 + rng.below(CHUNK) };
            let n = w + 2;
            let set = rng.below(SGR_PARAMS.len());
            // Fem rader ur bilden, och summorna längs dem i en ring.
            let rows: [Vec<u16>; 5] = std::array::from_fn(|_| padded_row(&mut rng, w, bit_depth));
            let (mut sum5, mut sq5, mut sum3, mut sq3) = (vec![0; 5 * SUMS], vec![0; 5 * SUMS], vec![0; 5 * SUMS], vec![0; 5 * SUMS]);
            for (m, row) in rows.iter().enumerate() {
                let at = m * SUMS;
                box_h5_plain(row, &mut sum5[at..][..n], &mut sq5[at..][..n]);
                other(&SgrStep::BoxH5(row, &sum5[at..][..n], &sq5[at..][..n]));
                box_h3_plain(&row[1..], &mut sum3[at..][..n], &mut sq3[at..][..n]);
                other(&SgrStep::BoxH3(&row[1..], &sum3[at..][..n], &sq3[at..][..n]));
            }
            let first = rng.below(5);
            let (mut box_sum, mut box_sq, mut a, mut b) = (vec![0; n], vec![0; n], vec![0; n], vec![0; n]);
            let px: Vec<u16> = rows[2][PAD..][..w].to_vec();
            let mut flt = [vec![0i32; w], vec![0i32; w]];
            for (pass_index, pass) in [BoxPass::new(set, 0), BoxPass::new(set, 1)].into_iter().enumerate() {
                let Some(pass) = pass else { continue };
                if pass_index == 0 {
                    add5_plain(&sum5, first, &mut box_sum);
                    add5_plain(&sq5, first, &mut box_sq);
                    other(&SgrStep::Add5(&sq5, first, &box_sq));
                } else {
                    add3_plain(&sum3, first, &mut box_sum);
                    add3_plain(&sq3, first, &mut box_sq);
                    other(&SgrStep::Add3(&sq3, first, &box_sq));
                }
                if rng.below(40) == 0 {
                    // Summor som ingen bild ger: z långt över 255.
                    box_sum.iter_mut().for_each(|v| *v = rng.below(3) as u32);
                }
                sgr_ab_plain(&box_sq, &box_sum, &pass, bit_depth, &mut a, &mut b);
                let (want_a, want_b) = ab_by_the_text(&box_sq, &box_sum, &pass, bit_depth);
                assert_eq!((&a, &b), (&want_a, &want_b), "set {set}, pass {pass_index}, {bit_depth} bitar, bredd {w}");
                other(&SgrStep::Ab(&box_sq, &box_sum, &pass, bit_depth, &a, &b));

                let (mut a565, mut b565) = (vec![0; w], vec![0; w]);
                weigh_565_plain(&a, &mut a565);
                weigh_565_plain(&b, &mut b565);
                other(&SgrStep::Weigh565(&b, &b565));
                let (mut a343, mut a444, mut b343, mut b444) = (vec![0; w], vec![0; w], vec![0; w], vec![0; w]);
                weigh_343_444_plain(&a, &mut a343, &mut a444);
                weigh_343_444_plain(&b, &mut b343, &mut b444);
                other(&SgrStep::Weigh343(&b, &b343, &b444));

                let out = &mut flt[pass_index];
                match rng.below(3) {
                    0 => {
                        sgr_flt_plain([&a565[..]], [&b565[..]], &px, 4, out);
                        other(&SgrStep::Flt(&[&a565], &[&b565], &px, 4, out));
                    }
                    1 => {
                        sgr_flt_plain([&a565[..], &a565], [&b565[..], &b565], &px, 5, out);
                        other(&SgrStep::Flt(&[&a565, &a565], &[&b565, &b565], &px, 5, out));
                    }
                    _ => {
                        sgr_flt_plain([&a343[..], &a444, &a343], [&b343[..], &b444, &b343], &px, 5, out);
                        other(&SgrStep::Flt(&[&a343, &a444, &a343], &[&b343, &b444, &b343], &px, 5, out));
                    }
                }
            }
            // Vikter som strömmen kan ge, och ibland vilka som helst.
            let xqd: [i32; 2] = if rng.below(4) == 0 {
                [rng.between(-128, 127), rng.between(-128, 127)]
            } else {
                std::array::from_fn(|i| rng.between(i32::from(SGRPROJ_XQD_MIN[i]), i32::from(SGRPROJ_XQD_MAX[i])))
            };
            let weights = [xqd[0], xqd[1], (1 << SGRPROJ_PRJ_BITS) - xqd[0] - xqd[1]];
            let pixel_max = (1 << bit_depth) - 1;
            for which in [(true, true), (true, false), (false, true), (false, false)] {
                let chosen = (which.0.then_some(&flt[0][..]), which.1.then_some(&flt[1][..]));
                let mut out = vec![0u16; w];
                sgr_mix_plain(&px, chosen, weights, pixel_max, &mut out);
                other(&SgrStep::Mix(&px, chosen, weights, pixel_max, &out));
            }
        }
    }

    /// Ett steg i `check_sgr_steps`: indata och den enkla kodens svar. Bara
    /// x86-64 har ett andra bygge att jämföra med.
    #[cfg_attr(not(target_arch = "x86_64"), allow(dead_code))]
    enum SgrStep<'a> {
        BoxH5(&'a [u16], &'a [u32], &'a [u32]),
        BoxH3(&'a [u16], &'a [u32], &'a [u32]),
        Add5(&'a [u32], usize, &'a [u32]),
        Add3(&'a [u32], usize, &'a [u32]),
        Ab(&'a [u32], &'a [u32], &'a BoxPass, u32, &'a [u32], &'a [u32]),
        Weigh565(&'a [u32], &'a [u32]),
        Weigh343(&'a [u32], &'a [u32], &'a [u32]),
        Flt(&'a [&'a [u32]], &'a [&'a [u32]], &'a [u16], i32, &'a [i32]),
        Mix(&'a [u16], (Option<&'a [i32]>, Option<&'a [i32]>), [i32; 3], i32, &'a [u16]),
    }

    #[test]
    fn sgr_ab_ar_textens() {
        check_sgr_steps(|_| ());
    }

    /// Den enkla koden byggd med AVX2 ger samma tal som utan, steg för steg.
    #[cfg(target_arch = "x86_64")]
    #[test]
    fn byggd_med_avx2_ger_samma_som_den_enkla() {
        if !is_x86_feature_detected!("avx2") {
            return;
        }
        let byte = |px: &[u16]| -> Vec<u8> { px.iter().map(|&v| v as u8).collect() };
        // SAFETY: AVX2 finns, det är just prövat.
        check_sgr_steps(|step| unsafe {
            match *step {
                SgrStep::BoxH5(row, sum, sq) => {
                    let (mut got_sum, mut got_sq) = (vec![0; sum.len()], vec![0; sq.len()]);
                    x86::box_h5(row, &mut got_sum, &mut got_sq);
                    assert_eq!((&got_sum[..], &got_sq[..]), (sum, sq));
                }
                SgrStep::BoxH3(row, sum, sq) => {
                    let (mut got_sum, mut got_sq) = (vec![0; sum.len()], vec![0; sq.len()]);
                    x86::box_h3(row, &mut got_sum, &mut got_sq);
                    assert_eq!((&got_sum[..], &got_sq[..]), (sum, sq));
                }
                SgrStep::Add5(ring, first, want) => {
                    let mut got = vec![0; want.len()];
                    x86::add5(ring, first, &mut got);
                    assert_eq!(got, want);
                }
                SgrStep::Add3(ring, first, want) => {
                    let mut got = vec![0; want.len()];
                    x86::add3(ring, first, &mut got);
                    assert_eq!(got, want);
                }
                SgrStep::Ab(sq, sum, pass, bit_depth, a, b) => {
                    let (mut got_a, mut got_b) = (vec![0; a.len()], vec![0; b.len()]);
                    x86::sgr_ab(sq, sum, pass, bit_depth, &mut got_a, &mut got_b);
                    assert_eq!((&got_a[..], &got_b[..]), (a, b));
                }
                SgrStep::Weigh565(v, want) => {
                    let mut got = vec![0; want.len()];
                    x86::weigh_565(v, &mut got);
                    assert_eq!(got, want);
                }
                SgrStep::Weigh343(v, want343, want444) => {
                    let (mut got343, mut got444) = (vec![0; want343.len()], vec![0; want444.len()]);
                    x86::weigh_343_444(v, &mut got343, &mut got444);
                    assert_eq!((&got343[..], &got444[..]), (want343, want444));
                }
                SgrStep::Flt(a, b, px, shift, want) => {
                    let mut got = vec![0; want.len()];
                    match (a, b) {
                        (&[a0], &[b0]) => x86::sgr_flt([a0], [b0], px, shift, &mut got),
                        (&[a0, a1], &[b0, b1]) => x86::sgr_flt([a0, a1], [b0, b1], px, shift, &mut got),
                        (&[a0, a1, a2], &[b0, b1, b2]) => x86::sgr_flt([a0, a1, a2], [b0, b1, b2], px, shift, &mut got),
                        _ => unreachable!(),
                    }
                    assert_eq!(got, want);
                    if px.iter().all(|&v| v < 256) {
                        match (a, b) {
                            (&[a0], &[b0]) => x86::sgr_flt([a0], [b0], &byte(px), shift, &mut got),
                            (&[a0, a1], &[b0, b1]) => x86::sgr_flt([a0, a1], [b0, b1], &byte(px), shift, &mut got),
                            (&[a0, a1, a2], &[b0, b1, b2]) => x86::sgr_flt([a0, a1, a2], [b0, b1, b2], &byte(px), shift, &mut got),
                            _ => unreachable!(),
                        }
                        assert_eq!(got, want);
                    }
                }
                SgrStep::Mix(px, flt, weights, pixel_max, want) => {
                    let mut got = vec![0u16; want.len()];
                    x86::sgr_mix(px, flt, weights, pixel_max, &mut got);
                    assert_eq!(got, want);
                    if pixel_max == 255 {
                        let mut got = vec![0u8; want.len()];
                        x86::sgr_mix(&byte(px), flt, weights, pixel_max, &mut got);
                        assert_eq!(got, byte(want));
                    }
                }
            }
        });
    }

    #[cfg(target_arch = "x86_64")]
    #[test]
    fn avx2_ger_samma_som_den_enkla() {
        if !is_x86_feature_detected!("avx2") {
            return;
        }
        // SAFETY: AVX2 finns, det är just prövat.
        unsafe {
            check_wiener_h(|src, filter, round0, range, out| x86::wiener_h(src, filter, round0, range, out));
            check_wiener_v::<u8>(|rows, filter, round1, pixel_max, out| x86::wiener_v(rows, filter, round1, pixel_max, out));
            check_wiener_v::<u16>(|rows, filter, round1, pixel_max, out| x86::wiener_v(rows, filter, round1, pixel_max, out));
            // En bildpunkt av annan sort går den enkla vägen.
            check_wiener_v::<Guarded>(|rows, filter, round1, pixel_max, out| x86::wiener_v(rows, filter, round1, pixel_max, out));
        }
    }

    #[cfg(target_arch = "aarch64")]
    #[test]
    fn neon_ger_samma_som_den_enkla() {
        // SAFETY: NEON finns på alla aarch64. Det gäller alla anrop nedan.
        unsafe {
            check_wiener_h(|src, filter, round0, range, out| neon::wiener_h(src, filter, round0, range, out));
            check_wiener_v::<u8>(|rows, filter, round1, pixel_max, out| neon::wiener_v(rows, filter, round1, pixel_max, out));
            check_wiener_v::<u16>(|rows, filter, round1, pixel_max, out| neon::wiener_v(rows, filter, round1, pixel_max, out));
            // En bildpunkt av annan sort går den enkla vägen.
            check_wiener_v::<Guarded>(|rows, filter, round1, pixel_max, out| neon::wiener_v(rows, filter, round1, pixel_max, out));
        }
    }

    /// Hur lång tid ett plan om 1920x1080 tar med varje filter, i
    /// nanosekunder per punkt. Kör med
    /// `cargo test --release --lib -- --exact lr::tests::fart --ignored --nocapture`.
    #[test]
    #[ignore]
    fn fart() {
        fn measure<P: Pixel>(bit_depth: u8) {
            let mut rng = Rng(77);
            let (width, height) = (1920, 1080);
            for (name, kind, sgr_set) in [
                ("wiener", RESTORE_WIENER, 0),
                ("sgr, båda passen", RESTORE_SGRPROJ, 0),
                ("sgr, pass 0", RESTORE_SGRPROJ, 14),
                ("sgr, pass 1", RESTORE_SGRPROJ, 12),
                ("kopia", RESTORE_NONE, 0),
            ] {
                let unit = LrUnit { kind, sgr_set, ..random_unit(&mut rng, 0, false) };
                let case = Case {
                    frame_height: height,
                    upscaled_width: width,
                    subsampling: (1, 1),
                    bit_depth,
                    plane: 0,
                    frame_restoration_type: RESTORE_SWITCHABLE,
                    unit_size: 256,
                    units: vec![unit; 4 * 8],
                    grid: (4, 8),
                    cdef: values(&mut rng, width, height, bit_depth),
                    deblocked: values(&mut rng, width, height, bit_depth),
                };
                let cdef = Picture::<P>::from_values(width, height, &case.cdef);
                let deblocked = Picture::<P>::from_values(width, height, &case.deblocked);
                let mut out = Picture::<P>::new(width, height);
                let mut scratch = LrScratch::new();
                let mut best = f64::MAX;
                for _ in 0..15 {
                    let start = std::time::Instant::now();
                    // Rand för rand, som avkodaren gör.
                    let mut y = 0;
                    while y < height {
                        let end = case.frame().stripe(0, y).end;
                        restore_rows(&case.frame(), 0, cdef.view(), Deblocked::whole(deblocked.view()), &mut out.view_mut(), y, end, &mut scratch);
                        y = end;
                    }
                    best = best.min(start.elapsed().as_secs_f64() * 1e9 / (width * height) as f64);
                }
                println!("{bit_depth:2} bitar {name:<18} {best:6.2} ns per punkt");
            }
        }
        measure::<u8>(8);
        measure::<u16>(10);
        measure::<u16>(12);
    }

    /// Tiden för varje kärna för sig, i nanosekunder per punkt, över rader om
    /// `CHUNK` punkter: den enkla, och den som `cpu::level()` väljer. Kör med
    /// `cargo test --release --lib -- --exact lr::tests::fart_per_karna --ignored --nocapture`.
    #[test]
    #[ignore]
    fn fart_per_karna() {
        use std::hint::black_box;
        fn measure<P: Pixel>(bit_depth: u8) {
            let mut rng = Rng(5);
            let max = (1u32 << bit_depth) - 1;
            let (width, height) = (CHUNK + 40, 16);
            let noise: Vec<u16> = (0..width * height).map(|_| rng.below(max as usize + 1) as u16).collect();
            let picture = Picture::<P>::from_values(width, height, &noise);
            let source = Source {
                cdef: picture.view(),
                deblocked: Deblocked::whole(picture.view()),
                width,
                height,
                stripe_start: 0,
                stripe_end: height as isize - 1,
                bit_depth: u32::from(bit_depth),
                pixel_max: max as i32,
            };
            let px: Vec<P> = noise[..CHUNK].iter().map(|&v| P::from_i32(i32::from(v))).collect();
            let mut row = vec![0u16; CHUNK + 2 * PAD];
            let mut mid = vec![0i16; 7 * CHUNK];
            let (mut sum, mut sq) = (vec![0u32; 5 * SUMS], vec![0u32; 5 * SUMS]);
            let (mut box_sum, mut box_sq) = (vec![0u32; SUMS], vec![0u32; SUMS]);
            let (mut a, mut b) = (vec![0u32; SUMS], vec![0u32; SUMS]);
            let (mut wa, mut wb) = (vec![0u32; 3 * CHUNK], vec![0u32; 3 * CHUNK]);
            let (mut flt0, mut flt1) = (vec![0i32; CHUNK], vec![0i32; CHUNK]);
            let mut out = vec![P::default(); CHUNK];
            let filter = wiener_coefficients([3, -7, 15]);
            let (round0, round1, range) = wiener_rounding(u32::from(bit_depth));
            let pass5 = BoxPass::new(0, 0).unwrap();
            let pass3 = BoxPass::new(0, 1).unwrap();
            let weights = [-30, 40, 118];
            // Kärnan `$plain` och den som väljs åt `$best`, varannan gång.
            macro_rules! time {
                ($name:expr, $round:ident, $plain:expr, $best:expr) => {{
                    let mut times = [f64::MAX; 2];
                    for turn in 0..10 {
                        let start = std::time::Instant::now();
                        for $round in 0..20000usize {
                            let _ = $round;
                            if turn % 2 == 0 {
                                $plain;
                            } else {
                                $best;
                            }
                        }
                        times[turn % 2] = times[turn % 2].min(start.elapsed().as_secs_f64() * 1e9 / (20000 * CHUNK) as f64);
                    }
                    println!("{bit_depth:2} bitar {:<20} enkel {:6.3}  vald {:6.3} ns per punkt", $name, times[0], times[1]);
                }};
            }
            time!(
                "load",
                round,
                black_box(&source).load_plain(5, (20, 20 + CHUNK), black_box(&mut row)),
                black_box(&source).load(5, (20, 20 + CHUNK), black_box(&mut row))
            );
            time!(
                "wiener_h",
                round,
                wiener_h_plain(black_box(&row), black_box(&filter), black_box(round0), range, black_box(&mut mid[..CHUNK])),
                wiener_h(black_box(&row), black_box(&filter), black_box(round0), range, black_box(&mut mid[..CHUNK]))
            );
            for k in 1..7 {
                mid.copy_within(..CHUNK, k * CHUNK);
            }
            let rows = |first: usize| -> [&[i16]; 7] { std::array::from_fn(|t| &mid[(first + t) % 7 * CHUNK..][..CHUNK]) };
            time!(
                "wiener_v",
                round,
                wiener_v_plain(black_box(rows(round)), black_box(&filter), black_box(round1), max as i32, black_box(&mut out[..])),
                wiener_v(black_box(rows(round)), black_box(&filter), black_box(round1), max as i32, black_box(&mut out[..]))
            );
            time!(
                "box_h5",
                round,
                box_h5_plain(black_box(&row), black_box(&mut sum[..SUMS]), black_box(&mut sq[..SUMS])),
                box_h5(black_box(&row), black_box(&mut sum[..SUMS]), black_box(&mut sq[..SUMS]))
            );
            time!(
                "box_h3",
                round,
                box_h3_plain(black_box(&row[1..]), black_box(&mut sum[..SUMS]), black_box(&mut sq[..SUMS])),
                box_h3(black_box(&row[1..]), black_box(&mut sum[..SUMS]), black_box(&mut sq[..SUMS]))
            );
            for k in 1..5 {
                sum.copy_within(..SUMS, k * SUMS);
                sq.copy_within(..SUMS, k * SUMS);
            }
            time!("add5", round, add5_plain(black_box(&sum), round, black_box(&mut box_sum)), add5(black_box(&sum), round, black_box(&mut box_sum)));
            time!("add3", round, add3_plain(black_box(&sum), round, black_box(&mut box_sum)), add3(black_box(&sum), round, black_box(&mut box_sum)));
            for (name, pass) in [("sgr_ab 5x5", pass5), ("sgr_ab 3x3", pass3)] {
                if pass.n == 25 {
                    box_h5_plain(&row, &mut sum[..SUMS], &mut sq[..SUMS]);
                } else {
                    box_h3_plain(&row[1..], &mut sum[..SUMS], &mut sq[..SUMS]);
                }
                for k in 1..5 {
                    sum.copy_within(..SUMS, k * SUMS);
                    sq.copy_within(..SUMS, k * SUMS);
                }
                if pass.n == 25 {
                    add5_plain(&sum, 0, &mut box_sum);
                    add5_plain(&sq, 0, &mut box_sq);
                } else {
                    add3_plain(&sum, 0, &mut box_sum);
                    add3_plain(&sq, 0, &mut box_sq);
                }
                let depth = u32::from(bit_depth);
                time!(
                    name,
                    round,
                    sgr_ab_plain(black_box(&box_sq), black_box(&box_sum), black_box(&pass), depth, black_box(&mut a), black_box(&mut b)),
                    sgr_ab(black_box(&box_sq), black_box(&box_sum), black_box(&pass), depth, black_box(&mut a), black_box(&mut b))
                );
            }
            time!(
                "weigh_565",
                round,
                weigh_565_plain(black_box(&a), black_box(&mut wa[..CHUNK])),
                weigh_565(black_box(&a), black_box(&mut wa[..CHUNK]))
            );
            {
                let (w343, w444) = wb.split_at_mut(CHUNK);
                time!(
                    "weigh_343_444",
                    round,
                    weigh_343_444_plain(black_box(&a), black_box(&mut w343[..CHUNK]), black_box(&mut w444[..CHUNK])),
                    weigh_343_444(black_box(&a), black_box(&mut w343[..CHUNK]), black_box(&mut w444[..CHUNK]))
                );
            }
            for (i, v) in wa.iter_mut().enumerate() {
                *v = 2000 + (i as u32 * 37) % 700;
            }
            for (i, v) in wb.iter_mut().enumerate() {
                *v = 200_000 + (i as u32 * 7919) % 70_000;
            }
            let (a0, a1, a2) = (&wa[..CHUNK], &wa[CHUNK..][..CHUNK], &wa[2 * CHUNK..]);
            let (b0, b1, b2) = (&wb[..CHUNK], &wb[CHUNK..][..CHUNK], &wb[2 * CHUNK..]);
            time!(
                "sgr_flt, en rad",
                round,
                sgr_flt_plain(black_box([a0]), [b0], &px, black_box(4), black_box(&mut flt0[..])),
                sgr_flt(black_box([a0]), [b0], &px, black_box(4), black_box(&mut flt0[..]))
            );
            time!(
                "sgr_flt, två rader",
                round,
                sgr_flt_plain(black_box([a0, a1]), [b0, b1], &px, black_box(5), black_box(&mut flt0[..])),
                sgr_flt(black_box([a0, a1]), [b0, b1], &px, black_box(5), black_box(&mut flt0[..]))
            );
            time!(
                "sgr_flt, tre rader",
                round,
                sgr_flt_plain(black_box([a0, a1, a2]), [b0, b1, b2], &px, black_box(5), black_box(&mut flt1[..])),
                sgr_flt(black_box([a0, a1, a2]), [b0, b1, b2], &px, black_box(5), black_box(&mut flt1[..]))
            );
            time!(
                "sgr_mix, båda",
                round,
                sgr_mix_plain(black_box(&px), (Some(&flt0), Some(&flt1)), black_box(weights), max as i32, black_box(&mut out[..])),
                sgr_mix(black_box(&px), (Some(&flt0), Some(&flt1)), black_box(weights), max as i32, black_box(&mut out[..]))
            );
            time!(
                "sgr_mix, ett",
                round,
                sgr_mix_plain(black_box(&px), (Some(&flt0), None), black_box(weights), max as i32, black_box(&mut out[..])),
                sgr_mix(black_box(&px), (Some(&flt0), None), black_box(weights), max as i32, black_box(&mut out[..]))
            );
        }
        measure::<u8>(8);
        measure::<u16>(10);
        measure::<u16>(12);
    }
}
