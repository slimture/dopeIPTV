//! The deblocking filter for sixteen lines at a time: the same computation as `filter_line` in
//! lf.rs, with 16-bit numbers and with the comparisons as masks instead of
//! branches. The building blocks (`arch`) exist for AVX2 and NEON; the rest is shared.
//!
//! Sixteen lines are four cells of 4x4 pixels along the edge. At a horizontal
//! edge they lie side by side and the rows are read as they are. At a vertical one
//! they lie below each other, and the pixels are transposed so that every register gets one
//! column.
use super::super::consts::{MAX_LOOP_FILTER, MI_SIZE};
use super::super::cpu::Level;
use super::super::plane::{Pixel, PlaneMut};
use super::{Depth, Kind, Q0, Strength, filter_edge};

#[cfg(target_arch = "x86_64")]
#[path = "lf_x86.rs"]
mod arch;
#[cfg(target_arch = "aarch64")]
#[path = "lf_neon.rs"]
mod arch;

use arch::*;

/// The path this code is built for.
#[cfg(target_arch = "x86_64")]
pub const LEVEL: Level = Level::Avx2;
#[cfg(target_arch = "aarch64")]
pub const LEVEL: Level = Level::Neon;

type Strengths = [Strength; MAX_LOOP_FILTER as usize + 1];

/// Whether the computation fits: the sums stay within 16 bits up to a depth of twelve
/// bits, and a byte only has room for eight bits. The pixels must be
/// within the bit depth, as they are in a decoded picture. If they are not, the numbers differ
/// from those of the plain version, but nothing is read or written anywhere else.
pub fn fits<P: Pixel>(bit_depth: u8) -> bool {
    let bits = bit_depth.clamp(8, 16);
    if P::BYTES == 1 { bits == 8 } else { bits <= 12 }
}

/// What depends only on the bit depth, in all sixteen numbers.
struct Bounds {
    flat: W,
    lo: W,
    hi: W,
    /// The largest value a pixel can have.
    top: W,
}

/// limit, blimit and thresh for each of the sixteen lines.
struct Limits {
    limit: W,
    blimit: W,
    thresh: W,
}

#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn bounds(depth: &Depth) -> Bounds {
    Bounds {
        flat: splat(depth.flat as i16),
        lo: splat(depth.lo as i16),
        hi: splat(depth.hi as i16),
        top: splat((2 * depth.mid - 1) as i16),
    }
}

/// The strengths for the four cells along the edge. Level 0 means that the cell
/// is not included: it gets a blimit that no line passes.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn limits(strength: &Strengths, levels: [u8; 4]) -> Limits {
    let of = |level: u8| strength[usize::from(level & 63)];
    if levels[0] != 0 && levels == [levels[0]; 4] {
        let all = of(levels[0]);
        return Limits { limit: splat(all.limit as i16), blimit: splat(all.blimit as i16), thresh: splat(all.thresh as i16) };
    }
    let (mut limit, mut blimit, mut thresh) = ([0i16; 4], [-1i16; 4], [0i16; 4]);
    for (unit, &level) in levels.iter().enumerate() {
        if level != 0 {
            let one = of(level);
            (limit[unit], blimit[unit], thresh[unit]) = (one.limit as i16, one.blimit as i16, one.thresh as i16);
        }
    }
    Limits { limit: units(limit), blimit: units(blimit), thresh: units(thresh) }
}

/// 7.14.6.4 for sixteen lines, like `wide_filter` in lf.rs. `out[i]` belongs to
/// position `Q0 - N + i`. The sums are at most 16 times 4095 plus 8.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn wide<const N: usize, const N2: usize, const LOG2: i32>(source: &[W; 14]) -> [W; 12] {
    let sample = |at: usize| source[Q0 - (N + 1) + at.min(2 * N + 1)];
    let mut sum = sample(0);
    for j in 1..=2 * N {
        sum = add(sum, sample(j.saturating_sub(N - 1)));
    }
    let round = splat(1 << (LOG2 - 1));
    let mut out = [zero(); 12];
    for (i, slot) in out.iter_mut().enumerate().take(2 * N) {
        let centre = i + 1;
        let extra = if N2 == 0 { sample(centre) } else { add(add(sample(centre - 1), sample(centre)), sample(centre + 1)) };
        *slot = shr::<LOG2>(add(add(sum, extra), round));
        sum = sub(add(sum, sample(centre + N + 1)), sample(centre.saturating_sub(N)));
    }
    out
}

