//! Punkter hämtade ur en annan bild, mellan bildpunkterna (ISO 14496-2, 7.6.2).
use crate::video::Plane;

pub type Vector = [i32; 2];

/// Ett plan, eller varannan rad av det.
#[derive(Clone, Copy)]
pub struct View<'a> {
    pub data: &'a [u8],
    pub start: usize,
    pub step: usize,
    pub width: usize,
    pub height: usize,
}

impl<'a> View<'a> {
    /// `field` är den undre halvbilden om sant, eller hela bilden.
    pub fn new(plane: &'a Plane, field: Option<bool>) -> Self {
        let step = plane.stride << usize::from(field.is_some());
        let start = if field == Some(true) { plane.stride } else { 0 };
        Self { data: &plane.data, start, step, width: plane.stride, height: plane.data.len() / step }
    }

    /// Ett område, och avståndet mellan raderna. Utanför bilden upprepas kanten.
    #[inline]
    pub fn area<'b, const N: usize>(&self, left: i32, top: i32, w: usize, h: usize, spare: &'b mut [[u8; N]; N]) -> (&'b [u8], usize)
    where
        'a: 'b,
    {
        let (right, bottom) = (self.width as i32, self.height as i32);
        if left >= 0 && top >= 0 && left + w as i32 <= right && top + h as i32 <= bottom {
            let from = self.start + top as usize * self.step + left as usize;
            return (&self.data[from..], self.step);
        }
        for (y, line) in spare.iter_mut().enumerate().take(h) {
            // Kanten är hela bildens, också för en halvbild: så gör alla andra.
            let (first, apart) = ((self.start / self.width) as i32, (self.step / self.width) as i32);
            let row = (top.saturating_add(y as i32).saturating_mul(apart) + first).clamp(0, bottom * apart - 1) as usize * self.width;
            for (x, pixel) in line[..w].iter_mut().enumerate() {
                *pixel = self.data[row + left.saturating_add(x as i32).clamp(0, right - 1) as usize];
            }
        }
        (spare.as_flattened(), N)
    }

    /// Ett block från `at`, flyttat i halva punkter.
    #[inline]
    pub fn half<const W: usize>(&self, at: Vector, v: Vector, h: usize, rounding: i32, out: &mut [u8], step: usize) {
        let (fx, fy) = (v[0] & 1 != 0, v[1] & 1 != 0);
        let mut spare = [[0; SIDE]; SIDE];
        let (area, stride) = self.area(at[0] + (v[0] >> 1), at[1] + (v[1] >> 1), W + usize::from(fx), h + usize::from(fy), &mut spare);
        let wide = |p: u8| u16::from(p);
        let rounding = rounding as u16;
        for y in 0..h {
            let to: &mut [u8; W] = out[y * step..].first_chunk_mut().unwrap();
            let a = &area[y * stride..];
            match (fx, fy) {
                (false, false) => to.copy_from_slice(&a[..W]),
                (true, false) => {
                    let a = &a[..W + 1];
                    for x in 0..W {
                        to[x] = ((wide(a[x]) + wide(a[x + 1]) + 1 - rounding) >> 1) as u8;
                    }
                }
                (false, true) => {
                    let (a, b) = (&a[..W], &a[stride..stride + W]);
                    for x in 0..W {
                        to[x] = ((wide(a[x]) + wide(b[x]) + 1 - rounding) >> 1) as u8;
                    }
                }
                (true, true) => {
                    let (a, b) = (&a[..W + 1], &a[stride..stride + W + 1]);
                    for x in 0..W {
                        to[x] = ((wide(a[x]) + wide(a[x + 1]) + wide(b[x]) + wide(b[x + 1]) + 2 - rounding) >> 2) as u8;
                    }
                }
            }
        }
    }

    /// Ett block från `at`, flyttat i fjärdedels punkter.
    pub fn quarter<const W: usize, const H: usize>(&self, at: Vector, v: Vector, rounding: i32, out: &mut [u8], step: usize) {
        let (fx, fy) = (v[0] & 3, v[1] & 3);
        let mut spare = [[0; SIDE]; SIDE];
        let (area, stride) = self.area(at[0] + (v[0] >> 2), at[1] + (v[1] >> 2), W + usize::from(fx > 0), H + usize::from(fy > 0), &mut spare);
        // Först längs raderna, en rad mer än blocket har.
        let mut middle = [[0u8; W]; SIDE];
        for (to, from) in middle.iter_mut().zip(area.chunks(stride)).take(H + usize::from(fy > 0)) {
            if fx == 0 {
                to.copy_from_slice(&from[..W]);
                continue;
            }
            // Filtret når tre punkter utanför, och där speglas blocket.
            let mut e = [0i16; SIDE + 6];
            for (wide, &p) in e[3..W + 4].iter_mut().zip(from) {
                *wide = p.into();
            }
            for n in 0..3 {
                (e[2 - n], e[W + 4 + n]) = (e[3 + n], e[W + 3 - n]);
            }
            for (x, to) in to.iter_mut().enumerate() {
                let f = &e[x..x + 8];
                let half = filter([f[0], f[1], f[2], f[3], f[4], f[5], f[6], f[7]], rounding);
                *to = match fx {
                    1 => mean(half, f[3], rounding),
                    3 => mean(half, f[4], rounding),
                    _ => half as u8,
                };
            }
        }
        for y in 0..H {
            let to: &mut [u8; W] = out[y * step..].first_chunk_mut().unwrap();
            if fy == 0 {
                to.copy_from_slice(&middle[y]);
                continue;
            }
            // Samma spegling uppåt och nedåt.
            let row = |n: i32| {
                let n = y as i32 + n;
                let last = H as i32;
                &middle[if n < 0 { -1 - n } else if n > last { 2 * last + 1 - n } else { n } as usize]
            };
            let rows = [row(-3), row(-2), row(-1), row(0), row(1), row(2), row(3), row(4)];
            for x in 0..W {
                let f = rows.map(|r| i16::from(r[x]));
                let half = filter(f, rounding);
                to[x] = match fy {
                    1 => mean(half, f[3], rounding),
                    3 => mean(half, f[4], rounding),
                    _ => half as u8,
                };
            }
        }
    }
}

/// Det största området med det extra för filtret.
const SIDE: usize = 17;

/// 7.6.2.2: halvvägs mellan två punkter, ur åtta.
#[inline(always)]
fn filter(f: [i16; 8], rounding: i32) -> i16 {
    let sum = 20 * (f[3] + f[4]) - 6 * (f[2] + f[5]) + 3 * (f[1] + f[6]) - (f[0] + f[7]);
    ((sum + 16 - rounding as i16) >> 5).clamp(0, 255)
}

#[inline(always)]
fn mean(a: i16, b: i16, rounding: i32) -> u8 {
    ((a + b + 1 - rounding as i16) >> 1) as u8
}

/// Färgens rörelse i halva punkter, ur ljusets. Allt mellan två lägen blir ett halvt.
pub fn chroma(v: Vector) -> Vector {
    v.map(|c| c >> 1 | c & 1)
}

/// Och ur fyra vektorers summa (tabell 7-9).
pub fn chroma_of_four(sum: Vector) -> Vector {
    const PLACE: [i32; 16] = [0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2];
    sum.map(|c| {
        let size = c.unsigned_abs() as usize;
        (PLACE[size % 16] + size as i32 / 16 * 2) * c.signum()
    })
}
