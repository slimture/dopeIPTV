//! Matar ljudkortet ur ett förråd av färdigt ljud, i en egen tråd som aldrig
//! väntar på avkodning eller på spelarens lås. Märker när kortet ändå blev
//! utan ljud, och lägger då mer i kortet.
use super::OpenSink;
use crate::audio::effects::{Effects, Wanted};
use crate::audio::mix::Settings;
use crate::audio::mp2::Format;
use crate::audio::passthrough::Line;
use crate::audio::scope::Scope;
use crate::audio::silent::Silent;
use crate::audio::{Sink, urgent};
use std::collections::VecDeque;
use std::sync::{Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Så mycket färdigt ljud väntar på att komma till kortet från början. Byte av
/// ljudspår och fart hörs först efter det, så det växer bara när det behövs.
const AHEAD: f64 = 0.1;
/// Så mycket ligger i själva kortet från början, och som mest. Volymen hörs
/// först efter det, så det ska inte vara mer än som behövs.
const START: f64 = 0.15;
const MOST: f64 = 0.4;
const GROWTH: f64 = 1.6;
/// Fanns det så här mycket färdigt var det matningen som inte hann, annars
/// avkodningen.
const ENOUGH: f64 = 0.05;
/// Så länge efter att allt borde ha hörts räknas det som ett uppehåll.
const SLACK: Duration = Duration::from_millis(2);
/// Så mycket ska finnas innan det börjar, och så länge väntar det på det.
const LEAST: f64 = 0.05;
const PATIENCE: Duration = Duration::from_millis(30);
const NAP: Duration = Duration::from_millis(20);
/// Tystnaden när ett kort inte längre tar ljudet orört.
const USUAL: Format = Format { rate: 48_000, channels: 2 };

/// Kortet blev utan ljud.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Gap {
    /// Noll när bara kortet märkte det.
    pub length: Duration,
    /// Sekunder av färdigt ljud som fanns och kunde ha spelats.
    pub ready: f64,
    /// Så mycket finns färdigt från och med nu, i kortet och utanför.
    pub margin: f64,
}

enum Sound {
    Plain(Format, Vec<f32>),
    /// Orört, till en förstärkare.
    Raw(Line, Vec<u8>),
}

impl Sound {
    fn seconds(&self) -> f64 {
        match self {
            Self::Plain(format, samples) => seconds(*format, samples.len()),
            Self::Raw(line, data) => line.seconds(data.len()),
        }
    }
}

struct State {
    /// Den sista delen: det är ingen fara om det var tyst innan.
    queue: VecDeque<(Sound, bool)>,
    /// Sekunder i kön, och på väg därifrån till kortet.
    queued: f64,
    moving: f64,
    /// Så mycket får kön rymma.
    ahead: f64,
    /// Vad som låg i kortet, och när.
    card: f64,
    at: Instant,
    paused: bool,
    flush: bool,
    quit: bool,
    /// Det är meningen att det är tyst innan nästa bit.
    excused: bool,
    /// Ljud efter tystnad kom då, och kortet har inte fått något av det än.
    first: Option<Instant>,
    settings: Option<Settings>,
    /// Kan kortet ta det här orört? Frågan, och svaret.
    asked: Option<Line>,
    answer: Option<(Line, Result<(), String>)>,
    /// Det som kortet är öppet för just nu, om det går orört.
    line: Option<Line>,
    error: Option<String>,
    gaps: Vec<Gap>,
}

impl State {
    fn in_card(&self) -> f64 {
        if self.paused { self.card } else { (self.card - self.at.elapsed().as_secs_f64()).max(0.0) }
    }
}

pub struct Feed {
    state: Mutex<State>,
    changed: Condvar,
}

/// Stoppar matningen, också om något går fel.
pub struct Stop<'a>(pub &'a Feed);

impl Drop for Stop<'_> {
    fn drop(&mut self) {
        self.0.quit();
    }
}

