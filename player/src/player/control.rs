//! Det som ställs in medan det spelas: förskjutning av ljud och text, spolning,
//! en bild i taget och upprepning mellan två tider.
use super::{EARLY, Event, Factor, Hop, Player, Poll, SECOND, State, ticks};
use crate::audio::stretch::{FASTEST, SLOWEST};
use std::time::{Duration, Instant};

/// Så mycket går ljud och text att förskjuta.
pub const MOST_DELAY: f64 = 60.0;
pub const MOST_SOUND_DELAY: f64 = 10.0;

/// Gäller även efter kanalbyte.
#[derive(Debug, Clone, Copy, Default)]
pub(super) struct Settings {
    /// Så mycket senare än i filen.
    pub sound_delay: i64,
    pub text_delay: i64,
    /// Ljudet har flyttats någon gång, så bild och klocka kan vara långt isär.
    pub moved: bool,
    /// Längre efter sändningen än så får vi inte lägga oss.
    pub most_behind: Option<f64>,
    /// Lika starka låtar eller album.
    pub even: Option<super::Even>,
    /// Bara tvingade undertexter väljs av sig själva.
    pub only_forced: bool,
}

/// A och B. Utan B gäller slutet.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(super) struct Repeat {
    from: i64,
    to: Option<i64>,
    /// Vi har varit före B. Den som har spolat förbi B får vara där.
    inside: bool,
}

impl State {
    /// Bildens tid minus klockans. Klockan följer ljudet.
    pub(super) fn apart_by(&self) -> i64 {
        if self.has_audio && self.has_video { self.set.sound_delay } else { 0 }
    }

    /// Bildens tid just nu.
    pub(super) fn time(&self, now: Instant) -> Option<f64> {
        self.clock.now(now).map(|t| t + self.apart_by() as f64)
    }

    pub(super) fn set_time(&mut self, time: i64, now: Instant) {
        self.clock.set((time - self.apart_by()) as f64, now);
    }

    /// Hoppar till bilden som syns vid `time`. Falskt när det inte går.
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
        (self.stalled, self.filling, self.taken) = (None, None, None);
        (self.total, self.first) = (0, None);
        // Tills första bilden visas är det här vi är.
        let now = Instant::now();
        self.set_time(time, now);
        self.clock.stop(now);
        true
    }

    /// Tar nästa bild ur kön, när det är dags att visa den.
    pub(super) fn show_next(&mut self) -> Poll {
        let Some((time, picture)) = self.pictures.pop_front() else { return Poll::Wait(Duration::ZERO) };
        let shown = self.earlier.take().unwrap_or(time);
        self.apart = self.shown.map_or(0, |last| shown - last);
        self.shown = Some(shown);
        self.mend(time);
        Poll::Show(picture)
    }

    /// En bild framåt medan det är paus.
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
            // Ljudet står kvar där pausen började och ska hoppa fram till bilden.
            self.sound_epoch += 1;
            self.origin = self.clock.now(now).map(|t| t as i64);
            self.silent_since = Some(now);
        } else {
            self.clock.go(now);
        }
    }

    /// Tillbaka till A vid B eller när allt är slut. Sant när det blev ett hopp.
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
    /// Så många gånger i sekunden byter skärmen bild. Bilderna läggs efter det, när
    /// `swapped` säger när. Med `adapt` får farten ändras upp till två promille för
    /// att det ska gå jämnt upp.
    pub fn set_display(&self, rate: Option<f64>, adapt: bool) {
        self.shared.lock().pace.set(rate, adapt);
    }

    /// Ska det som hörs sparas en stund, för `heard`?
    pub fn listen(&self, on: bool) {
        self.shared.tape().listen(on);
    }

    /// Ljudfrekvensen, de `count` senaste ljuden som har hörts, vänster och höger, och
    /// tiden i sekunder. Inget om det finns en bild att visa i stället.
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

    /// Skärmen har just bytt till det som var färdigritat vid `drawn`.
    pub fn swapped(&self, drawn: Option<Instant>) {
        self.shared.lock().pace.swapped(drawn, Instant::now());
    }

    /// Så många bilder släpptes fram men byttes mot nästa innan de hann ritas. De
    /// är tappade, om inte skärmen byter bild för sällan för att visa alla. Ger i så
    /// fall hur många sekunder det är mellan bilderna.
    pub fn undrawn(&self, count: u64) -> Option<f64> {
        let mut s = self.shared.lock();
        let apart = s.apart as f64 / SECOND as f64 / s.clock.rate();
        if s.pace.crowded(apart) {
            return None;
        }
        s.stats.dropped += count;
        Some(apart)
    }

    /// Grafikkortet hann inte med, och ritar enklare nu. Eller så provas det noga igen.
    pub fn drawn_simply(&self, simply: bool) {
        self.shared.lock().journal.add(Event::Drawn { simply }, Instant::now());
    }

    /// Så fort ska det gå, med samma tonhöjd. 1 är som vanligt.
    pub fn set_speed(&self, speed: f64) {
        self.shared.lock().speed = Factor(if speed.is_finite() { speed.clamp(SLOWEST, FASTEST) } else { 1.0 });
        self.shared.changed.notify_all();
    }

    /// Så många sekunder senare ska ljudet höras. Mindre än noll är tidigare.
    pub fn delay_audio(&self, seconds: f64) {
        let mut s = self.shared.lock();
        s.set.sound_delay = ticks(seconds.clamp(-MOST_SOUND_DELAY, MOST_SOUND_DELAY)) as i64;
        s.set.moved |= s.set.sound_delay != 0;
        drop(s);
        self.shared.changed.notify_all();
    }

    /// Så många sekunder senare ska undertexten synas.
    pub fn delay_text(&self, seconds: f64) {
        self.shared.lock().set.text_delay = ticks(seconds.clamp(-MOST_DELAY, MOST_DELAY)) as i64;
    }

    /// Hoppar till bilden som syns vid en tid i sekunder. Falskt när det inte går.
    pub fn seek(&self, seconds: f64) -> bool {
        let mut state = self.shared.lock();
        let done = state.jump(ticks(seconds).round() as i64);
        // Före den första bilden säger `FirstPicture` hur lång tid det tog.
        if done && state.stats.first_picture.is_some() && state.has_video {
            let unseen = state.hop.map_or(0, |hop| hop.unseen + 1);
            state.hop = state.seek.map(|to| Hop { to, since: Instant::now(), waited: state.waited, unseen });
        }
        drop(state);
        self.shared.changed.notify_all();
        done
    }

    /// Pausar och visar nästa bild, eller den förra om det går att spola.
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

    /// Spelar om och om igen från A till B, i sekunder. Utan B gäller slutet.
    /// Falskt när det inte går att spola, eller när B inte är efter A.
    pub fn repeat(&self, range: Option<(f64, Option<f64>)>) -> bool {
        let mut s = self.shared.lock();
        let range = range.map(|(a, b)| (ticks(a.max(0.0)).round() as i64, b.map(|b| ticks(b).round() as i64)));
        if range.is_some_and(|(a, b)| !s.heard_can_seek() || b.is_some_and(|b| b <= a + SECOND / 100)) {
            return false;
        }
        if range.is_some() {
            s.unjoin(); // Nästa får vänta tills det inte upprepas mer.
        }
        s.repeat = range.map(|(from, to)| Repeat { from, to, inside: false });
        true
    }

    pub fn repeats(&self) -> Option<(f64, Option<f64>)> {
        let seconds = |t: i64| t as f64 / SECOND as f64;
        self.shared.lock().repeat.map(|r| (seconds(r.from), r.to.map(seconds)))
    }
}
