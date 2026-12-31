//! Takes the pulse of the channel: how evenly data arrives, how large a reserve is needed for it not
//! to stutter, and what has happened.
use super::Haul;
use super::unplayable::Role;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use crate::audio::passthrough::Kind;
use crate::video::card::{Route, trial::{Outcome, Verdict}};

/// This is how unevenly everything arrives, because sound and picture come in clumps.
const USUAL: f64 = 0.15;
/// If the time does not catch up within this long it is lost, not delayed.
const LOST: Duration = Duration::from_secs(10);
/// A longer step in the stream than this is a gap, unless just as much time passed.
const STEP: f64 = 1.5;
const REMEMBER: Duration = Duration::from_secs(300);
const RECENT: Duration = Duration::from_secs(180);
const LEAST: f64 = 0.2;
/// How close together counts as time after time, and how much we then wait for at most.
const CLOSE: Duration = Duration::from_secs(60);
const MOST_REFILL: f64 = 6.0;
const MOST: f64 = 4.0;
/// How much the speed has time to add to the reserve, in seconds per second.
const EARN: f64 = 0.03;
/// This many seconds of calm before a delay make it a one-time event.
const ONCE: f64 = 5.0;
/// How long the parts are that are compared to see whether data arrives too slowly.
const WINDOW: Duration = Duration::from_secs(3);
const EVENTS: usize = 200;

#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    Opened,
    /// What we know about the channel from last time.
    Recalled(super::memory::Memory),
    FirstPicture(Duration),
    /// Someone seeked here, in seconds, and this is how long it took until the first picture. Of that we
    /// waited this long for the server, and this many seeks before this one did not have time to show
    /// anything.
    Jumped { to: f64, took: Duration, server: Duration, unseen: usize, haul: Haul },
    /// Data ran out.
    Stalled,
    /// It went on after this long, with this many seconds in reserve.
    Resumed { after: Duration, reserve: f64 },
    Reconnected,
    /// Data arrives unevenly by this many seconds.
    Uneven(f64),
    /// We go this many seconds behind live, to avoid stalls.
    Distance(f64),
    /// Data arrives more slowly than it is played, and it will soon run out.
    TooSlow,
    /// The buffer sank: from and to this many seconds, over how long, and how long it was completely
    /// silent at the longest.
    Shrunk { from: f64, to: f64, over: Duration, silent: f64 },
    /// It did not work, but the network tries again. Only protocol, host and why.
    Again(String),
    /// A segment of a film does not exist on the server, and is skipped.
    Missing(String),
    /// Silent for too long, so we reconnect, with this many seconds left to play.
    Quiet { silent: f64, left: Option<f64> },
    /// Another quality: bits per second, height (0 when it is unknown), and whether it is better.
    Quality { rate: u64, height: u32, better: bool },
    /// The sound from a separate address could not be fetched, so the picture runs by itself.
    Apart(String),
    /// It is not possible to save on disk for seeking, so less is saved.
    Disk(String),
    /// The GPU cannot keep up with the accurate drawing, or is to try it again.
    Drawn { simply: bool },
    /// What draws the picture.
    Screen(String),
    /// Who decodes the picture, and why.
    Decoder(Route),
    /// The GPU is being tested on what is playing, or how it went.
    Trial(Option<Outcome>),
    Failed(String),
    /// A recording ended, with this many bytes, and why if it was an error.
    Recorded { bytes: u64, seconds: f64, error: Option<String> },
    /// The audio device ran out of sound this many times since last time, for this long in total. There
    /// were then this many seconds of finished sound, and this many in the stream.
    Silent { times: usize, length: Duration, ready: f64, stored: f64, margin: f64 },
    /// A track in a format we do not support, with the format's own name or number.
    Unplayable { role: Role, format: String },
    /// The next song, film or channel started by itself.
    Next,
    /// The sound is sent untouched to the amplifier, or why it no longer is.
    Passthrough { kind: Kind, why: Option<String> },
    /// The stream has no picture, not even one we cannot show.
    OnlySound,
}

/// Seconds for a seek, from which the log says what they went to.
const SLOW_SEEK: f64 = 1.0;

