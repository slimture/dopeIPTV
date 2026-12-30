//! Intra prediction (ITU-T H.264, 8.3). The neighbors are read from
//! the picture itself: the row above and the column to the left of the block.
use super::pixel::Pixel;

/// Which neighbors a block may use.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Avail {
    pub left: bool,
    pub top: bool,
    pub top_left: bool,
    pub top_right: bool,
}

/// Whether a mode for 4x4 or 8x8 can be used with those neighbors.
pub fn mode_allowed(mode: u8, a: Avail) -> bool {
    match mode {
        0 | 3 | 7 => a.top,
        1 | 8 => a.left,
        2 => true,
        4..=6 => a.top && a.left && a.top_left,
        _ => false,
    }
}

/// The same for 16x16 (`chroma` false) and for chroma, where 0 and 2 have
/// switched places.
pub fn large_mode_allowed(mode: u8, chroma: bool, left: bool, top: bool, top_left: bool) -> bool {
    match (mode, chroma) {
        (0, false) | (2, true) => top,
        (1, _) => left,
        (2, false) | (0, true) => true,
        (3, _) => left && top && top_left,
        _ => false,
    }
}

/// Where the corner diagonally up to the left is in `Line`.
const CORNER: usize = 9;

/// The neighbors of a block in a single sequence: the column to the left from the bottom
/// up, the corner, and the row above from left to right. At both ends
/// the last sample is repeated, as the formulas of the standard do. Every
/// direction then becomes a section of the sequence, or of it filtered with two or three
/// taps. 14 bits times four fit in u16.
type Line = [u16; 32];

/// ( a + b + 1 ) >> 1 for each sample and the next.
#[inline(always)]
fn halves(e: &Line) -> Line {
    let mut out = [0; 32];
    for k in 0..31 {
        out[k] = (e[k] + e[k + 1] + 1) >> 1;
    }
    out
}

/// ( a + 2b + c + 2 ) >> 2 around each sample.
#[inline(always)]
fn thirds(e: &Line) -> Line {
    let mut out = [0; 32];
    for k in 1..31 {
        out[k] = (e[k - 1] + 2 * e[k] + e[k + 1] + 2) >> 2;
    }
    out
}

#[inline(always)]
fn gather<P: Pixel, const N: usize>(plane: &[P], at: usize, stride: usize, a: Avail) -> Line {
    let mut e = [0; 32];
    if a.top_left {
        e[CORNER] = plane[at - stride - 1].get() as u16;
    }
    if a.top {
        let count = if a.top_right { 2 * N } else { N };
        let row = &plane[at - stride..][..count];
        for (x, p) in row.iter().enumerate() {
            e[CORNER + 1 + x] = p.get() as u16;
        }
        // Without the neighbor diagonally up to the right the last one is repeated.
        let last = e[CORNER + count];
        e[CORNER + 1 + count..].fill(last);
    }
    if a.left {
        for (y, row) in plane[at - 1..].chunks(stride).take(N).enumerate() {
            e[CORNER - 1 - y] = row[0].get() as u16;
        }
        e[CORNER - 1 - N] = e[CORNER - N];
    }
    e
}

/// 8.3.2.2.1: the neighbors are smoothed before an 8x8 block is predicted.
fn smooth(e: &Line, a: Avail) -> Line {
    let mut out = thirds(e);
    // At the corner a neighbor is sometimes missing, and then the last sample is counted
    // two more times.
    let end = |last: u16, next: u16| (3 * last + next + 2) >> 2;
    let (corner, above, beside) = (e[CORNER], e[CORNER + 1], e[CORNER - 1]);
    if !a.top_left {
        out[CORNER + 1] = end(above, e[CORNER + 2]);
        out[CORNER - 1] = end(beside, e[CORNER - 2]);
    }
    out[CORNER] = match (a.top, a.left) {
        _ if !a.top_left => 0,
        (true, true) => out[CORNER],
        (true, false) => end(corner, above),
        (false, true) => end(corner, beside),
        (false, false) => corner,
    };
    // What does not exist is zero, and the ends are repeated again.
    if a.top {
        let last = out[CORNER + 16];
        out[CORNER + 17..].fill(last);
    } else {
        out[CORNER + 1..].fill(0);
    }
    if a.left {
        out[CORNER - 9] = out[CORNER - 8];
    } else {
        out[..CORNER].fill(0);
    }
    out
}

