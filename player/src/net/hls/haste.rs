//! When the network becomes too slow for the quality: does what the player has last, or must something
//! lighter be fetched now? A segment that has been started is given up as late as possible, because the
//! network may recover, and only if the lighter one gets here sooner than the rest of it.
use std::collections::VecDeque;

/// This many seconds should be left when a segment has arrived.
const SAFE: f64 = 2.0;
/// Fetching the list of the lighter one and opening a new connection, in seconds. A guess.
const OPENING: f64 = 0.5;
/// The lighter one may take this much longer than we think.
const ROOM: f64 = 1.5;
/// And it must be this much faster than waiting for the rest.
const GAIN: f64 = 0.7;
/// The speed of a segment that is on its way is measured over this many seconds, and not before there are
/// this many.
const SPAN: f64 = 3.0;
const LEAST: f64 = 1.0;
/// A segment that takes this many times its own length is slower than it is played. Below that it is
/// only rounding.
pub(super) const TIGHT: f64 = 1.05;

/// Will the player have too little when another segment like this one has arrived?
pub(super) fn runs_out(left: Option<f64>, length: f64, took: f64) -> bool {
    left.is_some_and(|left| left + length - took < SAFE)
}

/// How fast the segment is arriving right now. Only the time we have waited for the network counts.
#[derive(Default)]
pub(super) struct Flow(VecDeque<(f64, u64)>);

impl Flow {
    /// So many bytes have arrived after so many seconds.
    pub fn came(&mut self, busy: f64, bytes: u64) {
        self.0.push_back((busy, bytes));
        while self.0.get(1).is_some_and(|next| busy - next.0 >= SPAN) {
            self.0.pop_front();
        }
    }

    /// Bytes per second.
    pub fn rate(&self) -> Option<f64> {
        let (first, last) = (self.0.front()?, self.0.back()?);
        let time = last.0 - first.0;
        (time >= LEAST).then(|| (last.1 - first.1) as f64 / time)
    }
}

/// A segment on its way.
pub(super) struct Coming {
    /// How many seconds the player has.
    pub left: f64,
    /// Bytes per second.
    pub rate: f64,
    /// How much of it there is, in seconds and bytes, and how many bytes have arrived.
    pub length: f64,
    pub size: f64,
    pub bytes: f64,
    /// The whole segment in the lighter quality, in bytes.
    pub lighter: f64,
}

impl Coming {
    /// Is it time to fetch the lighter one instead?
    pub fn is_hopeless(&self) -> bool {
        let rest = (self.size - self.bytes).max(0.0);
        let (wait, again) = (rest / self.rate.max(1.0), self.lighter / self.rate.max(1.0) + OPENING);
        let ends = self.left + self.length * rest / self.size.max(1.0) - wait;
        // As fast as it is played is what it looks like when the server is still making the segment.
        let slow = wait > TIGHT * self.length * rest / self.size.max(1.0);
        slow && ends < SAFE && self.left < again * ROOM + SAFE && again < GAIN * wait
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn en_bit_ges_upp_sent_och_bara_nar_det_lonar_sig() {
        // Six seconds at 6 Mbit/s of which a third has arrived, and a lighter one at 1 Mbit/s.
        let at = |left, rate| Coming { left, rate, length: 6.0, size: 4.5e6, bytes: 1.5e6, lighter: 750e3 }.is_hopeless();
        assert!(!at(12.0, 250e3), "den hinner nästan, och nätet kan bli bättre");
        assert!(at(5.0, 250e3) && at(1.0, 125e3));
        assert!(!at(5.0, 1e6), "nätet räcker");
        // Almost all of it is here already.
        assert!(!Coming { left: 1.0, rate: 125e3, length: 6.0, size: 4.5e6, bytes: 4.3e6, lighter: 750e3 }.is_hopeless());
        assert!(!at(0.5, 750e3), "servern gör biten medan den skickas");
    }

    #[test]
    fn forradet_avgor_efter_en_bit() {
        assert!(!runs_out(None, 6.0, 60.0), "ingen spelar");
        assert!(!runs_out(Some(20.0), 6.0, 18.0) && runs_out(Some(12.0), 6.0, 18.0));
    }

    #[test]
    fn farten_ar_den_senaste() {
        let mut flow = Flow::default();
        (0..=10).for_each(|n| flow.came(f64::from(n) * 0.1, n as u64 * 100_000));
        assert!((flow.rate().unwrap() - 1e6).abs() < 1.0);
        (1..=40).for_each(|n| flow.came(1.0 + f64::from(n) * 0.1, 1_000_000 + n as u64 * 10_000));
        assert!((flow.rate().unwrap() - 1e5).abs() < 1.0);
        assert!(Flow(VecDeque::from([(0.0, 0), (0.5, 9)])).rate().is_none());
    }
}
