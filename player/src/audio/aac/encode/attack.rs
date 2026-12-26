//! Hittar slag. Ett långt fönster sprider bruset från ett slag ut i tystnaden före,
//! så där behövs korta.
use super::super::filterbank::Sequence;

const PARTS: usize = 8;
const PART: usize = 1024 / PARTS;
/// Längst ut i ett långt fönster hörs nästan inget.
const FRAME_EDGE: usize = 256;
/// Så mycket starkare än det som var före är ett slag.
const SUDDEN: f32 = 8.0;
/// Svagare än så här hörs inget slag.
const LEAST: f32 = 1e-7 * PART as f32;
/// Från den här delen är slaget utanför den här ramens fönster, och hör till nästa.
const LATE: usize = 4;
/// Så lika är två korta fönster som får dela steglängder, i dB.
const ALIKE: f32 = 5.0;

#[derive(Default, Clone)]
pub struct Watch {
    last: f32,
    average: f32,
}

impl Watch {
    /// Om det kommer slag i den första och i den andra halvan av 1024 prov.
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

/// Fönstret efter det förra. `now` och `next` säger om ramarna behöver korta.
pub fn next(before: Sequence, now: bool, next: bool) -> Sequence {
    let open = matches!(before, Sequence::Start | Sequence::Short);
    match (now, next) {
        // Efter ett kort måste det komma ett helt långt innan nästa.
        (true, _) | (_, true) if open => Sequence::Short,
        (_, true) => Sequence::Start,
        _ if open => Sequence::Stop,
        _ => Sequence::Long,
    }
}

/// Korta fönster i rad som är nästan lika, efter styrkan i varje band.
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

/// Styrkans genomsnitt mot dess geometriska genomsnitt, mitt i fönstret.
pub fn uneven(pcm: &[f32]) -> f32 {
    let parts = pcm[FRAME_EDGE..pcm.len() - FRAME_EDGE].chunks_exact(PART);
    let count = parts.len() as f32;
    let (sum, logs) = parts.map(|p| p.windows(2).map(|w| (w[1] - w[0]).powi(2)).sum::<f32>() + LEAST).fold((0.0, 0.0), |(s, l), e| (s + e, l + e.log2()));
    sum / count / (logs / count).exp2()
}
