/// Reads bits. After the end come zeros, and `overrun` tells.
#[derive(Clone)]
pub struct Bits<'a> {
    data: &'a [u8],
    at: usize,
}

impl<'a> Bits<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, at: 0 }
    }

    /// At most 32 bits.
    #[inline]
    pub fn peek(&self, count: u32) -> u32 {
        if count == 0 {
            return 0;
        }
        let byte = self.at / 8;
        let window = match self.data.get(byte..byte + 8) {
            Some(b) => u64::from_be_bytes(b.try_into().unwrap()),
            None => (0..8).fold(0, |v, i| v << 8 | u64::from(self.data.get(byte + i).copied().unwrap_or(0))),
        };
        (window << (self.at % 8) >> (64 - count)) as u32
    }

    #[inline]
    pub fn skip(&mut self, count: u32) {
        self.at += count as usize;
    }

    #[inline]
    pub fn take(&mut self, count: u32) -> u32 {
        let value = self.peek(count);
        self.skip(count);
        value
    }

    #[inline]
    pub fn flag(&mut self) -> bool {
        self.take(1) != 0
    }

    /// Bits that have been read.
    pub fn position(&self) -> usize {
        self.at
    }

    pub fn overrun(&self) -> bool {
        self.at > self.data.len() * 8
    }
}

/// The same reading with the nearest bits in a register, for the hottest code. After `fill`
/// there are at least 56 bits, and the reader works out how far they last.
pub struct Window<'a> {
    data: &'a [u8],
    /// The next byte that has not been fetched.
    next: usize,
    /// The nearest bits, at the top.
    bits: u64,
    count: u32,
}

impl<'a> Window<'a> {
    /// Continues where `from` is.
    pub fn new(from: &Bits<'a>) -> Self {
        let mut window = Self { data: from.data, next: from.at / 8, bits: 0, count: 0 };
        window.fill();
        window.skip(from.at as u32 % 8);
        window.fill();
        window
    }

    #[inline(always)]
    pub fn fill(&mut self) {
        let word = match self.data.get(self.next..self.next + 8) {
            Some(b) => u64::from_be_bytes(b.try_into().unwrap()),
            None => last(self.data, self.next),
        };
        // What is already below `count` is the same bits.
        self.bits |= word >> self.count;
        self.next += (63 - self.count as usize) >> 3;
        self.count |= 56;
    }

    /// All bits there are, the nearest at the top.
    #[inline(always)]
    pub fn bits(&self) -> u64 {
        self.bits
    }

    /// At most as many as there are.
    #[inline(always)]
    pub fn skip(&mut self, count: u32) {
        debug_assert!(count <= self.count);
        self.bits <<= count;
        self.count -= count;
    }

    /// At most 32 bits, and at most as many as there are.
    #[inline(always)]
    pub fn take(&mut self, count: u32) -> u32 {
        let value = (self.bits >> 1 >> (63 - count)) as u32;
        self.skip(count);
        value
    }

    #[inline(always)]
    pub fn flag(&mut self) -> bool {
        self.take(1) != 0
    }

    pub fn overrun(&self) -> bool {
        self.next * 8 - self.count as usize > self.data.len() * 8
    }
}

/// Eight bytes where the end is near. Does not take the window, which would then end up in
/// memory instead of in registers.
#[cold]
#[inline(never)]
fn last(data: &[u8], next: usize) -> u64 {
    (0..8).fold(0, |v, i| v << 8 | u64::from(data.get(next + i).copied().unwrap_or(0)))
}

#[cfg(test)]
mod prov {
    use super::*;

    #[test]
    fn fönstret_ger_samma_bitar() {
        let data: Vec<u8> = (0..200u32).map(|i| (i * i * 37 + i * 11) as u8).collect();
        for start in 0..20 {
            let mut slow = Bits::new(&data);
            slow.skip(start);
            let mut fast = Window::new(&slow);
            for i in 0..400 {
                fast.fill();
                for count in [i % 25, i * 7 % 32] {
                    assert_eq!(fast.take(count), slow.take(count), "{start} {i}");
                    assert_eq!(fast.overrun(), slow.overrun(), "{start} {i}");
                }
            }
        }
    }
}