/// 7.14.6.1 to 7.14.6.3 for sixteen lines: every line gets the same numbers as
/// from `filter_line`. The answer is how many pixels on each side of the edge
/// can have changed: 0 if no line was filtered.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn filter_lines<const REACH: usize>(line: &mut [W; 14], s: &Limits, b: &Bounds) -> usize {
    let kind = const { Kind::with_reach(REACH) };
    // `line` is written only when everything has been read from it: a copy of it is 448 bytes.
    let source = &*line;
    let (p1, p0, q0, q1) = (source[Q0 - 2], source[Q0 - 1], source[Q0], source[Q0 + 1]);
    let step = max(absd(p1, p0), absd(q1, q0));
    let jump = absd(p0, q0);
    // filterMask, inverted: ones where the line is left as it is.
    let mut skip = or(gt(step, s.limit), gt(add(add(jump, jump), shr::<1>(absd(p1, q1))), s.blimit));
    // flatMask, inverted. The filter with four pixels never asks for it.
    let mut rough = splat(-1);
    if kind != Kind::Four {
        let (p2, q2) = (source[Q0 - 3], source[Q0 + 2]);
        skip = or(skip, gt(max(absd(p2, p1), absd(q2, q1)), s.limit));
        let mut spread = max(step, max(absd(p2, p0), absd(q2, q0)));
        if kind != Kind::Six {
            let (p3, q3) = (source[Q0 - 4], source[Q0 + 3]);
            skip = or(skip, gt(max(absd(p3, p2), absd(q3, q2)), s.limit));
            spread = max(spread, max(absd(p3, p0), absd(q3, q0)));
        }
        rough = gt(spread, b.flat);
    }

    let mut changed = 0;
    let mut middle = [p1, p0, q0, q1];
    let narrow = andnot(skip, rough);
    if any(narrow) {
        // 7.14.6.3. The middle (0x80 << (BitDepth - 8)) cancels out in
        // the differences, and the limits for the answers become 0 and the largest value.
        let hev = gt(step, s.thresh);
        let clamp = |value: W| min(max(value, b.lo), b.hi);
        let pixel = |value: W| min(max(value, zero()), b.top);
        let diff = sub(q0, p0);
        let filter = clamp(add(and(clamp(sub(p1, q1)), hev), add(add(diff, diff), diff)));
        let filter1 = sar::<3>(min(add(filter, splat(4)), b.hi));
        let filter2 = sar::<3>(min(add(filter, splat(3)), b.hi));
        let half = andnot(hev, sar::<1>(add(filter1, splat(1))));
        middle = [
            select(narrow, pixel(add(p1, half)), p1),
            select(narrow, pixel(add(p0, filter2)), p0),
            select(narrow, pixel(sub(q0, filter1)), q0),
            select(narrow, pixel(sub(q1, half)), q1),
        ];
        changed = 2;
    }
    let smooth = if kind == Kind::Four { zero() } else { andnot(or(skip, rough), splat(-1)) };
    if kind == Kind::Four || !any(smooth) {
        line[Q0 - 2..Q0 + 2].copy_from_slice(&middle);
        return changed;
    }
    if kind == Kind::Six {
        let out = wide::<2, 1, 3>(source);
        for i in 0..4 {
            line[Q0 - 2 + i] = select(smooth, out[i], middle[i]);
        }
        return 2;
    }
    let mut sixteen = zero();
    if kind == Kind::Sixteen {
        // flatMask2
        let far_p = max(max(absd(source[Q0 - 5], p0), absd(source[Q0 - 6], p0)), absd(source[Q0 - 7], p0));
        let far_q = max(max(absd(source[Q0 + 4], q0), absd(source[Q0 + 5], q0)), absd(source[Q0 + 6], q0));
        sixteen = andnot(gt(max(far_p, far_q), b.flat), smooth);
    }
    let eight = andnot(sixteen, smooth);
    let out16 = (kind == Kind::Sixteen && any(sixteen)).then(|| wide::<6, 1, 4>(source));
    let out8 = any(eight).then(|| wide::<3, 0, 3>(source));
    line[Q0 - 2..Q0 + 2].copy_from_slice(&middle);
    if let Some(out) = &out16 {
        for (i, &value) in out.iter().enumerate() {
            line[Q0 - 6 + i] = select(sixteen, value, line[Q0 - 6 + i]);
        }
        changed = 6;
    }
    if let Some(out) = &out8 {
        for (i, &value) in out.iter().enumerate().take(6) {
            line[Q0 - 3 + i] = select(eight, value, line[Q0 - 3 + i]);
        }
        changed = changed.max(3);
    }
    changed
}

