//! A block: coefficients from the stream, and what is predicted from the neighbors (ISO
//! 14496-2, 7.4).
use super::header::{Layer, Vop};
use super::tables::TABLES;
use crate::video::mpeg2::bits::Bits;

/// What the neighbors need to know about an intra macroblock.
#[derive(Clone, Copy, Default)]
pub struct Intra {
    pub quant: i32,
    pub blocks: [Edges; 6],
}

/// The DC as it became, and the first row and column before the quantization.
#[derive(Clone, Copy, Default)]
pub struct Edges {
    dc: i16,
    row: [i16; 7],
    column: [i16; 7],
}

/// A neighbor: its quantization and blocks.
pub type Neighbour<'a> = Option<(i32, &'a Edges)>;

fn dc_scale(quant: i32, light: bool) -> i32 {
    match (light, quant) {
        (_, ..=4) => 8,
        (true, 5..=8) => 2 * quant,
        (true, 9..=24) => quant + 8,
        (true, _) => 2 * quant - 16,
        (false, 5..=24) => (quant + 13) / 2,
        (false, _) => quant - 6,
    }
}

/// To the nearest integer, and away from zero when halfway between.
fn round_div(a: i32, b: i32) -> i32 {
    (a.abs() + b / 2) / b * a.signum()
}

/// The difference in DC, with its own table.
pub fn dc(bits: &mut Bits, light: bool) -> Option<i32> {
    let size = u32::from(TABLES.dc_size[usize::from(!light)].read(bits)?);
    if size == 0 {
        return Some(0);
    }
    let value = bits.take(size) as i32;
    if size > 8 {
        bits.skip(1);
    }
    Some(if value >> (size - 1) != 0 { value } else { value + 1 - (1 << size) })
}

fn coefficients(bits: &mut Bits, inter: bool, scan: &[u8; 64], from: usize, out: &mut [i32; 64]) -> Option<()> {
    let table = &TABLES.coefficients[usize::from(inter)];
    let mut at = from;
    loop {
        let c = table.read(bits)?;
        at += usize::from(c.run);
        out[usize::from(*scan.get(at)?)] = c.level.into();
        at += 1;
        if c.last {
            return Some(());
        }
    }
}

pub struct Blocks<'a> {
    pub layer: &'a Layer,
    pub vop: &'a Vop,
}

impl Blocks<'_> {
    fn dequantize(&self, out: &mut [i32; 64], quant: i32, intra: bool) {
        let from = usize::from(intra);
        if !self.layer.mpeg_quant {
            let odd = (quant & 1) ^ 1;
            for v in &mut out[from..] {
                if *v != 0 {
                    *v = ((quant * (2 * v.abs() + 1) - odd) * v.signum()).clamp(-2048, 2047);
                }
            }
            return;
        }
        let matrix = &self.layer.matrices[usize::from(!intra)];
        for (v, &weight) in out.iter_mut().zip(matrix).skip(from) {
            let twice = 2 * *v + if intra { 0 } else { v.signum() };
            *v = (twice * i32::from(weight) * quant / 16).clamp(-2048, 2047);
        }
        // Odd sum, so that all decoders round the same way.
        if out.iter().sum::<i32>() & 1 == 0 {
            out[63] ^= 1;
        }
    }

    pub fn inter(&self, bits: &mut Bits, quant: i32) -> Option<[i32; 64]> {
        let mut out = [0; 64];
        coefficients(bits, true, &TABLES.scans[if self.vop.alternate_scan { 2 } else { 0 }], 0, &mut out)?;
        self.dequantize(&mut out, quant, false);
        Some(out)
    }

    /// `dc` is the difference in DC, when it is not among the others. The neighbors are the one to
    /// the left, the one diagonally above and the one above.
    #[allow(clippy::too_many_arguments)]
    pub fn intra(
        &self, bits: &mut Bits, quant: i32, light: bool, dc: Option<i32>, coded: bool, predict: bool, near: [Neighbour; 3],
    ) -> Option<([i32; 64], Edges)> {
        let mut out = [0; 64];
        // 7.4.3.1: the neighbor that changes the least in its direction.
        let [left, corner, above] = near.map(|n| n.map_or(1024, |n| i32::from(n.1.dc)));
        let from_above = (left - corner).abs() < (corner - above).abs();
        let scan = match (self.vop.alternate_scan, predict, from_above) {
            (true, ..) | (_, true, false) => 2,
            (_, true, true) => 1,
            _ => 0,
        };
        if coded {
            coefficients(bits, false, &TABLES.scans[scan], usize::from(dc.is_some()), &mut out)?;
        }
        if predict && let Some((other, edges)) = near[if from_above { 2 } else { 0 }] {
            let (line, step) = if from_above { (&edges.row, 1) } else { (&edges.column, 8) };
            for (n, &v) in line.iter().enumerate() {
                let v = i32::from(v);
                out[(n + 1) * step] += if other == quant { v } else { round_div(v * other, quant) };
            }
        }
        let scale = dc_scale(quant, light);
        let level = dc.unwrap_or(out[0]) + round_div(if from_above { above } else { left }, scale);
        let short = |v: i32| v.clamp(-2048, 2047) as i16;
        let edges = Edges {
            dc: (level * scale).clamp(0, 2047) as i16,
            row: std::array::from_fn(|n| short(out[n + 1])),
            column: std::array::from_fn(|n| short(out[(n + 1) * 8])),
        };
        out[0] = edges.dc.into();
        self.dequantize(&mut out, quant, true);
        Some((out, edges))
    }
}
