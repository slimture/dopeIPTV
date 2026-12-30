//! Warped prediction: the block is fetched through an affine mapping
//! instead of a pure translation. 7.11.3.5 to 7.11.3.8 of the standard.
use super::consts::*;
use super::cpu::Level;
use super::inter::Way;
use super::plane::{Pixel, PlaneRef};
use super::tables::*;
use super::types::Mv;

#[cfg(target_arch = "x86_64")]
#[path = "warp_x86.rs"]
mod x86;
/// `x86` for processors without AVX2, see build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/warp_sse.rs"));
}

#[cfg(target_arch = "aarch64")]
#[path = "warp_neon.rs"]
mod neon;

/// What setup shear gives (7.11.3.6): the mapping as two shears.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(super) struct Shear {
    /// warpValid.
    pub valid: bool,
    pub alpha: i32,
    pub beta: i32,
    pub gamma: i32,
    pub delta: i32,
}

/// Round2Signed.
fn round2_signed(x: i128, n: u32) -> i128 {
    let half = (1i128 << n) >> 1;
    if x >= 0 { (x + half) >> n } else { -((-x + half) >> n) }
}

/// 7.11.3.7. Returns (divShift, divFactor). `d` must not be zero: FloorLog2 is
/// not defined there.
fn resolve_divisor(d: i64) -> (u32, i64) {
    let abs = d.unsigned_abs();
    let n = 63 - abs.leading_zeros();
    let e = abs - (1u64 << n);
    let bits = DIV_LUT_BITS as u32;
    let f = if n > bits { (e + ((1u64 << (n - bits)) >> 1)) >> (n - bits) } else { e << (bits - n) };
    let factor = i64::from(DIV_LUT[f as usize]);
    (n + DIV_LUT_PREC_BITS as u32, if d < 0 { -factor } else { factor })
}

/// 7.11.3.6. Computes with wide numbers, so that no value of the parameters can
/// overflow. warpParams[ 2 ] equal to zero cannot be divided by and gives
/// an invalid mapping (it cannot come from a stream).
pub(super) fn setup_shear(warp_params: &[i32; 6]) -> Shear {
    if warp_params[2] == 0 {
        return Shear::default();
    }
    let p = warp_params.map(i128::from);
    let one = 1i128 << WARPEDMODEL_PREC_BITS;
    let alpha0 = (p[2] - one).clamp(-32768, 32767);
    let beta0 = p[3].clamp(-32768, 32767);
    let (div_shift, div_factor) = resolve_divisor(i64::from(warp_params[2]));
    let div_factor = i128::from(div_factor);
    let v = p[4] << WARPEDMODEL_PREC_BITS;
    let gamma0 = round2_signed(v * div_factor, div_shift).clamp(-32768, 32767);
    let w = p[3] * p[4];
    let delta0 = (p[5] - round2_signed(w * div_factor, div_shift) - one).clamp(-32768, 32767);
    let reduce = |value: i128| {
        let bits = WARP_PARAM_REDUCE_BITS as u32;
        (round2_signed(value, bits) << bits) as i32
    };
    let (alpha, beta, gamma, delta) = (reduce(alpha0), reduce(beta0), reduce(gamma0), reduce(delta0));
    let limit = 1 << WARPEDMODEL_PREC_BITS;
    let valid = 4 * alpha.abs() + 7 * beta.abs() < limit && 4 * gamma.abs() + 4 * delta.abs() < limit;
    Shear { valid, alpha, beta, gamma, delta }
}

/// No candidate from "find warp samples" can be this far from the center of the block, in
/// eighths of a pixel: the neighbors reach at most 132 pixels away.
const SAMPLE_LIMIT: i64 = 1 << 14;

/// ls_product in 7.11.3.8.
fn ls_product(a: i64, b: i64) -> i64 {
    ((a * b) >> 2) + (a + b)
}

