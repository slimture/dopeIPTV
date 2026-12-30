//! Encodes to AC-3 and E-AC-3 in mono, stereo, 5.0 and 5.1. Written from ETSI TS 102 366
//! (the same text as ATSC A/52), chapters 4, 6 and 7 and annex E.
//!
//! Each frame is 1536 samples in six blocks, and all frames are the same size. How much noise
//! each band gets is computed by the decoder itself from the exponents. The encoder chooses
//! exponents, coupling and sum and difference so that it is cheap, and then takes
//! the highest quality that fits.
mod couple;
mod envelope;
mod values;
mod wave;
mod write;

use super::alloc::{Delta, Levels, Params, Request, levels};
use super::header::RATES;
use couple::{Coupling, couple, edge, pairs, rematrix};
use envelope::{Envelope, Exponents, Wanted, choose, exponents, least};
use values::{Block, Count, count, size};
use wave::{Forward, Watch};
use write::{Frame, TAIL, front, nearest};

const BLOCK: usize = super::BLOCK;
const BLOCKS: usize = 6;
const FRAME: usize = BLOCK * BLOCKS;
/// The bass and coupling channels come after the five ordinary ones.
const LFE: usize = 5;
const CPL: usize = 6;
/// The model of the ear, as codes in the stream. More even noise than the standard's suggestion
/// (dbpbcod 2 and fgaincod 4), because that gave the least of what is heard the most.
const MODEL: [u8; 5] = [2, 1, 1, 3, 7];
const FAST_GAIN: u8 = 2;
/// If the quality differs from the guess by more than this, the exponents are chosen again.
const GUESSED: usize = 24;

type Values = [f32; BLOCK];

#[derive(Clone, Copy)]
struct Shape {
    /// The code for the channels, acmod.
    mode: u8,
    full: usize,
    lfe: bool,
    /// Where the stream's channels are in what is fed in, the bass last.
    order: &'static [usize],
}

pub struct Encoder {
    shape: Shape,
    enhanced: bool,
    rate: u32,
    rate_code: usize,
    bitrate: u32,
    size_code: usize,
    /// Speech is this many decibels below full scale (dialnorm), from 1 to 31. With 31
    /// it is played as loud as it is.
    pub dialogue: u8,
    /// Noise where nothing fits. Off only for comparisons.
    pub dither: bool,
    /// The code for the highest tone, and where the coupling starts when it is needed.
    width: usize,
    begin: Option<usize>,
    forward: Forward,
    watches: Vec<Watch>,
    pcm: Vec<Vec<f32>>,
    signs: [[bool; 18]; 5],
    /// The quality in the previous frame.
    snr: usize,
    /// What did not divide evenly into whole words, in 1/(16 * the rate).
    owed: u64,
    fed: u64,
    made: u64,
}

/// Between the points in a list, by x.
fn between(points: &[(f32, f32)], x: f32) -> f32 {
    let after = points.iter().position(|p| x < p.0).unwrap_or(points.len());
    match (after.checked_sub(1).map(|n| points[n]), points.get(after)) {
        (Some(a), Some(b)) => a.1 + (b.1 - a.1) * (x - a.0) / (b.0 - a.0),
        (Some(a), None) => a.1,
        (None, Some(b)) => b.1,
        _ => 0.0,
    }
}

impl Encoder {
    /// This many samples of silence come out before the audio.
    pub const DELAY: usize = FRAME;
    pub const SAMPLES: usize = FRAME;

    /// `bitrate` in bits per second; AC-3 takes the nearest that exists. 32, 44.1 and 48 kHz
    /// and 1, 2, 5 or 6 channels, in WAV order: left, right, center, bass, sides.
    pub fn new(rate: u32, channels: usize, bitrate: u32, enhanced: bool) -> Option<Self> {
        let rate_code = RATES.iter().position(|&r| r == rate)?;
        let shape = match channels {
            1 => Shape { mode: 1, full: 1, lfe: false, order: &[0] },
            2 => Shape { mode: 2, full: 2, lfe: false, order: &[0, 1] },
            5 => Shape { mode: 7, full: 5, lfe: false, order: &[0, 2, 1, 3, 4] },
            6 => Shape { mode: 7, full: 5, lfe: true, order: &[0, 2, 1, 4, 5, 3] },
            _ => return None,
        };
        // Below the lowest not even the exponents fit, and above the highest no frame does.
        let bitrate = bitrate.clamp(32_000 * shape.full as u32, rate / 3 * 64);
        let (size_code, bitrate) = if enhanced { (0, bitrate) } else { nearest(bitrate) };
        let each = bitrate as f32 / shape.full as f32 / 1000.0 * 48_000.0 / rate as f32;
        let hertz = |bin: f32| bin * rate as f32 / 512.0;
        let begin = between(&[(32.0, 3500.0), (48.0, 5000.0), (64.0, 6000.0), (90.0, 8000.0)], each);
        let begin = (each < 92.0 && shape.full > 1).then(|| (0..15).find(|&b| hertz(edge(b) as f32) >= begin).unwrap_or(14));
        // What is coupled costs little, so there the tones may reach higher.
        let top = if begin.is_some() {
            between(&[(32.0, 9000.0), (48.0, 12_000.0), (64.0, 16_000.0), (90.0, 18_500.0)], each)
        } else {
            between(&[(32.0, 8000.0), (48.0, 11_000.0), (64.0, 14_000.0), (96.0, 17_500.0), (128.0, 20_000.0), (160.0, 20_300.0)], each)
        };
        let width = (0..60).find(|&w| hertz((w * 3 + 73) as f32) >= top).unwrap_or(60);
        Some(Self {
            shape, enhanced, rate, rate_code, bitrate, size_code, dialogue: 31, dither: true, width, begin, forward: Forward::new(), watches: vec![Watch::default(); shape.full],
            pcm: vec![vec![0.0; FRAME]; channels], signs: [[false; 18]; 5], snr: 256, owed: 0, fed: 0, made: 0,
        })
    }

