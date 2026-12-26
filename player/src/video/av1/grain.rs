//! Filmkorn (7.18.3). Kodaren tar bort bruset ur filmen och skickar i stället
//! några tal som beskriver det. Här görs bruset på nytt och läggs på bilden
//! som visas. Bilden som sparas som referens ska vara utan korn, och därför
//! skrivs resultatet till en egen bild.
//!
//! De tunga slingorna finns också skrivna för AVX2 och NEON, i egna filer.
//! Slingorna här är förlagan: de ger samma tal, gör det som blir över av en
//! rad, och är det enda som körs på andra processorer.
use super::consts::MC_IDENTITY;
use super::cpu::{self, Level};
use super::plane::{Pixel, PlaneMut, PlaneRef};
#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
use super::plane::{same, same_mut};
use super::tables::GAUSSIAN_SEQUENCE;
use super::types::FilmGrainParams;

#[cfg(target_arch = "aarch64")]
#[path = "grain_neon.rs"]
mod neon;
#[cfg(target_arch = "x86_64")]
#[path = "grain_x86.rs"]
mod x86;
/// `x86` för processorer utan AVX2, se build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/grain_sse.rs"));
}

/// ScalingLut (7.18.3.4) ordnad för uppslag med pshufb, som slår i sexton
/// värden åt gången. Tabellen är delad i sexton delar om sexton värden. De
/// åtta första står här som skillnaden (xor) mot delen efter, så att ett
/// uppslag i alla delar från värdets egen och uppåt ger värdets rad. De åtta
/// sista står baklänges på samma sätt, och nås med värdet speglat.
#[cfg(target_arch = "x86_64")]
#[repr(C, align(32))]
#[derive(Clone)]
struct Folded([[u8; 32]; 16]);

#[cfg(target_arch = "x86_64")]
impl Folded {
    const EMPTY: Self = Self([[0; 32]; 16]);

    fn new(lut: &[u8; 256]) -> Self {
        let mut folded = Self::EMPTY;
        for part in 0..8 {
            for j in 0..16 {
                let at = 16 * part + j;
                let (mut low, mut high) = (lut[at], lut[255 - at]);
                if part < 7 {
                    low ^= lut[at + 16];
                    high ^= lut[255 - (at + 16)];
                }
                // pshufb slår i varje halva av registret för sig.
                for half in [0, 16] {
                    folded.0[part][half + j] = low;
                    folded.0[8 + part][half + j] = high;
                }
            }
        }
        folded
    }
}

/// Kornmallen för luma är 82 gånger 73 (7.18.3.3). Färgplanens mallar är
/// mindre när planen är förminskade och fyller då bara ett hörn.
const GRAIN_W: usize = 82;
const GRAIN_H: usize = 73;
type Grain = [[i16; GRAIN_W]; GRAIN_H];

/// scale_lut (7.18.3.5) för varje värde en bildpunkt kan ha, upp till tolv
/// bitar; med färre bitar används bara början. Värdena är redan flyttade
/// `SCALED - ScalingShift` steg uppåt, så att den som lägger på bruset
/// alltid flyttar ner lika långt.
type Scaling = [u16; 4096];

/// Med 15 är Round2 efter gångringen just det som pmulhrsw och sqrdmulh
/// räknar, och det största värdet, 255 << 7, ryms med tecken i 16 bitar.
const SCALED: u32 = 15;

/// Kornet läggs på i rader om så här många lumarader, och i rutor som är
/// lika breda.
const BLOCK: usize = 32;

/// Så många rutor i bredd görs i taget, så att arbetsminnet för dem ryms
/// på stacken.
const CHUNK: usize = 64;

/// Det som mallarna och tabellerna är räknade för.
#[derive(Clone, PartialEq, Eq)]
struct Key {
    params: FilmGrainParams,
    bit_depth: u8,
    sub_x: usize,
    sub_y: usize,
    mono_chrome: bool,
}

/// Kornmallarna och tabellerna. De beror bara på parametrarna och görs om
/// först när något har ändrats, så samma `GrainScratch` ska följa med från
/// bild till bild. Inget allokeras efter `new`.
pub struct GrainScratch {
    key: Option<Key>,
    /// LumaGrain, CbGrain och CrGrain.
    grain: Box<[Grain; 3]>,
    scaling: Box<[Scaling; 3]>,
    /// ScalingLut (7.18.3.4) som den är, för kärnorna som slår i den med
    /// bildpunkter om åtta bitar.
    lut: Box<[[u8; 256]; 3]>,
    #[cfg(target_arch = "x86_64")]
    folded: Box<[Folded; 3]>,
}

impl Default for GrainScratch {
    fn default() -> Self {
        Self::new()
    }
}

impl GrainScratch {
    pub fn new() -> Self {
        Self {
            key: None,
            grain: Box::new([[[0; GRAIN_W]; GRAIN_H]; 3]),
            scaling: Box::new([[0; 4096]; 3]),
            lut: Box::new([[0; 256]; 3]),
            #[cfg(target_arch = "x86_64")]
            folded: Box::new([Folded::EMPTY; 3]),
        }
    }

    /// 7.18.3.1, steg 1 till 6: mallar och tabeller för en bild. Det som
    /// kommer tillbaka lägger kornet på bilden rad för rad, och får delas
    /// mellan trådar.
    ///
    /// `width` och `height` är den synliga bildens storlek i lumapunkter.
    /// Värden som inte kan stå i en ström (till exempel fler punkter än
    /// fälten rymmer) tas ner till närmaste giltiga.
    #[allow(clippy::too_many_arguments)]
    pub fn prepare(
        &mut self,
        params: &FilmGrainParams,
        width: usize,
        height: usize,
        subsampling_x: u8,
        subsampling_y: u8,
        bit_depth: u8,
        mono_chrome: bool,
        matrix_coefficients: u8,
    ) -> GrainFrame<'_> {
        let bit_depth = bit_depth.clamp(8, 12);
        let sub_x = usize::from(subsampling_x != 0);
        let sub_y = usize::from(subsampling_y != 0);
        let from_luma = params.chroma_scaling_from_luma;
        let noisy = [
            params.apply_grain && params.num_y_points > 0,
            params.apply_grain && !mono_chrome && (params.num_cb_points > 0 || from_luma),
            params.apply_grain && !mono_chrome && (params.num_cr_points > 0 || from_luma),
        ];
        let level = cpu::level();
        if params.apply_grain {
            // update_grain säger bara varifrån parametrarna kom.
            let key = Key {
                params: FilmGrainParams { update_grain: false, ..params.clone() },
                bit_depth,
                sub_x,
                sub_y,
                mono_chrome,
            };
            if self.key.as_ref() != Some(&key) {
                self.generate_grain(params, u32::from(bit_depth), sub_x, sub_y, noisy, level);
                self.scaling_lookup(params, u32::from(bit_depth), noisy);
                self.key = Some(key);
            }
        }

        let depth_shift = u32::from(bit_depth) - 8;
        let grain_center = 128 << depth_shift;
        let pixel_max = (256 << depth_shift) - 1;
        let (min_value, max_luma, max_chroma) = if params.clip_to_restricted_range {
            let max_luma = 235 << depth_shift;
            (16 << depth_shift, max_luma, if matrix_coefficients == MC_IDENTITY { max_luma } else { 240 << depth_shift })
        } else {
            (0, pixel_max, pixel_max)
        };
        let mix = |luma_mult: u8, mult: u8, offset: u16| {
            let mix = ChromaMix {
                luma_mult: i32::from(luma_mult) - 128,
                mult: i32::from(mult) - 128,
                offset: (i32::from(offset) - 256) << depth_shift,
            };
            // Med de här vikterna, som är de vanliga, blir blandningen luma
            // rakt av: (luma * 64 + 0) >> 6.
            let only_luma = from_luma || (mix.luma_mult == 64 && mix.mult == 0 && mix.offset == 0);
            (!only_luma).then_some(mix)
        };
        GrainFrame {
            scratch: self,
            level,
            width,
            height,
            sub_x,
            sub_y,
            bit_depth,
            planes: if mono_chrome { 1 } else { 3 },
            seed: params.grain_seed,
            overlap: params.overlap_flag,
            scaling_shift: scaling_shift(params),
            grain_min: -grain_center,
            grain_max: pixel_max - grain_center,
            min_value,
            max_value: [max_luma, max_chroma, max_chroma],
            pixel_max,
            noisy,
            mix: [
                mix(params.cb_luma_mult, params.cb_mult, params.cb_offset),
                mix(params.cr_luma_mult, params.cr_mult, params.cr_offset),
            ],
        }
    }

    /// 7.18.3.3. Mallar som aldrig läses (plan utan korn) görs inte.
    fn generate_grain(&mut self, params: &FilmGrainParams, bit_depth: u32, sub_x: usize, sub_y: usize, noisy: [bool; 3], level: Level) {
        let grain_center = 128 << (bit_depth - 8);
        let limits = (-grain_center, (256 << (bit_depth - 8)) - 1 - grain_center);
        let noise_shift = 12 - bit_depth + u32::from(params.grain_scale_shift & 3);
        let ar_shift = u32::from(params.ar_coeff_shift_minus_6 & 3) + 6;
        let lag = usize::from(params.ar_coeff_lag & 3);
        let [luma, cb, cr] = &mut *self.grain;

        if noisy[0] {
            white_noise(luma, GRAIN_W, GRAIN_H, params.grain_seed, noise_shift);
            auto_regression(luma, GRAIN_W, GRAIN_H, &params.ar_coeffs_y_plus_128, lag, ar_shift, None, limits, level);
        }
        let chroma_w = if sub_x != 0 { 44 } else { GRAIN_W };
        let chroma_h = if sub_y != 0 { 38 } else { GRAIN_H };
        let luma = noisy[0].then_some((&*luma, sub_x, sub_y));
        if noisy[1] {
            white_noise(cb, chroma_w, chroma_h, params.grain_seed ^ 0xb524, noise_shift);
            auto_regression(cb, chroma_w, chroma_h, &params.ar_coeffs_cb_plus_128, lag, ar_shift, luma, limits, level);
        }
        if noisy[2] {
            white_noise(cr, chroma_w, chroma_h, params.grain_seed ^ 0x49d8, noise_shift);
            auto_regression(cr, chroma_w, chroma_h, &params.ar_coeffs_cr_plus_128, lag, ar_shift, luma, limits, level);
        }
    }

    /// 7.18.3.4, och scale_lut ur 7.18.3.5 uträknad för alla värden.
    fn scaling_lookup(&mut self, params: &FilmGrainParams, bit_depth: u32, noisy: [bool; 3]) {
        let y = usize::from(params.num_y_points.min(14));
        let cb = usize::from(params.num_cb_points.min(10));
        let cr = usize::from(params.num_cr_points.min(10));
        let luma = (&params.point_y_value[..y], &params.point_y_scaling[..y]);
        let points = if params.chroma_scaling_from_luma {
            [luma; 3]
        } else {
            [
                luma,
                (&params.point_cb_value[..cb], &params.point_cb_scaling[..cb]),
                (&params.point_cr_value[..cr], &params.point_cr_scaling[..cr]),
            ]
        };
        for plane in 0..3 {
            if noisy[plane] {
                let lut = &mut self.lut[plane];
                scaling_lut(lut, points[plane].0, points[plane].1);
                expand_scaling(&mut self.scaling[plane], lut, bit_depth, scaling_shift(params));
                #[cfg(target_arch = "x86_64")]
                {
                    self.folded[plane] = Folded::new(lut);
                }
            }
        }
    }
}

/// ScalingShift i 7.18.3.5, 8 till 11.
fn scaling_shift(params: &FilmGrainParams) -> u32 {
    u32::from(params.grain_scaling_minus_8 & 3) + 8
}

/// Hur färgplanets eget värde och luma vägs ihop till ett ställe i
/// skalningstabellen (7.18.3.5).
#[derive(Clone, Copy)]
struct ChromaMix {
    luma_mult: i32,
    mult: i32,
    offset: i32,
}

