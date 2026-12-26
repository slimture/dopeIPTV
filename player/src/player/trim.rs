//! Tar bort det som filen säger bara är till för avkodaren, på provet när. Utan det
//! blir det en kort tystnad mellan två låtar som hör ihop.
use crate::audio::mp2::Format;
use std::collections::VecDeque;

/// Mer än så är en skadad fil, i nanosekunder.
const MOST: u64 = 10_000_000_000;

fn frames(nanos: u64, format: Format) -> usize {
    ((u128::from(nanos) * u128::from(format.rate) + 500_000_000) / 1_000_000_000) as usize
}

/// Avkodat ljud, och tiden för dess första prov.
pub type Part = (Format, i64, Vec<f32>);

#[derive(Default)]
pub struct Trim {
    /// Från vilken byte, och hur mycket.
    starts: VecDeque<(u64, u64)>,
    /// Prov per kanal kvar att kasta nu.
    skip: usize,
    /// Så mycket ska bort sist av allt. Till dess hålls lika mycket inne.
    end: u64,
    held: VecDeque<Part>,
}

impl Trim {
    /// Ett paket är på väg till avkodaren, och börjar vid den byten.
    pub fn push(&mut self, position: u64, start: u64, end: u64) {
        if start > 0 {
            self.starts.push_back((position, start.min(MOST)));
        }
        self.end = self.end.saturating_add(end).min(MOST);
    }

    /// Ska något bort sist? Kommer det mer efter det är det något nytt.
    pub fn ends(&self) -> bool {
        self.end > 0
    }

    /// Kastar från början av det som avkodades från `position`.
    pub fn start(&mut self, position: u64, format: Format, pcm: &mut Vec<f32>) {
        while let Some((_, nanos)) = self.starts.pop_front_if(|s| s.0 <= position) {
            self.skip += frames(nanos, format);
        }
        let skip = self.skip.min(pcm.len() / format.channels);
        self.skip -= skip;
        pcm.drain(..skip * format.channels);
    }

    /// Så mycket före sin tid börjar det som ligger vid `position`, i 90 kHz, när det
    /// inte går att kasta en del av det.
    pub fn early(&mut self, position: u64) -> i64 {
        let mut early = 0;
        while let Some((_, nanos)) = self.starts.pop_front_if(|s| s.0 <= position) {
            early += (nanos / 100_000 * 9) as i64;
        }
        early
    }

    /// Avkodaren är en ny, som har fått `fed` bytes från och med `position`.
    pub fn turn(&mut self, position: u64, fed: u64) {
        self.starts.iter_mut().for_each(|s| s.0 = s.0.saturating_sub(position).min(fed));
        self.skip = 0;
        self.held.clear();
    }

    /// Det som säkert ska höras, när `part` också är avkodat.
    pub fn hold(&mut self, part: Part) -> impl Iterator<Item = Part> {
        let size = |p: &Part| p.2.len() / p.0.channels;
        let end = frames(self.end, part.0);
        self.held.push_back(part);
        let mut left: usize = self.held.iter().map(size).sum();
        let ready = self.held.iter().take_while(|p| {
            left -= size(p);
            left >= end
        });
        let count = ready.count();
        self.held.drain(..count)
    }

    /// Allt är avkodat: det sista, utan det som ska bort.
    pub fn finish(&mut self) -> impl Iterator<Item = Part> {
        let mut end = self.held.back().map_or(0, |p| frames(self.end, p.0));
        for (format, _, pcm) in self.held.iter_mut().rev() {
            let cut = end.min(pcm.len() / format.channels);
            pcm.truncate(pcm.len() - cut * format.channels);
            end -= cut;
        }
        self.held.drain(..).filter(|p| !p.2.is_empty())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bara_ratt_prov_blir_kvar() {
        let format = Format { rate: 48_000, channels: 2 };
        let mut trim = Trim::default();
        // 1000 prov bort i början och 700 i slutet, i bitar om 512.
        trim.push(0, 20_833_333, 0);
        let mut heard = Vec::new();
        for n in 0..10usize {
            if n == 8 {
                trim.push(8, 0, 14_583_333);
            }
            let mut pcm: Vec<f32> = (n * 512..(n + 1) * 512).flat_map(|v| [v as f32; 2]).collect();
            trim.start(n as u64, format, &mut pcm);
            heard.extend(trim.hold((format, 0, pcm)).flat_map(|p| p.2));
        }
        heard.extend(trim.finish().flat_map(|p| p.2));
        let right: Vec<f32> = (1000..5120 - 700).flat_map(|v| [v as f32; 2]).collect();
        assert!(heard == right, "{} {:?}", heard.len(), heard.first());
        trim.push(0, u64::MAX, u64::MAX);
        trim.push(0, u64::MAX, u64::MAX);
        assert_eq!(trim.hold((format, 0, vec![0.0; 100])).count(), 0);
    }
}
