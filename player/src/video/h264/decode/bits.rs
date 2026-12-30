//! Bits from the slice data, after the emulation prevention bytes are removed.
use crate::video::h264::bits::{Fault, Res};

/// The next byte that is zero, from `at`. Eight at a time: most are not.
#[inline(always)]
fn next_zero(data: &[u8], mut at: usize) -> Option<usize> {
    const ONES: u64 = 0x0101_0101_0101_0101;
    while let Some(bytes) = data.get(at..).and_then(|rest| rest.first_chunk::<8>()) {
        let v = u64::from_le_bytes(*bytes);
        // The lowest set bit is in the first byte that is zero.
        let zeros = v.wrapping_sub(ONES) & !v & (ONES << 7);
        if zeros != 0 {
            return Some(at + zeros.trailing_zeros() as usize / 8);
        }
        at += 8;
    }
    data.get(at..)?.iter().position(|&byte| byte == 0).map(|i| at + i)
}

/// Copies a NAL unit without its emulation prevention bytes (0x03 after two zeros).
pub fn unescape(nal: &[u8], out: &mut Vec<u8>) {
    out.clear();
    out.reserve(nal.len() + 8);
    let (mut from, mut at) = (0, 0);
    while let Some(zero) = next_zero(nal, at) {
        match nal[zero + 1..] {
            [0, 3, ..] => {
                out.extend_from_slice(&nal[from..zero + 2]);
                (from, at) = (zero + 3, zero + 3);
            }
            [0, ..] => at = zero + 1,
            _ => at = zero + 2,
        }
    }
    out.extend_from_slice(&nal[from..]);
}

/// Where the terminating one is (rbsp_stop_one_bit), counted in bits.
/// `None` if the data is only zeros.
pub fn stop_bit(data: &[u8]) -> Option<usize> {
    let last = data.iter().rposition(|&b| b != 0)?;
    Some(last * 8 + 7 - data[last].trailing_zeros() as usize)
}

/// Reads bits. After the end come zeros, and `overrun` tells.
#[derive(Clone)]
pub struct Reader<'a> {
    data: &'a [u8],
    /// From this many bytes counted from the start it is possible to read eight.
    whole: usize,
    at: usize,
    /// Where the data ends: the position of the terminating one.
    end: usize,
}

impl<'a> Reader<'a> {
    pub fn new(data: &'a [u8], at: usize) -> Self {
        Self { data, whole: data.len().saturating_sub(7), at, end: stop_bit(data).unwrap_or(0) }
    }

    /// At most 32 bits.
    #[inline]
    pub fn peek(&self, count: u32) -> u32 {
        // Two shifts, so that zero bits become zero.
        (self.window() >> 1 >> (63 - count)) as u32
    }

    /// The nearest bits at the top: at least 57 are valid, the rest are zeros.
    #[inline]
    pub fn window(&self) -> u64 {
        let byte = self.at / 8;
        let window = if byte < self.whole {
            // SAFETY: `whole` is how many positions have eight bytes after them.
            u64::from_be_bytes(unsafe { self.data.as_ptr().add(byte).cast::<[u8; 8]>().read() })
        } else {
            self.near_the_end(byte)
        };
        window << (self.at % 8)
    }

    #[cold]
    #[inline(never)]
    fn near_the_end(&self, byte: usize) -> u64 {
        (0..8).fold(0, |v, i| v << 8 | u64::from(self.data.get(byte + i).copied().unwrap_or(0)))
    }

    #[inline]
    pub fn skip(&mut self, count: u32) {
        self.at += count as usize;
    }

    #[inline]
    pub fn bits(&mut self, count: u32) -> u32 {
        let value = self.peek(count);
        self.skip(count);
        value
    }

    #[inline]
    pub fn flag(&mut self) -> bool {
        self.bits(1) != 0
    }

    /// ue(v).
    #[inline]
    pub fn ue(&mut self) -> Res<u32> {
        let window = self.window();
        let zeros = window.leading_zeros();
        if zeros < 28 {
            // The zeros, the one and as many bits again fit in one window.
            self.skip(2 * zeros + 1);
            return Ok((window >> (63 - 2 * zeros)) as u32 - 1);
        }
        self.long_ue()
    }

    #[cold]
    #[inline(never)]
    fn long_ue(&mut self) -> Res<u32> {
        let zeros = self.peek(32).leading_zeros();
        if zeros > 31 {
            return Err(Fault::Invalid("ue(v)"));
        }
        self.skip(zeros + 1);
        Ok(((1u64 << zeros) - 1 + u64::from(self.bits(zeros))) as u32)
    }

