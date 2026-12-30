//! Prediction from the picture itself (8.5.1).
use super::frame::Pixel;

/// The edges around a block: the corner, twice the row above and the column
/// to the left.
pub struct Edges<P> {
    pub corner: P,
    pub above: [P; 64],
    pub left: [P; 32],
}

/// Fills the block.
///
/// # Safety
/// `to` must hold `N` rows of `N` pixels.
#[inline(always)]
pub unsafe fn predict<P: Pixel, const N: usize>(
    mode: u8,
    edges: &Edges<P>,
    (have_left, have_above): (bool, bool),
    depth: u8,
    to: *mut P,
    stride: usize,
) {
    let above: &[P; 64] = &edges.above;
    let left: &[P; N] = edges.left[..N].try_into().unwrap();
    // SAFETY: promised by the caller.
    let row = |y: usize| -> &mut [P; N] { unsafe { &mut *to.add(y * stride).cast::<[P; N]>() } };
    let two = |a: P, b: P| P::from_i32((a.to_i32() + b.to_i32() + 1) >> 1);
    let three = |a: P, b: P, c: P| P::from_i32((a.to_i32() + 2 * b.to_i32() + c.to_i32() + 2) >> 2);
    match mode {
        0 => {
            let sum = |line: &[P]| line.iter().map(|p| p.to_i32()).sum::<i32>();
            let n = N as i32;
            let value = match (have_left, have_above) {
                (true, true) => (sum(left) + sum(&above[..N]) + n) / (2 * n),
                (true, false) => (sum(left) + n / 2) / n,
                (false, true) => (sum(&above[..N]) + n / 2) / n,
                (false, false) => 1 << (depth - 1),
            };
            for y in 0..N {
                row(y).fill(P::from_i32(value));
            }
        }
        1 => {
            for y in 0..N {
                row(y).copy_from_slice(&above[..N]);
            }
        }
        2 => {
            for y in 0..N {
                row(y).fill(left[y]);
            }
        }
        // D45: from the row above, diagonally to the right.
        3 => {
            let mut line = [P::default(); 64];
            for i in 0..2 * N - 2 {
                line[i] = three(above[i], above[i + 1], above[i + 2]);
            }
            line[2 * N - 2..].fill(above[2 * N - 1]);
            for y in 0..N {
                row(y).copy_from_slice(&line[y..y + N]);
            }
        }
        // D63: the same, but two rows for each step sideways.
        8 => {
            let mut lines = [[P::default(); 64]; 2];
            for i in 0..2 * N - 2 {
                lines[0][i] = two(above[i], above[i + 1]);
                lines[1][i] = three(above[i], above[i + 1], above[i + 2]);
            }
            for y in 0..N {
                row(y).copy_from_slice(&lines[y & 1][y / 2..y / 2 + N]);
            }
        }
        // D207: from the column to the left, diagonally down.
        7 => {
            let mut line = [left[N - 1]; 96];
            for i in 0..N - 1 {
                line[2 * i] = two(left[i], left[i + 1]);
                line[2 * i + 1] = three(left[i], left[i + 1], left[(i + 2).min(N - 1)]);
            }
            for y in 0..N {
                row(y).copy_from_slice(&line[2 * y..2 * y + N]);
            }
        }
        // D135: the whole edge in sequence, from the bottom up and then to the right.
        4 => {
            let edge = around(edges, left);
            let mut line = [P::default(); 64];
            for i in 0..2 * N - 1 {
                line[i] = three(edge[i], edge[i + 1], edge[i + 2]);
            }
            for y in 0..N {
                row(y).copy_from_slice(&line[N - 1 - y..2 * N - 1 - y]);
            }
        }
        // D117: steeper. Every other row is a row diagonally to the right, and the
        // first pixels come from the column to the left.
        5 => {
            let edge = around(edges, left);
            let mut lines = [[P::default(); 64]; 2];
            // `edge[N]` is the corner.
            for x in 0..N {
                lines[0][N + x] = two(edge[N + x], edge[N + x + 1]);
                lines[1][N + x] = three(edge[N + x - 1], edge[N + x], edge[N + x + 1]);
            }
            for y in 2..N {
                lines[y & 1][N - y / 2] = three(edge[N - y + 2], edge[N - y + 1], edge[N - y]);
            }
            for y in 0..N {
                row(y).copy_from_slice(&lines[y & 1][N - y / 2..2 * N - y / 2]);
            }
        }
        // D153: flatter. Each row is shifted two steps.
        6 => {
            let edge = around(edges, left);
            let mut line = [P::default(); 96];
            // The bottom row begins at the front of `line`.
            for y in 0..N {
                let at = 2 * (N - 1 - y);
                line[at] = two(edge[N - 1 - y], edge[N - y]);
                line[at + 1] = three(edge[N - 1 - y], edge[N - y], edge[N - y + 1]);
            }
            for x in 2..N {
                line[2 * (N - 1) + x] = three(edge[N + x - 2], edge[N + x - 1], edge[N + x]);
            }
            for y in 0..N {
                let at = 2 * (N - 1 - y);
                row(y).copy_from_slice(&line[at..at + N]);
            }
        }
        // TM: the gradient of the edges continues.
        _ => {
            let corner = edges.corner.to_i32();
            let max = (1 << depth) - 1;
            for y in 0..N {
                let base = left[y].to_i32() - corner;
                for (p, a) in row(y).iter_mut().zip(&above[..N]) {
                    *p = P::from_i32((base + a.to_i32()).clamp(0, max));
                }
            }
        }
    }
}

/// The column from the bottom up, the corner and the row above.
#[inline(always)]
fn around<P: Pixel, const N: usize>(edges: &Edges<P>, left: &[P; N]) -> [P; 65] {
    let mut edge = [P::default(); 65];
    for (to, from) in edge[..N].iter_mut().rev().zip(left) {
        *to = *from;
    }
    edge[N] = edges.corner;
    edge[N + 1..2 * N + 1].copy_from_slice(&edges.above[..N]);
    edge
}
