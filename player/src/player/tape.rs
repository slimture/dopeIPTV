//! Det senaste ljudet som har lämnats till ljudkortet, med sin tid i strömmen, så att
//! det går att rita det som hörs just nu. Tomt och utan kostnad tills någon ber om det.
use super::SECOND;
use std::collections::VecDeque;

/// Så mycket sparas. Ljudkortet ligger högst en halv sekund efter.
const KEPT: f64 = 2.0 * SECOND as f64;

#[derive(Debug, Default)]
pub struct Tape {
    on: bool,
    rate: u32,
    /// Vänster och höger.
    frames: VecDeque<[f32; 2]>,
    /// Hur många som har kastats före den första.
    gone: u64,
    /// Från och till vilken tid, var det börjar och hur många.
    parts: VecDeque<(f64, f64, u64, usize)>,
}

impl Tape {
    pub fn listen(&mut self, on: bool) {
        if on != self.on {
            *self = Self { on, ..Self::default() };
        }
    }

    pub fn clear(&mut self) {
        *self = Self { on: self.on, ..Self::default() };
    }

    pub fn put(&mut self, rate: u32, channels: usize, samples: &[f32], from: f64, to: f64) {
        if !self.on || channels == 0 || samples.len() < channels {
            return;
        }
        if rate != self.rate {
            self.clear();
            self.rate = rate;
        }
        self.parts.push_back((from, to, self.gone + self.frames.len() as u64, samples.len() / channels));
        self.frames.extend(samples.chunks_exact(channels).map(|f| match *f {
            [one] => [one; 2],
            [left, right] => [left, right],
            // Mitten är oftast det som hörs mest.
            [left, right, middle, ..] => [left + 0.7 * middle, right + 0.7 * middle],
            [] => [0.0; 2],
        }));
        while self.parts.front().is_some_and(|p| (to - p.1).abs() > KEPT) {
            let Some((.., count)) = self.parts.pop_front() else { break };
            self.frames.drain(..count);
            self.gone += count as u64;
        }
    }

    /// De `count` sista som hörs vid `time`, och frekvensen. Det som saknas är tystnad.
    pub fn heard(&self, time: f64, count: usize) -> Option<(u32, Vec<[f32; 2]>)> {
        if self.rate == 0 {
            return None;
        }
        let part = self.parts.iter().rev().find(|p| p.0 <= time);
        // Efter det sista är det tyst, men lite för tidigt frågat gör inget.
        let end = part.map_or(0, |&(from, to, at, long)| {
            let into = ((time - from) / (to - from).max(1.0) * long as f64) as u64;
            at + if into <= long as u64 { into } else { into.min(long as u64 + count as u64) }
        });
        let frame = |n: u64| n.checked_sub(self.gone).and_then(|n| self.frames.get(n as usize)).copied().unwrap_or([0.0; 2]);
        let first = end as i64 - count as i64;
        Some((self.rate, (first..end as i64).map(|n| u64::try_from(n).map_or([0.0; 2], frame)).collect()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn det_som_hors_just_nu() {
        let mut tape = Tape::default();
        tape.put(1000, 1, &[1.0; 100], 0.0, 9000.0);
        assert!(tape.heard(100.0, 4).is_none(), "ingen har bett om det");
        tape.listen(true);
        for n in 0..50 {
            let samples: Vec<f32> = (0..100).flat_map(|i| [(n * 100 + i) as f32, -1.0]).collect();
            // Dubbel fart: tio sekunder i strömmen är fem ljud.
            tape.put(1000, 2, &samples, f64::from(n) * 18_000.0, f64::from(n + 1) * 18_000.0);
        }
        let (rate, heard) = tape.heard(49.5 * 18_000.0, 3).unwrap();
        assert_eq!((rate, heard), (1000, vec![[4947.0, -1.0], [4948.0, -1.0], [4949.0, -1.0]]));
        assert!(tape.frames.len() <= 1200, "{}", tape.frames.len());
        // Långt efter det sista är det tyst, och före det första också.
        assert_eq!(tape.heard(100.0 * 18_000.0, 3).unwrap().1, [[0.0; 2]; 3]);
        assert_eq!(tape.heard(0.0, 3).unwrap().1, [[0.0; 2]; 3]);
        tape.put(1000, 6, &[1.0, 2.0, 10.0, 0.0, 0.0, 0.0], 900_000.0, 900_090.0);
        assert_eq!(tape.heard(900_090.0, 1).unwrap().1, [[8.0, 9.0]]);
        tape.listen(false);
        assert!(tape.heard(100.0, 4).is_none());
    }
}
