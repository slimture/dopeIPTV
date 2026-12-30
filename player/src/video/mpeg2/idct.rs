//! From frequencies to pixels, with floats to stay close to the standard. The rows are computed
//! one wave at a time, because most blocks have only a few. The columns are computed eight at
//! once, split into even and odd waves.
//!
//! All paths compute exactly the same thing in the same order, so the result is equal to the
//! last bit.
use crate::video::lanes::{Lanes, Reals, Way, Work};

/// cos(n * pi / 16) / 2, and for n = 0 what the DC should have.
const C: [f32; 8] = [0.353_553_4, 0.490_392_64, 0.461_939_77, 0.415_734_8, 0.353_553_4, 0.277_785_12, 0.191_341_72, 0.097_545_16];

/// Each wave in the eight points.
static WAVES: [[f32; 8]; 8] = {
    let mut waves = [[C[0]; 8]; 8];
    let mut u = 1;
    while u < 8 {
        let mut x = 0;
        while x < 8 {
            // The full turn is 32 steps.
            let angle = (2 * x + 1) * u % 32;
            let angle = if angle > 16 { 32 - angle } else { angle };
            waves[u][x] = if angle < 8 { C[angle] } else if angle == 8 { 0.0 } else { -C[16 - angle] };
            x += 1;
        }
        u += 1;
    }
    waves
};

/// A block, with the rows computed as the values come: then they need no loop of their own,
/// whose end the processor predicts wrong.
#[repr(align(32))]
pub struct Block([[f32; 8]; 8]);

/// Adds a value to its row, as a wave.
struct Wave<'a> {
    rows: &'a mut [[f32; 8]; 8],
    place: usize,
    value: i32,
}

impl Wave<'_> {
    #[inline(always)]
    fn add<R: Reals>(self) {
        let row = &mut self.rows[self.place >> 3 & 7];
        let wave = R::read(&WAVES[self.place & 7]);
        R::read(row).plus(R::all(self.value as f32).times(wave)).keep(row);
    }
}

impl Work for Wave<'_> {
    type Out = ();
    #[inline(always)]
    fn plain(self) {
        self.add::<[f32; 8]>();
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        self.add::<V::Reals>();
    }
}

/// Clears the rows.
struct Clear<'a>(&'a mut [[f32; 8]; 8]);

impl Work for Clear<'_> {
    type Out = ();
    fn plain(self) {
        *self.0 = [[0.0; 8]; 8];
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let zero = <V::Reals as Reals>::all(0.0);
        let [a, b, c, d, e, f, g, h] = self.0;
        zero.keep(a);
        zero.keep(b);
        zero.keep(c);
        zero.keep(d);
        zero.keep(e);
        zero.keep(f);
        zero.keep(g);
        zero.keep(h);
    }
}

impl Block {
    pub fn new() -> Self {
        Self([[0.0; 8]; 8])
    }

    /// # Safety
    /// The processor must support `W`.
    #[inline(always)]
    pub unsafe fn clear<W: Way>(&mut self) {
        // SAFETY: guaranteed by the caller.
        unsafe { W::go(Clear(&mut self.0)) }
    }

    /// A twelve-bit value. Each position gets a value at most once, and the order decides how the
    /// floats are rounded.
    ///
    /// # Safety
    /// The processor must support `W`.
    #[inline(always)]
    pub unsafe fn push<W: Way>(&mut self, place: usize, value: i32) {
        // SAFETY: guaranteed by the caller.
        unsafe { W::go(Wave { rows: &mut self.0, place, value }) };
    }
}

/// The eight rows, from the waves upright.
#[inline(always)]
fn transform<R: Reals>(rows: &[[f32; 8]; 8]) -> [R; 8] {
    let by = |i: usize| R::all(C[i]);
    // Row by row: `map` over the registers becomes a call of its own through memory.
    let (r0, r1, r2, r3) = (R::read(&rows[0]), R::read(&rows[1]), R::read(&rows[2]), R::read(&rows[3]));
    let (r4, r5, r6, r7) = (R::read(&rows[4]), R::read(&rows[5]), R::read(&rows[6]), R::read(&rows[7]));
    let (sum, gap) = (r0.plus(r4).times(by(4)), r0.minus(r4).times(by(4)));
    let low = r2.times(by(2)).plus(r6.times(by(6)));
    let high = r2.times(by(6)).minus(r6.times(by(2)));
    let even = [sum.plus(low), gap.plus(high), gap.minus(high), sum.minus(low)];
    let odd = [
        r1.times(by(1)).plus(r3.times(by(3))).plus(r5.times(by(5))).plus(r7.times(by(7))),
        r1.times(by(3)).minus(r3.times(by(7))).minus(r5.times(by(1))).minus(r7.times(by(5))),
        r1.times(by(5)).minus(r3.times(by(1))).plus(r5.times(by(7))).plus(r7.times(by(3))),
        r1.times(by(7)).minus(r3.times(by(5))).plus(r5.times(by(3))).minus(r7.times(by(1))),
    ];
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

/// Computes the block and puts it in eight rows from `to`.
///
/// Whoever makes one of these promises that eight bytes can be read and written in the rows,
/// `step` bytes apart.
pub struct Lay<'a> {
    pub block: &'a Block,
    pub to: *mut u8,
    pub step: usize,
    /// Added to what is there, otherwise it is replaced.
    pub add: bool,
}

