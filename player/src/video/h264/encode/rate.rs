//! Rate control: which QP each picture is to have.
//!
//! A picture costs roughly its difficulty, from a first look at it, divided
//! by the step that the coefficients are divided by. How much is learned by the model from
//! the pictures that have been. The step grows more slowly than the difficulty: in a
//! difficult picture the errors show less, and an easy one must look good.
use super::mb::Slice;
use super::steps::{HIGHEST, LOWEST};

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Rate {
    /// The same quality all the time, as a QP: 18 is almost flawless, 23 good
    /// and 28 visibly worse. The bit rate becomes what it becomes.
    Quality(f32),
    /// Bits per second.
    Target {
        average: u32,
        /// This fast it may go into a receiver whose buffer, in bits, must never
        /// run empty.
        most: u32,
        buffer: u32,
    },
}

/// This much of the difficulty carries through to the step.
const BEND: f64 = 0.4;
/// The difficulty per macroblock where `Rate::Quality` is exactly the QP stated.
const USUAL: f64 = 160.0;
/// A reference picture lasts longer than it is shown, and is worth a smaller step.
const FINER: [f64; 3] = [1.0, 1.3, 1.1];
/// A picture predicted from another is often this much easier than on its own.
const EASIER: f64 = 0.5;
/// QP for a picture that may cost almost nothing.
pub const BARE: f64 = HIGHEST as f64 + 1.0;
/// How long what has been holds back, in seconds, and how much.
const MEMORY: f64 = 8.0;
const HOLD: f64 = 0.35;

pub struct Control {
    rate: Rate,
    blocks: f64,
    per_second: f64,
    /// Pictures of each kind in a segment of the stream.
    share: [f64; 3],
    /// Bits times step divided by the difficulty, per kind of picture.
    model: [f64; 3],
    /// Recently, for pictures predicted from others: the difficulty, and
    /// the mean for those that belong together.
    recent: [Option<[f64; 2]>; 3],
    /// The step, as a logarithm, that has given the right bit rate. The newest weighs
    /// the most, but it does not jump with every picture.
    long: Option<f64>,
    /// This many pictures are included in it.
    seen: f64,
    /// Bits in excess since the start, and bits in the receiver's buffer.
    over: f64,
    fill: f64,
    /// QP in the previous picture of each kind.
    last: [Option<f64>; 3],
}

/// What decides the QP of a picture.
#[derive(Debug, Clone, Copy)]
pub struct Need {
    pub slice: Slice,
    /// The difficulty, from the picture before and from the picture itself.
    pub effort: f64,
    pub alone: f64,
    /// Mean for the pictures that belong together: a P picture and the B pictures before it.
    pub usual: f64,
    /// This many pictures until the next one that stands on its own.
    pub until: f64,
    /// Something completely different from the picture before.
    pub cut: bool,
}

fn step(qp: f64) -> f64 {
    ((qp - 4.0) / 6.0).exp2()
}

fn qp(step: f64) -> f64 {
    4.0 + 6.0 * step.log2()
}

impl Control {
    /// `share` is how many pictures of each kind a segment of the stream has.
    pub fn new(rate: Rate, blocks: usize, per_second: f64, share: [f64; 3]) -> Self {
        let fill = if let Rate::Target { buffer, .. } = rate { 0.9 * f64::from(buffer) } else { 0.0 };
        Self { rate, blocks: blocks as f64, per_second, share, model: [1.1, 0.9, 1.1], recent: [None; 3], long: None, seen: 0.0, over: 0.0, fill, last: [None; 3] }
    }

    /// Even a still picture costs something.
    fn effort(&self, effort: f64) -> f64 {
        effort + 6.0 * self.blocks
    }

    fn guess(&self, slice: Slice, effort: f64, qp: f64) -> f64 {
        self.model[slice as usize] * self.effort(effort) / step(qp)
    }

    /// The step for a picture, divided by the common step.
    fn bent(&self, slice: Slice, effort: f64) -> f64 {
        let effort = self.effort(effort) / self.blocks;
        // An I picture must match the pictures around it, which are easier.
        let effort = if slice == Slice::I { effort * 0.5 } else { effort };
        (effort / USUAL).powf(BEND) * FINER[slice as usize]
    }

