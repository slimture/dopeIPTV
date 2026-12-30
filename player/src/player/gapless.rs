//! Song after song without a gap. The next one is opened before the previous one ends and is read
//! into the same stream, so that the audio device never notices the splice. The times in the queue go
//! on, and `base` is what must be subtracted to get the time in the song.
//!
//! If they cannot be spliced, because there is picture in one of them or it is a live stream, the
//! change is made in the usual way when the previous one ends.
use super::pulse::Event;
use super::{Join, Player, Poll, SECOND, Shared, Source, State, can_show, decoder, songs::Songs};
use crate::demux::{Demuxer, Packet, Track, auto::Auto, chapters::Chapter, keys::Keys, scrambled};
use crate::net::{cancel::Cancel, http::{Notes, Trouble}, patience::Supply};
use std::collections::VecDeque;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::{Duration, Instant};

/// How long before the end the next one is opened.
const EARLY: i64 = 10 * SECOND;
/// How often it is checked whether it is time.
pub const NAP: Duration = Duration::from_millis(100);

/// Opens what should be played next. Can be called several times.
pub type Opener = Arc<dyn Fn() -> Result<Source, String> + Send + Sync>;

/// What the reader has for a song, film or channel.
pub(super) struct Item {
    pub input: Source,
    pub length: Option<u64>,
    pub demuxer: Option<Auto>,
    /// Text and other sounds, until the picture has shown how the times should be counted.
    pub waiting: VecDeque<Packet>,
    pub latest: Option<i64>,
    pub counted: usize,
    pub join: Join,
    pub video: Option<u32>,
    /// Separate sound and text that we have asked for.
    pub asked: (Option<usize>, Option<usize>),
    pub keys: Keys,
    /// Everything has been read, and the tracks of the list have been announced.
    pub end: bool,
    pub told: bool,
    /// It is to be spliced onto the previous one, and we do not know yet whether that works.
    pub entering: bool,
    /// The picture should be neither fetched, decoded nor shown.
    pub only_sound: bool,
    pub scrambled: scrambled::Wait,
    pub seam: Seam,
    pub growth: super::growth::Growth,
}

/// Where in the queue the song is.
#[derive(Default)]
pub(super) struct Seam {
    /// The previous one lasts to here. The first time ends up there.
    from: Option<i64>,
    pub base: i64,
    /// The sound that has been read lasts to here, and the time of the latest packet.
    until: Option<(i64, i64)>,
}

impl Item {
    pub fn new(shared: &Shared, mut input: Source) -> Self {
        let mut join = Join::new(matches!(input, Source::Net(_)));
        join.smooth = matches!(input, Source::Stream(_) | Source::Pipe(..));
        let length = input.length();
        let settled = !input.is_fresh();
        let only_sound = !shared.video.load(Ordering::Relaxed);
        if let Source::Net(feed) = &mut input {
            feed.only_sound(only_sound);
            feed.prefer(&shared.wishes.lock().unwrap_or_else(|e| e.into_inner()).audio);
        }
        let keys = shared.keys.lock().unwrap_or_else(|e| e.into_inner()).within(&input.vault());
        Self {
            input, length, demuxer: None, waiting: VecDeque::new(), latest: None, counted: 0, join, video: None, asked: (None, None), keys,
            end: false, told: false, entering: false, only_sound, scrambled: scrambled::Wait::default(), seam: Seam::default(),
            growth: super::growth::Growth::new(length, settled),
        }
    }

    /// Is what has been read enough to say whether it can be spliced? Then the answer.
    pub fn fits(&self) -> Option<bool> {
        let tracks = self.demuxer.as_ref().map_or(&[][..], |d| d.tracks());
        let broken = self.demuxer.as_ref().is_some_and(|d| d.error().is_some());
        if tracks.is_empty() && !self.end && !broken {
            return None;
        }
        let live = matches!(&self.input, Source::Net(feed) if feed.is_live() || feed.is_list());
        let has = |can: fn(crate::demux::Codec) -> bool| tracks.iter().any(|t| can(t.codec));
        Some(!broken && !live && has(decoder::can_play) && (self.only_sound || !has(can_show)))
    }

    /// It belongs to what is playing from now on.
    pub fn enter(&mut self, from: i64) {
        (self.entering, self.seam.from, self.latest) = (false, Some(from), Some(from));
    }

    pub fn ends(&self) -> Option<i64> {
        self.seam.until.map(|u| u.0)
    }
}

impl Seam {

    /// From the time in the song to the time in the queue. The first one ends up where the previous one
    /// ended.
    pub fn place(&mut self, time: Option<i64>) -> Option<i64> {
        if let (Some(time), Some(from)) = (time, self.from) {
            (self.base, self.from) = (from - time, None);
        }
        time.map(|t| t + self.base)
    }

    /// The difference, when it is known.
    pub fn known(&self) -> Option<i64> {
        self.from.is_none().then_some(self.base)
    }