/// offsetX och offsetY i 7.18.3.5: var i mallen en ruta hämtar sitt korn.
#[derive(Clone, Copy)]
struct Offsets {
    x: usize,
    y: usize,
}

/// Arbetsminne för `CHUNK` rutor i bredd.
struct Buffers<P: Pixel> {
    noise: [i16; CHUNK * BLOCK],
    /// Raden ovanförs brus, när den ska blandas in.
    old: [i16; CHUNK * BLOCK],
    scale: [i16; CHUNK * BLOCK],
    /// Värdet som bruset skalas efter, när det inte står i bilden som det är.
    index: [P; CHUNK * BLOCK],
}

/// En bild som är förberedd för korn: se `GrainScratch::prepare`.
pub struct GrainFrame<'a> {
    scratch: &'a GrainScratch,
    /// Vägen som kärnorna väljs efter.
    level: Level,
    width: usize,
    height: usize,
    sub_x: usize,
    sub_y: usize,
    bit_depth: u8,
    planes: usize,
    seed: u16,
    overlap: bool,
    scaling_shift: u32,
    grain_min: i32,
    grain_max: i32,
    min_value: i32,
    max_value: [i32; 3],
    pixel_max: i32,
    /// Plan som får korn. De andra kopieras som de är.
    noisy: [bool; 3],
    /// För Cb och Cr: hur värdet som bruset skalas efter blandas till. Utan
    /// blandning är det luma på samma ställe.
    mix: [Option<ChromaMix>; 2],
}

impl GrainFrame<'_> {
    /// Antalet rader om 32 lumarader i bilden.
    pub fn rows(&self) -> usize {
        self.height.div_ceil(BLOCK)
    }

    /// Planen rymmer den synliga bilden och har bitdjupet som bilden
    /// förbereddes med.
    pub fn fits<P: Pixel>(&self, src: &[PlaneRef<P>; 3], dst: &[PlaneMut<P>; 3]) -> bool {
        (P::BYTES > 1 || self.bit_depth == 8)
            && (0..self.planes).all(|plane| {
                let (width, height) = self.plane_size(plane);
                src[plane].width() >= width && src[plane].height() >= height && dst[plane].width() >= width && dst[plane].height() >= height
            })
    }

    /// 7.18.3.5 för raden `luma_num`: lumaraderna från `32 * luma_num` och
    /// 32 framåt, och färgplanens rader intill. Inget annat läses eller
    /// skrivs, så raderna kan göras i vilken ordning som helst, också
    /// samtidigt i flera trådar med var sin kopia av `dst`.
    ///
    /// Bara det synliga skrivs. Om planen inte passar (`fits`) eller raden
    /// inte finns görs ingenting.
    pub fn apply_row<P: Pixel>(&self, src: &[PlaneRef<P>; 3], dst: &mut [PlaneMut<P>; 3], luma_num: usize) {
        if luma_num >= self.rows() || !self.fits(src, dst) {
            return;
        }
        for plane in 0..self.planes {
            if !self.noisy[plane] {
                let (width, height) = self.plane_size(plane);
                let rows = BLOCK >> self.sub(plane).1;
                for y in (luma_num * rows..height).take(rows) {
                    dst[plane].row_mut(0, y, width).copy_from_slice(&src[plane].row(y)[..width]);
                }
            }
        }
        if self.noisy == [false; 3] {
            return;
        }

        // Raden ovanför behövs för överlappet, och går att räkna fram
        // härifrån eftersom varje rad börjar om med eget frö.
        let above = self.overlap && luma_num > 0;
        let mut register = stripe_register(self.seed, luma_num);
        let mut register_above = stripe_register(self.seed, luma_num.wrapping_sub(1));
        // Först står rutan till vänster om de som görs.
        let mut current = [Offsets { x: 0, y: 0 }; CHUNK + 1];
        let mut up = current;
        let mut buffers = Buffers {
            noise: [0; CHUNK * BLOCK],
            old: [0; CHUNK * BLOCK],
            scale: [0; CHUNK * BLOCK],
            index: [P::default(); CHUNK * BLOCK],
        };
        let blocks = self.width.div_ceil(BLOCK);
        for first in (0..blocks).step_by(CHUNK) {
            let count = CHUNK.min(blocks - first);
            current[0] = current[CHUNK];
            up[0] = up[CHUNK];
            for block in 1..=count {
                current[block] = random_offsets(&mut register);
                up[block] = random_offsets(&mut register_above);
            }
            for plane in 0..self.planes {
                if self.noisy[plane] {
                    let up = above.then_some(&up[..=count]);
                    // Rutans bredd är känd vid bygget, så att kopian ur
                    // mallen har fast längd.
                    if self.sub(plane).0 != 0 {
                        self.apply_blocks::<P, { BLOCK / 2 }>(plane, src, dst, luma_num, first, &current[..=count], up, &mut buffers);
                    } else {
                        self.apply_blocks::<P, BLOCK>(plane, src, dst, luma_num, first, &current[..=count], up, &mut buffers);
                    }
                }
            }
        }
    }

    /// Hur planet är förminskat vågrätt och lodrätt.
    fn sub(&self, plane: usize) -> (usize, usize) {
        if plane > 0 { (self.sub_x, self.sub_y) } else { (0, 0) }
    }

    fn plane_size(&self, plane: usize) -> (usize, usize) {
        let (sub_x, sub_y) = self.sub(plane);
        (self.width.div_ceil(1 << sub_x), self.height.div_ceil(1 << sub_y))
    }

    /// Några rutor i bredd i ett plan, från ruta `first`: bruset byggs rad
    /// för rad ur mallen, blandas med raden ovanför och läggs på. `current`
    /// och `up` är rutornas ställen i mallen för den här raden och den
    /// ovanför, och börjar med rutan till vänster om `first`. `STEP` är
    /// rutans bredd i planet, 32 eller 16.
    #[allow(clippy::too_many_arguments)]
    fn apply_blocks<P: Pixel, const STEP: usize>(
        &self,
        plane: usize,
        src: &[PlaneRef<P>; 3],
        dst: &mut [PlaneMut<P>; 3],
        luma_num: usize,
        first: usize,
        current: &[Offsets],
        up: Option<&[Offsets]>,
        buffers: &mut Buffers<P>,
    ) {
        let (sub_x, sub_y) = self.sub(plane);
        let (plane_width, plane_height) = self.plane_size(plane);
        let x0 = first * STEP;
        let y0 = luma_num * (BLOCK >> sub_y);
        if x0 >= plane_width || y0 >= plane_height {
            return;
        }
        let width = ((current.len() - 1) * STEP).min(plane_width - x0);
        let height = (BLOCK >> sub_y).min(plane_height - y0);
        let grain = self.scratch.grain[plane].as_flattened();
        // Var i mallen varje ruta börjar.
        let starts = |offsets: &[Offsets]| {
            let mut starts = [0; CHUNK + 1];
            for (start, offset) in starts.iter_mut().zip(offsets) {
                *start = plane_offset(offset.y, sub_y) * GRAIN_W + plane_offset(offset.x, sub_x);
            }
            starts
        };
        let here = starts(current);
        let here = &here[..current.len().min(CHUNK + 1)];
        let over = up.map(starts);
        let leftmost = first == 0;

        for i in 0..height {
            self.noise_row::<STEP>(&mut buffers.noise, grain, here, i, leftmost);
            let noise = &mut buffers.noise[..width];
            if let Some(over) = &over
                && i < 2 >> sub_y
            {
                self.noise_row::<STEP>(&mut buffers.old, grain, &over[..here.len()], i + (BLOCK >> sub_y), leftmost);
                let weights = if sub_y != 0 { (23, 22) } else { [(27, 17), (17, 27)][i] };
                blend_rows(noise, &buffers.old[..width], weights, (self.grain_min, self.grain_max), self.level);
            }

            let y = y0 + i;
            let source = &src[plane].row(y)[x0..x0 + width];
            // Värdet som bruset skalas efter: planet självt för luma, och
            // annars luma på samma ställe, ensamt eller vägt med planet.
            let index = if plane == 0 {
                source
            } else {
                let luma_x = x0 << sub_x;
                let luma = &src[0].row(y << sub_y)[luma_x..self.width.min(luma_x + (width << sub_x))];
                let mix = self.mix[plane - 1];
                if sub_x == 0 && mix.is_none() {
                    luma
                } else {
                    let index = &mut buffers.index[..width];
                    if sub_x != 0 {
                        average_luma(index, luma, self.level);
                    } else {
                        index.copy_from_slice(luma);
                    }
                    if let Some(mix) = mix {
                        mix_index(index, source, mix, self.pixel_max, self.level);
                    }
                    index
                }
            };
            self.add_row(plane, dst[plane].row_mut(x0, y, width), source, index, noise, &mut buffers.scale[..width]);
        }
    }

    /// En rad ur noiseStripe (7.18.3.5) för några rutor i bredd: mallen
    /// från varje rutas ställe, med de första punkterna blandade med det
    /// som rutan till vänster skrev förbi sin kant. `starts` börjar med
    /// rutan till vänster om den första, och den finns inte när `leftmost`
    /// är satt.
    ///
    /// `row` är högst 33, eller 16 i ett plan som är förminskat lodrätt.
    fn noise_row<const STEP: usize>(&self, noise: &mut [i16; CHUNK * BLOCK], grain: &[i16], starts: &[usize], row: usize, leftmost: bool) {
        let down = row * GRAIN_W;
        let limits = (self.grain_min, self.grain_max);
        #[cfg(target_arch = "x86_64")]
        // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
        cpu::on_x86!(self.level, k => return unsafe { k::noise_row::<STEP>(noise, grain, starts, down, self.overlap, leftmost, limits) });
        #[cfg(target_arch = "aarch64")]
        if self.level == Level::Neon {
            // SAFETY: NEON finns på alla aarch64.
            return unsafe { neon::noise_row::<STEP>(noise, grain, starts, down, self.overlap, leftmost, limits) };
        }
        noise_row::<STEP>(noise, grain, starts, down, self.overlap, leftmost, limits);
    }

    /// Bruset läggs på en bit av en rad i ett plan: Round2(skala * brus),
    /// plus bildpunkten, klippt till det tillåtna. `index` är värdet som
    /// skalan slås upp efter i varje punkt, och `scale` arbetsminne.
    fn add_row<P: Pixel>(&self, plane: usize, dst: &mut [P], src: &[P], index: &[P], noise: &[i16], scale: &mut [i16]) {
        // Inom tolv bitar, så de ryms i 16.
        let (min, max) = (self.min_value as i16, self.max_value[plane] as i16);
        #[allow(unused_mut)]
        let mut done = 0;
        // Med åtta bitar slår kärnorna själva i ScalingLut.
        #[cfg(target_arch = "x86_64")]
        if let (Some(dst), Some(src), Some(index)) = (same_mut::<P, u8>(dst), same::<P, u8>(src), same::<P, u8>(index)) {
            let up = SCALED - self.scaling_shift;
            // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
            cpu::on_x86!(self.level, k => done = unsafe { k::add_noise_bytes(dst, src, index, noise, &self.scratch.folded[plane], up, min as u8, max as u8) });
        }
        #[cfg(target_arch = "aarch64")]
        if self.level == Level::Neon
            && let (Some(dst), Some(src), Some(index)) = (same_mut::<P, u8>(dst), same::<P, u8>(src), same::<P, u8>(index))
        {
            let up = SCALED - self.scaling_shift;
            // SAFETY: NEON finns på alla aarch64.
            done = unsafe { neon::add_noise_bytes(dst, src, index, noise, &self.scratch.lut[plane], up, min as u8, max as u8) };
        }

        let (dst, src, noise, scale) = (&mut dst[done..], &src[done..], &noise[done..], &mut scale[done..]);
        scale_by(scale, &index[done..], &self.scratch.scaling[plane]);
        #[allow(unused_mut)]
        let mut done = 0;
        #[cfg(target_arch = "x86_64")]
        if let (Some(dst), Some(src)) = (same_mut::<P, u16>(dst), same::<P, u16>(src)) {
            // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
            cpu::on_x86!(self.level, k => done = unsafe { k::add_noise_words(dst, src, scale, noise, min, max) });
        }
        #[cfg(target_arch = "aarch64")]
        if self.level == Level::Neon
            && let (Some(dst), Some(src)) = (same_mut::<P, u16>(dst), same::<P, u16>(src))
        {
            // SAFETY: NEON finns på alla aarch64.
            done = unsafe { neon::add_noise_words(dst, src, scale, noise, min, max) };
        }
        add_noise(&mut dst[done..], &src[done..], &scale[done..], &noise[done..], min, max);
    }
}

