//! What is set during playback: offset of sound and text, seeking, one picture at a time and
//! repeating between two times.
use super::{EARLY, Event, Factor, Haul, Hop, Player, Poll, SECOND, State, ticks};
use crate::audio::stretch::{FASTEST, SLOWEST};
use std::time::{Duration, Instant};

/// How much sound and text can be offset.
pub const MOST_DELAY: f64 = 60.0;
pub const MOST_SOUND_DELAY: f64 = 10.0;

/// Applies even after a channel change.
#[derive(Debug, Clone, Copy, Default)]
pub(super) struct Settings {
    /// How much later than in the file.
    pub sound_delay: i64,
    pub text_delay: i64,
    /// The sound has been moved at some point, so picture and clock can be far apart.
    pub moved: bool,
    /// We may not fall further behind live than this.
    pub most_behind: Option<f64>,
    /// Equally loud songs or albums.
    pub even: Option<super::Even>,
    /// Only forced subtitles are chosen by themselves.
    pub only_forced: bool,
}

/// A and B. Without B the end applies.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(super) struct Repeat {
    from: i64,
    to: Option<i64>,
    /// We have been before B. Someone who has seeked past B may stay there.
    inside: bool,
}

impl State {
    /// The picture's time minus the clock's. The clock follows the sound.
    pub(super) fn apart_by(&self) -> i64 {
        if self.has_audio && self.has_video { self.set.sound_delay } else { 0 }
    }

    /// The picture's time right now.
    pub(super) fn time(&self, now: Instant) -> Option<f64> {
        self.clock.now(now).map(|t| t + self.apart_by() as f64)
    }

    pub(super) fn set_time(&mut self, time: i64, now: Instant) {
        self.clock.set((time - self.apart_by()) as f64, now);
    }

    /// Seeks to the picture that is visible at `time`. False when it is not possible.
    pub(super) fn jump(&mut self, time: i64) -> bool {
        if !self.heard_can_seek() {
            return false;
        }
        self.settle();
        let (from, to) = self.window.unwrap_or((0, self.duration.unwrap_or(i64::MAX)));
        let time = time.min(to).max(from);
        self.epoch += 1;
        self.sound_epoch += 1;
        self.seek = Some(time);
        self.from = Some(time);
        self.empty().discard();
        self.have = None;
        self.texts.seek();
        self.captions.seek();
        (self.read, self.video_done, self.audio_done) = (false, false, false);
        (self.origin, self.foreign, self.silent_since, self.leap) = (None, None, None, None);
        (self.steps, self.stepped, self.earlier) = (0, false, None);
        self.clock.clear();
        self.measured.restart();
        self.pulse.restart();
        self.distance.rest();
        self.fronts = [None; 2];
        self.reel.clear();
        self.glimpse = None;
        (self.stalled, self.filling, self.taken) = (None, None, None);
        (self.total, self.first) = (0, None);
        // Until the first picture is shown this is where we are.
        let now = Instant::now();
        self.set_time(time, now);
        self.clock.stop(now);
        true
    }

    /// Takes the next picture from the queue, when it is time to show it.
    pub(super) fn show_next(&mut self) -> Poll {
        let Some((time, picture)) = self.pictures.pop_front() else { return Poll::Wait(Duration::ZERO) };
        let shown = self.earlier.take().unwrap_or(time);
        self.apart = self.shown.map_or(0, |last| shown - last);
        self.shown = Some(shown);
        self.mend(time);
        Poll::Show(picture)
    }

    /// One picture forward while paused.
    pub(super) fn step(&mut self, now: Instant) -> Option<Poll> {
        if self.steps == 0 {
            return None;
        }
        let time = self.pictures.front()?.0;
        self.steps -= 1;
        self.stepped = true;
        self.set_time(time, now);
        self.clock.stop(now);
        Some(self.show_next())
    }

    pub(super) fn go_on(&mut self, now: Instant) {
        if std::mem::take(&mut self.stepped) && self.has_audio && !self.audio_done {
            // The sound is still where the pause started and must seek forward to the picture.
            self.sound_epoch += 1;
            self.origin = self.clock.now(now).map(|t| t as i64);
            self.silent_since = Some(now);
        } else {
            self.clock.go(now);
        }
    }

    /// Back to A at B or when everything is over. True when it became a seek.
    pub(super) fn again(&mut self, now: Instant, ended: bool) -> bool {
        let Some(mut repeat) = self.repeat else { return false };
        let past = self.time(now).map(|t| t - self.local() as f64).zip(repeat.to).is_some_and(|(now, to)| now + EARLY >= to as f64);
        let due = ended || past && repeat.inside;
        repeat.inside = !past;
        self.repeat = Some(repeat);
        due && self.jump(repeat.from)
    }
}

impl Player {
    /// How many times per second the screen changes picture. The pictures are placed by that, when
    /// `swapped` says when. With `adapt` the speed may be changed by up to two per mille to make it
    /// divide evenly.
    pub fn set_display(&self, rate: Option<f64>, adapt: bool) {
        self.shared.lock().pace.set(rate, adapt);
    }

