//! The deblocking filter (ITU-T H.264, 8.7) for whole pictures without fields: how strongly each
//! edge is to be smoothed. The computation itself is the decoder's.
use super::mb::{Kind, Mb};
use super::planes::Reference;
use crate::video::h264::decode::deblock::{Limits, edge};
use crate::video::h264::decode::tables::chroma_qp;

/// bS between two 4x4 blocks without intra (8.7.2.1).
#[inline(always)]
fn strength(p: &Mb, pb: usize, q: &Mb, qb: usize) -> u8 {
    if (p.coded >> pb | q.coded >> qb) & 1 != 0 {
        return 2;
    }
    let part = |block: usize| (block >> 3) * 2 + (block >> 1 & 1);
    let (a, b) = (part(pb), part(qb));
    let far = |list: usize| {
        let (m, n) = (p.mv[list][a], q.mv[list][b]);
        p.refs[list][a] == 0 && ((i32::from(m[0]) - i32::from(n[0])).abs() >= 4 || (i32::from(m[1]) - i32::from(n[1])).abs() >= 4)
    };
    u8::from([0, 1].iter().any(|&l| p.refs[l][a] != q.refs[l][b]) || far(0) || far(1))
}

fn limits(p: u8, q: u8) -> [Limits; 2] {
    let (p, q) = (i32::from(p), i32::from(q));
    [Limits::new((p + q + 1) >> 1, 0, 0, 8), Limits::new((chroma_qp(p) + chroma_qp(q) + 1) >> 1, 0, 0, 8)]
}

/// Filters a row of macroblocks. `mbs` and `qps` are the row, and `above` the one
/// before.
///
/// # Safety
/// The row and the four pixel rows above it must be fully encoded, and nobody
/// else may touch them. The row above must be filtered.
pub unsafe fn row(picture: &Reference, y: usize, mbs: &[Mb], qps: &[u8], above: Option<(&[Mb], &[u8])>) {
    let up = |rows: usize| if y == 0 { 0 } else { rows };
    let [luma, cb, cr] = [&picture.luma[0], &picture.chroma[0], &picture.chroma[1]];
    let mut own = [(luma, 16, up(4)), (cb, 8, up(2)), (cr, 8, up(2))].map(|(plane, high, over)| {
        let from = plane.at(0, (y * high) as isize - over as isize);
        // SAFETY: the caller guarantees that the rows are ours.
        (unsafe { plane.data.write(from..from + (high + over) * plane.stride - 2 * plane.margin) }, over * plane.stride, plane.stride)
    });
    // An edge in all planes: `n` is how far in, in quarters of the block.
    let mut both = |x: usize, n: usize, across: bool, bs: &[u8; 4], t: &[Limits; 2]| {
        for (plane, (data, start, stride)) in own.iter_mut().enumerate() {
            let chroma = plane > 0;
            if chroma && n % 2 == 1 {
                continue;
            }
            let (unit, per) = if chroma { (2, 2) } else { (4, 4) };
            let (step, along) = if across { (1, *stride) } else { (*stride, 1) };
            edge(data, *start + 4 * unit * x + n * unit * step, step, along, bs, per, chroma, &t[usize::from(chroma)], 255);
        }
    };
    for (x, mb) in mbs.iter().enumerate() {
        let inner = limits(qps[x], qps[x]);
        for across in [true, false] {
            let place = |n: usize, line: usize| if across { line * 4 + n } else { n * 4 + line };
            let near = if across { (x > 0).then(|| (&mbs[x - 1], qps[x - 1])) } else { above.map(|(mbs, qps)| (&mbs[x], qps[x])) };
            if let Some((p, qp)) = near {
                let bs = if mb.kind.intra() || p.kind.intra() { [4; 4] } else { std::array::from_fn(|line| strength(p, place(3, line), mb, place(0, line))) };
                if bs != [0; 4] {
                    both(x, 0, across, &bs, &limits(qp, qps[x]));
                }
            }
            if mb.kind == Kind::Skip && mb.direct == 0 || inner[0].idle() {
                continue;
            }
            for n in (1..4).filter(|n| !mb.large || n % 2 == 0) {
                let bs = if mb.kind.intra() { [3; 4] } else { std::array::from_fn(|line| strength(mb, place(n - 1, line), mb, place(n, line))) };
                if bs != [0; 4] {
                    both(x, n, across, &bs, &inner);
                }
            }
        }
    }
}