    /// The bit rate it ended up with.
    pub fn bitrate(&self) -> u32 {
        self.bitrate
    }

    /// The audio, with the channels interleaved.
    pub fn push(&mut self, pcm: &[f32]) {
        let channels = self.pcm.len();
        for (channel, &from) in self.pcm.iter_mut().zip(self.shape.order) {
            channel.extend(pcm.iter().skip(from).step_by(channels).map(|x| if x.is_finite() { x.clamp(-4.0, 4.0) } else { 0.0 }));
        }
        self.fed += (pcm.len() / channels) as u64;
    }

    /// The next frame. The first one is there for the second, see `DELAY`. `end` when nothing more is
    /// coming.
    pub fn next_frame(&mut self, end: bool) -> Option<Vec<u8>> {
        if self.pcm[0].len() < FRAME + BLOCK {
            if !end || self.fed == 0 || self.made > self.fed.div_ceil(FRAME as u64) {
                return None;
            }
            self.pcm.iter_mut().for_each(|c| c.resize(FRAME + BLOCK, 0.0));
        }
        let frame = self.frame();
        self.pcm.iter_mut().for_each(|c| drop(c.drain(..FRAME)));
        self.made += 1;
        Some(frame)
    }

    /// The size of the frame in bytes, and the code for it.
    fn size(&mut self) -> (usize, usize) {
        let whole = 16 * u64::from(self.rate);
        self.owed += u64::from(self.bitrate) * FRAME as u64;
        let words = self.owed / whole;
        self.owed %= whole;
        // The code says whether the frame has one word more than the even number.
        let even = u64::from(self.bitrate) * FRAME as u64 / whole;
        (words as usize * 2, self.size_code + (words - even) as usize)
    }

