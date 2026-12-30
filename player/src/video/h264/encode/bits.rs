//! Bits out: the number codes of the syntax (9.1) and the arithmetic encoder (9.3.4).
use crate::video::h264::decode::cabac::{CONTEXTS, MOVES, Moves};
use crate::video::h264::decode::tables::RANGE_LPS;

/// Bits in sequence, most significant first.
#[derive(Default)]
pub struct Bits {
    pub bytes: Vec<u8>,
    word: u64,
    count: u32,
}

impl Bits {
    pub fn put(&mut self, value: u32, count: u32) {
        self.word = self.word << count | u64::from(value);
        self.count += count;
        while self.count >= 8 {
            self.count -= 8;
            self.bytes.push((self.word >> self.count) as u8);
        }
    }

    pub fn flag(&mut self, bit: bool) {
        self.put(bit.into(), 1);
    }

    /// ue(v).
    pub fn ue(&mut self, value: u32) {
        let length = 32 - (value + 1).leading_zeros();
        self.put(0, length - 1);
        self.put(value + 1, length);
    }

    /// se(v).
    pub fn se(&mut self, value: i32) {
        self.ue(if value > 0 { 2 * value - 1 } else { -2 * value } as u32);
    }

    /// Pads to a whole byte.
    pub fn align(&mut self, bit: bool) {
        while self.count != 0 {
            self.flag(bit);
        }
    }

    /// rbsp_trailing_bits.
    pub fn finish(mut self) -> Vec<u8> {
        self.flag(true);
        self.align(false);
        self.bytes
    }
}

/// A NAL unit around the content, with emulation prevention bytes (7.4.1).
pub fn nal(head: u8, body: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(body.len() + body.len() / 64 + 4);
    out.push(head);
    let (mut from, mut at) = (0, 2);
    // Only two zeros followed by at most three need protection.
    while at < body.len() {
        if body[at] > 3 {
            at += 3;
        } else if body[at - 1] == 0 && body[at - 2] == 0 && at >= from + 2 {
            out.extend_from_slice(&body[from..at]);
            out.push(3);
            from = at;
            at += 2;
        } else {
            at += 1;
        }
    }
    out.extend_from_slice(&body[from..]);
    out
}

/// The arithmetic encoder. The bottom of the interval grows upwards, and the bits that
/// do not fit in `low` are already in `out`. A carry goes back into it.
pub struct Cabac {
    pub out: Vec<u8>,
    low: u64,
    range: u32,
    /// Bits in `low` above the nine that the interval is counted in.
    waiting: u32,
    states: [u8; CONTEXTS],
    moves: &'static Moves,
}

impl Cabac {
    /// `out` ends on a whole byte. `table` is as in the decoder.
    pub fn new(out: Vec<u8>, table: usize, qp: u8) -> Self {
        let moves = &*MOVES;
        // The first bit is always zero and is not counted (9.3.4.2).
        Self { out, low: 0, range: 510, waiting: 0, states: moves.start[table * 52 + usize::from(qp)], moves }
    }

    #[inline(always)]
    fn shift(&mut self, count: u32) {
        self.low <<= count;
        self.waiting += count;
        if self.waiting >= 32 {
            self.flush();
        }
    }

    fn flush(&mut self) {
        self.waiting -= 32;
        let word = self.low >> (9 + self.waiting);
        self.low &= (1 << (9 + self.waiting)) - 1;
        if word >> 32 != 0 {
            carry(&mut self.out);
        }
        self.out.extend_from_slice(&(word as u32).to_be_bytes());
    }

    #[inline(always)]
    pub fn decide(&mut self, ctx: usize, bit: bool) {
        let state = self.states[ctx];
        let lps = u32::from(RANGE_LPS[usize::from(state >> 1)][(self.range >> 6 & 3) as usize]);
        self.range -= lps;
        if bit == (state & 1 != 0) {
            self.states[ctx] = self.moves.mps[usize::from(state)];
            if self.range < 256 {
                self.range <<= 1;
                self.shift(1);
            }
        } else {
            self.states[ctx] = self.moves.lps[usize::from(state)];
            self.low += u64::from(self.range);
            let count = lps.leading_zeros() - 23;
            self.range = lps << count;
            self.shift(count);
        }
    }

    /// Bits with equal weight, at most sixteen.
    #[inline(always)]
    pub fn raw(&mut self, value: u32, count: u32) {
        self.low = (self.low << count) + u64::from(self.range) * u64::from(value);
        self.waiting += count;
        if self.waiting >= 32 {
            self.flush();
        }
    }

