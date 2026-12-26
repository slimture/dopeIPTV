//! Läser bitar ur en NAL-enhet (ITU-T H.265, 7.2 och 9.2).

/// Varför något inte gick att läsa.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fault {
    /// Data tog slut.
    End,
    /// Ett värde som standarden inte tillåter.
    Invalid(&'static str),
    /// Tillåtet, men inget vi stöder.
    Unsupported(&'static str),
}

pub type Res<T> = Result<T, Fault>;

pub struct Bits<'a> {
    data: &'a [u8],
    next: usize,
    /// Byten som läses just nu, och hur många av dess bitar som är kvar.
    byte: u8,
    left: u32,
    /// Ta bort 0x03 efter två nollor (emulation prevention).
    escaped: bool,
    zeros: u32,
    removed: usize,
    read: usize,
}

impl<'a> Bits<'a> {
    /// Innehållet i en NAL-enhet, efter dess huvud.
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, next: 0, byte: 0, left: 0, escaped: true, zeros: 0, removed: 0, read: 0 }
    }

    /// Data där 0x03 redan är borttagna.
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

    /// Högst 32 bitar, den första mest värd.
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

    /// Hoppar över bitar som inte betyder något för oss.
    pub fn skip(&mut self, mut count: u32) -> Res<()> {
        while count > 0 {
            let step = count.min(32);
            self.bits(step)?;
            count -= step;
        }
        Ok(())
    }

    /// Exp-Golomb utan tecken, ue(v).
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

    /// ue(v) som högst får vara `max`.
    pub fn ue_max(&mut self, max: u32, name: &'static str) -> Res<u32> {
        let value = self.ue()?;
        if value > max { Err(Fault::Invalid(name)) } else { Ok(value) }
    }

    /// Exp-Golomb med tecken, se(v).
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

    /// Lästa bitar, utan de borttagna 0x03.
    pub fn position(&self) -> usize {
        self.read
    }

    /// Borttagna 0x03 hittills.
    pub fn removed(&self) -> usize {
        self.removed
    }

    /// Finns det mer än avslutningen kvar (more_rbsp_data i 7.2)?
    pub fn more_rbsp_data(&self) -> bool {
        // Avslutningen är den sista ettan i datat, men en skyddsbyte
        // sist räknas inte.
        let mut end = self.data.len();
        let last = loop {
            let Some(last) = self.data[..end].iter().rposition(|&b| b != 0) else { return false };
            if !(self.escaped && self.data[last] == 3 && last >= 2 && self.data[last - 2..last] == [0, 0]) {
                break last;
            }
            end = last - 2;
        };
        let stop = 7 - self.data[last].trailing_zeros() as usize;
        let (byte, bit) = if self.left > 0 { (self.next - 1, 8 - self.left as usize) } else { (self.next, 0) };
        (byte, bit) < (last, stop)
    }
}

/// Tar bort 0x03 efter två nollor (7.3.1.1). `removed` får platserna i
/// `data` där de stod.
pub fn unescape(data: &[u8], out: &mut Vec<u8>, mut removed: Option<&mut Vec<u32>>) {
    out.clear();
    out.reserve(data.len());
    let mut from = 0;
    let mut at = 2;
    while at < data.len() {
        // De flesta byte är större än tre: hoppa tre steg i taget.
        if data[at] > 3 {
            at += 3;
        } else if data[at] == 3 && data[at - 1] == 0 && data[at - 2] == 0 {
            out.extend_from_slice(&data[from..at]);
            if let Some(removed) = removed.as_deref_mut() {
                removed.push(at as u32);
            }
            from = at + 1;
            at += 3;
        } else {
            at += 1;
        }
    }
    out.extend_from_slice(&data[from..]);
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
        let mut bits = Bits::new(&[0b1010_0110, 0b0100_0010, 0b1000_0000]);
        assert_eq!([0; 5].map(|_| bits.se().unwrap()), [0, 1, -1, 2, -2]);
        // 32 nollor finns inte.
        assert_eq!(Bits::plain(&[0, 0, 0, 0, 0x80, 0, 0, 0, 0]).ue(), Err(Fault::Invalid("ue(v)")));
    }

    #[test]
    fn tar_bort_skyddsbyte() {
        let mut bits = Bits::new(&[0x12, 0, 0, 3, 1, 0, 0, 3, 0, 0, 3]);
        assert_eq!(bits.bits(32), Ok(0x1200_0001));
        assert_eq!(bits.bits(32), Ok(0));
        assert_eq!((bits.position(), bits.removed()), (64, 2));
        assert_eq!(bits.flag(), Err(Fault::End));
        assert_eq!(Bits::plain(&[0, 0, 3]).bits(24), Ok(3));
    }

    #[test]
    fn hela_enheten_utan_skyddsbyte() {
        // Samma svar som bitläsaren ger, för alla korta följder av 0, 1 och 3.
        for length in 0..9usize {
            for code in 0..3usize.pow(length as u32) {
                let data: Vec<u8> = (0..length).map(|i| [0, 1, 3][code / 3usize.pow(i as u32) % 3]).collect();
                let (mut out, mut removed) = (Vec::new(), Vec::new());
                unescape(&data, &mut out, Some(&mut removed));
                let mut bits = Bits::new(&data);
                let mut expected = Vec::new();
                while let Ok(byte) = bits.bits(8) {
                    expected.push(byte as u8);
                }
                assert_eq!(out, expected, "{data:?}");
                assert_eq!(removed.len(), bits.removed(), "{data:?}");
            }
        }
    }

    #[test]
    fn vet_nar_bara_slutet_ar_kvar() {
        let mut bits = Bits::new(&[0b1010_0000, 0b1000_0000]);
        assert!(bits.more_rbsp_data());
        bits.bits(8).unwrap();
        assert!(!bits.more_rbsp_data());
        let mut bits = Bits::new(&[0xff, 0x80, 0, 0, 3]);
        assert!(bits.more_rbsp_data());
        bits.bits(8).unwrap();
        assert!(!bits.more_rbsp_data());
        assert!(!Bits::new(&[]).more_rbsp_data());
    }
}
