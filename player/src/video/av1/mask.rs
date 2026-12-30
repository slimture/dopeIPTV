//! The masks that blend two predictions: wedges (7.11.3.11), the difference
//! between the predictions (7.11.3.12) and inter-intra (7.11.3.13).
use std::sync::OnceLock;

use super::consts::*;
use super::tables::*;

/// WedgeMasks from 7.11.3.11 for all sizes that have wedges.
struct WedgeMasks {
    data: Vec<u8>,
    /// Where the masks of each size start in `data`, or `usize::MAX`.
    start: [usize; BLOCK_SIZES],
}

static WEDGE_MASKS: OnceLock<WedgeMasks> = OnceLock::new();

const MASTER: usize = MASK_MASTER_SIZE;

/// block_shape in 7.11.3.11.
fn block_shape(bsize: usize) -> usize {
    let w4 = NUM_4X4_BLOCKS_WIDE[bsize];
    let h4 = NUM_4X4_BLOCKS_HIGH[bsize];
    if h4 > w4 {
        0
    } else if h4 < w4 {
        1
    } else {
        2
    }
}

/// initialise_wedge_mask_table in 7.11.3.11.
fn initialise_wedge_mask_table() -> WedgeMasks {
    let mut master = vec![[[0u8; MASTER]; MASTER]; 6];
    let (horizontal, vertical) = (usize::from(WEDGE_HORIZONTAL), usize::from(WEDGE_VERTICAL));
    let (oblique27, oblique63) = (usize::from(WEDGE_OBLIQUE27), usize::from(WEDGE_OBLIQUE63));
    let (oblique117, oblique153) = (usize::from(WEDGE_OBLIQUE117), usize::from(WEDGE_OBLIQUE153));
    let clip = |v: i32| v.clamp(0, MASTER as i32 - 1) as usize;
    for j in 0..MASTER {
        let mut shift = (MASTER / 4) as i32;
        for i in (0..MASTER).step_by(2) {
            master[oblique63][i][j] = WEDGE_MASTER_OBLIQUE_EVEN[clip(j as i32 - shift)];
            shift -= 1;
            master[oblique63][i + 1][j] = WEDGE_MASTER_OBLIQUE_ODD[clip(j as i32 - shift)];
            master[vertical][i][j] = WEDGE_MASTER_VERTICAL[j];
            master[vertical][i + 1][j] = WEDGE_MASTER_VERTICAL[j];
        }
    }
    for i in 0..MASTER {
        for j in 0..MASTER {
            let msk = master[oblique63][i][j];
            master[oblique27][j][i] = msk;
            master[oblique117][i][MASTER - 1 - j] = 64 - msk;
            master[oblique153][MASTER - 1 - j][i] = 64 - msk;
            master[horizontal][j][i] = master[vertical][i][j];
        }
    }

    let mut start = [usize::MAX; BLOCK_SIZES];
    let mut total = 0;
    for bsize in usize::from(BLOCK_8X8)..BLOCK_SIZES {
        if WEDGE_BITS[bsize] > 0 {
            start[bsize] = total;
            total += 2 * WEDGE_TYPES * block_area(bsize);
        }
    }
    let mut data = vec![0u8; total];
    for bsize in usize::from(BLOCK_8X8)..BLOCK_SIZES {
        if WEDGE_BITS[bsize] == 0 {
            continue;
        }
        let w = 4 * usize::from(NUM_4X4_BLOCKS_WIDE[bsize]);
        let h = 4 * usize::from(NUM_4X4_BLOCKS_HIGH[bsize]);
        for wedge in 0..WEDGE_TYPES {
            let [dir, xo, yo] = WEDGE_CODEBOOK[block_shape(bsize)][wedge].map(usize::from);
            let xoff = MASTER / 2 - ((xo * w) >> 3);
            let yoff = MASTER / 2 - ((yo * h) >> 3);
            let mut sum = 0;
            for i in 0..w {
                sum += usize::from(master[dir][yoff][xoff + i]);
            }
            for i in 1..h {
                sum += usize::from(master[dir][yoff + i][xoff]);
            }
            let avg = (sum + (w + h - 1) / 2) / (w + h - 1);
            let flip_sign = usize::from(avg < 32);
            let same = start[bsize] + (flip_sign * WEDGE_TYPES + wedge) * w * h;
            let other = start[bsize] + ((1 - flip_sign) * WEDGE_TYPES + wedge) * w * h;
            for i in 0..h {
                for j in 0..w {
                    let msk = master[dir][yoff + i][xoff + j];
                    data[same + i * w + j] = msk;
                    data[other + i * w + j] = 64 - msk;
                }
            }
        }
    }
    WedgeMasks { data, start }
}

