//! Kodord av varierande längd, och koefficienterna som byggs av dem.
use super::tables::{self, Codes};
use crate::video::mpeg2::bits::Bits;
use std::sync::LazyLock;

/// Så många bitar slås upp direkt. Längre kodord är ovanliga, och söks.
const DIRECT: u32 = 11;

/// Kodorden i en tabell. Värdet är platsen i den.
pub struct Vlc {
    /// Längden, noll när kodordet är längre eller inte finns, och värdet.
    direct: Vec<(u8, u16)>,
    /// De långa, i ordning: kodordet flyttat till vänster, längden och värdet.
    long: Vec<(u32, u8, u16)>,
}

impl Vlc {
    pub fn new(codes: &Codes) -> Self {
        let mut this = Self { direct: vec![(0, 0); 1 << DIRECT], long: Vec::new() };
        for (value, &(code, length)) in codes.iter().enumerate() {
            if u32::from(length) <= DIRECT {
                let free = DIRECT - u32::from(length);
                let first = (code << free) as usize;
                this.direct[first..first + (1 << free)].fill((length, value as u16));
            } else {
                this.long.push((code << (32 - u32::from(length)), length, value as u16));
            }
        }
        this.long.sort_unstable();
        this
    }

    /// Kodorden skrivna som text, för de små tabellerna.
    pub fn text(codes: &str) -> Self {
        let codes: Vec<_> = codes.split_whitespace().map(|c| (u32::from_str_radix(c, 2).unwrap(), c.len() as u8)).collect();
        Self::new(&codes)
    }

    #[inline]
    pub fn read(&self, bits: &mut Bits) -> Option<usize> {
        let (length, value) = self.direct[bits.peek(DIRECT) as usize];
        if length > 0 {
            bits.skip(length.into());
            return Some(value.into());
        }
        let next = bits.peek(32);
        let &(code, length, value) = self.long.get(self.long.partition_point(|l| l.0 <= next).checked_sub(1)?)?;
        if (next ^ code) >> (32 - u32::from(length)) != 0 {
            return None;
        }
        bits.skip(length.into());
        Some(value.into())
    }
}

/// För huvuden, där det inte är bråttom.
pub fn short<T: Copy>(bits: &mut Bits, codes: &[(&str, T)]) -> Option<T> {
    codes.iter().find(|(code, _)| bits.peek(code.len() as u32) == code.bytes().fold(0, |v, b| v << 1 | u32::from(b == b'1'))).map(|&(code, value)| {
        bits.skip(code.len() as u32);
        value
    })
}

/// Nollor före, värdet med tecken, och om det är blockets sista.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Coefficient {
    pub run: u8,
    pub level: i16,
    pub last: bool,
}

/// Hur långa de största värdena är, sagt första gången ett kommer.
#[derive(Clone, Copy, Default)]
pub struct Sizes {
    /// Kvantiseringen är låg eller varierar, så att värdena kan vara större.
    pub wide: bool,
    /// En längd som är noll följs av så här många bitar till.
    more: u32,
    known: Option<(u32, u32)>,
}

impl Sizes {
    pub fn new(wide: bool) -> Self {
        Self { wide, more: 2, known: None }
    }

    /// I WMV7.
    pub fn old(wide: bool) -> Self {
        Self { more: 1, ..Self::new(wide) }
    }

    /// Tabell 59 till 61.
    pub fn read(&mut self, bits: &mut Bits) -> Option<(u32, u32)> {
        if self.known.is_none() {
            let level = if self.wide {
                match bits.take(3) {
                    0 => 8 + bits.take(self.more),
                    n => n,
                }
            } else {
                (2..8).find(|_| bits.flag()).unwrap_or(8)
            };
            self.known = Some((level, 3 + bits.take(2)));
        }
        self.known
    }
}

pub struct Coefficients {
    vlc: Vlc,
    values: Vec<Coefficient>,
    /// Största värdet för varje antal nollor, och tvärtom.
    levels: [[u8; 64]; 2],
    runs: [[u8; 64]; 2],
}

