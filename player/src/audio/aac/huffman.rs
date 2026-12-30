//! Reads bits and code words.
use std::sync::OnceLock;

#[derive(Clone)]
pub struct Bits<'a> {
    data: &'a [u8],
    at: usize,
}

impl<'a> Bits<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, at: 0 }
    }

    /// The next 32 bits without moving on. Zeros after the end.
    fn window(&self) -> u32 {
        let byte = self.at / 8;
        let word = match self.data.get(byte..byte + 8) {
            Some(d) => u64::from_be_bytes(d.try_into().unwrap()),
            None => (0..8).fold(0, |v, i| v << 8 | u64::from(self.data.get(byte + i).copied().unwrap_or(0))),
        };
        (word << (self.at % 8) >> 32) as u32
    }

    /// At most 32 bits.
    pub fn take(&mut self, count: u32) -> u32 {
        if count == 0 {
            return 0;
        }
        let value = self.window() >> (32 - count);
        self.at += count as usize;
        value
    }

    pub fn flag(&mut self) -> bool {
        self.take(1) == 1
    }

    pub fn skip(&mut self, count: usize) {
        self.at = self.at.saturating_add(count);
    }

    /// To the next whole byte, counted from `start`.
    pub fn align(&mut self, start: usize) {
        self.at += (start.wrapping_sub(self.at)) % 8;
    }

    pub fn position(&self) -> usize {
        self.at
    }

    pub fn left(&self) -> usize {
        (self.data.len() * 8).saturating_sub(self.at)
    }

    /// The reading went past the end, so something was broken.
    pub fn overrun(&self) -> bool {
        self.at > self.data.len() * 8
    }

    /// Copies bits to a buffer of their own, for parts that are read later.
    pub fn copy(&mut self, count: usize) -> Vec<u8> {
        let count = count.min(self.left());
        let mut copy: Vec<u8> = (0..count / 8).map(|_| self.take(8) as u8).collect();
        let rest = count as u32 % 8;
        if rest > 0 {
            copy.push((self.take(rest) << (8 - rest)) as u8);
        }
        copy
    }
}

/// Code words in ascending order: (length, count) and the value of each one.
pub struct Canonical {
    pub counts: &'static [(u8, u16)],
    pub order: &'static [u16],
}

impl Canonical {
    /// (length, code word, value) for all code words.
    pub fn codes(&self) -> Vec<(u32, u32, u16)> {
        let mut all = Vec::with_capacity(self.order.len());
        let (mut code, mut last) = (0, 0);
        for &(length, count) in self.counts {
            code <<= u32::from(length) - last;
            last = u32::from(length);
            for _ in 0..count {
                all.push((last, code, self.order[all.len()]));
                code += 1;
            }
        }
        all
    }
}

const FAST: u32 = 10;

pub struct Book {
    /// Length and value for the short code words; length 0 means that it is long.
    fast: Vec<(u8, u16)>,
    /// All code words, shifted to the left in 32 bits and sorted.
    all: Vec<(u32, u8, u16)>,
}

impl Book {
    pub fn new(codes: &[(u32, u32, u16)]) -> Self {
        let mut all: Vec<_> = codes.iter().map(|&(l, c, v)| (c << (32 - l), l as u8, v)).collect();
        all.sort_unstable();
        let mut fast = vec![(0, 0); 1 << FAST];
        for &(l, c, v) in codes.iter().filter(|c| c.0 <= FAST) {
            let first = (c << (FAST - l)) as usize;
            fast[first..first + (1 << (FAST - l))].fill((l as u8, v));
        }
        Self { fast, all }
    }

    #[inline]
    pub fn read(&self, bits: &mut Bits) -> usize {
        let window = bits.window();
        let (mut length, mut value) = self.fast[(window >> (32 - FAST)) as usize];
        if length == 0 {
            // The codes are complete, so some code word always fits.
            let at = self.all.partition_point(|c| c.0 <= window) - 1;
            (length, value) = (self.all[at].1, self.all[at].2);
        }
        bits.at += usize::from(length);
        usize::from(value)
    }
}

pub struct Books {
    pub factors: Book,
    pub spectrum: Vec<Book>,
}

pub fn books() -> &'static Books {
    static BOOKS: OnceLock<Books> = OnceLock::new();
    BOOKS.get_or_init(|| Books {
        factors: Book::new(&super::tables::SCALE_FACTORS.codes()),
        spectrum: super::tables::SPECTRUM.iter().map(|b| Book::new(&b.codes())).collect(),
    })
}

#[cfg(test)]
mod tests {
    use super::super::{ps_tables as ps, sbr_tables as sbr, tables};

    /// Every bit sequence must be exactly one code word, and every value must exist once.
    fn check(codes: Vec<(u32, u32, u16)>, size: u16) {
        assert_eq!(codes.iter().map(|c| 1u64 << (32 - c.0)).sum::<u64>(), 1 << 32);
        let mut starts: Vec<_> = codes.iter().map(|&(l, c, _)| (u64::from(c) << (32 - l), 1u64 << (32 - l))).collect();
        starts.sort_unstable();
        assert!(starts.windows(2).all(|w| w[0].0 + w[0].1 == w[1].0));
        let mut values: Vec<_> = codes.iter().map(|c| c.2).collect();
        values.sort_unstable();
        assert!(values.into_iter().eq(0..size));
    }

    #[test]
    fn kodorden_ar_fullstandiga() {
        let books = tables::SPECTRUM.iter().chain([&tables::SCALE_FACTORS]);
        for (book, size) in books.zip([81, 81, 81, 81, 81, 81, 64, 64, 169, 169, 289, 121]) {
            check(book.codes(), size);
        }
        for (book, size) in [
            (sbr::TIME_15, 121),
            (sbr::BAND_15, 121),
            (sbr::PAN_TIME_15, 49),
            (sbr::PAN_BAND_15, 49),
            (sbr::TIME_30, 63),
            (sbr::BAND_30, 63),
            (sbr::PAN_TIME_30, 25),
            (sbr::PAN_BAND_30, 25),
            (sbr::NOISE_TIME, 63),
            (sbr::PAN_NOISE_TIME, 25),
        ] {
            check(book.codes(), size);
        }
        let books: [&[(u8, u32)]; 10] = [
            &ps::IID_BAND,
            &ps::IID_TIME,
            &ps::IID_FINE_BAND,
            &ps::IID_FINE_TIME,
            &ps::ICC_BAND,
            &ps::ICC_TIME,
            &ps::IPD_BAND,
            &ps::IPD_TIME,
            &ps::OPD_BAND,
            &ps::OPD_TIME,
        ];
        for book in books {
            let codes = book.iter().zip(0..).map(|(&(l, c), v)| (u32::from(l), c, v)).collect();
            check(codes, book.len() as u16);
        }
    }
}
