//! Reads a frame into frequency coefficients: chapters 4 and 6 for AC-3 and
//! annex E for E-AC-3, which share almost everything except the order of the fields.
use super::alloc::{Delta, Params, Request, levels};
use super::bits::Bits;
use super::header::{Header, Info, Kind};
use super::spectrum::Extension;
use super::tables::{FRAME_STRATEGY, REMAP};
use super::vectors::VECTORS;
use super::{Error, Noise};

/// The bass and coupling channels come after the five ordinary ones.
const LFE: usize = 5;
const CPL: usize = 6;

/// The first bin in each subband for enhanced coupling (E.2.9).
const FINE_BANDS: [usize; 23] =
    [13, 19, 25, 31, 37, 49, 61, 73, 85, 97, 109, 121, 133, 145, 157, 169, 181, 193, 205, 217, 229, 241, 253];

/// The bits in `structure` say which subbands belong together with the one before.
pub const DEFAULT_COUPLING: u32 = 1 << 8 | 1 << 10 | 1 << 11 | 0x1f << 13;
const DEFAULT_FINE: u32 = 1 << 9 | 1 << 11 | 1 << 13 | 7 << 15 | 7 << 19;

pub struct Audio {
    pub info: Info,
    /// Gain per block, for channel 1 and 2 when they are separate programs.
    pub gains: Vec<[f32; 2]>,
    pub short: Vec<bool>,
    coefficients: Vec<f32>,
    /// Where each block starts, for tests that rewrite the stream.
    #[cfg(test)]
    pub marks: Marks,
}

#[cfg(test)]
#[derive(Default, Clone)]
pub struct Marks {
    pub dither_syntax: usize,
    pub dither: Vec<usize>,
    pub ends: Vec<usize>,
    pub features: std::collections::BTreeSet<&'static str>,
}

impl Audio {
    pub fn channels(&self) -> usize {
        self.info.speakers.len()
    }

    pub fn block(&self, block: usize, channel: usize) -> (&[f32], bool) {
        let at = block * self.channels() + channel;
        (&self.coefficients[at * 256..][..256], self.short[at])
    }
}

struct Channel {
    start: usize,
    end: usize,
    exponents: [u8; 256],
    bap: [u8; 256],
    values: [f32; 256],
    /// Has received exponents in this frame.
    ready: bool,
    /// The bit allocation must be recomputed.
    stale: bool,
    fine_snr: u32,
    fast_gain: u32,
    delta: Delta,
    /// AHT is on, and the values of the whole frame once they are read.
    hybrid: bool,
    hybrid_values: Option<Box<[[f32; 6]; 256]>>,
}

struct Coupling {
    on: bool,
    fine: bool,
    members: [bool; 5],
    phase_on: bool,
    begin: usize,
    structure: u32,
    fine_structure: u32,
    bands: Vec<(usize, usize)>,
    gains: [[f32; 22]; 5],
    phases: [bool; 22],
    /// The next block with coupling must have new gains.
    first: [bool; 5],
    leak: Option<(i32, i32)>,
}

/// What E-AC-3 sends once per frame. For AC-3 it is filled in per block.
struct Plan {
    enhanced: bool,
    snr_mode: u32,
    block_switch: bool,
    dither: bool,
    model: bool,
    fast_gain: bool,
    delta: bool,
    skip: bool,
    convert: bool,
    coupling: [Option<bool>; 6],
    strategy: [[u8; 7]; 6],
}

/// Three or two small values are packed into one number, shared between the channels.
#[derive(Default)]
struct Groups {
    waiting: [([f32; 3], usize); 3],
}

impl Groups {
    fn next(&mut self, bits: &mut Bits, kind: usize, steps: u32, size: usize, each: usize) -> Result<f32, Error> {
        let (values, left) = &mut self.waiting[kind];
        if *left == 0 {
            let at = bits.at;
            let mut code = bits.take(size);
            if code >= steps.pow(each as u32) {
                code = bad_code(at)?;
            }
            // Read from the back: the last in the list is the first in the number.
            for value in values.iter_mut().take(each) {
                *value = level(code % steps, steps);
                code /= steps;
            }
            *left = each;
        }
        *left -= 1;
        Ok(values[*left])
    }
}

/// A number that no encoder may write. The tests' generator collects them and corrects.
fn bad_code(at: usize) -> Result<u32, Error> {
    #[cfg(test)]
    if super::tests::BAD.with_borrow_mut(|bad| bad.as_mut().map(|b| b.push(at)).is_some()) {
        return Ok(0);
    }
    Err(Error::Code(at))
}