impl Coefficients {
    fn new(set: &tables::Set) -> Self {
        let mut this = Self { vlc: Vlc::new(set.codes), values: Vec::new(), levels: [[0; 64]; 2], runs: [[0; 64]; 2] };
        for (last, pairs) in [set.inside, set.last].into_iter().enumerate() {
            for &(run, level) in pairs {
                this.values.push(Coefficient { run, level: level.into(), last: last == 1 });
                let (most_level, most_run) = (&mut this.levels[last][usize::from(run)], &mut this.runs[last][usize::from(level)]);
                (*most_level, *most_run) = (level.max(*most_level), run.max(*most_run));
            }
        }
        this
    }

    /// 8.1.3.4: det som är för stort för tabellen läggs till på tre sätt.
    #[inline]
    pub fn read(&self, bits: &mut Bits, sizes: &mut Sizes) -> Option<Coefficient> {
        self.with(bits, 1, |bits| {
            let last = bits.flag();
            let (level, run) = sizes.read(bits)?;
            let run = bits.take(run) as u8;
            let negative = bits.flag();
            let level = bits.take(level) as i16;
            Some(Coefficient { run, level: if negative { -level } else { level }, last })
        })
    }

    /// Som `with`, men det som inte finns i tabellen står alltid för sig.
    pub fn bare(&self, bits: &mut Bits, whole: impl FnOnce(&mut Bits) -> Option<Coefficient>) -> Option<Coefficient> {
        let Some(&value) = self.values.get(self.vlc.read(bits)?) else { return whole(bits) };
        Some(Coefficient { level: if bits.flag() { -value.level } else { value.level }, ..value })
    }

    /// Så som de läses också i Microsofts äldre format. `more` är hur mycket
    /// längre än den längsta raden av nollor det andra sättet når, och
    /// `whole` läser det tredje, där allt står för sig.
    #[inline(always)]
    pub fn with(&self, bits: &mut Bits, more: u8, whole: impl FnOnce(&mut Bits) -> Option<Coefficient>) -> Option<Coefficient> {
        let signed = |bits: &mut Bits, c: Coefficient| Coefficient { level: if bits.flag() { -c.level } else { c.level }, ..c };
        let first = self.vlc.read(bits)?;
        if let Some(&value) = self.values.get(first) {
            return Some(signed(bits, value));
        }
        if bits.flag() {
            let mut value = *self.values.get(self.vlc.read(bits)?)?;
            value.level += i16::from(self.levels[usize::from(value.last)][usize::from(value.run)]);
            return Some(signed(bits, value));
        }
        if bits.flag() {
            let mut value = *self.values.get(self.vlc.read(bits)?)?;
            value.run += self.runs[usize::from(value.last)][value.level as usize] + more;
            return Some(signed(bits, value));
        }
        whole(bits)
    }
}

/// Hur ett block är delat: i ett, i två på höjden, i två på bredden eller i
/// fyra. Och vilka av delarna som har något: den första i den lägsta biten.
pub type Split = (u32, u8);

/// I den ordning kodorden står nedan, åtta för varje.
pub const SPLITS: [Split; 8] = [(0, 1), (1, 2), (1, 1), (1, 3), (2, 2), (2, 1), (2, 3), (3, 0)];

// Tabell 54 till 56: först de som bara gäller det första blocket.
const TTMB: [&str; 3] = [
    "11 101110 1011111 00 10110 10101 01 100 10100 1011110001 101111001 101111011 101111000000 101111000001 10111100001 101111010",
    "110 0110 0011 0111 1111 1110 000 010 10 0010100 0010001 001011 001001 00100001 0010101 00100000",
    "110 000 1110 00101 010 011 0011 1111 10 0010000001 00100001 001001 00100000001 001000001 0010001 00100000000",
];
// Tabell 62 till 64.
const TTBLK: [&str; 3] =
    ["11 10001 10000 00 10010 10011 01 101", "11 1000 1001 011 000 001 101 010", "01 100 1011 1010 110 111 000 001"];