/// 7.18.3. Läser den avkodade bilden och skriver bilden med korn.
/// `width` och `height` är den synliga bildens storlek i lumapunkter.
///
/// Plan som inte får något korn kopieras, och är `apply_grain` noll
/// kopieras hela bilden. Med `mono_chrome` rörs bara det första planet.
/// Planen ska rymma den synliga bilden, annars görs ingenting. `dst` ska
/// vara ett annat minne än `src`: färgens korn skalas efter luma utan korn.
///
/// Med `u8` är bitdjupet alltid 8, och annars hålls det inom 8 till 12.
#[allow(clippy::too_many_arguments)]
pub fn apply_film_grain<P: Pixel>(
    params: &FilmGrainParams,
    src: &[PlaneRef<P>; 3],
    dst: &mut [PlaneMut<P>; 3],
    width: usize,
    height: usize,
    subsampling_x: u8,
    subsampling_y: u8,
    bit_depth: u8,
    mono_chrome: bool,
    matrix_coefficients: u8,
    scratch: &mut GrainScratch,
) {
    let bit_depth = if P::BYTES == 1 { 8 } else { bit_depth };
    let frame = scratch.prepare(params, width, height, subsampling_x, subsampling_y, bit_depth, mono_chrome, matrix_coefficients);
    if frame.fits(src, dst) {
        for luma_num in 0..frame.rows() {
            frame.apply_row(src, dst, luma_num);
        }
    }
}

/// `GrainFrame::noise_row` för alla processorer. `down` är hur långt ned
/// i mallen raden ligger, räknat i mallens punkter, och `limits` GrainMin
/// och GrainMax.
fn noise_row<const STEP: usize>(noise: &mut [i16], grain: &[i16], starts: &[usize], down: usize, overlap: bool, leftmost: bool, limits: (i32, i32)) {
    for (block, (out, pair)) in noise.chunks_exact_mut(STEP).zip(starts.windows(2)).enumerate() {
        let from = pair[1] + down;
        out.copy_from_slice(&grain[from..from + STEP]);
        if overlap && !(leftmost && block == 0) {
            let left = pair[0] + down + STEP;
            if STEP == BLOCK {
                out[0] = blend(grain[left], out[0], (27, 17), limits);
                out[1] = blend(grain[left + 1], out[1], (17, 27), limits);
            } else {
                out[0] = blend(grain[left], out[0], (23, 22), limits);
            }
        }
    }
}

/// Round2 i standardens avsnitt 4.7. Negativa tal avrundas nedåt.
#[inline(always)]
fn round2(x: i32, n: u32) -> i32 {
    if n == 0 { x } else { (x + (1 << (n - 1))) >> n }
}

/// 7.18.3.2. `bits` är från 1 till 16.
#[inline(always)]
fn get_random_number(register: &mut u16, bits: u32) -> usize {
    let r = *register;
    let bit = (r ^ (r >> 1) ^ (r >> 3) ^ (r >> 12)) & 1;
    let r = (r >> 1) | (bit << 15);
    *register = r;
    usize::from(r >> (16 - bits))
}

/// Fröet för en rad om 32 lumarader (7.18.3.5).
fn stripe_register(seed: u16, luma_num: usize) -> u16 {
    let high = (luma_num.wrapping_mul(37).wrapping_add(178) & 255) as u16;
    let low = (luma_num.wrapping_mul(173).wrapping_add(105) & 255) as u16;
    seed ^ (high << 8) ^ low
}

/// Nästa rutas ställe i mallen (7.18.3.5).
fn random_offsets(register: &mut u16) -> Offsets {
    let rand = get_random_number(register, 8);
    Offsets { x: rand >> 4, y: rand & 15 }
}

/// planeOffsetX och planeOffsetY i 7.18.3.5. `offset` är högst 15.
#[inline(always)]
fn plane_offset(offset: usize, sub: usize) -> usize {
    if sub != 0 { 6 + offset } else { 9 + offset * 2 }
}

/// Det vita bruset i 7.18.3.3, i mallens övre vänstra hörn.
fn white_noise(grain: &mut Grain, width: usize, height: usize, seed: u16, shift: u32) {
    let mut register = seed;
    for row in &mut grain[..height] {
        for g in &mut row[..width] {
            *g = round2(i32::from(GAUSSIAN_SEQUENCE[get_random_number(&mut register, 11)]), shift) as i16;
        }
    }
}

/// Det autoregressiva filtret i 7.18.3.3. Varje punkt får ett tillskott från
/// grannarna ovanför och till vänster, och färgplanen dessutom från
/// lumakornet på samma ställe (`luma` med hur färgplanet är förminskat).
///
/// `coeffs` ska rymma `2 * lag * (lag + 1)` tal, och ett till med `luma`;
/// `lag` är högst 3, `width` och `height` är mallens mått, och `limits` är
/// GrainMin och GrainMax.
#[allow(clippy::too_many_arguments)]
fn auto_regression(
    grain: &mut Grain,
    width: usize,
    height: usize,
    coeffs: &[u8],
    lag: usize,
    shift: u32,
    luma: Option<(&Grain, usize, usize)>,
    limits: (i32, i32),
    level: Level,
) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(level, k => return unsafe { k::auto_regression(grain, width, height, coeffs, lag, shift, luma, limits) });
    let _ = level;
    auto_regression_rows(grain, width, height, coeffs, lag, shift, luma, limits);
}

/// `auto_regression` för alla processorer. Raderna ovanför räknas en
/// koefficient i taget över hela raden, så att kompilatorn kan räkna flera
/// punkter åt gången. Bara punkterna till vänster på samma rad måste gå i
/// tur och ordning.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn auto_regression_rows(
    grain: &mut Grain,
    width: usize,
    height: usize,
    coeffs: &[u8],
    lag: usize,
    shift: u32,
    luma: Option<(&Grain, usize, usize)>,
    limits: (i32, i32),
) {
    let (width, height, lag) = (width.clamp(6, GRAIN_W), height.min(GRAIN_H), lag.min(3));
    let coeff = |pos: usize| i16::from(coeffs[pos]) - 128;
    let count = width - 6;
    // Koefficienterna för de tre punkterna närmast till vänster, med noll
    // för dem som ligger längre bort än `lag`.
    let beside = lag * (2 * lag + 1);
    let mut left = [0i32; 3];
    for k in 0..lag {
        left[3 - lag + k] = i32::from(coeff(beside + k));
    }
    let mut sums = [0i32; GRAIN_W];
    for y in 3..height {
        let (above, rest) = grain.split_at_mut(y);
        let sums = &mut sums[..count];
        sums.fill(0);
        for (delta_row, row) in above[y - lag..].iter().enumerate() {
            for delta_col in 0..2 * lag + 1 {
                let c = coeff(delta_row * (2 * lag + 1) + delta_col);
                for (sum, &g) in sums.iter_mut().zip(&row[3 - lag + delta_col..]) {
                    *sum += i32::from(g) * i32::from(c);
                }
            }
        }
        if let Some((luma, sub_x, sub_y)) = luma {
            let c = i32::from(coeff(beside + lag));
            let luma_y = ((y - 3) << sub_y) + 3;
            let (row0, row1) = (&luma[luma_y], &luma[luma_y + sub_y]);
            for (i, sum) in sums.iter_mut().enumerate() {
                let at = (i << sub_x) + 3;
                let mut total = i32::from(row0[at]);
                if sub_x != 0 {
                    total += i32::from(row0[at + 1]);
                }
                if sub_y != 0 {
                    total += i32::from(row1[at]);
                    if sub_x != 0 {
                        total += i32::from(row1[at + 1]);
                    }
                }
                *sum += round2(total, (sub_x + sub_y) as u32) * c;
            }
        }
        // De tre punkterna före hålls i handen, så att nästa inte väntar
        // på att den förra har skrivits.
        let row = &mut rest[0][..count + 3];
        let mut before = [i32::from(row[0]), i32::from(row[1]), i32::from(row[2])];
        for (g, &sum) in row[3..].iter_mut().zip(sums.iter()) {
            let sum = sum + before[0] * left[0] + before[1] * left[1] + before[2] * left[2];
            let value = (i32::from(*g) + round2(sum, shift)).clamp(limits.0, limits.1);
            *g = value as i16;
            before = [before[1], before[2], value];
        }
    }
}

/// 7.18.3.4 för ett plan: räta linjer mellan punkterna, och plant utanför.
/// `values` och `scalings` är lika långa.
fn scaling_lut(lut: &mut [u8; 256], values: &[u8], scalings: &[u8]) {
    let (Some(&first), Some(&last)) = (values.first(), values.last()) else {
        lut.fill(0);
        return;
    };
    lut[..usize::from(first)].fill(scalings[0]);
    for i in 0..values.len() - 1 {
        let delta_y = i32::from(scalings[i + 1]) - i32::from(scalings[i]);
        let delta_x = i32::from(values[i + 1]) - i32::from(values[i]);
        // Värdena ska stiga. Gör de inte det finns inget att fylla, och
        // divisionen nedan får inte göras.
        if delta_x <= 0 {
            continue;
        }
        let delta = delta_y * ((65536 + (delta_x >> 1)) / delta_x);
        for x in 0..delta_x {
            let v = i32::from(scalings[i]) + ((x * delta + 32768) >> 16);
            lut[(i32::from(values[i]) + x) as usize] = v as u8;
        }
    }
    lut[usize::from(last)..].fill(scalings[scalings.len() - 1]);
}

/// scale_lut i 7.18.3.5 för alla värden med `bit_depth` bitar (8 till 12),
/// flyttat uppåt så att Round2 med `scaling_shift` (8 till 11) blir Round2
/// med `SCALED`.
fn expand_scaling(scaling: &mut Scaling, lut: &[u8; 256], bit_depth: u32, scaling_shift: u32) {
    let shift = bit_depth - 8;
    for (index, out) in scaling[..1 << bit_depth].iter_mut().enumerate() {
        let x = index >> shift;
        let rem = (index - (x << shift)) as i32;
        let scale = if shift == 0 || x == 255 {
            i32::from(lut[x])
        } else {
            let start = i32::from(lut[x]);
            let end = i32::from(lut[x + 1]);
            start + round2((end - start) * rem, shift)
        };
        *out = (scale << (SCALED - scaling_shift)) as u16;
    }
}

/// Överlappet i 7.18.3.5: två brusvärden vägs ihop. `limits` är GrainMin
/// och GrainMax.
#[inline(always)]
fn blend(old: i16, new: i16, weights: (i32, i32), limits: (i32, i32)) -> i16 {
    round2(i32::from(old) * weights.0 + i32::from(new) * weights.1, 5).clamp(limits.0, limits.1) as i16
}

