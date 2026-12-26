//! Avrundar spektrum så att bruset och bitarna tillsammans kostar minst. Varje
//! band får några steglängder att välja mellan, och den billigaste vägen genom dem
//! alla väljs, för skillnaden mellan grannar kostar också bitar.
use super::super::channel::{SHAPES, ZERO, powers};
use super::writer::{Books, Writer, books};

/// Så många steg åt var håll från det troliga prövas.
const AROUND: i32 = 3;
/// Lägsta och högsta förstärkning i strömmen.
const STATES: usize = 256;
/// Inget band har haft något än.
const FRESH: usize = STATES;

/// Ett band i en grupp av fönster, med värdena i den ordning de skrivs.
pub struct Cell {
    pub from: usize,
    pub to: usize,
    /// Så mycket brus som inte hörs.
    pub limit: f32,
}

#[derive(Clone, Copy)]
struct Try {
    bits: f32,
    noise: f32,
}

pub struct Band {
    cell: Cell,
    energy: f32,
    /// Steglängden där bruset är precis vid gränsen, och den minsta som går att skriva.
    middle: f32,
    least: i32,
    tries: Vec<(i32, Try)>,
}

/// En kanal, färdig att skriva.
#[derive(Default, Clone)]
pub struct Choice {
    /// Kodbok och förstärkning för varje band.
    pub bands: Vec<(u8, i32)>,
    pub levels: Vec<i16>,
    pub bits: usize,
}

pub struct Channel {
    spectrum: Vec<f32>,
    /// Upphöjt till tre fjärdedelar.
    bent: Vec<f32>,
    pub bands: Vec<Band>,
    /// Så många band har varje grupp.
    row: usize,
    short: bool,
}

/// Avrundningen som ger minst fel när stegen växer med värdet.
const ROUND: f32 = 0.4054;

fn quantise(bent: &[f32], factor: i32, out: &mut [i16]) {
    let scale = (-0.1875 * (factor - 100) as f32).exp2();
    out.iter_mut().zip(bent).for_each(|(q, x)| *q = (x * scale + ROUND) as i32 as i16);
}

/// Platsen i boken, och bitarna för tecken och stora värden.
fn word(which: usize, part: &[i16]) -> (usize, u32) {
    let (_, signed, most) = SHAPES[which];
    let most = most as i16;
    if signed {
        let base = 2 * most as usize + 1;
        return (part.iter().fold(0, |at, v| at * base + (v + most) as usize), 0);
    }
    part.iter().fold((0, 0), |(at, bits), v| {
        let size = v.unsigned_abs();
        let escape = if most == 16 && size >= 16 { 2 * (15 - size.leading_zeros()) - 3 } else { 0 };
        (at * (most as usize + 1) + size.min(most as u16) as usize, bits + u32::from(size > 0) + escape)
    })
}

fn cost(books: &Books, which: usize, levels: &[i16]) -> u32 {
    let codes = &books.spectrum[which];
    let one = |part: &[i16]| {
        let (at, more) = word(which, part);
        u32::from(codes[at].0) + more
    };
    if which < 4 { levels.chunks_exact(4).map(one).sum() } else { levels.chunks_exact(2).map(one).sum() }
}

/// De två böcker som passar bäst för ett största värde.
fn fitting(most: u16) -> std::ops::Range<usize> {
    match most {
        0..=1 => 0..2,
        2 => 2..4,
        3..=4 => 4..6,
        5..=7 => 6..8,
        8..=12 => 8..10,
        _ => 10..11,
    }
}

fn largest(levels: &[i16]) -> u16 {
    levels.iter().map(|v| v.unsigned_abs()).max().unwrap_or(0)
}

impl Channel {
    /// `spectrum` i den ordning det skrivs. Banden kommer grupp för grupp.
    pub fn new(spectrum: Vec<f32>, cells: Vec<Cell>, row: usize, short: bool) -> Self {
        let bent: Vec<f32> = spectrum.iter().map(|x| (x.abs() * x.abs().sqrt()).sqrt()).collect();
        let band = |cell: Cell| {
            let (values, bent) = (&spectrum[cell.from..cell.to], &bent[cell.from..cell.to]);
            let energy = values.iter().map(|x| x * x).sum();
            // Bruset är ungefär 4/27 av summan av rötterna, gånger steget upphöjt till 3/2.
            let roots: f32 = values.iter().map(|x| x.abs().sqrt()).sum();
            let middle = 100.0 + 8.0 / 3.0 * (cell.limit * 6.75 / roots.max(1e-9)).log2();
            let most = bent.iter().fold(0.0f32, |m, &x| m.max(x));
            // 8191 är det största värdet som ryms.
            let least = 100.0 + (16.0 / 3.0 * (most.max(1e-9) / 8190.0).log2()).ceil();
            Band { cell, energy, middle, least: least.max(0.0) as i32, tries: Vec::new() }
        };
        let bands = cells.into_iter().map(band).collect();
        Self { spectrum, bent, bands, row, short }
    }

