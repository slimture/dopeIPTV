//! Encrypted picture or encrypted sound where the key is wrong or missing. Often it only shows in
//! that the decoder never gets anything whole out: the key exists and has the right name, but what
//! comes out is noise.
use super::pulse::Event;
use super::{HIDDEN, SECOND, Shared, State, Timed};
use crate::demux::{Codec, Lock, Packet, scrambled};
use crate::net::Cause;
use crate::video::{Kind, Picture};
use std::time::Instant;

const PICTURE_WRONG: &str = "the picture is encrypted and the key does not fit";
const PICTURE_SHUT: &str = "the picture is encrypted and the new key is missing";
const SOUND_WRONG: &str = "the sound is encrypted and the key does not fit";
const SOUND_SHUT: &str = "the sound is encrypted and the new key is missing";

/// This long a stretch of the stream must have gone to the decoder without a picture having come.
const LONG: i64 = 2 * SECOND;
/// And this long when no picture to start at has been seen.
const LONGER: i64 = 10 * SECOND;
const FEW: usize = 10;
/// No more times than this are saved. By that point the picture has been gone for several minutes.
const MOST: usize = 20_000;
/// How many packets of sound are enough to judge the key.
const ENOUGH: usize = 20;
/// And how many packets ahead each packet is compared with.
const NEXT: usize = 2;

/// The packets before the first picture.
#[derive(Default)]
pub(super) struct Before {
    times: Vec<i64>,
    /// Where the first picture that can be started at was.
    key: Option<i64>,
    /// This many are already counted as damaged.
    counted: usize,
    /// A picture has come, and a whole one.
    came: bool,
    whole: bool,
    /// Damaged pictures, and all, when a whole picture does not say that the key is right.
    noise: usize,
    seen: usize,
    /// What was in progress has been waited for once, and the key judged.
    judged: bool,
    /// The key was changed here, in the middle of the broadcast.
    turned: Option<i64>,
    /// The key has been missing for this many packets in a row.
    shut: usize,
    /// The error that has been reported.
    told: Option<&'static str>,
}

/// Can decoding start here? The names of the parts are never encrypted.
fn starts(packet: &Packet, codec: Option<Codec>) -> bool {
    let first = |byte: u8| match codec {
        Some(Codec::H264) => byte & 31 == 5,
        Some(Codec::Hevc) => (16..24).contains(&(byte >> 1 & 63)),
        _ => false,
    };
    packet.keyframe || packet.data.windows(4).any(|w| w[..3] == [0, 0, 1] && first(w[3]))
}

/// Here the headers are open, and noise in a picture that does not build on others looks right.
fn hides_noise(codec: Option<Codec>) -> bool {
    matches!(codec, Some(Codec::Vp9 | Codec::Av1))
}

impl Before {
    /// After a seek it is a new start, but a whole picture has still come.
    pub fn restart(&mut self, same: bool) {
        let old = std::mem::take(self);
        if same {
            // If the key was wrong where we were it is judged again here.
            let fine = old.told.is_none();
            (self.whole, self.judged, self.told) = (old.whole && fine, old.judged && fine, old.told);
            self.turned = old.turned.map(|_| i64::MIN);
        }
    }

    /// A packet goes to the decoder. True when it is time to wait for what is in progress, to see whether
    /// there will be any picture at all.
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

    /// There is no key for this packet.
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

    /// The decoder has delivered a picture. What was before it could not be decoded. False when it is
    /// only noise and should not be shown.
    pub fn picture(&mut self, time: i64, picture: &Picture, codec: Option<Codec>, state: &mut State) -> bool {
        if self.turned.is_some_and(|from| time < from) {
            return self.told != Some(PICTURE_WRONG); // It is from before the change.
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

    /// Everything that was in progress has been waited for. If no picture came the packets are counted as
    /// damaged, and if they are encrypted it is reported that the key does not fit. True when nothing
    /// more should be decoded.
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
            return false; // A few more, because the first ones can be noise that looks whole.
        }
        // If all pictures are key frames, and whole, the key is right.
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
        // The noise should not be visible.
        let from = self.turned.unwrap_or(i64::MIN);
        state.pictures.retain(|p| p.0 < from);
        let over = state.locked_out;
        drop(state);
        shared.changed.notify_all();
        over
    }
}

/// How a packet in Opus is packed.
fn kind(packet: &Packet) -> u8 {
    packet.data.first().map_or(0, |b| b >> 3)
}

/// Can the sound be heard with the key we have?
#[derive(Default)]
pub(super) struct Ear {
    packets: usize,
    /// Frames that could be decoded, and those that could not.
    good: usize,
    bad: usize,
    /// Opus: how the previous packet was packed. It changes rarely, but in noise almost always.
    kind: Option<u8>,
    judged: bool,
    wrong: bool,
    turned: bool,
    /// The key has been missing for this many packets in a row.
    shut: usize,
    /// The latest packet was probably noise.
    noise: bool,
    told: Option<&'static str>,
}

impl Ear {
    /// A seek, another sound track or a new channel.
    pub fn restart(&mut self) {
        *self = Self { told: self.told, ..Self::default() };
    }

    /// Should the packet become silence? `next` is the packets after it, if they have arrived.
    pub fn is_shut<'a>(&mut self, codec: Option<Codec>, packet: &Packet, next: impl Iterator<Item = &'a Packet>, locked: bool) -> bool {
        if packet.lock == Lock::New {
            *self = Self { turned: true, told: self.told, ..Self::default() };
        }
        // Noise in Opus can always be decoded, and is loud. Two packets in a row are alike by chance one
        // time in thirty-two, so several are compared.
        let shut = packet.lock == Lock::Shut;
        let asked = codec == Some(Codec::Opus) && locked && !self.judged && !shut;
        self.noise = asked && self.kind.into_iter().chain(next.take(NEXT).map(kind)).any(|near| near != kind(packet));
        if self.noise {
            (self.kind, self.packets) = (Some(kind(packet)), self.packets + 1);
        }
        self.wrong || self.noise || shut
    }

    /// Silence is played instead. Says why.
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
        // The picture's error is more important.
        if state.error.is_none() {
            state.tell(why);
        }
    }

    /// The decoder has been given a packet, and delivered this many whole and broken frames. True when
    /// the sound is noise.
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
    /// Reports the error, but the broadcast can become good again.
    fn tell(&mut self, error: &str) {
        self.journal.add(Event::Failed(format!("{error} ({})", Cause::Key)), Instant::now());
        (self.error, self.cause) = (Some(error.into()), Some(Cause::Key));
    }

    /// Both picture and sound are encrypted, and there is no key to ask for.
    pub(super) fn shut_out(&mut self) {
        self.tell(scrambled::WHY);
        self.give_up();
    }

    fn heals(&mut self, told: Option<&str>) {
        if told.is_some() && self.error.as_deref() == told {
            (self.error, self.cause) = (None, None);
        }
    }

    /// The sound never comes. If the picture is visible it may continue. Otherwise it is over.
    fn without_sound(&mut self, error: &'static str) {
        self.deaf = true;
        if self.error.is_none() {
            self.tell(error);
        }
        if !self.has_video || self.blind {
            self.give_up();
        }
    }

    /// The reader's error when a key is missing from the start. It is gone when the next header can be
    /// read.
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
        // Real sound that changes kind once becomes silent for just a few packets.
        let real: Vec<Packet> = (0..ENOUGH + NEXT).map(|n| packet(if n < 9 { 31 } else { 27 })).collect();
        assert_eq!(heard(&real), ENOUGH - 3);
    }
}