/// 7.11.3.8. Returns LocalWarpParams, or `None` when LocalValid is 0.
/// `cand_list` is the first NumSamples rows of CandList, and `mv` is
/// Mv[ 0 ] of the block.
///
/// Candidates further away than `SAMPLE_LIMIT` cannot come from
/// the search in the standard; `None` is then returned, so that the numbers here always fit.
pub(super) fn warp_estimation(mi_row: usize, mi_col: usize, mi_size: u8, mv: Mv, cand_list: &[[i32; 4]]) -> Option<[i32; 6]> {
    let bsize = usize::from(mi_size).min(BLOCK_SIZES - 1);
    let mut a = [[0i64; 2]; 2];
    let mut bx = [0i64; 2];
    let mut by = [0i64; 2];
    let w4 = i64::from(NUM_4X4_BLOCKS_WIDE[bsize]);
    let h4 = i64::from(NUM_4X4_BLOCKS_HIGH[bsize]);
    let mid_y = mi_row.min(1 << 20) as i64 * 4 + h4 * 2 - 1;
    let mid_x = mi_col.min(1 << 20) as i64 * 4 + w4 * 2 - 1;
    let suy = mid_y * 8;
    let sux = mid_x * 8;
    let duy = suy + i64::from(mv[0]);
    let dux = sux + i64::from(mv[1]);
    for cand in cand_list.iter().take(LEAST_SQUARES_SAMPLES_MAX) {
        let sy = i64::from(cand[0]) - suy;
        let sx = i64::from(cand[1]) - sux;
        let dy = i64::from(cand[2]) - duy;
        let dx = i64::from(cand[3]) - dux;
        if (sx - dx).abs() < i64::from(LS_MV_MAX) && (sy - dy).abs() < i64::from(LS_MV_MAX) {
            if sx.abs() > SAMPLE_LIMIT || sy.abs() > SAMPLE_LIMIT {
                return None;
            }
            a[0][0] += ls_product(sx, sx) + 8;
            a[0][1] += ls_product(sx, sy) + 4;
            a[1][1] += ls_product(sy, sy) + 8;
            bx[0] += ls_product(sx, dx) + 8;
            bx[1] += ls_product(sy, dx) + 4;
            by[0] += ls_product(sx, dy) + 4;
            by[1] += ls_product(sy, dy) + 8;
        }
    }
    let det = a[0][0] * a[1][1] - a[0][1] * a[0][1];
    if det == 0 {
        return None;
    }
    let (div_shift, div_factor) = resolve_divisor(det);
    let mut div_shift = div_shift as i32 - WARPEDMODEL_PREC_BITS;
    let mut div_factor = i128::from(div_factor);
    if div_shift < 0 {
        div_factor <<= -div_shift;
        div_shift = 0;
    }
    let divide = |v: i64| round2_signed(i128::from(v) * div_factor, div_shift as u32);
    let one = 1i128 << WARPEDMODEL_PREC_BITS;
    let clamp = i128::from(WARPEDMODEL_NONDIAGAFFINE_CLAMP);
    let nondiag = |v: i64| divide(v).clamp(-clamp + 1, clamp - 1) as i64;
    let diag = |v: i64| divide(v).clamp(one - clamp + 1, one + clamp - 1) as i64;

    let mut params = [0i64; 6];
    params[2] = diag(a[1][1] * bx[0] - a[0][1] * bx[1]);
    params[3] = nondiag(-a[0][1] * bx[0] + a[0][0] * bx[1]);
    params[4] = nondiag(a[1][1] * by[0] - a[0][1] * by[1]);
    params[5] = diag(-a[0][1] * by[0] + a[0][0] * by[1]);

    let one = 1i64 << WARPEDMODEL_PREC_BITS;
    let mvx = i64::from(mv[1]);
    let mvy = i64::from(mv[0]);
    let vx = mvx * (1 << (WARPEDMODEL_PREC_BITS - 3)) - (mid_x * (params[2] - one) + mid_y * params[3]);
    let vy = mvy * (1 << (WARPEDMODEL_PREC_BITS - 3)) - (mid_x * params[4] + mid_y * (params[5] - one));
    let trans = i64::from(WARPEDMODEL_TRANS_CLAMP);
    params[0] = vx.clamp(-trans, trans - 1);
    params[1] = vy.clamp(-trans, trans - 1);
    Some(params.map(|v| v as i32))
}

/// Where in the reference an 8x8 piece ends up (the start of 7.11.3.5): the integer part
/// and the fraction of the position of the center, horizontally and vertically.
#[derive(Clone, Copy)]
pub(super) struct WarpTarget {
    pub ix4: i64,
    pub sx4: i32,
    pub iy4: i64,
    pub sy4: i32,
}

/// `x` and `y` are the top left corner of the block in the plane, `i8` and `j8` the place
/// of the piece in the block, and `sub_x` and `sub_y` the subsampling of the plane. Wide
/// numbers, so that no parameters can overflow.
pub(super) fn warp_target(warp_params: &[i32; 6], sub_x: u32, sub_y: u32, x: i32, y: i32, i8: usize, j8: usize) -> WarpTarget {
    // Numbers this large do not exist in a real stream; below them 64 bits are enough.
    const SMALL: i32 = 1 << 20;
    if x.unsigned_abs() <= SMALL as u32 && y.unsigned_abs() <= SMALL as u32 {
        let p = warp_params.map(i64::from);
        let src_x = (i64::from(x) + (j8 as i64 & 0xffff) * 8 + 4) << (sub_x & 1);
        let src_y = (i64::from(y) + (i8 as i64 & 0xffff) * 8 + 4) << (sub_y & 1);
        let x4 = (p[2] * src_x + p[3] * src_y + p[0]) >> (sub_x & 1);
        let y4 = (p[4] * src_x + p[5] * src_y + p[1]) >> (sub_y & 1);
        let mask = (1i64 << WARPEDMODEL_PREC_BITS) - 1;
        let whole = |v: i64| (v >> WARPEDMODEL_PREC_BITS).clamp(i64::from(i32::MIN), i64::from(i32::MAX));
        return WarpTarget { ix4: whole(x4), sx4: (x4 & mask) as i32, iy4: whole(y4), sy4: (y4 & mask) as i32 };
    }
    let p = warp_params.map(i128::from);
    let src_x = (i128::from(x) + (j8 as i128 & 0xffff) * 8 + 4) << (sub_x & 1);
    let src_y = (i128::from(y) + (i8 as i128 & 0xffff) * 8 + 4) << (sub_y & 1);
    let dst_x = p[2] * src_x + p[3] * src_y + p[0];
    let dst_y = p[4] * src_x + p[5] * src_y + p[1];
    let x4 = dst_x >> (sub_x & 1);
    let y4 = dst_y >> (sub_y & 1);
    let mask = (1i128 << WARPEDMODEL_PREC_BITS) - 1;
    let whole = |v: i128| (v >> WARPEDMODEL_PREC_BITS).clamp(i128::from(i32::MIN), i128::from(i32::MAX)) as i64;
    WarpTarget { ix4: whole(x4), sx4: (x4 & mask) as i32, iy4: whole(y4), sy4: (y4 & mask) as i32 }
}

/// The number of rows below `iy4` that 7.11.3.5 reads, before they are clipped to the plane.
pub(super) const WARP_ROWS_BELOW: i64 = 7;

