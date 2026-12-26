//! Ett bildprov: en byte, eller två när bitdjupet är över åtta.
use std::fmt::Debug;

use crate::video::Samples;

/// En skalad koefficient, eller en skillnad i ett block utan transform.
pub trait Coef: Copy + Default + PartialEq + Eq + Debug + 'static {
    /// Slår runt.
    fn put(value: i32) -> Self;
    fn get(self) -> i32;
}

impl Coef for i16 {
    #[inline(always)]
    fn put(value: i32) -> Self {
        value as i16
    }
    #[inline(always)]
    fn get(self) -> i32 {
        self.into()
    }
}

impl Coef for i32 {
    #[inline(always)]
    fn put(value: i32) -> Self {
        value
    }
    #[inline(always)]
    fn get(self) -> i32 {
        self
    }
}

pub trait Pixel: Copy + Default + PartialEq + Eq + Send + Sync + Debug + 'static {
    /// Med åtta bitar räknas transformerna i 16 bitar, som standarden
    /// lovar att det räcker till (8.5.12.2).
    const NARROW: bool;
    type Coef: Coef;
    fn get(self) -> i32;
    /// `value` ska redan ligga inom bitdjupet.
    fn put(value: i32) -> Self;

    /// Det som blir kvar av ett mellanresultat i transformerna.
    #[inline(always)]
    fn wrap(value: i32) -> i32 {
        if Self::NARROW { i32::from(value as i16) } else { value }
    }

    /// ( a + b + 1 ) >> 1, i så få bitar som det går: då ser kompilatorn
    /// att processorn har en instruktion för det.
    fn mean(a: Self, b: Self) -> Self;

    /// Clip1.
    #[inline(always)]
    fn clip(value: i32, max: i32) -> Self {
        Self::put(value.clamp(0, max))
    }

    /// Proven som den sort de är.
    fn samples(samples: &[Self]) -> Samples<'_>;
}

impl Pixel for u8 {
    const NARROW: bool = true;
    type Coef = i16;

    fn samples(samples: &[Self]) -> Samples<'_> {
        Samples::U8(samples)
    }

    #[inline(always)]
    fn mean(a: Self, b: Self) -> Self {
        ((u16::from(a) + u16::from(b) + 1) >> 1) as Self
    }

    #[inline(always)]
    fn get(self) -> i32 {
        i32::from(self)
    }

    #[inline(always)]
    fn put(value: i32) -> Self {
        value as u8
    }
}

impl Pixel for u16 {
    const NARROW: bool = false;
    type Coef = i32;

    fn samples(samples: &[Self]) -> Samples<'_> {
        Samples::U16(samples)
    }

    #[inline(always)]
    fn mean(a: Self, b: Self) -> Self {
        ((u32::from(a) + u32::from(b) + 1) >> 1) as Self
    }

    #[inline(always)]
    fn get(self) -> i32 {
        i32::from(self)
    }

    #[inline(always)]
    fn put(value: i32) -> Self {
        value as u16
    }
}