/// The first pixels in a row, four to sixteen; the rest become zero.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn load_part<P: Pixel>(row: &[P]) -> W {
    let mut whole = [P::default(); 16];
    for (to, from) in whole.iter_mut().zip(row) {
        *to = *from;
    }
    load16(&whole)
}

/// As many numbers as the row holds, four to sixteen.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn store_part<P: Pixel>(row: &mut [P], value: W) {
    let mut whole = [P::default(); 16];
    store16(&mut whole, value);
    for (to, from) in row.iter_mut().zip(whole) {
        *to = from;
    }
}

/// A horizontal edge: the cells in a row from (x, y) that have a level in `levels`,
/// always the first ones. Only the cells' own columns are read and written, and only
/// the rows the filter reaches: other threads can be working right next to them.
#[inline(never)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn across<P: Pixel, const REACH: usize>(
    buf: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    levels: [u8; 4],
    strength: &Strengths,
    bounds: &Bounds,
) {
    let len = MI_SIZE * levels.iter().filter(|&&level| level != 0).count();
    let mut line = [zero(); 14];
    for tap in 0..2 * REACH {
        let row = buf.row(x, y - REACH + tap, len);
        line[Q0 - REACH + tap] = match len {
            16 => load16(row),
            8 => join(load8(row), zero_h()),
            _ => load_part(row),
        };
    }
    let changed = filter_lines::<REACH>(&mut line, &limits(strength, levels), bounds);
    for tap in 0..2 * REACH {
        // Only the rows that can have changed are written.
        if tap + changed >= REACH && tap < REACH + changed {
            let (row, value) = (buf.row_mut(x, y - REACH + tap, len), line[Q0 - REACH + tap]);
            match len {
                16 => store16(row, value),
                8 => store_lo(row, narrow::<P>(value)),
                _ => store_part(row, value),
            }
        }
    }
}

/// Row i, number j becomes row j, number i: eight by eight numbers, in each half separately.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn transpose8(r: [W; 8]) -> [W; 8] {
    let (a0, a1) = zip16(r[0], r[1]);
    let (a2, a3) = zip16(r[2], r[3]);
    let (a4, a5) = zip16(r[4], r[5]);
    let (a6, a7) = zip16(r[6], r[7]);
    let (b0, b1) = zip32(a0, a2);
    let (b2, b3) = zip32(a1, a3);
    let (b4, b5) = zip32(a4, a6);
    let (b6, b7) = zip32(a5, a7);
    let (c0, c1) = zip64(b0, b4);
    let (c2, c3) = zip64(b1, b5);
    let (c4, c5) = zip64(b2, b6);
    let (c6, c7) = zip64(b3, b7);
    [c0, c1, c2, c3, c4, c5, c6, c7]
}

/// Sixteen by sixteen numbers.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn transpose16(r: &[W; 16]) -> [W; 16] {
    let top = transpose8([r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]]);
    let bottom = transpose8([r[8], r[9], r[10], r[11], r[12], r[13], r[14], r[15]]);
    let mut out = [zero(); 16];
    for k in 0..8 {
        out[k] = lo_lo(top[k], bottom[k]);
        out[k + 8] = hi_hi(top[k], bottom[k]);
    }
    out
}

/// Eight columns back to their rows: eight pixels from x in the first
/// `4 * units` rows from y.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn store_columns8<P: Pixel>(buf: &mut PlaneMut<P>, x: usize, y: usize, units: usize, columns: [W; 8]) {
    // Row i is in the low half and row i + 8 in the high one.
    let pairs = transpose8(columns);
    if units == 4 {
        for (i, &pair) in pairs.iter().enumerate() {
            let packed = narrow::<P>(pair);
            store_lo(buf.row_mut(x, y + i, 8), packed);
            store_hi(buf.row_mut(x, y + i + 8, 8), packed);
        }
    } else {
        for i in 0..MI_SIZE * units.min(3) {
            let packed = narrow::<P>(pairs[i % 8]);
            let row = buf.row_mut(x, y + i, 8);
            if i < 8 { store_lo(row, packed) } else { store_hi(row, packed) }
        }
    }
}

