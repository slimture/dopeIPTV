//! What is left when the curve is removed (Vorbis I, section 8).
use super::bits::{Bits, Book};

pub struct Residue {
    kind: u32,
    begin: usize,
    end: usize,
    size: usize,
    classes: usize,
    main: usize,
    /// Per class, one book for each of the eight passes.
    books: Vec<[Option<u8>; 8]>,
}

impl Residue {
    pub fn read(bits: &mut Bits, books: &[Book]) -> Option<Self> {
        let kind = bits.take(16)?;
        let begin = bits.take(24)? as usize;
        let end = bits.take(24)? as usize;
        let size = bits.take(24)? as usize + 1;
        let classes = bits.take(6)? as usize + 1;
        let main = bits.take(8)? as usize;
        let mut rounds = Vec::new();
        for _ in 0..classes {
            let low = bits.take(3)?;
            let high = if bits.flag()? { bits.take(5)? } else { 0 };
            rounds.push(high << 3 | low);
        }
        let mut list = Vec::new();
        for rounds in rounds {
            let mut row = [None; 8];
            for (_, book) in row.iter_mut().enumerate().filter(|(i, _)| rounds >> i & 1 == 1) {
                let number = bits.take(8)?;
                let found = books.get(number as usize)?;
                if !found.has_vectors() {
                    return None;
                }
                *book = Some(number as u8);
            }
            list.push(row);
        }
        let fine = kind <= 2 && end >= begin && books.get(main)?.dimensions > 0;
        fine.then_some(Self { kind, begin, end, size, classes, main, books: list })
    }

    /// `used` says which channels are not silent. If the packet ends, what has already been read is
    /// right.
    pub fn decode(&self, bits: &mut Bits, books: &[Book], used: &[bool], out: &mut [&mut [f32]]) {
        if !used.contains(&true) {
            return;
        }
        if self.kind < 2 {
            self.vectors(bits, books, used, out);
            return;
        }
        // All channels are interleaved in a single sequence.
        let count = out.len();
        let mut all = vec![0.0; out[0].len() * count];
        self.vectors(bits, books, &[true], &mut [&mut all]);
        for (c, out) in out.iter_mut().enumerate() {
            out.iter_mut().zip(all.iter().skip(c).step_by(count)).for_each(|(out, v)| *out = *v);
        }
    }

    fn vectors(&self, bits: &mut Bits, books: &[Book], used: &[bool], out: &mut [&mut [f32]]) -> Option<()> {
        let length = out[0].len();
        let (begin, end) = (self.begin.min(length), self.end.min(length));
        let parts = (end - begin) / self.size;
        let main = &books[self.main];
        let mut classes = vec![0u8; parts * out.len()];
        for round in 0..8 {
            if round > 0 && self.books.iter().all(|b| b[round].is_none()) {
                continue;
            }
            for first in (0..parts).step_by(main.dimensions) {
                let group = first..parts.min(first + main.dimensions);
                if round == 0 {
                    for c in (0..out.len()).filter(|c| used[*c]) {
                        let mut code = main.number(bits)? as usize;
                        for i in (0..main.dimensions).rev() {
                            if first + i < parts {
                                classes[c * parts + first + i] = (code % self.classes) as u8;
                            }
                            code /= self.classes;
                        }
                    }
                }
                for part in group {
                    for c in (0..out.len()).filter(|c| used[*c]) {
                        let Some(book) = self.books[classes[c * parts + part] as usize][round] else { continue };
                        let at = begin + part * self.size;
                        self.part(bits, &books[book as usize], &mut out[c][at..at + self.size])?;
                    }
                }
            }
        }
        Some(())
    }

    fn part(&self, bits: &mut Bits, book: &Book, out: &mut [f32]) -> Option<()> {
        if self.kind == 0 {
            let step = out.len() / book.dimensions;
            for i in 0..step {
                let vector = book.vector(bits)?;
                out.iter_mut().skip(i).step_by(step).zip(vector).for_each(|(out, v)| *out += v);
            }
        } else {
            for out in out.chunks_mut(book.dimensions) {
                out.iter_mut().zip(book.vector(bits)?).for_each(|(out, v)| *out += v);
            }
        }
        Some(())
    }
}
