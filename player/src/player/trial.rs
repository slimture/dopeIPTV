//! Provar grafikkortet på det som spelas, medan programvaran fortsätter att avkoda.
//!
//! Paketen till provet kopieras när avkodaren får dem, så det blir ingen ny förbindelse, och
//! bilderna att jämföra med är de som ändå visas. Allt annat görs i en egen tråd som bara
//! håller en svag länk till spelaren, och det tunga i trådar som låter resten gå före.
use super::{Format, HIDDEN, Player, SECOND, Shared, State, pulse::Event};
use crate::demux::{Codec, Lock, Packet};
use crate::video::card::trial::{self, LEAST, Outcome, Running, Sample, Verdict, Watch};
use crate::video::card::{self, Maker};
use crate::video::spare::{Spare, Use};
use crate::video::{Picture, effort};
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, Weak};
use std::time::{Duration, Instant};

/// Så mycket film provas, men aldrig fler paket eller bytes än så.
const FILM: i64 = 2 * SECOND;
const FEW: usize = 24;
const MANY: usize = 120;
const BYTES: usize = 16 << 20;
/// Så länge väntar provet på en bild att börja från, och på de sista bilderna att jämföra med.
const PATIENCE: Duration = Duration::from_secs(20);
const TAIL: Duration = Duration::from_millis(1500);
const BEAT: Duration = Duration::from_millis(100);
/// Så länge väntar den som stänger spelaren på att provet släpper kortet.
const GOODBYE: Duration = Duration::from_millis(250);
/// En bild som visas så sent är ett tecken på att provet stör.
const LATE: f64 = 0.1 * SECOND as f64;
/// Behöver programvaran så stor del av processorn säger ett långsamt kort inget om kortet.
const BUSY: f64 = 0.9;

/// Svaret på `try_card`, så långt det har kommit.
#[derive(Debug, Clone, Default, PartialEq)]
pub enum Trial {
    /// Inget prov av det som spelas nu.
    #[default]
    None,
    Working,
    Done {
        outcome: Outcome,
        /// Processortid för en bild i programvara, i alla trådar tillsammans, och tiden mellan
        /// två bilder i vanlig fart. Millisekunder, 0 när de inte är kända.
        software: f64,
        interval: f64,
    },
}

#[derive(Default)]
struct Inbox {
    format: Option<Format>,
    packets: Vec<Packet>,
    bytes: usize,
    /// Den tidigaste och senaste tiden bland paketen.
    span: Option<(i64, i64)>,
    /// Programvarans bilder. Högst en väntar på att räknas, så att de inte tar minne.
    picture: Option<Arc<Picture>>,
    times: Vec<i64>,
    /// Paketen räcker, sedan när, och alla bilder i dem har kommit.
    full: Option<Instant>,
    settled: bool,
    /// Provet har hämtat sitt, och tar inte emot mer.
    closed: bool,
}

impl Inbox {
    fn closed() -> Self {
        Self { closed: true, ..Self::default() }
    }
}

pub(super) struct Attempt {
    watch: Arc<Watch>,
    inbox: Mutex<Inbox>,
    changed: Condvar,
    result: Mutex<Trial>,
    begun: Instant,
    /// Tappade bilder de tio sekunderna före provet, och sedan det började.
    before: u64,
    lost: AtomicU64,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

impl Attempt {
    fn new(watch: Arc<Watch>, before: u64) -> Self {
        Self {
            watch, inbox: Mutex::default(), changed: Condvar::new(), result: Mutex::new(Trial::Working),
            begun: Instant::now(), before, lost: AtomicU64::new(0),
        }
    }

    /// Det första svaret gäller. Sant om det var det här.
    fn answer(&self, trial: Trial) -> bool {
        let mut result = lock(&self.result);
        let first = *result == Trial::Working;
        if first {
            *result = trial;
        }
        first
    }

    fn end(&self, outcome: Outcome) -> bool {
        self.answer(Trial::Done { outcome, software: 0.0, interval: 0.0 })
    }

    /// Avbryter provet. Tråden slutar vid nästa bild.
    pub fn give_up(&self, why: &str) {
        self.watch.stop();
        self.end(Outcome::new(Verdict::NotNow, why));
        *lock(&self.inbox) = Inbox::closed();
        self.changed.notify_all();
    }
}

impl State {
    /// Så här många bilder syntes inte, och den som visas nu är så sen. Var det lugnt före
    /// provet avbryts det genast, annars när det blir värre.
    pub(super) fn disturbed(&mut self, lost: u64, late: f64, now: Instant) {
        let Some(attempt) = &self.trial else { return };
        let lost = attempt.lost.fetch_add(lost, Ordering::Relaxed) + lost;
        let worse = if attempt.before == 0 {
            lost > 0 || late > LATE
        } else {
            lost as f64 > 3.0 + 1.5 * attempt.before as f64 * now.saturating_duration_since(attempt.begun).as_secs_f64() / 10.0
        };
        if worse && *lock(&attempt.result) == Trial::Working {
            attempt.give_up("bilder började komma för sent");
            self.journal.add(Event::Trial(Some(Outcome::new(Verdict::NotNow, "bilder började komma för sent"))), now);
        }
    }

