//! Rounds the values and writes them (6.3).
use super::{BLOCK, Values};
use super::write::Writer;

/// Bits for each value from `BAP` 5 and up, which are on their own.
const SIZES: [u32; 16] = [0, 0, 0, 3, 0, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 16];
/// Those shared by several values: steps, values and bits.
const SHARED: [(usize, u32, usize, u32); 3] = [(1, 3, 3, 5), (2, 5, 3, 7), (4, 11, 2, 7)];

/// This many values of each kind.
pub type Count = [u32; 16];

pub fn count(bap: &[u8; BLOCK], bins: std::ops::Range<usize>) -> Count {
    let mut out = [0; 16];
    bap[bins].iter().for_each(|&b| out[usize::from(b)] += 1);
    out
}

/// Bits for a whole block, where all channels share groups.
pub fn size(counts: &Count) -> usize {
    let alone: u32 = counts.iter().zip(SIZES).map(|(c, s)| c * s).sum();
    let shared: u32 = SHARED.iter().map(|&(kind, _, each, bits)| counts[kind].div_ceil(each as u32) * bits).sum();
    (alone + shared) as usize
}

/// Even steps from -1 to 1, with one in the middle.
fn even(value: f32, steps: u32) -> u32 {
    ((value * steps as f32 + steps as f32) / 2.0).clamp(0.0, (steps - 1) as f32) as u32
}

/// The values in a block, in the order they are written.
#[derive(Default)]
pub struct Block {
    codes: Vec<(u8, u32)>,
}

impl Block {
    pub fn add(&mut self, values: &Values, exponents: &[u8; BLOCK], bap: &[u8; BLOCK], bins: std::ops::Range<usize>) {
        for bin in bins {
            let value = values[bin] * (1u32 << exponents[bin]) as f32;
            let code = match bap[bin] {
                0 => continue,
                1 => even(value, 3),
                2 => even(value, 5),
                3 => even(value, 7),
                4 => even(value, 11),
                5 => even(value, 15),
                bap => {
                    let size = SIZES[usize::from(bap)];
                    let half = (1u32 << (size - 1)) as f32;
                    (value * half).round().clamp(-half, half - 1.0) as i32 as u32 & ((1 << size) - 1)
                }
            };
            self.codes.push((bap[bin], code));
        }
    }

    pub fn write(&self, w: &mut Writer) {
        // The first value in a group writes the whole group.
        let lists = SHARED.map(|(kind, ..)| self.codes.iter().filter(|c| usize::from(c.0) == kind).map(|c| c.1).collect::<Vec<u32>>());
        let mut at = [0; 3];
        for &(bap, code) in &self.codes {
            let Some(n) = SHARED.iter().position(|s| s.0 == usize::from(bap)) else {
                w.put(code, SIZES[usize::from(bap)]);
                continue;
            };
            let (_, steps, each, bits) = SHARED[n];
            if at[n] % each == 0 {
                let group = (at[n]..at[n] + each).map(|i| lists[n].get(i).copied().unwrap_or(steps / 2));
                w.put(group.fold(0, |all, code| all * steps + code), bits);
            }
            at[n] += 1;
        }
    }
}

