//! Krypterad bild eller krypterat ljud där nyckeln är fel eller saknas. Ofta märks det bara
//! på att avkodaren aldrig får fram något helt: nyckeln finns och har rätt namn, men det som
//! kommer ut är brus.
use super::pulse::Event;
use super::{HIDDEN, SECOND, Shared, State, Timed};
use crate::demux::{Codec, Lock, Packet, scrambled};
use crate::net::Cause;
use crate::video::{Kind, Picture};
use std::time::Instant;

const PICTURE_WRONG: &str = "bilden är krypterad och nyckeln passar inte";
const PICTURE_SHUT: &str = "bilden är krypterad och den nya nyckeln saknas";
const SOUND_WRONG: &str = "ljudet är krypterat och nyckeln passar inte";
const SOUND_SHUT: &str = "ljudet är krypterat och den nya nyckeln saknas";

/// Så lång tid av strömmen ska ha gått till avkodaren utan att en bild har kommit.
const LONG: i64 = 2 * SECOND;
/// Och så lång tid när ingen bild att börja på har synts.
const LONGER: i64 = 10 * SECOND;
const FEW: usize = 10;
/// Fler tider än så sparas inte. Vid det laget är bilden borta i flera minuter.
const MOST: usize = 20_000;
/// Så många paket ljud räcker för att bedöma nyckeln.
const ENOUGH: usize = 20;
/// Och så många paket framåt jämförs varje paket med.
const NEXT: usize = 2;

/// Paketen före den första bilden.
#[derive(Default)]
pub(super) struct Before {
    times: Vec<i64>,
    /// Var den första bilden som går att börja på fanns.
    key: Option<i64>,
    /// Så många är redan räknade som skadade.
    counted: usize,
    /// En bild har kommit, och en hel.
    came: bool,
    whole: bool,
    /// Skadade bilder, och alla, när en hel bild inte säger att nyckeln är rätt.
    noise: usize,
    seen: usize,
    /// Det som var på gång är inväntat en gång, och nyckeln bedömd.
    judged: bool,
    /// Nyckeln byttes här, mitt i sändningen.
    turned: Option<i64>,
    /// Så många paket i rad har nyckeln saknats till.
    shut: usize,
    /// Felet som är sagt.
    told: Option<&'static str>,
}

/// Går det att börja avkoda här? Namnen på delarna är aldrig krypterade.
fn starts(packet: &Packet, codec: Option<Codec>) -> bool {
    let first = |byte: u8| match codec {
        Some(Codec::H264) => byte & 31 == 5,
        Some(Codec::Hevc) => (16..24).contains(&(byte >> 1 & 63)),
        _ => false,
    };
    packet.keyframe || packet.data.windows(4).any(|w| w[..3] == [0, 0, 1] && first(w[3]))
}

/// Här är huvudena öppna, och brus i en bild som inte bygger på andra ser ut att vara rätt.
fn hides_noise(codec: Option<Codec>) -> bool {
    matches!(codec, Some(Codec::Vp9 | Codec::Av1))
}

impl Before {
    /// Efter ett hopp är det en ny början, men en hel bild har fortfarande kommit.
    pub fn restart(&mut self, same: bool) {
        let old = std::mem::take(self);
        if same {
            // Var nyckeln fel där vi var bedöms den om här.
            let fine = old.told.is_none();
            (self.whole, self.judged, self.told) = (old.whole && fine, old.judged && fine, old.told);
            self.turned = old.turned.map(|_| i64::MIN);
        }
    }

    /// Ett paket går till avkodaren. Sant när det är dags att vänta in det som är på
    /// gång, för att se om det blir någon bild alls.
    pub fn takes(&mut self, packet: &Timed<Packet>, codec: Option<Codec>) -> bool {
        self.shut = 0;
        let time = packet.time.filter(|t| *t != HIDDEN as i64);
        if packet.item.lock == Lock::New {
            *self = Self { turned: time.or(Some(i64::MIN)), told: self.told, ..Self::default() };
        }
        if self.whole && self.came {
            return false;
        }
        let Some(time) = time else { return false };
        if self.key.is_none() && starts(&packet.item, codec) {
            self.key = Some(time);
        }
        if self.times.len() < MOST {
            self.times.push(time);
        }
        self.is_late() && !self.judged
    }

    /// Till det här paketet finns ingen nyckel.
    pub fn shut(&mut self, shared: &Shared, epoch: u64) {
        self.shut += 1;
        if self.shut != FEW {
            return;
        }
        let mut state = shared.lock();
        if state.epoch == epoch {
            self.told = Some(PICTURE_SHUT);
            state.tell(PICTURE_SHUT);
        }
    }