impl std::fmt::Display for Event {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            Self::Opened => write!(f, "opening"),
            Self::Recalled(memory) => {
                write!(f, "remembers the channel: needs {:.1} s in reserve", memory.reserve)?;
                memory.speed.map_or(Ok(()), |speed| write!(f, ", the network managed {:.1} Mbit/s", speed as f64 / 1e6))?;
                if memory.quiet > 0.0 {
                    write!(f, ", the server can be silent for {:.1} s", memory.quiet)?;
                }
                if memory.behind > 0.0 { write!(f, ", is {:.1} s behind", memory.behind) } else { Ok(()) }
            }
            Self::FirstPicture(time) => write!(f, "first picture after {} ms", time.as_millis()),
            Self::Jumped { to, took, server, unseen, haul } => {
                let (at, took, server) = (*to as u64, took.as_secs_f64(), server.as_secs_f64());
                write!(f, "seek to {}:{:02}:{:02}: first picture after {took:.2} s", at / 3600, at / 60 % 60, at % 60)?;
                write!(f, ", of which {server:.2} s waiting for the server and {:.2} s reading", (took - server).max(0.0))?;
                match unseen {
                    0 => {}
                    1 => write!(f, ". One seek before it did not have time to show anything")?,
                    more => write!(f, ". {more} seeks before it did not have time to show anything")?,
                }
                // Where the time went is only interesting when there was a lot of it.
                let (Haul { bytes, jumps, slowest, landed }, true) = (haul, took >= SLOW_SEEK) else { return Ok(()) };
                write!(f, ". It read {:.1} MB in {jumps} jumps, the slowest read took {:.2} s", *bytes as f64 / 1e6, slowest.as_secs_f64())?;
                landed.map_or(Ok(()), |landed| write!(f, " and the first packet with picture came after {:.2} s", landed.as_secs_f64()))
            }
            Self::Stalled => write!(f, "data ran out, waiting"),
            Self::Resumed { after, reserve } => {
                write!(f, "continues after {:.1} s, reserve {reserve:.1} s", after.as_secs_f64())
            }
            Self::Reconnected => write!(f, "the connection was lost and is back"),
            Self::Drawn { simply: true } => write!(f, "the GPU can't draw all pictures in time, so the picture is enlarged in a simpler way"),
            Self::Screen(way) => write!(f, "{way}"),
            Self::Drawn { simply: false } => write!(f, "the picture is drawn the careful way again"),
            Self::Uneven(time) => write!(f, "data arrives unevenly, up to {time:.1} s late"),
            Self::Distance(time) => write!(f, "slowly moves to {time:.1} s behind the broadcast, to avoid stalls"),
            Self::TooSlow => write!(f, "data arrives slower than it is played"),
            Self::Shrunk { from, to, over, silent } => {
                write!(f, "the buffer fell from {from:.1} to {to:.1} s in {:.1} s: ", over.as_secs_f64())?;
                if *silent > (from - to) * 0.6 { write!(f, "nothing arrived for {silent:.1} s") } else { write!(f, "data arrived too slowly") }
            }
            Self::Quiet { silent, left } => {
                write!(f, "silent for {silent:.1} s, so we reconnect")?;
                left.map_or(Ok(()), |left| write!(f, " with {left:.1} s left"))
            }
            Self::Again(why) => write!(f, "trying again: {why}"),
            Self::Quality { rate, height, better } => {
                let (way, why) = if *better { ("better", "the network can handle more") } else { ("lower", "the network can't keep up") };
                write!(f, "{way} quality, {:.1} Mbit/s", *rate as f64 / 1e6)?;
                if *height > 0 {
                    write!(f, " and {height} lines")?;
                }
                write!(f, ": {why}")
            }
            Self::Recorded { bytes, seconds, error } => {
                write!(f, "the recording is done: {:.1} MB, {seconds:.0} s", *bytes as f64 / 1e6)?;
                error.as_ref().map_or(Ok(()), |error| write!(f, ", but it ended early: {error}"))
            }
            Self::Missing(why) => write!(f, "a segment is missing on the server and is skipped: {why}"),
            Self::Apart(why) => write!(f, "the sound from an address of its own can't be fetched: {why}"),
            Self::Disk(why) => write!(f, "it can't be saved on disk for seeking: {why}"),
            Self::Decoder(route) => route.fmt(f),
            Self::Trial(None) => write!(f, "testing the GPU in the background"),
            Self::Trial(Some(o)) => {
                let how = match o.verdict {
                    Verdict::Good => "manages it",
                    Verdict::Slow => "too slow",
                    Verdict::Wrong => "wrong picture",
                    Verdict::Unsupported => "not supported",
                    Verdict::NoCard => "no GPU",
                    Verdict::NotNow => "did not happen",
                    Verdict::Silent => "does not answer",
                };
                write!(f, "the test of the GPU: {how}")?;
                if !o.why.is_empty() {
                    write!(f, ", {}", o.why)?;
                }
                if o.compared > 0 {
                    write!(f, ". {} pictures compared, {:.1} ms for one picture", o.compared, o.time)?;
                }
                if o.name.is_empty() { Ok(()) } else { write!(f, " ({}, {})", o.name, o.driver) }
            }
            Self::Failed(why) => write!(f, "gives up: {why}"),
            Self::Silent { times, length, ready, stored, margin } => {
                write!(f, "the audio device ran out of sound")?;
                if *times > 1 {
                    write!(f, " {times} times")?;
                }
                write!(f, " for {} ms, with {ready:.2} s of finished sound and {stored:.1} s in the buffer", length.as_millis())?;
                write!(f, ". The margin is now {:.0} ms", margin * 1000.0)
            }
            Self::Unplayable { role, format } => {
                let what = match role {
                    Role::Picture => "can't play the picture",
                    Role::Sound => "can't play a sound",
                    Role::Text => "can't show a subtitle",
                    Role::Data => "skips data",
                    Role::Unknown => "can't play an unknown track",
                };
                write!(f, "{what}: format {format}")
            }
            Self::Next => write!(f, "the next one starts"),
            Self::Passthrough { kind, why: None } => write!(f, "sends {kind} untouched to the audio output"),
            Self::Passthrough { kind, why: Some(why) } => write!(f, "does not send {kind} untouched: {why}"),
            Self::OnlySound => write!(f, "the stream has only sound"),
        }
    }
}