    /// Det som provas spelas inte längre.
    pub(super) fn forget_trial(&mut self) -> Option<Arc<Watch>> {
        let attempt = self.trial.take()?;
        attempt.give_up("något annat spelas");
        Some(attempt.watch.clone())
    }
}

impl Player {
    /// Provar i bakgrunden om grafikkortet klarar det som spelas. Uppspelningen ändras inte.
    /// Falskt när det inte blir något prov; `trial` säger varför. Väntar aldrig.
    pub fn try_card(&self) -> bool {
        self.start_trial(card::fresh(), true)
    }

    /// Som `try_card`, på ett visst kort.
    #[doc(hidden)]
    pub fn try_card_on(&self, maker: Maker) -> bool {
        self.start_trial(maker, false)
    }

    fn start_trial(&self, maker: Maker, system: bool) -> bool {
        let now = Instant::now();
        let mut state = self.shared.lock();
        if state.trial.as_ref().is_some_and(|a| *lock(&a.result) == Trial::Working && !a.watch.is_silent()) {
            return true;
        }
        let no = |verdict, why: &str| Err(Outcome::new(verdict, why));
        let codec = state.picture.as_ref().map(|p| p.0);
        let running = match codec {
            _ if state.quit || state.error.is_some() || state.video_done => no(Verdict::NotNow, "ingen bild spelas"),
            None => no(Verdict::NotNow, "ingen bild spelas än"),
            Some(codec) if trial::codec(codec).is_none() => no(Verdict::Unsupported, "inget grafikkort avkodar formatet"),
            _ if state.load.on_card => no(Verdict::NotNow, "grafikkortet avkodar redan"),
            _ if state.locks.0.is_some() => no(Verdict::NotNow, "krypterade filmer provas inte"),
            _ => Running::new(),
        };
        let before = state.load.missed(0, 0, now);
        let (attempt, running) = match running {
            Ok(running) => (Attempt::new(running.0.clone(), before), Some(running)),
            Err(outcome) => {
                // Ingen tråd rör den här, så livstecknen spelar ingen roll.
                let attempt = Attempt::new(Arc::new(Watch::default()), before);
                attempt.end(outcome);
                (attempt, None)
            }
        };
        let attempt = Arc::new(attempt);
        state.trial = Some(attempt.clone());
        let Some(running) = running else { return false };
        state.journal.add(Event::Trial(None), now);
        drop(state);
        let (shared, theirs) = (Arc::downgrade(&self.shared), attempt.clone());
        let work = move || work(&theirs, &shared, &maker, system, running);
        let begun = std::thread::Builder::new().name("kortprov".into()).spawn(work).is_ok();
        if !begun {
            attempt.end(Outcome::new(Verdict::NotNow, "det gick inte att starta en tråd"));
        }
        begun
    }

    /// Hur det går för provet. Billig att fråga ofta, och väntar aldrig på kortet.
    pub fn trial(&self) -> Trial {
        let mut state = self.shared.lock();
        let Some(attempt) = state.trial.clone() else { return Trial::None };
        if *lock(&attempt.result) == Trial::Working && attempt.watch.is_silent() {
            let outcome = Outcome::new(Verdict::Silent, "drivrutinen svarar inte");
            attempt.watch.stop();
            if attempt.end(outcome.clone()) {
                state.journal.add(Event::Trial(Some(outcome)), Instant::now());
            }
        }
        lock(&attempt.result).clone()
    }

    pub(super) fn end_trial(&self) {
        let watch = self.shared.lock().forget_trial();
        if let Some(watch) = watch {
            watch.wait(GOODBYE);
        }
    }
}

/// Det som avkodaren får och ger, sett av provet. Finns i avkodarens tråd.
#[derive(Default)]
pub(super) struct Tap {
    attempt: Option<Arc<Attempt>>,
    spare: Spare,
}

impl Tap {
    pub fn follow(&mut self, trial: Option<&Arc<Attempt>>) {
        if self.attempt.as_ref().map(Arc::as_ptr) != trial.map(Arc::as_ptr) {
            self.attempt = trial.cloned();
        }
        if self.attempt.as_ref().is_some_and(|a| a.watch.is_stopped()) {
            self.attempt = None;
        }
    }