    fn attempt(&mut self, band: usize, factor: i32) -> Try {
        let b = &mut self.bands[band];
        if let Some(known) = b.tries.iter().find(|t| t.0 == factor) {
            return known.1;
        }
        let mut levels = [0; 1024];
        let levels = &mut levels[..b.cell.to - b.cell.from];
        quantise(&self.bent[b.cell.from..b.cell.to], factor, levels);
        let most = largest(levels);
        let new = if most == 0 {
            Try { bits: 0.0, noise: b.energy }
        } else {
            let gain = (0.25 * (factor - 100) as f32).exp2();
            let powers = powers();
            let values = &self.spectrum[b.cell.from..b.cell.to];
            let noise = values.iter().zip(&*levels).map(|(x, q)| (x.abs() - powers[usize::from(*q as u16)] * gain).powi(2)).sum();
            // Tecknen går förlorade i avrundningen, men böckerna för små värden har dem i koden.
            levels.iter_mut().zip(values).for_each(|(q, x)| *q = if *x < 0.0 { -*q } else { *q });
            let bits = fitting(most).map(|k| cost(books(), k, levels)).min().unwrap_or(0);
            Try { bits: bits as f32, noise }
        };
        b.tries.push((factor, new));
        new
    }

    /// Vad det kostar att låta bruset vara så här starkt.
    fn heard(&self, band: usize, noise: f32) -> f32 {
        let b = &self.bands[band];
        (b.cell.to - b.cell.from) as f32 * noise / b.cell.limit
    }

    /// Det bästa när en bit är värd `price`.
    pub fn choose(&mut self, price: f32) -> Choice {
        let count = self.bands.len();
        let steps = &books().factors;
        // Där ett bit mindre brus kostar precis en bit, enligt samma ungefärliga regel.
        let shift = 8.0 / 3.0 * (price * 0.72).log2();
        let mut costs = vec![f32::INFINITY; STATES + 1];
        costs[FRESH] = 0.0;
        let mut from: Vec<[u16; STATES + 1]> = Vec::with_capacity(count);
        // Vilka förstärkningar som är i bruk.
        let (mut low, mut high) = (STATES, 0);
        for b in 0..count {
            let silent = self.heard(b, self.bands[b].energy);
            let mut next: Vec<f32> = costs.iter().map(|c| c + silent).collect();
            // Över gränsen betyder att bandet är tyst och att förstärkningen är kvar.
            let mut back: [u16; STATES + 1] = std::array::from_fn(|s| (s + 1000) as u16);
            let band = &self.bands[b];
            if band.energy > 0.0 && band.energy.is_finite() {
                let middle = ((band.middle + shift).round() as i32).clamp(band.least, 255);
                for factor in (middle - AROUND).max(band.least)..=(middle + AROUND).min(255) {
                    let new = self.attempt(b, factor);
                    if new.bits == 0.0 {
                        break;
                    }
                    let own = self.heard(b, new.noise) + price * new.bits;
                    let factor = factor as usize;
                    let mut best = (costs[FRESH] + price, FRESH);
                    let near = low.max(factor.saturating_sub(60))..(high + 1).min(factor + 61);
                    for before in near {
                        let way = costs[before] + price * f32::from(steps[factor + 60 - before].0);
                        if way < best.0 {
                            best = (way, before);
                        }
                    }
                    if best.0 + own < next[factor] {
                        (next[factor], back[factor]) = (best.0 + own, best.1 as u16);
                    }
                }
            }
            for (s, _) in back[..STATES].iter().enumerate().filter(|(s, b)| usize::from(**b) != s + 1000) {
                (low, high) = (low.min(s), high.max(s));
            }
            costs = next;
            from.push(back);
        }
        let mut at = (0..=STATES).min_by(|a, b| costs[*a].total_cmp(&costs[*b])).unwrap_or(FRESH);
        let mut factors = vec![None; count];
        for b in (0..count).rev() {
            let back = usize::from(from[b][at]);
            if back < 1000 {
                factors[b] = Some(at as i32);
                at = back;
            }
        }
        self.settle(&factors)
    }

    /// Avrundar på riktigt och väljer kodböcker.
    fn settle(&self, factors: &[Option<i32>]) -> Choice {
        let mut levels = vec![0; self.spectrum.len()];
        for (band, factor) in self.bands.iter().zip(factors) {
            if let Some(factor) = *factor {
                let range = band.cell.from..band.cell.to;
                quantise(&self.bent[range.clone()], factor, &mut levels[range.clone()]);
                levels[range.clone()].iter_mut().zip(&self.spectrum[range]).for_each(|(q, x)| *q = if *x < 0.0 { -*q } else { *q });
            }
        }
        // Tysta band har den förra förstärkningen, om de råkar skrivas.
        let mut last = factors.iter().flatten().next().copied().unwrap_or(100);
        let mut bands: Vec<(u8, i32)> = factors.iter().map(|f| {
            last = f.unwrap_or(last);
            (ZERO, last)
        }).collect();
        for (n, row) in bands.chunks_mut(self.row.max(1)).enumerate() {
            self.sections(&levels, n * self.row, row);
        }
        let mut choice = Choice { bands, levels, bits: 0 };
        choice.bits = self.count(&choice);
        choice
    }