/// Modes 0 to 8 for a block of `N` by `N` (8.3.1.2 and 8.3.2.2).
#[inline(always)]
fn fill<P: Pixel, const N: usize>(plane: &mut [P], at: usize, stride: usize, mode: u8, a: Avail, e: &Line, depth: u8) {
    const C: usize = CORNER;
    let rows = plane[at..].chunks_mut(stride).take(N);
    // Row `y` is `N` samples from a sequence starting at a certain position.
    let put = |row: &mut [P], from: &Line, start: usize| {
        let from: &[u16; N] = from[start..].first_chunk().unwrap();
        let row: &mut [P; N] = row.first_chunk_mut().unwrap();
        for x in 0..N {
            row[x] = P::put(from[x].into());
        }
    };
    match mode {
        0 => rows.for_each(|row| put(row, e, C + 1)),
        1 => rows.enumerate().for_each(|(y, row)| row[..N].fill(P::put(e[C - 1 - y].into()))),
        2 => {
            let sum = |part: &[u16]| part.iter().map(|&v| u32::from(v)).sum::<u32>();
            let (top, left, n) = (sum(&e[C + 1..C + 1 + N]), sum(&e[C - N..C]), N as u32);
            let shift = N.trailing_zeros();
            let dc = match (a.top, a.left) {
                (true, true) => (top + left + n) >> (shift + 1),
                (true, false) => (top + (n >> 1)) >> shift,
                (false, true) => (left + (n >> 1)) >> shift,
                (false, false) => 1 << (depth - 1),
            };
            rows.for_each(|row| row[..N].fill(P::put(dc as i32)));
        }
        3 => {
            let three = thirds(e);
            rows.enumerate().for_each(|(y, row)| put(row, &three, C + 2 + y));
        }
        4 => {
            let three = thirds(e);
            rows.enumerate().for_each(|(y, row)| put(row, &three, C - y));
        }
        5 => {
            // Alternate rows from a sequence each, which gets a new sample from
            // the left for every step down.
            let (two, three) = (halves(e), thirds(e));
            let mut lines = [[0; 32]; 2];
            for m in 1..N / 2 {
                (lines[0][C - m], lines[1][C - m]) = (three[C + 1 - 2 * m], three[C - 2 * m]);
            }
            for i in C..C + N {
                (lines[0][i], lines[1][i]) = (two[i], three[i]);
            }
            rows.enumerate().for_each(|(y, row)| put(row, &lines[y % 2], C - y / 2));
        }
        6 => {
            // From the left and the bottom: averages of two and of three alternating
            // up to the corner, and then the row above.
            let (two, three) = (halves(e), thirds(e));
            let mut line = [0; 32];
            let zero = 2 * (N - 1);
            for i in 0..N {
                line[zero - 2 * i] = two[C - 1 - i];
                if i > 0 {
                    line[zero - 2 * i + 1] = three[C - i];
                }
            }
            for x in 1..N {
                line[zero + x] = three[C - 1 + x];
            }
            rows.enumerate().for_each(|(y, row)| put(row, &line, zero - 2 * y));
        }
        7 => {
            let lines = [halves(e), thirds(e)];
            rows.enumerate().for_each(|(y, row)| put(row, &lines[y % 2], C + 1 + y / 2 + y % 2));
        }
        _ => {
            let (two, three) = (halves(e), thirds(e));
            let mut line = [e[C - N]; 32];
            for i in 0..N - 1 {
                (line[2 * i], line[2 * i + 1]) = (two[C - 2 - i], three[C - 2 - i]);
            }
            rows.enumerate().for_each(|(y, row)| put(row, &line, 2 * y));
        }
    }
}

/// Intra_4x4 for the block that starts at `at`.
pub fn luma4<P: Pixel>(plane: &mut [P], at: usize, stride: usize, mode: u8, a: Avail, depth: u8) {
    let edge = gather::<P, 4>(plane, at, stride, a);
    fill::<P, 4>(plane, at, stride, mode, a, &edge, depth);
}

/// Intra_8x8.
pub fn luma8<P: Pixel>(plane: &mut [P], at: usize, stride: usize, mode: u8, a: Avail, depth: u8) {
    let edge = smooth(&gather::<P, 8>(plane, at, stride, a), a);
    fill::<P, 8>(plane, at, stride, mode, a, &edge, depth);
}