fn block_area(bsize: usize) -> usize {
    16 * usize::from(NUM_4X4_BLOCKS_WIDE[bsize]) * usize::from(NUM_4X4_BLOCKS_HIGH[bsize])
}

/// 7.11.3.11: WedgeMasks[ bsize ][ sign ][ index ], the block's width times height,
/// row by row. `None` for sizes without wedges (Wedge_Bits is 0).
pub(super) fn wedge_mask(bsize: u8, sign: u8, index: u8) -> Option<&'static [u8]> {
    let bsize = usize::from(bsize);
    if bsize >= BLOCK_SIZES {
        return None;
    }
    let masks = WEDGE_MASKS.get_or_init(initialise_wedge_mask_table);
    let start = masks.start[bsize];
    if start == usize::MAX {
        return None;
    }
    let area = block_area(bsize);
    let at = start + (usize::from(sign & 1) * WEDGE_TYPES + usize::from(index) % WEDGE_TYPES) * area;
    Some(&masks.data[at..at + area])
}

/// 7.11.3.12. `round` is (BitDepth - 8) + InterPostRound. The three slices are
/// equally long. The predictions are preds[] minus the same number for both (see
/// `PRED_BIAS` in inter.rs): only the difference is read.
pub(super) fn difference_weight_mask(pred0: &[i16], pred1: &[i16], mask: &mut [u8], round: u32, mask_type: bool) {
    let half = (1 << round) >> 1;
    for ((m, &a), &b) in mask.iter_mut().zip(pred0).zip(pred1) {
        let diff = ((i32::from(a) - i32::from(b)).abs() + half) >> round;
        let value = (38 + diff / 16).clamp(0, 64);
        *m = if mask_type { 64 - value } else { value } as u8;
    }
}

