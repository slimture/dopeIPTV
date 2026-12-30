//! The steps that the coefficients are divided by, for each QP.
use super::lanes::Weight;
use crate::video::h264::decode::tables::{NORM_4X4, NORM_8X8, chroma_qp, norm_4x4_class, norm_8x8_class};
use std::sync::LazyLock;

/// Lowest QP. Below it sixteen bits are not enough for 8x8, and the picture is
/// already without visible errors.
pub const LOWEST: i32 = 12;
pub const HIGHEST: i32 = 51;

/// Everything that depends on QP.
pub struct Step {
    /// Two rows that are repeated in 4x4, and four in 8x8.
    pub small: [Weight; 2],
    pub large: [Weight; 4],
    /// What remains to shift after the sixteen bits.
    pub down: u32,
    /// For DC, which is divided once more: the share and the rounding.
    dc: (i64, i64),
    /// normAdjust for DC.
    norm: i32,
    qp: i32,
}

impl Step {
    /// `round` is how large a part of a step is rounded up.
    fn new(qp: i32, round: f64) -> Self {
        let (m, down) = ((qp % 6) as usize, (qp / 6) as u32);
        // The squared length of the bases, forward and back: row 0 is four ones,
        // and the rows with odd numbers are one and a half.
        let weight = |norm: u8, length: f64, up: i32| {
            let share = (4_194_304.0 / (f64::from(norm) * length)).round();
            let bias = round * f64::from(1u32 << (16 + down)) / share;
            (share as u16 as i16, bias as i16, i16::from(norm) << up)
        };
        let row = |f: &dyn Fn(usize) -> (i16, i16, i16)| {
            let all: [_; 8] = std::array::from_fn(f);
            Weight { share: all.map(|w| w.0), bias: all.map(|w| w.1), scale: all.map(|w| w.2) }
        };
        let small = std::array::from_fn(|u| {
            row(&|v| {
                let class = norm_4x4_class(u, v % 4);
                weight(NORM_4X4[m][class], [16.0, 25.0, 20.0][class], down as i32)
            })
        });
        // Rows 0 and 4 are 8, the odd ones 9.03 and rows 2 and 6 are 5.
        let long = |n: usize| [8.0, 9.031_25, 5.0, 9.031_25][n % 4];
        let large = std::array::from_fn(|u| row(&|v| weight(NORM_8X8[m][norm_8x8_class(u, v)], long(u) * long(v) / 4.0, down as i32 - 2)));
        let share = (2_097_152.0 / (f64::from(NORM_4X4[m][0]) * 16.0)).round();
        Self { small, large, down, dc: (share as i64, (round * f64::from(2u32 << (15 + down))) as i64), norm: i32::from(NORM_4X4[m][0]), qp }
    }

    fn bare(mut self) -> Self {
        for weight in self.small.iter_mut().chain(&mut self.large) {
            (weight.share, weight.bias) = ([0; 8], [0; 8]);
        }
        self.dc = (self.dc.0 / 4, 0);
        self
    }

    /// A level for DC from the sum of the blocks' first coefficients: halved
    /// in luma, whole in chroma.
    pub fn dc(&self, sum: i32) -> i16 {
        let level = (i64::from(sum.abs()) * self.dc.0 + self.dc.1) >> (16 + self.down);
        if sum < 0 { -level as i16 } else { level as i16 }
    }

    /// Back to the first number in each block, for luma (8-321).
    pub fn luma_dc(&self, value: i32) -> i16 {
        let scaled = value * self.norm << (self.qp / 6);
        ((scaled + 2) >> 2) as i16
    }

    /// And for chroma (8-326).
    pub fn chroma_dc(&self, value: i32) -> i16 {
        ((value * self.norm << (self.qp / 6)) >> 1) as i16
    }
}

/// This large a part of a step is rounded up. A half is right for the picture, but
/// less saves more bits than it ruins. Found by testing.
const ROUND: f64 = 0.2;

/// For each QP. After them the same step, but so that only coarse means
/// remain.
static STEPS: LazyLock<Vec<Step>> = LazyLock::new(|| {
    let every = |all: fn(Step) -> Step| (0..=HIGHEST).map(move |qp| all(Step::new(qp.max(LOWEST), ROUND)));
    every(|step| step).chain(every(Step::bare)).collect()
});

/// What a block's QP means.
#[derive(Clone, Copy)]
pub struct Cost {
    pub qp: u8,
    /// What a bit is worth in SATD, in sixteenths.
    pub price: u32,
    /// Almost nothing may be written: the buffer is empty, and the highest QP is not enough.
    bare: bool,
}

impl Cost {
    pub fn new(qp: u8, bare: bool) -> Self {
        Self { qp, price: price(qp), bare }
    }

    pub fn luma(&self) -> &'static Step {
        &STEPS[usize::from(self.qp) + if self.bare { STEPS.len() / 2 } else { 0 }]
    }

    pub fn chroma(&self) -> &'static Step {
        Self { qp: chroma_qp(i32::from(self.qp)) as u8, ..*self }.luma()
    }
}

/// It grows like the step. How large it is to begin with was found by testing.
fn price(qp: u8) -> u32 {
    (16.0 * 0.75 * ((f64::from(qp) - 12.0) / 6.0).exp2()).round() as u32
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::h264::decode::transform::Scaler;

    #[test]
    fn delning_och_skalning_tar_ut_varandra() {
        // MF from the formulas of the standard: 13107, 8066 and 5243 for QP 0.
        let step = Step::new(12, 0.0);
        assert_eq!(step.small[0].share[..2], [26214u16 as i16, (2 * 8066) as i16]);
        assert_eq!(step.small[1].share[1], 2 * 5243);
        assert_eq!(step.large[0].share[..3], [13107, 12222, 16777]);
        assert_eq!((step.large[1].share[1], step.large[2].share[2], step.large[1].share[2]), (11428, 20972, 15481));
        // The way back is the decoder's.
        for qp in LOWEST..=HIGHEST {
            let step = Step::new(qp, 0.5);
            let norm = |class: usize| u16::from(NORM_4X4[qp as usize % 6][class]) * 16;
            for level in [-9, -1, 1, 3] {
                assert_eq!(i32::from(step.small[1].scale[1]) * level, Scaler::new(qp, 4).apply(level, norm(1)));
                assert_eq!(i32::from(step.luma_dc(level)), Scaler::new(qp, 6).apply(level, norm(0)));
                assert_eq!(i32::from(step.chroma_dc(level)), Scaler::chroma_dc(qp).apply(level, norm(0)));
                let large = u16::from(NORM_8X8[qp as usize % 6][3]) * 16;
                assert_eq!(i32::from(step.large[0].scale[1]) * level, Scaler::new(qp, 6).apply(level, large));
            }
        }
        assert_eq!([price(12), price(24)], [12, 48]);
    }
}
