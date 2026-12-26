//! En delström: hur dess kanaler är kodade, och vägen tillbaka till de exakta talen.
//! Varje kanal gissas ur sina egna tidigare prov, och matriser skiljer kanalerna åt.
use super::super::bits::Bits;
use super::split::Unit;

pub const MOST_CHANNELS: usize = 8;
/// Prov i en ram vid den högsta takten.
const MOST_SAMPLES: usize = 160;
/// Så många tidigare prov räcker det längsta filtret till.
const TAPS: usize = 8;
const RECURSIVE_TAPS: usize = 4;
const MATRICES: usize = 8;
/// Kanalerna, och sist två med brus till matriserna.
pub type Planes = [[i32; MOST_SAMPLES]; MOST_CHANNELS + 2];

/// Vilka delar av beskrivningen som strömmen kan ändra.
mod may {
    pub const CHOOSE: u8 = 1;
    pub const OFFSET: u8 = 2;
    pub const RECURSIVE: u8 = 4;
    pub const FILTER: u8 = 8;
    pub const STEP: u8 = 16;
    pub const SHIFT: u8 = 32;
    pub const MATRIX: u8 = 64;
    pub const LENGTH: u8 = 128;
}

/// Resten av bitarna mot ett polynom av åttonde graden.
fn remainder(bits: &mut Bits, count: usize, start: u32, polynomial: u32) -> u32 {
    (0..count).fold(start, |left, _| {
        let next = left << 1 | bits.take(1);
        if next >> 8 != 0 { next ^ polynomial } else { next }
    })
}

/// Ett filter över tidigare prov, med det senaste provet först i `past`.
#[derive(Default, Clone, Copy)]
struct Filter {
    order: usize,
    shift: u32,
    weights: [i32; TAPS],
    past: [i32; TAPS],
}

impl Filter {
    fn read(&mut self, bits: &mut Bits, recursive: bool) -> Option<()> {
        self.order = bits.take(4) as usize;
        if self.order > if recursive { RECURSIVE_TAPS } else { TAPS } {
            return None;
        }
        if self.order == 0 {
            return Some(());
        }
        self.shift = bits.take(4);
        let (width, scale) = (bits.take(5), bits.take(3));
        if width == 0 || width + scale > 16 {
            return None;
        }
        self.weights = [0; TAPS];
        self.weights[..self.order].fill_with(|| bits.signed(width) << scale);
        if bits.flag() {
            // Bara det återkopplade filtret kan få sina tidigare prov av strömmen.
            let (width, scale) = (bits.take(4), bits.take(4));
            if !recursive {
                return None;
            }
            self.past[..self.order].fill_with(|| bits.signed(width) << scale);
        }
        Some(())
    }
}

#[derive(Default, Clone, Copy)]
struct Channel {
    filter: Filter,
    recursive: Filter,
    /// Läggs till varje tal.
    offset: i32,
    /// Vilken kod de höga bitarna har, noll är ingen, och hur många bitar som är låga.
    code: u32,
    low: u32,
}

impl Channel {
    fn read(&mut self, bits: &mut Bits, flags: u8) -> Option<()> {
        if flags & may::FILTER != 0 && bits.flag() {
            self.filter.read(bits, false)?;
        }
        if flags & may::RECURSIVE != 0 && bits.flag() {
            self.recursive.read(bits, true)?;
        }
        let (a, b) = (&self.filter, &self.recursive);
        if a.order + b.order > TAPS || a.order > 0 && b.order > 0 && a.shift != b.shift {
            return None;
        }
        if flags & may::OFFSET != 0 && bits.flag() {
            self.offset = bits.signed(15);
        }
        (self.code, self.low) = (bits.take(2), bits.take(5));
        (self.low <= 24).then_some(())
    }

    /// Läser talen. `step` låga bitar är noll i alla.
    fn values(&self, step: u32) -> Option<impl Fn(&mut Bits) -> Option<i32> + use<>> {
        let (code, low) = (self.code, self.low.checked_sub(step)?);
        // Koden räknas från sin mitt, och utan kod har de låga bitarna tecken.
        let middle = if code > 0 { (7 << low) + (1 << (low + 2) >> code) } else { 1 << low >> 1 };
        let offset = self.offset - middle;
        Some(move |bits: &mut Bits| {
            let high = if code > 0 { high(bits, code)? } else { 0 };
            Some(((high << low) + bits.take(low) as i32 + offset) << step)
        })
    }

