//! What a box with details shows: measured on what is fetched and played.
use super::{Player, SECOND, State};
use crate::protect::{Outcome, Systems};
use std::collections::VecDeque;
use std::time::{Duration, Instant};

/// How much of the stream the bit rate is calculated over, in its own time.
const SPAN: i64 = 4 * SECOND;
/// And how long the speed of the network, in real time.
const RECENT: Duration = Duration::from_secs(2);
/// Shorter than this is no speed to speak of.
const LEAST: Duration = Duration::from_millis(500);

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Info {
    /// How many seconds after its sound the latest picture was shown. Below zero is before. An offset
    /// that someone has asked for does not count.
    pub sync: Option<f64>,
    /// The picture's bits per second, in what was just read.
    pub video_rate: Option<u64>,
    /// Bytes per second from the network right now. Zero for files.
    pub received: u64,
    /// What the stream is packed in. A playlist takes precedence over what is in it.
    pub container: Option<&'static str>,
    /// How the stream is encrypted, and how it went to get the key from a license server.
    pub systems: Systems,
    pub license: Option<Outcome>,
    /// Widevine's level on the device, "L1" or "L3". Empty when it is not used.
    pub level: String,
}

#[derive(Default)]
pub(super) struct Measured {
    video: VecDeque<(i64, usize)>,
    net: VecDeque<(Instant, usize)>,
    /// When the first data came, so that the speed is right at the start too.
    begun: Option<Instant>,
    /// The time that was heard, and when.
    heard: Option<(f64, Instant)>,
    sync: Option<f64>,
    pub container: Option<&'static str>,
}

impl Measured {
    pub fn video(&mut self, time: i64, bytes: usize) {
        self.video.push_back((time, bytes));
        // If the time jumps it is a different stream.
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

    /// Someone has seeked, or it is paused.
    pub fn restart(&mut self) {
        self.video.clear();
        self.silence();
    }

    /// What was heard just now says nothing about the next picture.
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
        // The last picture also lasts a while.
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
    /// A picture is shown now. Compared with the audio device's own report, not with the clock.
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
        // 25 pictures per second of 10,000 bytes, in coded order, is 2 Mbit/s.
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
