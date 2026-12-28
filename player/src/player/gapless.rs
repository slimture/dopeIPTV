//! Låt efter låt utan glapp. Nästa öppnas innan den förra är slut och läses in i
//! samma ström, så att ljudkortet aldrig märker skarven. Tiderna i kön går vidare,
//! och `base` är vad som ska dras ifrån för att få tiden i låten.
//!
//! Går det inte att skarva, för att det är bild i någon av dem eller en sändning,
//! byts det på vanligt sätt när den förra är slut.
use super::pulse::Event;
use super::{Join, Player, Poll, SECOND, Shared, Source, State, can_show, decoder, songs::Songs};
use crate::demux::{Demuxer, Packet, Track, auto::Auto, chapters::Chapter, keys::Keys, scrambled};
use crate::net::{cancel::Cancel, http::{Notes, Trouble}, patience::Supply};
use std::collections::VecDeque;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::{Duration, Instant};

/// Så långt före slutet öppnas nästa.
const EARLY: i64 = 10 * SECOND;
/// Så ofta ses det efter om det är dags.
pub const NAP: Duration = Duration::from_millis(100);

/// Öppnar det som ska spelas sedan. Kan anropas flera gånger.
pub type Opener = Arc<dyn Fn() -> Result<Source, String> + Send + Sync>;

/// Det läsaren har för en låt, film eller kanal.
pub(super) struct Item {
    pub input: Source,
    pub length: Option<u64>,
    pub demuxer: Option<Auto>,
    /// Text och andra ljud, tills bilden har visat hur tiderna ska räknas.
    pub waiting: VecDeque<Packet>,
    pub latest: Option<i64>,
    pub counted: usize,
    pub join: Join,
    pub video: Option<u32>,
    /// Ljud och text för sig som vi har bett om.
    pub asked: (Option<usize>, Option<usize>),
    pub keys: Keys,
    /// Allt är läst, och listans spår är sagda.
    pub end: bool,
    pub told: bool,
    /// Den ska skarvas på det förra, och vi vet inte än om det går.
    pub entering: bool,
    /// Bilden ska varken hämtas, avkodas eller visas.
    pub only_sound: bool,
    pub scrambled: scrambled::Wait,
    pub seam: Seam,
    pub growth: super::growth::Growth,
}

/// Var i kön låten ligger.
#[derive(Default)]
pub(super) struct Seam {
    /// Hit räcker den förra. Den första tiden hamnar där.
    from: Option<i64>,
    pub base: i64,
    /// Hit räcker ljudet som är läst, och tiden för det senaste paketet.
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

    /// Räcker det som är läst för att säga om den går att skarva? Då svaret.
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

    /// Den hör till det som spelas från och med nu.
    pub fn enter(&mut self, from: i64) {
        (self.entering, self.seam.from, self.latest) = (false, Some(from), Some(from));
    }

    pub fn ends(&self) -> Option<i64> {
        self.seam.until.map(|u| u.0)
    }
}

impl Seam {

    /// Från tiden i låten till tiden i kön. Den första hamnar där den förra slutade.
    pub fn place(&mut self, time: Option<i64>) -> Option<i64> {
        if let (Some(time), Some(from)) = (time, self.from) {
            (self.base, self.from) = (from - time, None);
        }
        time.map(|t| t + self.base)
    }

    /// Skillnaden, när den är känd.
    pub fn known(&self) -> Option<i64> {
        self.from.is_none().then_some(self.base)
    }

    /// Ett ljudpaket är läst.
    pub fn sound(&mut self, time: Option<i64>, packet: &Packet) {
        let Some(time) = time else { return };
        let before = self.until.map_or(0, |u| time - u.1).clamp(0, SECOND);
        let cut = (packet.trim_end / 100_000 * 9).min(SECOND as u64) as i64;
        self.until = Some((time + packet.duration.map_or(before, |d| d.min(10 * SECOND as u64) as i64) - cut, time));
    }
}