    /// The common step that gives a whole segment of the stream the right size, if
    /// it continues as now.
    fn fitting(&self, need: &Need, average: f64) -> f64 {
        let cost = [Slice::P, Slice::B, Slice::I].into_iter().map(|slice| {
            let [effort, usual] = match slice {
                Slice::I => [need.alone; 2],
                _ => self.recent[slice as usize].filter(|_| !need.cut).unwrap_or([EASIER * need.alone; 2]),
            };
            self.share[slice as usize] * self.model[slice as usize] * self.effort(effort) / self.bent(slice, usual)
        });
        cost.sum::<f64>() * self.per_second / (average * self.share.iter().sum::<f64>())
    }

    /// This much time passes from the previous picture to the next, in seconds.
    pub fn pass(&mut self, time: f64) {
        let Rate::Target { average, most, buffer } = self.rate else { return };
        // A long still picture gives no right to waste afterwards.
        self.over = (self.over - time * f64::from(average)).max(-2.0 * f64::from(average));
        self.fill = (self.fill + time * f64::from(most)).min(buffer.into());
    }

    pub fn choose(&mut self, need: &Need) -> f64 {
        let bent = self.bent(need.slice, need.usual);
        let (average, most, buffer) = match self.rate {
            Rate::Quality(quality) => return (f64::from(quality) + 6.0 * bent.log2()).clamp(f64::from(LOWEST), f64::from(HIGHEST)),
            Rate::Target { average, most, buffer } => (f64::from(average), f64::from(most), f64::from(buffer)),
        };
        let now = self.fitting(need, average).ln();
        let long = self.long.unwrap_or(now);
        let drift = (1.0 + self.over / (1.5 * average)).clamp(0.6, 2.0);
        let mut wanted = qp((now + HOLD * (long - now)).exp() * bent * drift);
        if let (Some(last), false) = (self.last[need.slice as usize], need.cut) {
            wanted = wanted.clamp(last - 3.0, last + 4.0);
        }
        // The buffer: there must be room for the next I picture, and for this one.
        let room = most / self.per_second;
        let next = self.guess(Slice::I, need.alone, wanted - 2.0).min(0.7 * buffer);
        let most = if need.slice == Slice::I {
            0.7 * self.fill
        } else {
            let until = need.until.max(1.0);
            let spare = (self.fill + until * room - 1.1 * next) / until;
            (1.5 * spare).max(0.4 * room).min(0.5 * self.fill)
        };
        let guess = self.guess(need.slice, need.effort, wanted);
        if guess > most {
            wanted += 6.0 * (guess / most.max(1.0)).log2();
        }
        wanted.clamp(f64::from(LOWEST) + 2.0, f64::from(HIGHEST))
    }

    /// A higher QP, if the picture became larger than the receiver can handle. If it is already
    /// the highest, the answer is `BARE`.
    pub fn again(&self, bits: f64, qp: f64) -> Option<f64> {
        let Rate::Target { .. } = self.rate else { return None };
        let most = (0.9 * self.fill).max(1.0);
        let next = if qp >= f64::from(HIGHEST) { BARE } else { (qp + 1.0 + 7.0 * (bits / most).log2()).min(f64::from(HIGHEST)) };
        (bits > most && qp < BARE).then_some(next)
    }

    /// The picture became this large.
    pub fn settle(&mut self, need: &Need, qp: f64, bits: f64) {
        let kind = need.slice as usize;
        let seen = bits * step(qp) / self.effort(need.effort);
        if qp < BARE {
            self.model[kind] += 0.35 * (seen.clamp(self.model[kind] / 8.0, self.model[kind] * 8.0) - self.model[kind]);
        }
        self.last[kind] = Some(qp);
        if need.cut {
            self.recent = [None; 3];
        }
        if need.slice != Slice::I {
            let new = [need.effort, need.usual];
            let before = self.recent[kind].unwrap_or(new);
            self.recent[kind] = Some([0, 1].map(|n| before[n] + 0.3 * (new[n] - before[n])));
        }
        let Rate::Target { average, .. } = self.rate else { return };
        let now = self.fitting(need, average.into()).ln();
        let long = self.long.unwrap_or(now);
        self.seen = (self.seen + 1.0).min(MEMORY * self.per_second);
        self.long = Some(long + (now - long) / self.seen);
        self.over += bits;
        self.fill -= bits;
    }
}