    /// Kodböckerna för en grupp: lika i rad kostar mindre än den bästa för varje.
    fn sections(&self, levels: &[i16], first: usize, row: &mut [(u8, i32)]) {
        let begin = if self.short { 7 } else { 9 };
        let mut costs = [0u32; 12];
        let mut best = (0, 12); // Kostnad och bok hittills. Tolv är ingen.
        let mut from: Vec<[u8; 12]> = Vec::with_capacity(row.len());
        for n in 0..row.len() {
            let cell = &self.bands[first + n].cell;
            let part = &levels[cell.from..cell.to];
            let most = largest(part);
            let mut back = [0; 12];
            let mut next = [u32::MAX / 4; 12];
            for book in 0..12 {
                let own = match book {
                    0 if most == 0 => 0,
                    0 => continue,
                    _ if fitting(most).start > book - 1 => continue,
                    _ if most == 0 => cost(books(), book - 1, part) + 1,
                    _ => cost(books(), book - 1, part),
                };
                let stay = if n == 0 { u32::MAX / 4 } else { costs[book] };
                let (way, before) = if stay <= best.0 + begin { (stay, book) } else { (best.0 + begin, best.1) };
                (next[book], back[book]) = (way + own, before as u8);
            }
            costs = next;
            best = (0..12).map(|k| (costs[k], k)).min().unwrap_or(best);
            from.push(back);
        }
        let mut book = best.1;
        for n in (0..row.len()).rev() {
            row[n].0 = book as u8;
            book = usize::from(from[n][book]);
        }
    }

    /// Så många bitar blir kanalen, utom sådant som alltid är lika långt.
    fn count(&self, choice: &Choice) -> usize {
        let (part, whole) = if self.short { (3, 7) } else { (5, 31) };
        let sections: usize = sections(&choice.bands, self.row, self.row).map(|(_, length)| 4 + part * (length / whole + 1)).sum();
        let mut last = None;
        let factors: usize = choice.bands.iter().filter(|b| b.0 != ZERO).map(|b| {
            let step = b.1 - last.replace(b.1).unwrap_or(b.1);
            usize::from(books().factors[(step + 60) as usize].0)
        }).sum();
        let spectrum: u32 = self.bands.iter().zip(&choice.bands).filter(|b| b.1.0 != ZERO).map(|(band, b)| {
            cost(books(), usize::from(b.0) - 1, &choice.levels[band.cell.from..band.cell.to])
        }).sum();
        sections + factors + spectrum as usize
    }

    /// Kodböcker, förstärkningar och sedan värdena, för de `most` lägsta banden i
    /// varje grupp. Mellan dem skrivs `between`.
    pub fn write(&self, choice: &Choice, most: usize, out: &mut Writer, between: impl FnOnce(&mut Writer)) {
        let (size, whole) = if self.short { (3, 7) } else { (5, 31) };
        for (book, mut length) in sections(&choice.bands, self.row, most) {
            out.put(book.into(), 4);
            while length >= whole {
                out.put(whole as u32, size);
                length -= whole;
            }
            out.put(length as u32, size);
        }
        let mut last = choice.gain();
        for b in choice.bands.iter().filter(|b| b.0 != ZERO) {
            out.code(books().factors[(b.1 - std::mem::replace(&mut last, b.1) + 60) as usize]);
        }
        between(out);
        for (band, b) in self.bands.iter().zip(&choice.bands).filter(|b| b.1.0 != ZERO) {
            let which = usize::from(b.0) - 1;
            let (count, signed, _) = SHAPES[which];
            for part in choice.levels[band.cell.from..band.cell.to].chunks_exact(count) {
                out.code(books().spectrum[which][word(which, part).0]);
                if !signed {
                    part.iter().filter(|v| **v != 0).for_each(|v| out.put(u32::from(*v < 0), 1));
                }
                if which == 10 {
                    for size in part.iter().map(|v| u32::from(v.unsigned_abs())).filter(|v| *v >= 16) {
                        let bits = 31 - size.leading_zeros();
                        out.put((1 << (bits - 3)) - 2, bits - 3);
                        out.put(size - (1 << bits), bits);
                    }
                }
            }
        }
    }
}

impl Choice {
    /// Förstärkningen som de andra räknas från.
    pub fn gain(&self) -> i32 {
        self.bands.iter().find(|b| b.0 != ZERO).map_or(100, |b| b.1)
    }
}

/// Så många band behövs i alla grupper.
pub fn used(bands: &[(u8, i32)], row: usize) -> usize {
    bands.chunks(row.max(1)).filter_map(|r| r.iter().rposition(|b| b.0 != ZERO)).max().map_or(0, |b| b + 1)
}

/// Lika kodböcker i rad inom samma grupp: vilken och hur många.
fn sections(bands: &[(u8, i32)], row: usize, most: usize) -> impl Iterator<Item = (u8, usize)> + '_ {
    bands.chunks(row.max(1)).flat_map(move |r| r[..most].chunk_by(|a, b| a.0 == b.0).map(|run| (run[0].0, run.len())))
}
