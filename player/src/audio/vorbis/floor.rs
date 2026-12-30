//! The curve that the strength of the audio follows (Vorbis I, sections 6 and 7).
use super::bits::{Bits, Book, width};

pub enum Floor {
    /// A filter with given frequencies. No recent encoders make these.
    Filter(Filter),
    Lines(Lines),
}

pub struct Filter {
    order: usize,
    amplitude_bits: u32,
    offset: f64,
    books: Vec<u8>,
    /// For short and long blocks: the cosine of each frequency, and how many in a row.
    maps: [Vec<(f64, usize)>; 2],
}

struct Class {
    size: usize,
    /// This many bits of the main code choose the book for each value.
    choice: u32,
    main: u8,
    books: Vec<Option<u8>>,
}

pub struct Lines {
    parts: Vec<u8>,
    classes: Vec<Class>,
    step: usize,
    places: Vec<u32>,
    /// The points from left to right.
    order: Vec<usize>,
    /// The neighbors among the points before.
    around: Vec<(usize, usize)>,
}

/// What is read from the packet, before the curve is drawn.
pub enum Curve {
    Filter { amplitude: u32, places: Vec<f32> },
    Lines(Vec<i32>),
}

fn bark(x: f64) -> f64 {
    13.1 * (0.00074 * x).atan() + 2.24 * (0.000_000_018_5 * x * x).atan() + 0.0001 * x
}

impl Floor {
    pub fn read(bits: &mut Bits, books: &[Book], sizes: [usize; 2]) -> Option<Self> {
        let known = |book: u32| ((book as usize) < books.len()).then_some(book as u8);
        match bits.take(16)? {
            0 => {
                let order = bits.take(8)? as usize;
                let rate = bits.take(16)? as f64;
                let size = bits.take(16)?;
                let amplitude_bits = bits.take(6)?;
                let offset = bits.take(8)? as f64;
                let count = bits.take(4)? + 1;
                let list = (0..count).map(|_| known(bits.take(8)?)).collect::<Option<Vec<_>>>()?;
                let fine = list.iter().all(|b| books[*b as usize].has_vectors());
                if order == 0 || rate == 0.0 || size == 0 || amplitude_bits > 32 || !fine {
                    return None;
                }
                let maps = sizes.map(|n| {
                    let n = n / 2;
                    let mut map: Vec<(u32, usize)> = Vec::new();
                    for i in 0..n {
                        let place = bark(rate * i as f64 / (2 * n) as f64) * size as f64 / bark(0.5 * rate);
                        let place = (place as u32).min(size - 1);
                        match map.last_mut() {
                            Some((last, count)) if *last == place => *count += 1,
                            _ => map.push((place, 1)),
                        }
                    }
                    let turn = |p: u32| (std::f64::consts::PI * p as f64 / size as f64).cos();
                    map.into_iter().map(|(p, count)| (turn(p), count)).collect()
                });
                Some(Self::Filter(Filter { order, amplitude_bits, offset, books: list, maps }))
            }
            1 => {
                let count = bits.take(5)?;
                let parts = (0..count).map(|_| bits.take(4).map(|c| c as u8)).collect::<Option<Vec<_>>>()?;
                let highest = parts.iter().max().map_or(0, |m| m + 1);
                let mut classes = Vec::new();
                for _ in 0..highest {
                    let size = bits.take(3)? as usize + 1;
                    let choice = bits.take(2)?;
                    let main = if choice > 0 { known(bits.take(8)?)? } else { 0 };
                    let mut list = Vec::new();
                    for _ in 0..1 << choice {
                        list.push(match bits.take(8)? {
                            0 => None,
                            book => Some(known(book - 1)?),
                        });
                    }
                    classes.push(Class { size, choice, main, books: list });
                }
                let step = bits.take(2)? as usize + 1;
                let width = bits.take(4)?;
                let mut places = vec![0, 1 << width];
                for &part in &parts {
                    for _ in 0..classes[part as usize].size {
                        places.push(bits.take(width)?);
                    }
                }
                let mut order: Vec<usize> = (0..places.len()).collect();
                order.sort_by_key(|&i| places[i]);
                if places.len() > 65 || order.windows(2).any(|p| places[p[0]] == places[p[1]]) {
                    return None;
                }
                let around = (0..places.len())
                    .map(|i| {
                        let before = 0..i.max(2);
                        let below = before.clone().filter(|&j| places[j] < places[i]).max_by_key(|&j| places[j]);
                        let above = before.filter(|&j| places[j] > places[i]).min_by_key(|&j| places[j]);
                        (below.unwrap_or(0), above.unwrap_or(1))
                    })
                    .collect();
                Some(Self::Lines(Lines { parts, classes, step, places, order, around }))
            }
            _ => None,
        }
    }

    /// Whether the packet says something impossible, so that the rest cannot be read.
    fn impossible(&self, mut bits: Bits) -> bool {
        let Self::Filter(f) = self else { return false };
        let some = bits.take(f.amplitude_bits).is_some_and(|a| a > 0);
        some && bits.take(width(f.books.len() as u32)).is_some_and(|b| b as usize >= f.books.len())
    }

    /// No `Curve` means that the channel is silent in this frame.
    pub fn curve(&self, bits: &mut Bits, books: &[Book]) -> Option<Option<Curve>> {
        (!self.impossible(bits.clone())).then(|| self.values(bits, books))
    }