/// Överlappet mellan två rader om 32 lumarader: bruset från raden ovanför
/// vägs in i den härs.
fn blend_rows(noise: &mut [i16], old: &[i16], weights: (i32, i32), limits: (i32, i32), level: Level) {
    #[allow(unused_mut)]
    let mut done = 0;
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(level, k => done = unsafe { k::blend_rows(noise, old, weights, limits) });
    #[cfg(target_arch = "aarch64")]
    if level == Level::Neon {
        // SAFETY: NEON finns på alla aarch64.
        done = unsafe { neon::blend_rows(noise, old, weights, limits) };
    }
    let _ = level;
    for (g, &old) in noise[done..].iter_mut().zip(&old[done..]) {
        *g = blend(old, *g, weights, limits);
    }
}

/// averageLuma i 7.18.3.5 för en rad i ett plan med halv bredd. `luma`
/// börjar vid den första färgpunkten och slutar vid bildens kant: med udda
/// bredd har den sista punkten ingen granne och räknas två gånger.
fn average_luma<P: Pixel>(average: &mut [P], luma: &[P], level: Level) {
    #[allow(unused_mut)]
    let mut done = 0;
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    if let (Some(average), Some(luma)) = (same_mut::<P, u8>(average), same::<P, u8>(luma)) {
        cpu::on_x86!(level, k => done = unsafe { k::average_bytes(average, luma) });
    } else if let (Some(average), Some(luma)) = (same_mut::<P, u16>(average), same::<P, u16>(luma)) {
        cpu::on_x86!(level, k => done = unsafe { k::average_words(average, luma) });
    }
    #[cfg(target_arch = "aarch64")]
    if level == Level::Neon {
        // SAFETY: NEON finns på alla aarch64.
        if let (Some(average), Some(luma)) = (same_mut::<P, u8>(average), same::<P, u8>(luma)) {
            done = unsafe { neon::average_bytes(average, luma) };
        } else if let (Some(average), Some(luma)) = (same_mut::<P, u16>(average), same::<P, u16>(luma)) {
            done = unsafe { neon::average_words(average, luma) };
        }
    }
    let _ = level;
    let (average, luma) = (&mut average[done..], &luma[2 * done..]);
    let mut pairs = luma.chunks_exact(2);
    for (a, pair) in average.iter_mut().zip(&mut pairs) {
        *a = P::from_i32((pair[0].to_i32() + pair[1].to_i32() + 1) >> 1);
    }
    if let (Some(a), [last]) = (average.last_mut(), pairs.remainder()) {
        *a = *last;
    }
}

/// Ett färgplan med egna vikter: värdet som bruset skalas efter är en
/// blandning av luma och planets eget värde (7.18.3.5). `index` har luma
/// när den kommer och blandningen efteråt.
fn mix_index<P: Pixel>(index: &mut [P], src: &[P], mix: ChromaMix, pixel_max: i32, level: Level) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: vägen kommer ur `cpu`, så processorn klarar den.
    cpu::on_x86!(level, k => return unsafe { k::mix_index(index, src, mix, pixel_max) });
    let _ = level;
    mix_index_row(index, src, mix, pixel_max);
}

/// `mix_index` för alla processorer.
#[inline(always)]
fn mix_index_row<P: Pixel>(index: &mut [P], src: &[P], mix: ChromaMix, pixel_max: i32) {
    for (index, &orig) in index.iter_mut().zip(src) {
        let combined = index.to_i32() * mix.luma_mult + orig.to_i32() * mix.mult;
        *index = P::from_i32(((combined >> 6) + mix.offset).clamp(0, pixel_max));
    }
}

/// Hur starkt bruset ska vara i varje punkt: scale_lut för värdet i `index`.
fn scale_by<P: Pixel>(scale: &mut [i16], index: &[P], scaling: &Scaling) {
    for (scale, &index) in scale.iter_mut().zip(index) {
        *scale = scaling[index.to_i32() as usize & 4095] as i16;
    }
}

