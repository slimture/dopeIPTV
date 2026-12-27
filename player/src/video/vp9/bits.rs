//! Läsare för strömmens bitar: vanliga bitar i huvudet (9.1) och den
//! aritmetiska kodningen i resten (9.2).

/// Bitar i följd, högsta först. Efter slutet läses nollor.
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

    /// Storleken först och tecknet sist, s(n).
    pub fn signed(&mut self, count: u32) -> i32 {
        let value = self.read(count) as i32;
        if self.bit() { -value } else { value }
    }

    /// Antal hela byte som är lästa.
    pub fn bytes(&self) -> usize {
        self.at.div_ceil(8)
    }

    pub fn overrun(&self) -> bool {
        self.at > self.data.len() * 8
    }
}

/// Fyller på `value` och svarar med det nya `at`, `value` och `count`. Tar
/// och ger tal i stället för avkodaren, så att den kan ligga i register i
/// slingorna som läser mest.
#[cold]
#[inline(never)]
fn fill(data: &[u8], mut at: usize, mut value: u64, mut count: i32) -> (usize, u64, i32) {
    if let Some(next) = data.get(at..).and_then(|rest| rest.first_chunk()) {
        let next = u64::from_be_bytes(*next);
        // Så många hela byte får plats efter dem som redan finns.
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

/// Samma tal, men kompilatorn vet inte det. Annars räknar den om uttrycket i `split`
/// till den längre formen.
#[inline(always)]
fn hidden(value: u32) -> u32 {
    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    {
        let mut value = value;
        // SAFETY: här finns inga instruktioner.
        unsafe { std::arch::asm!("/* {0:x} */", inout(reg) value, options(pure, nomem, nostack, preserves_flags)) };
        value
    }
    #[cfg(not(any(target_arch = "x86_64", target_arch = "aarch64")))]
    value
}

/// Den aritmetiska avkodaren. Efter slutet läses nollor, och `overrun`
/// säger att det har hänt.
#[derive(Clone)]
pub struct BoolDecoder<'a> {
    data: &'a [u8],
    /// Nästa byte att hämta, också bortom slutet.
    at: usize,
    /// De första bitarna som inte är förbrukade ligger högst upp.
    value: u64,
    /// Så många bitar i `value` finns utöver de åtta som jämförs.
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
    /// Märkesbiten först ska vara noll, annars är det `None`.
    pub fn new(data: &'a [u8]) -> Option<Self> {
        let mut this = Self::plain(data)?;
        (!this.bit()).then_some(this)
    }

    /// Utan märkesbit, som i VP8.
    pub fn plain(data: &'a [u8]) -> Option<Self> {
        if data.is_empty() {
            return None;
        }
        Some(Self { data, at: 0, value: 0, count: -8, range: 255 })
    }

    /// Allt utom data, för att fortsätta senare med `resume`.
    pub fn park(&self) -> Parked {
        Parked { at: self.at, value: self.value, count: self.count, range: self.range }
    }

    /// `data` ska vara samma som när den parkerades.
    pub fn resume(data: &'a [u8], p: Parked) -> Self {
        Self { data, at: p.at, value: p.value, count: p.count, range: p.range }
    }

    /// Ett ja eller nej, där `prob` av 256 är sannolikheten för nej. För
    /// svar som väljer väg: grenen finns ändå, så båda räknas var för sig.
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

    /// Som `read`, för svar som är en del av ett tal och inte går att gissa:
    /// utan gren.
    #[inline(always)]
    pub fn read_even(&mut self, prob: u8) -> bool {
        let (split, big) = self.split(prob);
        let bit = self.value >= big;
        let pick = std::hint::select_unpredictable::<(u32, u64)>;
        let (range, value) = pick(bit, (self.range - split, self.value.wrapping_sub(big)), (split, self.value));
        self.keep(range, value);
        bit
    }

    /// Gränsen mellan nej och ja, i `range` och i `value`.
    #[inline(always)]
    fn split(&mut self, prob: u8) -> (u32, u64) {
        if self.count < 0 {
            (self.at, self.value, self.count) = fill(self.data, self.at, self.value, self.count);
        }
        // 1 + (((range - 1) * prob) >> 8), med ett steg mindre efter varandra.
        let prob = u32::from(prob);
        let split = (self.range * prob + hidden(256 - prob)) >> 8;
        (split, u64::from(split) << 56)
    }

    #[inline(always)]
    fn keep(&mut self, range: u32, value: u64) {
        // `range` är 1 till 255.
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

    /// Har mer lästs än det som fanns?
    pub fn overrun(&self) -> bool {
        (self.at * 8) as i64 - i64::from(self.count) - 8 > (self.data.len() * 8) as i64
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Motsatsen till avkodaren, ur beskrivningen i RFC 6386 avsnitt 7.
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
