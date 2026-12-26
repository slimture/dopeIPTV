//! Läser bitar med den viktigaste först, och koder av olika längd.

#[derive(Clone)]
pub struct Bits<'a> {
    data: &'a [u8],
    /// I bitar från början. Efter slutet kommer nollor.
    pub at: usize,
}

impl<'a> Bits<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, at: 0 }
    }

    /// De närmaste 32 bitarna, utan att gå vidare.
    pub fn peek32(&self) -> u32 {
        let byte = self.at / 8;
        let full = match self.data.get(byte..).and_then(|d| d.first_chunk::<8>()) {
            Some(bytes) => u64::from_be_bytes(*bytes),
            None => {
                let mut bytes = [0; 8];
                let rest = self.data.get(byte..).unwrap_or(&[]);
                bytes[..rest.len()].copy_from_slice(rest);
                u64::from_be_bytes(bytes)
            }
        };
        (full << (self.at % 8) >> 32) as u32
    }

    /// Högst 32 bitar.
    pub fn take(&mut self, count: u32) -> u32 {
        if count == 0 {
            return 0;
        }
        let value = self.peek32() >> (32 - count);
        self.at += count as usize;
        value
    }

    pub fn flag(&mut self) -> bool {
        self.take(1) != 0
    }

    /// Med tecken, i tvåkomplement.
    pub fn signed(&mut self, count: u32) -> i32 {
        if count == 0 {
            return 0;
        }
        let value = (self.peek32() as i32) >> (32 - count);
        self.at += count as usize;
        value
    }

    pub fn skip(&mut self, count: usize) {
        self.at = self.at.saturating_add(count);
    }

    pub fn align(&mut self) {
        self.at = self.at.next_multiple_of(8);
    }

    pub fn left(&self) -> usize {
        (self.data.len() * 8).saturating_sub(self.at)
    }

    pub fn overrun(&self) -> bool {
        self.at > self.data.len() * 8
    }
}

const FIRST: u32 = 9;

/// Koder av olika längd, uppslagna i en eller två tabeller.
pub struct Codes {
    /// Värde och längd. Är längden noll finns koden inte, och är den över
    /// `FIRST` pekar värdet på en tabell till för så många bitar.
    table: Vec<(u16, u8)>,
}

impl Codes {
    /// Värde, kod och längd för var och en.
    pub fn new(codes: &[(u16, u32, u8)]) -> Self {
        let mut table = vec![(0, 0); 1 << FIRST];
        let short = |code: u32, length: u32| code >> (length - FIRST);
        // Först hur stora de andra tabellerna måste vara.
        for &(_, code, length) in codes.iter().filter(|c| u32::from(c.2) > FIRST) {
            let slot: &mut (u16, u8) = &mut table[short(code, length.into()) as usize];
            slot.1 = slot.1.max(length);
        }
        for slot in 0..1 << FIRST {
            let length = u32::from(table[slot].1);
            if length > FIRST {
                table[slot].0 = (table.len() >> FIRST) as u16;
                // Alltid ett helt antal gånger 512, så att pekaren får plats.
                table.resize((table.len() + (1 << (length - FIRST))).next_multiple_of(1 << FIRST), (0, 0));
            }
        }
        for &(value, code, length) in codes {
            let length = u32::from(length);
            let (base, size, code) = if length > FIRST {
                let (page, longest) = table[short(code, length) as usize];
                let size = u32::from(longest) - FIRST;
                (usize::from(page) << FIRST, size, code & ((1 << (length - FIRST)) - 1))
            } else {
                (0, FIRST, code)
            };
            let own = if length > FIRST { length - FIRST } else { length };
            let from = base + ((code as usize) << (size - own));
            table[from..from + (1 << (size - own))].fill((value, length as u8));
        }
        Self { table }
    }

    /// Koderna i stigande ordning, med värde och längd.
    pub fn ordered(codes: &[(u8, u8)]) -> Self {
        let mut next = 0u64;
        let codes: Vec<_> = codes
            .iter()
            .map(|&(value, length)| {
                let code = (next >> (32 - length)) as u32;
                next += 1 << (32 - length);
                (value.into(), code, length)
            })
            .collect();
        debug_assert_eq!(next, 1 << 32);
        Self::new(&codes)
    }

    /// Inget om ingen kod börjar så.
    pub fn take(&self, bits: &mut Bits) -> Option<u16> {
        let next = bits.peek32();
        let mut entry = self.table[(next >> (32 - FIRST)) as usize];
        let length = u32::from(entry.1);
        if length > FIRST {
            let rest = next << FIRST >> (32 - (length - FIRST));
            entry = self.table[(usize::from(entry.0) << FIRST) + rest as usize];
        }
        bits.at += usize::from(entry.1);
        (entry.1 > 0).then_some(entry.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn koder_av_alla_langder() {
        // 1, 01, 001 och så vidare till 20 bitar, och en sista med bara nollor.
        let codes: Vec<(u16, u32, u8)> =
            (1..=20).map(|n| (n, 1, n as u8)).chain([(21, 0, 20)]).collect();
        let table = Codes::new(&codes);
        for &(value, _, length) in &codes {
            let word = if value == 21 { 0 } else { 1u32 << (32 - length) };
            let bytes = word.to_be_bytes();
            let mut bits = Bits::new(&bytes);
            assert_eq!((table.take(&mut bits), bits.at), (Some(value), length.into()));
        }
        assert_eq!(Codes::new(&[(5, 0, 1)]).take(&mut Bits::new(&[0xff])), None);
    }

    #[test]
    fn tal_i_foljd() {
        let mut bits = Bits::new(&[0b1010_0110, 0xff, 0x80]);
        assert_eq!((bits.take(3), bits.signed(3), bits.take(11)), (5, 1, 0b10_1111_1111_1));
        assert!(!bits.overrun());
        assert_eq!(bits.take(32), 0);
        assert!(bits.overrun());
    }
}
