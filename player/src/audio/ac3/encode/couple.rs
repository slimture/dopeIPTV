//! Coupling (6.4): the treble in several channels becomes a single one, and each channel is only
//! told how strong it is to be in each band. And sum and difference in stereo (6.5).
use super::super::frame::DEFAULT_COUPLING;
use super::super::spectrum;
use super::{BLOCK, BLOCKS, Values};

/// Two gains may be this alike in strength without the new one being sent.
const ALIKE: f32 = 1.2;
/// This many blocks share gains.
const SHARE: usize = 2;
/// The channels must be this opposite to change sign.
const AGAINST: f32 = -0.3;
/// The bands for sum and difference (table 6.25).
const PAIRS: [(usize, usize); 4] = [(13, 25), (25, 37), (37, 61), (61, 253)];

/// How strong the channel is in each band, as exponent and remainder.
#[derive(Clone, Debug, PartialEq)]
pub struct Gains {
    pub master: u8,
    pub parts: Vec<(u8, u8)>,
}

impl Gains {
    pub fn new(wanted: &[f32]) -> Self {
        let places: Vec<i32> = wanted.iter().map(|&w| {
            // The smallest exponent where the remainder is between a half and one, rounded as it is written.
            let w = w.clamp(1e-9, 0.968);
            let place = -(w.log2().floor() as i32) - 1;
            if w * 2f32.powi(place) >= 31.5 / 32.0 { place - 1 } else { place }
        }).collect();
        let master = (places.iter().copied().min().unwrap_or(0).max(0) / 3).min(3);
        let parts = places.iter().zip(wanted).map(|(&place, &w)| {
            let place = (place.max(0) - 3 * master).clamp(0, 15);
            let rest = w * 2f32.powi(place + 3 * master);
            let rest = if place == 15 { 16.0 * rest } else { 32.0 * rest - 16.0 };
            (place as u8, rest.round().clamp(0.0, 15.0) as u8)
        });
        Self { master: master as u8, parts: parts.collect() }
    }

    pub fn value(&self, band: usize) -> f32 {
        let (place, rest) = self.parts[band];
        let rest = if place == 15 { f32::from(rest) / 16.0 } else { (f32::from(rest) + 16.0) / 32.0 };
        rest * 2f32.powi(-i32::from(place + 3 * self.master))
    }
}

pub struct Coupling {
    pub members: [bool; 5],
    /// The subbands of twelve values, from the first up to and including the one before the second.
    pub subs: (usize, usize),
    /// Gains that are sent in each block.
    pub gains: [[Option<Gains>; 5]; BLOCKS],
    /// Bands where right is opposite to left. Only in stereo.
    pub phases: Vec<bool>,
}

pub fn edge(sub: usize) -> usize {
    37 + 12 * sub
}

/// The subbands belong together like this, as the standard itself suggests.
pub fn joined(sub: usize) -> bool {
    DEFAULT_COUPLING >> sub & 1 == 1
}

fn energy(values: &[f32]) -> f32 {
    values.iter().map(|v| v * v).sum()
}

/// Makes the coupling channel. `signs` is which channels were inverted in the previous frame, for
/// each subband.
pub fn couple(waves: &[Vec<Values>], members: [bool; 5], subs: (usize, usize), signs: &mut [[bool; 18]; 5]) -> (Coupling, Vec<Values>) {
    let bands = spectrum::bands(subs.0, subs.1, DEFAULT_COUPLING, edge);
    let list: Vec<usize> = (0..5).filter(|&c| members[c]).collect();
    let stereo = waves.len() == 2;
    let mut shared = vec![[0.0; BLOCK]; BLOCKS];
    let part = 1.0 / list.len() as f32;
    let mut turned = vec![[false; 5]; bands.len()];
    for (band, &(from, to)) in bands.iter().enumerate() {
        let sub = (from - 37) / 12;
        for &c in &list {
            let (mut both, mut sum, mut own) = (0.0, 1e-20, 1e-20);
            for (shared, wave) in shared.iter().zip(&waves[c]) {
                both += shared[from..to].iter().zip(&wave[from..to]).map(|(a, b)| a * b).sum::<f32>();
                sum += energy(&shared[from..to]);
                own += energy(&wave[from..to]);
            }
            let alike = both / (sum * own).sqrt();
            let turn = &mut signs[c][sub];
            if c == list[0] {
                *turn = false;
            } else if stereo {
                *turn = alike < 0.0;
            } else if alike < AGAINST {
                *turn = true;
            } else if alike > -AGAINST {
                *turn = false;
            }
            turned[band][c] = *turn;
            let sign = if *turn { -part } else { part };
            for (shared, wave) in shared.iter_mut().zip(&waves[c]) {
                shared[from..to].iter_mut().zip(&wave[from..to]).for_each(|(s, w)| *s += sign * w);
            }
        }
    }
    let mut gains: [[Option<Gains>; 5]; BLOCKS] = Default::default();
    for &c in &list {
        let mut last: Option<Gains> = None;
        for first in (0..BLOCKS).step_by(SHARE) {
            let wanted: Vec<f32> = bands.iter().map(|&(from, to)| {
                let sum = |blocks: &[Values]| blocks[first..first + SHARE].iter().map(|b| energy(&b[from..to])).sum::<f32>();
                (sum(&waves[c]) / (sum(&shared) + 1e-24)).sqrt() / 8.0
            }).collect();
            let near = |last: &Gains| wanted.iter().enumerate().all(|(b, w)| {
                let now = last.value(b);
                now < w * ALIKE && *w < now * ALIKE
            });
            if !last.as_ref().is_some_and(near) {
                let new = Gains::new(&wanted);
                gains[first][c] = Some(new.clone());
                last = Some(new);
            }
        }
    }
    let phases = if stereo { turned.iter().map(|t| t[1]).collect() } else { Vec::new() };
    (Coupling { members, subs, gains, phases }, shared)
}

/// This many bands have sum and difference when the coupling starts in this subband.
pub fn pairs(begin: Option<usize>) -> usize {
    match begin {
        Some(0) => 2,
        Some(1 | 2) => 3,
        _ => 4,
    }
}

/// Replaces left and right with half the sum and half the difference where that takes less space.
pub fn rematrix(waves: &mut [Vec<Values>], end: usize, count: usize) -> [bool; 4] {
    let mut flags = [false; 4];
    for (flag, &(from, to)) in flags.iter_mut().zip(&PAIRS[..count]) {
        let to = to.min(end);
        if from >= to {
            break;
        }
        let mut gain = 0.0;
        let (left, right) = waves.split_at(1);
        for (l, r) in left[0].iter().zip(&right[0]) {
            let (l, r) = (&l[from..to], &r[from..to]);
            let both = l.iter().zip(r).map(|(a, b)| a * b).sum::<f32>();
            let (l, r) = (energy(l) + 1e-12, energy(r) + 1e-12);
            let (sum, apart) = ((l + r + 2.0 * both).max(1e-12) / 4.0, (l + r - 2.0 * both).max(1e-12) / 4.0);
            gain += (l * r).ln() - (4.0 * sum * apart).ln();
        }
        *flag = gain > 0.0;
        if *flag {
            let (left, right) = waves.split_at_mut(1);
            for (l, r) in left[0].iter_mut().zip(&mut right[0]) {
                for (l, r) in l[from..to].iter_mut().zip(&mut r[from..to]) {
                    (*l, *r) = (0.5 * (*l + *r), 0.5 * (*l - *r));
                }
            }
        }
    }
    flags
}