fn seconds(format: Format, samples: usize) -> f64 {
    (samples / format.channels) as f64 / f64::from(format.rate)
}

impl Feed {
    pub fn new() -> Self {
        let state = State {
            queue: VecDeque::new(), queued: 0.0, moving: 0.0, ahead: AHEAD, card: 0.0, at: Instant::now(), paused: false, flush: false, quit: false,
            excused: true, first: None, settings: None, asked: None, answer: None, line: None, error: None, gaps: Vec::new(),
        };
        Self { state: Mutex::new(state), changed: Condvar::new() }
    }

    /// Hålls bara medan några tal läses eller skrivs.
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn wait<'a>(&self, state: MutexGuard<'a, State>, time: Duration) -> MutexGuard<'a, State> {
        self.changed.wait_timeout(state, time).unwrap_or_else(|e| e.into_inner()).0
    }

    /// Finns det plats i förrådet? Väntar en liten stund på det.
    pub fn has_room(&self) -> bool {
        let full = |state: &State| state.queued >= state.ahead && !state.quit;
        let mut state = self.lock();
        if full(&state) {
            state = self.wait(state, NAP / 4);
        }
        !full(&state)
    }

    /// Väntar tills det finns plats i förrådet.
    pub fn write(&self, format: Format, samples: &[f32]) {
        if !samples.is_empty() {
            self.add(Sound::Plain(format, samples.to_vec()));
        }
    }

    /// Samma sak med ljud som går orört. Kortet ska ha svarat ja på `ask`.
    pub fn write_raw(&self, line: Line, data: &[u8]) {
        self.add(Sound::Raw(line, data.to_vec()));
    }

    fn add(&self, sound: Sound) {
        let mut state = self.lock();
        while state.queued >= state.ahead && !state.quit {
            state = self.wait(state, NAP);
        }
        state.queued += sound.seconds();
        let excused = std::mem::take(&mut state.excused);
        state.queue.push_back((sound, excused));
        if excused {
            state.first = Some(Instant::now());
        }
        drop(state);
        self.changed.notify_all();
    }

    /// Kan kortet ta ljudet orört? Svaret kommer när det som redan är lämnat har spelats.
    pub fn ask(&self, line: Line) {
        let mut state = self.lock();
        (state.asked, state.answer) = (Some(line), None);
        drop(state);
        self.changed.notify_all();
    }

    /// Svaret på `ask`. Väntar en liten stund på det.
    pub fn answer(&self, line: Line) -> Option<Result<(), String>> {
        let mut state = self.lock();
        if state.answer.is_none() {
            state = self.wait(state, NAP);
        }
        state.answer.take_if(|a| a.0 == line).map(|a| a.1)
    }

    /// Är kortet fortfarande öppet för det?
    pub fn takes(&self, line: Line) -> bool {
        self.lock().line == Some(line)
    }

    /// Sekunder av ljud som är mottaget men inte har hörts än.
    pub fn delay(&self) -> f64 {
        let state = self.lock();
        state.queued + state.moving + state.in_card()
    }

    /// Kortet har fått det senaste, så `delay` säger vad som hörs.
    pub fn started(&self) -> bool {
        self.lock().first.is_none()
    }

    pub fn pause(&self, paused: bool) {
        let mut state = self.lock();
        (state.card, state.at) = (state.in_card(), Instant::now());
        state.paused = paused;
        drop(state);
        self.changed.notify_all();
    }

    pub fn flush(&self) {
        let mut state = self.lock();
        state.queue.clear();
        (state.queued, state.moving, state.card) = (0.0, 0.0, 0.0);
        (state.flush, state.excused, state.first) = (true, true, None);
        (state.asked, state.answer) = (None, None);
        drop(state);
        self.changed.notify_all();
    }

    /// Strömmen har inget mer just nu, så att det blir tyst är inget fel här.
    pub fn excuse(&self) {
        self.lock().excused = true;
    }

    /// Hur kortet vill ha ljudet. Väntar första gången, tills kortet är öppet.
    pub fn settings(&self) -> Settings {
        let mut state = self.lock();
        loop {
            if let Some(settings) = state.settings {
                return settings;
            }
            if state.quit {
                return Settings::default();
            }
            state = self.wait(state, NAP);
        }
    }

    /// Vad som har hänt sedan sist.
    pub fn news(&self) -> (Option<String>, Vec<Gap>) {
        let mut state = self.lock();
        (state.error.take(), std::mem::take(&mut state.gaps))
    }

    pub fn quit(&self) {
        self.lock().quit = true;
        self.changed.notify_all();
    }

    /// Tråden som matar kortet.
    pub fn run(&self, open: OpenSink, wanted: impl Fn() -> Wanted, scope: &Scope) {
        urgent::raise();
        let _stop = Stop(self);
        let mut card = open();
        let mut format = None;
        let mut paused = false;
        let mut margin = START;
        let mut underruns = 0;
        // När kortet har spelat allt det har.
        let mut dry: Option<Instant> = None;
        let mut effects = Effects::new(wanted().volume);
        loop {
            let mut state = self.lock();
            if state.quit {
                return;
            }
            if std::mem::take(&mut state.flush) {
                drop(state);
                card.flush();
                effects.clear();
                scope.clear();
                dry = None;
                continue;
            }
            if state.paused != paused {
                paused = state.paused;
                drop(state);
                card.pause(paused);
                scope.left(card.delay(), !paused, Instant::now());
                dry = (!paused && dry.is_some()).then(|| Instant::now() + Duration::from_secs_f64(card.delay()));
                continue;
            }
            if state.queue.is_empty() && let Some(line) = state.asked.take() {
                drop(state);
                let answer = card.pass(line);
                if answer.is_ok() {
                    // Det som sedan kommer avkodat hör inte ihop med det som var.
                    effects.clear();
                    scope.clear();
                }
                format = None;
                let settings = card.settings();
                let mut state = self.lock();
                state.line = answer.is_ok().then_some(line);
                (state.settings, state.answer, state.excused) = (Some(settings), Some((line, answer)), true);
                (dry, underruns) = (None, card.underruns());
                self.changed.notify_all();
                continue;
            }
            drop(state);
            // Kortet kan ta tid på sig, så det frågas utan låset.
            let (settings, delay, at) = (card.settings(), card.delay(), Instant::now());
            let mut state = self.lock();
            if state.flush || state.paused != paused {
                continue;
            }
            if state.settings.replace(settings).is_none() {
                self.changed.notify_all();
            }
            // Stannar kortet lite senare än det sades gäller det som är kvar.
            if !paused || state.first.is_none() {
                (state.card, state.at) = (delay, at);
            }
            // Börjar inte förrän det finns lite att ta av, om det kommer mer.
            let filling = state.queued < LEAST && state.first.is_some_and(|since| since.elapsed() < PATIENCE);
            if paused || state.queue.is_empty() || delay >= margin || filling {
                let nap = if state.queue.is_empty() || paused || filling { NAP } else { Duration::from_secs_f64(delay - margin).clamp(NAP / 4, NAP) };
                drop(self.wait(state, nap));
                continue;
            }
            let ready = state.queued;
            let Some((sound, excused)) = state.queue.pop_front() else { continue };
            state.moving = sound.seconds();
            let line = state.line;
            state.queued = if state.queue.is_empty() { 0.0 } else { state.queued - state.moving };
            drop(state);
            self.changed.notify_all();

            let seen = std::mem::replace(&mut underruns, card.underruns());
            let late = dry.map_or(Duration::ZERO, |dry| Instant::now().saturating_duration_since(dry));
            if !excused && dry.is_some() && (late > SLACK || underruns > seen) {
                let mut state = self.lock();
                if ready > ENOUGH {
                    margin = (margin * GROWTH).min(MOST);
                } else {
                    state.ahead = (state.ahead * GROWTH).min(MOST);
                }
                let margin = margin + state.ahead;
                state.gaps.push(Gap { length: late, ready, margin });
            }
            let wanted = wanted();
            let (new, mut pcm) = match sound {
                Sound::Plain(new, pcm) => (new, pcm),
                Sound::Raw(now, mut data) => {
                    if wanted.volume == 0.0 {
                        data.fill(0); // Det enda som går att göra med orört ljud.
                    }
                    let length = now.seconds(data.len());
                    let written = if line == Some(now) { card.write_raw(&data) } else { Err(String::new()) };
                    if written.is_ok() {
                        dry = Some(self.wrote(card.as_mut(), scope, paused, at, dry, length));
                        continue;
                    }
                    // Kortet är ett annat. Lika lång tystnad, tills ljudet kommer avkodat.
                    self.lock().line = None;
                    (USUAL, vec![0.0; (length * f64::from(USUAL.rate)).round() as usize * USUAL.channels])
                }
            };
            effects.run(new, &wanted, &mut pcm, |pcm| scope.push(new, pcm));
            let mut result = Ok(());
            if format != Some(new) {
                self.lock().line = None;
                result = card.configure(new);
                (format, dry) = (Some(new), Some(Instant::now()));
            }
            let length = seconds(new, pcm.len());
            if let Err(error) = result.and_then(|()| card.write(&pcm)) {
                // Hellre bild utan ljud än inget alls.
                self.lock().error = Some(error);
                card = Box::new(Silent::new(1.0));
                let _ = card.configure(new);
                let _ = card.write(&pcm);
            }
            dry = Some(self.wrote(card.as_mut(), scope, paused, at, dry, length));
        }
    }

    /// Kortet har fått så många sekunder till. Ger när det har spelat allt.
    fn wrote(&self, card: &mut dyn Sink, scope: &Scope, paused: bool, begun: Instant, dry: Option<Instant>, length: f64) -> Instant {
        let (delay, at) = (card.delay(), Instant::now());
        scope.left(delay, true, at);
        let end = dry.map_or(begun, |dry| dry.max(begun)) + Duration::from_secs_f64(length);
        let mut state = self.lock();
        // Har någon tömt under tiden gäller inte det här.
        if !state.flush {
            (state.moving, state.first) = (0.0, None);
            if state.paused == paused {
                (state.card, state.at) = (delay, at);
            }
        }
        // Tog det slut redan under skrivningen är det räknat därifrån.
        if delay > 0.0 { at + Duration::from_secs_f64(delay) } else { end.min(at) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    const FORMAT: Format = Format { rate: 48_000, channels: 2 };

    /// Ett kort som ibland inte får en enda chans att bli matat.
    struct Slow {
        inner: Silent,
        writes: usize,
        /// Vid den här biten står tråden still, som när processorn är full.
        stuck: usize,
        heard: Arc<Mutex<Vec<f32>>>,
    }

    impl Sink for Slow {
        fn configure(&mut self, format: Format) -> Result<(), String> {
            self.inner.configure(format)
        }
        fn write(&mut self, samples: &[f32]) -> Result<(), String> {
            self.writes += 1;
            self.heard.lock().unwrap().extend(samples);
            let done = self.inner.write(samples);
            if self.writes == self.stuck {
                std::thread::sleep(Duration::from_millis(400));
            }
            done
        }
        fn delay(&mut self) -> f64 {
            self.inner.delay()
        }
        fn pause(&mut self, paused: bool) {
            self.inner.pause(paused);
        }
        fn flush(&mut self) {
            self.inner.flush();
        }
    }

    fn with(stuck: usize, volume: impl Fn() -> f32 + Send, run: impl FnOnce(&Feed)) -> Vec<f32> {
        let (feed, heard) = (Feed::new(), Arc::new(Mutex::new(Vec::new())));
        let ours = heard.clone();
        std::thread::scope(|scope| {
            let feed = &feed;
            scope.spawn(move || feed.run(Box::new(move || Box::new(Slow { inner: Silent::new(1.0), writes: 0, stuck, heard: ours })), || Wanted { volume: volume(), ..Wanted::default() }, &Scope::default()));
            let _stop = Stop(feed);
            run(feed);
        });
        Arc::try_unwrap(heard).unwrap().into_inner().unwrap()
    }

    fn part() -> Vec<f32> {
        vec![0.5; 960]
    }

    #[test]
    fn en_trog_avkodare_hors_inte() {
        with(0, || 1.0, |feed| {
            (0..30).for_each(|_| feed.write(FORMAT, &part()));
            // En tung ram, eller någon annan som håller spelarens lås.
            std::thread::sleep(Duration::from_millis(150));
            (0..30).for_each(|_| feed.write(FORMAT, &part()));
            assert_eq!(feed.news(), (None, vec![]));
            assert!((0.1..0.35).contains(&feed.delay()), "{}", feed.delay());
        });
    }

    #[test]
    fn ett_uppehall_raknas_och_ger_mer_marginal() {
        with(30, || 1.0, |feed| {
            (0..100).for_each(|_| feed.write(FORMAT, &part()));
            let (error, gaps) = feed.news();
            println!("{gaps:?}");
            assert!(error.is_none() && gaps.len() == 1);
            assert!((150..400).contains(&gaps[0].length.as_millis()) && gaps[0].ready > ENOUGH && gaps[0].margin > START + AHEAD);
            // Strömmen tog slut: inget fel på matningen.
            std::thread::sleep(Duration::from_millis(700));
            feed.excuse();
            (0..15).for_each(|_| feed.write(FORMAT, &part()));
            std::thread::sleep(Duration::from_millis(50));
            assert_eq!(feed.news().1, []);
            // Och en avkodare som var för långsam på riktigt, utan något färdigt.
            std::thread::sleep(Duration::from_millis(400));
            feed.write(FORMAT, &part());
            std::thread::sleep(Duration::from_millis(50));
            let (gaps, before) = (feed.news().1, gaps[0].margin);
            assert!(gaps.len() == 1 && gaps[0].ready < 0.02 && gaps[0].margin > before, "{gaps:?}");
        });
    }

    #[test]
    fn paus_tomning_och_volym_markas_direkt() {
        let level = std::sync::atomic::AtomicBool::new(false);
        let volume = || if level.load(std::sync::atomic::Ordering::Relaxed) { 0.0 } else { 1.0 };
        let heard = with(0, volume, |feed| {
            (0..50).for_each(|_| feed.write(FORMAT, &part()));
            let since = Instant::now();
            feed.pause(true);
            let left = feed.delay();
            assert!(since.elapsed() < Duration::from_millis(5));
            std::thread::sleep(Duration::from_millis(200));
            assert!((feed.delay() - left).abs() < 0.03, "{left} {}", feed.delay());
            feed.flush();
            assert_eq!(feed.delay(), 0.0);
            std::thread::sleep(Duration::from_millis(50));
            assert_eq!(feed.delay(), 0.0);
            feed.pause(false);
            (0..50).for_each(|_| feed.write(FORMAT, &part()));
            // Fast en del redan är färdigt.
            level.store(true, std::sync::atomic::Ordering::Relaxed);
            std::thread::sleep(Duration::from_millis(100));
            assert_eq!(feed.news(), (None, vec![]));
        });
        assert_eq!(heard.last(), Some(&0.0), "volymen läggs på sist");
        let step = heard.windows(2).map(|w| (w[0] - w[1]).abs()).fold(0.0, f32::max);
        assert!(step < 0.01, "{step}");
    }
}