    fn run(&mut self, samples: &mut [i32], step: u32) {
        let (a, b) = (&mut self.filter, &mut self.recursive);
        let shift = if a.order > 0 { a.shift } else { b.shift };
        for sample in samples {
            let sum = |f: &Filter| -> i64 {
                f.weights[..f.order].iter().zip(&f.past).map(|(&w, &p)| i64::from(w) * i64::from(p)).sum()
            };
            let guess = (sum(a) + sum(b) >> shift) as i32;
            *sample = guess.wrapping_add(*sample) & -1 << step;
            a.past.copy_within(..TAPS - 1, 1);
            b.past.copy_within(..RECURSIVE_TAPS - 1, 1);
            (a.past[0], b.past[0]) = (*sample, sample.wrapping_sub(guess));
        }
    }
}

/// De tre koderna är lika i kanterna: vilken sida om mitten, och sedan nollor som
/// räknar utåt. De skiljer sig i hur många värden som mitten har: fyra, två eller ett.
fn high(bits: &mut Bits, code: u32) -> Option<i32> {
    const BELOW: i32 = 7;
    let extra = 3 - code;
    if bits.flag() {
        return Some(BELOW + bits.take(extra) as i32);
    }
    let above = bits.flag();
    let zeros = bits.peek32().leading_zeros();
    if zeros as i32 >= BELOW {
        return None;
    }
    bits.skip(zeros as usize + 1);
    Some(if above { BELOW + (1 << extra) + zeros as i32 } else { BELOW - 1 - zeros as i32 })
}

/// Räknar om en kanal ur alla.
#[derive(Default, Clone, Copy)]
struct Matrix {
    to: usize,
    /// Med 14 bitar efter kommat, sist för de två med brus.
    weights: [i32; MOST_CHANNELS + 2],
    /// Den lägsta biten sänds för sig.
    exact: bool,
    /// Hur starkt brus som läggs till, i den andra sortens strömmar.
    noise: u32,
}

#[derive(Default)]
pub struct Stream {
    /// Avkodningen har börjat, och inget har gått sönder sedan dess.
    ready: bool,
    /// Kanalerna från `first` är kodade här, de andra i delströmmarna före.
    first: usize,
    count: usize,
    /// Brus bara som tillägg i matriserna, inte som egna kanaler.
    second: bool,
    noise_shift: u32,
    seed: u32,
    /// Varje block säger hur långt det är.
    measured: bool,
    /// Vilken kanal som ska ut på varje plats.
    order: [usize; MOST_CHANNELS],
    flags: u8,
    length: usize,
    matrices: [Matrix; MATRICES],
    used: usize,
    shifts: [u32; MOST_CHANNELS],
    steps: [u32; MOST_CHANNELS],
    all: [Channel; MOST_CHANNELS],
    /// Den lägsta biten till varje matris, för varje prov.
    lowest: Vec<[bool; MATRICES]>,
    /// Summan över det som har lämnats ut, om det är sedan strömmen började om.
    sum: Option<u32>,
    pub unequal: bool,
}

impl Stream {
    pub fn channels(&self) -> usize {
        self.count
    }

    /// Avkodar ramen, och ger hur många prov den hade.
    pub fn decode(&mut self, data: &[u8], checked: bool, unit: &Unit, planes: &mut Planes) -> Option<usize> {
        let most = unit.header.samples;
        let started = std::mem::take(&mut self.ready);
        let data = if checked { check(data)? } else { data };
        let mut bits = Bits::new(data);
        let (mut at, mut ready) = (0, started && !unit.begins);
        self.lowest.clear();
        loop {
            if bits.flag() {
                if bits.flag() {
                    self.restart(&mut bits, unit.header.truehd)?;
                    ready = true;
                }
                if ready {
                    self.describe(&mut bits, most)?;
                }
            }
            if !ready || at + self.length > most {
                return None;
            }
            self.block(&mut bits, planes, at)?;
            at += self.length;
            if bits.overrun() {
                return None;
            }
            if bits.flag() {
                break;
            }
        }
        bits.skip(bits.at.next_multiple_of(16) - bits.at);
        // Slutet på allt, och hur många prov som bara är utfyllnad.
        if bits.left() >= 32 && bits.take(16) == 0xd234 {
            let short = bits.take(16);
            if unit.header.truehd && short & 0x2000 != 0 {
                at = at.saturating_sub(short as usize & 0x1fff);
            }
        } else if at != most {
            return None;
        }
        self.ready = true;
        Some(at)
    }