// Tabell 65 till 67: ett till femton, där den första delen är den högsta biten.
const QUARTERS: [&str; 3] = [
    "01110 01100 00111 01011 01001 011010 0010 01010 011011 01000 0000 00110 0001 01111 1",
    "1110 000 1000 1111 1010 00100 10111 1101 00101 1001 11001 0011 11000 10110 01",
    "101 110 0010 010 1000 00000 11100 011 00001 0011 11101 0001 10011 10010 1111",
];

/// Vilken av de tre som gäller efter bildens kvantisering.
pub fn rate(quant: u32) -> usize {
    usize::from(quant > 4) + usize::from(quant > 12)
}

pub static TABLES: LazyLock<Tables> = LazyLock::new(Tables::new);

pub struct Tables {
    /// Lite och mycket rörelse, medel och hög kvalitet; intra och inter av varje.
    pub coefficients: [[Coefficients; 2]; 4],
    pub dc: [Vlc; 4],
    pub pattern_i: Vlc,
    pub pattern_p: [Vlc; 4],
    pub vectors: [Vlc; 4],
    pub macroblock_split: [Vlc; 3],
    pub block_split: [Vlc; 3],
    quarters: [Vlc; 3],
    pub woven: Woven,
}

/// Det som bara bilder med radsprång har.
pub struct Woven {
    pub four: [Vlc; 4],
    pub two: [Vlc; 4],
    pub pattern: [Vlc; 8],
    /// När halvbilden hämtar ur en annan, och när den hämtar ur två.
    pub vectors_one: [Vlc; 4],
    pub vectors_two: [Vlc; 8],
    /// Makroblockens sorter i halvbilder: högst en rörelse, och högst fyra.
    pub modes: [[Vlc; 8]; 2],
    /// Och i hela bilder: högst två, och högst fyra.
    pub frame_modes: [[Vlc; 4]; 2],
}

impl Tables {
    fn new() -> Self {
        Self {
            coefficients: std::array::from_fn(|n| std::array::from_fn(|k| Coefficients::new(&tables::SETS[n][k]))),
            dc: tables::DC.map(Vlc::new),
            pattern_i: Vlc::new(tables::PATTERN_I),
            pattern_p: tables::PATTERN_P.map(Vlc::new),
            vectors: tables::VECTORS.map(Vlc::new),
            macroblock_split: TTMB.map(Vlc::text),
            block_split: TTBLK.map(Vlc::text),
            quarters: QUARTERS.map(Vlc::text),
            woven: Woven {
                four: tables::MOVED_FOUR.map(Vlc::new),
                two: tables::MOVED_TWO.map(Vlc::new),
                pattern: tables::PATTERN_WOVEN.map(Vlc::new),
                vectors_one: tables::VECTORS_ONE.map(Vlc::new),
                vectors_two: tables::VECTORS_TWO.map(Vlc::new),
                modes: [tables::MODES_ONE.map(Vlc::new), tables::MODES_MIXED.map(Vlc::new)],
                frame_modes: [tables::MODES_TWO.map(Vlc::new), tables::MODES_FOUR.map(Vlc::new)],
            },
        }
    }

    /// Vilka delar som har något, när det sägs för sig (tabell 65 till 68).
    pub fn parts(&self, bits: &mut Bits, kind: u32, rate: usize) -> Option<u8> {
        match kind {
            0 => Some(1),
            3 => self.quarters[rate].read(bits).map(|n| ((n as u8 + 1) << 4).reverse_bits()),
            _ if !bits.flag() => Some(3),
            _ => Some(if bits.flag() { 1 } else { 2 }),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn de_sma_tabellerna_ar_hela() {
        for codes in TTMB.iter().chain(&TTBLK).chain(&QUARTERS) {
            let sum: f64 = codes.split_whitespace().map(|c| 0.5f64.powi(c.len() as i32)).sum();
            assert_eq!(sum, 1.0, "{codes}");
        }
    }
}
