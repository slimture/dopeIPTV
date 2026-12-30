//! Finds attacks. A long window spreads the noise from an attack out into the silence before it,
//! so short ones are needed there.
use super::super::filterbank::Sequence;

const PARTS: usize = 8;
const PART: usize = 1024 / PARTS;
/// At the very edge of a long window almost nothing is heard.
const FRAME_EDGE: usize = 256;
/// This much stronger than what came before is an attack.
const SUDDEN: f32 = 8.0;
/// Weaker than this, no attack is heard.
const LEAST: f32 = 1e-7 * PART as f32;
/// From this part on the attack is outside this frame's window, and belongs to the next one.
const LATE: usize = 4;
/// This alike are two short windows that may share step sizes, in dB.
const ALIKE: f32 = 5.0;

#[derive(Default, Clone)]
pub struct Watch {
    last: f32,
    average: f32,
}

impl Watch {
    /// Whether there are attacks in the first and in the second half of 1024 samples.
    pub fn look(&mut self, pcm: &[f32]) -> [bool; 2] {
        let mut found = [false; 2];
        for (n, part) in pcm.chunks_exact(PART).enumerate() {
            let mut energy = 0.0;
            for &x in part {
                let high = x - std::mem::replace(&mut self.last, x);
                energy += high * high;
            }
            found[n / LATE] |= energy > LEAST && energy > SUDDEN * self.average;
            self.average = 0.7 * self.average.max(0.3 * energy) + 0.3 * energy;
        }
        found
    }
}

/// The window after the previous one. `now` and `next` say whether the frames need short ones.
pub fn next(before: Sequence, now: bool, next: bool) -> Sequence {
    let open = matches!(before, Sequence::Start | Sequence::Short);
    match (now, next) {
        // After a short one, a whole long one must come before the next.
        (true, _) | (_, true) if open => Sequence::Short,
        (_, true) => Sequence::Start,
        _ if open => Sequence::Stop,
        _ => Sequence::Long,
    }
}

/// Short windows in a row that are almost alike, by the strength in each band.
pub fn groups(energies: &[Vec<f32>]) -> Vec<(usize, usize)> {
    let mut groups = vec![(0, 1)];
    for w in 1..energies.len() {
        let (first, count) = *groups.last().unwrap_or(&(0, 1));
        let apart = energies[w].iter().enumerate().map(|(b, now)| {
            let before = energies[first..first + count].iter().map(|e| e[b]).sum::<f32>() / count as f32;
            10.0 * crate::audio::decimal((now + 1e5) / (before + 1e5)).abs()
        });
        if apart.sum::<f32>() / energies[w].len() as f32 > ALIKE {
            groups.push((w, 1));
        } else if let Some(last) = groups.last_mut() {
            last.1 += 1;
        }
    }
    groups
}

/// The mean of the strength against its geometric mean, in the middle of the window.
pub fn uneven(pcm: &[f32]) -> f32 {
    let parts = pcm[FRAME_EDGE..pcm.len() - FRAME_EDGE].chunks_exact(PART);
    let count = parts.len() as f32;
    let (sum, logs) = parts.map(|p| p.windows(2).map(|w| (w[1] - w[0]).powi(2)).sum::<f32>() + LEAST).fold((0.0, 0.0), |(s, l), e| (s + e, l + e.log2()));
    sum / count / (logs / count).exp2()
}
