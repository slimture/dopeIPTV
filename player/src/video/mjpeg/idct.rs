//! The same transform as `mpeg2::idct`, split into even and odd waves and with eight columns at
//! a time, because JPEG has many full blocks.

type Rows = [[f32; 8]; 8];

/// One pass upright, and then turned on its side.
#[inline(always)]
fn pass(r: &Rows) -> Rows {
    // cos(n * pi / 16) / 2
    const C: [f32; 8] = [0.353_553_4, 0.490_392_64, 0.461_939_77, 0.415_734_8, 0.353_553_4, 0.277_785_12, 0.191_341_72, 0.097_545_16];
    let mut out = [[0f32; 8]; 8];
    // A column is independent of the others, so the compiler computes several at once.
    for n in 0..8 {
        let (sum, gap) = (C[4] * (r[0][n] + r[4][n]), C[4] * (r[0][n] - r[4][n]));
        let (low, high) = (C[2] * r[2][n] + C[6] * r[6][n], C[6] * r[2][n] - C[2] * r[6][n]);
        let (a, b, c, d) = (r[1][n], r[3][n], r[5][n], r[7][n]);
        let odd = [
            a * C[1] + b * C[3] + c * C[5] + d * C[7],
            a * C[3] - b * C[7] - c * C[1] - d * C[5],
            a * C[5] - b * C[1] + c * C[7] + d * C[3],
            a * C[7] - b * C[5] + c * C[3] - d * C[1],
        ];
        let even = [sum + low, gap + high, gap - high, sum - low];
        out[0][n] = even[0] + odd[0];
        out[1][n] = even[1] + odd[1];
        out[2][n] = even[2] + odd[2];
        out[3][n] = even[3] + odd[3];
        out[4][n] = even[3] - odd[3];
        out[5][n] = even[2] - odd[2];
        out[6][n] = even[1] - odd[1];
        out[7][n] = even[0] - odd[0];
    }
    let mut turned = [[0f32; 8]; 8];
    for y in 0..8 {
        for x in 0..8 {
            turned[x][y] = out[y][x];
        }
    }
    turned
}

/// The pixels, rounded and with 128 added.
pub fn idct(input: &[i32; 64]) -> [[u8; 8]; 8] {
    let mut rows = [[0f32; 8]; 8];
    for (row, values) in rows.iter_mut().zip(input.chunks_exact(8)) {
        row.iter_mut().zip(values).for_each(|(to, &v)| *to = v as f32);
    }
    let rows = pass(&pass(&rows));
    let mut out = [[0u8; 8]; 8];
    for (to, row) in out.iter_mut().zip(&rows) {
        for (to, v) in to.iter_mut().zip(row) {
            *to = (v + 128.5).clamp(0.0, 255.0) as i32 as u8;
        }
    }
    out
}