/// 7.11.3.13: row `i` of the mask for a block of `w` by `h` pixels, where
/// `out` is `w` long.
pub(super) fn intra_variant_mask_row(interintra_mode: u8, i: usize, w: usize, h: usize, out: &mut [u8]) {
    let size_scale = MAX_SB_SIZE / w.max(h).max(1);
    let weight = |pos: usize| II_WEIGHTS_1D[(pos * size_scale).min(MAX_SB_SIZE - 1)];
    match interintra_mode {
        II_V_PRED => out.fill(weight(i)),
        II_H_PRED => {
            for (j, m) in out.iter_mut().enumerate() {
                *m = weight(j);
            }
        }
        II_SMOOTH_PRED => {
            for (j, m) in out.iter_mut().enumerate() {
                *m = weight(i.min(j));
            }
        }
        _ => out.fill(32),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const WEDGE_SIZES: [u8; 9] = [
        BLOCK_8X8,
        BLOCK_8X16,
        BLOCK_16X8,
        BLOCK_16X16,
        BLOCK_16X32,
        BLOCK_32X16,
        BLOCK_32X32,
        BLOCK_8X32,
        BLOCK_32X8,
    ];

    fn dims(bsize: u8) -> (usize, usize) {
        let b = usize::from(bsize);
        (4 * usize::from(NUM_4X4_BLOCKS_WIDE[b]), 4 * usize::from(NUM_4X4_BLOCKS_HIGH[b]))
    }

    #[test]
    fn kilar_finns_bara_dar_wedge_bits_sager() {
        for bsize in 0..BLOCK_SIZES as u8 {
            let has = wedge_mask(bsize, 0, 0).is_some();
            assert_eq!(has, WEDGE_BITS[usize::from(bsize)] > 0, "storlek {bsize}");
            assert_eq!(has, WEDGE_SIZES.contains(&bsize));
        }
        assert!(wedge_mask(BLOCK_INVALID, 0, 0).is_none());
        assert!(wedge_mask(255, 1, 255).is_none());
    }

    #[test]
    fn kilarnas_tva_tecken_summerar_till_64() {
        for &bsize in &WEDGE_SIZES {
            let (w, h) = dims(bsize);
            for index in 0..WEDGE_TYPES as u8 {
                let a = wedge_mask(bsize, 0, index).unwrap();
                let b = wedge_mask(bsize, 1, index).unwrap();
                assert_eq!(a.len(), w * h);
                assert_eq!(b.len(), w * h);
                for (x, y) in a.iter().zip(b) {
                    assert!(*x <= 64 && *y <= 64);
                    assert_eq!(x + y, 64);
                }
            }
        }
    }

    /// Sign 0 is the mask whose top row and left column weigh at least 32
    /// on average: that is how flipSign is chosen in the standard.
    #[test]
    fn tecken_noll_har_tyngden_uppe_till_vanster() {
        for &bsize in &WEDGE_SIZES {
            let (w, h) = dims(bsize);
            for index in 0..WEDGE_TYPES as u8 {
                let m = wedge_mask(bsize, 0, index).unwrap();
                let mut sum: usize = m[..w].iter().map(|&v| usize::from(v)).sum();
                sum += (1..h).map(|i| usize::from(m[i * w])).sum::<usize>();
                let avg = (sum + (w + h - 1) / 2) / (w + h - 1);
                assert!(avg >= 32, "storlek {bsize} kil {index}: {avg}");
            }
        }
    }

    /// Every wedge divides the block: both sides are present, and the mask goes from one
    /// to the other without jumps along a row or column across the wedge.
    #[test]
    fn kilarna_har_ratt_form() {
        for &bsize in &WEDGE_SIZES {
            let (w, h) = dims(bsize);
            let shape = block_shape(usize::from(bsize));
            for index in 0..WEDGE_TYPES {
                let m = wedge_mask(bsize, 0, index as u8).unwrap();
                // In the smallest blocks the transition does not reach all the way to the edge.
                assert!(*m.iter().min().unwrap() <= 7, "storlek {bsize} kil {index}");
                assert!(*m.iter().max().unwrap() >= 57, "storlek {bsize} kil {index}");
                let dir = WEDGE_CODEBOOK[shape][index][0];
                if dir == WEDGE_VERTICAL {
                    // The same in all rows, and increasing or decreasing along the row.
                    for i in 1..h {
                        assert_eq!(m[..w], m[i * w..(i + 1) * w]);
                    }
                    let up = m[..w].windows(2).all(|p| p[0] <= p[1]);
                    let down = m[..w].windows(2).all(|p| p[0] >= p[1]);
                    assert!(up || down);
                }
                if dir == WEDGE_HORIZONTAL {
                    for i in 0..h {
                        assert!(m[i * w..(i + 1) * w].iter().all(|&v| v == m[i * w]));
                    }
                    let col: Vec<u8> = (0..h).map(|i| m[i * w]).collect();
                    let up = col.windows(2).all(|p| p[0] <= p[1]);
                    let down = col.windows(2).all(|p| p[0] >= p[1]);
                    assert!(up || down);
                }
            }
        }
    }

    /// The vertical wedge in the middle of an 8x8 block, computed by hand from
    /// Wedge_Master_Vertical: xoff is 32 - 4 = 28, and the average over the row
    /// and column is below 32, so sign 1 is the master itself.
    #[test]
    fn lodrat_kil_i_8x8_for_hand() {
        // Wedge 7 in shape 0 (taller than wide) is vertical; 8x8 has shape 2, where
        // wedge 6 is vertical with xoff 2 and wedge 7 with xoff 6.
        let shape = block_shape(usize::from(BLOCK_8X8));
        assert_eq!(shape, 2);
        assert_eq!(WEDGE_CODEBOOK[2][6], [WEDGE_VERTICAL, 2, 4]);
        // xoff = 32 - ((2 * 8) >> 3) = 30: columns 30 to 37 of the master.
        let expect: Vec<u8> = WEDGE_MASTER_VERTICAL[30..38].to_vec();
        assert_eq!(expect, [7, 21, 43, 57, 62, 64, 64, 64]);
        // The sum over the top row and the left column: 382 + 7 * 7 = 431,
        // the average (431 + 7) / 15 = 29 is below 32, so the master ends up at sign 1.
        let m1 = wedge_mask(BLOCK_8X8, 1, 6).unwrap();
        let m0 = wedge_mask(BLOCK_8X8, 0, 6).unwrap();
        for i in 0..8 {
            assert_eq!(&m1[i * 8..i * 8 + 8], &expect[..]);
            for j in 0..8 {
                assert_eq!(m0[i * 8 + j], 64 - expect[j]);
            }
        }
    }

    #[test]
    fn skillnadsmasken() {
        let p0 = [0i16, 100, 1000, 5000, 16 * 16 * 30, -40];
        let p1 = [0i16, 100, 0, 0, 0, 40];
        let mut m = [0u8; 6];
        // Eight bits, compound: InterPostRound is 4.
        difference_weight_mask(&p0, &p1, &mut m, 4, false);
        // diff: 0, 0, 63 (1000 / 16 rounded), 313, 480, 5 -> 38 + diff / 16.
        assert_eq!(m, [38, 38, 38 + 3, 38 + 19, 64, 38]);
        let mut inv = [0u8; 6];
        difference_weight_mask(&p0, &p1, &mut inv, 4, true);
        for (a, b) in m.iter().zip(&inv) {
            assert_eq!(a + b, 64);
        }
    }

    #[test]
    fn inter_intra_masken() {
        let mut row = [0u8; 8];
        // 8x8: sizeScale is 16.
        intra_variant_mask_row(II_V_PRED, 3, 8, 8, &mut row);
        assert!(row.iter().all(|&v| v == II_WEIGHTS_1D[48]));
        intra_variant_mask_row(II_H_PRED, 3, 8, 8, &mut row);
        for (j, &v) in row.iter().enumerate() {
            assert_eq!(v, II_WEIGHTS_1D[16 * j]);
        }
        intra_variant_mask_row(II_SMOOTH_PRED, 3, 8, 8, &mut row);
        for (j, &v) in row.iter().enumerate() {
            assert_eq!(v, II_WEIGHTS_1D[16 * j.min(3)]);
        }
        intra_variant_mask_row(II_DC_PRED, 3, 8, 8, &mut row);
        assert!(row.iter().all(|&v| v == 32));
        // The longest side decides: 4 wide and 16 high gives sizeScale 8.
        let mut narrow = [0u8; 4];
        intra_variant_mask_row(II_H_PRED, 0, 4, 16, &mut narrow);
        assert_eq!(narrow, [II_WEIGHTS_1D[0], II_WEIGHTS_1D[8], II_WEIGHTS_1D[16], II_WEIGHTS_1D[24]]);
        // Nothing falls outside the table, whatever dimensions come in.
        let mut wide = [0u8; 128];
        for i in [0, 1, 127, 500] {
            intra_variant_mask_row(II_SMOOTH_PRED, i, 128, 1, &mut wide);
            intra_variant_mask_row(II_V_PRED, i, 3, 5, &mut wide[..3]);
        }
    }
}