/// The same result as `Lay` for a block with only DC, `level`, and a one at position 63 when it
/// is even.
pub struct LayFlat {
    pub level: i32,
    pub to: *mut u8,
    pub step: usize,
    pub add: bool,
}

impl LayFlat {
    /// Every pixel is the DC divided by eight. Only an exact half is affected by the small bit in
    /// the last value, which changes sign at every pixel.
    #[inline(always)]
    fn parts(&self) -> (i32, bool) {
        ((self.level + 4) >> 3, self.level & 7 == 4)
    }
}

impl Work for LayFlat {
    type Out = ();
    fn plain(self) {
        let (whole, wavy) = self.parts();
        for i in 0..64 {
            // SAFETY: guaranteed by the caller.
            let to = unsafe { &mut *self.to.add(i / 8 * self.step + i % 8) };
            let base = if self.add { i32::from(*to) } else { 0 };
            *to = (base + whole - i32::from(wavy && (i / 8 + i) % 2 == 1)).clamp(0, 255) as u8;
        }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let (whole, wavy) = self.parts();
        let whole = V::all(whole as i16);
        let mut rows = [whole; 2];
        if wavy {
            // Minus one at every other pixel, and at the other pixels in the next row.
            let (even, odd) = (V::uneven(), V::uneven().swap2());
            let second = V::halves(0, -1);
            rows = [whole.plus(even.choose(odd, second)), whole.plus(odd)];
        }
        for y in (0..8).step_by(V::N / 8) {
            // SAFETY: guaranteed by the caller.
            unsafe {
                let line = [self.to.add(y * self.step), self.to.wrapping_add((y + 1) * self.step)];
                let new = rows[y % 2];
                (if self.add { new.plus(V::read_two(line.map(|p| p.cast_const()))) } else { new }).write_two(line);
            }
        }
    }
}

impl Lay<'_> {
    /// # Safety
    /// Eight bytes must be readable and writable in eight rows from `to`.
    #[inline(always)]
    unsafe fn all<R: Reals>(self) {
        let rows = transform::<R>(&self.block.0);
        for y in [0, 2, 4, 6] {
            // SAFETY: guaranteed by the caller.
            unsafe { R::lay_two([rows[y], rows[y + 1]], [y, y + 1].map(|y| self.to.add(y * self.step)), self.add) };
        }
    }
}

impl Work for Lay<'_> {
    type Out = ();
    fn plain(self) {
        // SAFETY: guaranteed by the caller.
        unsafe { self.all::<[f32; 8]>() }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: guaranteed by the caller.
        unsafe { self.all::<V::Reals>() }
    }
}

/// The whole block as values, from -256 to 255.
pub fn idct(input: &[i32; 64]) -> [i32; 64] {
    let mut rows = [[0.0; 8]; 8];
    for (place, &value) in input.iter().enumerate().filter(|v| *v.1 != 0) {
        Wave { rows: &mut rows, place, value }.plain();
    }
    let rows = transform::<[f32; 8]>(&rows);
    std::array::from_fn(|i| ((rows[i / 8][i % 8] + 1024.5) as i32 - 1024).clamp(-256, 255))
}

#[cfg(test)]
mod prov {
    use super::*;
    use crate::video::lanes::{Path, Simple};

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
            // SAFETY: the plain path always works. All paths compute the rows the same way.
            unsafe {
                values.iter().enumerate().filter(|v| *v.1 != 0).for_each(|(place, &v)| block.push::<Simple>(place, v));
            }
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
                    path.run(Lay { block: &block, to: data.as_mut_ptr(), step: 11, add });
                    assert_eq!(data, wanted, "{path:?}");
                }
            }
        }
    }

    #[test]
    fn bara_likstrom_ger_samma_som_hela_rakningen() {
        for level in -2048..2048 {
            let mut block = Block::new();
            // SAFETY: the plain path always works.
            unsafe {
                block.push::<Simple>(0, level);
                if level & 1 == 0 {
                    block.push::<Simple>(63, 1);
                }
            }
            for add in [false, true] {
                let before: Vec<u8> = (0..8 * 11).map(|k| ((k * 37 + level) % 256) as u8).collect();
                let mut wanted = before.clone();
                Path::PLAIN.run(Lay { block: &block, to: wanted.as_mut_ptr(), step: 11, add });
                for path in Path::all() {
                    let mut data = before.clone();
                    path.run(LayFlat { level, to: data.as_mut_ptr(), step: 11, add });
                    assert_eq!(data, wanted, "{path:?} {level}");
                }
            }
        }
    }
}