/// Bruset läggs på en bit av en rad (7.18.3.5): Round2(skala * brus), plus
/// bildpunkten, klippt till det tillåtna. Skriven så att kompilatorn kan
/// räkna flera punkter i taget.
///
/// `scale` är högst 255 << 7 och `noise` inom tolv bitar med tecken, så
/// bruset efter Round2 ryms i 16 bitar, liksom summan med en bildpunkt på
/// högst tolv bitar.
fn add_noise<P: Pixel>(dst: &mut [P], src: &[P], scale: &[i16], noise: &[i16], min: i16, max: i16) {
    for (((d, &orig), &scale), &noise) in dst.iter_mut().zip(src).zip(scale).zip(noise) {
        let noise = ((i32::from(scale) * i32::from(noise) + (1 << (SCALED - 1))) >> SCALED) as i16;
        *d = P::from_i32(i32::from((orig.to_i32() as i16).wrapping_add(noise).max(min).min(max)));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slumptalen_for_hand() {
        // Ur ett register med bara den lägsta biten satt hamnar den nya biten
        // överst, och sedan flyttas den ett steg i taget.
        let mut register = 1;
        assert_eq!(get_random_number(&mut register, 8), 128);
        assert_eq!(get_random_number(&mut register, 8), 64);
        assert_eq!(get_random_number(&mut register, 11), 256);
        assert_eq!(register, 0x2000);
        // Bitarna 0, 1, 3 och 12 ger nästa: med tre av dem satta blir den
        // ett, och med alla fyra noll.
        let mut register = 0x100a;
        assert_eq!(get_random_number(&mut register, 16), 0x8805);
        let mut register = 0x100b;
        assert_eq!(get_random_number(&mut register, 16), 0x0805);
    }

    #[test]
    fn skalningen_mellan_punkterna() {
        let mut lut = [7; 256];
        scaling_lut(&mut lut, &[], &[]);
        assert_eq!(lut, [0; 256]);
        scaling_lut(&mut lut, &[100], &[50]);
        assert_eq!(lut, [50; 256]);
        scaling_lut(&mut lut, &[0, 255], &[0, 255]);
        assert!(lut.iter().enumerate().all(|(x, &v)| usize::from(v) == x));
        scaling_lut(&mut lut, &[64, 128], &[200, 100]);
        assert_eq!((lut[0], lut[63], lut[64], lut[96], lut[127], lut[128], lut[255]), (200, 200, 200, 150, 102, 100, 100));
        // Punkter som inte stiger kan inte stå i en ström, men får inte ge
        // division med noll.
        scaling_lut(&mut lut, &[10, 10, 5], &[1, 2, 3]);
        assert_eq!((lut[4], lut[5], lut[255]), (1, 3, 3));
    }

    #[test]
    fn skalningen_for_alla_bitdjup() {
        let mut lut = [0; 256];
        scaling_lut(&mut lut, &[0, 255], &[0, 255]);
        let mut scaling = [0; 4096];
        expand_scaling(&mut scaling, &lut, 8, 8);
        assert_eq!((scaling[0], scaling[3], scaling[255]), (0, 3 << (SCALED - 8), 255 << (SCALED - 8)));
        expand_scaling(&mut scaling, &lut, 8, 11);
        assert_eq!(scaling[255], 255 << (SCALED - 11));
        // Med tio bitar ligger tre värden mellan varje par i tabellen.
        expand_scaling(&mut scaling, &lut, 10, 11);
        assert_eq!(scaling[40..48], [10, 10, 11, 11, 11, 11, 12, 12].map(|v| v << (SCALED - 11)));
        assert_eq!(scaling[1016..1024], [254, 254, 255, 255, 255, 255, 255, 255].map(|v| v << (SCALED - 11)));
        expand_scaling(&mut scaling, &lut, 12, 10);
        let up = SCALED - 10;
        assert_eq!((scaling[16 * 9 + 7], scaling[16 * 9 + 8], scaling[4095]), (9 << up, 10 << up, 255 << up));
    }

    #[test]
    fn bruset_avrundas_som_round2() {
        // Skala 128 med ScalingShift 8: Round2(128 * brus, 8).
        let scale = [128 << (SCALED - 8); 6];
        let noise = [-3, -2, -1, 1, 2, 3];
        let mut out = [0u16; 6];
        add_noise(&mut out, &[100; 6], &scale, &noise, 0, 1023);
        assert_eq!(out, [99, 99, 100, 101, 101, 102]);
        let mut out = [0u8; 4];
        add_noise(&mut out, &[20, 20, 230, 230], &[255 << (SCALED - 8); 4], &[-100, 100, -100, 100], 16, 235);
        assert_eq!(out, [16, 120, 130, 235]);
    }

    #[test]
    fn mallarna_gors_bara_om_nar_nagot_andras() {
        // Ett värde som bruset aldrig kan ha visar om mallen har gjorts om.
        const MARK: i16 = i16::MAX;
        let mut params = FilmGrainParams { apply_grain: true, update_grain: true, grain_seed: 1234, num_y_points: 1, ..Default::default() };
        params.point_y_scaling[0] = 80;
        let mut scratch = GrainScratch::new();
        let prepare = |scratch: &mut GrainScratch, params: &FilmGrainParams, bit_depth: u8| {
            scratch.prepare(params, 64, 64, 1, 1, bit_depth, false, 2);
        };
        prepare(&mut scratch, &params, 8);
        assert!(scratch.grain[0].iter().flatten().any(|&g| g != 0));
        assert_eq!(scratch.scaling[0][0], 80 << (SCALED - 8));
        scratch.grain[0][0][0] = MARK;

        prepare(&mut scratch, &params, 8);
        // update_grain säger bara om parametrarna stod i bildens eget huvud.
        prepare(&mut scratch, &FilmGrainParams { update_grain: false, ..params.clone() }, 8);
        // Utan korn rörs ingenting, och mallarna finns kvar till nästa bild.
        prepare(&mut scratch, &FilmGrainParams { apply_grain: false, grain_seed: 1, ..params.clone() }, 10);
        prepare(&mut scratch, &params, 8);
        assert_eq!(scratch.grain[0][0][0], MARK);

        prepare(&mut scratch, &FilmGrainParams { grain_seed: 1235, ..params.clone() }, 8);
        assert_ne!(scratch.grain[0][0][0], MARK);
        scratch.grain[0][0][0] = MARK;
        prepare(&mut scratch, &FilmGrainParams { grain_seed: 1235, ..params.clone() }, 10);
        assert_ne!(scratch.grain[0][0][0], MARK);
    }

    /// Slumptal för proven.
    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u32 {
            self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (self.0 >> 33) as u32
        }

        fn below(&mut self, n: u32) -> u32 {
            self.next() % n
        }

        fn flag(&mut self) -> bool {
            self.next() & 1 == 1
        }

        /// Oftast vad som helst, ibland ett av ytterlägena.
        fn edgy(&mut self, min: i32, max: i32) -> i32 {
            match self.below(8) {
                0 => min,
                1 => max,
                _ => min + (u64::from(self.next()) % (max as i64 - min as i64 + 1) as u64) as i32,
            }
        }
    }

    /// Parametrar på måfå. Med `valid` är de sådana som kan stå i en ström,
    /// och annars vad som helst som ryms i fälten.
    fn random_params(rng: &mut Rng, valid: bool) -> FilmGrainParams {
        let mut p = FilmGrainParams { apply_grain: true, grain_seed: rng.next() as u16, update_grain: rng.flag(), ..Default::default() };
        let points = |rng: &mut Rng, values: &mut [u8], scalings: &mut [u8]| -> u8 {
            let count = rng.below(values.len() as u32 + 1) as usize;
            // Stigande värden: de första ur en blandad följd, i ordning.
            let mut all: Vec<u8> = (0..=255).collect();
            for i in 0..count {
                all.swap(i, i + rng.below(256 - i as u32) as usize);
            }
            all[..count].sort_unstable();
            let level = rng.below(256) as i32;
            for i in 0..values.len() {
                values[i] = if valid && i < count { all[i] } else { rng.next() as u8 };
                // Tabeller som håller sig kring en nivå, och sådana som hoppar.
                scalings[i] = if rng.below(3) == 0 { rng.edgy(0, 255) as u8 } else { (level + rng.edgy(-6, 6)).clamp(0, 255) as u8 };
            }
            if valid { count as u8 } else { rng.edgy(0, 255) as u8 }
        };
        p.num_y_points = points(rng, &mut p.point_y_value, &mut p.point_y_scaling);
        p.num_cb_points = points(rng, &mut p.point_cb_value, &mut p.point_cb_scaling);
        p.num_cr_points = points(rng, &mut p.point_cr_value, &mut p.point_cr_scaling);
        p.chroma_scaling_from_luma = rng.below(4) == 0;
        let small = |rng: &mut Rng| if valid { rng.below(4) as u8 } else { rng.edgy(0, 255) as u8 };
        p.grain_scaling_minus_8 = small(rng);
        p.ar_coeff_lag = small(rng);
        p.ar_coeff_shift_minus_6 = small(rng);
        p.grain_scale_shift = small(rng);
        let wild = rng.below(4) == 0;
        let coeff = |rng: &mut Rng| if wild { rng.edgy(0, 255) as u8 } else { rng.edgy(118, 138) as u8 };
        p.ar_coeffs_y_plus_128.iter_mut().for_each(|c| *c = coeff(rng));
        p.ar_coeffs_cb_plus_128.iter_mut().for_each(|c| *c = coeff(rng));
        p.ar_coeffs_cr_plus_128.iter_mut().for_each(|c| *c = coeff(rng));
        let offset_max = if valid { 511 } else { 65535 };
        // De vanliga vikterna ger luma rakt av. Ofta är bara någon av dem en
        // annan, och ibland alla.
        let mix = |rng: &mut Rng| -> (u8, u8, u16) {
            let (mut mult, mut luma_mult, mut offset) = (128, 192, 256);
            let which = rng.below(8);
            if which & 1 != 0 {
                mult = rng.edgy(0, 255) as u8;
            }
            if which & 2 != 0 {
                luma_mult = rng.edgy(0, 255) as u8;
            }
            if which & 4 != 0 {
                offset = rng.edgy(0, offset_max) as u16;
            }
            (mult, luma_mult, offset)
        };
        (p.cb_mult, p.cb_luma_mult, p.cb_offset) = mix(rng);
        (p.cr_mult, p.cr_luma_mult, p.cr_offset) = mix(rng);
        p.overlap_flag = rng.below(4) != 0;
        p.clip_to_restricted_range = rng.flag();
        p
    }

    /// En bild att lägga korn på: planens mått, och hur mycket större än
    /// det synliga de är.
    #[derive(Clone, Copy, Debug)]
    struct Shape {
        width: usize,
        height: usize,
        sub_x: u8,
        sub_y: u8,
        bit_depth: u8,
        mono: bool,
        matrix_coefficients: u8,
        spare: usize,
    }

    impl Shape {
        /// Planens bredd och höjd i minnet.
        fn plane(&self, plane: usize) -> (usize, usize) {
            let (sub_x, sub_y) = if plane > 0 { (usize::from(self.sub_x != 0), usize::from(self.sub_y != 0)) } else { (0, 0) };
            if plane > 0 && self.mono {
                return (0, 0);
            }
            (self.width.div_ceil(1 << sub_x) + self.spare, self.height.div_ceil(1 << sub_y) + self.spare)
        }
    }

    fn random_image<P: Pixel>(rng: &mut Rng, shape: &Shape, wild: bool) -> [Vec<P>; 3] {
        let max = if wild && P::BYTES > 1 { 65535 } else { (1 << shape.bit_depth) - 1 };
        let flat = rng.below(4) == 0;
        let level = rng.edgy(0, max);
        std::array::from_fn(|plane| {
            let (w, h) = shape.plane(plane);
            (0..w * h).map(|_| P::from_i32(if flat { (level + rng.edgy(-3, 3)).clamp(0, max) } else { rng.edgy(0, max) })).collect()
        })
    }

    /// Värdet som målet är fyllt med innan kornet läggs på.
    const UNTOUCHED: i32 = 0xa5;

    /// Hela bilden på en bestämd väg. Det som inte skrivs behåller `UNTOUCHED`.
    fn run<P: Pixel>(level: Level, params: &FilmGrainParams, source: &[Vec<P>; 3], shape: &Shape, scratch: &mut GrainScratch) -> [Vec<P>; 3] {
        let mut target: [Vec<P>; 3] = std::array::from_fn(|plane| vec![P::from_i32(UNTOUCHED); source[plane].len()]);
        let src: [PlaneRef<P>; 3] = std::array::from_fn(|plane| {
            let (w, h) = shape.plane(plane);
            PlaneRef::from_slice(&source[plane], w, w, h)
        });
        let [t0, t1, t2] = &mut target;
        let size = |plane: usize| shape.plane(plane);
        let mut dst = [
            PlaneMut::from_slice(t0, size(0).0, size(0).0, size(0).1),
            PlaneMut::from_slice(t1, size(1).0, size(1).0, size(1).1),
            PlaneMut::from_slice(t2, size(2).0, size(2).0, size(2).1),
        ];
        let bit_depth = if P::BYTES == 1 { 8 } else { shape.bit_depth };
        let mut frame =
            scratch.prepare(params, shape.width, shape.height, shape.sub_x, shape.sub_y, bit_depth, shape.mono, shape.matrix_coefficients);
        frame.level = level;
        assert!(frame.fits(&src, &dst));
        // Raderna får göras i vilken ordning som helst.
        for luma_num in (0..frame.rows()).rev() {
            frame.apply_row(&src, &mut dst, luma_num);
        }
        target
    }

    /// 7.18.3 ord för ord ur standardens text, en punkt i taget och utan
    /// något gemensamt med koden ovan utom tabellen med normalfördelade tal.
    /// Planen har samma mått som i `run`, och det som ligger utanför det
    /// synliga får `UNTOUCHED`.
    fn by_the_text(p: &FilmGrainParams, source: &[Vec<i32>; 3], shape: &Shape) -> [Vec<i32>; 3] {
        fn round2(x: i32, n: i32) -> i32 {
            if n == 0 { x } else { (x + (1 << (n - 1))) >> n }
        }
        fn get_random_number(register: &mut i32, bits: i32) -> i32 {
            let r = *register;
            let bit = (r ^ (r >> 1) ^ (r >> 3) ^ (r >> 12)) & 1;
            let r = (r >> 1) | (bit << 15);
            *register = r;
            (r >> (16 - bits)) & ((1 << bits) - 1)
        }
        let (w, h) = (shape.width as i32, shape.height as i32);
        let (sub_x, sub_y) = (i32::from(shape.sub_x != 0), i32::from(shape.sub_y != 0));
        let bit_depth = i32::from(shape.bit_depth);
        let num_planes = if shape.mono { 1 } else { 3 };
        let stride = |plane: usize| shape.plane(plane).0;
        let mut out: [Vec<i32>; 3] = std::array::from_fn(|plane| vec![UNTOUCHED; source[plane].len()]);
        // Bilden kopieras först (7.18.2), och kornet läggs på kopian.
        for plane in 0..num_planes {
            let (px, py) = if plane > 0 { (sub_x, sub_y) } else { (0, 0) };
            for y in 0..((h + py) >> py) as usize {
                for x in 0..((w + px) >> px) as usize {
                    out[plane][y * stride(plane) + x] = source[plane][y * stride(plane) + x];
                }
            }
        }
        if !p.apply_grain {
            return out;
        }
        let grain_center = 128 << (bit_depth - 8);
        let grain_min = -grain_center;
        let grain_max = (256 << (bit_depth - 8)) - 1 - grain_center;
        let (num_y, num_cb, num_cr) = (i32::from(p.num_y_points), i32::from(p.num_cb_points), i32::from(p.num_cr_points));
        let from_luma = p.chroma_scaling_from_luma;
        let lag = i32::from(p.ar_coeff_lag);

        // 7.18.3.3
        let mut luma_grain = vec![[0i32; 82]; 73];
        let shift = 12 - bit_depth + i32::from(p.grain_scale_shift);
        let mut register = i32::from(p.grain_seed);
        for row in luma_grain.iter_mut() {
            for g in row.iter_mut() {
                let value = if num_y > 0 { i32::from(GAUSSIAN_SEQUENCE[get_random_number(&mut register, 11) as usize]) } else { 0 };
                *g = round2(value, shift);
            }
        }
        let shift = i32::from(p.ar_coeff_shift_minus_6) + 6;
        for y in 3..73i32 {
            for x in 3..82 - 3i32 {
                let (mut s, mut pos) = (0, 0);
                'taps: for delta_row in -lag..=0 {
                    for delta_col in -lag..=lag {
                        if delta_row == 0 && delta_col == 0 {
                            break 'taps;
                        }
                        let c = i32::from(p.ar_coeffs_y_plus_128[pos]) - 128;
                        s += luma_grain[(y + delta_row) as usize][(x + delta_col) as usize] * c;
                        pos += 1;
                    }
                }
                let g = &mut luma_grain[y as usize][x as usize];
                *g = (*g + round2(s, shift)).clamp(grain_min, grain_max);
            }
        }
        let chroma_w = if sub_x != 0 { 44 } else { 82 };
        let chroma_h = if sub_y != 0 { 38 } else { 73 };
        let mut cb_grain = vec![[0i32; 82]; 73];
        let mut cr_grain = vec![[0i32; 82]; 73];
        let shift = 12 - bit_depth + i32::from(p.grain_scale_shift);
        for (grain, seed, points) in [(&mut cb_grain, 0xb524, num_cb), (&mut cr_grain, 0x49d8, num_cr)] {
            let mut register = i32::from(p.grain_seed) ^ seed;
            for row in grain.iter_mut().take(chroma_h) {
                for g in row.iter_mut().take(chroma_w) {
                    let value = if points > 0 || from_luma { i32::from(GAUSSIAN_SEQUENCE[get_random_number(&mut register, 11) as usize]) } else { 0 };
                    *g = round2(value, shift);
                }
            }
        }
        let shift = i32::from(p.ar_coeff_shift_minus_6) + 6;
        for y in 3..chroma_h as i32 {
            for x in 3..chroma_w as i32 - 3 {
                let (mut s0, mut s1, mut pos) = (0, 0, 0);
                'taps: for delta_row in -lag..=0 {
                    for delta_col in -lag..=lag {
                        let c0 = i32::from(p.ar_coeffs_cb_plus_128[pos]) - 128;
                        let c1 = i32::from(p.ar_coeffs_cr_plus_128[pos]) - 128;
                        if delta_row == 0 && delta_col == 0 {
                            if num_y > 0 {
                                let mut luma = 0;
                                let luma_x = ((x - 3) << sub_x) + 3;
                                let luma_y = ((y - 3) << sub_y) + 3;
                                for i in 0..=sub_y {
                                    for j in 0..=sub_x {
                                        luma += luma_grain[(luma_y + i) as usize][(luma_x + j) as usize];
                                    }
                                }
                                luma = round2(luma, sub_x + sub_y);
                                s0 += luma * c0;
                                s1 += luma * c1;
                            }
                            break 'taps;
                        }
                        s0 += cb_grain[(y + delta_row) as usize][(x + delta_col) as usize] * c0;
                        s1 += cr_grain[(y + delta_row) as usize][(x + delta_col) as usize] * c1;
                        pos += 1;
                    }
                }
                let (y, x) = (y as usize, x as usize);
                cb_grain[y][x] = (cb_grain[y][x] + round2(s0, shift)).clamp(grain_min, grain_max);
                cr_grain[y][x] = (cr_grain[y][x] + round2(s1, shift)).clamp(grain_min, grain_max);
            }
        }

        // 7.18.3.4
        let point = |plane: usize, i: usize| -> (i32, i32) {
            if plane == 0 || from_luma {
                (i32::from(p.point_y_value[i]), i32::from(p.point_y_scaling[i]))
            } else if plane == 1 {
                (i32::from(p.point_cb_value[i]), i32::from(p.point_cb_scaling[i]))
            } else {
                (i32::from(p.point_cr_value[i]), i32::from(p.point_cr_scaling[i]))
            }
        };
        let mut scaling_lut = [[0i32; 256]; 3];
        for plane in 0..num_planes {
            let num_points = if plane == 0 || from_luma { num_y } else if plane == 1 { num_cb } else { num_cr } as usize;
            if num_points == 0 {
                continue;
            }
            for x in 0..point(plane, 0).0 {
                scaling_lut[plane][x as usize] = point(plane, 0).1;
            }
            for i in 0..num_points - 1 {
                let delta_y = point(plane, i + 1).1 - point(plane, i).1;
                let delta_x = point(plane, i + 1).0 - point(plane, i).0;
                let delta = delta_y * ((65536 + (delta_x >> 1)) / delta_x);
                for x in 0..delta_x {
                    let v = point(plane, i).1 + ((x * delta + 32768) >> 16);
                    scaling_lut[plane][(point(plane, i).0 + x) as usize] = v;
                }
            }
            for x in point(plane, num_points - 1).0..256 {
                scaling_lut[plane][x as usize] = point(plane, num_points - 1).1;
            }
        }
        let scale_lut = |plane: usize, index: i32| -> i32 {
            let shift = bit_depth - 8;
            let x = index >> shift;
            let rem = index - (x << shift);
            if bit_depth == 8 || x == 255 {
                scaling_lut[plane][x as usize]
            } else {
                let start = scaling_lut[plane][x as usize];
                let end = scaling_lut[plane][x as usize + 1];
                start + round2((end - start) * rem, shift)
            }
        };

        // 7.18.3.5: noiseStripe.
        let overlap = p.overlap_flag;
        let stripe_w = shape.width + 80;
        let mut noise_stripe: Vec<[Vec<Vec<i32>>; 3]> = Vec::new();
        let mut luma_num = 0;
        let mut y = 0;
        while y < (h + 1) / 2 {
            noise_stripe.push(std::array::from_fn(|_| vec![vec![0i32; stripe_w]; 34]));
            let stripe = noise_stripe.last_mut().unwrap();
            let mut register = i32::from(p.grain_seed);
            register ^= ((luma_num * 37 + 178) & 255) << 8;
            register ^= (luma_num * 173 + 105) & 255;
            let mut x = 0;
            while x < (w + 1) / 2 {
                let rand = get_random_number(&mut register, 8);
                let offset_x = rand >> 4;
                let offset_y = rand & 15;
                for plane in 0..num_planes {
                    let plane_sub_x = if plane > 0 { sub_x } else { 0 };
                    let plane_sub_y = if plane > 0 { sub_y } else { 0 };
                    let plane_offset_x = if plane_sub_x != 0 { 6 + offset_x } else { 9 + offset_x * 2 };
                    let plane_offset_y = if plane_sub_y != 0 { 6 + offset_y } else { 9 + offset_y * 2 };
                    for i in 0..34 >> plane_sub_y {
                        for j in 0..34 >> plane_sub_x {
                            let at = ((plane_offset_y + i) as usize, (plane_offset_x + j) as usize);
                            let mut g = match plane {
                                0 => luma_grain[at.0][at.1],
                                1 => cb_grain[at.0][at.1],
                                _ => cr_grain[at.0][at.1],
                            };
                            if plane_sub_x == 0 {
                                let to = &mut stripe[plane][i as usize][(x * 2 + j) as usize];
                                if j < 2 && overlap && x > 0 {
                                    let old = *to;
                                    g = if j == 0 { old * 27 + g * 17 } else { old * 17 + g * 27 };
                                    g = round2(g, 5).clamp(grain_min, grain_max);
                                }
                                *to = g;
                            } else {
                                let to = &mut stripe[plane][i as usize][(x + j) as usize];
                                if j == 0 && overlap && x > 0 {
                                    let old = *to;
                                    g = old * 23 + g * 22;
                                    g = round2(g, 5).clamp(grain_min, grain_max);
                                }
                                *to = g;
                            }
                        }
                    }
                }
                x += 16;
            }
            luma_num += 1;
            y += 16;
        }

        // noiseImage.
        let mut noise_image: [Vec<Vec<i32>>; 3] = std::array::from_fn(|_| vec![vec![0i32; shape.width]; shape.height]);
        for plane in 0..num_planes {
            let plane_sub_x = if plane > 0 { sub_x } else { 0 };
            let plane_sub_y = if plane > 0 { sub_y } else { 0 };
            for y in 0..(h + plane_sub_y) >> plane_sub_y {
                let luma_num = y >> (5 - plane_sub_y);
                let i = y - (luma_num << (5 - plane_sub_y));
                for x in 0..(w + plane_sub_x) >> plane_sub_x {
                    let mut g = noise_stripe[luma_num as usize][plane][i as usize][x as usize];
                    if plane_sub_y == 0 {
                        if i < 2 && luma_num > 0 && overlap {
                            let old = noise_stripe[luma_num as usize - 1][plane][i as usize + 32][x as usize];
                            g = if i == 0 { old * 27 + g * 17 } else { old * 17 + g * 27 };
                            g = round2(g, 5).clamp(grain_min, grain_max);
                        }
                    } else if i < 1 && luma_num > 0 && overlap {
                        let old = noise_stripe[luma_num as usize - 1][plane][i as usize + 16][x as usize];
                        g = old * 23 + g * 22;
                        g = round2(g, 5).clamp(grain_min, grain_max);
                    }
                    noise_image[plane][y as usize][x as usize] = g;
                }
            }
        }

        // Bruset läggs på.
        let (min_value, max_luma, max_chroma);
        if p.clip_to_restricted_range {
            min_value = 16 << (bit_depth - 8);
            max_luma = 235 << (bit_depth - 8);
            max_chroma = if shape.matrix_coefficients == MC_IDENTITY { max_luma } else { 240 << (bit_depth - 8) };
        } else {
            min_value = 0;
            max_luma = (256 << (bit_depth - 8)) - 1;
            max_chroma = max_luma;
        }
        let scaling_shift = i32::from(p.grain_scaling_minus_8) + 8;
        let clip1 = |x: i32| x.clamp(0, (1 << bit_depth) - 1);
        let out_y = |out: &[Vec<i32>; 3], y: i32, x: i32| out[0][y as usize * stride(0) + x as usize];
        if num_planes > 1 {
            for y in 0..(h + sub_y) >> sub_y {
                for x in 0..(w + sub_x) >> sub_x {
                    let luma_x = x << sub_x;
                    let luma_y = y << sub_y;
                    let luma_next_x = (luma_x + 1).min(w - 1);
                    let average_luma = if sub_x != 0 {
                        round2(out_y(&out, luma_y, luma_x) + out_y(&out, luma_y, luma_next_x), 1)
                    } else {
                        out_y(&out, luma_y, luma_x)
                    };
                    let planes = [
                        (1, num_cb, i32::from(p.cb_luma_mult), i32::from(p.cb_mult), i32::from(p.cb_offset)),
                        (2, num_cr, i32::from(p.cr_luma_mult), i32::from(p.cr_mult), i32::from(p.cr_offset)),
                    ];
                    for (plane, points, luma_mult, mult, offset) in planes {
                        if points > 0 || from_luma {
                            let at = y as usize * stride(plane) + x as usize;
                            let orig = out[plane][at];
                            let merged = if from_luma {
                                average_luma
                            } else {
                                let combined = average_luma * (luma_mult - 128) + orig * (mult - 128);
                                clip1((combined >> 6) + ((offset - 256) << (bit_depth - 8)))
                            };
                            let noise = noise_image[plane][y as usize][x as usize];
                            let noise = round2(scale_lut(plane, merged) * noise, scaling_shift);
                            out[plane][at] = (orig + noise).clamp(min_value, max_chroma);
                        }
                    }
                }
            }
        }
        for y in 0..h {
            for x in 0..w {
                let at = y as usize * stride(0) + x as usize;
                let orig = out[0][at];
                let noise = noise_image[0][y as usize][x as usize];
                let noise = round2(scale_lut(0, orig) * noise, scaling_shift);
                if num_y > 0 {
                    out[0][at] = (orig + noise).clamp(min_value, max_luma);
                }
            }
        }
        out
    }

    /// Bildstorlekar för proven: de minsta, kring rutornas och vektorernas
    /// gränser, udda mått, och ibland bredare än det som görs i ett svep.
    fn random_shape(rng: &mut Rng, bit_depth: u8, valid: bool) -> Shape {
        let around = [1usize, 2, 3, 15, 16, 17, 31, 32, 33, 34, 47, 63, 64, 65, 66, 95, 97, 129];
        let pick = |rng: &mut Rng| around[rng.below(around.len() as u32) as usize];
        let (mut width, mut height) = (pick(rng), pick(rng));
        match rng.below(16) {
            0 => width = CHUNK * BLOCK + pick(rng),
            1 => (width, height) = (2 * CHUNK * BLOCK + pick(rng), 33),
            2 => width += 300,
            _ => {}
        }
        let (sub_x, sub_y) = match rng.below(if valid { 3 } else { 4 }) {
            0 => (1, 1),
            1 => (1, 0),
            2 => (0, 0),
            _ => (0, 1),
        };
        Shape {
            width,
            height,
            sub_x,
            sub_y,
            bit_depth,
            mono: rng.below(8) == 0,
            matrix_coefficients: if rng.flag() { MC_IDENTITY } else { 2 },
            spare: rng.below(3) as usize,
        }
    }

    fn widen<P: Pixel>(image: &[Vec<P>; 3]) -> [Vec<i32>; 3] {
        std::array::from_fn(|plane| image[plane].iter().map(|p| p.to_i32()).collect())
    }

    fn like_the_text<P: Pixel>(bit_depth: u8, seed: u64, cases: usize) {
        let mut rng = Rng(seed);
        let mut scratch = GrainScratch::new();
        for case in 0..cases {
            let shape = random_shape(&mut rng, bit_depth, true);
            let params = random_params(&mut rng, true);
            let source = random_image::<P>(&mut rng, &shape, false);
            let expected = by_the_text(&params, &widen(&source), &shape);
            for level in cpu::all() {
                let got = widen(&run(level, &params, &source, &shape, &mut scratch));
                for plane in 0..3 {
                    if let Some(at) = (0..got[plane].len()).find(|&at| got[plane][at] != expected[plane][at]) {
                        let stride = shape.plane(plane).0;
                        panic!(
                            "fall {case}, {level:?}, plan {plane}, punkt ({}, {}): {} men texten ger {}\n{shape:?}\n{params:?}",
                            at % stride,
                            at / stride,
                            got[plane][at],
                            expected[plane][at]
                        );
                    }
                }
            }
        }
    }

    #[test]
    fn som_texten_med_8_bitar() {
        like_the_text::<u8>(8, 1, 300);
        like_the_text::<u16>(8, 2, 60);
    }

    #[test]
    fn som_texten_med_10_bitar() {
        like_the_text::<u16>(10, 3, 300);
    }

    #[test]
    fn som_texten_med_12_bitar() {
        like_the_text::<u16>(12, 4, 300);
    }

    /// Den bästa vägen ger samma bild som den enkla, också med parametrar
    /// och bildpunkter som ingen ström kan ha. Inget skrivs utanför det
    /// synliga, och ingenting ger panik.
    fn same_on_every_path<P: Pixel>(bit_depth: u8, seed: u64, cases: usize) {
        let mut rng = Rng(seed);
        let mut scratch = [GrainScratch::new(), GrainScratch::new()];
        for case in 0..cases {
            let valid = rng.flag();
            let shape = random_shape(&mut rng, bit_depth, valid);
            let params = random_params(&mut rng, valid);
            let source = random_image::<P>(&mut rng, &shape, !valid);
            let plain = run(Level::Plain, &params, &source, &shape, &mut scratch[0]);
            for level in cpu::all().skip(1) {
                let other = run(level, &params, &source, &shape, &mut scratch[1]);
                assert!(plain == other, "fall {case}: {level:?} ger en annan bild\n{shape:?}\n{params:?}");
            }
            for plane in 0..3 {
                let (w, h) = shape.plane(plane);
                let subs = if plane > 0 { (usize::from(shape.sub_x != 0), usize::from(shape.sub_y != 0)) } else { (0, 0) };
                let visible = (shape.width.div_ceil(1 << subs.0), shape.height.div_ceil(1 << subs.1));
                for at in 0..w * h {
                    if at % w >= visible.0 || at / w >= visible.1 {
                        assert_eq!(plain[plane][at].to_i32(), UNTOUCHED, "fall {case}: skrivet utanför det synliga, plan {plane}");
                    }
                }
            }
        }
    }

    #[test]
    fn alla_vagar_ger_samma_bild() {
        same_on_every_path::<u8>(8, 11, 400);
        same_on_every_path::<u16>(8, 12, 100);
        same_on_every_path::<u16>(10, 13, 400);
        same_on_every_path::<u16>(12, 14, 400);
    }

    #[test]
    fn plan_som_inte_ryms_ger_ingenting() {
        let params = FilmGrainParams { apply_grain: true, num_y_points: 1, ..Default::default() };
        let source = [vec![7u8; 64 * 64], vec![7u8; 32 * 32], vec![7u8; 32 * 32]];
        let src = [PlaneRef::from_slice(&source[0], 64, 64, 64), PlaneRef::from_slice(&source[1], 32, 32, 32), PlaneRef::from_slice(&source[2], 32, 32, 32)];
        // Det sista planet är en rad för kort.
        let mut target = [vec![1u8; 64 * 64], vec![1u8; 32 * 32], vec![1u8; 32 * 31]];
        let untouched = target.clone();
        let mut scratch = GrainScratch::new();
        {
            let [t0, t1, t2] = &mut target;
            let mut dst = [PlaneMut::from_slice(t0, 64, 64, 64), PlaneMut::from_slice(t1, 32, 32, 32), PlaneMut::from_slice(t2, 32, 32, 31)];
            apply_film_grain(&params, &src, &mut dst, 64, 64, 1, 1, 8, false, 2, &mut scratch);
            let frame = scratch.prepare(&params, 64, 64, 1, 1, 8, false, 2);
            assert!(!frame.fits(&src, &dst));
            frame.apply_row(&src, &mut dst, 0);
            // Tio bitar ryms inte i en byte.
            let frame = scratch.prepare(&params, 64, 64, 1, 1, 10, true, 2);
            assert!(!frame.fits(&src, &dst));
            frame.apply_row(&src, &mut dst, 0);
            // Och en rad utanför bilden finns inte.
            let frame = scratch.prepare(&params, 64, 64, 1, 1, 8, true, 2);
            assert!(frame.fits(&src, &dst));
            frame.apply_row(&src, &mut dst, 2);
            frame.apply_row(&src, &mut dst, usize::MAX);
        }
        assert!(target == untouched);
    }

    /// Längder kring vektorernas gränser, och några långa.
    fn lengths() -> impl Iterator<Item = usize> {
        (0..=70).chain([95, 96, 97, 127, 128, 129, 255, 256, 257, 1000])
    }

    /// Varje kärna för sig mot förlagan, med slumpade tal och ytterlägen.
    /// Proven är skrivna en gång: `kernels` säger vilka kärnor som finns.
    mod kernels {
        use super::*;

        /// (min, max) för bildpunkterna vid varje bitdjup, hela och snäva området.
        fn clips(bit_depth: u32) -> [(i16, i16); 3] {
            let s = bit_depth - 8;
            [(0, ((256 << s) - 1) as i16), (16 << s, 235 << s), (16 << s, 240 << s)]
        }

        fn grain_limits(bit_depth: u32) -> (i32, i32) {
            (-(128 << (bit_depth - 8)), (128 << (bit_depth - 8)) - 1)
        }

        fn random_lut(rng: &mut Rng) -> [u8; 256] {
            let mut lut = [0u8; 256];
            match rng.below(6) {
                0 => lut.fill(255),
                1 => lut.fill(0),
                2 => lut.iter_mut().enumerate().for_each(|(i, v)| *v = i as u8),
                _ => lut.iter_mut().for_each(|v| *v = rng.edgy(0, 255) as u8),
            }
            lut
        }

        type AddBytes = fn(&mut [u8], &[u8], &[u8], &[i16], &[u8; 256], u32, u8, u8) -> usize;

        pub fn add_noise_bytes(kernel: AddBytes, step: usize) {
            let mut rng = Rng(21);
            for len in lengths() {
                for round in 0..12 {
                    let lut = random_lut(&mut rng);
                    let scaling_shift = 8 + rng.below(4);
                    let mut scaling = [0u16; 4096];
                    expand_scaling(&mut scaling, &lut, 8, scaling_shift);
                    let (min, max) = clips(8)[rng.below(3) as usize];
                    let src: Vec<u8> = (0..len).map(|_| rng.edgy(0, 255) as u8).collect();
                    // Luma slår upp efter sig själv, färgen efter något annat. Varje
                    // värde ska förekomma på varje plats i vektorn.
                    let index: Vec<u8> = match round % 3 {
                        0 => src.clone(),
                        1 => (0..len).map(|i| (i * 7 + round) as u8).collect(),
                        _ => (0..len).map(|_| rng.edgy(0, 255) as u8).collect(),
                    };
                    // Mest brus som mallen kan ha, ibland vad som helst.
                    let wide = round % 4 == 3;
                    let noise: Vec<i16> = (0..len).map(|_| if wide { rng.edgy(-32768, 32767) } else { rng.edgy(-128, 127) } as i16).collect();
                    let mut expected = vec![0u8; len];
                    let mut scale = vec![0i16; len];
                    scale_by(&mut scale, &index, &scaling);
                    add_noise(&mut expected, &src, &scale, &noise, min, max);
                    let mut got = vec![0xa5u8; len];
                    let done = kernel(&mut got, &src, &index, &noise, &lut, SCALED - scaling_shift, min as u8, max as u8);
                    assert_eq!(done, len - len % step, "längd {len}");
                    assert_eq!(got[..done], expected[..done], "längd {len}, skift {scaling_shift}, klipp {min}..{max}");
                    assert!(got[done..].iter().all(|&v| v == 0xa5), "längd {len}: skrivet efter det som gjordes");
                }
            }
        }

        type AddWords = fn(&mut [u16], &[u16], &[i16], &[i16], i16, i16) -> usize;

        pub fn add_noise_words(kernel: AddWords, step: usize) {
            let mut rng = Rng(22);
            for len in lengths() {
                for round in 0..12 {
                    let bit_depth = [8, 10, 12][round % 3];
                    let (min, max) = clips(bit_depth)[rng.below(3) as usize];
                    let pixel_max = if round % 4 == 3 { 65535 } else { (1 << bit_depth) - 1 };
                    let src: Vec<u16> = (0..len).map(|_| rng.edgy(0, pixel_max) as u16).collect();
                    // Skalan är aldrig negativ: högst 255 << 7 i en riktig tabell.
                    let scale: Vec<i16> = (0..len).map(|_| rng.edgy(0, if round % 2 == 0 { 255 << 7 } else { 32767 }) as i16).collect();
                    let limits = if round % 4 == 2 { (-32768, 32767) } else { grain_limits(bit_depth) };
                    let noise: Vec<i16> = (0..len).map(|_| rng.edgy(limits.0, limits.1) as i16).collect();
                    let mut expected = vec![0u16; len];
                    add_noise(&mut expected, &src, &scale, &noise, min, max);
                    let mut got = vec![0xa5a5u16; len];
                    let done = kernel(&mut got, &src, &scale, &noise, min, max);
                    assert_eq!(done, len - len % step, "längd {len}");
                    assert_eq!(got[..done], expected[..done], "längd {len}, {bit_depth} bitar, klipp {min}..{max}");
                    assert!(got[done..].iter().all(|&v| v == 0xa5a5), "längd {len}: skrivet efter det som gjordes");
                }
            }
        }

        type BlendRows = fn(&mut [i16], &[i16], (i32, i32), (i32, i32)) -> usize;

        pub fn blend_rows(kernel: BlendRows, step: usize) {
            let mut rng = Rng(23);
            for len in lengths() {
                for round in 0..12 {
                    let bit_depth = [8, 10, 12][round % 3];
                    let limits = grain_limits(bit_depth);
                    let weights = [(27, 17), (17, 27), (23, 22)][rng.below(3) as usize];
                    // Brus inom bitdjupet, och ibland vad som helst.
                    let range = if round % 4 == 3 { (-32768, 32767) } else { limits };
                    let old: Vec<i16> = (0..len).map(|_| rng.edgy(range.0, range.1) as i16).collect();
                    let new: Vec<i16> = (0..len).map(|_| rng.edgy(range.0, range.1) as i16).collect();
                    let expected: Vec<i16> = old.iter().zip(&new).map(|(&old, &new)| blend(old, new, weights, limits)).collect();
                    let mut got = new.clone();
                    let done = kernel(&mut got, &old, weights, limits);
                    assert_eq!(done, len - len % step, "längd {len}");
                    assert_eq!(got[..done], expected[..done], "längd {len}, {bit_depth} bitar, vikter {weights:?}");
                    assert_eq!(got[done..], new[done..], "längd {len}: skrivet efter det som gjordes");
                }
            }
        }

        pub fn average<P: Pixel>(kernel: fn(&mut [P], &[P]) -> usize, step: usize) {
            let mut rng = Rng(24);
            let max = if P::BYTES == 1 { 255 } else { 65535 };
            for len in lengths() {
                // Udda bredd: den sista punkten har ingen granne.
                for odd in [0, 1] {
                    let luma: Vec<P> = (0..(2 * len).saturating_sub(odd)).map(|_| P::from_i32(rng.edgy(0, max))).collect();
                    let mut expected = vec![P::default(); len];
                    average_luma(&mut expected, &luma, Level::Plain);
                    let mut got = vec![P::from_i32(0xa5); len];
                    let done = kernel(&mut got, &luma);
                    assert_eq!(done, luma.len() / 2 - luma.len() / 2 % step, "längd {len}");
                    assert_eq!(got[..done], expected[..done], "längd {len}");
                    assert!(got[done..].iter().all(|&v| v == P::from_i32(0xa5)), "längd {len}: skrivet efter det som gjordes");
                }
            }
        }

        type NoiseRow = fn(&mut [i16], &[i16], &[usize], usize, bool, bool, (i32, i32));

        pub fn noise_rows(wide: NoiseRow, narrow: NoiseRow) {
            let mut rng = Rng(25);
            for round in 0..400 {
                let bit_depth = [8, 10, 12][round % 3];
                let limits = grain_limits(bit_depth);
                let range = if round % 5 == 4 { (-32768, 32767) } else { limits };
                let grain: Vec<i16> = (0..GRAIN_W * GRAIN_H).map(|_| rng.edgy(range.0, range.1) as i16).collect();
                let sub_x = round % 2;
                let sub_y = (round / 2) % 2;
                let count = 1 + rng.below(CHUNK as u32) as usize;
                // Rutan till vänster först, och sedan de som görs.
                let starts: Vec<usize> = (0..=count)
                    .map(|_| plane_offset(rng.edgy(0, 15) as usize, sub_y) * GRAIN_W + plane_offset(rng.edgy(0, 15) as usize, sub_x))
                    .collect();
                // Den sista raden som läses är den som blandas in i raden nedanför.
                let row = rng.edgy(0, (34 >> sub_y) - 1) as usize;
                let (overlap, leftmost) = (rng.below(4) != 0, rng.flag());
                let mut expected = vec![0x5a5ai16; CHUNK * BLOCK];
                let mut got = expected.clone();
                if sub_x != 0 {
                    noise_row::<{ BLOCK / 2 }>(&mut expected, &grain, &starts, row * GRAIN_W, overlap, leftmost, limits);
                    narrow(&mut got, &grain, &starts, row * GRAIN_W, overlap, leftmost, limits);
                } else {
                    noise_row::<BLOCK>(&mut expected, &grain, &starts, row * GRAIN_W, overlap, leftmost, limits);
                    wide(&mut got, &grain, &starts, row * GRAIN_W, overlap, leftmost, limits);
                }
                assert!(got == expected, "omgång {round}: {count} rutor, rad {row}, överlapp {overlap}, längst till vänster {leftmost}");
            }
        }
    }

    /// Alla kärnor i modulen `$k` mot förlagan.
    #[cfg(target_arch = "x86_64")]
    macro_rules! x86_kernels {
        ($k:ident) => {{
            kernels::add_noise_bytes(
                |dst, src, index, noise, lut, up, min, max| unsafe { $k::add_noise_bytes(dst, src, index, noise, &Folded::new(lut), up, min, max) },
                32,
            );
            kernels::add_noise_words(|dst, src, scale, noise, min, max| unsafe { $k::add_noise_words(dst, src, scale, noise, min, max) }, 16);
            kernels::blend_rows(|noise, old, weights, limits| unsafe { $k::blend_rows(noise, old, weights, limits) }, 16);
            kernels::average::<u8>(|average, luma| unsafe { $k::average_bytes(average, luma) }, 32);
            kernels::average::<u16>(|average, luma| unsafe { $k::average_words(average, luma) }, 16);
            kernels::noise_rows(
                |noise, grain, starts, down, overlap, leftmost, limits| unsafe { $k::noise_row::<BLOCK>(noise, grain, starts, down, overlap, leftmost, limits) },
                |noise, grain, starts, down, overlap, leftmost, limits| unsafe {
                    $k::noise_row::<{ BLOCK / 2 }>(noise, grain, starts, down, overlap, leftmost, limits)
                },
            );
        }};
    }

    #[cfg(target_arch = "x86_64")]
    #[test]
    fn karnorna_for_x86_ger_samma_tal_som_forlagan() {
        for level in cpu::all() {
            // SAFETY (alla anrop i `x86_kernels`): vägen kommer ur `cpu::all`.
            cpu::on_x86!(level, k => x86_kernels!(k));
        }
    }

    #[cfg(target_arch = "aarch64")]
    #[test]
    fn karnorna_for_neon_ger_samma_tal_som_forlagan() {
        // SAFETY (alla anrop nedan): NEON finns på alla aarch64.
        kernels::add_noise_bytes(|dst, src, index, noise, lut, up, min, max| unsafe { neon::add_noise_bytes(dst, src, index, noise, lut, up, min, max) }, 16);
        kernels::add_noise_words(|dst, src, scale, noise, min, max| unsafe { neon::add_noise_words(dst, src, scale, noise, min, max) }, 8);
        kernels::blend_rows(|noise, old, weights, limits| unsafe { neon::blend_rows(noise, old, weights, limits) }, 8);
        kernels::average::<u8>(|average, luma| unsafe { neon::average_bytes(average, luma) }, 16);
        kernels::average::<u16>(|average, luma| unsafe { neon::average_words(average, luma) }, 8);
        kernels::noise_rows(
            |noise, grain, starts, down, overlap, leftmost, limits| unsafe { neon::noise_row::<BLOCK>(noise, grain, starts, down, overlap, leftmost, limits) },
            |noise, grain, starts, down, overlap, leftmost, limits| unsafe {
                neon::noise_row::<{ BLOCK / 2 }>(noise, grain, starts, down, overlap, leftmost, limits)
            },
        );
    }

    /// Filtret över mallen, skrivet rad för rad, mot standardens slingor.
    #[test]
    fn mallens_filter_som_texten() {
        let mut rng = Rng(31);
        for round in 0..200 {
            let bit_depth = [8, 10, 12][round % 3];
            let limits = (-(128 << (bit_depth - 8)), (128 << (bit_depth - 8)) - 1);
            let (sub_x, sub_y) = (round % 2, (round / 2) % 2);
            let (width, height) = (if sub_x != 0 { 44 } else { GRAIN_W }, if sub_y != 0 { 38 } else { GRAIN_H });
            let lag = rng.below(4) as usize;
            let shift = 6 + rng.below(4);
            let wild = rng.below(3) == 0;
            let coeffs: Vec<u8> = (0..25).map(|_| if wild { rng.edgy(0, 255) } else { rng.edgy(108, 148) } as u8).collect();
            let noise = |rng: &mut Rng| -> Box<Grain> {
                let mut grain = Box::new([[0i16; GRAIN_W]; GRAIN_H]);
                grain.iter_mut().flatten().for_each(|g| *g = rng.edgy(limits.0, limits.1) as i16);
                grain
            };
            let start = noise(&mut rng);
            let luma_grain = noise(&mut rng);
            let luma = (round % 3 != 0).then_some((&*luma_grain, sub_x, sub_y));

            // 7.18.3.3, en punkt i taget.
            let mut expected = start.clone();
            for y in 3..height {
                for x in 3..width - 3 {
                    let (mut sum, mut pos) = (0i32, 0);
                    'taps: for delta_row in 0..=lag {
                        for delta_col in 0..=2 * lag {
                            if delta_row == lag && delta_col == lag {
                                break 'taps;
                            }
                            sum += i32::from(expected[y + delta_row - lag][x + delta_col - lag]) * (i32::from(coeffs[pos]) - 128);
                            pos += 1;
                        }
                    }
                    if let Some((luma, sub_x, sub_y)) = luma {
                        let mut total = 0;
                        for i in 0..=sub_y {
                            for j in 0..=sub_x {
                                total += i32::from(luma[((y - 3) << sub_y) + 3 + i][((x - 3) << sub_x) + 3 + j]);
                            }
                        }
                        sum += round2(total, (sub_x + sub_y) as u32) * (i32::from(coeffs[pos]) - 128);
                    }
                    expected[y][x] = (i32::from(expected[y][x]) + round2(sum, shift)).clamp(limits.0, limits.1) as i16;
                }
            }
            for level in cpu::all() {
                let mut got = start.clone();
                auto_regression(&mut got, width, height, &coeffs, lag, shift, luma, limits, level);
                assert!(got == expected, "omgång {round}, {level:?}: lag {lag}, skift {shift}, {width}x{height}");
            }
        }
    }

    #[test]
    fn blandningen_for_fargen_lika_pa_alla_vagar() {
        let mut rng = Rng(32);
        for len in lengths() {
            for round in 0..6 {
                let bit_depth = [8, 10, 12][round % 3];
                let pixel_max = (1 << bit_depth) - 1;
                let mix = ChromaMix { luma_mult: rng.edgy(-128, 127), mult: rng.edgy(-128, 127), offset: rng.edgy(-256, 255) << (bit_depth - 8) };
                let luma: Vec<u16> = (0..len).map(|_| rng.edgy(0, 65535) as u16).collect();
                let src: Vec<u16> = (0..len).map(|_| rng.edgy(0, 65535) as u16).collect();
                let mut expected = luma.clone();
                mix_index_row(&mut expected, &src, mix, pixel_max);
                for level in cpu::all() {
                    let mut got = luma.clone();
                    mix_index(&mut got, &src, mix, pixel_max, level);
                    assert_eq!(got, expected);
                }
                if bit_depth == 8 {
                    let (luma, src): (Vec<u8>, Vec<u8>) = (luma.iter().map(|&v| v as u8).collect(), src.iter().map(|&v| v as u8).collect());
                    let mut expected = luma.clone();
                    mix_index_row(&mut expected, &src, mix, pixel_max);
                    for level in cpu::all() {
                        let mut got = luma.clone();
                        mix_index(&mut got, &src, mix, pixel_max, level);
                        assert_eq!(got, expected);
                    }
                }
            }
        }
    }

    /// Hur lång tid en bild om 1920x1080 tar, på den bästa vägen och den
    /// enkla, och hur lång tid det tar att bara kopiera bilden. Kör med
    /// `cargo test --release grain::tests::fart -- --ignored --nocapture`.
    #[test]
    #[ignore]
    fn fart() {
        fn time<P: Pixel>(sub: u8, bit_depth: u8, weights: (u8, u8, u16), level: Option<Level>) {
            // Korn som kodarna brukar göra det: alla plan, det största filtret.
            let mut params = FilmGrainParams {
                apply_grain: true,
                num_y_points: 2,
                num_cb_points: 1,
                num_cr_points: 1,
                grain_scaling_minus_8: 3,
                ar_coeff_lag: 3,
                ar_coeff_shift_minus_6: 1,
                ar_coeffs_y_plus_128: [126; 24],
                ar_coeffs_cb_plus_128: [129; 25],
                ar_coeffs_cr_plus_128: [127; 25],
                cb_mult: weights.0,
                cb_luma_mult: weights.1,
                cb_offset: weights.2,
                cr_mult: weights.0,
                cr_luma_mult: weights.1,
                cr_offset: weights.2,
                overlap_flag: true,
                ..Default::default()
            };
            (params.point_y_value[1], params.point_y_scaling[0], params.point_y_scaling[1]) = (255, 40, 90);
            (params.point_cb_scaling[0], params.point_cr_scaling[0]) = (60, 60);
            if level.is_none() {
                // Utan punkter får inget plan korn, och bilden kopieras.
                (params.num_y_points, params.num_cb_points, params.num_cr_points) = (0, 0, 0);
            }
            let (width, height) = (1920, 1080);
            let chroma = (width >> sub, height >> sub);
            let sizes = [(width, height), chroma, chroma];
            // En mjuk bild med lite brus, som sällan når ytterlägena.
            let mut state = 1u32;
            let source: [Vec<P>; 3] = sizes.map(|(w, h)| {
                (0..w * h)
                    .map(|i| {
                        state = state.wrapping_mul(1664525).wrapping_add(1013904223);
                        let level = (i % w * 3 + i / w * 2) % 160 + 40 + (state >> 29) as usize;
                        P::from_i32((level << (bit_depth - 8)) as i32)
                    })
                    .collect()
            });
            let mut target: [Vec<P>; 3] = sizes.map(|(w, h)| vec![P::default(); w * h]);
            let src: [PlaneRef<P>; 3] = std::array::from_fn(|plane| PlaneRef::from_slice(&source[plane], sizes[plane].0, sizes[plane].0, sizes[plane].1));
            let [t0, t1, t2] = &mut target;
            let mut dst = [
                PlaneMut::from_slice(t0, sizes[0].0, sizes[0].0, sizes[0].1),
                PlaneMut::from_slice(t1, sizes[1].0, sizes[1].0, sizes[1].1),
                PlaneMut::from_slice(t2, sizes[2].0, sizes[2].0, sizes[2].1),
            ];
            let mut scratch = GrainScratch::new();
            let mut best = std::time::Duration::MAX;
            for frame in 0..40 {
                // Nytt frö till varje bild, som i en riktig ström: då görs
                // mallarna om varje gång.
                params.grain_seed = 1 + frame * 77;
                let start = std::time::Instant::now();
                let mut frame = scratch.prepare(&params, width, height, sub, sub, bit_depth, false, 2);
                frame.level = level.unwrap_or(Level::Plain);
                for luma_num in 0..frame.rows() {
                    frame.apply_row(&src, &mut dst, luma_num);
                }
                best = best.min(start.elapsed());
            }
            let way = level.map_or("bara kopia".to_string(), |level| format!("{level:?}"));
            println!("{bit_depth} bitar, färgen förminskad {sub}, vikter {weights:?}, {way}: {best:?}");
        }
        for weights in [(128, 192, 256), (140, 180, 250)] {
            for level in [Some(cpu::best()), Some(Level::Plain), None] {
                time::<u8>(1, 8, weights, level);
                time::<u16>(1, 10, weights, level);
                time::<u16>(0, 10, weights, level);
            }
        }
    }
}
