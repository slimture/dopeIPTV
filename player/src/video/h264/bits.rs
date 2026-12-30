//! Reads bits from a NAL unit (ITU-T H.264, 7.2 and 9.1).

/// Why something could not be read.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fault {
    /// The data ran out.
    End,
    /// A value that the standard does not allow.
    Invalid(&'static str),
    /// Allowed, but nothing we support.
    Unsupported(&'static str),
}

pub type Res<T> = Result<T, Fault>;

pub struct Bits<'a> {
    data: &'a [u8],
    next: usize,
    /// The byte being read right now, and how many of its bits are left.
    byte: u8,
    left: u32,
    /// Remove 0x03 after two zeros (emulation prevention).
    escaped: bool,
    zeros: u32,
    removed: usize,
    read: usize,
}

impl<'a> Bits<'a> {
    /// The contents of a NAL unit, after its header.
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, next: 0, byte: 0, left: 0, escaped: true, zeros: 0, removed: 0, read: 0 }
    }

    /// Data where 0x03 are already removed.
    pub fn plain(data: &'a [u8]) -> Self {
        Self { escaped: false, ..Self::new(data) }
    }

    fn fetch(&mut self) -> Res<()> {
        let mut byte = *self.data.get(self.next).ok_or(Fault::End)?;
        if self.escaped && self.zeros >= 2 && byte == 3 {
            self.next += 1;
            self.removed += 1;
            self.zeros = 0;
            byte = *self.data.get(self.next).ok_or(Fault::End)?;
        }
        self.zeros = if byte == 0 { self.zeros + 1 } else { 0 };
        self.next += 1;
        self.byte = byte;
        self.left = 8;
        Ok(())
    }

    pub fn flag(&mut self) -> Res<bool> {
        if self.left == 0 {
            self.fetch()?;
        }
        self.left -= 1;
        self.read += 1;
        Ok(self.byte >> self.left & 1 != 0)
    }

    /// At most 32 bits, the first one most significant.
    pub fn bits(&mut self, count: u32) -> Res<u32> {
        let mut value = 0u32;
        let mut todo = count;
        while todo > 0 {
            if self.left == 0 {
                self.fetch()?;
            }
            let take = todo.min(self.left);
            self.left -= take;
            let part = u32::from(self.byte) >> self.left & ((1 << take) - 1);
            value = if take == 32 { part } else { value << take | part };
            todo -= take;
        }
        self.read += count as usize;
        Ok(value)
    }

    /// Unsigned Exp-Golomb, ue(v).
    pub fn ue(&mut self) -> Res<u32> {
        let mut zeros = 0;
        while !self.flag()? {
            zeros += 1;
            if zeros > 31 {
                return Err(Fault::Invalid("ue(v)"));
            }
        }
        Ok((1u32 << zeros) - 1 + self.bits(zeros)?)
    }

    /// ue(v) that may be at most `max`.
    pub fn ue_max(&mut self, max: u32, name: &'static str) -> Res<u32> {
        let value = self.ue()?;
        if value > max { Err(Fault::Invalid(name)) } else { Ok(value) }
    }

    /// Signed Exp-Golomb, se(v).
    pub fn se(&mut self) -> Res<i32> {
        let code = self.ue()?;
        let size = (code / 2 + code % 2) as i32;
        Ok(if code % 2 == 1 { size } else { -size })
    }

    pub fn se_range(&mut self, min: i32, max: i32, name: &'static str) -> Res<i32> {
        let value = self.se()?;
        if value < min || value > max { Err(Fault::Invalid(name)) } else { Ok(value) }
    }

    pub fn aligned(&self) -> bool {
        self.left == 0
    }

    /// Bits read, without the removed 0x03.
    pub fn position(&self) -> usize {
        self.read
    }

    /// 0x03 removed so far.
    pub fn removed(&self) -> usize {
        self.removed
    }

    /// Is there more than the trailing bits left (more_rbsp_data in 7.2)?
    pub fn more_rbsp_data(&self) -> bool {
        // The trailing bits start at the last one bit in the data, but an emulation prevention byte
        // at the end does not count.
        let mut end = self.data.len();
        let last = loop {
            let Some(last) = self.data[..end].iter().rposition(|&b| b != 0) else { return false };
            if !(self.escaped && self.data[last] == 3 && last >= 2 && self.data[last - 2..last] == [0, 0]) {
                break last;
            }
            end = last - 2;
        };
        let stop = 7 - self.data[last].trailing_zeros() as usize;
        // Where the next bit is.
        let (byte, bit) = if self.left > 0 { (self.next - 1, 8 - self.left as usize) } else { (self.next, 0) };
        (byte, bit) < (last, stop)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn laser_golomb() {
        // 1, 010, 011, 00100, 00101, 0001000: 0, 1, 2, 3, 4, 7
        let mut bits = Bits::new(&[0b1010_0110, 0b0100_0010, 0b1000_1000]);
        assert_eq!([0, 1, 2, 3, 4, 7].map(|_| bits.ue().unwrap()), [0, 1, 2, 3, 4, 7]);
        assert_eq!(bits.position(), 24);
        assert_eq!(bits.flag(), Err(Fault::End));
        // Signed: 0, 1, -1, 2, -2
        let mut bits = Bits::new(&[0b1010_0110, 0b0100_0010, 0b1000_0000]);
        assert_eq!([0; 5].map(|_| bits.se().unwrap()), [0, 1, -1, 2, -2]);
    }

    #[test]
    fn storsta_golomb() {
        // 31 zeros, a one and 31 ones: 2^32 - 2.
        let mut bits = Bits::new(&[0, 0, 0, 1, 0xff, 0xff, 0xff, 0xfe]);
        bits.escaped = false;
        assert_eq!(bits.ue(), Ok(u32::MAX - 1));
        let mut bits = Bits::plain(&[0, 0, 0, 1, 0xff, 0xff, 0xff, 0xfe]);
        assert_eq!(bits.se(), Ok(i32::MIN + 1));
        // 32 zeros do not exist.
        assert_eq!(Bits::plain(&[0, 0, 0, 0, 0x80, 0, 0, 0, 0]).ue(), Err(Fault::Invalid("ue(v)")));
    }

    #[test]
    fn tar_bort_skyddsbyte() {
        let mut bits = Bits::new(&[0x12, 0, 0, 3, 1, 0, 0, 3, 0, 0, 3]);
        assert_eq!(bits.bits(32), Ok(0x1200_0001));
        assert_eq!(bits.bits(32), Ok(0));
        assert_eq!((bits.position(), bits.removed()), (64, 2));
        // A three at the end is also removed, and then it is over.
        assert_eq!(bits.flag(), Err(Fault::End));
        assert_eq!(Bits::plain(&[0, 0, 3]).bits(24), Ok(3));
    }

    #[test]
    fn vet_nar_bara_slutet_ar_kvar() {
        let mut bits = Bits::new(&[0b1010_0000, 0b1000_0000]);
        assert!(bits.more_rbsp_data());
        bits.bits(8).unwrap();
        assert!(!bits.more_rbsp_data());
        let mut bits = Bits::new(&[0b1011_0000]);
        bits.bits(2).unwrap();
        assert!(bits.more_rbsp_data());
        bits.flag().unwrap();
        assert!(!bits.more_rbsp_data());
        assert!(!Bits::new(&[]).more_rbsp_data());
        // Zeros and an emulation prevention byte after the trailing bits.
        let mut bits = Bits::new(&[0xff, 0x80, 0, 0, 3]);
        assert!(bits.more_rbsp_data());
        bits.bits(8).unwrap();
        assert!(!bits.more_rbsp_data());
    }
}
