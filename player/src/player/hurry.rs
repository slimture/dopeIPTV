//! If the computer is about to fall behind, pictures that no others build on become a little coarser
//! (`Decoder::set_coarse`), because then they go faster and the error is not inherited. If it still
//! cannot keep up it skips them, so that the rest arrive in time. If that is not enough it starts
//! over at the next whole picture. Otherwise the picture falls further and further behind the sound
//! and finally stands still.
use super::{Format, HIDDEN, SECOND, State};
use crate::video::spare::{Spare, Use};
use std::time::{Duration, Instant};

/// How late a finished picture is when there is a hurry, and how early when it is over.
const LATE: f64 = -0.1 * SECOND as f64;
const GOOD: f64 = 0.1 * SECOND as f64;
/// This late it is better to skip than to try to catch up, but not more often than this.
const LOST: f64 = -1.0 * SECOND as f64;
const SELDOM: Duration = Duration::from_secs(1);
/// The finished pictures are about to run out when this little of the buffer is left, and it is full
/// again at this much. It must stay there this long before the pictures become fine again, otherwise
/// it would switch on and off all the time. It must have been low for this long: after a stall the
/// buffer is empty for a short while on a fast computer too.
const LOW: f64 = 0.35;
const FULL: f64 = 0.75;
const CALM: Duration = Duration::from_secs(2);
const BRIEF: Duration = Duration::from_millis(100);

#[derive(Default)]
pub struct Hurry {
    spare: Spare,
    on: bool,
    coarse: bool,
    /// Some pictures have become coarser since it started.
    helped: bool,
    /// The buffer has been full. Before that it is small because everything just started.
    filled: bool,
    /// Since then it is full again.
    calm: Option<Instant>,
    /// Since then it is about to run out.
    low: Option<Instant>,
    lost: bool,
    jumped: Option<Instant>,
    /// Passing pictures that are not to be shown.
    passing: bool,
}

impl State {
    fn skip(&mut self, count: u32, now: Instant) {
        self.skipped += count;
        self.load.skip(count, now);
    }
}

impl Hurry {
    /// A picture was finished this long before its time. None when the clock stands still. `room` is how
    /// long a stretch of film fits in the buffer of finished pictures, and `more` whether there are more
    /// packets to decode: otherwise it is data that is missing, and not power.
    pub fn done(&mut self, ahead: Option<f64>, room: f64, more: bool, now: Instant) {
        let Some(ahead) = ahead else {
            self.low = None;
            return;
        };
        // If making the pictures coarser has not been enough there is no point in waiting: until the
        // skipping starts every picture is too late, and decoded and deinterlaced for nothing.
        let late = if self.helped { 0.0 } else { LATE };
        self.on = if self.on { ahead < GOOD } else { ahead < late };
        self.lost = ahead < LOST;
        let full = ahead >= room * FULL;
        self.filled |= full;
        if !full {
            self.calm = None;
        }
        if more && ahead < if self.filled { room * LOW } else { 0.0 } {
            self.coarse |= now - *self.low.get_or_insert(now) >= BRIEF;
        } else {
            self.low = None;
        }
        if full && self.coarse && now - *self.calm.get_or_insert(now) >= CALM {
            (self.coarse, self.helped, self.calm) = (false, false, None);
        }
    }

    /// Should pictures that no others build on become coarser?
    pub fn coarse(&self) -> bool {
        self.coarse
    }

    /// A picture became coarser. That does not happen in all formats, and never on the GPU.
    pub fn helped(&mut self) {
        self.helped = self.coarse;
    }

    pub fn on(&self) -> bool {
        self.on
    }

    /// The next packet is for a picture that is to be shown.
    pub fn passed(&mut self) {
        self.passing = false;
    }

    /// The packet is for a picture that is not to be shown. Can it be skipped? The ones waiting after it can
    /// be too, up to the last place where the decoding can start. Otherwise several seconds may have to be
    /// decoded before the next picture that is shown, and then it is late.
    pub fn passes(&mut self, data: &[u8], format: &Format, state: &mut State) -> bool {
        let (used, sets) = self.spare.look_closer(format.0, &format.1, data);
        if !std::mem::replace(&mut self.passing, true) {
            let same = state.video.iter().take_while(|p| !p.fresh && p.time == Some(HIDDEN as i64) && p.format.as_ref().is_none_or(|f| f == format));
            let looked = same.map(|p| self.spare.look_closer(format.0, &format.1, &p.item.data)).enumerate();
            // One that lacks a parameter set that came here is no place to start.
            if let Some((count, _)) = looked.filter(|(_, (used, own))| *used == Use::Start && sets & !own == 0).last() {
                for gone in state.video.drain(..count) {
                    state.video_bytes -= gone.item.data.len();
                }
                state.video[0].item.discontinuity = true;
                return true;
            }
        }
        used == Use::Alone
    }

