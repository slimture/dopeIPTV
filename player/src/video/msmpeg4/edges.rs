//! The edges between the blocks in WMV8 are smoothed as in H.263 (ITU-T H.263, annex J) when
//! the track's description says so, and the pictures after build on the smoothed result.
use crate::video::Plane;

/// How much an edge may change for each quantization (table J.2).
const STRENGTH: [i32; 32] = [0, 1, 1, 2, 2, 3, 3, 4, 4, 4, 5, 5, 6, 6, 7, 7, 7, 8, 8, 8, 9, 9, 9, 10, 10, 10, 11, 11, 11, 12, 12, 12];

/// The four pixels across the edge.
fn soften([a, b, c, d]: [u8; 4], strength: i32) -> [u8; 4] {
    let [a, b, c, d] = [a, b, c, d].map(i32::from);
    let step = (a - 4 * b + 4 * c - d) / 8;
    let near = step.signum() * (step.abs() - (2 * (step.abs() - strength)).max(0)).max(0);
    let most = near.abs() / 2;
    let far = ((a - d) / 4).clamp(-most, most);
    [a - far, b + near, c - near, d + far].map(|v| v.clamp(0, 255) as u8)
}

/// First the horizontal edges in the whole plane and then the vertical ones. `still` says which
/// macroblocks are untouched since the previous picture, and between two such ones nothing
/// changes.
pub fn smooth(planes: &mut [Plane; 3], (wide, high): (usize, usize), quant: i32, still: &[bool]) {
    let strength = STRENGTH[quant as usize];
    for (n, Plane { data, stride }) in planes.iter_mut().enumerate() {
        let blocks = if n == 0 { 2 } else { 1 };
        let (across, down) = (blocks * wide, blocks * high);
        let changed = |x: usize, y: usize| !still[y / blocks * wide + x / blocks];
        for y in 1..down {
            let rows = &mut data[(8 * y - 2) * *stride..][..4 * *stride];
            for x in (0..across).filter(|&x| changed(x, y) || changed(x, y - 1)) {
                for at in 8 * x..8 * x + 8 {
                    let new = soften(std::array::from_fn(|k| rows[at + k * *stride]), strength);
                    new.into_iter().enumerate().for_each(|(k, v)| rows[at + k * *stride] = v);
                }
            }
        }
        for (row, line) in data.chunks_exact_mut(*stride).enumerate() {
            for x in (1..across).filter(|&x| changed(x, row / 8) || changed(x - 1, row / 8)) {
                let edge = &mut line[8 * x - 2..8 * x + 2];
                edge.copy_from_slice(&soften(std::array::from_fn(|k| edge[k]), strength));
            }
        }
    }
}