    /// se(v).
    #[inline]
    pub fn se(&mut self) -> Res<i32> {
        let code = self.ue()?;
        let size = (code / 2 + code % 2) as i32;
        Ok(if code % 2 == 1 { size } else { -size })
    }

    /// te(v) with the largest value `max` (9.1).
    #[inline]
    pub fn te(&mut self, max: u32) -> Res<u32> {
        if max > 1 { self.ue() } else { Ok(u32::from(!self.flag())) }
    }

    #[cfg(test)]
    pub fn position(&self) -> usize {
        self.at
    }

    pub fn align(&mut self) {
        self.at = self.at.next_multiple_of(8);
    }

    /// more_rbsp_data(): is there more before the terminating one?
    #[inline]
    pub fn more_data(&self) -> bool {
        self.at < self.end
    }

    /// Have we read past the terminating one?
    #[inline]
    pub fn overrun(&self) -> bool {
        self.at > self.end
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tar_bort_skyddsbyte() {
        let mut out = Vec::new();
        unescape(&[1, 0, 0, 3, 0, 0, 3, 1, 0, 3, 0, 0, 0, 3], &mut out);
        assert_eq!(out, [1, 0, 0, 0, 0, 1, 0, 3, 0, 0, 0]);
        unescape(&[0, 0, 3, 3, 0, 0], &mut out);
        assert_eq!(out, [0, 0, 3, 0, 0]);
    }

    #[test]
    fn skyddsbyte_som_en_byte_i_taget() {
        let mut seed = 1u32;
        for length in 0..600 {
            let nal: Vec<u8> = (0..length % 60)
                .map(|_| {
                    seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                    [0, 0, 0, 3, 3, 1, 0x80, 0xff][(seed >> 24) as usize % if length % 2 == 0 { 5 } else { 8 }]
                })
                .collect();
            let (mut zeros, mut wanted) = (0, Vec::new());
            for &byte in &nal {
                if zeros >= 2 && byte == 3 {
                    zeros = 0;
                    continue;
                }
                zeros = if byte == 0 { zeros + 1 } else { 0 };
                wanted.push(byte);
            }
            let mut out = Vec::new();
            unescape(&nal, &mut out);
            assert_eq!(out, wanted, "{nal:?}");
        }
    }

    #[test]
    fn talen_i_alla_langder() {
        // Every length of the code word, from every bit in a byte, and all the way
        // to the end of the data.
        for zeros in 0..32u32 {
            for value in [0u64, 1, (1 << zeros) / 3, (1 << zeros) - 1] {
                let value = value.min((1 << zeros) - 1);
                for skip in 0..9 {
                    let code = (1u128 << zeros | u128::from(value)) << (127 - 2 * zeros - skip);
                    let bytes = code.to_be_bytes();
                    let used = (skip + 2 * zeros + 1) as usize;
                    for data in [&bytes[..], &bytes[..used.div_ceil(8)]] {
                        let mut bits = Reader::new(data, skip as usize);
                        assert_eq!(bits.ue().unwrap(), ((1u64 << zeros) - 1 + value) as u32);
                        assert_eq!(bits.position(), used);
                    }
                }
            }
        }
        assert!(Reader::new(&[0, 0, 0, 0, 1, 0, 0, 0], 0).ue().is_err());
        assert_eq!(Reader::new(&[0xff; 9], 0).peek(0), 0);
    }

    #[test]
    fn laser_till_slutet() {
        // 1, 010, 011, 00100, then the terminating 1 and zeros.
        let data = [0b1010_0110, 0b0100_1000];
        let mut bits = Reader::new(&data, 0);
        assert_eq!([0; 4].map(|_| bits.ue().unwrap()), [0, 1, 2, 3]);
        assert!(!bits.more_data() && !bits.overrun());
        assert!(bits.flag());
        assert!(bits.overrun());
        assert_eq!(bits.peek(32), 0);
        assert_eq!(bits.ue(), Err(Fault::Invalid("ue(v)")));
        // 010, 011, 0, 1, 1 and then the termination.
        let mut bits = Reader::new(&[0b0100_1101, 0b1100_0000], 0);
        assert_eq!((bits.se(), bits.se(), bits.te(1), bits.te(1), bits.te(2)), (Ok(1), Ok(-1), Ok(1), Ok(0), Ok(0)));
        assert_eq!(stop_bit(&[0, 0x10, 0]), Some(11));
        assert_eq!(stop_bit(&[0, 0]), None);
    }
}