/// Shared, so that whoever reads can continue even after a stop.
static NUMBER: AtomicU64 = AtomicU64::new(1);

pub(crate) fn number() -> u64 {
    NUMBER.fetch_add(1, Ordering::Relaxed)
}

/// The events, with numbers that only grow. They remain after a channel change.
#[derive(Debug, Default)]
pub struct Journal {
    events: VecDeque<(u64, Duration, Event)>,
    opened: Option<Instant>,
}

impl Journal {
    pub fn open(&mut self, now: Instant) {
        self.opened = Some(now);
        self.add(Event::Opened, now);
    }

    pub fn add(&mut self, event: Event, now: Instant) {
        let number = number();
        let since = self.opened.map_or(Duration::ZERO, |opened| now.saturating_duration_since(opened));
        self.events.push_back((number, since, event));
        if self.events.len() > EVENTS {
            self.events.pop_front();
        }
    }

    /// The first event after number `after`, and when after opening.
    pub fn next(&self, after: u64) -> Option<&(u64, Duration, Event)> {
        self.events.iter().find(|e| e.0 > after)
    }
}

/// Data is behind: since when, at most, and at least towards the end.
#[derive(Debug)]
struct Late {
    since: Instant,
    most: f64,
    least: f64,
    /// The least there was during that time.
    low: f64,
    /// How late it was when it started to arrive again.
    first: f64,
    /// It arrives faster than it is played, so it is being caught up.
    catching: bool,
}

/// If there is more than this nothing is noticed, however unevenly data arrives.
const NEAR: f64 = 1.0;

/// If there is more than this, and a good deal more than the channel needs, it is not worth telling
/// that the buffer sinks. It does so all the time in an ordinary channel.
const PLENTY: f64 = 3.0;

/// How long we wait to see whether what is delayed arrives all at once.
pub const SETTLE: Duration = Duration::from_millis(50);

/// A delay that was caught up, and how long it had been calm before it.
#[derive(Debug, Clone, Copy)]
struct Delay {
    at: Instant,
    time: f64,
    calm: f64,
}

