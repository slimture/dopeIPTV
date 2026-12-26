//! Från frekvenser till bildpunkter, med flyttal för att ligga nära
//! standarden. Raderna räknas en våg i taget, för de flesta block har bara
//! några få. Kolumnerna räknas åtta samtidigt, delade i jämna och udda vågor.
//!
//! Alla vägar räknar exakt samma sak i samma ordning, så svaret blir lika
//! till sista biten.
use crate::video::lanes::{Lanes, Path, Reals, Work};

/// cos(n * pi / 16) / 2, och för n = 0 det som likströmmen ska ha.
const C: [f32; 8] = [0.353_553_4, 0.490_392_64, 0.461_939_77, 0.415_734_8, 0.353_553_4, 0.277_785_12, 0.191_341_72, 0.097_545_16];

/// Varje våg i de åtta punkterna.
static WAVES: [[f32; 8]; 8] = {
    let mut waves = [[C[0]; 8]; 8];
    let mut u = 1;
    while u < 8 {
        let mut x = 0;
        while x < 8 {
            // Hela varvet är 32 steg.
            let angle = (2 * x + 1) * u % 32;
            let angle = if angle > 16 { 32 - angle } else { angle };
            waves[u][x] = if angle < 8 { C[angle] } else if angle == 8 { 0.0 } else { -C[16 - angle] };
            x += 1;
        }
        u += 1;
    }
    waves
};

/// Ett blocks värden som inte är noll: plats och styrka.
pub struct Block {
    values: [(u8, i16); 64],
    count: usize,
}

impl Block {
    pub fn new() -> Self {
        Self { values: [(0, 0); 64], count: 0 }
    }

    #[inline(always)]
    pub fn clear(&mut self) {
        self.count = 0;
    }

    /// Högst 64 värden, platser under 64 och styrkor på tolv bitar.
    #[inline(always)]
    pub fn push(&mut self, place: usize, value: i32) {
        self.values[self.count] = (place as u8 & 63, value as i16);
        self.count += 1;
    }

    fn values(&self) -> &[(u8, i16)] {
        &self.values[..self.count]
    }
}

/// De åtta raderna, och vilka vågor som bidrar på högkant.
#[inline(always)]
fn transform<R: Reals>(values: &[(u8, i16)]) -> [R; 8] {
    let mut rows = [R::all(0.0); 8];
    let mut filled = 0u32;
    for &(place, value) in values {
        let (y, u) = (usize::from(place >> 3) & 7, usize::from(place & 7));
        filled |= 1 << y;
        rows[y] = rows[y].plus(R::all(f32::from(value)).times(R::read(&WAVES[u])));
    }
    let by = |i: usize| R::all(C[i]);
    let [r0, r1, r2, r3, r4, r5, r6, r7] = rows;
    let (even, odd);
    if filled < 2 {
        return [r0.times(by(4)); 8];
    } else if filled < 16 {
        let sum = r0.times(by(4));
        let (low, high) = (r2.times(by(2)), r2.times(by(6)));
        even = [sum.plus(low), sum.plus(high), sum.minus(high), sum.minus(low)];
        odd = [
            r1.times(by(1)).plus(r3.times(by(3))),
            r1.times(by(3)).minus(r3.times(by(7))),
            r1.times(by(5)).minus(r3.times(by(1))),
            r1.times(by(7)).minus(r3.times(by(5))),
        ];
    } else {
        let (sum, gap) = (r0.plus(r4).times(by(4)), r0.minus(r4).times(by(4)));
        let low = r2.times(by(2)).plus(r6.times(by(6)));
        let high = r2.times(by(6)).minus(r6.times(by(2)));
        even = [sum.plus(low), gap.plus(high), gap.minus(high), sum.minus(low)];
        odd = [
            r1.times(by(1)).plus(r3.times(by(3))).plus(r5.times(by(5))).plus(r7.times(by(7))),
            r1.times(by(3)).minus(r3.times(by(7))).minus(r5.times(by(1))).minus(r7.times(by(5))),
            r1.times(by(5)).minus(r3.times(by(1))).plus(r5.times(by(7))).plus(r7.times(by(3))),
            r1.times(by(7)).minus(r3.times(by(5))).plus(r5.times(by(3))).minus(r7.times(by(1))),
        ];
    }
    [
        even[0].plus(odd[0]),
        even[1].plus(odd[1]),
        even[2].plus(odd[2]),
        even[3].plus(odd[3]),
        even[3].minus(odd[3]),
        even[2].minus(odd[2]),
        even[1].minus(odd[1]),
        even[0].minus(odd[0]),
    ]
}