    /// Should what is heard be saved for a while, for `heard`?
    pub fn listen(&self, on: bool) {
        self.shared.tape().listen(on);
    }

    /// The sample rate, the latest `count` sounds that have been heard, left and right, and the time in
    /// seconds. None if there is a picture to show instead.
    pub fn heard(&self, count: usize) -> Option<(u32, Vec<[f32; 2]>, f64)> {
        let time = {
            let s = self.shared.lock();
            if s.has_video || s.awaits_picture || !s.has_audio {
                return None;
            }
            s.clock.now(Instant::now())?
        };
        let (rate, heard) = self.shared.tape().heard(time, count)?;
        Some((rate, heard, time / SECOND as f64))
    }

    /// The screen has just changed to what was finished drawing at `drawn`.
    pub fn swapped(&self, drawn: Option<Instant>) {
        self.shared.lock().pace.swapped(drawn, Instant::now());
    }

    /// This many pictures were let through but replaced by the next one before they could be drawn. They
    /// are dropped, unless the screen changes picture too seldom to show them all. In that case gives how
    /// many seconds there are between the pictures.
    pub fn undrawn(&self, count: u64) -> Option<f64> {
        let mut s = self.shared.lock();
        let apart = s.apart as f64 / SECOND as f64 / s.clock.rate();
        if s.pace.crowded(apart) {
            return None;
        }
        s.stats.dropped += count;
        Some(apart)
    }

    /// The GPU could not keep up, and draws more simply now. Or the accurate way is being tried again.
    pub fn drawn_simply(&self, simply: bool) {
        self.shared.lock().journal.add(Event::Drawn { simply }, Instant::now());
    }

    /// What draws the picture, for the log.
    pub fn drawn_with(&self, way: String) {
        self.shared.lock().journal.add(Event::Screen(way), Instant::now());
    }

    /// How fast it should go, with the same pitch. 1 is as usual.
    pub fn set_speed(&self, speed: f64) {
        self.shared.lock().speed = Factor(if speed.is_finite() { speed.clamp(SLOWEST, FASTEST) } else { 1.0 });
        self.shared.changed.notify_all();
    }

    /// How many seconds later the sound should be heard. Less than zero is earlier.
    pub fn delay_audio(&self, seconds: f64) {
        let mut s = self.shared.lock();
        s.set.sound_delay = ticks(seconds.clamp(-MOST_SOUND_DELAY, MOST_SOUND_DELAY)) as i64;
        s.set.moved |= s.set.sound_delay != 0;
        drop(s);
        self.shared.changed.notify_all();
    }

    /// How many seconds later the subtitle should be visible.
    pub fn delay_text(&self, seconds: f64) {
        self.shared.lock().set.text_delay = ticks(seconds.clamp(-MOST_DELAY, MOST_DELAY)) as i64;
    }

    /// Seeks to the picture that is visible at a time in seconds. False when it is not possible.
    pub fn seek(&self, seconds: f64) -> bool {
        let mut state = self.shared.lock();
        let done = state.jump(ticks(seconds).round() as i64);
        // Before the first picture `FirstPicture` says how long it took.
        if done && state.stats.first_picture.is_some() && state.has_video {
            let unseen = state.hop.map_or(0, |hop| hop.unseen + 1);
            let (now, before) = (Instant::now(), state.hop);
            state.hop = state.seek.map(|to| Hop { to, since: now, waited: state.waited, unseen, still: Hop::after(before.as_ref(), now), glimpsed: false, haul: Haul::default() });
        }
        drop(state);
        self.shared.changed.notify_all();
        done
    }

    /// Pauses and shows the next picture, or the previous one if it is possible to seek.
    pub fn step(&self, forward: bool) -> bool {
        self.pause(true);
        let mut s = self.shared.lock();
        let done = if forward {
            s.steps = (s.steps + 1).min(100);
            s.has_video && !(s.video_done && s.pictures.is_empty())
        } else {
            s.shown.is_some_and(|shown| shown > 0 && s.jump(shown - 1))
        };
        drop(s);
        self.shared.changed.notify_all();
        done
    }

    /// Plays over and over from A to B, in seconds. Without B the end applies. False when it is not
    /// possible to seek, or when B is not after A.
    pub fn repeat(&self, range: Option<(f64, Option<f64>)>) -> bool {
        let mut s = self.shared.lock();
        let range = range.map(|(a, b)| (ticks(a.max(0.0)).round() as i64, b.map(|b| ticks(b).round() as i64)));
        if range.is_some_and(|(a, b)| !s.heard_can_seek() || b.is_some_and(|b| b <= a + SECOND / 100)) {
            return false;
        }
        if range.is_some() {
            s.unjoin(); // The next one has to wait until it no longer repeats.
        }
        s.repeat = range.map(|(from, to)| Repeat { from, to, inside: false });
        true
    }

    pub fn repeats(&self) -> Option<(f64, Option<f64>)> {
        let seconds = |t: i64| t as f64 / SECOND as f64;
        self.shared.lock().repeat.map(|r| (seconds(r.from), r.to.map(seconds)))
    }
}