/// The plane mode for 16x16 and for chroma (8.3.3.4 and 8.3.4.4).
fn plane_mode<P: Pixel>(plane: &mut [P], at: usize, stride: usize, w: usize, h: usize, depth: u8) {
    let top = |x: i32| plane[(at as i32 - stride as i32 + x) as usize].get();
    let left = |y: i32| plane[(at as i32 + y * stride as i32 - 1) as usize].get();
    let (half_w, half_h) = ((w / 2) as i32, (h / 2) as i32);
    let mut sum_h = 0;
    for x in 0..half_w {
        sum_h += (x + 1) * (top(half_w + x) - top(half_w - 2 - x));
    }
    let mut sum_v = 0;
    for y in 0..half_h {
        sum_v += (y + 1) * (left(half_h + y) - left(half_h - 2 - y));
    }
    // 5 for 16 samples, 34 for 8 and it would have been 29 for 4.
    let factor = |size: usize| if size == 16 { 5 } else { 34 };
    let a = 16 * (left(h as i32 - 1) + top(w as i32 - 1));
    let b = (factor(w) * sum_h + 32) >> 6;
    let c = (factor(h) * sum_v + 32) >> 6;
    let max = (1 << depth) - 1;
    for y in 0..h {
        let row = &mut plane[at + y * stride..][..w];
        let base = a + c * (y as i32 - half_h + 1) + 16;
        for (x, sample) in row.iter_mut().enumerate() {
            *sample = P::clip((base + b * (x as i32 - half_w + 1)) >> 5, max);
        }
    }
}

fn copy_top<P: Pixel>(plane: &mut [P], at: usize, stride: usize, w: usize, h: usize) {
    for y in 0..h {
        plane.copy_within(at - stride..at - stride + w, at + y * stride);
    }
}

fn copy_left<P: Pixel>(plane: &mut [P], at: usize, stride: usize, w: usize, h: usize) {
    for y in 0..h {
        let row = at + y * stride;
        let value = plane[row - 1];
        plane[row..row + w].fill(value);
    }
}

/// Intra_16x16. `left` applies to the whole column.
pub fn luma16<P: Pixel>(plane: &mut [P], at: usize, stride: usize, mode: u8, left: bool, top: bool, depth: u8) {
    match mode {
        0 => copy_top(plane, at, stride, 16, 16),
        1 => copy_left(plane, at, stride, 16, 16),
        2 => {
            let above: i32 = if top { plane[at - stride..at - stride + 16].iter().map(|p| p.get()).sum() } else { 0 };
            let beside: i32 = if left { (0..16).map(|y| plane[at + y * stride - 1].get()).sum() } else { 0 };
            let dc = match (top, left) {
                (true, true) => (above + beside + 16) >> 5,
                (true, false) => (above + 8) >> 4,
                (false, true) => (beside + 8) >> 4,
                (false, false) => 1 << (depth - 1),
            };
            for row in plane[at..].chunks_mut(stride).take(16) {
                row[..16].fill(P::put(dc));
            }
        }
        _ => plane_mode(plane, at, stride, 16, 16, depth),
    }
}