    /// Should the packet be skipped? It can also be the ones waiting after it.
    pub fn skips(&mut self, data: &[u8], format: &Format, state: &mut State, now: Instant) -> bool {
        let layers = format.0 == crate::demux::Codec::Hevc; // The layers must be known when it matters.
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
        let room = GOOD * 2.0;
        hurry.done(Some(LATE * 1.5), room, true, now);
        assert!(hurry.skips(&picture(0x01), &format, &mut state, now) && !hurry.skips(&picture(0x41), &format, &mut state, now));
        hurry.done(None, room, true, now);
        hurry.done(Some(0.0), room, true, now);
        assert!(hurry.on(), "inte ikapp än");
        hurry.done(Some(LOST * 2.0), room, true, now);
        assert!(hurry.skips(&picture(0x41), &format, &mut state, now));
        assert_eq!((state.video.len(), state.video_bytes, state.skipped, state.video[0].item.discontinuity), (2, 22, 4, true));
        hurry.done(Some(GOOD * 2.0), room, true, now);
        assert!(!hurry.on() && !hurry.skips(&picture(0x01), &format, &mut state, now));
        // No whole picture in the queue: then all it can do is carry on.
        let mut state = queue(&[0x41]);
        hurry.done(Some(LOST * 2.0), room, true, now);
        assert!(!hurry.skips(&picture(0x41), &format, &mut state, now + SELDOM * 2) && state.video.len() == 1);
    }

    #[test]
    fn det_som_inte_ska_visas_hoppas_over_till_sista_stallet_att_borja_pa() {
        let format: Format = (Codec::H264, [].into(), None);
        let start = |sets: &[u8]| [sets, &[0, 0, 1, 0x65, 1, 2]].concat();
        let (all, one) = (start(&[0, 0, 1, 9, 0xf0, 0, 0, 1, 0x67, 1, 0, 0, 1, 0x68, 1]), start(&[0, 0, 1, 9, 0xf0]));
        let plain = |head: u8| vec![0, 0, 1, 9, 0xf0, 0, 0, 1, head, 1, 2];
        let queue = |parts: &[(&Vec<u8>, bool)]| {
            let video = parts.iter().map(|(data, hidden)| Timed {
                time: Some(if *hidden { HIDDEN as i64 } else { 0 }), begins: false, fresh: false, format: Some(format.clone()),
                item: Packet { data: data.to_vec(), ..Packet::default() },
            });
            State { video: video.collect(), video_bytes: parts.iter().map(|p| p.0.len()).sum(), ..State::default() }
        };
        let (b, p) = (plain(0x01), plain(0x41));
        let mut state = queue(&[(&p, true), (&all, true), (&p, true), (&all, true), (&p, true), (&all, false)]);
        let mut hurry = Hurry::default();
        assert!(hurry.passes(&all, &format, &mut state));
        assert_eq!((state.video.len(), state.video_bytes), (3, all.len() * 2 + p.len()));
        assert!(!hurry.passes(&all, &format, &mut state) && !hurry.passes(&p, &format, &mut state) && hurry.passes(&b, &format, &mut state));
        // The later one does not say how the picture is to be read.
        let mut state = queue(&[(&p, true), (&one, true)]);
        assert!(!Hurry::default().passes(&all, &format, &mut state) && state.video.len() == 2);
    }

    #[test]
    fn bilden_blir_grovre_fore_hoppen_och_fin_igen_nar_det_har_lugnat_sig() {
        let (mut hurry, start, room) = (Hurry::default(), Instant::now(), 0.24 * SECOND as f64);
        let mut at = |ahead: f64, ms: u64| {
            hurry.done(Some(ahead * room), room, true, start + Duration::from_millis(ms));
            (hurry.coarse(), hurry.on())
        };
        assert_eq!(at(0.05, 0), (false, false), "allt har nyss börjat");
        assert_eq!(at(1.0, 100), (false, false));
        assert_eq!(at(0.4, 200), (false, false));
        assert_eq!(at(0.3, 250), (false, false), "kan vara ett ryck");
        assert_eq!(at(0.3, 350), (true, false), "före hoppen");
        assert_eq!(at(1.0, 400), (true, false), "inte genast");
        assert_eq!(at(0.6, 2300), (true, false));
        assert_eq!(at(1.0, 2500), (true, false), "räknas om från början");
        assert_eq!(at(1.0, 4400), (true, false));
        assert_eq!(at(1.0, 4500), (false, false));
        // When it is not enough the skipping starts earlier, but only if the pictures became coarser.
        for helped in [false, true] {
            let mut late = Hurry { coarse: true, ..Hurry::default() };
            if helped {
                late.helped();
            }
            late.done(Some(LATE * 0.5), room, true, start);
            assert_eq!(late.on(), helped);
        }
        // One that never manages to fill the buffer gets late anyway.
        let mut slow = Hurry::default();
        slow.done(Some(-0.01 * room), room, true, start);
        slow.done(Some(-0.02 * room), room, true, start + BRIEF);
        assert!(slow.coarse() && !slow.on());
        // If data is missing it does not help to hurry.
        let mut starved = Hurry::default();
        starved.done(Some(room), room, true, start);
        starved.done(Some(0.0), room, false, start);
        starved.done(Some(0.0), room, false, start + BRIEF * 2);
        assert!(!starved.coarse());
    }
}
