//! Hinner datorn inte avkoda allt hoppar den över bilder som inga andra bygger
//! på, så att resten kommer i tid. Räcker inte det börjar den om vid nästa hela
//! bild. Annars hamnar bilden allt längre efter ljudet och står till slut stilla.
use super::{Format, SECOND, State};
use crate::video::spare::{Spare, Use};
use std::time::{Duration, Instant};

/// Så sen är en färdig bild när det är bråttom, och så tidig när det är över.
const LATE: f64 = -0.1 * SECOND as f64;
const GOOD: f64 = 0.1 * SECOND as f64;
/// Så sent är det bättre att hoppa än att försöka hinna ikapp, men inte oftare än så.
const LOST: f64 = -1.0 * SECOND as f64;
const SELDOM: Duration = Duration::from_secs(1);

#[derive(Default)]
pub struct Hurry {
    spare: Spare,
    on: bool,
    lost: bool,
    jumped: Option<Instant>,
}

impl State {
    fn skip(&mut self, count: u32, now: Instant) {
        self.skipped += count;
        self.load.skip(count, now);
    }
}

impl Hurry {
    /// En bild blev klar så långt före sin tid. Inget när klockan står.
    pub fn done(&mut self, ahead: Option<f64>) {
        let Some(ahead) = ahead else { return };
        self.on = if self.on { ahead < GOOD } else { ahead < LATE };
        self.lost = ahead < LOST;
    }

    pub fn on(&self) -> bool {
        self.on
    }

    /// Ska paketet hoppas över? Det kan också bli de som väntar efter det.
    pub fn skips(&mut self, data: &[u8], format: &Format, state: &mut State, now: Instant) -> bool {
        let layers = format.0 == crate::demux::Codec::Hevc; // Lagren ska vara kända när det väl gäller.
        let used = if self.on || layers { self.spare.look(format.0, &format.1, data) } else { Use::Needed };
        if !self.on {
            return false;
        }
        if self.lost && used != Use::Start && self.jumped.is_none_or(|at| now - at > SELDOM) {
            self.jumped = Some(now);
            let same = state.video.iter().take_while(|p| !p.fresh && p.format.as_ref().is_none_or(|f| f == format));
            let start = same.enumerate().find(|(_, p)| self.spare.look(format.0, &format.1, &p.item.data) == Use::Start);
            if let Some((count, _)) = start {
                for gone in state.video.drain(..count) {
                    state.video_bytes -= gone.item.data.len();
                }
                state.video[0].item.discontinuity = true;
                state.skip(count as u32 + 1, now);
                self.lost = false;
                return true;
            }
        }
        if used == Use::Alone {
            state.skip(1, now);
        }
        used == Use::Alone
    }
}

#[cfg(test)]
mod tests {
    use super::super::{Packet, Timed};
    use super::*;
    use crate::demux::Codec;

    #[test]
    fn hoppar_over_nar_det_ar_brattom_och_borjar_om_nar_det_ar_for_sent() {
        let format: Format = (Codec::H264, [].into(), None);
        let picture = |head: u8| vec![0, 0, 1, 9, 0xf0, 0, 0, 1, head, 1, 2];
        let queue = |heads: &[u8]| {
            let video = heads.iter().map(|h| Timed { time: Some(0), begins: false, item: Packet { data: picture(*h), ..Packet::default() }, fresh: false, format: Some(format.clone()) });
            State { video: video.collect(), video_bytes: heads.len() * 11, ..State::default() }
        };
        let (mut hurry, now) = (Hurry::default(), Instant::now());
        let mut state = queue(&[0x41, 0x01, 0x65, 0x41]);
        assert!(!hurry.skips(&picture(0x01), &format, &mut state, now), "i tid");
        hurry.done(Some(LATE * 1.5));
        assert!(hurry.skips(&picture(0x01), &format, &mut state, now) && !hurry.skips(&picture(0x41), &format, &mut state, now));
        hurry.done(None);
        hurry.done(Some(0.0));
        assert!(hurry.on(), "inte ikapp än");
        hurry.done(Some(LOST * 2.0));
        assert!(hurry.skips(&picture(0x41), &format, &mut state, now));
        assert_eq!((state.video.len(), state.video_bytes, state.skipped, state.video[0].item.discontinuity), (2, 22, 4, true));
        hurry.done(Some(GOOD * 2.0));
        assert!(!hurry.on() && !hurry.skips(&picture(0x01), &format, &mut state, now));
        // Ingen hel bild i kön: då är det bara att fortsätta.
        let mut state = queue(&[0x41]);
        hurry.done(Some(LOST * 2.0));
        assert!(!hurry.skips(&picture(0x41), &format, &mut state, now + SELDOM * 2) && state.video.len() == 1);
    }
}
