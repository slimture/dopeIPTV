//! Pixels fetched from another picture, in quarter steps (8.3.6.5).
pub type Vector = [i32; 2];

/// A plane to fetch from, or every other line of it. Outside it the edge is repeated.
#[derive(Clone, Copy)]
pub struct Source<'a> {
    pub data: &'a [u8],
    pub stride: usize,
    pub width: i32,
    pub height: i32,
    /// The lines come from two points in time, so the edge is repeated from the right one of them.
    pub woven: bool,
    /// Only the even or the odd lines.
    pub field: Option<usize>,
}

/// The largest area including the extra for the filter.
const SIDE: usize = 24;

impl<'a> Source<'a> {
    #[inline]
    fn area<'b>(&self, left: i32, top: i32, w: usize, h: usize, spare: &'b mut [u8; SIDE * SIDE]) -> (&'b [u8], usize)
    where
        'a: 'b,
    {
        let (first, each) = self.field.map_or((0, 1), |odd| (odd as i32, 2));
        let below = first + (top + h as i32 - 1) * each;
        if left >= 0 && top >= 0 && left + w as i32 <= self.width && below < self.height {
            return (&self.data[(first + top * each) as usize * self.stride + left as usize..], each as usize * self.stride);
        }
        for (y, line) in spare.chunks_exact_mut(SIDE).enumerate().take(h) {
            let y = first + (top + y as i32) * each;
            let y = if !self.woven || self.height < 2 {
                y.clamp(0, self.height - 1)
            } else if y < 0 {
                y & 1
            } else if y >= self.height {
                self.height - 2 + ((y ^ self.height) & 1)
            } else {
                y
            };
            let row = &self.data[y as usize * self.stride..][..self.width as usize];
            for (x, pixel) in line[..w].iter_mut().enumerate() {
                *pixel = row[(left + x as i32).clamp(0, self.width - 1) as usize];
            }
        }
        (&spare[..], SIDE)
    }

    /// Between the four nearest. `v` is in quarter pixels.
    pub fn bilinear<const W: usize>(&self, at: [i32; 2], v: Vector, h: usize, rounding: i32, out: &mut [u8], step: usize) {
        let (fx, fy) = ((v[0] & 3) as u32, (v[1] & 3) as u32);
        let mut spare = [0; SIDE * SIDE];
        let (area, stride) = self.area(at[0] + (v[0] >> 2), at[1] + (v[1] >> 2), W + 1, h + 1, &mut spare);
        let add = 8 - rounding as u32;
        for y in 0..h {
            let to: &mut [u8; W] = out[y * step..].first_chunk_mut().unwrap();
            let a = &area[y * stride..][..W + 1];
            if fx == 0 && fy == 0 {
                to.copy_from_slice(&a[..W]);
                continue;
            }
            let b = &area[(y + 1) * stride..][..W + 1];
            for x in 0..W {
                let line = |r: &[u8]| (4 - fx) * u32::from(r[x]) + fx * u32::from(r[x + 1]);
                to[x] = (((4 - fy) * line(a) + fy * line(b) + add) >> 4) as u8;
            }
        }
    }

    /// From four pixels in each direction, first vertically and then horizontally.
    pub fn bicubic<const W: usize>(&self, at: [i32; 2], v: Vector, h: usize, rounding: i32, out: &mut [u8], step: usize) {
        let (fx, fy) = ((v[0] & 3) as usize, (v[1] & 3) as usize);
        let mut spare = [0; SIDE * SIDE];
        let (area, stride) = self.area(at[0] + (v[0] >> 2) - 1, at[1] + (v[1] >> 2) - 1, W + 3, h + 3, &mut spare);
        const FILTERS: [[i32; 4]; 4] = [[0, 64, 0, 0], [-4, 53, 18, -3], [-1, 9, 9, -1], [-3, 18, 53, -4]];
        let shift = |f: usize| if f == 2 { 4 } else { 6 };
        let (across, down) = (FILTERS[fx], FILTERS[fy]);
        match (fx, fy) {
            (0, 0) => {
                for y in 0..h {
                    out[y * step..][..W].copy_from_slice(&area[(y + 1) * stride + 1..][..W]);
                }
            }
            (0, _) => {
                let (shift, add) = (shift(fy), (1 << (shift(fy) - 1)) - 1 + rounding);
                for y in 0..h {
                    let r: [&[u8; W]; 4] = std::array::from_fn(|k| area[(y + k) * stride + 1..].first_chunk().unwrap());
                    let sums: [i32; W] = four(r, down);
                    let to: &mut [u8; W] = out[y * step..].first_chunk_mut().unwrap();
                    for x in 0..W {
                        to[x] = ((sums[x] + add) >> shift).clamp(0, 255) as u8;
                    }
                }
            }
            (_, 0) => {
                let (shift, add) = (shift(fx), (1 << (shift(fx) - 1)) - rounding);
                for y in 0..h {
                    let r = &area[(y + 1) * stride..][..W + 3];
                    let r: [&[u8; W]; 4] = std::array::from_fn(|k| r[k..].first_chunk().unwrap());
                    let sums: [i32; W] = four(r, across);
                    let to: &mut [u8; W] = out[y * step..].first_chunk_mut().unwrap();
                    for x in 0..W {
                        to[x] = ((sums[x] + add) >> shift).clamp(0, 255) as u8;
                    }
                }
            }
            _ => {
                let first = shift(fx) + shift(fy) - 7;
                let add = (1 << (first - 1)) - 1 + rounding;
                for y in 0..h {
                    // The last three are taken separately, so that the width is known.
                    let mut middle = [0i16; SIDE];
                    let r: [&[u8]; 4] = std::array::from_fn(|k| &area[(y + k) * stride..][..W + 3]);
                    for from in [0, 3] {
                        let sums: [i32; W] = four(r.map(|r| r[from..].first_chunk().unwrap()), down);
                        let part: &mut [i16; W] = middle[from..].first_chunk_mut().unwrap();
                        for x in 0..W {
                            part[x] = ((sums[x] + add) >> first) as i16;
                        }
                    }
                    let r: [&[i16; W]; 4] = std::array::from_fn(|k| middle[k..].first_chunk().unwrap());
                    let sums: [i32; W] = four(r, across);
                    let to: &mut [u8; W] = out[y * step..].first_chunk_mut().unwrap();
                    for x in 0..W {
                        to[x] = ((sums[x] + 64 - rounding) >> 7).clamp(0, 255) as u8;
                    }
                }
            }
        }
    }
}