/// Without room for the full width: one line at a time, like the plain version.
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn down_plain<P: Pixel, const REACH: usize>(
    buf: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    levels: [u8; 4],
    strength: &Strengths,
    depth: &Depth,
) {
    for (unit, &level) in levels.iter().enumerate() {
        if level != 0 {
            filter_edge::<P, REACH>(buf, 0, x, y + MI_SIZE * unit, &strength[usize::from(level & 63)], depth);
        }
    }
}

/// A vertical edge at x with a filter that reaches at most four pixels on each
/// side, for the `units` cells below each other from y; `levels` has the level
/// for those that are filtered and zero for the others. Eight pixels are read and
/// written in every row, also in cells and pixels that the filter leaves alone: they
/// all belong to the rows that this call owns.
#[inline(never)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
#[allow(clippy::too_many_arguments)]
fn down<P: Pixel, const REACH: usize>(
    buf: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    units: usize,
    levels: [u8; 4],
    strength: &Strengths,
    depth: &Depth,
    bounds: &Bounds,
) {
    if x < 4 || x + 4 > buf.width() {
        return down_plain::<P, REACH>(buf, x, y, levels, strength, depth);
    }
    // Row i in the low half and row i + 8 in the high one; transposed they become
    // columns with all sixteen rows in order.
    let mut pairs = [zero(); 8];
    if units == 4 {
        for (i, pair) in pairs.iter_mut().enumerate() {
            *pair = join(load8(buf.row(x - 4, y + i, 8)), load8(buf.row(x - 4, y + i + 8, 8)));
        }
    } else {
        let mut rows = [zero_h(); 16];
        for (i, row) in rows.iter_mut().enumerate().take(MI_SIZE * units) {
            *row = load8(buf.row(x - 4, y + i, 8));
        }
        for (i, pair) in pairs.iter_mut().enumerate() {
            *pair = join(rows[i], rows[i + 8]);
        }
    }
    let mut line = [zero(); 14];
    line[Q0 - 4..Q0 + 4].copy_from_slice(&transpose8(pairs));
    if filter_lines::<REACH>(&mut line, &limits(strength, levels), bounds) == 0 {
        return;
    }
    let mut columns = [zero(); 8];
    columns.copy_from_slice(&line[Q0 - 4..Q0 + 4]);
    store_columns8(buf, x - 4, y, units, columns);
}

/// Like `down` for the filter that reaches seven pixels: sixteen pixels in every row.
#[inline(never)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
#[allow(clippy::too_many_arguments)]
fn down16<P: Pixel>(
    buf: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    units: usize,
    levels: [u8; 4],
    strength: &Strengths,
    depth: &Depth,
    bounds: &Bounds,
) {
    if x < 8 || x + 8 > buf.width() {
        return down_plain::<P, 7>(buf, x, y, levels, strength, depth);
    }
    let mut rows = [zero(); 16];
    if units == 4 {
        for (i, row) in rows.iter_mut().enumerate() {
            *row = load16(buf.row(x - 8, y + i, 16));
        }
    } else {
        for (i, row) in rows.iter_mut().enumerate().take(MI_SIZE * units) {
            *row = load16(buf.row(x - 8, y + i, 16));
        }
    }
    // Column k is pixel x - 8 + k. The filter does not reach the first and the last.
    let mut columns = transpose16(&rows);
    let mut line = [zero(); 14];
    line.copy_from_slice(&columns[1..15]);
    let changed = filter_lines::<7>(&mut line, &limits(strength, levels), bounds);
    if changed == 0 {
        return;
    }
    if changed <= 4 {
        // Only the eight pixels closest to the edge can have changed.
        let mut middle = [zero(); 8];
        middle.copy_from_slice(&line[Q0 - 4..Q0 + 4]);
        return store_columns8(buf, x - 4, y, units, middle);
    }
    columns[1..15].copy_from_slice(&line);
    let rows = transpose16(&columns);
    if units == 4 {
        for (i, &row) in rows.iter().enumerate() {
            store16(buf.row_mut(x - 8, y + i, 16), row);
        }
    } else {
        for (i, &row) in rows.iter().enumerate().take(MI_SIZE * units) {
            store16(buf.row_mut(x - 8, y + i, 16), row);
        }
    }
}

