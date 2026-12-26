//! ALAC, Apples förlustfria ljud, skriven efter formatets beskrivning. Ett paket
//! är en ram: element med en eller två kanaler, som gissas ur sina tidigare prov.
use super::aac::Speaker::{self, *};
use super::bits::Bits;
use super::mp2::Format;

/// Det filen säger om hela spåret.
#[derive(Debug, Clone, Copy)]
struct Setup {
    /// Prov per kanal i en vanlig ram.
    length: usize,
    bits: u32,
    /// Hur fort koden följer med när talen blir större, var den börjar och hur lång den får bli.
    pace: u32,
    start: u32,
    longest: u32,
    channels: usize,
    rate: u32,
}

pub struct Decoder {
    setup: Setup,
    order: Vec<usize>,
    pub speakers: Vec<Speaker>,
    pub damaged: u64,
}

pub struct Frame {
    pub format: Format,
    pub bits: u32,
    /// Kanalerna varvade i WAV-ordning. Tysta om ramen var trasig.
    pub samples: Vec<i32>,
}

const MOST_CHANNELS: usize = 8;
const MOST_LENGTH: usize = 1 << 16;
/// Så många ettor i rad betyder att talet står utan kod efteråt.
const ESCAPE: u32 = 9;
/// Vikterna i den enkla gissningen: bara provet före.
const DIFFERENCE: usize = 31;

/// Ordningen i strömmen: mitten först, sedan par framifrån och bakåt.
fn arrangement(channels: usize) -> &'static [Speaker] {
    match channels {
        1 => &[FrontCenter],
        2 => &[FrontLeft, FrontRight],
        3 => &[FrontCenter, FrontLeft, FrontRight],
        4 => &[FrontCenter, FrontLeft, FrontRight, BackCenter],
        5 => &[FrontCenter, FrontLeft, FrontRight, BackLeft, BackRight],
        6 => &[FrontCenter, FrontLeft, FrontRight, BackLeft, BackRight, Lfe],
        7 => &[FrontCenter, FrontLeft, FrontRight, BackLeft, BackRight, BackCenter, Lfe],
        _ => &[FrontCenter, FrontLeftOfCenter, FrontRightOfCenter, FrontLeft, FrontRight, BackLeft, BackRight, Lfe],
    }
}

fn setup(private: &[u8]) -> Option<Setup> {
    let &[a, b, c, d, version, bits, pace, start, longest, channels, ..] = private else { return None };
    let length = u32::from_be_bytes([a, b, c, d]) as usize;
    let rate = u32::from_be_bytes(private.get(20..24)?.try_into().ok()?);
    let good = version == 0 && matches!(bits, 16 | 20 | 24 | 32) && (1..=MOST_LENGTH).contains(&length)
        && (1..=MOST_CHANNELS).contains(&channels.into()) && rate > 0;
    good.then_some(Setup {
        length, bits: bits.into(), pace: pace.into(), start: start.into(), longest: u32::from(longest).min(16), channels: channels.into(), rate,
    })
}

impl Decoder {
    pub fn new(private: &[u8]) -> Result<Self, String> {
        let setup = setup(private).ok_or("ALAC utan giltig beskrivning")?;
        let from = arrangement(setup.channels);
        let order = super::layout::order(from);
        let speakers = order.iter().map(|&n| from[n]).collect();
        Ok(Self { setup, order, speakers, damaged: 0 })
    }

    pub fn decode(&mut self, packet: &[u8]) -> Option<Frame> {
        if packet.is_empty() {
            return None;
        }
        let Setup { rate, channels, bits, length, .. } = self.setup;
        let planes = self.planes(packet).unwrap_or_else(|| {
            self.damaged += 1;
            vec![vec![0; length]; channels]
        });
        let samples = (0..planes[0].len()).flat_map(|n| self.order.iter().map(move |&c| (c, n))).map(|(c, n)| planes[c][n]).collect();
        Some(Frame { format: Format { rate, channels }, bits, samples })
    }

