//! Writes bits and code words.
use super::super::huffman::Canonical;
use super::super::tables;
use std::sync::OnceLock;

/// The most significant bits first.
#[derive(Default)]
pub struct Writer {
    pub data: Vec<u8>,
    hold: u64,
    held: u32,
}

impl Writer {
    /// At most 32 bits.
    pub fn put(&mut self, value: u32, count: u32) {
        self.hold = self.hold << count | u64::from(value);
        self.held += count;
        while self.held >= 8 {
            self.held -= 8;
            self.data.push((self.hold >> self.held) as u8);
        }
    }

    pub fn code(&mut self, (length, code): (u8, u32)) {
        self.put(code, length.into());
    }

    /// Pads to a whole byte.
    pub fn finish(mut self) -> Vec<u8> {
        self.put(0, (8 - self.held) % 8);
        self.data
    }
}

/// Length and code word, with the value as position.
type Codes = Vec<(u8, u32)>;

pub struct Books {
    pub factors: Codes,
    pub spectrum: Vec<Codes>,
}

pub fn books() -> &'static Books {
    static BOOKS: OnceLock<Books> = OnceLock::new();
    let turn = |book: &Canonical| {
        let mut out = vec![(0, 0); book.order.len()];
        for (length, code, value) in book.codes() {
            out[usize::from(value)] = (length as u8, code);
        }
        out
    };
    BOOKS.get_or_init(|| Books { factors: turn(&tables::SCALE_FACTORS), spectrum: tables::SPECTRUM.iter().map(turn).collect() })
}