#[derive(Debug, Default)]
pub struct Pulse {
    begun: Option<Instant>,
    /// The furthest that has arrived, in seconds.
    media: Option<f64>,
    /// The clock minus the time of the stream, when data arrives at its earliest.
    early: f64,
    late: Option<Late>,
    delays: VecDeque<Delay>,
    stalls: VecDeque<Instant>,
    /// The least late in the latest windows, the newest last.
    lows: VecDeque<f64>,
    window: Option<(Instant, f64)>,
    /// How many seconds per second data arrives too slowly.
    losing: f64,
    /// When time has been lost.
    losses: VecDeque<Instant>,
    /// How far ahead of what was playing the server was, until something broke.
    given: Option<f64>,
    broken: bool,
    /// The buffer at its highest, when that was, and how long it has been silent since.
    top: Option<(Instant, f64)>,
    silent: f64,
    came: Option<Instant>,
    /// When we last said that it sank, and to what.
    sank: Option<(Instant, f64)>,
    told: f64,
    told_slow: bool,
    /// The most there has been.
    most_here: f64,
}

impl Pulse {
    /// This many seconds of the live stream never come. It is not delayed, so it says nothing about the
    /// network.
    pub fn missing(&mut self, seconds: f64) {
        self.media = self.media.map(|media| media + seconds);
        // When the sound after the gap came before the picture, it has already looked late.
        if let Some(late) = &mut self.late {
            late.most -= seconds;
            late.first -= seconds;
            late.least -= seconds;
        }
    }

    /// The stream now reaches `media`, and just before there were `here` seconds in the buffer. Gives
    /// what is worth telling.
    pub fn arrived(&mut self, media: f64, here: Option<f64>, now: Instant) -> Option<Event> {
        let wall = now.saturating_duration_since(*self.begun.get_or_insert(now)).as_secs_f64();
        let Some(last) = self.media else {
            (self.media, self.early, self.late) = (Some(media), wall - media, None);
            return None;
        };
        if media <= last && last - media <= STEP {
            return None; // The pictures do not come in order.
        }
        self.media = Some(media);
        let after = wall - media - self.early;
        if media < last || media - last > STEP && after < -USUAL {
            (self.early, self.late, self.window, self.losing) = (wall - media, None, None, 0.0);
            self.lows.clear();
            return None;
        }
        // This is how late it was just before, even if everything then came at once.
        let before = wall - last - self.early;
        let behind = after.max(0.0);
        self.early += after.min(0.0);
        let window = self.window.get_or_insert((now, behind));
        window.1 = window.1.min(behind);
        if now.saturating_duration_since(window.0) >= WINDOW {
            self.lows.push_back(window.1);
            self.lows.drain(..self.lows.len().saturating_sub(3));
            self.losing = self.trend();
            self.window = None;
        }
        if before <= USUAL && self.late.is_none() {
            return None;
        }
        let late = self.late.get_or_insert(Late { since: now, most: before, least: f64::MAX, low: f64::MAX, first: behind, catching: false });
        let age = now.saturating_duration_since(late.since);
        late.catching = late.first - behind > age.max(SETTLE).as_secs_f64();
        late.most = late.most.max(before);
        late.low = late.low.min(here.unwrap_or(f64::MAX));
        if behind <= USUAL.max(late.most * 0.2) {
            let (most, low) = (late.most, late.low);
            self.late = None;
            return self.delay(most, now).filter(|_| low < NEAR).inspect(|_| self.told = most);
        }
        if age > LOST / 2 {
            late.least = late.least.min(behind);
        }
        if age > LOST {
            self.early += late.least;
            self.lows.iter_mut().for_each(|low| *low -= late.least);
            self.late = None;
            self.losses.push_back(now);
            self.losses.retain(|t| now.saturating_duration_since(*t) < Duration::from_secs(60));
        }
        None
    }

    /// How long it was calm before a delay that ended at `now`. Much smaller delays do not count.
    fn calm(&self, time: f64, now: Instant) -> f64 {
        let last = self.delays.iter().rev().find(|d| d.time > time / 2.0).map(|d| d.at).or(self.begun);
        last.map_or(0.0, |last| (now.saturating_duration_since(last).as_secs_f64() - time).max(0.0))
    }