/// 7.11.3.5: a piece of at most 8x8 pixels of `pred`, which is `w` wide.
///
/// `shear` must be valid (warpValid), otherwise the filter index can end up
/// outside the table; nothing is then done. `last_x` and `last_y` must lie in
/// the plane, and `x`, `y` and the dimensions must be what the plane can hold.
#[allow(clippy::too_many_arguments)]
pub(super) fn block_warp<P: Pixel>(
    src: &PlaneRef<'_, P>,
    last_x: i32,
    last_y: i32,
    warp_params: &[i32; 6],
    shear: &Shear,
    sub_x: u32,
    sub_y: u32,
    x: i32,
    y: i32,
    i8: usize,
    j8: usize,
    w: usize,
    h: usize,
    round0: u32,
    round1: u32,
    pred: &mut [i32],
) {
    if !shear.valid || i8 * 8 >= h || j8 * 8 >= w {
        return;
    }
    let target = warp_target(warp_params, sub_x, sub_y, x, y, i8, j8);
    // Everything outside the plane is clipped to the edge, so the center never needs to be
    // further away than that: the result is the same.
    let ix4 = target.ix4.clamp(-8, i64::from(last_x) + 8) as i32;
    let iy4 = target.iy4.clamp(-8, i64::from(last_y) + 8) as i32;
    let Shear { alpha, beta, gamma, delta, .. } = *shear;
    let half0 = (1 << round0) >> 1;
    let half1 = (1 << round1) >> 1;
    let diff_half = 1 << (WARPEDDIFF_PREC_BITS - 1);

    let mut intermediate = [[0i32; 8]; 15];
    let inside = ix4 - 7 >= 0 && ix4 + 7 <= last_x;
    let mut edge = [P::default(); 15];
    for (row, i1) in intermediate.iter_mut().zip(-7i32..8) {
        let line = src.row((iy4 + i1).clamp(0, last_y) as usize);
        let taps: &[P] = if inside {
            &line[(ix4 - 7) as usize..(ix4 + 8) as usize]
        } else {
            for (k, e) in edge.iter_mut().enumerate() {
                *e = line[(ix4 - 7 + k as i32).clamp(0, last_x) as usize];
            }
            &edge
        };
        for (k, (out, i2)) in row.iter_mut().zip(-4i32..4).enumerate() {
            let sx = target.sx4.wrapping_add(alpha.wrapping_mul(i2)).wrapping_add(beta.wrapping_mul(i1));
            let offs = (sx.wrapping_add(diff_half) >> WARPEDDIFF_PREC_BITS).wrapping_add(WARPEDPIXEL_PREC_SHIFTS);
            let Some(filter) = WARPED_FILTERS.get(offs as usize) else { return };
            let mut sum = 0;
            for (coef, sample) in filter.iter().zip(&taps[k..k + 8]) {
                sum += i32::from(*coef) * sample.to_i32();
            }
            *out = (sum + half0) >> round0;
        }
    }

    let rows = (h - i8 * 8).min(8);
    let cols = (w - j8 * 8).min(8);
    for r in 0..rows {
        let i1 = r as i32 - 4;
        let at = (i8 * 8 + r) * w + j8 * 8;
        for (c, out) in pred[at..at + cols].iter_mut().enumerate() {
            let i2 = c as i32 - 4;
            let sy = target.sy4.wrapping_add(gamma.wrapping_mul(i2)).wrapping_add(delta.wrapping_mul(i1));
            let offs = (sy.wrapping_add(diff_half) >> WARPEDDIFF_PREC_BITS).wrapping_add(WARPEDPIXEL_PREC_SHIFTS);
            let Some(filter) = WARPED_FILTERS.get(offs as usize) else { return };
            let mut sum = 0;
            for (coef, line) in filter.iter().zip(&intermediate[r..r + 8]) {
                sum += i32::from(*coef) * line[c];
            }
            *out = (sum + half1) >> round1;
        }
    }
}

/// Warped_Filters with 16 bits per tap for the kernels that multiply two 16-bit
/// numbers at a time. The 193 filters are followed by zeros up to 256, so that
/// a number in a byte never ends up outside.
#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
static WARP_WORDS: [[i16; 8]; 256] = {
    let mut table = [[0i16; 8]; 256];
    let mut i = 0;
    while i < WARPED_FILTERS.len() {
        let mut t = 0;
        while t < 8 {
            table[i][t] = WARPED_FILTERS[i][t] as i16;
            t += 1;
        }
        i += 1;
    }
    table
};

/// The order of the taps in `WARP_BYTES`. The two large taps are always
/// next to each other in the filter; here they end up in different pairs, so that a pair
/// times two bytes fits in 16 bits.
#[cfg(target_arch = "x86_64")]
const BYTE_ORDER: [usize; 8] = [0, 2, 1, 3, 4, 6, 5, 7];

/// The middle of what a filter times eight bytes can give: the sum is shifted down
/// by this much to fit in 16 bits.
#[cfg(target_arch = "x86_64")]
const BYTE_SUM_MID: i32 = 1 << 14;

/// Warped_Filters as eight bytes in a row in the order `BYTE_ORDER`, with zeros
/// after the 193 filters as in `WARP_WORDS`. That the numbers fit is checked when
/// the table is built.
#[cfg(target_arch = "x86_64")]
static WARP_BYTES: [i64; 256] = {
    let mut table = [0i64; 256];
    let mut i = 0;
    while i < WARPED_FILTERS.len() {
        let mut bytes = [0u8; 8];
        let (mut high, mut low, mut sum) = (0, 0, 0);
        let mut pair = 0;
        while pair < 4 {
            let (mut pair_high, mut pair_low) = (0, 0);
            let mut t = 2 * pair;
            while t < 2 * pair + 2 {
                let tap = WARPED_FILTERS[i][BYTE_ORDER[t]];
                bytes[t] = tap as u8;
                if tap > 0 {
                    pair_high += 255 * tap as i32;
                } else {
                    pair_low += 255 * tap as i32;
                }
                sum += tap as i32;
                t += 1;
            }
            assert!(pair_high <= i16::MAX as i32 && pair_low >= i16::MIN as i32);
            high += pair_high;
            low += pair_low;
            pair += 1;
        }
        assert!(sum == 128 && high + 4 - BYTE_SUM_MID <= i16::MAX as i32 && low + 4 - BYTE_SUM_MID >= i16::MIN as i32);
        table[i] = i64::from_le_bytes(bytes);
        i += 1;
    }
    table
};