    fn frame(&mut self) -> Vec<u8> {
        let Shape { full, lfe, mode, .. } = self.shape;
        let (bytes, size_code) = self.size();
        let mut short = [[false; BLOCKS]; 5];
        let mut waves: Vec<Vec<Values>> = Vec::new();
        for (c, pcm) in self.pcm.iter().enumerate() {
            waves.push((0..BLOCKS).map(|b| {
                let part = &pcm[b * BLOCK..(b + 2) * BLOCK];
                let sudden = c < full && self.watches[c].look(&part[BLOCK..]);
                if c < full {
                    short[c][b] = sudden;
                }
                self.forward.run(part, sudden)
            }).collect());
        }
        let bass = lfe.then(|| waves.pop()).flatten().unwrap_or_default();

        // Short blocks cannot share values with long ones.
        let members: [bool; 5] = std::array::from_fn(|c| c < full && short[c] == [false; BLOCKS]);
        let top = self.width * 3 + 73;
        let begin = self.begin.filter(|&b| members.iter().filter(|m| **m).count() > 1 && edge(b) < top);
        // In E-AC-3 both are included in stereo.
        let subs = begin.map(|b| (b, (top - 37).div_ceil(12).clamp((b + 1).max(3), 18)));
        let mut pairing = [false; 4];
        // The sum of a long and a short block means nothing.
        if mode == 2 && short[0] == short[1] {
            pairing = rematrix(&mut waves, begin.map_or(top, edge), pairs(begin));
        }
        let (coupling, shared) = subs.map(|subs| couple(&waves, members, subs, &mut self.signs)).unzip();
        let coupling: Option<&Coupling> = coupling.as_ref();

        // All channels in their places, with the values to be written.
        let mut all: [Vec<Values>; 7] = Default::default();
        let mut bins: [std::ops::Range<usize>; 7] = Default::default();
        for (c, wave) in waves.into_iter().enumerate() {
            bins[c] = 0..if coupling.is_some_and(|k| k.members[c]) { begin.map_or(top, edge) } else { top };
            all[c] = wave;
        }
        if lfe {
            (all[LFE], bins[LFE]) = (bass, 0..7);
        }
        if let (Some(shared), Some(subs)) = (shared, subs) {
            (all[CPL], bins[CPL]) = (shared, edge(subs.0)..edge(subs.1));
        }
        let active: Vec<usize> = (0..7).filter(|&c| !bins[c].is_empty()).collect();
        let own: [[Exponents; BLOCKS]; 7] = std::array::from_fn(|c| std::array::from_fn(|b| all[c].get(b).map_or([24; BLOCK], exponents)));
        let leak = coupling.map_or((0, 0), |k| leak(&own, k, bins[CPL].start));
        let ear = Ear { rate: self.rate_code, leak };

        let mut frame = Frame {
            shape: self.shape, enhanced: self.enhanced, size: bytes, size_code, rate_code: self.rate_code, dialogue: self.dialogue.clamp(1, 31), short,
            dither: [[true; BLOCKS]; 5], coupling, width: self.width, rematrix: pairing, envelopes: Default::default(), model: MODEL, fast_gain: FAST_GAIN, leak, snr: 0, fill: [0; BLOCKS],
        };
        let raw: [Vec<Levels>; 7] = std::array::from_fn(|c| {
            if active.contains(&c) { own[c].iter().map(|e| ear.levels(e, &bins[c], c)).collect() } else { Vec::new() }
        });
        let mut weight = 1;
        let mut again = true;
        let plan = loop {
            frame.envelopes = std::array::from_fn(|c| {
                if !active.contains(&c) {
                    return Envelope::default();
                }
                let wanted = Wanted { own: &own[c], levels: &raw[c], bins: bins[c].clone(), snr: offset(self.snr), shared: c == CPL, bass: c == LFE, weight };
                if weight > 16 { least(&wanted) } else { choose(&wanted) }
            });
            let (_, ends) = frame.write(None);
            let plan = Plan::find(&frame.envelopes, &bins, &ear, &ends, bytes, self.enhanced);
            match plan {
                Some(plan) if weight > 1 || !again || plan.snr.abs_diff(self.snr) <= GUESSED => break plan,
                Some(plan) => {
                    self.snr = plan.snr;
                    again = false;
                }
                // The exponents took all the space.
                None if weight > 16 => return Vec::new(),
                None => weight *= 3,
            }
        };
        self.snr = plan.snr;
        for c in 0..full {
            for b in 0..BLOCKS {
                frame.dither[c][b] = self.dither && !frame.short[c][b] && plan.wants_noise(&frame.envelopes[c], &all[c][b], &bins[c], c, b);
            }
        }
        let blocks: Vec<Block> = (0..BLOCKS).map(|b| {
            let mut block = Block::default();
            // The coupling channel comes after the first channel that is included.
            let first = coupling.and_then(|k| k.members.iter().position(|m| *m));
            let order = (0..full).flat_map(|c| [Some(c), (Some(c) == first).then_some(CPL)]).flatten().chain(lfe.then_some(LFE));
            for c in order {
                let envelope = &frame.envelopes[c];
                let set = envelope.sets.iter().position(|s| s.from <= b && b < s.to).unwrap_or(0);
                block.add(&all[c][b], &envelope.sets[set].exponents, &plan.baps[c][set], bins[c].clone());
            }
            block
        }).collect();
        (frame.snr, frame.fill) = (plan.snr, plan.fill);
        frame.write(Some(&blocks)).0
    }
}

/// The quality as the decoder counts with it.
fn offset(snr: usize) -> i32 {
    (snr as i32 - 15 * 16) * 4
}

/// How strong it is just below the coupling: what hides its first bands.
fn leak(own: &[[Exponents; BLOCKS]; 7], k: &Coupling, begin: usize) -> (u8, u8) {
    let members = k.members.iter().filter(|m| **m).count();
    let loud = (0..BLOCKS).map(|b| {
        let least = (0..5).filter(|&c| k.members[c]).flat_map(|c| &own[c][b][begin - 6..begin]).min();
        3072 - 128 * i32::from(least.copied().unwrap_or(24)) - 128 * members.ilog2() as i32
    }).min().unwrap_or(0);
    let code = |level: i32| ((level - 768) / 256).clamp(0, 7) as u8;
    (code(loud - 128 * (i32::from(FAST_GAIN) + 1)), code(loud - Params::new(MODEL.map(u32::from)).slow_gain))
}

