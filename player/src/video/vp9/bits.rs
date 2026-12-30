//! Readers for the stream's bits: ordinary bits in the header (9.1) and the
//! arithmetic coding in the rest (9.2).

/// Consecutive bits, highest first. After the end zeros are read.
pub struct Bits<'a> {
    data: &'a [u8],
    at: usize,
}

impl<'a> Bits<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, at: 0 }
    }

    pub fn bit(&mut self) -> bool {
        let byte = self.data.get(self.at / 8).copied().unwrap_or(0);
        let bit = byte >> (7 - self.at % 8) & 1;
        self.at += 1;
        bit != 0
    }

    pub fn read(&mut self, count: u32) -> u32 {
        (0..count).fold(0, |value, _| value << 1 | u32::from(self.bit()))
    }

    /// The magnitude first and the sign last, s(n).
    pub fn signed(&mut self, count: u32) -> i32 {
        let value = self.read(count) as i32;
        if self.bit() { -value } else { value }
    }

    /// The number of whole bytes that have been read.
    pub fn bytes(&self) -> usize {
        self.at.div_ceil(8)
    }

    pub fn overrun(&self) -> bool {
        self.at > self.data.len() * 8
    }
}

/// Refills `value` and returns the new `at`, `value` and `count`. Takes
/// and returns numbers instead of the decoder, so that it can stay in registers in
/// the loops that read the most.
#[cold]
#[inline(never)]
fn fill(data: &[u8], mut at: usize, mut value: u64, mut count: i32) -> (usize, u64, i32) {
    if let Some(next) = data.get(at..).and_then(|rest| rest.first_chunk()) {
        let next = u64::from_be_bytes(*next);
        // This many whole bytes fit after those already there.
        let have = (count + 8) as u32;
        let bytes = (64 - have) / 8;
        value |= next >> (64 - 8 * bytes) << (64 - have - 8 * bytes);
        return (at + bytes as usize, value, count + 8 * bytes as i32);
    }
    while count < 0 {
        let byte = data.get(at).copied().unwrap_or(0);
        value |= u64::from(byte) << (48 - count);
        at += 1;
        count += 8;
    }
    (at, value, count)
}

/// The same number, but the compiler does not know that. Otherwise it rewrites the expression in `split`
/// into the longer form.
#[inline(always)]
fn hidden(value: u32) -> u32 {
    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    {
        let mut value = value;
        // SAFETY: there are no instructions here.
        unsafe { std::arch::asm!("/* {0:x} */", inout(reg) value, options(pure, nomem, nostack, preserves_flags)) };
        value
    }
    #[cfg(not(any(target_arch = "x86_64", target_arch = "aarch64")))]
    value
}

/// The arithmetic decoder. After the end zeros are read, and `overrun`
/// tells that it has happened.
#[derive(Clone)]
pub struct BoolDecoder<'a> {
    data: &'a [u8],
    /// The next byte to fetch, also beyond the end.
    at: usize,
    /// The first bits that are not consumed are at the top.
    value: u64,
    /// This many bits in `value` exist beyond the eight being compared.
    count: i32,
    range: u32,
}

#[derive(Clone, Copy)]
pub struct Parked {
    at: usize,
    value: u64,
    count: i32,
    range: u32,
}

impl<'a> BoolDecoder<'a> {
    /// The marker bit at the start must be zero, otherwise it is `None`.
    pub fn new(data: &'a [u8]) -> Option<Self> {
        let mut this = Self::plain(data)?;
        (!this.bit()).then_some(this)
    }

    /// Without a marker bit, as in VP8.
    pub fn plain(data: &'a [u8]) -> Option<Self> {
        if data.is_empty() {
            return None;
        }
        Some(Self { data, at: 0, value: 0, count: -8, range: 255 })
    }

    /// Everything except the data, to continue later with `resume`.
    pub fn park(&self) -> Parked {
        Parked { at: self.at, value: self.value, count: self.count, range: self.range }
    }

