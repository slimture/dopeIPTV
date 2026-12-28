//! Det som en ruta med uppgifter visar: mätt på det som hämtas och spelas.
use super::{Player, SECOND, State};
use crate::protect::{Outcome, Systems};
use std::collections::VecDeque;
use std::time::{Duration, Instant};

/// Så mycket av strömmen räknas bithastigheten på, i dess egen tid.
const SPAN: i64 = 4 * SECOND;
/// Och så länge farten på nätet, i verklig tid.
const RECENT: Duration = Duration::from_secs(2);
/// Kortare än så är ingen fart att tala om.
const LEAST: Duration = Duration::from_millis(500);

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Info {
    /// Så många sekunder efter sitt ljud visades den senaste bilden. Under noll
    /// är före. En förskjutning som någon har bett om räknas inte.
    pub sync: Option<f64>,
    /// Bildens bitar per sekund, i det som nyss lästes.
    pub video_rate: Option<u64>,
    /// Bytes per sekund från nätet just nu. Noll för filer.
    pub received: u64,
    /// Vad strömmen är inpackad i. En spellista går före det som finns i den.
    pub container: Option<&'static str>,
    /// Hur strömmen är låst, och hur det gick att få nyckeln från en licensserver.
    pub systems: Systems,
    pub license: Option<Outcome>,
    /// Widevines nivå på enheten, "L1" eller "L3". Tom när det inte används.
    pub level: String,
}

#[derive(Default)]
pub(super) struct Measured {
    video: VecDeque<(i64, usize)>,
    net: VecDeque<(Instant, usize)>,
    /// Det förstas som kom, så att farten stämmer även i början.
    begun: Option<Instant>,
    /// Tiden som hördes, och när.
    heard: Option<(f64, Instant)>,
    sync: Option<f64>,
    pub container: Option<&'static str>,
}

impl Measured {
    pub fn video(&mut self, time: i64, bytes: usize) {
        self.video.push_back((time, bytes));
        // Hoppar tiden är det en annan ström.
        while self.video.front().is_some_and(|f| (time - f.0).abs() > SPAN) {
            self.video.pop_front();
        }
    }

    pub fn received(&mut self, bytes: usize, now: Instant) {
        self.begun.get_or_insert(now);
        self.net.push_back((now, bytes));
        self.forget(now);
    }

    fn forget(&mut self, now: Instant) {
        while self.net.front().is_some_and(|f| now.saturating_duration_since(f.0) > RECENT) {
            self.net.pop_front();
        }
    }

    pub fn heard(&mut self, time: f64, now: Instant) {
        self.heard = Some((time, now));
    }

    /// Någon har spolat, eller så är det paus.
    pub fn restart(&mut self) {
        self.video.clear();
        self.silence();
    }

    /// Det som hördes nyss säger inget om nästa bild.
    pub fn silence(&mut self) {
        (self.heard, self.sync) = (None, None);
    }

    fn video_rate(&self) -> Option<u64> {
        let times = || self.video.iter().map(|v| v.0);
        let span = times().max()? - times().min()?;
        let count = self.video.len() as u128;
        if span < SECOND / 2 || count < 2 {
            return None;
        }
        // Den sista bilden varar också en stund.
        let bytes: u128 = self.video.iter().map(|v| v.1 as u128).sum();
        Some((bytes * 8 * SECOND as u128 * (count - 1) / (span as u128 * count)) as u64)
    }

    fn net_rate(&mut self, now: Instant) -> u64 {
        self.forget(now);
        let Some(begun) = self.begun else { return 0 };
        let time = now.saturating_duration_since(begun).clamp(LEAST, RECENT);
        (self.net.iter().map(|n| n.1).sum::<usize>() as f64 / time.as_secs_f64()) as u64
    }
}

impl State {
    /// En bild visas nu. Jämförs med ljudkortets eget besked, inte med klockan.
    pub(super) fn compare(&mut self, now: Instant) {
        let sound = self.measured.heard.filter(|h| self.has_audio && !self.paused && now.saturating_duration_since(h.1) < Duration::from_secs(1));
        self.measured.sync = sound.zip(self.shown).map(|((heard, at), shown)| {
            let heard = heard + now.saturating_duration_since(at).as_secs_f64() * self.rate() * SECOND as f64;
            (heard + self.apart_by() as f64 - shown as f64) / SECOND as f64
        });
    }
}

impl Player {
    pub fn info(&self) -> Info {
        let mut s = self.shared.lock();
        let container = s.heard_container();
        let vault = s.vault.clone();
        let m = &mut s.measured;
        Info { sync: m.sync, video_rate: m.video_rate(), received: m.net_rate(Instant::now()), container, systems: vault.systems(), license: vault.outcome(), level: vault.level() }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hastigheterna_raknas_pa_det_senaste() {
        let mut m = Measured::default();
        let start = Instant::now();
        assert_eq!((m.video_rate(), m.net_rate(start)), (None, 0));
        // 25 bilder i sekunden på 10 000 bytes, i kodad ordning, är 2 Mbit/s.
        for n in 0..250i64 {
            m.video((n + [0, 2, -1, -1][n as usize % 4]) * 3600, 10_000);
        }
        let rate = m.video_rate().unwrap();
        assert!(rate.abs_diff(2_000_000) < 60_000, "{rate}");
        m.video(1 << 33, 10_000);
        assert_eq!(m.video_rate(), None, "en annan tid är en annan ström");
        let at = |ms| start + Duration::from_millis(ms);
        (0..50).for_each(|n| m.received(1000, at(n * 100)));
        assert!(m.net_rate(at(4900)).abs_diff(10_000) <= 500, "{}", m.net_rate(at(4900)));
        assert_eq!(m.net_rate(at(8000)), 0, "inget har kommit på länge");
    }
}
