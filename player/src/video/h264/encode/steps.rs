//! Stegen som koefficienterna delas med, för varje QP.
use super::lanes::Weight;
use crate::video::h264::decode::tables::{NORM_4X4, NORM_8X8, chroma_qp, norm_4x4_class, norm_8x8_class};
use std::sync::LazyLock;

/// Lägsta QP. Under det räcker inte sexton bitar till för 8x8, och bilden är
/// redan utan synliga fel.
pub const LOWEST: i32 = 12;
pub const HIGHEST: i32 = 51;

/// Allt som beror på QP.
pub struct Step {
    /// Två rader som upprepas i 4x4, och fyra i 8x8.
    pub small: [Weight; 2],
    pub large: [Weight; 4],
    /// Det som är kvar att skifta efter de sexton bitarna.
    pub down: u32,
    /// För DC, som delas en gång till: andelen och avrundningen.
    dc: (i64, i64),
    /// normAdjust för DC.
    norm: i32,
    qp: i32,
}

impl Step {
    /// `round` är hur stor del av ett steg som avrundas uppåt.
    fn new(qp: i32, round: f64) -> Self {
        let (m, down) = ((qp % 6) as usize, (qp / 6) as u32);
        // Basernas längd i kvadrat, fram och tillbaka: rad 0 är fyra ettor,
        // och raderna med udda nummer är ett och en halv.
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
        // Rad 0 och 4 är 8, de udda 9,03 och rad 2 och 6 är 5.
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

    /// En nivå för DC ur summan av blockens första koefficienter: halverad
    /// i luma, hel i kroma.
    pub fn dc(&self, sum: i32) -> i16 {
        let level = (i64::from(sum.abs()) * self.dc.0 + self.dc.1) >> (16 + self.down);
        if sum < 0 { -level as i16 } else { level as i16 }
    }

    /// Tillbaka till det första talet i varje block, för luma (8-321).
    pub fn luma_dc(&self, value: i32) -> i16 {
        let scaled = value * self.norm << (self.qp / 6);
        ((scaled + 2) >> 2) as i16
    }

    /// Och för kroma (8-326).
    pub fn chroma_dc(&self, value: i32) -> i16 {
        ((value * self.norm << (self.qp / 6)) >> 1) as i16
    }
}

/// Så stor del av ett steg avrundas uppåt. En halv är rätt för bilden, men
/// mindre sparar fler bitar än det förstör. Utprovat.
const ROUND: f64 = 0.2;

/// För varje QP. Efter dem samma steg, men så att bara grova medelvärden blir
/// kvar.
static STEPS: LazyLock<Vec<Step>> = LazyLock::new(|| {
    let every = |all: fn(Step) -> Step| (0..=HIGHEST).map(move |qp| all(Step::new(qp.max(LOWEST), ROUND)));
    every(|step| step).chain(every(Step::bare)).collect()
});

/// Vad ett blocks QP innebär.
#[derive(Clone, Copy)]
pub struct Cost {
    pub qp: u8,
    /// Vad en bit är värd i SATD, i sextondelar.
    pub price: u32,
    /// Nästan inget får skrivas: bufferten är tom, och högsta QP räcker inte.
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

/// Den växer som steget. Hur stor den är från början är utprovat.
fn price(qp: u8) -> u32 {
    (16.0 * 0.75 * ((f64::from(qp) - 12.0) / 6.0).exp2()).round() as u32
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::h264::decode::transform::Scaler;

    #[test]
    fn delning_och_skalning_tar_ut_varandra() {
        // MF ur standardens formler: 13107, 8066 och 5243 för QP 0.
        let step = Step::new(12, 0.0);
        assert_eq!(step.small[0].share[..2], [26214u16 as i16, (2 * 8066) as i16]);
        assert_eq!(step.small[1].share[1], 2 * 5243);
        assert_eq!(step.large[0].share[..3], [13107, 12222, 16777]);
        assert_eq!((step.large[1].share[1], step.large[2].share[2], step.large[1].share[2]), (11428, 20972, 15481));
        // Vägen tillbaka är avkodarens.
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
