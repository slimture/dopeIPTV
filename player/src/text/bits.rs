/// Reads bits, the highest first. After the end come zeros.
pub struct Bits<'a> {
    data: &'a [u8],
    at: usize,
}

impl<'a> Bits<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, at: 0 }
    }

    pub fn flag(&mut self) -> bool {
        let byte = self.data.get(self.at / 8).copied().unwrap_or(0);
        let bit = byte >> (7 - self.at % 8) & 1;
        self.at += 1;
        bit != 0
    }

    pub fn take(&mut self, count: u32) -> u32 {
        (0..count).fold(0, |v, _| v << 1 | u32::from(self.flag()))
    }

    pub fn align(&mut self) {
        self.at = self.at.next_multiple_of(8);
    }

    /// How many whole bytes have been read, including one that is started.
    pub fn bytes(&self) -> usize {
        self.at.div_ceil(8)
    }

    pub fn overrun(&self) -> bool {
        self.at > self.data.len() * 8
    }
}
