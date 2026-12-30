//! Our own metadata for Dolby Vision, so that the test knows what it says.
#![allow(dead_code)]

/// Bits in a row, the most significant first.
#[derive(Default)]
struct Line(Vec<bool>);

impl Line {
    fn put(&mut self, value: u64, count: u32) {
        self.0.extend((0..count).rev().map(|n| value >> n & 1 != 0));
    }

    fn ue(&mut self, value: u64) {
        let length = 64 - (value + 1).leading_zeros();
        self.put(0, length - 1);
        self.put(value + 1, length);
    }

    /// A number with 23 bits after the point.
    fn fixed(&mut self, value: i64) {
        let whole = value >> 23;
        self.ue(if whole > 0 { whole as u64 * 2 - 1 } else { whole.unsigned_abs() * 2 });
        self.put((value & 0x7f_ffff) as u64, 23);
    }

    fn bytes(&self) -> Vec<u8> {
        self.0.chunks(8).map(|c| c.iter().enumerate().map(|(n, &b)| u8::from(b) << (7 - n)).sum()).collect()
    }
}

/// The numbers of a part, times 2 to the power of 23.
pub enum Part {
    Curve(Vec<i64>),
    Mixed(i64, Vec<i64>),
}

pub struct Told {
    /// For each color: the bounds, and one part between each.
    pub curves: [(Vec<u64>, Vec<Part>); 3],
    pub matrix: [i16; 9],
    pub offset: [u32; 3],
    pub eye: [i16; 9],
    /// Almost always true. False is the other profiles.
    pub five: bool,
    /// The layer on top in profile 7: the center, and the largest value, the slope and the threshold times
    /// 2 to the power of 23.
    pub second: Option<(u64, [i64; 3])>,
    /// The darkest, brightest and average of the scene, in PQ with twelve bits.
    pub light: Option<[u64; 3]>,
    /// The curves are those in an earlier picture, with this number.
    pub reuse: Option<u64>,
}

/// This is what an empty layer looks like (MEL), and one with a picture in it (FEL, the numbers from a
/// real film).
pub const MINIMAL: (u64, [i64; 3]) = (0, [ONE, 0, 0]);
pub const FULL: (u64, [i64; 3]) = (512, [1 << 20, 2048, 0]);

pub const ONE: i64 = 1 << 23;

impl Told {
    /// As in real files, with the colors straight through.
    pub fn usual() -> Self {
        Self {
            curves: [(); 3].map(|()| (vec![0, 1023], vec![Part::Curve(vec![0, ONE])])),
            matrix: [8192, 799, 1681, 8192, -933, 1091, 8192, 267, -5545],
            offset: [0, 1 << 27, 1 << 27],
            eye: [17081, -349, -349, -349, 17081, -349, -349, -349, 17081],
            five: true,
            second: None,
            light: None,
            reuse: None,
        }
    }

    /// Profile 8 on an HDR10 picture. With `bent` a little brighter in the middle and more saturated,
    /// otherwise exactly as the picture is.
    pub fn eight(bent: bool) -> Self {
        let curves = if bent {
            let part = |n: f64| (n * ONE as f64) as i64;
            let more = |own: usize| {
                let mut all = vec![0; 7];
                all[own] = part(1.04);
                (vec![0, 1023], vec![Part::Mixed(part(-0.02), all)])
            };
            [(vec![0, 512, 1023], vec![Part::Curve(vec![0, part(1.06), part(-0.06)]), Part::Curve(vec![0, part(1.06), part(-0.06)])]), more(1), more(2)]
        } else {
            Self::usual().curves
        };
        // These numbers are in all real files (here from FFmpeg's test files).
        Self {
            curves,
            matrix: [9574, 0, 13802, 9574, -1540, -5348, 9574, 17610, 0],
            offset: [16_777_216, 1 << 27, 1 << 27],
            eye: [7222, 8771, 390, 2654, 12430, 1300, 0, 422, 15962],
            five: false,
            ..Self::usual()
        }
    }