    /// An audio packet has been read.
    pub fn sound(&mut self, time: Option<i64>, packet: &Packet) {
        let Some(time) = time else { return };
        let before = self.until.map_or(0, |u| time - u.1).clamp(0, SECOND);
        let cut = (packet.trim_end / 100_000 * 9).min(SECOND as u64) as i64;
        self.until = Some((time + packet.duration.map_or(before, |d| d.min(10 * SECOND as u64) as i64) - cut, time));
    }
}

/// The song that is heard while the next one is already being read.
pub(super) struct Leaving {
    /// From this time in the queue the next one is heard.
    until: i64,
    base: i64,
    next: Opener,
    duration: Option<i64>,
    can_seek: bool,
    chapters: Vec<Chapter>,
    tracks: Vec<Track>,
    audio_track: Option<u32>,
    container: Option<&'static str>,
    songs: Songs,
    net: bool,
    supply: Option<Supply>,
    trouble: Option<Trouble>,
    notes: Option<Notes>,
}

#[derive(Default)]
pub(super) struct Queue {
    next: Option<Opener>,
    /// It has to wait until this one is over.
    alone: bool,
    /// The reader has opened the next one but not spliced it yet.
    pub joining: bool,
    /// The reader should go back to the song that is heard.
    pub undo: bool,
    pub leaving: Option<Leaving>,
    base: i64,
    /// The next packet is the first one in a song.
    pub begins: bool,
    /// For those that have been spliced on: the one that is heard, and the one being read.
    cancels: Vec<Option<Cancel>>,
    /// How many times it has moved on to the next one by itself.
    passed: u64,
}

impl Queue {
    pub fn cancel(&mut self) {
        self.cancels.drain(..).flatten().for_each(|c| c.cancel());
    }
}

impl State {
    /// The next song, if it is time to open it and it may be possible to splice.
    pub(super) fn due(&self, ends: Option<i64>) -> Option<Opener> {
        let q = &self.queue;
        let whole = self.has_audio && !self.has_video && !self.live && !self.gave_up;
        if q.alone || q.leaving.is_some() || !whole || self.repeat.is_some() || self.tap.is_some() {
            return None;
        }
        let left = ends.zip(self.clock.now(Instant::now())).map(|(end, now)| end - now as i64);
        q.next.clone().filter(|_| left.is_none_or(|left| left < EARLY))
    }

    pub(super) fn is_joining(&self) -> bool {
        self.queue.joining
    }

    pub(super) fn has_next(&self) -> bool {
        self.queue.next.is_some()
    }

    /// The reader has opened the next one. Whoever changes or closes must be able to cancel it.
    pub(super) fn joins(&mut self, cancel: Option<Cancel>) {
        self.queue.joining = true;
        self.queue.cancels.push(cancel);
    }

    /// It cannot be spliced, and has to come afterwards.
    pub(super) fn waits(&mut self) {
        self.queue.alone = true;
        if std::mem::take(&mut self.queue.joining) && let Some(cancel) = self.queue.cancels.pop().flatten() {
            cancel.cancel();
        }
    }

    /// From here the next song is read. Gives the position in the queue, or none when someone got there
    /// first.
    pub(super) fn enter(&mut self, input: &Source, ends: Option<i64>) -> Option<i64> {
        let until = ends.or(self.fronts[1])?;
        if self.queue.leaving.is_some() {
            return None;
        }
        let next = self.queue.next.take()?;
        self.note(super::Young::Write);
        let songs = self.songs.next(until);
        self.queue.leaving = Some(Leaving {
            until, base: self.queue.base, next, songs,
            duration: self.duration.take(),
            can_seek: std::mem::take(&mut self.can_seek),
            chapters: std::mem::take(&mut self.chapters),
            tracks: std::mem::take(&mut self.tracks),
            audio_track: self.audio_track.take(),
            container: self.measured.container.take(),
            net: self.net,
            supply: self.supply.take(),
            trouble: self.trouble.take(),
            notes: self.notes.take(),
        });
        (self.queue.joining, self.queue.begins, self.queue.base) = (false, true, until);
        (self.sounds, self.window) = (Vec::new(), None);
        // If it was already silent the sound is woken again.
        (self.read, self.audio_done) = (false, false);
        self.audio_pick = Default::default();
        self.net = matches!(input, Source::Net(_));
        (self.supply, self.trouble, self.notes) = match input {
            Source::Net(feed) => (Some(feed.supply()), Some(feed.trouble()), Some(feed.notes())),
            _ => (None, None, None),
        };
        self.pulse.restart();
        Some(until)
    }

    /// The first time in the song is known.
    pub(super) fn based(&mut self, base: i64) {
        self.queue.base = base;
    }

