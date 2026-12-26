/// Läser bitar. Efter slutet kommer nollor, och `overrun` säger till.
#[derive(Clone)]
pub struct Bits<'a> {
    data: &'a [u8],
    at: usize,
}

impl<'a> Bits<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, at: 0 }
    }

    /// Högst 32 bitar.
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

    /// Bitar som är lästa.
    pub fn position(&self) -> usize {
        self.at
    }

    pub fn overrun(&self) -> bool {
        self.at > self.data.len() * 8
    }
}