/// What the decoder knows about the ear.
struct Ear {
    rate: usize,
    leak: (u8, u8),
}

impl Ear {
    fn levels(&self, exponents: &Exponents, bins: &std::ops::Range<usize>, c: usize) -> Levels {
        let leak = |code: u8| i32::from(code) * 256 + 768;
        levels(&Request {
            exponents, start: bins.start, end: bins.end, rate: self.rate, params: Params::new(MODEL.map(u32::from)),
            fast_gain: 128 * (i32::from(FAST_GAIN) + 1), leak: (c == CPL).then(|| (leak(self.leak.0), leak(self.leak.1))), delta: &Delta::default(),
        })
    }
}

/// The highest quality that fits, and how precise each value becomes.
struct Plan {
    snr: usize,
    /// For each channel and set of exponents.
    baps: [Vec<[u8; BLOCK]>; 7],
    fill: [usize; BLOCKS],
}

impl Plan {
    /// `ends` is where the blocks end without values.
    fn find(envelopes: &[Envelope; 7], bins: &[std::ops::Range<usize>; 7], ear: &Ear, ends: &[usize; BLOCKS], bytes: usize, enhanced: bool) -> Option<Self> {
        let levels: Vec<Vec<Levels>> = envelopes.iter().enumerate().map(|(c, e)| e.sets.iter().map(|s| ear.levels(&s.exponents, &bins[c], c)).collect()).collect();
        let baps = |snr: usize| -> [Vec<[u8; BLOCK]>; 7] {
            std::array::from_fn(|c| levels[c].iter().map(|l| {
                let mut bap = [0; BLOCK];
                if snr > 0 {
                    l.spend(offset(snr), false, &mut bap);
                }
                bap
            }).collect())
        };
        let sizes = |baps: &[Vec<[u8; BLOCK]>; 7]| -> [usize; BLOCKS] {
            let mut counts = [[0; 16]; BLOCKS];
            for (c, envelope) in envelopes.iter().enumerate() {
                for (set, bap) in envelope.sets.iter().zip(&baps[c]) {
                    let own: Count = count(bap, bins[c].clone());
                    counts[set.from..set.to].iter_mut().for_each(|all| all.iter_mut().zip(own).for_each(|(a, o)| *a += o));
                }
            }
            counts.map(|c| size(&c))
        };
        let (whole, early) = (8 * bytes, 8 * front(bytes));
        // The first two blocks must fit in the first part, and the values of the last
        // block in the second (4.5).
        let fits = |sizes: &[usize; BLOCKS]| {
            ends[BLOCKS - 1] + sizes.iter().sum::<usize>() + TAIL <= whole
                && (enhanced || ends[1] + sizes[0] + sizes[1] <= early && sizes[BLOCKS - 1] + TAIL <= whole - early)
        };
        if !fits(&[0; BLOCKS]) {
            return None;
        }
        let (mut snr, mut step) = (0, 512);
        while step > 0 {
            if fits(&sizes(&baps(snr + step))) {
                snr += step;
            }
            step /= 2;
        }
        let baps = baps(snr);
        let sizes = sizes(&baps);
        // If a lot is left over it must not be last.
        let mut fill = [0; BLOCKS];
        let left = whole - ends[BLOCKS - 1] - sizes.iter().sum::<usize>() - TAIL;
        let mut away = (sizes[BLOCKS - 1] + TAIL + left).saturating_sub(whole - early);
        for block in (2..BLOCKS).filter(|_| !enhanced) {
            if away > 0 {
                fill[block] = away.div_ceil(8).min(511);
                away = away.saturating_sub(8 * fill[block]);
            }
        }
        // The lengths take space too.
        if fill != [0; BLOCKS] {
            let over = (8 * fill.iter().sum::<usize>() + 9 * BLOCKS).saturating_sub(left);
            if let Some(last) = fill.iter_mut().rev().find(|f| **f > 0) {
                *last = last.saturating_sub(over.div_ceil(8));
            }
        }
        Some(Self { snr, baps, fill })
    }

    /// Is what is not written in this block almost as strong as the noise that
    /// the decoder puts there?
    fn wants_noise(&self, envelope: &Envelope, values: &Values, bins: &std::ops::Range<usize>, c: usize, block: usize) -> bool {
        let Some(set) = envelope.sets.iter().position(|s| s.from <= block && block < s.to) else { return false };
        let (mut real, mut noise) = (0.0f32, 0.0f32);
        for bin in bins.clone().filter(|&b| self.baps[c][set][b] == 0) {
            real += values[bin] * values[bin];
            // Evenly distributed between 0.707 and -0.707 of the exponent.
            noise += 2f32.powi(-2 * i32::from(envelope.sets[set].exponents[bin])) / 6.0;
        }
        real > 0.5 * noise
    }
}
