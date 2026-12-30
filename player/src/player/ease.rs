//! Looks after the reserve without stopping: goes a few percent slower when it is too small, and
//! catches up just as gently when the live stream has got too far ahead.

/// How much the speed may be changed. The pitch never changes.
const SLOWER: f64 = 0.04;
const FASTER: f64 = 0.03;
const LEAST: f64 = 0.01;
/// The speed per missing second, and how much must be missing before anything is done.
const PER_SECOND: f64 = 0.1;
const START: f64 = 0.08;
/// This much is always good to have. It is built up during playback.
const COMFORT: f64 = 0.5;
/// If it runs out within this many seconds it is time to save.
const LASTS: f64 = 60.0;
/// How much more than what is needed we may be behind, at most.
const ROOM: f64 = 1.5;
/// And how much too much it must be before it is caught up.
const SPARE: f64 = 0.3;

/// The state of the channel, in seconds.
#[derive(Debug, Clone, Copy)]
pub struct Reserve {
    /// How far what is playing is behind what may have arrived.
    pub lead: f64,
    /// How much there is right now.
    pub here: f64,
    /// How much is needed.
    pub wanted: f64,
    /// How much the server gave from the start. That is nothing to catch up on.
    pub given: f64,
    /// How many seconds per second we lose, if data arrives too slowly.
    pub losing: f64,
    /// Is it possible to fall too far behind?
    pub live: bool,
}

/// The speed, when it is now `speed`.
pub fn speed(now: f64, r: Reserve) -> f64 {
    // At this rate it will not last much longer: save it in good time.
    if r.losing > 0.0 && (r.here < r.wanted + 2.0 || r.here / r.losing < LASTS) {
        let missing = (r.wanted.max(COMFORT) - r.here).max(0.0);
        return 1.0 - (r.losing + 0.003 + missing * PER_SECOND).min(SLOWER);
    }
    let missing = (r.wanted.max(COMFORT) - r.lead).max(r.wanted.min(0.5) / 2.0 - r.here);
    if missing > if now < 1.0 { 0.0 } else { START } {
        return 1.0 - (missing * PER_SECOND).clamp(LEAST, SLOWER);
    }
    let enough = (r.wanted + (r.wanted * 0.5 + 0.5).min(ROOM)).max(r.given);
    let over = (r.lead - enough).min(r.here - r.wanted);
    if r.live && over > if now > 1.0 { 0.0 } else { SPARE } {
        return 1.0 + (over * PER_SECOND).clamp(LEAST, FASTER);
    }
    1.0
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Plays at an even pace until the speed is 1 again, and gives how long it took.
    fn settle(mut r: Reserve) -> (f64, f64) {
        let (mut rate, mut time) = (speed(1.0, r), 0.0);
        while rate != 1.0 && time < 1000.0 {
            (r.lead, r.here, time) = (r.lead + 0.1 * (1.0 - rate), r.here + 0.1 * (1.0 - rate), time + 0.1);
            rate = speed(rate, r);
        }
        (time, r.lead)
    }

    #[test]
    fn reserven_vaxer_och_krymper_mjukt_och_blir_dar() {
        let r = Reserve { lead: 0.3, here: 0.3, wanted: 1.0, given: 0.3, losing: 0.0, live: true };
        let (time, lead) = settle(r);
        assert!((10.0..60.0).contains(&time) && (0.99..1.05).contains(&lead), "{time} {lead}");
        // After a long pause we are seven seconds behind.
        let late = Reserve { lead: 7.0, here: 7.0, wanted: 0.2, ..r };
        let (time, lead) = settle(late);
        assert!((150.0..400.0).contains(&time) && (0.75..0.85).contains(&lead), "{time} {lead}");
        assert_eq!(speed(1.0, Reserve { live: false, ..late }), 1.0, "en film har inget att ta igen");
        assert_eq!(speed(1.0, Reserve { given: 7.0, ..late }), 1.0, "det servern gav från början är bra att ha");
        assert_eq!(speed(1.0, Reserve { lead: 0.45, here: 0.45, wanted: 0.2, given: 0.0, losing: 0.0, live: true }), 1.0);
    }

    /// If it goes slower in order to save, we fall behind. That is not something the server gave.
    #[test]
    fn det_vi_sparade_tas_igen() {
        use super::super::pulse::Pulse;
        use std::time::{Duration, Instant};
        let (mut pulse, start) = (Pulse::default(), Instant::now());
        let (mut at, mut rate, mut most, mut slow) = (0.0, 1.0, 0.0_f64, 0);
        for n in 0..65_000 {
            let wall = f64::from(n) * 0.04;
            let now = start + Duration::from_secs_f64(wall);
            // Every five minutes data arrives too slowly for a while, and then everything at once.
            let media = 8.0 + wall - ((wall % 300.0) - 240.0).max(0.0) * 0.1;
            pulse.arrived(media, Some(media - at), now);
            let lead = pulse.lead(at, now).unwrap();
            let wanted = pulse.reserve();
            rate = speed(rate, Reserve { lead, here: media - at, wanted, given: pulse.given(), losing: pulse.losing(), live: true });
            if rate < 1.0 {
                pulse.broken();
                slow += 1;
            }
            at += 0.04 * rate;
            most = most.max(wall - at);
        }
        let last = 65_000.0 * 0.04 - at;
        println!("{slow} långsamma steg, som mest {most:.2} s efter, till slut {last:.2} s");
        assert!(slow > 0 && most < 2.0 && last < 0.6, "{most} {last}");
    }

    #[test]
    fn sparar_i_god_tid() {
        let r = Reserve { lead: 8.0, here: 8.0, wanted: 0.2, given: 8.0, losing: 0.2, live: true };
        assert_eq!(speed(1.0, r), 1.0 - SLOWER, "räcker 40 s");
        assert_eq!(speed(1.0, Reserve { losing: 0.05, ..r }), 1.0, "räcker nästan tre minuter");
    }

    #[test]
    fn snalar_nar_det_nastan_ar_slut() {
        let r = Reserve { lead: 2.0, here: 0.05, wanted: 1.0, given: 2.0, losing: 0.0, live: true };
        assert!(speed(1.0, r) < 1.0);
    }
}