    /// Does data arrive too slowly, when this many seconds are left? That a server gives a head start and
    /// then lets it shrink is not an error, so it must both shrink for a long time and be almost gone.
    pub fn too_slow(&mut self, here: f64, now: Instant) -> Option<Event> {
        let most = &mut self.most_here;
        *most = most.max(here);
        let shrinks = here < *most - 0.3 && here < self.reserve().max(0.5);
        let lately = self.losses.back().is_some_and(|t| now.saturating_duration_since(*t) < LOST * 2);
        if self.told_slow || self.losses.len() < 3 || !lately || !shrinks && self.stalls.is_empty() {
            return None;
        }
        self.told_slow = true;
        Some(Event::TooSlow)
    }

    fn delay(&mut self, time: f64, now: Instant) -> Option<Event> {
        let calm = self.calm(time, now);
        self.delays.push_back(Delay { at: now, time, calm });
        self.delays.retain(|d| now.saturating_duration_since(d.at) < REMEMBER);
        let most = self.delays.iter().map(|d| d.time).fold(0.0, f64::max);
        // Not every time, only when it gets noticeably worse.
        (most > 0.5 && most > self.told * 1.5).then_some(Event::Uneven(most))
    }

    /// How far `position` is behind what may have arrived, in seconds. Unlike what is there right now it
    /// does not jump when data does.
    pub fn lead(&mut self, position: f64, now: Instant) -> Option<f64> {
        self.media?;
        let lead = now.saturating_duration_since(self.begun?).as_secs_f64() - self.early - position;
        if !self.broken {
            self.given = Some(self.given.map_or(lead, |given| given.max(lead)));
        }
        Some(lead)
    }

    /// What is there now is `here` seconds. Tells when the buffer has sunk a lot, and why. Only for what
    /// comes in one piece.
    pub fn stock(&mut self, here: f64, now: Instant) -> Option<Event> {
        self.silent = self.silent.max(self.came.map_or(0.0, |came| now.saturating_duration_since(came).as_secs_f64()));
        let (since, top) = *self.top.get_or_insert((now, here));
        if here >= top {
            (self.top, self.silent) = (Some((now, here)), 0.0);
        } else if top - here >= (top / 3.0).max(2.0) && here < PLENTY.max(self.reserve() * 1.5) {
            let event = Event::Shrunk { from: top, to: here, over: now.saturating_duration_since(since), silent: self.silent };
            (self.top, self.silent) = (Some((now, here)), 0.0);
            // The same thing over and over is said once a minute.
            let known = self.sank.is_some_and(|(at, to)| here > to - 0.5 && now.saturating_duration_since(at) < Duration::from_secs(60));
            if !known {
                self.sank = Some((now, here));
                return Some(event);
            }
        }
        None
    }

    /// Data arrived now.
    pub fn came(&mut self, now: Instant) {
        self.came = Some(now);
    }

    /// We stopped, went slower or lost the connection. What we are behind since then is not something the
    /// server gave, so it should be caught up.
    pub fn broken(&mut self) {
        self.broken = true;
    }

    /// How many seconds per second data arrives too slowly, when it does so all the time. It can be seen
    /// long before it runs out.
    pub fn losing(&self) -> f64 {
        self.losing
    }

    fn trend(&self) -> f64 {
        let [a, b, c] = self.lows.iter().copied().collect::<Vec<_>>()[..] else { return self.losing };
        let (one, two) = (b - a, c - b);
        if one.min(two) > 0.015 && one.max(two) < 2.0 * one.min(two) {
            return (c - a) / (2.0 * WINDOW.as_secs_f64());
        }
        // A single odd window says nothing about the rest.
        if self.losing > 0.0 && (c - a) / (2.0 * WINDOW.as_secs_f64()) > self.losing / 2.0 { self.losing } else { 0.0 }
    }

    /// How much the server gave from the start.
    pub fn given(&self) -> f64 {
        self.given.unwrap_or(0.0)
    }

    /// What an earlier time has shown that the channel needs.
    pub fn remember(&mut self, reserve: f64, now: Instant) {
        let delay = reserve.clamp(0.0, MOST) / 1.2;
        if delay > USUAL {
            self.delays.push_back(Delay { at: now, time: delay, calm: 0.0 });
            self.told = delay;
        }
    }

    /// Something other than the network controlled the pace, or a new connection starts.
    pub fn restart(&mut self) {
        (self.media, self.late, self.window, self.losing) = (None, None, None, 0.0);
        self.lows.clear();
        (self.top, self.silent, self.came) = (None, 0.0, None);
    }