/// Låten som hörs medan nästa redan läses.
pub(super) struct Leaving {
    /// Från den här tiden i kön hörs nästa.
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
    /// Den får vänta tills det här är slut.
    alone: bool,
    /// Läsaren har öppnat nästa men inte skarvat den än.
    pub joining: bool,
    /// Läsaren ska tillbaka till låten som hörs.
    pub undo: bool,
    pub leaving: Option<Leaving>,
    base: i64,
    /// Nästa paket är det första i en låt.
    pub begins: bool,
    /// För dem som har skarvats på: den som hörs, och den som läses.
    cancels: Vec<Option<Cancel>>,
    /// Så många gånger har det gått vidare till nästa av sig självt.
    passed: u64,
}

impl Queue {
    pub fn cancel(&mut self) {
        self.cancels.drain(..).flatten().for_each(|c| c.cancel());
    }
}

impl State {
    /// Nästa låt, om det är dags att öppna den och den kan gå att skarva.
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

    /// Läsaren har öppnat nästa. Den som byter eller stänger ska kunna avbryta det.
    pub(super) fn joins(&mut self, cancel: Option<Cancel>) {
        self.queue.joining = true;
        self.queue.cancels.push(cancel);
    }

    /// Den går inte att skarva, och får komma sedan.
    pub(super) fn waits(&mut self) {
        self.queue.alone = true;
        if std::mem::take(&mut self.queue.joining) && let Some(cancel) = self.queue.cancels.pop().flatten() {
            cancel.cancel();
        }
    }

    /// Härifrån läses nästa låt. Ger platsen i kön, eller inget när någon hann före.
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
        // Var det redan tyst väcks ljudet igen.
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

    /// Den första tiden i låten är känd.
    pub(super) fn based(&mut self, base: i64) {
        self.queue.base = base;
    }

    /// Hörs den nya nu? Då är den gamla glömd.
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

    /// Tillbaka till låten som hörs, för den som läser. Det som är läst av nästa
    /// ska redan vara borta ur kön.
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

    /// Ångrar skarven, om det inte är för sent.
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

    /// Inför en spolning: låten som hörs är den som läses, och kön får dess tider.
    pub(super) fn settle(&mut self) {
        self.restore();
        let base = std::mem::take(&mut self.queue.base);
        self.songs.shift(base);
    }

    /// Var i kön nästa låt börjar, så länge den inte hörs.
    pub(super) fn crossing(&self) -> Option<i64> {
        self.queue.leaving.as_ref().map(|l| l.until)
    }

    /// Från tiden i kön till tiden i låten som hörs.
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

    /// Spåren, och vilket av ljuden som spelas.
    pub(super) fn heard_tracks(&self) -> (&[Track], Option<u32>) {
        self.queue.leaving.as_ref().map_or((&self.tracks, self.coming.or(self.audio_track)), |l| (&l.tracks, l.audio_track))
    }

    pub(super) fn heard_container(&self) -> Option<&'static str> {
        self.queue.leaving.as_ref().map_or(self.measured.container, |l| l.container)
    }
}

impl Player {
    /// Det som ska spelas när det här är slut, i stället för det som var sagt innan.
    /// Musik fortsätter utan glapp. Allt annat byts som med `change`, av `poll`. Glöms
    /// vid `change`.
    pub fn queue(&self, next: Option<Opener>) {
        let mut state = self.shared.lock();
        state.unjoin();
        (state.queue.next, state.queue.alone) = (next, false);
        drop(state);
        self.shared.changed.notify_all();
    }

    /// Väntar något på att det här ska ta slut?
    pub fn has_next(&self) -> bool {
        self.shared.lock().has_next()
    }

    /// Så många gånger har det gått vidare till nästa av sig självt sedan `change`.
    pub fn passed(&self) -> u64 {
        let mut state = self.shared.lock();
        state.cross(Instant::now());
        state.queue.passed
    }

    /// Allt är slut: finns det något som väntar?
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