/// Chroma for a macroblock that is eight wide and `h` high (8 or 16).
/// `left` says whether the column to the left exists, for the upper and the
/// lower half separately: in a picture with both fields and frames the
/// halves can have different neighbors.
pub fn chroma<P: Pixel>(plane: &mut [P], at: usize, stride: usize, h: usize, mode: u8, left: [bool; 2], top: bool, depth: u8) {
    match mode {
        0 => {
            for block in 0..h / 2 {
                let (x0, y0) = (4 * (block % 2), 4 * (block / 2));
                let start = at + y0 * stride + x0;
                let left = left[usize::from(y0 >= h / 2)];
                let above: i32 = if top { plane[at - stride + x0..][..4].iter().map(|p| p.get()).sum() } else { 0 };
                let beside: i32 = if left { (0..4).map(|y| plane[start - x0 + y * stride - 1].get()).sum() } else { 0 };
                // The blocks along the edges preferably take only their own edge.
                let (use_top, use_left) = match (x0 > 0, y0 > 0) {
                    (true, false) if top => (true, false),
                    (false, true) if left => (false, true),
                    _ => (top, left),
                };
                let dc = match (use_top, use_left) {
                    (true, true) => (above + beside + 4) >> 3,
                    (true, false) => (above + 2) >> 2,
                    (false, true) => (beside + 2) >> 2,
                    (false, false) => 1 << (depth - 1),
                };
                for row in plane[start..].chunks_mut(stride).take(4) {
                    row[..4].fill(P::put(dc));
                }
            }
        }
        1 => copy_left(plane, at, stride, 8, h),
        2 => copy_top(plane, at, stride, 8, h),
        _ => plane_mode(plane, at, stride, 8, h, depth),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ALL: Avail = Avail { left: true, top: true, top_left: true, top_right: true };

    /// A picture where every sample is known, with the block at (8, 8).
    fn picture() -> (Vec<u8>, usize, usize) {
        let stride = 32;
        let plane = (0..stride * 32).map(|i| ((i % stride) * 7 + (i / stride) * 13) as u8).collect();
        (plane, 8 * stride + 8, stride)
    }

    #[test]
    fn rakt_ner_och_rakt_at_sidan() {
        let (mut plane, at, stride) = picture();
        let original = plane.clone();
        luma4(&mut plane, at, stride, 0, ALL, 8);
        for y in 0..4 {
            assert_eq!(plane[at + y * stride..][..4], original[at - stride..][..4]);
        }
        let (mut plane, at, stride) = picture();
        luma8(&mut plane, at, stride, 2, Avail { left: false, top: false, top_left: false, top_right: false }, 8);
        assert!(plane[at..][..8].iter().all(|&p| p == 128));
        let (mut plane, at, stride) = picture();
        luma16(&mut plane, at, stride, 1, true, true, 8);
        for y in 0..16 {
            assert!(plane[at + y * stride..][..16].iter().all(|&p| p == original[at + y * stride - 1]));
        }
    }

    /// Vertical in chroma takes the row above and nothing else (8.3.4.3),
    /// also when only half of the column to the left may be used. FFmpeg
    /// computes an average there.
    #[test]
    fn rakt_ner_i_kroma_ser_inte_at_vanster() {
        let (original, at, stride) = picture();
        for left in [[false, false], [false, true], [true, false], [true, true]] {
            let mut plane = original.clone();
            chroma(&mut plane, at, stride, 8, 2, left, true, 8);
            for y in 0..8 {
                assert_eq!(plane[at + y * stride..][..8], original[at - stride..][..8], "{left:?}, rad {y}");
            }
        }
    }

    #[test]
    fn medelvarden() {
        let (mut plane, at, stride) = picture();
        let original = plane.clone();
        let top: u32 = original[at - stride..][..4].iter().map(|&p| u32::from(p)).sum();
        let left: u32 = (0..4).map(|y| u32::from(original[at + y * stride - 1])).sum();
        luma4(&mut plane, at, stride, 2, ALL, 8);
        assert_eq!(u32::from(plane[at]), (top + left + 4) >> 3);
        let mut plane = original.clone();
        luma4(&mut plane, at, stride, 2, Avail { left: false, ..ALL }, 8);
        assert_eq!(u32::from(plane[at + 3 * stride + 3]), (top + 2) >> 2);
        // Chroma: the block at the top right takes only the row above, the one
        // at the bottom left only the column beside it.
        let mut plane = original.clone();
        chroma(&mut plane, at, stride, 8, 0, [true, true], true, 8);
        let above: u32 = original[at - stride + 4..][..4].iter().map(|&p| u32::from(p)).sum();
        assert_eq!(u32::from(plane[at + 4]), (above + 2) >> 2);
        let beside: u32 = (4..8).map(|y| u32::from(original[at + y * stride - 1])).sum();
        assert_eq!(u32::from(plane[at + 4 * stride]), (beside + 2) >> 2);
        assert_eq!(u32::from(plane[at + 4 * stride + 4]), (above + beside + 4) >> 3);
        // Without the left edge of the lower half the block there takes the row above.
        let mut plane = original.clone();
        chroma(&mut plane, at, stride, 8, 0, [true, false], true, 8);
        let first: u32 = original[at - stride..][..4].iter().map(|&p| u32::from(p)).sum();
        assert_eq!(u32::from(plane[at + 4 * stride]), (first + 2) >> 2);
        assert_eq!(u32::from(plane[at + 4 * stride + 4]), (above + 2) >> 2);
    }

    /// The average in 4:2:2 when only the upper half of the column to the
    /// left may be used: a field next to a pair of frames where the
    /// lower one is inter (table 6-4 and 8.3.4). FFmpeg splits at the wrong row.
    #[test]
    fn halva_vansterkanten_i_422() {
        let (original, at, stride) = picture();
        let above = |x: usize| -> u32 { original[at - stride + x..][..4].iter().map(|&p| u32::from(p)).sum() };
        let beside = |y: usize| -> u32 { (y..y + 4).map(|y| u32::from(original[at + y * stride - 1])).sum() };
        let block = |plane: &[u8], x: usize, y: usize| {
            let first = plane[at + y * stride + x];
            assert!((0..4).all(|row| plane[at + (y + row) * stride + x..][..4].iter().all(|&p| p == first)), "blocket vid ({x}, {y})");
            u32::from(first)
        };
        // Without the row above: the column where it exists, otherwise the middle value.
        let mut plane = original.clone();
        chroma(&mut plane, at, stride, 16, 0, [true, false], false, 8);
        for y in [0, 4] {
            assert_eq!([block(&plane, 0, y), block(&plane, 4, y)], [(beside(y) + 2) >> 2; 2], "rad {y}");
        }
        for y in [8, 12] {
            assert_eq!([block(&plane, 0, y), block(&plane, 4, y)], [128; 2], "rad {y}");
        }
        // With the row above the lower half takes only that.
        let mut plane = original.clone();
        chroma(&mut plane, at, stride, 16, 0, [true, false], true, 8);
        assert_eq!(block(&plane, 0, 0), (above(0) + beside(0) + 4) >> 3);
        assert_eq!(block(&plane, 4, 0), (above(4) + 2) >> 2);
        assert_eq!(block(&plane, 0, 4), (beside(4) + 2) >> 2);
        assert_eq!(block(&plane, 4, 4), (above(4) + beside(4) + 4) >> 3);
        for y in [8, 12] {
            assert_eq!([block(&plane, 0, y), block(&plane, 4, y)], [(above(0) + 2) >> 2, (above(4) + 2) >> 2], "rad {y}");
        }
    }

    #[test]
    fn sneda_lagen_pa_en_jamn_lutning() {
        // On a picture that slopes evenly in one direction all modes that read
        // along the slope give the same values as the picture itself has.
        let stride = 32;
        let flat: Vec<u16> = (0..stride * 32).map(|i| 100 + (i % stride) as u16 + (i / stride) as u16).collect();
        let at = 8 * stride + 8;
        // Diagonal down left follows the lines where x + y is equal:
        // the sample is the one on the row above, x + y + 1 steps away.
        let mut plane = flat.clone();
        luma4(&mut plane, at, stride, 3, ALL, 10);
        for y in 0..4 {
            for x in 0..4 {
                assert_eq!(plane[at + y * stride + x], flat[at - stride + x + y + 1], "{x} {y}");
            }
        }
        // Diagonal down right: p[x, y] = p[x - 1, y - 1], and on an
        // even slope the three-point average is the value in the middle. The corner has
        // two neighbors that are both one larger, so the diagonal becomes that.
        let mut plane = flat.clone();
        luma8(&mut plane, at, stride, 4, ALL, 10);
        let source = |x: i32, y: i32| i32::from(flat[(at as i32 + y * stride as i32 + x) as usize]);
        for y in 0..8i32 {
            for x in 0..8i32 {
                let k = x.min(y) + 1;
                let want = source(x - k, y - k) + i32::from(x == y);
                assert_eq!(i32::from(plane[at + y as usize * stride + x as usize]), want, "{x} {y}");
            }
        }
        // The plane mode reproduces an even slope exactly.
        let mut plane = flat.clone();
        luma16(&mut plane, at, stride, 3, true, true, 10);
        let mut chroma_plane = flat.clone();
        chroma(&mut chroma_plane, at, stride, 16, 3, [true, true], true, 10);
        for y in 0..16 {
            assert_eq!(plane[at + y * stride..][..16], flat[at + y * stride..][..16], "rad {y}");
            assert_eq!(chroma_plane[at + y * stride..][..8], flat[at + y * stride..][..8], "kroma, rad {y}");
        }
    }

    #[test]
    fn vilka_lagen_som_gar() {
        let none = Avail { left: false, top: false, top_left: false, top_right: false };
        assert!((0..9).all(|mode| mode_allowed(mode, ALL)));
        assert_eq!((0..9).filter(|&mode| mode_allowed(mode, none)).collect::<Vec<_>>(), [2]);
        assert_eq!((0..9).filter(|&m| mode_allowed(m, Avail { top: true, ..none })).collect::<Vec<_>>(), [0, 2, 3, 7]);
        assert!(large_mode_allowed(2, false, false, false, false) && large_mode_allowed(0, true, false, false, false));
        assert!(!large_mode_allowed(3, true, true, true, false) && !large_mode_allowed(2, true, true, false, true));
    }

    /// The plain code, straight from the formulas: the reference.
    ///
    /// The neighbors of a block of `n` by `n`: the corner and then the row
    /// above in `top`, the corner and then the column to the left in `left`.
    struct Edge {
        top: [i32; 17],
        left: [i32; 9],
    }

    fn gather_plain<P: Pixel>(plane: &[P], at: usize, stride: usize, n: usize, a: Avail) -> Edge {
        let mut edge = Edge { top: [0; 17], left: [0; 9] };
        if a.top_left {
            edge.top[0] = plane[at - stride - 1].get();
            edge.left[0] = edge.top[0];
        }
        if a.top {
            let row = &plane[at - stride..];
            for x in 0..n {
                edge.top[1 + x] = row[x].get();
            }
            for x in n..2 * n {
                // Without the neighbor diagonally up to the right the last one is repeated.
                edge.top[1 + x] = if a.top_right { row[x].get() } else { edge.top[n] };
            }
        }
        if a.left {
            for y in 0..n {
                edge.left[1 + y] = plane[at + y * stride - 1].get();
            }
        }
        edge
    }

    /// 8.3.2.2.1: the neighbors are smoothed before an 8x8 block is predicted.
    fn smooth_plain(edge: &Edge, a: Avail) -> Edge {
        let (t, l) = (&edge.top, &edge.left);
        let mut out = Edge { top: *t, left: *l };
        if a.top {
            out.top[1] = if a.top_left { (t[0] + 2 * t[1] + t[2] + 2) >> 2 } else { (3 * t[1] + t[2] + 2) >> 2 };
            for x in 2..16 {
                out.top[x] = (t[x - 1] + 2 * t[x] + t[x + 1] + 2) >> 2;
            }
            out.top[16] = (t[15] + 3 * t[16] + 2) >> 2;
        }
        if a.top_left {
            let corner = match (a.top, a.left) {
                (true, true) => (t[1] + 2 * t[0] + l[1] + 2) >> 2,
                (true, false) => (3 * t[0] + t[1] + 2) >> 2,
                (false, true) => (3 * t[0] + l[1] + 2) >> 2,
                (false, false) => t[0],
            };
            (out.top[0], out.left[0]) = (corner, corner);
        }
        if a.left {
            out.left[1] = if a.top_left { (l[0] + 2 * l[1] + l[2] + 2) >> 2 } else { (3 * l[1] + l[2] + 2) >> 2 };
            for y in 2..8 {
                out.left[y] = (l[y - 1] + 2 * l[y] + l[y + 1] + 2) >> 2;
            }
            out.left[8] = (l[7] + 3 * l[8] + 2) >> 2;
        }
        out
    }

    /// Modes 0 to 8 for a block of `n` by `n` (8.3.1.2 and 8.3.2.2).
    fn fill_plain<P: Pixel>(plane: &mut [P], at: usize, stride: usize, n: usize, mode: u8, a: Avail, edge: &Edge, depth: u8) {
        let (t, l) = (&edge.top, &edge.left);
        let avg2 = |a: i32, b: i32| (a + b + 1) >> 1;
        let avg3 = |a: i32, b: i32, c: i32| (a + 2 * b + c + 2) >> 2;
        let ni = n as i32;
        let value = |x: i32, y: i32| -> i32 {
            // t[1 + x] is p[x, -1] and l[1 + y] is p[-1, y].
            let (tx, ly) = (|x: i32| t[(1 + x) as usize], |y: i32| l[(1 + y) as usize]);
            match mode {
                0 => tx(x),
                1 => ly(y),
                3 => {
                    if x == ni - 1 && y == ni - 1 {
                        (tx(2 * ni - 2) + 3 * tx(2 * ni - 1) + 2) >> 2
                    } else {
                        avg3(tx(x + y), tx(x + y + 1), tx(x + y + 2))
                    }
                }
                4 => {
                    if x > y {
                        avg3(tx(x - y - 2), tx(x - y - 1), tx(x - y))
                    } else if x < y {
                        avg3(ly(y - x - 2), ly(y - x - 1), ly(y - x))
                    } else {
                        avg3(tx(0), tx(-1), ly(0))
                    }
                }
                5 => {
                    let z = 2 * x - y;
                    let i = x - (y >> 1);
                    if z >= 0 && z & 1 == 0 {
                        avg2(tx(i - 1), tx(i))
                    } else if z >= 0 {
                        avg3(tx(i - 2), tx(i - 1), tx(i))
                    } else if z == -1 {
                        avg3(ly(0), tx(-1), tx(0))
                    } else {
                        avg3(ly(y - 2 * x - 1), ly(y - 2 * x - 2), ly(y - 2 * x - 3))
                    }
                }
                6 => {
                    let z = 2 * y - x;
                    let i = y - (x >> 1);
                    if z >= 0 && z & 1 == 0 {
                        avg2(ly(i - 1), ly(i))
                    } else if z >= 0 {
                        avg3(ly(i - 2), ly(i - 1), ly(i))
                    } else if z == -1 {
                        avg3(ly(0), tx(-1), tx(0))
                    } else {
                        avg3(tx(x - 2 * y - 1), tx(x - 2 * y - 2), tx(x - 2 * y - 3))
                    }
                }
                7 => {
                    let i = x + (y >> 1);
                    if y & 1 == 0 { avg2(tx(i), tx(i + 1)) } else { avg3(tx(i), tx(i + 1), tx(i + 2)) }
                }
                _ => {
                    let z = x + 2 * y;
                    let i = y + (x >> 1);
                    if z > 2 * ni - 3 {
                        ly(ni - 1)
                    } else if z == 2 * ni - 3 {
                        (ly(ni - 2) + 3 * ly(ni - 1) + 2) >> 2
                    } else if z & 1 == 0 {
                        avg2(ly(i), ly(i + 1))
                    } else {
                        avg3(ly(i), ly(i + 1), ly(i + 2))
                    }
                }
            }
        };
        if mode == 2 {
            let top: i32 = t[1..=n].iter().sum();
            let left: i32 = l[1..=n].iter().sum();
            let shift = n.trailing_zeros();
            let dc = match (a.top, a.left) {
                (true, true) => (top + left + ni) >> (shift + 1),
                (true, false) => (top + (ni >> 1)) >> shift,
                (false, true) => (left + (ni >> 1)) >> shift,
                (false, false) => 1 << (depth - 1),
            };
            for row in plane[at..].chunks_mut(stride).take(n) {
                row[..n].fill(P::put(dc));
            }
            return;
        }
        for y in 0..n {
            let row = &mut plane[at + y * stride..][..n];
            for (x, sample) in row.iter_mut().enumerate() {
                *sample = P::put(value(x as i32, y as i32));
            }
        }
    }

    fn as_the_formulas<P: Pixel>(depth: u8) {
        const S: usize = 24;
        let mut seed = 3u32;
        let mut next = move || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            (seed >> 14) as i32
        };
        for _ in 0..200 {
            let style = next() % 2;
            let max = (1 << depth) - 1;
            let plane: Vec<P> = (0..S * 10).map(|_| P::put(if style == 0 { next() & max } else { max * (next() & 1) })).collect();
            let at = S + 1;
            for bits in 0..16 {
                let a = Avail { left: bits & 1 != 0, top: bits & 2 != 0, top_left: bits & 4 != 0, top_right: bits & 8 != 0 };
                for mode in (0..9).filter(|&mode| mode_allowed(mode, a)) {
                    let (mut four, mut want) = (plane.clone(), plane.clone());
                    luma4(&mut four, at, S, mode, a, depth);
                    fill_plain(&mut want, at, S, 4, mode, a, &gather_plain(&plane, at, S, 4, a), depth);
                    assert_eq!(four, want, "4x4 läge {mode} {a:?}");
                    let (mut eight, mut want) = (plane.clone(), plane.clone());
                    luma8(&mut eight, at, S, mode, a, depth);
                    fill_plain(&mut want, at, S, 8, mode, a, &smooth_plain(&gather_plain(&plane, at, S, 8, a), a), depth);
                    assert_eq!(eight, want, "8x8 läge {mode} {a:?}");
                }
            }
        }
    }

    #[test]
    fn varje_riktning_ar_ett_utsnitt_ur_grannarna() {
        as_the_formulas::<u8>(8);
        as_the_formulas::<u16>(10);
        as_the_formulas::<u16>(14);
    }
}