    /// Allt om igen från början, så att det går att komma in mitt i strömmen.
    fn restart(&mut self, bits: &mut Bits, truehd: bool) -> Option<()> {
        let mut whole = bits.clone();
        let from = bits.at;
        // Ett märke, med vilken sorts brus sist.
        let mark = bits.take(14);
        self.second = mark & 1 != 0;
        if mark & !1 != 0x31ea || self.second && !truehd {
            return None;
        }
        bits.skip(16);
        let (first, last, mixed) = (bits.take(4) as usize, bits.take(4) as usize, bits.take(4) as usize);
        if first > last || last != mixed || last >= MOST_CHANNELS {
            return None;
        }
        (self.first, self.count) = (first, last + 1);
        (self.noise_shift, self.seed) = (bits.take(4), bits.take(23));
        bits.skip(19);
        self.measured = bits.flag();
        let sum = bits.take(8);
        if let Some(ours) = self.sum.replace(0) {
            self.unequal = ours.to_be_bytes().iter().fold(0, |a, b| a ^ b) != sum as u8;
        }
        bits.skip(16);
        let mut seen = 0u32;
        for channel in 0..self.count {
            let place = bits.take(6) as usize;
            *self.order[..self.count].get_mut(place)? = channel;
            seen |= 1 << place;
        }
        let length = bits.at - from;
        if seen.count_ones() as usize != self.count || remainder(&mut whole, length, 0, 0x11d) != bits.take(8) {
            return None;
        }
        (self.flags, self.length, self.used) = (0xff, 8, 0);
        (self.shifts, self.steps) = Default::default();
        for channel in &mut self.all {
            (channel.filter.order, channel.recursive.order) = (0, 0);
            (channel.offset, channel.code, channel.low) = (0, 0, 24);
        }
        Some(())
    }

    fn describe(&mut self, bits: &mut Bits, most: usize) -> Option<()> {
        if self.flags & may::CHOOSE != 0 && bits.flag() {
            self.flags = bits.take(8) as u8;
        }
        let flags = self.flags;
        let changes = |bits: &mut Bits, what| flags & what != 0 && bits.flag();
        if changes(bits, may::LENGTH) {
            self.length = bits.take(9) as usize;
            if !(8..=most).contains(&self.length) {
                return None;
            }
        }
        if changes(bits, may::MATRIX) {
            self.used = bits.take(4) as usize;
            for n in 0..self.used {
                *self.matrices.get_mut(n)? = self.matrix(bits)?;
            }
        }
        if changes(bits, may::SHIFT) {
            for shift in &mut self.shifts[..self.count] {
                // Under noll är inte definierat.
                *shift = bits.signed(4).try_into().ok()?;
            }
        }
        if changes(bits, may::STEP) {
            self.steps[..self.count].fill_with(|| bits.take(4));
        }
        for channel in &mut self.all[self.first..self.count] {
            if bits.flag() {
                channel.read(bits, flags)?;
            }
        }
        Some(())
    }

    fn matrix(&self, bits: &mut Bits) -> Option<Matrix> {
        let (to, fraction, exact) = (bits.take(4) as usize, bits.take(4), bits.flag());
        if to >= self.count || fraction > 14 {
            return None;
        }
        let mut matrix = Matrix { to, exact, ..Matrix::default() };
        for n in (0..self.count).chain([MOST_CHANNELS, MOST_CHANNELS + 1].into_iter().filter(|_| !self.second)) {
            if bits.flag() {
                matrix.weights[n] = bits.signed(fraction + 2) << (14 - fraction);
            }
        }
        if self.second {
            matrix.noise = bits.take(4);
        }
        Some(matrix)
    }