    pub fn stalled(&mut self, now: Instant) {
        self.broken();
        self.stalls.push_back(now);
        self.stalls.retain(|t| now.saturating_duration_since(*t) < RECENT);
    }

    /// How many seconds the channel needs in reserve.
    pub fn reserve(&self) -> f64 {
        let delay = self.delays.iter().map(|d| d.time).fold(self.coming().unwrap_or(0.0), f64::max);
        (delay * 1.2).max(self.again()).min(MOST)
    }

    /// How many seconds there must be before it goes on after a stall. If it was calm for long before,
    /// the speed has time to build the rest during playback.
    pub fn refill(&self, now: Instant) -> f64 {
        let most = self.delays.iter().map(|d| d.time).fold(self.coming().unwrap_or(0.0), f64::max);
        let calm = self.delays.iter().filter(|d| d.time > most / 2.0).map(|d| d.calm);
        let coming = self.coming().filter(|time| *time > most / 2.0).map(|time| self.calm(time, now));
        let calm: Vec<f64> = calm.chain(coming).collect();
        // A single time after calm is not a pattern. Better to get going at once.
        if matches!(calm[..], [calm] if calm >= ONCE) {
            return self.again().max(self.often());
        }
        let calm = calm.into_iter().fold(f64::MAX, f64::min);
        (most * 1.2 - EARN * calm).min(MOST).max(self.again()).max(self.often())
    }

    /// What is missing right now, if it is on its way.
    fn coming(&self) -> Option<f64> {
        self.late.as_ref().filter(|l| l.catching).map(|l| l.most)
    }

    /// If it stops time after time data arrives more slowly than it is played. The time it stands still
    /// is just as long whatever we do, so then better few stalls than many.
    fn often(&self) -> f64 {
        let last = self.stalls.back();
        match self.stalls.iter().filter(|t| last.is_some_and(|last| last.saturating_duration_since(**t) < CLOSE)).count() {
            0..=3 => 0.0,
            4 => 3.0,
            _ => MOST_REFILL,
        }
    }