/// The fifteen pixels of the row around `ix4` when some of them lie outside the plane:
/// the positions are clipped to 0..=last_x. For the handwritten kernels.
#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
#[cold]
#[inline(never)]
fn edge_row<P: Pixel>(line: &[P], ix4: i32, last_x: i32) -> [P; 15] {
    let mut edge = [P::default(); 15];
    for (k, e) in edge.iter_mut().enumerate() {
        *e = line[(ix4 - 7 + k as i32).clamp(0, last_x) as usize];
    }
    edge
}

/// The shear is as small as 7.11.3.6 requires, so that all indexes into
/// Warped_Filters fit in the table and no position overflows. This holds for
/// everything that `setup_shear` calls valid; the handwritten kernels compute
/// without checking each index and run only when this holds.
fn shear_fits(shear: &Shear) -> bool {
    let limit = 1i64 << WARPEDMODEL_PREC_BITS;
    let abs = |v: i32| i64::from(v).abs();
    shear.valid && 4 * abs(shear.alpha) + 7 * abs(shear.beta) < limit && 4 * abs(shear.gamma) + 4 * abs(shear.delta) < limit
}

/// 7.11.3.5 for the whole block of `w` by `h` pixels, one 8x8 piece at a time.
/// `pred` (row by row, `w` wide) becomes preds[] minus `bias`, in 16 bits: the
/// numbers fit there (the test `forutsagelsen_ryms_i_16_bitar` in inter.rs). If
/// `shear` is invalid nothing is done, as in `block_warp`.
#[allow(clippy::too_many_arguments)]
pub(super) fn warp_block<P: Pixel>(
    way: Way,
    src: &PlaneRef<'_, P>,
    last_x: i32,
    last_y: i32,
    warp_params: &[i32; 6],
    shear: &Shear,
    sub_x: u32,
    sub_y: u32,
    x: i32,
    y: i32,
    w: usize,
    h: usize,
    round0: u32,
    round1: u32,
    bias: i32,
    pred: &mut [i16],
) {
    if !shear.valid {
        return;
    }
    // The kernels for bytes have the standard's rounding for eight bits built in.
    let fits = shear_fits(shear) && (P::BYTES != 1 || round0 == 3);
    let level = if fits { way.level() } else { Level::Plain };
    for i8 in 0..=((h - 1) >> 3) {
        for j8 in 0..=((w - 1) >> 3) {
            let rows = (h - i8 * 8).min(8);
            let cols = (w - j8 * 8).min(8);
            let (px, py) = (x.wrapping_add((j8 * 8) as i32), y.wrapping_add((i8 * 8) as i32));
            let at = |r: usize| (i8 * 8 + r) * w + j8 * 8;
            if rows == 8 && cols == 8 {
                match level {
                    #[cfg(target_arch = "x86_64")]
                    Level::Avx2 => {
                        let target = warp_target(warp_params, sub_x, sub_y, px, py, 0, 0);
                        // SAFETY: a `Way` with AVX2 exists only when the processor has it.
                        unsafe { x86::warp_piece(src, last_x, last_y, &target, shear, round0, round1, bias, pred, w, at(0)) };
                        continue;
                    }
                    #[cfg(target_arch = "x86_64")]
                    Level::Sse41 => {
                        let target = warp_target(warp_params, sub_x, sub_y, px, py, 0, 0);
                        // SAFETY: and one with SSE4.1 only when it has that.
                        unsafe { sse::warp_piece(src, last_x, last_y, &target, shear, round0, round1, bias, pred, w, at(0)) };
                        continue;
                    }
                    #[cfg(target_arch = "aarch64")]
                    Level::Neon => {
                        let target = warp_target(warp_params, sub_x, sub_y, px, py, 0, 0);
                        // SAFETY: NEON always exists on aarch64.
                        unsafe { neon::warp_piece(src, last_x, last_y, &target, shear, round0, round1, bias, pred, w, at(0)) };
                        continue;
                    }
                    _ => {}
                }
            }
            // The plain path: the piece by itself, with its corner as that of the block. What
            // was there remains if `block_warp` does not write.
            let mut piece = [0i32; 64];
            for r in 0..rows {
                for (wide, value) in piece[r * cols..(r + 1) * cols].iter_mut().zip(&pred[at(r)..at(r) + cols]) {
                    *wide = i32::from(*value) + bias;
                }
            }
            block_warp(src, last_x, last_y, warp_params, shear, sub_x, sub_y, px, py, 0, 0, cols, rows, round0, round1, &mut piece);
            for r in 0..rows {
                for (value, wide) in pred[at(r)..at(r) + cols].iter_mut().zip(&piece[r * cols..(r + 1) * cols]) {
                    *value = (*wide - bias) as i16;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ONE: i32 = 1 << WARPEDMODEL_PREC_BITS;
    const IDENTITY_PARAMS: [i32; 6] = [0, 0, ONE, 0, 0, ONE];

    #[test]
    fn delaren_ar_ungefar_ett_genom_d() {
        for d in [1i64, 2, 3, 5, 255, 256, 257, 511, 512, 513, 65536, 65537, 73728, 57344, 1 << 40, (1 << 42) + 12345, i64::MAX] {
            for sign in [1i64, -1] {
                let (shift, factor) = resolve_divisor(sign * d);
                let approx = factor as f64 / 2f64.powi(shift as i32);
                let exact = 1.0 / (sign * d) as f64;
                assert!((approx / exact - 1.0).abs() < 0.005, "{d}: {approx} mot {exact}");
            }
        }
        // By hand: d = 3 gives n = 1, e = 1, f = 128 and Div_Lut[ 128 ] = 10923.
        assert_eq!(resolve_divisor(3), (15, 10923));
        assert_eq!(resolve_divisor(-3), (15, -10923));
        // d = 1 << 16: n = 16, e = 0, f = 0.
        assert_eq!(resolve_divisor(i64::from(ONE)), (30, 16384));
    }

    #[test]
    fn skjuvningen_for_identiteten_ar_noll() {
        let shear = setup_shear(&IDENTITY_PARAMS);
        assert_eq!(shear, Shear { valid: true, alpha: 0, beta: 0, gamma: 0, delta: 0 });
        // The translation does not matter.
        let shear = setup_shear(&[123456, -654321, ONE, 0, 0, ONE]);
        assert_eq!(shear, Shear { valid: true, alpha: 0, beta: 0, gamma: 0, delta: 0 });
    }

    #[test]
    fn skjuvningen_for_hand() {
        let shear = setup_shear(&[0, 0, ONE + 640, 1280, -1920, ONE + 2560]);
        assert!(shear.valid);
        assert_eq!(shear.alpha, 640);
        assert_eq!(shear.beta, 1280);
        // gamma0 = (-1920 << 16) / (65536 + 640) = -1901.4... with the divisor from the table.
        let (shift, factor) = resolve_divisor(i64::from(ONE + 640));
        let gamma0 = round2_signed((-1920i128 << 16) * i128::from(factor), shift);
        assert_eq!(shear.gamma, (round2_signed(gamma0, 6) << 6) as i32);
        assert!((shear.gamma + 1920).abs() <= 64);
        let delta0 = 2560 - round2_signed(1280 * -1920 * i128::from(factor), shift);
        assert_eq!(shear.delta, (round2_signed(delta0, 6) << 6) as i32);
        // The rounding to multiples of 64 goes away from zero: 31 becomes 0 and 32 becomes 64.
        assert_eq!(setup_shear(&[0, 0, ONE + 31, 32, 0, ONE]).alpha, 0);
        assert_eq!(setup_shear(&[0, 0, ONE + 32, 32, 0, ONE]).alpha, 64);
        assert_eq!(setup_shear(&[0, 0, ONE - 32, -32, 0, ONE]).alpha, -64);
        assert_eq!(setup_shear(&[0, 0, ONE - 32, -32, 0, ONE]).beta, -64);
    }

    #[test]
    fn for_stor_skjuvning_ar_ogiltig() {
        // 4 * alpha + 7 * beta must be below 1 << 16.
        assert!(setup_shear(&[0, 0, ONE + 8128, 0, 0, ONE]).valid);
        assert!(setup_shear(&[0, 0, ONE + 16384, 0, 0, ONE]).alpha == 16384);
        assert!(!setup_shear(&[0, 0, ONE + 16384, 0, 0, ONE]).valid);
        assert!(!setup_shear(&[0, 0, ONE, 9408, 0, ONE]).valid);
        assert!(setup_shear(&[0, 0, ONE, 9344, 0, ONE]).valid);
        // 4 * gamma + 4 * delta likewise.
        assert!(!setup_shear(&[0, 0, ONE, 0, 16384, ONE]).valid);
        assert!(!setup_shear(&[0, 0, ONE, 0, 0, ONE + 16384]).valid);
        // Any numbers at all: no panic.
        for p in [[i32::MAX; 6], [i32::MIN; 6], [0; 6], [-1; 6], [1, 1, 1, i32::MAX, i32::MIN, i32::MAX]] {
            let _ = setup_shear(&p);
        }
    }

    /// Four neighbors with the same vector as the block: the mapping becomes a pure
    /// translation by that vector.
    #[test]
    fn samma_vektor_hos_alla_grannar_ger_ren_forflyttning() {
        let (mi_row, mi_col) = (8, 12);
        let mv: Mv = [-24, 40];
        // The block is 16x16: the center is at (8 * 4 + 7, 12 * 4 + 7).
        let mid_y = 8 * 4 + 7;
        let mid_x = 12 * 4 + 7;
        let mut cands = Vec::new();
        for (dy, dx) in [(-12, -4), (-12, 12), (4, -12), (-12, -12)] {
            let (y, x) = ((mid_y + dy) * 8, (mid_x + dx) * 8);
            cands.push([y, x, y + i32::from(mv[0]), x + i32::from(mv[1])]);
        }
        let params = warp_estimation(mi_row, mi_col, BLOCK_16X16, mv, &cands).unwrap();
        // The diagonal is the determinant divided by itself: one, except for
        // the rounding in Div_Lut. The rest is exactly zero.
        assert!((params[2] - ONE).abs() <= 160 && (params[5] - ONE).abs() <= 160, "{params:?}");
        assert_eq!(params[2], params[5]);
        assert_eq!(params[3..5], [0, 0]);
        assert_eq!(params[0], i32::from(mv[1]) * 8192 - mid_x * (params[2] - ONE));
        assert_eq!(params[1], i32::from(mv[0]) * 8192 - mid_y * (params[5] - ONE));
        assert!(setup_shear(&params).valid);
    }

    /// Neighbors that follow a known mapping: it is found again, except for
    /// the rounding in Div_Lut.
    #[test]
    fn en_kand_avbildning_hittas() {
        let (mi_row, mi_col) = (16, 16);
        let mid_y = 16 * 4 + 15;
        let mid_x = 16 * 4 + 15;
        // x' = 1.03 x + 0.01 y and y' = -0.02 x + 0.98 y around the center of the block.
        let (a, b, c, d) = (1.03f64, 0.01, -0.02, 0.98);
        let mv: Mv = [0, 0];
        let mut cands = Vec::new();
        for (dy, dx) in [(-20, -8), (-20, 24), (8, -20), (-20, -20), (-20, 40), (24, -20)] {
            let (sy, sx) = (f64::from(dy * 8), f64::from(dx * 8));
            let (ty, tx) = ((c * sx + d * sy).round() as i32, (a * sx + b * sy).round() as i32);
            cands.push([(mid_y + dy) * 8, (mid_x + dx) * 8, mid_y * 8 + ty, mid_x * 8 + tx]);
        }
        let params = warp_estimation(mi_row, mi_col, BLOCK_32X32, mv, &cands).unwrap();
        let want = [a, b, c, d].map(|v| (v * f64::from(ONE)).round() as i32);
        for (got, want) in params[2..].iter().zip(want) {
            assert!((got - want).abs() < 400, "{params:?} mot {want}");
        }
        assert!(setup_shear(&params).valid);
    }

    #[test]
    fn skattningen_tal_vad_som_helst() {
        // No candidates, or only ones that are too far from their
        // translation: the determinant is zero.
        assert_eq!(warp_estimation(4, 4, BLOCK_8X8, [0, 0], &[]), None);
        assert_eq!(warp_estimation(4, 4, BLOCK_8X8, [0, 0], &[[100, 100, 5000, 5000]]), None);
        // A single candidate is not enough for a mapping either.
        let one = [[19 * 8 - 64, 19 * 8, 19 * 8 - 64, 19 * 8]];
        let _ = warp_estimation(4, 4, BLOCK_8X8, [0, 0], &one);
        // Unreasonable numbers do not panic.
        for v in [i32::MAX, i32::MIN, 1 << 30, -(1 << 30)] {
            let cands = [[v; 4]; 8];
            assert_eq!(warp_estimation(usize::MAX, usize::MAX, 255, [i16::MIN, i16::MAX], &cands), None);
            let _ = warp_estimation(0, 0, BLOCK_128X128, [i16::MAX, i16::MIN], &[[v, 0, v, 0], [0, v, 0, v]]);
        }
        // At the limit of what is let through everything fits.
        let far = (1 << 14) - 1;
        let cands: Vec<[i32; 4]> =
            [(far, far), (-far, far), (far, -far), (-far, -far), (far, 0), (0, far), (-far, 0), (0, -far)]
                .iter()
                .map(|&(y, x)| [y + 24, x + 24, y + 24 + 255, x + 24 - 255])
                .collect();
        let _ = warp_estimation(0, 0, BLOCK_8X8, [0, 0], &cands);
    }

    /// Straight from the text in 7.11.3.5, pixel by pixel, to compare with.
    #[allow(clippy::too_many_arguments)]
    fn warp_efter_texten(
        plane: &[u16],
        stride: usize,
        last_x: i32,
        last_y: i32,
        p: &[i32; 6],
        sub: (u32, u32),
        x: i32,
        y: i32,
        w: usize,
        h: usize,
        round: (u32, u32),
    ) -> Vec<i32> {
        let shear = setup_shear(p);
        let mut pred = vec![0i32; w * h];
        let round2 = |v: i64, n: u32| if n == 0 { v } else { (v + (1 << (n - 1))) >> n };
        for i8 in 0..=((h - 1) >> 3) {
            for j8 in 0..=((w - 1) >> 3) {
                let src_x = (i64::from(x) + j8 as i64 * 8 + 4) << sub.0;
                let src_y = (i64::from(y) + i8 as i64 * 8 + 4) << sub.1;
                let dst_x = i64::from(p[2]) * src_x + i64::from(p[3]) * src_y + i64::from(p[0]);
                let dst_y = i64::from(p[4]) * src_x + i64::from(p[5]) * src_y + i64::from(p[1]);
                let x4 = dst_x >> sub.0;
                let y4 = dst_y >> sub.1;
                let (ix4, sx4) = (x4 >> 16, x4 & 0xffff);
                let (iy4, sy4) = (y4 >> 16, y4 & 0xffff);
                let mut intermediate = [[0i64; 8]; 15];
                for i1 in -7i64..8 {
                    for i2 in -4i64..4 {
                        let sx = sx4 + i64::from(shear.alpha) * i2 + i64::from(shear.beta) * i1;
                        let offs = round2(sx, 10) + 64;
                        let mut s = 0i64;
                        for i3 in 0..8i64 {
                            let yy = (iy4 + i1).clamp(0, i64::from(last_y)) as usize;
                            let xx = (ix4 + i2 - 3 + i3).clamp(0, i64::from(last_x)) as usize;
                            s += i64::from(WARPED_FILTERS[offs as usize][i3 as usize]) * i64::from(plane[yy * stride + xx]);
                        }
                        intermediate[(i1 + 7) as usize][(i2 + 4) as usize] = round2(s, round.0);
                    }
                }
                let i1_end = 4.min(h as i64 - i8 as i64 * 8 - 4);
                let i2_end = 4.min(w as i64 - j8 as i64 * 8 - 4);
                for i1 in -4..i1_end {
                    for i2 in -4..i2_end {
                        let sy = sy4 + i64::from(shear.gamma) * i2 + i64::from(shear.delta) * i1;
                        let offs = round2(sy, 10) + 64;
                        let mut s = 0i64;
                        for i3 in 0..8i64 {
                            s += i64::from(WARPED_FILTERS[offs as usize][i3 as usize])
                                * intermediate[(i1 + i3 + 4) as usize][(i2 + 4) as usize];
                        }
                        let row = (i8 as i64 * 8 + i1 + 4) as usize;
                        let col = (j8 as i64 * 8 + i2 + 4) as usize;
                        pred[row * w + col] = round2(s, round.1) as i32;
                    }
                }
            }
        }
        pred
    }

    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u32 {
            self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (self.0 >> 33) as u32
        }

        fn range(&mut self, lo: i32, hi: i32) -> i32 {
            lo + (self.next() % (hi - lo + 1) as u32) as i32
        }
    }

    #[test]
    fn biten_ar_som_texten_for_slumpade_avbildningar() {
        let mut rng = Rng(7);
        let (pw, ph, stride) = (96usize, 80usize, 100usize);
        for round in 0..300 {
            let bits = [8, 10, 12][round % 3];
            let plane: Vec<u16> = (0..stride * ph).map(|_| (rng.next() & ((1 << bits) - 1)) as u16).collect();
            let src = PlaneRef::from_slice(&plane, stride, pw, ph);
            let params = loop {
                let p = [
                    rng.range(-(1 << 22), 1 << 22),
                    rng.range(-(1 << 22), 1 << 22),
                    ONE + rng.range(-7000, 7000),
                    rng.range(-7000, 7000),
                    rng.range(-7000, 7000),
                    ONE + rng.range(-7000, 7000),
                ];
                if setup_shear(&p).valid {
                    break p;
                }
            };
            let shear = setup_shear(&params);
            let sub = [(0, 0), (1, 1), (1, 0)][rng.range(0, 2) as usize];
            let (w, h) = ([8, 16, 32, 24][rng.range(0, 3) as usize], [8, 16, 32, 12][rng.range(0, 3) as usize]);
            let (x, y) = (rng.range(0, 80), rng.range(0, 70));
            let compound = rng.next() & 1 == 1;
            let rounding = match (bits, compound) {
                (12, false) => (5, 9),
                (12, true) => (5, 7),
                (_, false) => (3, 11),
                (_, true) => (3, 7),
            };
            let (last_x, last_y) = (pw as i32 - 1 - rng.range(0, 3), ph as i32 - 1 - rng.range(0, 3));
            let mut pred = vec![0i32; w * h];
            for i8 in 0..=((h - 1) >> 3) {
                for j8 in 0..=((w - 1) >> 3) {
                    let (r0, r1) = rounding;
                    block_warp(&src, last_x, last_y, &params, &shear, sub.0, sub.1, x, y, i8, j8, w, h, r0, r1, &mut pred);
                }
            }
            let want = warp_efter_texten(&plane, stride, last_x, last_y, &params, sub, x, y, w, h, rounding);
            assert_eq!(pred, want, "varv {round}: {params:?} {sub:?} {w}x{h} vid ({x}, {y})");
        }
    }

    /// The indexes of the filters stay in the table for every valid shear, including
    /// the largest.
    #[test]
    fn filtrens_index_ryms_i_tabellen() {
        let edge = [
            [0, 0, ONE + 16320, 0, 0, ONE],
            [0, 0, ONE - 16320, 0, 0, ONE],
            [0, 0, ONE, 9344, 0, ONE],
            [0, 0, ONE, -9344, 0, ONE],
            [0, 0, ONE, 0, 16320, ONE],
            [0, 0, ONE, 0, -16320, ONE],
            [0, 0, ONE, 0, 0, ONE + 16320],
            [0, 0, ONE, 0, 0, ONE - 16320],
            [0, 0, ONE + 8128, 4672, 8128, ONE + 8128],
            [0, 0, ONE - 8128, -4672, -8128, ONE - 8128],
        ];
        let plane = vec![1023u16; 64 * 64];
        let src = PlaneRef::from_slice(&plane, 64, 64, 64);
        for base in edge {
            for trans in [0, 65535, 32768, 1, -1, -65535] {
                let mut params = base;
                params[0] = trans;
                params[1] = trans;
                let shear = setup_shear(&params);
                if !shear.valid {
                    continue;
                }
                // A value that cannot be a result shows whether the piece gave up.
                let mut pred = vec![i32::MIN; 64];
                block_warp(&src, 63, 63, &params, &shear, 0, 0, 24, 24, 0, 0, 8, 8, 3, 11, &mut pred);
                // Flat area: the sum of the taps is 128 in every filter.
                assert!(pred.iter().all(|&v| v == 1023), "{params:?}: {pred:?}");
            }
        }
    }

    #[test]
    fn varje_filter_summerar_till_128() {
        for (i, f) in WARPED_FILTERS.iter().enumerate() {
            assert_eq!(f.iter().map(|&v| i32::from(v)).sum::<i32>(), 128, "filter {i}");
        }
    }

    #[test]
    fn langt_utanfor_bilden_ger_kanten() {
        let (pw, ph) = (32usize, 24usize);
        let mut plane = vec![0u8; pw * ph];
        for y in 0..ph {
            for x in 0..pw {
                plane[y * pw + x] = if x == pw - 1 { 200 } else if y == 0 { 50 } else { 100 };
            }
        }
        let src = PlaneRef::from_slice(&plane, pw, pw, ph);
        let shear = setup_shear(&IDENTITY_PARAMS);
        // Far to the right: only the last column.
        let mut pred = vec![0i32; 64];
        let far = [WARPEDMODEL_TRANS_CLAMP - 1, 5 << 16, ONE, 0, 0, ONE];
        block_warp(&src, 31, 23, &far, &shear, 0, 0, 8, 8, 0, 0, 8, 8, 3, 11, &mut pred);
        assert!(pred.iter().all(|&v| v == 200));
        // Far up and to the left: the top left corner.
        let far = [-WARPEDMODEL_TRANS_CLAMP, -WARPEDMODEL_TRANS_CLAMP, ONE, 0, 0, ONE];
        block_warp(&src, 31, 23, &far, &shear, 0, 0, 8, 8, 0, 0, 8, 8, 3, 11, &mut pred);
        assert!(pred.iter().all(|&v| v == 50));
        // Also with unreasonable parameters: no panic.
        let wild = [i32::MAX, i32::MIN, i32::MAX, 0, 0, i32::MAX];
        let shear = Shear { valid: true, alpha: 0, beta: 0, gamma: 0, delta: 0 };
        block_warp(&src, 31, 23, &wild, &shear, 1, 1, i32::MAX, i32::MAX, 0, 0, 8, 8, 3, 11, &mut pred);
        // A shear that is not valid touches nothing.
        let bad = Shear { valid: true, alpha: 1 << 20, beta: 1 << 20, gamma: 1 << 20, delta: 1 << 20 };
        block_warp(&src, 31, 23, &IDENTITY_PARAMS, &bad, 0, 0, 8, 8, 0, 0, 8, 8, 3, 11, &mut pred);
    }

    fn warp_ways<P: Pixel>(depths: &[u32]) {
        let mut rng = Rng(77);
        let (pw, ph) = (56usize, 40usize);
        for &bit_depth in depths {
            let max = (1 << bit_depth) - 1;
            for round in 0..1600usize {
                // Random, only extreme values pixel by pixel or row by row
                // (which gives the largest sums horizontally and vertically),
                // or only the largest value.
                let (kind, rows) = (rng.range(0, 7), [rng.range(0, 0xfffff), rng.range(0, 0xfffff)]);
                let plane: Vec<P> = (0..pw * ph)
                    .map(|at| {
                        P::from_i32(match kind {
                            0..=3 => rng.range(0, max),
                            4 | 5 => rng.range(0, 1) * max,
                            6 => ((rows[at / pw / 20] >> (at / pw % 20)) & 1) * max,
                            _ => max,
                        })
                    })
                    .collect();
                let src = PlaneRef::from_slice(&plane, pw, pw, ph);
                // Each part of the shear zero or not, in multiples of 64 as
                // `setup_shear` gives them, and so small that they are valid.
                let zero = round / 4 % 16;
                let mut part = |bit: usize, limit: i32| if (zero >> bit) & 1 == 1 { 0 } else { rng.range(-limit, limit) * 64 };
                let shear = Shear { valid: true, alpha: part(0, 100), beta: part(1, 80), gamma: part(2, 120), delta: part(3, 120) };
                assert!(shear_fits(&shear));
                // The mapping only decides where the piece ends up: in the picture, across
                // the edge or far outside.
                let reach = if round % 7 == 0 { 300 } else { 12 };
                let mut shift = || (rng.range(-reach, reach) << 16) + rng.range(0, 65535);
                let params = [shift(), shift(), ONE, 0, 0, ONE];
                let (w, h) = ([8usize, 16, 24, 12][round % 4], [8usize, 16, 8, 20][round / 4 % 4]);
                let (x, y) = (rng.range(0, (pw - w) as i32), rng.range(0, (ph - h) as i32));
                let (last_x, last_y) = (pw as i32 - 1 - rng.range(0, 3), ph as i32 - 1 - rng.range(0, 3));
                let (sub_x, sub_y) = (rng.range(0, 1) as u32, rng.range(0, 1) as u32);
                let compound = round % 3 == 0;
                let round0 = if bit_depth == 12 { 5 } else { 3 };
                let (round1, bias) = if compound { (7, 8192) } else { (14 - round0, 0) };
                let run = |way: Way| {
                    let mut pred = vec![0x1234i16; w * h];
                    warp_block(way, &src, last_x, last_y, &params, &shear, sub_x, sub_y, x, y, w, h, round0, round1, bias, &mut pred);
                    pred
                };
                assert!(Way::all().all(|way| run(Way::PLAIN) == run(way)), "{bit_depth} bitar, {shear:?}, {params:?}, {w}x{h} på ({x}, {y})");
            }
        }
    }

    /// The handwritten pieces give the same numbers as `block_warp`: for all kinds
    /// of shear, also when parts of it are zero, inside the picture and outside,
    /// and for all bit depths.
    #[test]
    fn handskrivna_bitar_ar_som_den_enkla() {
        warp_ways::<u8>(&[8]);
        warp_ways::<u16>(&[8, 10, 12]);
    }

    /// A shear that claims to be valid but is not takes the plain path,
    /// and an invalid one touches nothing.
    #[test]
    fn orimlig_skjuvning_gar_den_enkla_vagen() {
        let plane = vec![100u8; 32 * 24];
        let src = PlaneRef::from_slice(&plane, 32, 32, 24);
        for valid in [true, false] {
            for wild in [1 << 20, i32::MAX, i32::MIN, -(1 << 14)] {
                let shear = Shear { valid, alpha: wild, beta: wild, gamma: wild, delta: wild };
                let run = |way: Way| {
                    let mut pred = vec![77i16; 256];
                    warp_block(way, &src, 31, 23, &IDENTITY_PARAMS, &shear, 0, 0, 8, 8, 16, 16, 3, 11, 0, &mut pred);
                    pred
                };
                assert!(Way::all().all(|way| run(Way::PLAIN) == run(way)));
                assert!(valid || Way::all().all(|way| run(way).iter().all(|&v| v == 77)));
            }
        }
    }
}