    fn values(&self, bits: &mut Bits, books: &[Book]) -> Option<Curve> {
        match self {
            Self::Filter(f) => {
                let amplitude = bits.take(f.amplitude_bits)?;
                if amplitude == 0 {
                    return None;
                }
                let book = &books[*f.books.get(bits.take(width(f.books.len() as u32))? as usize)? as usize];
                let (mut places, mut last) = (Vec::new(), 0.0);
                while places.len() < f.order {
                    places.extend(book.vector(bits)?.iter().map(|v| v + last));
                    last = *places.last()?;
                }
                places.truncate(f.order);
                Some(Curve::Filter { amplitude, places })
            }
            Self::Lines(l) => {
                if !bits.flag()? {
                    return None;
                }
                let first = width(l.range() as u32 - 1);
                let mut values = vec![bits.take(first)? as i32, bits.take(first)? as i32];
                for &part in &l.parts {
                    let class = &l.classes[part as usize];
                    let mut choices = 0;
                    if class.choice > 0 {
                        choices = books[class.main as usize].number(bits)?;
                    }
                    for _ in 0..class.size {
                        let book = class.books[choices as usize & (class.books.len() - 1)];
                        choices >>= class.choice;
                        values.push(match book {
                            Some(book) => books[book as usize].number(bits)? as i32,
                            None => 0,
                        });
                    }
                }
                Some(Curve::Lines(values))
            }
        }
    }

    /// Multiplies all frequencies by the curve.
    pub fn apply(&self, curve: &Curve, long: bool, spectrum: &mut [f32]) {
        match (self, curve) {
            (Self::Filter(f), Curve::Filter { amplitude, places }) => {
                f.apply(*amplitude, places, &f.maps[long as usize], spectrum);
            }
            (Self::Lines(l), Curve::Lines(values)) => l.apply(values, spectrum),
            _ => {}
        }
    }
}

impl Filter {
    fn apply(&self, amplitude: u32, places: &[f32], map: &[(f64, usize)], spectrum: &mut [f32]) {
        let places: Vec<f64> = places.iter().map(|&p| (p as f64).cos()).collect();
        let highest = ((1u64 << self.amplitude_bits) - 1) as f64;
        let mut at = 0;
        for &(turn, count) in map {
            let product = |first: usize| {
                places.iter().skip(first).step_by(2).map(|p| 4.0 * (p - turn) * (p - turn)).product::<f64>()
            };
            let (p, q) = if self.order % 2 == 1 {
                ((1.0 - turn * turn) * product(1), 0.25 * product(0))
            } else {
                (0.5 * (1.0 - turn) * product(1), 0.5 * (1.0 + turn) * product(0))
            };
            let level = amplitude as f64 * self.offset / (highest * (p + q).sqrt()) - self.offset;
            let gain = (0.115_129_25 * level).exp().min(1e9) as f32;
            spectrum[at..at + count].iter_mut().for_each(|v| *v *= gain);
            at += count;
        }
    }
}

impl Lines {
    fn range(&self) -> i32 {
        [256, 128, 86, 64][self.step - 1]
    }

    fn apply(&self, values: &[i32], spectrum: &mut [f32]) {
        let range = self.range();
        let mut heights = values.to_vec();
        let mut used = vec![false; values.len()];
        (used[0], used[1]) = (true, true);
        for i in 2..values.len() {
            let (low, high) = self.around[i];
            let (x0, x1) = (self.places[low] as i32, self.places[high] as i32);
            let slope = heights[high] - heights[low];
            let off = slope.abs() * (self.places[i] as i32 - x0) / (x1 - x0);
            let guess = heights[low] + off * slope.signum();
            let (value, above, below) = (values[i], range - guess, guess);
            heights[i] = if value == 0 {
                guess
            } else {
                (used[low], used[high], used[i]) = (true, true, true);
                if value >= 2 * above.min(below) {
                    if above > below { value - below + guess } else { guess - value + above - 1 }
                } else if value % 2 == 1 {
                    guess - (value + 1) / 2
                } else {
                    guess + value / 2
                }
            }
            .clamp(0, 0xffff);
        }
        let level = |i: usize| heights[i] * self.step as i32;
        let (mut x, mut y) = (0, level(0));
        for &i in self.order[1..].iter().filter(|&&i| used[i]) {
            let (to, height) = (self.places[i] as usize, level(i));
            line(x, y, to, height, spectrum);
            (x, y) = (to, height);
        }
        line(x, y, spectrum.len(), y, spectrum);
    }
}

/// The strength for each step. The table in section 10.1 is 140 dB in 256 even steps.
fn gain(step: i32) -> f32 {
    static TABLE: std::sync::LazyLock<[f32; 256]> =
        std::sync::LazyLock::new(|| std::array::from_fn(|i| 10f64.powf((i as f64 - 255.0) * 140.0 / 5120.0) as f32));
    TABLE[step.clamp(0, 255) as usize]
}

/// A straight line in whole steps, as in section 9.2.7.
fn line(x0: usize, y0: i32, x1: usize, y1: i32, spectrum: &mut [f32]) {
    if x0 >= x1 {
        return;
    }
    let (width, rise) = ((x1 - x0) as i32, y1 - y0);
    let (base, direction) = (rise / width, if rise < 0 { -1 } else { 1 });
    let rest = rise.abs() - base.abs() * width;
    let (mut y, mut error) = (y0, 0);
    for v in spectrum.iter_mut().take(x1).skip(x0) {
        *v *= gain(y);
        error += rest;
        y += base;
        if error >= width {
            error -= width;
            y += direction;
        }
    }
}