    /// Pågår ett prov som får bilderna härifrån?
    pub fn is_on(&self) -> bool {
        self.attempt.is_some()
    }

    pub fn packet(&mut self, packet: &Packet, format: &Format) {
        let Some(attempt) = &self.attempt else { return };
        let mut inbox = lock(&attempt.inbox);
        if inbox.closed || inbox.full.is_some() {
            return;
        }
        if packet.discontinuity || packet.torn || packet.lock != Lock::Same || inbox.format.as_ref().is_some_and(|f| f != format) {
            *inbox = Inbox::default();
        }
        if inbox.packets.is_empty() {
            let start = match format.0 {
                Codec::H264 | Codec::Hevc => self.spare.look(format.0, &format.1, &packet.data) == Use::Start,
                _ => packet.keyframe,
            };
            if !start || packet.torn {
                return;
            }
            inbox.format = Some(format.clone());
        }
        if let Some(time) = packet.pts.filter(|&t| t != HIDDEN).map(|t| t as i64) {
            let (first, last) = inbox.span.unwrap_or((time, time));
            inbox.span = Some((first.min(time), last.max(time)));
        }
        inbox.bytes += packet.data.len();
        inbox.packets.push(packet.clone());
        let film = inbox.span.map_or(0, |(first, last)| last - first);
        if film >= FILM && inbox.packets.len() >= FEW || inbox.packets.len() >= MANY || inbox.bytes >= BYTES {
            inbox.full = Some(Instant::now());
        }
    }

    pub fn picture(&mut self, picture: &Arc<Picture>) {
        let Some(attempt) = &self.attempt else { return };
        let mut inbox = lock(&attempt.inbox);
        if inbox.closed {
            return;
        }
        let Some((time, (first, last))) = picture.pts.map(|t| t as i64).zip(inbox.span) else { return };
        if (first..=last).contains(&time) {
            inbox.times.push(time);
            if inbox.picture.is_none() && !picture.damaged {
                inbox.picture = Some(picture.clone());
            }
        }
        if time >= last && inbox.full.is_some() {
            inbox.settled = true;
        }
        drop(inbox);
        attempt.changed.notify_all();
    }

