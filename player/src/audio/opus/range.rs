//! Avkodaren för intervallkod (RFC 6716, avsnitt 4.1). Koden läses framifrån
//! och råa bitar bakifrån, och de får mötas.

pub struct Range<'a> {
    data: &'a [u8],
    /// Nästa byte framifrån, och antalet råa bitar som tagits bakifrån.
    at: usize,
    raw: usize,
    range: u32,
    value: u32,
    /// Biten som blev över från förra byten.
    rest: u32,
    bits: i32,
    /// Ett tal låg utanför det tillåtna, så ramen är skadad.
    pub broken: bool,
}

impl<'a> Range<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        let first = data.first().copied().unwrap_or(0) as u32;
        let mut range =
            Self { data, at: 1, raw: 0, range: 128, value: 127 - (first >> 1), rest: first & 1, bits: 9, broken: false };
        range.fill();
        range
    }

    fn fill(&mut self) {
        while self.range <= 1 << 23 {
            self.range <<= 8;
            let byte = self.data.get(self.at).copied().unwrap_or(0) as u32;
            self.at += 1;
            let next = self.rest << 7 | byte >> 1;
            self.rest = byte & 1;
            self.value = ((self.value << 8) + (255 - next)) & 0x7fff_ffff;
            self.bits += 8;
        }
    }

    /// Var i 0..total nästa symbol ligger. Sedan måste `update` köras.
    pub fn find(&self, total: u32) -> u32 {
        total - (self.value / (self.range / total) + 1).min(total)
    }

    pub fn update(&mut self, low: u32, high: u32, total: u32) {
        let unit = self.range / total;
        let above = unit * (total - high);
        self.value -= above;
        self.range = if low > 0 { unit * (high - low) } else { self.range - above };
        self.fill();
    }

    /// En symbol med angiven fördelning, som har summan `total`.
    pub fn symbol_of(&mut self, weights: &[u8], total: u32) -> usize {
        let at = self.find(total);
        let mut low = 0;
        for (symbol, &weight) in weights.iter().enumerate() {
            let high = low + weight as u32;
            if at < high {
                self.update(low, high, total);
                return symbol;
            }
            low = high;
        }
        self.broken = true;
        0
    }

    pub fn symbol(&mut self, weights: &[u8]) -> usize {
        self.symbol_of(weights, 256)
    }

    /// En etta som har sannolikheten 1 på 2^`power`.
    pub fn flag(&mut self, power: u32) -> bool {
        let unit = self.range >> power;
        let one = self.value < unit;
        if one {
            self.range = unit;
        } else {
            self.value -= unit;
            self.range -= unit;
        }
        self.fill();
        one
    }

    pub fn raw(&mut self, count: u32) -> u32 {
        let mut value = 0;
        for i in 0..count {
            let at = self.raw / 8 + 1;
            let byte = if at <= self.data.len() { self.data[self.data.len() - at] } else { 0 };
            value |= (byte as u32 >> (self.raw % 8) & 1) << i;
            self.raw += 1;
        }
        self.bits += count as i32;
        value
    }

    /// Ett tal under `total`, där alla är lika troliga.
    pub fn uniform(&mut self, total: u32) -> u32 {
        let width = 32 - (total - 1).leading_zeros();
        if width <= 8 {
            let value = self.find(total);
            self.update(value, value + 1, total);
            return value;
        }
        let parts = ((total - 1) >> (width - 8)) + 1;
        let high = self.find(parts);
        self.update(high, high + 1, parts);
        let value = high << (width - 8) | self.raw(width - 8);
        if value >= total {
            self.broken = true;
            return total - 1;
        }
        value
    }

    /// Hur många bitar som gått åt, avrundat uppåt.
    pub fn used(&self) -> i32 {
        self.bits - (32 - self.range.leading_zeros() as i32)
    }

    /// Samma sak i åttondels bitar.
    pub fn used_eighths(&self) -> i32 {
        let mut log = 32 - self.range.leading_zeros();
        let mut part = self.range >> (log - 16);
        for _ in 0..3 {
            part = part * part >> 15;
            log = 2 * log + (part >> 16);
            part >>= part >> 16;
        }
        self.bits * 8 - log as i32
    }

    /// Räkna resten av ramen som förbrukad.
    pub fn skip_all(&mut self) {
        self.bits += self.total() - self.used();
    }

    /// Ramens längd i bitar.
    pub fn total(&self) -> i32 {
        self.data.len() as i32 * 8
    }

    /// Lämna de sista `count` byten åt något annat.
    pub fn shorten(&mut self, count: usize) {
        self.data = &self.data[..self.data.len() - count];
    }

    pub fn state(&self) -> u32 {
        self.range
    }
}
