//! The predictions for 4x4 and 8x8 (ITU-T H.264, 8.3.1 and 8.3.2), all
//! modes from the same neighbors. The decoder does one mode at a time, sample by sample;
//! here all are tried, so the diagonal modes are tables over a row of finished values.

/// The neighbors as a single row, from the bottom up and then to the right: the column
/// to the left, the corner and the row above. First as they are, then the mean of
/// two and last the mean of three.
pub struct Edge {
    values: [u8; 96],
    dc: u8,
    pub left: bool,
    pub top: bool,
}

const PAIRS: usize = 32;
const THREES: usize = 64;

/// Which value each sample in a block of `N` by `N` takes in modes 0 to 8.
const fn table<const N: usize, const A: usize>() -> [[u8; A]; 9] {
    let mut out = [[0; A]; 9];
    let mut at = 0;
    while at < A {
        let (x, y) = (at % N, at / N);
        out[0][at] = (N + 1 + x) as u8;
        out[1][at] = (N - 1 - y) as u8;
        out[3][at] = (THREES + N + 2 + x + y) as u8;
        out[4][at] = (THREES + N + x - y) as u8;
        let i = x + N - y / 2;
        out[5][at] = if 2 * x + 1 < y {
            THREES + N + 1 + 2 * x - y
        } else if 2 * x + 1 == y {
            THREES + N
        } else if y % 2 == 0 {
            PAIRS + i
        } else {
            THREES + i
        } as u8;
        let i = N + x / 2 - y;
        out[6][at] = if 2 * y + 1 < x {
            THREES + N - 1 + x - 2 * y
        } else if 2 * y + 1 == x {
            THREES + N
        } else if x % 2 == 0 {
            PAIRS + i - 1
        } else {
            THREES + i
        } as u8;
        let i = N + 1 + x + y / 2;
        out[7][at] = if y % 2 == 0 { PAIRS + i } else { THREES + i + 1 } as u8;
        let (z, i) = (x + 2 * y, y + x / 2);
        out[8][at] = if z > 2 * N - 3 {
            0
        } else if z == 2 * N - 3 {
            THREES
        } else if x % 2 == 0 {
            PAIRS + N - 2 - i
        } else {
            THREES + N - 2 - i
        } as u8;
        at += 1;
    }
    out
}

static SMALL: [[u8; 16]; 9] = table::<4, 16>();
static LARGE: [[u8; 64]; 9] = table::<8, 64>();

impl Edge {
    /// `plane[at]` is the first sample of the block, `n` its side. Without `right`
    /// the row diagonally up to the right takes the last value before it.
    pub fn new(plane: &[u8], at: usize, stride: usize, n: usize, [left, top, right]: [bool; 3]) -> Self {
        let mut e = [0u8; 26];
        if left {
            (0..n).for_each(|y| e[n - 1 - y] = plane[at + y * stride - 1]);
        }
        if top {
            let count = if right { 2 * n } else { n };
            e[n + 1..n + 1 + count].copy_from_slice(&plane[at - stride..][..count]);
            let last = e[2 * n];
            e[n + 1 + count..3 * n + 1].fill(last);
        }
        e[n] = match (left, top) {
            (true, true) => plane[at - stride - 1],
            (true, false) => e[n - 1],
            _ => e[n + 1],
        };
        if n == 8 {
            // 8.3.2.2.1: smoothed first.
            let mut smooth = [0; 25];
            threes(&e[..25], &mut smooth);
            e[..25].copy_from_slice(&smooth);
        }
        let mut values = [0; 96];
        let count = 3 * n + 1;
        values[..count].copy_from_slice(&e[..count]);
        for i in 0..count - 1 {
            values[PAIRS + i] = ((u16::from(e[i]) + u16::from(e[i + 1]) + 1) >> 1) as u8;
        }
        threes(&e[..count], &mut values[THREES..]);
        let sum = |there: bool, s: &[u8]| if there { s.iter().map(|&v| usize::from(v)).sum() } else { 0 };
        let (beside, above) = (sum(left, &e[..n]), sum(top, &e[n + 1..2 * n + 1]));
        let dc = match (left, top) {
            (true, true) => (beside + above + n) / (2 * n),
            (false, false) => 128,
            _ => (beside + above + n / 2) / n,
        } as u8;
        Self { values, dc, left, top }
    }

    /// Can the mode be used?
    pub fn allows(&self, mode: u8) -> bool {
        match mode {
            0 | 3 | 7 => self.top,
            1 | 8 => self.left,
            2 => true,
            _ => self.top && self.left,
        }
    }

    pub fn small(&self, mode: u8) -> [u8; 16] {
        if mode == 2 { [self.dc; 16] } else { SMALL[usize::from(mode)].map(|i| self.values[usize::from(i % 96)]) }
    }

    pub fn large(&self, mode: u8) -> [u8; 64] {
        if mode == 2 { [self.dc; 64] } else { LARGE[usize::from(mode)].map(|i| self.values[usize::from(i % 96)]) }
    }
}

/// Each value with its two neighbors: one, two and one. The outermost is its
/// own neighbor.
fn threes(e: &[u8], out: &mut [u8]) {
    let last = e.len() - 1;
    for i in 0..=last {
        let [a, b, c] = [e[i.max(1) - 1], e[i], e[(i + 1).min(last)]].map(u16::from);
        out[i] = ((a + 2 * b + c + 2) >> 2) as u8;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::h264::decode::intra::{Avail, luma4, luma8};

    #[test]
    fn alla_lagen_som_avkodaren() {
        let mut seed = 3u32;
        for _ in 0..200 {
            let plane: Vec<u8> = (0..32 * 20)
                .map(|_| {
                    seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                    (seed >> 23) as u8
                })
                .collect();
            let at = 32 * 9 + 9;
            for set in 0..8 {
                let [left, top, right] = [0, 1, 2].map(|bit| set >> bit & 1 == 1);
                let avail = Avail { left, top, top_left: left && top, top_right: right && top };
                let (small, large) = (Edge::new(&plane, at, 32, 4, [left, top, right]), Edge::new(&plane, at, 32, 8, [left, top, right]));
                for mode in (0..9).filter(|&mode| small.allows(mode)) {
                    let (mut a, mut b) = (plane.clone(), plane.clone());
                    luma4(&mut a, at, 32, mode, avail, 8);
                    luma8(&mut b, at, 32, mode, avail, 8);
                    for y in 0..8 {
                        assert!(y >= 4 || a[at + 32 * y..][..4] == small.small(mode)[4 * y..][..4], "4x4, läge {mode}, {avail:?}");
                        assert_eq!(b[at + 32 * y..][..8], large.large(mode)[8 * y..][..8], "8x8, läge {mode}, {avail:?}");
                    }
                }
            }
        }
    }
}