    fn planes(&self, packet: &[u8]) -> Option<Vec<Vec<i32>>> {
        let mut bits = Bits::new(packet);
        let mut planes: Vec<Vec<i32>> = Vec::new();
        while planes.len() < self.setup.channels {
            let (kind, count) = (bits.take(3), self.setup.channels - planes.len());
            match kind {
                0 | 3 => planes.extend(self.element::<1>(&mut bits)?),
                1 if count >= 2 => planes.extend(self.element::<2>(&mut bits)?),
                4 => {
                    // Annat än ljud.
                    bits.skip(4);
                    let align = bits.flag();
                    let size = bits.take(8);
                    let size = if size == 255 { size + bits.take(8) } else { size };
                    if align {
                        bits.align();
                    }
                    bits.skip(8 * size as usize);
                }
                6 => {
                    let size = bits.take(4);
                    let size = if size == 15 { size + bits.take(8) - 1 } else { size };
                    bits.skip(8 * size as usize);
                }
                _ => return None,
            }
            if bits.overrun() {
                return None;
            }
        }
        planes.iter().all(|p| p.len() == planes[0].len()).then_some(planes)
    }

    fn element<const N: usize>(&self, bits: &mut Bits) -> Option<[Vec<i32>; N]> {
        let Setup { bits: depth, length, .. } = self.setup;
        bits.skip(4);
        if bits.take(12) != 0 {
            return None;
        }
        let (short, low, plain) = (bits.flag(), 8 * bits.take(2), bits.flag());
        let count = if short { bits.take(32) as usize } else { length };
        if count == 0 || count > length || low >= depth {
            return None;
        }
        let mut out = [const { Vec::new() }; N];
        if plain {
            if bits.left() < count * N * depth as usize {
                return None;
            }
            for _ in 0..count {
                out.iter_mut().for_each(|o| o.push(bits.signed(depth)));
            }
            return Some(out);
        }
        let (mixed, share) = (bits.take(8), bits.signed(8));
        let mut predictors = [const { None }; N];
        for predictor in &mut predictors {
            *predictor = Some(Predictor::read(bits)?);
        }
        // De lägsta bitarna av varje prov ligger för sig, utan kod.
        let mut lowest = bits.clone();
        bits.skip(count * N * low as usize);
        let width = depth - low + N as u32 - 1;
        if width > 32 || mixed > 31 {
            return None;
        }
        for (out, predictor) in out.iter_mut().zip(predictors.into_iter().flatten()) {
            *out = self.residual(bits, count, width, predictor.pace)?;
            predictor.run(out, width);
        }
        if let [u, v] = &mut out[..]
            && share != 0
        {
            for (u, v) in u.iter_mut().zip(v) {
                let right = u.wrapping_sub(share.wrapping_mul(*v) >> mixed);
                (*u, *v) = (right.wrapping_add(*v), right);
            }
        }
        if low > 0 {
            for n in 0..count {
                out.iter_mut().for_each(|o| o[n] = o[n] << low | lowest.take(low) as i32);
            }
        }
        // Det som inte ryms är skräp, och får inte bli starkare än så.
        let spare = 32 - depth;
        out.iter_mut().flatten().for_each(|v| *v = *v << spare >> spare);
        Some(out)
    }