    fn again(&self) -> f64 {
        match self.stalls.len() {
            0 | 1 => LEAST,
            2 => 0.5,
            3 => 1.0,
            _ => 2.0,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A live stream at 25 pictures per second, where `arrives` says when each picture comes.
    fn play(pulse: &mut Pulse, seconds: f64, arrives: impl Fn(f64) -> f64) -> Vec<Event> {
        let start = Instant::now();
        let frames = (seconds * 25.0) as usize;
        let times = (0..frames).map(|n| n as f64 / 25.0);
        times.filter_map(|t| pulse.arrived(t, Some(0.0), start + Duration::from_secs_f64(arrives(t)))).collect()
    }

    #[test]
    fn jamn_kanal_behover_ingen_extra_reserv() {
        let mut pulse = Pulse::default();
        // Two seconds at once at the start, then at an even pace.
        assert_eq!(play(&mut pulse, 60.0, |t| (t - 2.0).max(0.0)), []);
        assert_eq!(pulse.reserve(), LEAST);
    }

    #[test]
    fn ojamn_kanal_far_storre_reserv() {
        let mut pulse = Pulse::default();
        // Every ten seconds nothing comes for 1.5 s, and then everything at once.
        let events = play(&mut pulse, 60.0, |t| if t % 10.0 > 8.0 && t % 10.0 < 9.5 { t - t % 10.0 + 9.5 } else { t });
        assert_eq!(events.len(), 1, "sägs en gång: {events:?}");
        assert!((1.6..2.0).contains(&pulse.reserve()), "{}", pulse.reserve());
    }

    #[test]
    fn det_som_kommer_ikapp_raknas_genast() {
        let start = Instant::now();
        // Silent for two seconds. Then everything comes ten times as fast, or at the usual pace.
        for (speed, wanted) in [(10.0, 2.4), (1.0, LEAST)] {
            let mut pulse = Pulse::default();
            play(&mut pulse, 5.0, |t| t);
            for n in 1..=6 {
                let t = f64::from(n) * 0.04;
                pulse.arrived(4.96 + t * speed, None, start + Duration::from_secs_f64(6.96 + t));
            }
            assert!((pulse.reserve() - wanted).abs() < 0.1, "{speed}: {}", pulse.reserve());
            let now = start + Duration::from_secs_f64(7.2);
            assert!(pulse.refill(now) <= pulse.reserve(), "{} {}", pulse.refill(now), pulse.reserve());
        }
    }

    #[test]
    fn efter_lang_ro_racker_det_som_finns() {
        let start = Instant::now();
        let hiccup = |t: f64| if t % 40.0 > 38.0 { t - t % 40.0 + 40.0 } else { t };
        let mut pulse = Pulse::default();
        play(&mut pulse, 41.0, hiccup);
        let now = start + Duration::from_secs(41);
        assert!(pulse.reserve() > 2.3 && pulse.refill(now) == LEAST, "{} {}", pulse.reserve(), pulse.refill(now));
        // The second time we know more.
        let mut pulse = Pulse::default();
        play(&mut pulse, 81.0, hiccup);
        assert!((1.0..1.5).contains(&pulse.refill(start + Duration::from_secs(81))), "{}", pulse.refill(now));
        // Closer together than this there is no time to build it.
        let mut pulse = Pulse::default();
        play(&mut pulse, 41.0, |t| if t % 4.0 > 2.0 { t - t % 4.0 + 4.0 } else { t });
        assert!(pulse.refill(now) > 2.3, "{}", pulse.refill(now));
    }

    #[test]
    fn ett_stycke_som_forsvann_ar_inte_forsenat() {
        for told in [false, true] {
            let (mut pulse, start) = (Pulse::default(), Instant::now());
            play(&mut pulse, 5.0, |t| t);
            if told {
                pulse.missing(1.0);
            }
            (0..25).for_each(|n| _ = pulse.arrived(6.0 + f64::from(n) * 0.04, Some(0.0), start + Duration::from_secs_f64(6.0 + f64::from(n) * 0.04)));
            assert_eq!(pulse.reserve() == LEAST, told, "{}", pulse.reserve());
        }
    }

    #[test]
    fn ett_stycke_som_forst_sag_forsenat_ut() {
        let (mut pulse, start) = (Pulse::default(), Instant::now());
        let at = |s: f64| start + Duration::from_secs_f64(s);
        play(&mut pulse, 5.0, |t| t);
        // The sound is here but not the picture, so the stream reaches only a little further.
        pulse.arrived(5.1, Some(0.0), at(6.0));
        pulse.missing(0.9);
        (0..50).for_each(|n| _ = pulse.arrived(6.0 + f64::from(n) * 0.04, Some(0.0), at(6.02 + f64::from(n) * 0.04)));
        assert!(pulse.reserve() < 0.3, "{}", pulse.reserve());
    }

    #[test]
    fn forlorad_tid_ar_inte_ojamnhet() {
        let mut pulse = Pulse::default();
        // The server stands still for five seconds and then continues where it was.
        assert_eq!(play(&mut pulse, 60.0, |t| if t > 20.0 { t + 5.0 } else { t }), []);
        assert_eq!(pulse.reserve(), LEAST);
    }

    #[test]
    fn lite_for_langsamt_syns_tidigt() {
        for (speed, wanted) in [(1.0, 0.0), (0.97, 0.03), (0.99, 0.01)] {
            let mut pulse = Pulse::default();
            play(&mut pulse, 14.0, |t| t / speed + (t * 7.0).sin().abs() * 0.05);
            assert!((pulse.losing() - wanted).abs() < 0.004, "{speed}: {}", pulse.losing());
        }
        let mut pulse = Pulse::default();
        play(&mut pulse, 40.0, |t| if t % 10.0 > 8.0 && t % 10.0 < 9.5 { t - t % 10.0 + 9.5 } else { t });
        assert_eq!(pulse.losing(), 0.0);
    }

    #[test]
    fn for_langsamt_nat_sags_en_gang_och_bara_nar_det_tar_slut() {
        // How much ahead the server gave, and how fast it goes after that.
        for (lead, speed, wanted) in [(5.0, 0.9, 1), (30.0, 0.9, 0), (2.0, 1.0, 0)] {
            let (mut pulse, start, mut told) = (Pulse::default(), Instant::now(), 0);
            for n in 0..1300 {
                let wall = f64::from(n) * 0.04;
                let now = start + Duration::from_secs_f64(wall);
                let media = lead + wall * speed;
                pulse.arrived(media, None, now);
                told += u32::from(pulse.too_slow((media - wall).max(0.0), now).is_some());
            }
            assert_eq!(told, wanted, "{lead} {speed}");
        }
    }

    /// A real channel: the time, and the buffer then (25 December 2026). Before 5 s it is assumed.
    const REAL: [(f64, f64); 12] = [(0.0, 1.5), (2.2, -0.3), (2.3, 5.0), (5.0, 13.3), (10.0, 12.8), (15.0, 8.2),
        (20.0, 9.0), (25.0, 8.4), (30.0, 9.0), (36.0, 9.5), (41.0, 9.8), (51.0, 10.3)];

    #[test]
    fn en_riktig_kanal_med_stort_forrad_ger_inget_larm() {
        let (mut pulse, start) = (Pulse::default(), Instant::now());
        let (mut events, mut front) = (Vec::new(), 0.0);
        for n in 0..2550 {
            let wall = f64::from(n) * 0.02;
            let next = REAL.iter().position(|p| p.0 > wall).unwrap_or(REAL.len() - 1);
            let (a, b) = (REAL[next - 1], REAL[next]);
            let media = wall + a.1 + (b.1 - a.1) * (wall - a.0) / (b.0 - a.0);
            let now = start + Duration::from_secs_f64(wall);
            events.extend(pulse.stock(front - wall, now));
            if media >= front + 0.04 {
                events.extend(pulse.arrived(media, Some(front - wall + 1.5), now));
                front = media;
                pulse.came(now);
                events.extend(pulse.stock(front - wall, now));
                events.extend(pulse.too_slow(front - wall, now));
            }
        }
        // It sank from 13 to 8 s, but 8 s is plenty.
        assert!(events.is_empty(), "{events:?}");
        let at = |s| start + Duration::from_secs(60u64 + s);
        assert_eq!(pulse.stock(6.0, at(0)), None);
        let event = pulse.stock(2.5, at(4)).unwrap();
        assert!(matches!(event, Event::Shrunk { from, .. } if from > 12.0), "{event:?}");
    }

    #[test]
    fn det_syns_varfor_forradet_sjonk() {
        let (mut pulse, start) = (Pulse::default(), Instant::now());
        let after = |s: f64| start + Duration::from_secs_f64(s);
        pulse.came(start);
        assert_eq!(pulse.stock(4.5, start), None);
        assert_eq!(pulse.stock(3.5, after(2.0)), None);
        let event = pulse.stock(2.4, after(3.0)).unwrap();
        assert_eq!(event.to_string(), "the buffer fell from 4.5 to 2.4 s in 3.0 s: nothing arrived for 3.0 s");
        assert_eq!(pulse.stock(2.3, after(3.1)), None);
    }

    #[test]
    fn varje_nytt_stopp_ger_mer_reserv() {
        let (mut pulse, start) = (Pulse::default(), Instant::now());
        let mut last = 0.0;
        for n in 1..=4 {
            pulse.stalled(start + Duration::from_secs(n * 10));
            assert!(pulse.reserve() > last);
            last = pulse.reserve();
        }
        pulse.stalled(start + Duration::from_secs(1000));
        assert_eq!(pulse.reserve(), LEAST, "gamla stopp glöms");
        // Close together: better one longer stall than many short ones.
        for (n, wanted) in [(1, 0.5), (2, 1.0), (3, 3.0), (4, 6.0), (5, 6.0)] {
            let now = start + Duration::from_secs(1000 + n * 6);
            pulse.stalled(now);
            assert_eq!(pulse.refill(now), wanted, "{n}");
        }
    }

    #[test]
    fn loggen_har_nummer_och_en_grans() {
        let (mut journal, now) = (Journal::default(), Instant::now());
        journal.open(now);
        let first = journal.next(0).unwrap().clone();
        assert_eq!((first.2, journal.next(first.0)), (Event::Opened, None));
        (0..500).for_each(|_| journal.add(Event::Stalled, now));
        assert!(journal.events.len() == EVENTS && journal.next(0).unwrap().0 >= first.0 + 301);
    }
}