    /// Det kommer inget mer efter det här, eller så är det något annat.
    pub fn cut(&mut self, over: bool) {
        let Some(attempt) = &self.attempt else { return };
        let mut inbox = lock(&attempt.inbox);
        if inbox.closed {
            return;
        }
        if inbox.full.is_none() && inbox.packets.len() >= LEAST {
            inbox.full = Some(Instant::now());
        } else if inbox.full.is_none() {
            *inbox = Inbox::default();
            if over {
                drop(inbox);
                attempt.give_up("för lite är kvar att prova på");
                return;
            }
        }
        inbox.settled |= inbox.full.is_some();
        drop(inbox);
        attempt.changed.notify_all();
    }
}

/// Tiden mellan två bilder. Överhoppade bilder lämnar luckor, och de räknas inte.
fn interval(mut times: Vec<i64>) -> f64 {
    times.sort_unstable();
    let mut steps: Vec<i64> = times.windows(2).map(|w| w[1] - w[0]).filter(|&s| s > 0).collect();
    steps.sort_unstable();
    let Some(&middle) = steps.get(steps.len() / 2) else { return 0.0 };
    steps.retain(|&s| 2 * s < 3 * middle);
    steps.iter().sum::<i64>() as f64 / steps.len() as f64 * 1000.0 / SECOND as f64
}

/// Väntar in paketen, och räknar samman programvarans bilder efter hand.
fn collect(attempt: &Attempt) -> Result<Sample, Outcome> {
    let mut right = HashMap::new();
    let mut inbox = lock(&attempt.inbox);
    loop {
        attempt.watch.beat();
        if attempt.watch.is_stopped() {
            return Err(Outcome::new(Verdict::NotNow, "provet avbröts"));
        }
        if let Some(picture) = inbox.picture.take() {
            drop(inbox);
            // Bilden släpps också där: det tar tid när den är stor.
            right.extend(effort::behind(move || picture.pts.map(|time| (time, trial::sum(&picture)))));
            inbox = lock(&attempt.inbox);
            continue;
        }
        if inbox.settled || inbox.full.is_some_and(|at| at.elapsed() > TAIL) {
            break;
        }
        if inbox.full.is_none() && attempt.begun.elapsed() > PATIENCE {
            return Err(Outcome::new(Verdict::NotNow, "det kom inget att prova på"));
        }
        inbox = attempt.changed.wait_timeout(inbox, BEAT).unwrap_or_else(|e| e.into_inner()).0;
    }
    let Inbox { format: Some((codec, private, _)), packets, times, .. } = std::mem::replace(&mut *inbox, Inbox::closed()) else {
        return Err(Outcome::new(Verdict::NotNow, "det kom inget att prova på"));
    };
    let interval = interval(times);
    if interval <= 0.0 {
        return Err(Outcome::new(Verdict::NotNow, "bildernas takt är inte känd"));
    }
    Ok(Sample { codec, private, packets, right, interval })
}

fn work(attempt: &Attempt, shared: &Weak<Shared>, maker: &Maker, system: bool, running: Running) {
    let mut interval = 0.0;
    let tried = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        let sample = match collect(attempt) {
            Ok(sample) => sample,
            Err(outcome) => {
                *lock(&attempt.inbox) = Inbox::closed();
                return outcome;
            }
        };
        interval = sample.interval;
        let mut outcome = trial::run(&sample, maker, &attempt.watch);
        if system && outcome.name.is_empty() && outcome.verdict == Verdict::Unsupported {
            attempt.watch.beat();
            (outcome.name, outcome.driver) = card::identity().unwrap_or_default();
        }
        outcome
    }));
    let mut outcome = tried.unwrap_or_else(|_| Outcome::new(Verdict::NotNow, "fel i vår kod för provet"));
    // Släppt före svaret, så att den som får det genast kan prova igen.
    drop(running);
    let Some(shared) = shared.upgrade() else { return };
    let mut state = shared.lock();
    // Något annat kan ha börjat spela. Då har provet redan fått sitt svar.
    let ours = state.trial.as_ref().is_some_and(|a| std::ptr::eq(Arc::as_ptr(a), attempt));
    if !ours {
        return;
    }
    let now = Instant::now();
    let load = state.load.now(1.0, now);
    if outcome.verdict == Verdict::Slow && (load.lately > 0 || load.share.is_some_and(|s| s >= BUSY)) {
        outcome = Outcome { verdict: Verdict::NotNow, why: "datorn hade för mycket annat att göra".into(), ..outcome };
    }
    if attempt.answer(Trial::Done { outcome: outcome.clone(), software: load.picture, interval }) {
        state.journal.add(Event::Trial(Some(outcome)), now);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::{Kind, Plane, VideoFormat};

    /// När paketen är hämtade samlas inget mer, och att filmen tar slut avbryter inte provet.
    #[test]
    fn det_hamtade_ar_nog() {
        let attempt = Arc::new(Attempt::new(Arc::new(Watch::default()), 0));
        let mut tap = Tap { attempt: Some(attempt.clone()), ..Tap::default() };
        let format: Format = (Codec::Vp9, Arc::from([]), Default::default());
        let give = |tap: &mut Tap, from: u64| {
            for n in from..from + 60 {
                tap.packet(&Packet { pts: Some(n * 3600), keyframe: n == from, data: vec![0; 100].into(), ..Packet::default() }, &format);
                let plane = || Plane { data: vec![0u8; 4], stride: 2 };
                let picture = Picture {
                    format: VideoFormat { width: 2, height: 2, ..VideoFormat::default() }, kind: Kind::I,
                    pixels: std::array::from_fn(|_| plane()).into(), pts: Some(n * 3600), progressive: true, top_first: true,
                    repeat_first: false, damaged: false, dolby: None,
                };
                tap.picture(&Arc::new(picture));
            }
        };
        give(&mut tap, 0);
        assert!(collect(&attempt).is_ok_and(|sample| sample.packets.len() > FEW && sample.interval == 40.0));
        give(&mut tap, 100);
        tap.cut(true);
        let inbox = lock(&attempt.inbox);
        assert!(inbox.packets.is_empty() && inbox.picture.is_none() && inbox.times.is_empty());
        assert_eq!(*lock(&attempt.result), Trial::Working);
    }

    #[test]
    fn luckor_andrar_inte_takten() {
        let all: Vec<i64> = (0..50).map(|n| n * 3600).collect();
        assert_eq!(interval(all.clone()), 40.0);
        assert_eq!(interval(all.iter().copied().filter(|t| t / 3600 % 5 != 0).rev().collect()), 40.0);
        // 59,94 bilder per sekund i hela millisekunder.
        let film = interval((0..60).map(|n| (n * 1001 / 60) * 90).collect());
        assert!((film - 1001.0 / 60.0).abs() < 0.1, "{film}");
        assert_eq!((interval(vec![]), interval(vec![7])), (0.0, 0.0));
    }
}