    /// Det som gissningen missade. Koden anpassar sig efter hur stora talen är.
    fn residual(&self, bits: &mut Bits, count: usize, width: u32, factor: u32) -> Option<Vec<i32>> {
        let longest = self.setup.longest;
        let pace = self.setup.pace * factor / 4;
        let mut mean = self.setup.start;
        let mut odd = 0;
        let mut out = Vec::with_capacity(count);
        while out.len() < count {
            let size = ((mean >> 9) + 3).ilog2().min(longest);
            let value = number(bits, size, (1 << size) - 1, width).wrapping_add(odd);
            // Den lägsta biten är tecknet.
            out.push((value.wrapping_add(1) >> 1) as i32 * if value & 1 != 0 { -1 } else { 1 });
            mean = if value.wrapping_sub(odd) > 0xffff {
                0xffff
            } else {
                pace.wrapping_mul(value).wrapping_add(mean).wrapping_sub((u64::from(pace) * u64::from(mean) >> 9) as u32)
            };
            odd = 0;
            if mean << 2 < 512 && out.len() < count {
                // Så tyst att det lönar sig att räkna nollor. Efter dem kommer inte en till.
                let size = mean.leading_zeros() - 24 + (mean + 16 >> 6);
                let zeros = number(bits, size, ((1 << size) - 1) & ((1 << longest) - 1), 16);
                if zeros as usize > count - out.len() {
                    return None;
                }
                out.resize(out.len() + zeros as usize, 0);
                odd = u32::from(zeros < 0xffff);
                mean = 0;
            }
            if bits.overrun() {
                return None;
            }
        }
        Some(out)
    }
}

/// Hela gånger `step` som ettor, och resten med `size` bitar.
fn number(bits: &mut Bits, size: u32, step: u32, width: u32) -> u32 {
    let ones = (!bits.peek32()).leading_zeros();
    if ones >= ESCAPE {
        bits.skip(ESCAPE as usize);
        return bits.take(width);
    }
    bits.skip(ones as usize + 1);
    let rest = bits.peek32().checked_shr(32 - size).unwrap_or(0);
    // Noll är en bit kortare än de andra.
    if rest < 2 {
        bits.skip(size.saturating_sub(1) as usize);
        return ones * step;
    }
    bits.skip(size as usize);
    ones * step + rest - 1
}

/// Gissar nästa prov ur de tidigare, med vikter som rättas efter varje fel.
struct Predictor {
    twice: bool,
    shift: u32,
    pace: u32,
    weights: Vec<i32>,
}

impl Predictor {
    fn read(bits: &mut Bits) -> Option<Self> {
        let (mode, shift, pace, count) = (bits.take(4), bits.take(4), bits.take(3), bits.take(5));
        let weights = (0..count).map(|_| bits.signed(16)).collect();
        (!bits.overrun()).then_some(Self { twice: mode != 0, shift, pace, weights })
    }

    fn run(mut self, samples: &mut [i32], width: u32) {
        let spare = 32 - width;
        let fit = |v: i32| v << spare >> spare;
        let difference = |samples: &mut [i32]| {
            let mut last = 0;
            for v in samples {
                *v = fit(v.wrapping_add(last));
                last = *v;
            }
        };
        if self.twice {
            difference(samples);
        }
        let count = self.weights.len();
        if count == DIFFERENCE {
            return difference(samples);
        }
        if count == 0 {
            return;
        }
        let first = samples.len().min(count + 1);
        difference(&mut samples[..first]);
        let half = 1 << self.shift >> 1;
        for at in first..samples.len() {
            // Allt räknas från det äldsta provet.
            let (past, now) = samples.split_at_mut(at);
            let past = &past[at - count - 1..];
            let (base, past) = (past[0], &past[1..]);
            let sum = past.iter().rev().zip(&self.weights).fold(0i32, |s, (&p, &w)| s.wrapping_add(w.wrapping_mul(p.wrapping_sub(base))));
            let mut wrong = now[0];
            now[0] = fit(wrong.wrapping_add(base).wrapping_add(sum.wrapping_add(half) >> self.shift));
            let sign = wrong.signum();
            for (n, (&p, weight)) in past.iter().zip(self.weights.iter_mut().rev()).enumerate() {
                if wrong.signum() != sign || sign == 0 {
                    break;
                }
                let away = base.wrapping_sub(p);
                let way = away.signum() * sign;
                *weight = i32::from((*weight - way) as i16);
                wrong = wrong.wrapping_sub((n as i32 + 1).wrapping_mul(way.wrapping_mul(away) >> self.shift));
            }
        }
    }
}
