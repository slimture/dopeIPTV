//! The exponents: how large each value is, in steps of 6 dB (6.1). They may apply to several
//! blocks and several values in a row. What is cheapest together with the values is chosen.
use super::super::alloc::{Levels, place};
use super::super::tables::BAP;
use super::{BLOCK, BLOCKS, Values};

pub type Exponents = [u8; BLOCK];
/// The cost is counted in sixths of a bit.
pub const PARTS: i32 = 6;
/// What a value costs, by `BAP`.
const COST: [i32; 16] = [0, 10, 14, 18, 21, 24, 30, 36, 42, 48, 54, 60, 66, 72, 84, 96];
const PRICE: [i32; 64] = {
    let mut out = [0; 64];
    let mut n = 0;
    while n < 64 {
        out[n] = COST[BAP[n] as usize];
        n += 1;
    }
    out
};

/// The exponents for a channel in a frame.
#[derive(Default, Clone)]
pub struct Envelope {
    pub sets: Vec<Set>,
}

/// One set, which applies from `from` until the next.
#[derive(Clone)]
pub struct Set {
    pub from: usize,
    pub to: usize,
    /// 1, 2 or 3: one exponent for 1, 2 or 4 values.
    pub strategy: u8,
    pub absolute: u8,
    pub groups: Vec<u8>,
    pub exponents: Exponents,
}

impl Envelope {
    pub fn starting(&self, block: usize) -> Option<&Set> {
        self.sets.iter().find(|s| s.from == block)
    }
}

/// The number of leading zeros in the value.
pub fn exponent(value: f32) -> u8 {
    (126 - (value.to_bits() >> 23 & 255) as i32).clamp(0, 24) as u8
}

pub fn exponents(values: &Values) -> Exponents {
    values.map(exponent)
}

/// Writes the exponents so that those that belong together are equal and no step is larger than
/// two. `shared` is the coupling channel, whose first number is only there to count from.
fn code(least: &Exponents, bins: std::ops::Range<usize>, strategy: u8, shared: bool) -> (u8, Vec<u8>, Exponents) {
    let repeat = 1 << (strategy - 1);
    let first = bins.start + usize::from(!shared);
    let groups = (bins.end - first).div_ceil(3 * repeat);
    let mut points = [24u8; BLOCK + 1];
    let points = &mut points[..3 * groups + 1];
    for (n, point) in points[1..].iter_mut().enumerate() {
        let from = first + n * repeat;
        let bins = from.min(bins.end)..(from + repeat).min(bins.end);
        *point = least[bins].iter().copied().min().unwrap_or(24);
    }
    if !shared {
        points[0] = least[bins.start].min(15);
        points[1] = points[1].min(points[0] + 2);
    }
    let skip = usize::from(shared);
    for n in skip + 1..points.len() {
        points[n] = points[n].min(points[n - 1] + 2);
    }
    for n in (skip..points.len() - 1).rev() {
        points[n] = points[n].min(points[n + 1] + 2);
    }
    let absolute = if shared { points[1].div_ceil(2) } else { points[0] };
    if shared {
        points[0] = 2 * absolute;
    }
    let mut out = [24; BLOCK];
    if !shared {
        out[bins.start] = points[0];
    }
    for (n, &point) in points[1..].iter().enumerate() {
        let from = first + n * repeat;
        out[from.min(BLOCK)..(from + repeat).min(BLOCK)].fill(point);
    }
    let steps: Vec<u8> = points.windows(2).map(|w| w[1] + 2 - w[0]).collect();
    (absolute, steps.chunks_exact(3).map(|s| 25 * s[0] + 5 * s[1] + s[2]).collect(), out)
}

pub struct Wanted<'a> {
    /// Each block's own exponents.
    pub own: &'a [Exponents; BLOCKS],
    /// How much noise each block tolerates.
    pub levels: &'a [Levels],
    pub bins: std::ops::Range<usize>,
    pub snr: i32,
    pub shared: bool,
    /// Only one exponent per value can be written for the bass.
    pub bass: bool,
    /// How expensive the exponents are. More than one when they take too much space.
    pub weight: i32,
}

/// The cheapest division of the frame.
pub fn choose(w: &Wanted) -> Envelope {
    let strategies = if w.bass { 1..=1 } else { 1..=3 };
    // The level that the noise may have at each value.
    let floors: Vec<[i32; BLOCK]> = w.levels.iter().map(|levels| {
        let mut out = [0; BLOCK];
        levels.bands(w.snr).for_each(|(bins, level)| out[bins].fill(level));
        out
    }).collect();
    let mut best: Vec<(i32, Vec<Set>)> = vec![(0, Vec::new())];
    for to in 1..=BLOCKS {
        let mut found: Option<(i32, usize, Set)> = None;
        let mut least = [24; BLOCK];
        for from in (0..to).rev() {
            least.iter_mut().zip(&w.own[from]).for_each(|(l, o)| *l = (*l).min(*o));
            for strategy in strategies.clone() {
                let (absolute, groups, exponents) = code(&least, w.bins.clone(), strategy, w.shared);
                let mut cost = best[from].0 + (7 * groups.len() as i32 + 6) * PARTS * w.weight;
                for floor in &floors[from..to] {
                    if found.as_ref().is_some_and(|f| cost >= f.0) {
                        break;
                    }
                    let pairs = exponents[w.bins.clone()].iter().zip(&floor[w.bins.clone()]);
                    cost += pairs.map(|(&e, &level)| PRICE[place(3072 - (i32::from(e) << 7), level)]).sum::<i32>();
                }
                if found.as_ref().is_none_or(|f| cost < f.0) {
                    found = Some((cost, from, Set { from, to, strategy, absolute, groups, exponents }));
                }
            }
        }
        let Some((cost, from, set)) = found else { break };
        let mut sets = best[from].1.clone();
        sets.push(set);
        best.push((cost, sets));
    }
    Envelope { sets: best.pop().map(|b| b.1).unwrap_or_default() }
}

/// A single coarse set: the least possible.
pub fn least(w: &Wanted) -> Envelope {
    let all = std::array::from_fn(|n| w.own.iter().map(|e| e[n]).min().unwrap_or(24));
    let strategy = if w.bass { 1 } else { 3 };
    let (absolute, groups, exponents) = code(&all, w.bins.clone(), strategy, w.shared);
    Envelope { sets: vec![Set { from: 0, to: BLOCKS, strategy, absolute, groups, exponents }] }
}