    fn is_late(&self) -> bool {
        let Some((first, last)) = self.times.first().zip(self.times.last()) else { return false };
        self.noise >= FEW || self.times.len() >= FEW && (last - self.key.unwrap_or(i64::MAX - LONG) >= LONG || last - first >= LONGER)
    }

    /// Avkodaren har lämnat en bild. Det som låg före den gick inte att avkoda. Falskt när
    /// den bara är brus och inte ska visas.
    pub fn picture(&mut self, time: i64, picture: &Picture, codec: Option<Codec>, state: &mut State) -> bool {
        if self.turned.is_some_and(|from| time < from) {
            return self.told != Some(PICTURE_WRONG); // Den är från före bytet.
        }
        let unsure = state.locks.0.is_some() && hides_noise(codec);
        self.whole |= !picture.damaged && !(unsure && picture.kind == Kind::I);
        self.seen += usize::from(!self.whole);
        self.noise += usize::from(unsure && picture.damaged && !self.whole);
        if !std::mem::replace(&mut self.came, true) && self.counted > 0 {
            let lost = self.times.iter().filter(|t| **t < time).count();
            state.stats.damaged = state.stats.damaged.saturating_sub(self.counted as u64) + lost as u64;
            self.counted = lost;
        }
        if self.whole {
            self.times = Vec::new();
            if let Some(told) = self.told.take() {
                state.mended = Some((time, told.into()));
            }
        }
        self.told != Some(PICTURE_WRONG)
    }

    /// Allt som var på gång är inväntat. Kom det ingen bild räknas paketen som skadade, och
    /// är de krypterade sägs det att nyckeln inte passar. Sant när inget mer ska avkodas.
    pub fn judge(&mut self, shared: &Shared, epoch: u64, codec: Option<Codec>) -> bool {
        if self.whole || !self.is_late() {
            return false;
        }
        let mut state = shared.lock();
        if state.epoch != epoch {
            return false;
        }
        if !self.came {
            state.stats.damaged += (self.times.len() - self.counted) as u64;
            self.counted = self.times.len();
        }
        let unsure = self.came && hides_noise(codec);
        if unsure && self.seen < FEW && !self.judged {
            return false; // Några till, för de första kan vara brus som ser helt ut.
        }
        // Är alla bilder nyckelbilder, och hela, är nyckeln rätt.
        let fine = unsure && 2 * self.noise < self.seen;
        if std::mem::replace(&mut self.judged, true) || state.locks.0.is_none() || fine {
            return false;
        }
        self.told = Some(PICTURE_WRONG);
        if self.turned.is_some() {
            state.tell(PICTURE_WRONG);
        } else {
            state.without_picture(PICTURE_WRONG.into(), Cause::Key);
        }
        // Bruset ska inte synas.
        let from = self.turned.unwrap_or(i64::MIN);
        state.pictures.retain(|p| p.0 < from);
        let over = state.locked_out;
        drop(state);
        shared.changed.notify_all();
        over
    }
}

/// Hur ett paket i Opus är packat.
fn kind(packet: &Packet) -> u8 {
    packet.data.first().map_or(0, |b| b >> 3)
}

/// Går ljudet att höra med nyckeln vi har?
#[derive(Default)]
pub(super) struct Ear {
    packets: usize,
    /// Ramar som gick att avkoda, och som inte gjorde det.
    good: usize,
    bad: usize,
    /// Opus: hur det förra paketet var packat. Det byts sällan, men i brus nästan alltid.
    kind: Option<u8>,
    judged: bool,
    wrong: bool,
    turned: bool,
    /// Så många paket i rad har nyckeln saknats till.
    shut: usize,
    /// Det senaste paketet var nog brus.
    noise: bool,
    told: Option<&'static str>,
}

impl Ear {
    /// Ett hopp, ett annat ljud eller en ny kanal.
    pub fn restart(&mut self) {
        *self = Self { told: self.told, ..Self::default() };
    }