    /// Is the new one heard now? Then the old one is forgotten.
    pub(super) fn cross(&mut self, now: Instant) {
        let q = &mut self.queue;
        if q.leaving.as_ref().zip(self.clock.now(now)).is_none_or(|(l, time)| time < l.until as f64) {
            return;
        }
        q.leaving = None;
        q.passed += 1;
        let old = q.cancels.len().saturating_sub(1);
        q.cancels.drain(..old);
        self.forget_trial();
        self.journal.add(Event::Next, now);
    }

    /// Back to the song that is heard, for the reader. What has been read of the next one must already be
    /// gone from the queue.
    fn restore(&mut self) {
        if let Some(old) = self.queue.leaving.take() {
            (self.duration, self.can_seek, self.chapters) = (old.duration, old.can_seek, old.chapters);
            (self.tracks, self.audio_track, self.measured.container) = (old.tracks, old.audio_track, old.container);
            (self.sounds, self.songs, self.queue.base) = (Vec::new(), old.songs, old.base);
            (self.net, self.supply, self.trouble, self.notes) = (old.net, old.supply, old.trouble, old.notes);
            self.describe();
            self.queue.next.get_or_insert(old.next);
        } else if !self.queue.joining {
            return;
        }
        (self.queue.joining, self.queue.undo, self.queue.begins, self.read) = (false, true, false, true);
        if let Some(cancel) = self.queue.cancels.pop().flatten() {
            cancel.cancel();
        }
    }

    /// Undoes the splice, if it is not too late.
    pub(super) fn unjoin(&mut self) {
        if self.queue.leaving.is_some() {
            let at = if self.queue.begins { Some(self.audio.len()) } else { self.audio.iter().position(|p| p.begins) };
            let Some(at) = at else { return };
            self.audio.truncate(at);
            self.audio_bytes = self.audio.iter().map(|p| p.item.data.len()).sum();
            self.spare.clear();
        }
        self.restore();
    }

    /// Before a seek: the song that is heard is the one that is read, and the queue gets its times.
    pub(super) fn settle(&mut self) {
        self.restore();
        let base = std::mem::take(&mut self.queue.base);
        self.songs.shift(base);
    }

    /// Where in the queue the next song starts, as long as it is not heard.
    pub(super) fn crossing(&self) -> Option<i64> {
        self.queue.leaving.as_ref().map(|l| l.until)
    }

    /// From the time in the queue to the time in the song that is heard.
    pub(super) fn local(&self) -> i64 {
        self.queue.leaving.as_ref().map_or(self.queue.base, |l| l.base)
    }

    pub(super) fn heard_duration(&self) -> Option<i64> {
        self.queue.leaving.as_ref().map_or(self.duration, |l| l.duration)
    }

    pub(super) fn heard_can_seek(&self) -> bool {
        self.queue.leaving.as_ref().map_or(self.can_seek, |l| l.can_seek)
    }

    pub(super) fn heard_chapters(&self) -> &[Chapter] {
        self.queue.leaving.as_ref().map_or(&self.chapters, |l| &l.chapters)
    }

    /// The tracks, and which of the sounds is playing.
    pub(super) fn heard_tracks(&self) -> (&[Track], Option<u32>) {
        self.queue.leaving.as_ref().map_or((&self.tracks, self.coming.or(self.audio_track)), |l| (&l.tracks, l.audio_track))
    }

    pub(super) fn heard_container(&self) -> Option<&'static str> {
        self.queue.leaving.as_ref().map_or(self.measured.container, |l| l.container)
    }
}

impl Player {
    /// What should be played when this ends, instead of what was said before. Music continues without a
    /// gap. Everything else is changed as with `change`, by `poll`. Forgotten at `change`.
    pub fn queue(&self, next: Option<Opener>) {
        let mut state = self.shared.lock();
        state.unjoin();
        (state.queue.next, state.queue.alone) = (next, false);
        drop(state);
        self.shared.changed.notify_all();
    }

    /// Is anything waiting for this to end?
    pub fn has_next(&self) -> bool {
        self.shared.lock().has_next()
    }

    /// How many times it has moved on to the next one by itself since `change`.
    pub fn passed(&self) -> u64 {
        let mut state = self.shared.lock();
        state.cross(Instant::now());
        state.queue.passed
    }

    /// Everything is over: is anything waiting?
    pub(super) fn go_on(&self) -> Option<Poll> {
        let mut state = self.shared.lock();
        let next = state.queue.next.take()?;
        let passed = state.queue.passed + 1;
        drop(state);
        match next() {
            Ok(input) => {
                self.change(input);
                let mut state = self.shared.lock();
                state.queue.passed = passed;
                state.journal.add(Event::Next, Instant::now());
                Some(Poll::Wait(Duration::ZERO))
            }
            Err(error) => {
                let mut state = self.shared.lock();
                state.journal.add(Event::Failed(error.clone()), Instant::now());
                (state.error, state.gave_up) = (Some(error), true);
                None
            }
        }
    }
}
