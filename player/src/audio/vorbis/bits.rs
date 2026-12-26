//! Bitar och kodböcker (Vorbis I, avsnitt 2 och 3). Första biten är den minsta.

/// Så många bitar slås upp direkt.
const FAST: u32 = 10;

#[derive(Clone)]
pub struct Bits<'a> {
    data: &'a [u8],
    at: usize,
}

impl<'a> Bits<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, at: 0 }
    }

    pub fn left(&self) -> usize {
        self.data.len() * 8 - self.at
    }

    /// Nästa 32 bitar, med nollor efter slutet.
    fn peek(&self) -> u32 {
        let from = &self.data[self.at / 8..];
        let mut bytes = [0; 8];
        let count = from.len().min(8);
        bytes[..count].copy_from_slice(&from[..count]);
        (u64::from_le_bytes(bytes) >> (self.at % 8)) as u32
    }

    pub fn take(&mut self, count: u32) -> Option<u32> {
        if count as usize > self.left() {
            self.at = self.data.len() * 8;
            return None;
        }
        let value = self.peek() as u64 & ((1u64 << count) - 1);
        self.at += count as usize;
        Some(value as u32)
    }

    pub fn flag(&mut self) -> Option<bool> {
        self.take(1).map(|v| v == 1)
    }
}

/// Antalet bitar som behövs för talet.
pub fn width(value: u32) -> u32 {
    32 - value.leading_zeros()
}

pub struct Book {
    pub dimensions: usize,
    /// Per början på koden: numret och längden, eller längden noll.
    fast: Vec<(u32, u8)>,
    /// Kodens början vänsterställd, numret och längden, i ordning.
    codes: Vec<(u32, u32, u8)>,
    /// Alla vektorer efter varandra, om boken har några.
    vectors: Vec<f32>,
}

impl Book {
    /// `room` är hur många tal alla böcker tillsammans får ta.
    pub fn read(bits: &mut Bits, room: &mut usize) -> Result<Self, &'static str> {
        const SHORT: &str = "Kodboken i Vorbis är avkortad";
        if bits.take(24).ok_or(SHORT)? != 0x564342 {
            return Err("Kodboken i Vorbis saknar sitt märke");
        }
        let dimensions = bits.take(16).ok_or(SHORT)? as usize;
        let entries = bits.take(24).ok_or(SHORT)? as usize;
        *room = room.checked_sub(entries).ok_or("Kodböckerna i Vorbis är orimligt stora")?;
        let mut lengths = vec![0u8; entries];
        if bits.flag().ok_or(SHORT)? {
            let mut length = bits.take(5).ok_or(SHORT)? + 1;
            let mut at = 0;
            while at < entries {
                let count = bits.take(width((entries - at) as u32)).ok_or(SHORT)? as usize;
                if count > entries - at || length > 32 {
                    return Err("Kodboken i Vorbis har fel längder");
                }
                lengths[at..at + count].fill(length as u8);
                at += count;
                length += 1;
            }
        } else {
            let sparse = bits.flag().ok_or(SHORT)?;
            for length in &mut lengths {
                if !sparse || bits.flag().ok_or(SHORT)? {
                    *length = bits.take(5).ok_or(SHORT)? as u8 + 1;
                }
            }
        }
        let codes = assign(&lengths)?;
        let mut fast = vec![(0, 0); 1 << FAST];
        if let [(_, entry, _)] = codes[..] {
            fast.fill((entry, 1));
        }
        for &(code, entry, length) in codes.iter().filter(|c| c.2 as u32 <= FAST && codes.len() > 1) {
            for slot in fast.iter_mut().skip(code.reverse_bits() as usize).step_by(1 << length) {
                *slot = (entry, length);
            }
        }

