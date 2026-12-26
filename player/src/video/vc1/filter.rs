//! Det som jämnar ut mellan blocken: överlappet i intra (8.5) och filtret
//! efter att bilden är klar (8.6).
use crate::video::Plane;

/// Skillnaderna i intra, innan de har blivit punkter.
pub struct Wide {
    pub data: Vec<i16>,
    pub stride: usize,
}

/// Fyra punkter över en kant. `line` är raden eller kolumnen i blocket.
#[inline]
fn overlap(data: &mut [i16], at: usize, apart: usize, line: usize) {
    let (r0, r1) = if line.is_multiple_of(2) { (4, 3) } else { (3, 4) };
    let p: [usize; 4] = std::array::from_fn(|k| at - 2 * apart + k * apart);
    let [a, b, c, d] = p.map(|p| i32::from(data[p]));
    data[p[0]] = ((7 * a + d + r0) >> 3) as i16;
    data[p[1]] = ((-a + 7 * b + c + d + r1) >> 3) as i16;
    data[p[2]] = ((a + b + 7 * c - d + r0) >> 3) as i16;
    data[p[3]] = ((a + 7 * d + r1) >> 3) as i16;
}

impl Wide {
    /// Kanten till vänster om ett block.
    pub fn left(&mut self, at: usize) {
        (0..8).for_each(|y| overlap(&mut self.data, at + y * self.stride, 1, y));
    }

    /// Kanten över ett block. `line` är avståndet till raden ovanför.
    pub fn top(&mut self, at: usize, line: usize) {
        (0..8).for_each(|x| overlap(&mut self.data, at + x, line, x));
    }
}

/// Fyra punkter i rad längs en kant. `apart` är avståndet över kanten och
/// `along` längs den.
#[inline]
pub fn smooth(data: &mut [u8], at: usize, apart: usize, along: usize, quant: i32) {
    if pair(data, at + 2 * along, apart, quant) {
        for n in [0, 1, 3] {
            pair(data, at + n * along, apart, quant);
        }
    }
}

/// Sant när de andra i samma del också ska filtreras.
#[inline]
fn pair(data: &mut [u8], at: usize, apart: usize, quant: i32) -> bool {
    let from = at - 4 * apart;
    let p: [i32; 8] = std::array::from_fn(|k| data[from + k * apart].into());
    let bend = |a: i32, b: i32, c: i32, d: i32| (2 * (a - d) - 5 * (b - c) + 4) >> 3;
    let a0 = bend(p[2], p[3], p[4], p[5]);
    if a0.abs() >= quant {
        return false;
    }
    let a3 = bend(p[0], p[1], p[2], p[3]).abs().min(bend(p[4], p[5], p[6], p[7]).abs());
    let clip = (p[3] - p[4]) / 2;
    if a3 >= a0.abs() || clip == 0 {
        return false;
    }
    let d = 5 * (a0.signum() * a3 - a0) / 8;
    let d = if clip > 0 { d.clamp(0, clip) } else { d.clamp(clip, 0) };
    data[at - apart] = (p[3] - d) as u8;
    data[at] = (p[4] + d) as u8;
    true
}

/// Alla kanter mellan block i ett plan, som i bilder där blocken inte är
/// delade. `skip` är rader av block som inte filtreras uppåt.
pub fn grid(plane: &mut Plane, quant: i32, skip: impl Fn(usize) -> bool) {
    let (stride, rows) = (plane.stride, plane.data.len() / plane.stride);
    for y in (8..rows).step_by(8).filter(|y| !skip(y / 8)) {
        (0..stride).step_by(4).for_each(|x| smooth(&mut plane.data, y * stride + x, stride, 1, quant));
    }
    for y in (0..rows).step_by(4) {
        (8..stride).step_by(8).for_each(|x| smooth(&mut plane.data, y * stride + x, 1, stride, quant));
    }
}