/// Four rows weighted and summed, pixel by pixel. Written out, because a loop
/// over the four becomes a call per pixel.
#[inline(always)]
fn four<const W: usize, T: Copy + Into<i32>>(r: [&[T; W]; 4], by: [i32; 4]) -> [i32; W] {
    let mut out = [0; W];
    for x in 0..W {
        let [a, b, c, d] = [r[0][x], r[1][x], r[2][x], r[3][x]].map(Into::into);
        out[x] = by[0] * a + by[1] * b + by[2] * c + by[3] * d;
    }
    out
}

const ROUND: [i32; 4] = [0, 0, 0, 1];

/// The chroma's motion from the luma's, preferably in half steps (8.3.5.4.3).
pub fn chroma(v: Vector, fast: bool) -> Vector {
    v.map(|c| {
        let c = (c + ROUND[(c & 3) as usize]) >> 1;
        // Closer to zero, to a half step.
        if fast && c & 1 != 0 { c - c.signum() } else { c }
    })
}

/// Between the two middle ones of three and four.
pub fn median3(a: i32, b: i32, c: i32) -> i32 {
    a.min(b).max(a.max(b).min(c))
}

pub fn median4(a: i32, b: i32, c: i32, d: i32) -> i32 {
    (a.min(b).max(c.min(d)) + a.max(b).min(c.max(d))) / 2
}

/// The motion for several blocks together, from those that have one. None when they are
/// too few.
pub fn together(vectors: &[Vector]) -> Option<Vector> {
    Some(std::array::from_fn(|n| match *vectors {
        [a, b] => (a[n] + b[n]) / 2,
        [a, b, c] => median3(a[n], b[n], c[n]),
        [a, b, c, d] => median4(a[n], b[n], c[n], d[n]),
        _ => 0,
    }))
    .filter(|_| vectors.len() >= 2)
}

/// Keeps the value within what the motion may be.
pub fn wrap(v: i32, range: i32) -> i32 {
    ((v + range) & (2 * range - 1)) - range
}