        let kind = bits.take(4).ok_or(SHORT)?;
        let mut vectors = Vec::new();
        if kind > 2 {
            return Err("Okänd sorts kodbok i Vorbis");
        }
        if kind > 0 {
            let lowest = float(bits.take(32).ok_or(SHORT)?);
            let step = float(bits.take(32).ok_or(SHORT)?);
            let size = bits.take(4).ok_or(SHORT)? + 1;
            let summed = bits.flag().ok_or(SHORT)?;
            let total = entries.checked_mul(dimensions).ok_or(SHORT)?;
            *room = room.checked_sub(total).ok_or("Kodböckerna i Vorbis är orimligt stora")?;
            let count = if kind == 1 { root(entries, dimensions) } else { total };
            if bits.left() < count * size as usize {
                return Err(SHORT);
            }
            let values: Vec<f32> = (0..count).map(|_| bits.take(size).unwrap_or(0) as f32).collect();
            vectors.reserve_exact(total);
            for entry in 0..entries {
                let (mut last, mut left) = (0.0, entry);
                for i in 0..dimensions {
                    let value = if kind == 1 {
                        let value = values[left % count];
                        left /= count;
                        value
                    } else {
                        values[entry * dimensions + i]
                    };
                    let value = value * step + lowest + last;
                    if summed {
                        last = value;
                    }
                    vectors.push(value);
                }
            }
        }
        Ok(Self { dimensions, fast, codes, vectors })
    }

    pub fn has_vectors(&self) -> bool {
        !self.vectors.is_empty()
    }

    pub fn number(&self, bits: &mut Bits) -> Option<u32> {
        let next = bits.peek();
        let (mut entry, mut length) = self.fast[next as usize & ((1 << FAST) - 1)];
        if length == 0 {
            let code = next.reverse_bits();
            let at = self.codes.partition_point(|c| c.0 <= code).checked_sub(1)?;
            (_, entry, length) = self.codes[at];
        }
        bits.take(length as u32)?;
        Some(entry)
    }

    pub fn vector(&self, bits: &mut Bits) -> Option<&[f32]> {
        let entry = self.number(bits)? as usize;
        self.vectors.get(entry * self.dimensions..(entry + 1) * self.dimensions)
    }
}

/// Varje kod tar den lediga plats som är längst till vänster i trädet.
fn assign(lengths: &[u8]) -> Result<Vec<(u32, u32, u8)>, &'static str> {
    const WRONG: &str = "Kodboken i Vorbis är inte ett helt träd";
    let mut codes: Vec<(u32, u32, u8)> = Vec::new();
    // Lediga delträd från vänster: var de börjar, och hur djupt.
    let mut free = vec![(0u32, 0u8)];
    for (entry, &length) in lengths.iter().enumerate().filter(|(_, l)| **l > 0) {
        let place = free.iter().position(|f| f.1 <= length).ok_or(WRONG)?;
        let (code, depth) = free.remove(place);
        free.splice(place..place, (depth + 1..=length).rev().map(|d| (code | 1 << (32 - d), d)));
        codes.push((code, entry as u32, length));
    }
    if codes.len() == 1 && codes[0].2 != 1 || codes.len() > 1 && !free.is_empty() {
        return Err(WRONG);
    }
    codes.sort_unstable();
    Ok(codes)
}

/// Största talet som upphöjt till `power` ryms i `value`.
fn root(value: usize, power: usize) -> usize {
    let fits = |r: usize| u32::try_from(power).ok().and_then(|p| r.checked_pow(p)).is_some_and(|v| v <= value);
    if power == 0 || value == 0 {
        return 0;
    }
    let mut r = (value as f64).powf(1.0 / power as f64) as usize + 1;
    while r > 1 && !fits(r) {
        r -= 1;
    }
    r
}

fn float(value: u32) -> f32 {
    let mantissa = (value & 0x1f_ffff) as f64;
    let sign = if value >> 31 == 1 { -1.0 } else { 1.0 };
    (sign * mantissa * 2f64.powi((value >> 21 & 0x3ff) as i32 - 788)) as f32
}