fn level(code: u32, steps: u32) -> f32 {
    (2.0 * code as f32 - (steps - 1) as f32) / steps as f32
}

fn scale(exponent: u8) -> f32 {
    f32::from_bits((127 - u32::from(exponent)) << 23)
}

struct Reader<'a, 'n> {
    bits: Bits<'a>,
    info: Info,
    rate: usize,
    blocks: usize,
    block: usize,
    plan: Plan,
    noise: &'n mut Noise,
    channels: Vec<Channel>,
    coupling: Coupling,
    extension: Extension,
    short: [bool; 5],
    dither: [bool; 5],
    gains: [f32; 2],
    params: Option<Params>,
    coarse_snr: Option<u32>,
    rematrix: Option<[bool; 4]>,
    #[cfg(test)]
    marks: Marks,
}

/// Where the block ends in a started frame.
#[cfg(test)]
pub fn probe(h: &Header, data: &[u8], block: usize) -> Result<usize, Error> {
    let mut noise = Noise { state: 1, on: false };
    let mut reader = Reader::new(h, data, &mut noise)?;
    for b in 0..=block {
        reader.block = b;
        reader.read_block()?;
    }
    Ok(reader.bits.at)
}

pub fn decode(h: &Header, data: &[u8], noise: &mut Noise) -> Result<Audio, Error> {
    if let Some(what) = h.unsupported {
        return Err(Error::Unsupported(what));
    }
    let mut reader = Reader::new(h, data, noise)?;
    let channels = reader.info.speakers.len();
    let mut gains = Vec::with_capacity(h.blocks);
    let mut short = Vec::with_capacity(h.blocks * channels);
    let mut coefficients = Vec::with_capacity(h.blocks * channels * 256);
    for block in 0..h.blocks {
        reader.block = block;
        reader.read_block()?;
        gains.push(reader.gains);
        for c in reader.coded() {
            short.push(c != LFE && reader.short[c]);
            coefficients.extend_from_slice(&reader.channels[c].values);
        }
    }
    Ok(Audio {
        info: reader.info,
        gains,
        short,
        coefficients,
        #[cfg(test)]
        marks: reader.marks,
    })
}

impl<'a, 'n> Reader<'a, 'n> {
    fn new(h: &Header, data: &'a [u8], noise: &'n mut Noise) -> Result<Self, Error> {
        let enhanced = h.kind != Kind::Ac3;
        let mut bits = Bits::new(data, if enhanced { 16 } else { 40 });
        let info = Info::read(&mut bits, h)?;
        let channel = |i: usize| Channel {
            start: 0,
            end: if i == LFE { 7 } else { 0 },
            exponents: [0; 256],
            bap: [0; 256],
            values: [0.0; 256],
            ready: false,
            stale: true,
            fine_snr: 0,
            fast_gain: 4,
            delta: Delta::default(),
            hybrid: false,
            hybrid_values: None,
        };
        let mut reader = Self {
            bits,
            rate: h.rate_code,
            blocks: h.blocks,
            block: 0,
            plan: Plan {
                enhanced,
                snr_mode: 2,
                block_switch: true,
                dither: true,
                model: true,
                fast_gain: false,
                delta: true,
                skip: true,
                convert: h.kind == Kind::Independent && !info.from_ac3,
                coupling: [None; 6],
                strategy: [[0; 7]; 6],
            },
            info,
            noise,
            channels: (0..7).map(channel).collect(),
            coupling: Coupling {
                on: false,
                fine: false,
                members: [false; 5],
                phase_on: false,
                begin: 0,
                structure: DEFAULT_COUPLING,
                fine_structure: DEFAULT_FINE,
                bands: Vec::new(),
                gains: [[0.0; 22]; 5],
                phases: [false; 22],
                first: [true; 5],
                leak: None,
            },
            extension: Extension::new(),
            short: [false; 5],
            dither: [false; 5],
            gains: [1.0; 2],
            params: None,
            coarse_snr: None,
            rematrix: None,
            #[cfg(test)]
            marks: Marks::default(),
        };
        if enhanced {
            reader.read_plan(data.len())?;
        }
        Ok(reader)
    }

    /// The channels that become audio, in the order of the stream.
    fn coded(&self) -> impl Iterator<Item = usize> + use<> {
        (0..self.info.full).chain(self.info.lfe.then_some(LFE))
    }

    /// The coupling channel first when it is on: the order the fields usually have.
    fn active(&self) -> impl Iterator<Item = usize> + use<> {
        self.coupling.on.then_some(CPL).into_iter().chain(self.coded())
    }