    fn block(&mut self, bits: &mut Bits, planes: &mut Planes, at: usize) -> Option<()> {
        let end = if self.measured { Some(bits.at + bits.take(16) as usize) } else { None };
        let range = at..at + self.length;
        self.lowest.resize(range.end, [false; MATRICES]);
        let coded = self.first..self.count;
        let mut readers = [const { None }; MOST_CHANNELS];
        for n in coded.clone() {
            readers[n] = Some(self.all[n].values(self.steps[n])?);
        }
        let readers = &readers[coded.clone()];
        for n in range.clone() {
            for (lowest, matrix) in self.lowest[n].iter_mut().zip(&self.matrices[..self.used]) {
                *lowest = matrix.exact && bits.flag();
            }
            for (plane, reader) in planes[coded.clone()].iter_mut().zip(readers) {
                plane[n] = reader.as_ref()?(bits)?;
            }
        }
        for n in coded {
            self.all[n].run(&mut planes[n][range.clone()], self.steps[n]);
        }
        match end {
            Some(end) if end != bits.at => return None,
            Some(_) => bits.skip(8),
            None => {}
        }
        Some(())
    }

    /// Kör matriserna över hela ramen.
    pub fn mix(&mut self, planes: &mut Planes, count: usize) {
        if !self.second {
            // Ett skiftregister med 23 bitar, sexton steg i taget.
            for n in 0..count {
                let high = self.seed >> 7 & 0xffff;
                planes[MOST_CHANNELS][n] = i32::from((self.seed >> 15) as i8) << self.noise_shift;
                planes[MOST_CHANNELS + 1][n] = i32::from(high as i8) << self.noise_shift;
                self.seed = (self.seed << 16 ^ high ^ high << 5) & 0x7f_ffff;
            }
        }
        for (m, matrix) in self.matrices[..self.used].iter().enumerate() {
            // Bruset i `matrix.noise` kommer ur en tabell som vi inte har. Utan det
            // skiljer det som mest på de lägsta bitarna, och `unequal` räknar det.
            let mut sums = [0i64; MOST_SAMPLES];
            for (plane, &weight) in planes.iter().zip(&matrix.weights).filter(|(_, w)| **w != 0) {
                sums.iter_mut().zip(plane).for_each(|(s, &v)| *s += i64::from(v) * i64::from(weight));
            }
            let mask = -1 << self.steps[matrix.to];
            for ((out, sum), lowest) in planes[matrix.to][..count].iter_mut().zip(sums).zip(&self.lowest) {
                *out = ((sum >> 14) as i32 & mask).wrapping_add(lowest[m].into());
            }
        }
    }

    pub fn fits(&self, planes: &Planes, count: usize) -> bool {
        const MOST: i32 = 1 << 23;
        planes[..self.count].iter().zip(self.shifts).all(|(p, shift)| p[..count].iter().all(|v| (-MOST >> shift..MOST >> shift).contains(v)))
    }

    /// Kanalerna blandade om varandra, på sina platser.
    pub fn output(&mut self, planes: &Planes, out: &mut [i32]) {
        let mut sum = 0;
        for (place, &channel) in self.order[..self.count].iter().enumerate() {
            let samples = out.iter_mut().skip(place).step_by(self.count);
            for (to, &value) in samples.zip(&planes[channel]) {
                *to = value << self.shifts[channel] << 8 >> 8;
                sum ^= (*to as u32 & 0xff_ffff) << channel;
            }
        }
        if let Some(whole) = &mut self.sum {
            *whole ^= sum;
        }
    }

    /// Ljudet före det här hänger inte ihop med det som kommer.
    pub fn forget(&mut self) {
        (self.ready, self.sum) = (false, None);
    }
}

/// De två sista byten är summor över resten.
fn check(data: &[u8]) -> Option<&[u8]> {
    let (body, &[parity, crc]) = data.split_last_chunk::<2>()?;
    let whole = body.iter().fold(parity, |p, b| p ^ b) == 0xa9;
    (whole && remainder(&mut Bits::new(body), 8 * body.len(), 0xa2, 0x163) == crc.into()).then_some(body)
}