    /// Ska paketet bli tystnad? `next` är paketen efter, om de har kommit.
    pub fn is_shut<'a>(&mut self, codec: Option<Codec>, packet: &Packet, next: impl Iterator<Item = &'a Packet>, locked: bool) -> bool {
        if packet.lock == Lock::New {
            *self = Self { turned: true, told: self.told, ..Self::default() };
        }
        // Brus i Opus går alltid att avkoda, och är starkt. Två paket i rad är lika av en slump
        // var trettioandra gång, så flera jämförs.
        let shut = packet.lock == Lock::Shut;
        let asked = codec == Some(Codec::Opus) && locked && !self.judged && !shut;
        self.noise = asked && self.kind.into_iter().chain(next.take(NEXT).map(kind)).any(|near| near != kind(packet));
        if self.noise {
            (self.kind, self.packets) = (Some(kind(packet)), self.packets + 1);
        }
        self.wrong || self.noise || shut
    }

    /// Tystnad spelas i stället. Säger varför.
    pub fn hush(&mut self, shared: &Shared) {
        if self.noise {
            self.judge(shared);
            return;
        }
        self.shut += 1;
        if !self.wrong && self.shut < FEW {
            return;
        }
        let why = if self.wrong { SOUND_WRONG } else { SOUND_SHUT };
        self.told = Some(why);
        let mut state = shared.lock();
        // Bildens fel är viktigare.
        if state.error.is_none() {
            state.tell(why);
        }
    }

    /// Avkodaren har fått ett paket, och lämnade så många hela och trasiga ramar. Sant när
    /// ljudet är brus.
    pub fn hears(&mut self, shared: &Shared, packet: &Packet, (good, bad): (usize, usize)) -> bool {
        self.shut = 0;
        if self.judged {
            if self.told.is_some() {
                shared.lock().heals(self.told.take());
            }
            return false;
        }
        self.packets += 1;
        self.kind = Some(kind(packet));
        self.good += good;
        self.bad += bad;
        self.judge(shared)
    }

    fn judge(&mut self, shared: &Shared) -> bool {
        if self.packets < ENOUGH {
            return false;
        }
        self.judged = true;
        let mut state = shared.lock();
        self.wrong = state.locks.1.is_some() && 4 * self.good < self.packets.max(self.good + self.bad);
        if !self.wrong {
            state.heals(self.told.take());
            return false;
        }
        self.told = Some(SOUND_WRONG);
        if !self.turned {
            state.without_sound(SOUND_WRONG);
        }
        drop(state);
        shared.changed.notify_all();
        true
    }
}

impl State {
    /// Säger felet, men sändningen kan bli bra igen.
    fn tell(&mut self, error: &str) {
        self.journal.add(Event::Failed(format!("{error} ({})", Cause::Key)), Instant::now());
        (self.error, self.cause) = (Some(error.into()), Some(Cause::Key));
    }

    /// Både bild och ljud är låsta, och det finns ingen nyckel att fråga efter.
    pub(super) fn shut_out(&mut self) {
        self.tell(scrambled::WHY);
        self.give_up();
    }

    fn heals(&mut self, told: Option<&str>) {
        if told.is_some() && self.error.as_deref() == told {
            (self.error, self.cause) = (None, None);
        }
    }

    /// Ljudet kommer aldrig. Syns bilden får den fortsätta. Annars är det slut.
    fn without_sound(&mut self, error: &'static str) {
        self.deaf = true;
        if self.error.is_none() {
            self.tell(error);
        }
        if !self.has_video || self.blind {
            self.give_up();
        }
    }

    /// Läsarens fel när en nyckel saknas från början. Det är borta när nästa huvud går att läsa.
    pub(super) fn header(&mut self, error: Option<&str>) {
        if self.unread.as_deref() != error {
            let old = std::mem::replace(&mut self.unread, error.map(str::to_owned));
            self.heals(old.as_deref());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn brus_i_opus_hors_inte_men_ett_byte_gor_det() {
        let packet = |kind: u8| Packet { data: vec![kind << 3], ..Packet::default() };
        let heard = |packets: &[Packet]| {
            let mut ear = Ear::default();
            packets.iter().enumerate().take(ENOUGH).filter(|(n, p)| {
                let shut = ear.is_shut(Some(Codec::Opus), p, packets[n + 1..].iter(), true);
                ear.kind = Some(kind(p));
                !shut
            }).count()
        };
        let mut seed = 1u32;
        let mut leaks = 0;
        for _ in 0..1000 {
            let noise: Vec<Packet> = (0..ENOUGH + NEXT).map(|_| {
                seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                packet((seed >> 27) as u8)
            }).collect();
            leaks += heard(&noise);
        }
        assert!(leaks <= 5, "{leaks} av 20 000 paket brus slapp fram");
        // Riktigt ljud som byter sort en gång blir tyst i några få paket.
        let real: Vec<Packet> = (0..ENOUGH + NEXT).map(|n| packet(if n < 9 { 31 } else { 27 })).collect();
        assert_eq!(heard(&real), ENOUGH - 3);
    }
}