/// Vertical edges (pass 0) for the `units` cells below each other from y,
/// at most four: they must lie in the plane and belong to the rows that the call
/// owns. `codes[i]` applies to the edge at `x0 + 4 * i` for each of them,
/// with the codes from `rows_at` in lf.rs: level 0 is no edge, and any other
/// level promises that the filter fits in the plane.
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
pub fn vertical<P: Pixel>(
    buf: &mut PlaneMut<P>,
    x0: usize,
    y: usize,
    units: usize,
    codes: &[[u8; 4]],
    strength: &Strengths,
    depth: &Depth,
) {
    let bounds = bounds(depth);
    // Codes for cells that do not exist are never read.
    let units = units.min(4);
    let known = u32::MAX.unbounded_shr(32 - 8 * units as u32);
    for (i, column) in codes.iter().enumerate() {
        let mut left = u32::from_le_bytes(*column) & known;
        let x = x0 + MI_SIZE * i;
        // Cells with the same kind of filter are taken together, one kind at a time.
        while left != 0 {
            let first = left.trailing_zeros() & !7;
            let kind = (left >> first) as u8 >> 6;
            let taken = same_kind(left, kind);
            let levels = (left & taken & LEVELS).to_le_bytes();
            left &= !(taken | 0xff << first);
            if taken != 0 {
                match kind {
                    0 => down::<P, 2>(buf, x, y, units, levels, strength, depth, &bounds),
                    1 => down::<P, 3>(buf, x, y, units, levels, strength, depth, &bounds),
                    2 => down::<P, 4>(buf, x, y, units, levels, strength, depth, &bounds),
                    _ => down16(buf, x, y, units, levels, strength, depth, &bounds),
                }
            }
        }
    }
}

/// The bits of the level in four codes.
const LEVELS: u32 = 0x3f3f_3f3f;

/// 0xff in every byte where the code has the kind `kind` and a level above zero.
#[inline(always)]
fn same_kind(codes: u32, kind: u8) -> u32 {
    const ONES: u32 = 0x0101_0101;
    let differs = codes ^ (u32::from(kind) << 6) * ONES;
    let other = (differs >> 6 | differs >> 7) & ONES;
    // A level above zero gives a one in bit 6 when 63 is added.
    let real = ((codes & LEVELS) + LEVELS) >> 6 & ONES;
    (real & !other) * 0xff
}

/// Horizontal edges (pass 1). `codes[i]` applies to the edge above the cell at
/// `(x0 + 4 * i, y)`: level 0 is no edge, and any other level promises that
/// the filter fits in the plane.
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
pub fn horizontal<P: Pixel>(
    buf: &mut PlaneMut<P>,
    x0: usize,
    y: usize,
    codes: &[u8],
    strength: &Strengths,
    depth: &Depth,
) {
    let bounds = bounds(depth);
    let mut i = 0;
    while i < codes.len() {
        // On to the next cell with an edge, eight cells at a time where possible.
        if let Some(group) = codes[i..].first_chunk::<8>() {
            let group = u64::from_le_bytes(*group);
            if group == 0 {
                i += 8;
                continue;
            }
            i += group.trailing_zeros() as usize / 8;
        } else if codes[i] == 0 {
            i += 1;
            continue;
        }
        // Up to four cells in a row with the same kind of filter.
        let mut four = [0u8; 4];
        for (to, from) in four.iter_mut().zip(&codes[i..]) {
            *to = *from;
        }
        let (four, kind) = (u32::from_le_bytes(four), four[0] >> 6);
        let taken = same_kind(four, kind);
        let count = (!taken).trailing_zeros() / 8;
        let levels = (four & taken & LEVELS & !u32::MAX.unbounded_shl(8 * count)).to_le_bytes();
        let x = x0 + MI_SIZE * i;
        if count != 0 {
            match kind {
                0 => across::<P, 2>(buf, x, y, levels, strength, &bounds),
                1 => across::<P, 3>(buf, x, y, levels, strength, &bounds),
                2 => across::<P, 4>(buf, x, y, levels, strength, &bounds),
                _ => across::<P, 7>(buf, x, y, levels, strength, &bounds),
            }
        }
        i += count.max(1) as usize;
    }
}
