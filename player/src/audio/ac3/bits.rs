use super::Error;

pub struct Bits<'a> {
    data: &'a [u8],
    pub at: usize,
}

impl<'a> Bits<'a> {
    pub fn new(data: &'a [u8], at: usize) -> Self {
        Self { data, at }
    }

    /// At most 32 bits. Zeros after the end; `check` says whether it happened.
    pub fn take(&mut self, count: usize) -> u32 {
        let byte = self.at / 8;
        let word = match self.data.get(byte..byte + 8) {
            Some(d) => u64::from_be_bytes(d.try_into().unwrap()),
            None => (0..8).fold(0, |w, i| w << 8 | u64::from(self.data.get(byte + i).copied().unwrap_or(0))),
        };
        let value = (word << (self.at % 8) >> 32) as u32;
        self.at += count;
        if count == 0 { 0 } else { value >> (32 - count) }
    }

    pub fn flag(&mut self) -> bool {
        self.take(1) == 1
    }

    /// Signed, in two's complement.
    pub fn signed(&mut self, count: usize) -> i32 {
        (self.take(count) << (32 - count)) as i32 >> (32 - count)
    }

    pub fn skip(&mut self, count: usize) {
        self.at += count;
    }

    pub fn check(&self) -> Result<(), Error> {
        if self.at > self.data.len() * 8 { Err(Error::Damaged("the frame ran out")) } else { Ok(()) }
    }
}