    /// Random curves close to the usual one, in several parts and of all kinds.
    pub fn random(next: &mut dyn FnMut(usize) -> usize) -> Self {
        let mut told = Self::usual();
        for (n, (limits, parts)) in told.curves.iter_mut().enumerate() {
            let count = 1 + next(8);
            let start = next(40) as u64;
            *limits = (0..=count as u64).map(|i| start + (1000 - start) * i / count as u64).collect();
            let mut near = |value: f64, by: f64| ((value + by * (next(2001) as f64 / 1000.0 - 1.0)) * ONE as f64) as i64;
            *parts = (0..count)
                .map(|i| match (i + n) % 3 {
                    2 if n > 0 => {
                        let order = 1 + i % 3;
                        let own = move |k: usize| if k == n { 1.0 } else { 0.0 };
                        Part::Mixed(near(0.0, 0.05), (0..7 * order).map(|k| near(own(k), 0.08)).collect())
                    }
                    0 => Part::Curve(vec![near(0.0, 0.05), near(1.0, 0.1)]),
                    _ => Part::Curve(vec![near(0.0, 0.05), near(0.8, 0.1), near(0.2, 0.1)]),
                })
                .collect();
        }
        told
    }

    /// The NAL unit, without a start code.
    pub fn nal(&self) -> Vec<u8> {
        let mut b = Line::default();
        for (value, count) in [(2, 6), (18, 11), (u64::from(!self.five), 4), (0, 4), (1, 1), (0, 1), (0, 2)] {
            b.put(value, count);
        }
        b.ue(23);
        b.put(1, 2);
        b.put(u64::from(self.five), 1);
        [2, 2, 4].iter().for_each(|&v| b.ue(v));
        b.put(0, 5);
        b.put(self.second.is_none().into(), 1);
        b.put(0b10 | u64::from(self.reuse.is_some()), 2);
        if let Some(id) = self.reuse {
            b.ue(id);
            return self.end(b);
        }
        [0; 3].iter().for_each(|&v| b.ue(v));
        for (limits, _) in &self.curves {
            b.ue(limits.len() as u64 - 2);
            let mut last = 0;
            for &limit in limits {
                b.put(limit - last, 10);
                last = limit;
            }
        }
        if self.second.is_some() {
            [(0, 3), (0, 10), (1023, 10)].iter().for_each(|&(v, n)| b.put(v, n));
        }
        [0; 2].iter().for_each(|&v| b.ue(v));
        for part in self.curves.iter().flat_map(|c| &c.1) {
            match part {
                Part::Curve(all) => {
                    b.ue(0);
                    b.ue(all.len() as u64 - 2);
                    if all.len() == 2 {
                        b.put(0, 1);
                    }
                    all.iter().for_each(|&v| b.fixed(v));
                }
                Part::Mixed(constant, all) => {
                    b.ue(1);
                    b.put(all.len() as u64 / 7 - 1, 2);
                    b.fixed(*constant);
                    all.iter().for_each(|&v| b.fixed(v));
                }
            }
        }
        for _ in 0..if self.second.is_some() { 3 } else { 0 } {
            let (middle, all) = self.second.unwrap();
            b.put(middle, 10);
            for v in all {
                b.ue((v >> 23) as u64);
                b.put((v & 0x7f_ffff) as u64, 23);
            }
        }
        self.end(b)
    }

    /// The color metadata, the checksum and the packaging.
    fn end(&self, mut b: Line) -> Vec<u8> {
        [0, 0, 1].iter().for_each(|&v| b.ue(v));
        self.matrix.iter().for_each(|&v| b.put(u64::from(v as u16), 16));
        self.offset.iter().for_each(|&v| b.put(v.into(), 32));
        self.eye.iter().for_each(|&v| b.put(u64::from(v as u16), 16));
        for (value, count) in [(65535, 16), (0, 16), (0, 16), (0, 32), (12, 5), (2, 2), (0, 2), (1, 2), (62, 12), (3079, 12), (42, 10)] {
            b.put(value, count);
        }
        // Level 1, after another one that must be skipped.
        if let Some(light) = self.light {
            b.ue(2);
            while b.0.len() % 8 != 0 {
                b.put(0, 1);
            }
            b.ue(3);
            b.put(4, 8);
            b.put(0x0012_3456, 24);
            b.ue(5);
            b.put(1, 8);
            light.iter().for_each(|&v| b.put(v, 12));
            b.put(0, 4);
        } else {
            b.ue(0);
        }
        while b.0.len() % 8 != 0 {
            b.put(0, 1);
        }
        let mut body = b.bytes();
        let sum = body.iter().fold(u32::MAX, |sum, &byte| {
            (0..8).fold(sum ^ u32::from(byte) << 24, |c, _| if c >> 31 != 0 { c << 1 ^ 0x04c1_1db7 } else { c << 1 })
        });
        body.extend(sum.to_be_bytes());
        body.push(0x80);
        let mut out = vec![62 << 1, 1, 0x19];
        for byte in body {
            if byte <= 3 && out.ends_with(&[0, 0]) {
                out.push(3);
            }
            out.push(byte);
        }
        out
    }
}