struct Lay<'a> {
    values: &'a [(u8, i16)],
    to: *mut u8,
    step: usize,
    /// Läggs till det som finns, annars ersätts det.
    add: bool,
}

impl Lay<'_> {
    /// # Safety
    /// Åtta byte ska gå att läsa och skriva i åtta rader från `to`.
    #[inline(always)]
    unsafe fn all<R: Reals>(self) {
        for (y, row) in transform::<R>(self.values).into_iter().enumerate() {
            // SAFETY: lovat av den som anropar.
            unsafe { row.lay(self.to.add(y * self.step), self.add) };
        }
    }
}

impl Work for Lay<'_> {
    type Out = ();
    fn plain(self) {
        // SAFETY: `Lay` görs bara i `lay`, som har kontrollerat rutan.
        unsafe { self.all::<[f32; 8]>() }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: som ovan.
        unsafe { self.all::<V::Reals>() }
    }
}

/// Räknar fram blocket och lägger det i `data`, åtta rader från `at`.
#[inline]
pub fn lay(path: Path, block: &Block, data: &mut [u8], at: usize, step: usize, add: bool) {
    assert!(at < data.len() && step <= data.len() && at + 7 * step + 8 <= data.len());
    // SAFETY: hela rutan ligger i `data`, enligt raden ovan.
    let to = unsafe { data.as_mut_ptr().add(at) };
    path.run(Lay { values: block.values(), to, step, add });
}

/// Hela blocket som tal, från -256 till 255.
pub fn idct(input: &[i32; 64]) -> [i32; 64] {
    let mut block = Block::new();
    for (place, &value) in input.iter().enumerate().filter(|v| *v.1 != 0) {
        block.push(place, value);
    }
    let rows = transform::<[f32; 8]>(block.values());
    std::array::from_fn(|i| ((rows[i / 8][i % 8] + 1024.5) as i32 - 1024).clamp(-256, 255))
}

#[cfg(test)]
mod prov {
    use super::*;

    fn blocks() -> impl Iterator<Item = [i32; 64]> {
        let mut state = 0x9e37_79b9_7f4a_7c15u64;
        let mut next = move || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state
        };
        (0..4000).map(move |i| {
            let mut block = [0; 64];
            let (count, rows) = ([1, 3, 10, 64][i % 4], [1, 4, 8][i / 4 % 3]);
            for _ in 0..count {
                let at = next() as usize % (8 * rows);
                block[at] = match i / 12 % 3 {
                    0 => [-2048, 2047][next() as usize % 2],
                    1 => next() as i32 % 40,
                    _ => next() as i32 % 2048,
                };
            }
            block
        })
    }

    #[test]
    fn nära_standardens_formel() {
        for block in blocks() {
            let ours = idct(&block);
            for (i, &ours) in ours.iter().enumerate() {
                let wave = |u: usize, x: usize| {
                    let scale = if u == 0 { 0.125f64.sqrt() } else { 0.5 };
                    scale * ((2 * x + 1) as f64 * u as f64 * std::f64::consts::PI / 16.0).cos()
                };
                let exact: f64 = (0..64).map(|k| f64::from(block[k]) * wave(k / 8, i / 8) * wave(k % 8, i % 8)).sum();
                let near = [-0.01, 0.01].map(|d| ((exact + d + 0.5).floor() as i32).clamp(-256, 255));
                assert!(near.contains(&ours), "{exact} blev {ours}");
            }
        }
    }

    #[test]
    fn alla_vägar_ger_samma_punkter() {
        for (i, values) in blocks().enumerate() {
            let mut block = Block::new();
            values.iter().enumerate().filter(|v| *v.1 != 0).for_each(|(place, &v)| block.push(place, v));
            let before: Vec<u8> = (0..8 * 11).map(|k| ((k * 37 + i * 91) % 256) as u8).collect();
            let rest = idct(&values);
            for add in [false, true] {
                let mut wanted = before.clone();
                for y in 0..8 {
                    for x in 0..8 {
                        let to = &mut wanted[y * 11 + x];
                        *to = (rest[y * 8 + x] + if add { i32::from(*to) } else { 0 }).clamp(0, 255) as u8;
                    }
                }
                for path in Path::all() {
                    let mut data = before.clone();
                    lay(path, &block, &mut data, 0, 11, add);
                    assert_eq!(data, wanted, "{path:?}");
                }
            }
        }
    }
}