    /// end_of_slice_flag, and I_PCM.
    pub fn terminate(&mut self, bit: bool) {
        self.range -= 2;
        if bit {
            self.low += u64::from(self.range);
            self.range = 256;
            self.shift(7);
        } else if self.range < 256 {
            self.range <<= 1;
            self.shift(1);
        }
    }

    /// After the last `terminate`: the last bits, and rbsp_trailing_bits
    /// where the last coded bit is the stop bit (9.3.4.5).
    pub fn finish(mut self) -> Vec<u8> {
        let count = self.waiting + 2;
        let word = self.low >> 7 | 1;
        if word >> count != 0 {
            carry(&mut self.out);
        }
        let word = (word & ((1 << count) - 1)) << (64 - count);
        self.out.extend_from_slice(&word.to_be_bytes()[..count.div_ceil(8) as usize]);
        self.out
    }

    /// Unary code with one state for the first bit, one for the second and one for
    /// the rest, at most `max` ones.
    pub fn unary(&mut self, [first, second, rest]: [usize; 3], value: u32, max: u32) {
        let mut ctx = first;
        for i in 0..value {
            self.decide(ctx, true);
            ctx = if i == 0 { second } else { rest };
        }
        if value < max {
            self.decide(ctx, false);
        }
    }

    /// Exp-Golomb of order `k` (9.3.2.3).
    pub fn golomb(&mut self, mut k: u32, mut value: u32) {
        while value >= 1 << k {
            self.raw(1, 1);
            value -= 1 << k;
            k += 1;
        }
        self.raw(0, 1);
        if k > 0 {
            self.raw(value, k);
        }
    }
}

fn carry(out: &mut [u8]) {
    for byte in out.iter_mut().rev() {
        *byte = byte.wrapping_add(1);
        if *byte != 0 {
            break;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::h264::decode::cabac::Cabac as Reader;

    #[test]
    fn det_som_skrivs_gar_att_lasa() {
        let mut seed = 1u64;
        let mut next = || {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            seed >> 33
        };
        for round in 0..60 {
            let mut script = Vec::new();
            let mut cabac = Cabac::new(vec![0xff; round % 5], round % 4, 20 + (round % 20) as u8);
            for _ in 0..next() % 4000 {
                // Skewed choices, and long runs of ones that give carries.
                let (kind, ctx, bit) = (next() % 8, (next() % 400) as usize, next() % 100 < if round % 2 == 0 { 97 } else { 30 });
                match kind {
                    0 => cabac.terminate(false),
                    1..=3 => cabac.raw(bit.into(), 1),
                    _ => cabac.decide(ctx, bit),
                }
                script.push((kind, ctx, bit));
            }
            cabac.golomb(3, 12345);
            cabac.unary([60, 62, 63], 7, 9);
            cabac.terminate(true);
            let data = cabac.finish();
            let mut reader = Reader::new(&data, round % 5, round % 4, 20 + (round % 20) as i32);
            for (n, (kind, ctx, bit)) in script.into_iter().enumerate() {
                let (got, want) = match kind {
                    0 => (reader.terminate(), false),
                    1..=3 => (reader.bypass(), bit),
                    _ => (reader.decide(ctx), bit),
                };
                assert_eq!(got, want, "omgång {round}, steg {n}");
            }
            let mut golomb = |mut k: u32| {
                let mut value = 0;
                while reader.bypass() {
                    value += 1 << k;
                    k += 1;
                }
                (0..k).rev().fold(value, |value, k| value + (u32::from(reader.bypass()) << k))
            };
            assert_eq!(golomb(3), 12345);
            assert!([60, 62, 63, 63, 63, 63, 63].into_iter().all(|ctx| reader.decide(ctx)) && !reader.decide(63));
            assert!(reader.terminate());
            assert_eq!(reader.consumed().div_ceil(8), data.len());
        }
    }

    #[test]
    fn skyddet_satts_in_dar_det_behovs() {
        assert_eq!(nal(1, &[0, 0, 0, 0, 0, 1, 4]), [1, 0, 0, 3, 0, 0, 3, 0, 1, 4]);
        assert_eq!(nal(1, &[5, 0, 0, 3, 0, 0, 4, 0, 0, 2]), [1, 5, 0, 0, 3, 3, 0, 0, 4, 0, 0, 3, 2]);
        let mut bits = Bits::default();
        (0..4).for_each(|v| bits.ue(v));
        bits.se(-2);
        // 1 010 011 00100 00101, and the stop bit.
        assert_eq!(bits.finish(), [0b1010_0110, 0b0100_0010, 0b1100_0000]);
    }
}
