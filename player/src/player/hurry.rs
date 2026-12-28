//! Är datorn på väg att hamna efter blir bilder som inga andra bygger på lite
//! grövre (`Decoder::set_coarse`), för då går de fortare och felet ärvs inte.
//! Hinner den ändå inte hoppar den över dem, så att resten kommer i tid. Räcker
//! inte det börjar den om vid nästa hela bild. Annars hamnar bilden allt längre efter ljudet och står till slut stilla.
use super::{Format, SECOND, State};
use crate::video::spare::{Spare, Use};
use std::time::{Duration, Instant};

/// Så sen är en färdig bild när det är bråttom, och så tidig när det är över.
const LATE: f64 = -0.1 * SECOND as f64;
const GOOD: f64 = 0.1 * SECOND as f64;
/// Så sent är det bättre att hoppa än att försöka hinna ikapp, men inte oftare än så.
const LOST: f64 = -1.0 * SECOND as f64;
const SELDOM: Duration = Duration::from_secs(1);
/// De färdiga bilderna är snart slut när så här lite av förrådet är kvar, och
/// det är fullt igen vid så mycket. Så länge ska det hålla sig där innan
/// bilderna blir fina igen, annars skulle det slå av och på hela tiden. Lite ska
/// det ha varit så här länge: efter ett stopp är förrådet tomt en kort stund på
/// en snabb dator också.
const LOW: f64 = 0.35;
const FULL: f64 = 0.75;
const CALM: Duration = Duration::from_secs(2);
const BRIEF: Duration = Duration::from_millis(100);

#[derive(Default)]
pub struct Hurry {
    spare: Spare,
    on: bool,
    coarse: bool,
    /// Några bilder har blivit grövre sedan det började.
    helped: bool,
    /// Förrådet har varit fullt. Innan dess är det litet för att allt nyss började.
    filled: bool,
    /// Sedan dess är det fullt igen.
    calm: Option<Instant>,
    /// Sedan dess är det snart slut.
    low: Option<Instant>,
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
    /// En bild blev klar så långt före sin tid. Inget när klockan står. `room` är så
    /// lång film som ryms i förrådet av färdiga bilder, och `more` om det finns fler
    /// paket att avkoda: annars är det data som saknas, och inte kraft.
    pub fn done(&mut self, ahead: Option<f64>, room: f64, more: bool, now: Instant) {
        let Some(ahead) = ahead else {
            self.low = None;
            return;
        };
        // Har det inte räckt att göra bilderna grövre är det ingen idé att vänta: tills
        // hoppen börjar är varje bild för sen, och avkodad och avflätad i onödan.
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

    /// Ska bilder som inga andra bygger på bli grövre?
    pub fn coarse(&self) -> bool {
        self.coarse
    }

    /// En bild blev grövre. Det blir den inte i alla format, och aldrig på grafikkortet.
    pub fn helped(&mut self) {
        self.helped = self.coarse;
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
        // Ingen hel bild i kön: då är det bara att fortsätta.
        let mut state = queue(&[0x41]);
        hurry.done(Some(LOST * 2.0), room, true, now);
        assert!(!hurry.skips(&picture(0x41), &format, &mut state, now + SELDOM * 2) && state.video.len() == 1);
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
        // När det inte räcker börjar hoppen tidigare, men bara om bilderna blev grövre.
        for helped in [false, true] {
            let mut late = Hurry { coarse: true, ..Hurry::default() };
            if helped {
                late.helped();
            }
            late.done(Some(LATE * 0.5), room, true, start);
            assert_eq!(late.on(), helped);
        }
        // En som aldrig hinner fylla förrådet blir sen ändå.
        let mut slow = Hurry::default();
        slow.done(Some(-0.01 * room), room, true, start);
        slow.done(Some(-0.02 * room), room, true, start + BRIEF);
        assert!(slow.coarse() && !slow.on());
        // Saknas det data hjälper det inte att skynda sig.
        let mut starved = Hurry::default();
        starved.done(Some(room), room, true, start);
        starved.done(Some(0.0), room, false, start);
        starved.done(Some(0.0), room, false, start + BRIEF * 2);
        assert!(!starved.coarse());
    }
}