    #[cfg(test)]
    fn mark(&mut self, feature: &'static str) {
        self.marks.features.insert(feature);
    }

    #[cfg(not(test))]
    fn mark(&mut self, _: &'static str) {}

    /// audfrm (E.1.2.3).
    fn read_plan(&mut self, size: usize) -> Result<(), Error> {
        let (full, blocks) = (self.info.full, self.blocks);
        let (per_block, hybrid) = if blocks == 6 { (self.bits.flag(), self.bits.flag()) } else { (true, false) };
        self.plan.snr_mode = self.bits.take(2);
        if self.plan.snr_mode == 3 {
            return Err(Error::Unsupported("E-AC-3 with a reserved SNR strategy"));
        }
        let transient = self.bits.flag();
        self.plan.block_switch = self.bits.flag();
        #[cfg(test)]
        {
            self.marks.dither_syntax = self.bits.at;
        }
        self.plan.dither = self.bits.flag();
        self.plan.model = self.bits.flag();
        self.plan.fast_gain = self.bits.flag();
        self.plan.delta = self.bits.flag();
        self.plan.skip = self.bits.flag();
        let attenuation = self.bits.flag();

        let mut on = [false; 6];
        if self.info.mode > 1 {
            for block in 0..blocks {
                if block == 0 || self.bits.flag() {
                    on[block] = self.bits.flag();
                    self.plan.coupling[block] = Some(on[block]);
                } else {
                    on[block] = on[block - 1];
                }
            }
        }
        let coupled = on[..blocks].iter().filter(|&&o| o).count();
        if per_block {
            for block in 0..blocks {
                if on[block] {
                    self.plan.strategy[block][CPL] = self.bits.take(2) as u8;
                }
                for ch in 0..full {
                    self.plan.strategy[block][ch] = self.bits.take(2) as u8;
                }
            }
        } else {
            self.mark("exponent strategy per frame");
            for c in (coupled > 0).then_some(CPL).into_iter().chain(0..full) {
                let row = FRAME_STRATEGY[self.bits.take(5) as usize];
                for (strategy, code) in self.plan.strategy.iter_mut().zip(row) {
                    strategy[c] = code;
                }
            }
        }
        if self.info.lfe {
            for block in 0..blocks {
                self.plan.strategy[block][LFE] = self.bits.take(1) as u8;
            }
        }
        if self.plan.convert && (blocks == 6 || self.bits.flag()) {
            self.bits.skip(5 * full);
        }
        if hybrid {
            // Only when the exponents apply to the whole frame.
            let once = |c: usize, plan: &Plan| {
                (0..6).filter(|&b| plan.strategy[b][c] != 0 || c == CPL && plan.coupling[b].is_some()).count() == 1
            };
            if coupled == 6 && once(CPL, &self.plan) {
                self.channels[CPL].hybrid = self.bits.flag();
            }
            for c in self.coded() {
                if once(c, &self.plan) {
                    self.channels[c].hybrid = self.bits.flag();
                }
            }
        }
        if self.plan.snr_mode == 0 {
            self.coarse_snr = Some(self.bits.take(6));
            let fine = self.bits.take(4);
            self.channels.iter_mut().for_each(|c| c.fine_snr = fine);
        }
        if transient {
            // Only an improvement of the audio just before an attack. We skip it.
            for _ in 0..full {
                if self.bits.flag() {
                    self.mark("attenuated pre-noise (not used)");
                    self.bits.skip(18);
                }
            }
        }
        if attenuation {
            for ch in 0..full {
                if self.bits.flag() {
                    self.extension.attenuation[ch] = Some(self.bits.take(5));
                }
            }
        }
        if blocks > 1 && self.bits.flag() {
            let words = (size / 2).next_power_of_two().trailing_zeros() as usize;
            self.bits.skip((blocks - 1) * (4 + words));
        }
        self.bits.check()
    }

    fn read_block(&mut self) -> Result<(), Error> {
        let full = self.info.full;
        for ch in 0..full {
            self.short[ch] = self.plan.block_switch && self.bits.flag();
            if self.short[ch] {
                self.mark("short blocks");
            }
        }
        #[cfg(test)]
        self.marks.dither.push(self.bits.at);
        for ch in 0..full {
            self.dither[ch] = !self.plan.dither || self.bits.flag();
        }
        for program in 0..if self.info.mode == 0 { 2 } else { 1 } {
            if self.bits.flag() {
                // Three bits of signed steps of 6 dB, five bits in between (6.7.2.2).
                let step = self.bits.signed(3);
                let part = self.bits.take(5);
                self.gains[program] = 2f32.powi(step + 1) * (32 + part) as f32 / 64.0;
            }
        }
        if self.plan.enhanced {
            self.read_extension()?;
        }
        self.read_coupling()?;
        if self.coupling.on {
            self.read_coupling_gains()?;
        }
        self.read_rematrix()?;
        self.read_exponents()?;
        self.read_allocation()?;
        if self.plan.skip && self.bits.flag() {
            let bytes = self.bits.take(9) as usize;
            self.bits.skip(8 * bytes);
        }
        self.bits.check()?;
        self.allocate();
        self.read_values()?;
        self.bits.check()?;
        #[cfg(test)]
        self.marks.ends.push(self.bits.at);
        self.decouple();
        self.unmix();
        if self.extension.on {
            for ch in 0..full {
                if self.extension.members[ch] {
                    self.extension.synthesize(ch, &mut self.channels[ch].values, self.noise);
                }
            }
        }
        Ok(())
    }

    fn read_extension(&mut self) -> Result<(), Error> {
        let full = self.info.full;
        if self.block == 0 || self.bits.flag() {
            let on = self.bits.flag();
            self.extension.on = on;
            if on {
                self.mark("spectral extension");
                for ch in 0..full {
                    self.extension.members[ch] = self.info.mode == 1 || self.bits.flag();
                }
                self.extension.read_range(&mut self.bits)?;
            } else {
                self.extension.members = [false; 5];
                self.extension.first = [true; 5];
            }
        }
        if self.extension.on {
            for ch in 0..full {
                if !self.extension.members[ch] {
                    self.extension.first[ch] = true;
                } else if std::mem::take(&mut self.extension.first[ch]) || self.bits.flag() {
                    self.extension.read_gains(ch, &mut self.bits);
                }
            }
        }
        Ok(())
    }

    fn read_coupling(&mut self) -> Result<(), Error> {
        let (full, enhanced) = (self.info.full, self.plan.enhanced);
        let news = if enhanced {
            self.plan.coupling[self.block]
        } else {
            self.bits.flag().then(|| self.bits.flag())
        };
        let Some(on) = news else {
            return if enhanced || self.block > 0 { Ok(()) } else { Err(Error::Damaged("the coupling is missing")) };
        };
        let was_fine = std::mem::replace(&mut self.coupling.fine, on && enhanced && self.bits.flag());
        self.coupling.on = on;
        if !on {
            self.coupling.members = [false; 5];
            self.coupling.first = [true; 5];
            self.coupling.leak = None;
            self.channels[CPL].ready = false;
            return Ok(());
        }
        self.mark("coupling");
        if self.info.mode < 2 {
            return Err(Error::Damaged("coupling without two channels"));
        }
        for ch in 0..full {
            self.coupling.members[ch] = enhanced && self.info.mode == 2 || self.bits.flag();
        }
        if self.coupling.fine != was_fine {
            // The gains mean different things and must not be inherited.
            self.coupling.gains = [[0.0; 22]; 5];
            self.coupling.phase_on = false;
        }
        let extended = self.extension.on.then_some(self.extension.code as usize);
        let (first, last, structure) = if self.coupling.fine {
            self.mark("enhanced coupling");
            let begin = match self.bits.take(4) as usize {
                b @ 0..3 => b * 2,
                b @ 3..13 => b + 2,
                b => b * 2 - 10,
            };
            let end = match extended {
                None => self.bits.take(4) as usize + 7,
                Some(code @ 0..6) => code + 5,
                Some(code) => code * 2,
            };
            if begin >= end {
                return Err(Error::Damaged("the coupling has no bands"));
            }
            self.coupling.begin = begin;
            if self.bits.flag() {
                let from = (begin + 1).max(9);
                self.coupling.fine_structure = read_structure(&mut self.bits, from, end, 0);
            }
            (begin, end, self.coupling.fine_structure)
        } else {
            self.coupling.phase_on = self.info.mode == 2 && self.bits.flag();
            let begin = self.bits.take(4) as usize;
            let end = match extended {
                None => self.bits.take(4) as usize + 3,
                Some(code @ 0..6) => code + 1,
                Some(code) => code * 2 - 4,
            };
            if begin >= end {
                return Err(Error::Damaged("the coupling has no bands"));
            }
            self.coupling.begin = begin;
            if !enhanced || self.bits.flag() {
                let old = self.coupling.structure;
                self.coupling.structure = read_structure(&mut self.bits, begin + 1, end, old);
            }
            (begin, end, self.coupling.structure)
        };
        let fine = self.coupling.fine;
        let edge = |sub: usize| if fine { FINE_BANDS[sub] } else { 37 + 12 * sub };
        self.coupling.bands = super::spectrum::bands(first, last, structure, edge);
        let channel = &mut self.channels[CPL];
        if (channel.start, channel.end) != (edge(first), edge(last)) {
            (channel.start, channel.end) = (edge(first), edge(last));
            channel.ready = false;
        }
        Ok(())
    }

    fn read_coupling_gains(&mut self) -> Result<(), Error> {
        let bands = self.coupling.bands.len();
        let mut news = false;
        let mut leader = None;
        if self.coupling.fine {
            self.bits.skip(1);
        }
        for ch in 0..self.info.full {
            if !self.coupling.members[ch] {
                self.coupling.first[ch] = true;
                continue;
            }
            let first = std::mem::take(&mut self.coupling.first[ch]);
            // In AC-3 the bit is sent even when it has to be one.
            let new = first && self.plan.enhanced || self.bits.flag();
            if first && !new {
                return Err(Error::Damaged("the coupling's dimensions are missing"));
            }
            news |= new;
            if self.coupling.fine {
                let follower = *leader.get_or_insert(ch) != ch;
                let reserved = follower && (first || self.bits.flag());
                if new {
                    for band in 0..bands {
                        // Steps of 1.5 dB; 31 is silent (E.2.10).
                        let code = self.bits.take(5) as usize;
                        self.coupling.gains[ch][band] = match code {
                            0 => 1.0,
                            31 => 0.0,
                            _ => {
                                [0x1b, 0x17, 0x13, 0x10][(code - 1) % 4] as f32 / 32.0 * scale(((code - 1) / 4) as u8)
                            }
                        };
                    }
                }
                if reserved {
                    self.bits.skip(9 * (bands - 1));
                }
                if follower {
                    self.bits.skip(1);
                }
            } else if new {
                let master = 3 * self.bits.take(2) as i32;
                for band in 0..bands {
                    let exponent = self.bits.take(4) as i32;
                    let mantissa = self.bits.take(4) as f32;
                    let value = if exponent == 15 { mantissa / 16.0 } else { (mantissa + 16.0) / 32.0 };
                    self.coupling.gains[ch][band] = 8.0 * value * 2f32.powi(-exponent - master);
                }
            }
        }
        if !self.coupling.fine && self.coupling.phase_on && news {
            self.mark("phase bits");
            for band in 0..bands {
                self.coupling.phases[band] = self.bits.flag();
            }
        }
        Ok(())
    }

    fn read_rematrix(&mut self) -> Result<(), Error> {
        if self.info.mode != 2 {
            return Ok(());
        }
        if self.plan.enhanced && self.block == 0 || self.bits.flag() {
            let begin = self.coupling.begin;
            let bands = if self.coupling.on && self.coupling.fine {
                // Subbands, not codes: 0, 2 and 4 are the codes 0, 1 and 2.
                match begin {
                    0 => 0,
                    2 => 1,
                    4 => 2,
                    5 | 6 => 3,
                    _ => 4,
                }
            } else if self.coupling.on {
                match begin {
                    0 => 2,
                    1 | 2 => 3,
                    _ => 4,
                }
            } else if self.extension.on && self.extension.code < 2 {
                3
            } else {
                4
            };
            let mut flags = [false; 4];
            for flag in &mut flags[..bands] {
                *flag = self.bits.flag();
            }
            if flags.contains(&true) {
                self.mark("sum and difference");
            }
            self.rematrix = Some(flags);
        }
        if self.rematrix.is_none() { Err(Error::Damaged("the rematrixing is missing")) } else { Ok(()) }
    }

    fn read_exponents(&mut self) -> Result<(), Error> {
        if !self.plan.enhanced {
            for c in self.active() {
                self.plan.strategy[self.block][c] = self.bits.take(if c == LFE { 1 } else { 2 }) as u8;
            }
        }
        let strategy = self.plan.strategy[self.block];
        for ch in 0..self.info.full {
            if strategy[ch] == 0 {
                continue;
            }
            self.channels[ch].end = if self.coupling.members[ch] {
                self.channels[CPL].start
            } else if self.extension.members[ch] {
                self.extension.begin
            } else {
                let code = self.bits.take(6) as usize;
                if code > 60 {
                    return Err(Error::Damaged("too wide bandwidth"));
                }
                (code + 12) * 3 + 37
            };
        }
        for c in self.active() {
            let channel = &mut self.channels[c];
            if strategy[c] == 0 {
                if !channel.ready {
                    return Err(Error::Damaged("exponents are missing"));
                }
                continue;
            }
            let repeat = 1 << (strategy[c] - 1);
            let absolute = self.bits.take(4) as i32;
            let (mut value, mut at) = if c == CPL {
                (absolute * 2, channel.start)
            } else {
                channel.exponents[0] = absolute as u8;
                (absolute, 1)
            };
            let count = channel.end - at;
            // The coupling's count always divides evenly; those of the others are rounded up.
            for _ in 0..if repeat == 1 { count / 3 } else { count.div_ceil(3 * repeat) } {
                let code = self.bits.take(7) as i32;
                if code >= 125 {
                    return Err(Error::Damaged("impossible exponent"));
                }
                for change in [code / 25, code / 5 % 5, code % 5] {
                    value += change - 2;
                    if !(0..=24).contains(&value) {
                        return Err(Error::Damaged("exponent out of range"));
                    }
                    channel.exponents[at..at + repeat].fill(value as u8);
                    at += repeat;
                }
            }
            channel.ready = true;
            channel.stale = true;
            if c < LFE {
                self.bits.skip(2);
            }
        }
        Ok(())
    }

    fn read_allocation(&mut self) -> Result<(), Error> {
        let mut changed = false;
        if !self.plan.model {
            changed = self.params.is_none();
            self.params = Some(Params::new([2, 1, 1, 2, 7]));
        } else if self.bits.flag() {
            self.params = Some(Params::new([2, 2, 2, 2, 3].map(|n| self.bits.take(n))));
            changed = true;
        }
        let enhanced = self.plan.enhanced;
        if self.plan.snr_mode != 0 && (enhanced && self.block == 0 || self.bits.flag()) {
            self.coarse_snr = Some(self.bits.take(6));
            changed = true;
            let shared = (self.plan.snr_mode == 1).then(|| self.bits.take(4));
            for c in self.active() {
                self.channels[c].fine_snr = shared.unwrap_or_else(|| self.bits.take(4));
                if !enhanced {
                    self.channels[c].fast_gain = self.bits.take(3);
                }
            }
            // The coupling can be turned on later and then inherits the shared value.
            if let Some(fine) = shared {
                self.channels[CPL].fine_snr = fine;
            }
        }
        if enhanced {
            let news = self.plan.fast_gain && self.bits.flag();
            for c in self.active() {
                let gain = if news { self.bits.take(3) } else { 4 };
                changed |= std::mem::replace(&mut self.channels[c].fast_gain, gain) != gain;
            }
            if self.plan.convert && self.bits.flag() {
                self.bits.skip(10);
            }
        }
        if self.params.is_none() || self.coarse_snr.is_none() {
            return Err(Error::Damaged("the bit allocation is missing"));
        }
        if self.coupling.on {
            let first = self.coupling.leak.is_none();
            if first && enhanced || self.bits.flag() {
                let mut leak = || (self.bits.take(3) as i32) * 256 + 768;
                self.coupling.leak = Some((leak(), leak()));
                self.channels[CPL].stale = true;
            } else if first {
                return Err(Error::Damaged("the coupling's leak is missing"));
            }
        }
        if self.plan.delta && self.bits.flag() {
            self.read_delta()?;
            changed = true;
        }
        if changed {
            self.channels.iter_mut().for_each(|c| c.stale = true);
        }
        Ok(())
    }

    fn read_delta(&mut self) -> Result<(), Error> {
        let mut news = [0; 7];
        let list: Vec<usize> = self.active().filter(|&c| c != LFE).collect();
        for &c in &list {
            news[c] = self.bits.take(2);
        }
        for &c in &list {
            match news[c] {
                0 => {}
                1 => {
                    self.mark("changed bit allocation");
                    let mut delta = Delta { count: self.bits.take(3) as usize + 1, ..Default::default() };
                    let mut band = 0;
                    for segment in &mut delta.segments[..delta.count] {
                        band += self.bits.take(5) as usize;
                        let length = self.bits.take(4) as usize;
                        let code = self.bits.take(3) as i32;
                        *segment = (band, length, (if code >= 4 { code - 3 } else { code - 4 }) * 128);
                        band += length;
                    }
                    // The standard and liba52 count the coupling's bands from zero, FFmpeg
                    // from the coupling's first. If the change does not reach there it is the latter.
                    let first = super::alloc::band_of(self.channels[c].start);
                    if c == CPL && band <= first && band + first <= 50 {
                        delta.segments[..delta.count].iter_mut().for_each(|s| s.0 += first);
                        band += first;
                    }
                    if band > 50 {
                        return Err(Error::Damaged("change outside the bands"));
                    }
                    self.channels[c].delta = delta;
                }
                2 => self.channels[c].delta = Delta::default(),
                _ => return Err(Error::Damaged("reserved bit allocation")),
            }
        }
        Ok(())
    }

    fn allocate(&mut self) {
        let (Some(params), Some(coarse)) = (self.params, self.coarse_snr) else { return };
        // Everything at zero means that no values at all are sent (6.2.2.1).
        let nothing = coarse == 0 && self.active().all(|c| self.channels[c].fine_snr == 0);
        for c in self.active() {
            let channel = &mut self.channels[c];
            if !std::mem::take(&mut channel.stale) || channel.hybrid_values.is_some() {
                continue;
            }
            if nothing {
                channel.bap = [0; 256];
                continue;
            }
            let request = Request {
                exponents: &channel.exponents,
                start: channel.start,
                end: channel.end,
                rate: self.rate,
                params,
                fast_gain: 128 * (channel.fast_gain as i32 + 1),
                leak: if c == CPL { self.coupling.leak } else { None },
                delta: &channel.delta,
            };
            let snr_offset = ((coarse as i32 - 15) * 16 + channel.fine_snr as i32) * 4;
            levels(&request).spend(snr_offset, channel.hybrid, &mut channel.bap);
        }
    }

    fn read_values(&mut self) -> Result<(), Error> {
        let mut groups = Groups::default();
        let mut coupled = !self.coupling.on;
        for c in self.coded() {
            self.read_channel(c, &mut groups)?;
            if !coupled && c < LFE && self.coupling.members[c] {
                coupled = true;
                self.read_channel(CPL, &mut groups)?;
            }
        }
        Ok(())
    }

    fn read_channel(&mut self, c: usize, groups: &mut Groups) -> Result<(), Error> {
        let bits = &mut self.bits;
        let channel = &mut self.channels[c];
        channel.values = [0.0; 256];
        let bins = channel.start..channel.end;
        // Noise instead of what is not sent. The coupling gets its noise per channel.
        let dither = c < LFE && self.dither[c];
        if channel.hybrid {
            if channel.hybrid_values.is_none() {
                channel.hybrid_values = Some(read_hybrid(bits, &channel.bap, bins.clone())?);
                self.mark("AHT");
            }
            let channel = &mut self.channels[c];
            let hybrid = channel.hybrid_values.as_ref().unwrap();
            for bin in bins {
                let value = match channel.bap[bin] {
                    0 if dither => self.noise.dither(),
                    0 => 0.0,
                    _ => hybrid[bin][self.block],
                };
                channel.values[bin] = value * scale(channel.exponents[bin]);
            }
            return Ok(());
        }
        for bin in bins {
            let bap = channel.bap[bin];
            let value = match bap {
                0 if dither => self.noise.dither(),
                0 => continue,
                1 => groups.next(bits, 0, 3, 5, 3)?,
                2 => groups.next(bits, 1, 5, 7, 3)?,
                4 => groups.next(bits, 2, 11, 7, 2)?,
                3 | 5 => {
                    let (at, size) = (bits.at, if bap == 3 { 3 } else { 4 });
                    let steps = (1 << size) - 1;
                    let mut code = bits.take(size);
                    if code == steps {
                        code = bad_code(at)?;
                    }
                    level(code, steps)
                }
                _ => {
                    let size = [5, 6, 7, 8, 9, 10, 11, 12, 14, 16][usize::from(bap) - 6];
                    bits.signed(size) as f32 / (1u32 << (size - 1)) as f32
                }
            };
            channel.values[bin] = value * scale(channel.exponents[bin]);
        }
        Ok(())
    }

    fn decouple(&mut self) {
        if !self.coupling.on {
            return;
        }
        let (channels, shared) = self.channels.split_at_mut(CPL);
        let shared = &shared[0];
        for (ch, channel) in channels.iter_mut().enumerate().take(self.info.full) {
            if !self.coupling.members[ch] {
                continue;
            }
            for (band, &(from, to)) in self.coupling.bands.iter().enumerate() {
                let turned = ch == 1 && self.coupling.phase_on && self.coupling.phases[band];
                let gain = if turned { -self.coupling.gains[ch][band] } else { self.coupling.gains[ch][band] };
                for bin in from..to {
                    let value = if shared.bap[bin] != 0 {
                        shared.values[bin]
                    } else if self.dither[ch] {
                        self.noise.dither() * scale(shared.exponents[bin])
                    } else {
                        0.0
                    };
                    channel.values[bin] = value * gain;
                }
            }
        }
    }

    /// Back from sum and difference to left and right (6.5.4).
    fn unmix(&mut self) {
        let Some(flags) = self.rematrix.filter(|_| self.info.mode == 2) else { return };
        let (left, right) = self.channels.split_at_mut(1);
        let end = left[0].end.min(right[0].end);
        for (on, range) in flags.into_iter().zip([13..25, 25..37, 37..61, 61..253]) {
            if on {
                for bin in range.start..range.end.min(end) {
                    let (sum, difference) = (left[0].values[bin], right[0].values[bin]);
                    left[0].values[bin] = sum + difference;
                    right[0].values[bin] = sum - difference;
                }
            }
        }
    }
}

pub fn read_structure(bits: &mut Bits, from: usize, to: usize, old: u32) -> u32 {
    (from..to).fold(old, |all, sub| all & !(1 << sub) | bits.take(1) << sub)
}

/// The frame's six values per bin, after vectors, gains and DCT (E.2.4).
fn read_hybrid(bits: &mut Bits, bap: &[u8; 256], bins: std::ops::Range<usize>) -> Result<Box<[[f32; 6]; 256]>, Error> {
    const SIZES: [usize; 20] = [0, 2, 3, 4, 5, 7, 8, 9, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 16];
    let mode = bits.take(2);
    let limit = if mode < 2 { 12 } else { 17 };
    let gained = |bin: usize| mode != 0 && (8..limit).contains(&bap[bin]);
    // All gains come before the values.
    let mut gains = Vec::new();
    let count = bins.clone().filter(|&b| gained(b)).count();
    while gains.len() < count {
        match mode {
            1 | 2 => gains.push(if bits.flag() { mode as usize } else { 0 }),
            _ => {
                let at = bits.at;
                let mut code = bits.take(5) as usize;
                if code > 26 {
                    code = bad_code(at)? as usize;
                }
                gains.extend([code / 9, code / 3 % 3, code % 3]);
            }
        }
    }
    let mut gains = gains.into_iter();
    let mut out = Box::new([[0.0; 6]; 256]);
    for bin in bins {
        let kind = usize::from(bap[bin]);
        let size = SIZES[kind];
        let mut x = [0.0f32; 6];
        match kind {
            0 => continue,
            1..8 => {
                let code = bits.take(size) as usize;
                #[cfg(test)]
                let code = code + usize::from(kind == 4 && super::tests::SHIFTED.get());
                x = VECTORS[kind - 1].get(code).copied().unwrap_or_default().map(|v| f32::from(v) / 32768.0);
            }
            _ => {
                let gain = if gained(bin) { gains.next().unwrap_or(0) } else { 0 };
                let remap = REMAP[kind - 8].map(|v| v as f32 / 32768.0);
                for value in &mut x {
                    let mut fraction = |size: usize| {
                        let code = bits.signed(size);
                        (code as f32 / (1u32 << (size - 1)) as f32, code == -(1 << (size - 1)))
                    };
                    let (small, tag) = fraction(size - gain);
                    *value = if gain == 0 {
                        small * (1.0 + remap[0])
                    } else if !tag {
                        small / (1 << gain) as f32
                    } else {
                        // The mark means that a larger value follows.
                        let large = fraction(if gain == 1 { size - 1 } else { size }).0;
                        let row = &remap[3 * gain - 2..];
                        large + large * row[0] + if large < 0.0 { row[2] } else { row[1] }
                    };
                }
            }
        }
        out[bin] = inverse_dct(x);
    }
    Ok(out)
}

/// E.2.4.5.
fn inverse_dct(x: [f32; 6]) -> [f32; 6] {
    // sqrt(2) * cos(n * pi / 12)
    const C: [f32; 6] = [std::f32::consts::SQRT_2, 1.366_025_4, 1.224_744_9, 1.0, 0.707_106_8, 0.366_025_4];
    let cosine = |n: usize| match n % 24 {
        n @ 0..6 => C[n],
        6 | 18 => 0.0,
        n @ 7..13 => -C[12 - n],
        n @ 13..18 => -C[n - 12],
        n => C[24 - n],
    };
    std::array::from_fn(|m| x[0] + (1..6).map(|j| x[j] * cosine(j * (2 * m + 1))).sum::<f32>())
}