    /// `data` must be the same as when it was parked.
    pub fn resume(data: &'a [u8], p: Parked) -> Self {
        Self { data, at: p.at, value: p.value, count: p.count, range: p.range }
    }

    /// A yes or no, where `prob` out of 256 is the probability of no. For
    /// answers that choose a path: the branch exists anyway, so both are computed separately.
    #[inline(always)]
    pub fn read(&mut self, prob: u8) -> bool {
        let (split, big) = self.split(prob);
        if self.value >= big {
            self.keep(self.range - split, self.value - big);
            true
        } else {
            self.keep(split, self.value);
            false
        }
    }

    /// Like `read`, for answers that are part of a number and cannot be predicted:
    /// without a branch.
    #[inline(always)]
    pub fn read_even(&mut self, prob: u8) -> bool {
        let (split, big) = self.split(prob);
        let bit = self.value >= big;
        let pick = std::hint::select_unpredictable::<(u32, u64)>;
        let (range, value) = pick(bit, (self.range - split, self.value.wrapping_sub(big)), (split, self.value));
        self.keep(range, value);
        bit
    }

    /// The boundary between no and yes, in `range` and in `value`.
    #[inline(always)]
    fn split(&mut self, prob: u8) -> (u32, u64) {
        if self.count < 0 {
            (self.at, self.value, self.count) = fill(self.data, self.at, self.value, self.count);
        }
        // 1 + (((range - 1) * prob) >> 8), with one step fewer in sequence.
        let prob = u32::from(prob);
        let split = (self.range * prob + hidden(256 - prob)) >> 8;
        (split, u64::from(split) << 56)
    }

    #[inline(always)]
    fn keep(&mut self, range: u32, value: u64) {
        // `range` is 1 to 255.
        let shift = range.leading_zeros() - 24;
        self.range = range << shift;
        self.value = value << shift;
        self.count -= shift as i32;
    }

    #[inline(always)]
    pub fn bit(&mut self) -> bool {
        self.read_even(128)
    }

    pub fn literal(&mut self, count: u32) -> u32 {
        (0..count).fold(0, |value, _| value << 1 | u32::from(self.bit()))
    }

    /// Has more been read than there was?
    pub fn overrun(&self) -> bool {
        (self.at * 8) as i64 - i64::from(self.count) - 8 > (self.data.len() * 8) as i64
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The opposite of the decoder, from the description in RFC 6386 section 7.
    pub fn encode(bits: &[(bool, u8)]) -> Vec<u8> {
        let (mut low, mut range, mut out) = (0u64, 255u64, Vec::<u8>::new());
        let mut shifted = -24i32;
        for &(bit, prob) in bits.iter().chain(std::iter::repeat_n(&(false, 128), 32)) {
            let split = 1 + (((range - 1) * u64::from(prob)) >> 8);
            if bit {
                low += split;
                range -= split;
            } else {
                range = split;
            }
            while range < 128 {
                range <<= 1;
                low <<= 1;
                shifted += 1;
                if shifted == 0 {
                    if low >> 32 != 0 {
                        for byte in out.iter_mut().rev() {
                            *byte = byte.wrapping_add(1);
                            if *byte != 0 {
                                break;
                            }
                        }
                    }
                    out.push((low >> 24) as u8);
                    low &= 0xff_ffff;
                    shifted = -8;
                }
            }
        }
        out
    }

    #[test]
    fn det_som_kodas_kommer_tillbaka() {
        let mut seed = 1u32;
        let mut next = || {
            seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12345);
            seed >> 16
        };
        let bits: Vec<(bool, u8)> = (0..20000)
            .map(|_| {
                let prob = (next() % 255 + 1) as u8;
                (next() % 256 >= u32::from(prob), prob)
            })
            .collect();
        let data = encode(&bits);
        let mut reader = BoolDecoder::plain(&data).unwrap();
        for (n, &(bit, prob)) in bits.iter().enumerate() {
            assert_eq!(reader.read(prob), bit, "{n}");
        }
        assert!(!reader.overrun());
        for _ in 0..200 {
            reader.bit();
        }
        assert!(reader.overrun());
    }
}
