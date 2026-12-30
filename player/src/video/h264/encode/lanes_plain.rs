//! The same eight numbers at a time, in plain Rust: for other processors, and as
//! the reference for the other two in the tests.
use std::ops::{Add, BitAnd, Sub};

/// Eight bytes.
#[derive(Clone, Copy)]
pub struct Bytes([u8; 8]);

/// Eight numbers of sixteen bits.
#[derive(Clone, Copy)]
pub struct Wide([i16; 8]);

/// Sixteen bytes.
#[derive(Clone, Copy)]
pub struct Row([u8; 16]);

/// The sum of differences.
#[derive(Clone, Copy)]
pub struct Sum(u32);

impl Sum {
    pub fn zero() -> Sum {
        Sum(0)
    }

    pub fn sad(self, a: Row, b: Row) -> Sum {
        Sum(self.0 + a.0.iter().zip(b.0).map(|(a, b)| u32::from(a.abs_diff(b))).sum::<u32>())
    }

    pub fn all(self) -> u32 {
        self.0
    }
}

impl Bytes {
    pub fn load(s: &[u8]) -> Bytes {
        Bytes(s[..8].try_into().unwrap())
    }

    pub fn load4(s: &[u8]) -> Bytes {
        Bytes([s[0], s[1], s[2], s[3], 0, 0, 0, 0])
    }

    pub fn store(self, d: &mut [u8]) {
        d[..8].copy_from_slice(&self.0);
    }

    pub fn store4(self, d: &mut [u8]) {
        d[..4].copy_from_slice(&self.0[..4]);
    }

    pub fn avg(self, other: Bytes) -> Bytes {
        Bytes(std::array::from_fn(|i| ((u16::from(self.0[i]) + u16::from(other.0[i]) + 1) >> 1) as u8))
    }

    pub fn wide(self) -> Wide {
        Wide(self.0.map(i16::from))
    }
}

impl Row {
    pub fn load(s: &[u8]) -> Row {
        Row(s[..16].try_into().unwrap())
    }

    pub fn store(self, d: &mut [u8]) {
        d[..16].copy_from_slice(&self.0);
    }

    pub fn join(low: Bytes, high: Bytes) -> Row {
        Row(std::array::from_fn(|i| if i < 8 { low.0[i] } else { high.0[i - 8] }))
    }

    pub fn halves(self) -> [Wide; 2] {
        [0, 8].map(|at| Bytes::load(&self.0[at..]).wide())
    }

    pub fn avg(self, other: Row) -> Row {
        Row(std::array::from_fn(|i| ((u16::from(self.0[i]) + u16::from(other.0[i]) + 1) >> 1) as u8))
    }
}

impl Wide {
    fn each(self, other: Wide, f: impl Fn(i16, i16) -> i16) -> Wide {
        Wide(std::array::from_fn(|i| f(self.0[i], other.0[i])))
    }

    pub fn zero() -> Wide {
        Wide([0; 8])
    }

    pub fn splat(v: i16) -> Wide {
        Wide([v; 8])
    }

    pub fn load(s: &[i16]) -> Wide {
        Wide(s[..8].try_into().unwrap())
    }

    pub fn store(self, d: &mut [i16]) {
        d[..8].copy_from_slice(&self.0);
    }

    pub fn shl<const N: i32>(self) -> Wide {
        Wide(self.0.map(|v| v << N))
    }

    pub fn shr<const N: i32>(self) -> Wide {
        Wide(self.0.map(|v| v >> N))
    }

    pub fn max(self, other: Wide) -> Wide {
        self.each(other, i16::max)
    }

    pub fn mul(self, other: Wide) -> Wide {
        self.each(other, i16::wrapping_mul)
    }

    pub fn bytes(self) -> Bytes {
        Bytes(self.0.map(|v| v.clamp(0, 255) as u8))
    }

    pub fn abs(self) -> Wide {
        self.max(Wide::zero() - self)
    }

    pub fn high(self, other: Wide) -> Wide {
        self.each(other, |a, b| ((u32::from(a as u16) * u32::from(b as u16)) >> 16) as i16)
    }

    pub fn down(self, count: u32) -> Wide {
        Wide(self.0.map(|v| (v as u16 >> count) as i16))
    }

    pub fn signed(self, of: Wide) -> Wide {
        self.each(of, |v, s| if s < 0 { v.wrapping_neg() } else { v })
    }

    pub fn or(self, other: Wide) -> Wide {
        self.each(other, |a, b| a | b)
    }

    pub fn filled(self) -> [bool; 2] {
        [0, 4].map(|at| self.0[at..at + 4].iter().any(|&v| v != 0))
    }

    pub fn dot(self, other: Wide) -> i32 {
        self.0.iter().zip(other.0).map(|(&a, b)| i32::from(a) * i32::from(b)).sum()
    }
}

impl Add for Wide {
    type Output = Wide;

    fn add(self, other: Wide) -> Wide {
        self.each(other, i16::wrapping_add)
    }
}

impl Sub for Wide {
    type Output = Wide;

    fn sub(self, other: Wide) -> Wide {
        self.each(other, i16::wrapping_sub)
    }
}

impl BitAnd for Wide {
    type Output = Wide;

    fn bitand(self, other: Wide) -> Wide {
        self.each(other, |a, b| a & b)
    }
}

/// j from six rows of b1 (8-245 and 8-247).
pub fn centre(r: [Wide; 6]) -> Bytes {
    Bytes(std::array::from_fn(|i| {
        let [a, b, c, d, e, f] = r.map(|r| i32::from(r.0[i]));
        ((a - 5 * b + 20 * c + 20 * d - 5 * e + f + 512) >> 10).clamp(0, 255) as u8
    }))
}

pub fn turn4(r: [Wide; 4]) -> [Wide; 4] {
    std::array::from_fn(|row| Wide(std::array::from_fn(|i| r[i % 4].0[i / 4 * 4 + row])))
}

pub fn turn8(r: [Wide; 8]) -> [Wide; 8] {
    std::array::from_fn(|row| Wide(std::array::from_fn(|i| r[i].0[row])))
}
