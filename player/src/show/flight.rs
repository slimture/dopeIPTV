//! The surfaces on their way to the display, and the ones being fetched. Without anything from Apple, so that
//! the rules can be tested everywhere.
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

/// If the system has said nothing about a picture for this long, a new attempt does not wait for it.
/// The layer gets the question instead, and it hangs in a thread of its own until there is a surface.
/// With a covered window no one answers, and whoever waits longer than this may stand still after the
/// window is visible again.
const SOON: Duration = Duration::from_millis(100);
/// If there was no surface we ask again after this long, unless the program asks for it. The question
/// hangs in a thread of its own, so this is only there to avoid spinning if the answer comes at once.
const REST: Duration = Duration::from_millis(50);

pub(super) struct Flight {
    most: usize,
    out: usize,
    /// How many of them have a requested time.
    timed: usize,
    /// Increases when we stop counting the ones on their way.
    round: u64,
    last: Instant,
    /// The thread is waiting for one to be shown.
    waiting: bool,
    rest: Option<Instant>,
    /// The program has asked for a picture that has not been handed over yet.
    asked: bool,
}

impl Flight {
    pub(super) fn new(most: usize) -> Self {
        Self { most, out: 0, timed: 0, round: 0, last: Instant::now(), waiting: false, rest: None, asked: false }
    }

    pub(super) fn forget(&mut self) {
        (self.out, self.timed, self.round, self.waiting, self.rest) = (0, 0, self.round + 1, false, None);
    }

    /// May a picture be handed over now? Otherwise how long it is worth waiting, if no one wakes us before that.
    ///
    /// A redraw waits for the pictures that have a time. If it is handed over while they are on their way
    /// it can be shown before them. If the film is playing the next picture comes first, and then the new
    /// things are already in it.
    pub(super) fn allows(&mut self, asked: bool, fresh: bool, now: Instant) -> Result<(), Duration> {
        self.asked |= asked;
        if asked {
            self.rest = None;
        }
        if let Some(until) = self.rest.filter(|&until| now < until) {
            return Err(until - now);
        }
        let quiet = now.saturating_duration_since(self.last);
        if (self.out >= self.most || self.asked) && quiet >= SOON {
            self.forget();
        }
        let left = if self.out >= self.most || !fresh && self.timed > 0 {
            SOON.saturating_sub(quiet)
        } else {
            Duration::ZERO
        };
        if !left.is_zero() {
            self.waiting = true;
            return Err(left);
        }
        Ok(())
    }

    /// The program asked for a picture while something else was in the way.
    pub(super) fn hold(&mut self, asked: bool) {
        self.asked |= asked;
    }

    /// How long it is worth waiting for the ones on their way, or nothing when all have arrived.
    pub(super) fn flying(&mut self, now: Instant) -> Option<Duration> {
        let left = SOON.saturating_sub(now.saturating_duration_since(self.last));
        self.waiting = self.out > 0 && !left.is_zero();
        self.waiting.then_some(left)
    }

    /// Like `allows`, and no question about a surface may be hanging.
    pub(super) fn ready<T: Send>(&mut self, fetch: Option<&Fetch<T>>, asked: bool, fresh: bool) -> Result<(), Duration> {
        self.allows(asked, fresh, Instant::now())?;
        if fetch.is_some_and(Fetch::is_busy) { Err(super::LONG) } else { Ok(()) }
    }

    /// A picture is handed over. Gives the round it belongs to.
    pub(super) fn left(&mut self, timed: bool) -> u64 {
        (self.out, self.timed, self.last) = (self.out + 1, self.timed + usize::from(timed), Instant::now());
        self.asked = false;
        self.round
    }

    /// A picture has been shown, or never will be. True when the thread should be woken.
    pub(super) fn back(&mut self, round: u64, timed: bool) -> bool {
        if self.round != round {
            return false;
        }
        (self.out, self.timed) = (self.out.saturating_sub(1), self.timed.saturating_sub(timed.into()));
        std::mem::take(&mut self.waiting)
    }

    /// There was no surface. If the program asked for the picture while the question was hanging we ask
    /// again at once.
    pub(super) fn none(&mut self) {
        self.rest = (!std::mem::take(&mut self.asked)).then(|| Instant::now() + REST);
    }
}

/// What came of the question about a surface.
pub(super) enum Got<T> {
    One(T),
    /// It is not here yet. The thread is woken when it is.
    Late,
    Nothing,
}

/// The size of the surface, and how many times the layer has been reconfigured.
pub(super) type Kind = ([i32; 2], u64);

struct Desk<T> {
    ask: Option<Kind>,
    busy: bool,
    /// The question is answered, and the answer has not been fetched.
    answer: Option<(Option<T>, Kind)>,
    wake: bool,
    quit: bool,
}

type Shared<T> = Arc<(Mutex<Desk<T>>, Condvar)>;

fn open<T>(desk: &Mutex<Desk<T>>) -> MutexGuard<'_, Desk<T>> {
    desk.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Fetches surfaces in a thread of its own, since the system can wait a second with the answer when the
/// window is hidden. Whoever drops `Fetch` never waits: the thread ends by itself when it gets its
/// answer.
pub(super) struct Fetch<T: Send + 'static>(Shared<T>);

impl<T: Send + 'static> Fetch<T> {
    /// `get` fetches a surface of a certain kind, and `wake` wakes the one that draws.
    pub(super) fn new(mut get: impl FnMut(Kind) -> Option<T> + Send + 'static, wake: impl Fn() + Send + 'static) -> std::io::Result<Self> {
        let desk = Arc::new((Mutex::new(Desk { ask: None, busy: false, answer: None, wake: false, quit: false }), Condvar::new()));
        let own = desk.clone();
        std::thread::Builder::new().name("dope-ytor".into()).spawn(move || {
            loop {
                let mut desk = own.1.wait_while(open(&own.0), |d| d.ask.is_none() && !d.quit).unwrap_or_else(PoisonError::into_inner);
                let Some(kind) = desk.ask.take().filter(|_| !desk.quit) else { return };
                drop(desk);
                let got = get(kind);
                let mut desk = open(&own.0);
                if desk.quit {
                    return;
                }
                (desk.busy, desk.answer) = (false, Some((got, kind)));
                let late = std::mem::take(&mut desk.wake);
                drop(desk);
                own.1.notify_all();
                if late {
                    wake();
                }
            }
        })?;
        Ok(Self(desk))
    }

    /// True when a question is unanswered. The one that draws is then woken when the answer comes.
    pub(super) fn is_busy(&self) -> bool {
        let mut desk = open(&self.0.0);
        desk.wake = desk.busy;
        desk.busy
    }

    /// Waits at most `most`.
    pub(super) fn take(&self, kind: Kind, most: Duration) -> Got<T> {
        let until = Instant::now() + most;
        let mut old = Vec::new(); // Dropped after the lock.
        let mut desk = open(&self.0.0);
        loop {
            match desk.answer.take() {
                Some((Some(one), of)) if of == kind => return Got::One(one),
                Some((None, _)) => return Got::Nothing,
                // A surface of an old kind goes back to the layer.
                other => old.extend(other),
            }
            if !desk.busy {
                (desk.ask, desk.busy) = (Some(kind), true);
                self.0.1.notify_all();
            }
            desk.wake = false; // We wait ourselves.
            let left = until.saturating_duration_since(Instant::now());
            desk = self.0.1.wait_timeout_while(desk, left, |d| d.busy).unwrap_or_else(PoisonError::into_inner).0;
            if desk.busy {
                desk.wake = true;
                return Got::Late;
            }
        }
    }
}

impl<T: Send + 'static> Drop for Fetch<T> {
    fn drop(&mut self) {
        let mut desk = open(&self.0.0);
        desk.quit = true;
        let old = desk.answer.take();
        drop(desk);
        drop(old);
        self.0.1.notify_all();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst};

    #[test]
    fn en_omritning_gar_inte_fore_en_bild_som_vantar() {
        let mut flight = Flight::new(3);
        let now = Instant::now();
        assert!(flight.allows(false, true, now).is_ok());
        let round = flight.left(true);
        // Both when the program asks for it and otherwise.
        for asked in [true, false] {
            assert!(flight.allows(asked, false, Instant::now()).is_err_and(|wait| wait <= SOON));
        }
        assert!(flight.allows(false, true, Instant::now()).is_ok(), "nästa bild får gå");
        flight.left(true);
        assert!(flight.allows(false, false, Instant::now()).is_err());
        assert!(flight.back(round, true), "väcker");
        assert!(flight.allows(false, false, Instant::now()).is_err(), "en är kvar");
        assert!(flight.back(round, true));
        assert!(flight.allows(false, false, Instant::now()).is_ok());
        // Without a time they come in order, like pictures to music.
        flight.left(false);
        assert!(flight.allows(false, false, Instant::now()).is_ok());
    }

    #[test]
    fn ett_byte_av_lager_vantar_pa_dem_som_ar_pa_vag() {
        let mut flight = Flight::new(3);
        assert_eq!(flight.flying(Instant::now()), None);
        let round = flight.left(true);
        assert!(flight.flying(Instant::now()).is_some_and(|left| left <= SOON));
        assert!(flight.back(round, true), "väcker");
        assert_eq!(flight.flying(Instant::now()), None);
        flight.left(true);
        assert_eq!(flight.flying(Instant::now() + SOON), None, "systemet säger inget, som med ett täckt fönster");
        // What the program asked for meanwhile is not forgotten: when the answer is no we ask again at once.
        flight.hold(true);
        flight.none();
        assert!(flight.allows(false, true, Instant::now()).is_ok());
    }

    #[test]
    fn ytorna_tar_slut_och_kommer_tillbaka() {
        let mut flight = Flight::new(3);
        let round = (0..3).map(|_| flight.left(true)).last().unwrap();
        let now = Instant::now();
        assert!(flight.allows(false, true, now).is_err_and(|wait| wait <= SOON));
        assert!(flight.back(round, true));
        assert!(flight.allows(false, true, now).is_ok());
        flight.left(true);
        assert!(flight.allows(false, true, Instant::now()).is_err(), "alla är ute");
        // The system says nothing, as when the window is covered. Then the layer is asked, though no one has
        // asked for it.
        assert!(flight.allows(false, true, Instant::now() + SOON).is_ok());
        flight.left(true);
        assert!(!flight.back(round, true), "hör till ett gammalt varv");
        (0..3).for_each(|_| _ = flight.left(true));
        assert!(flight.allows(false, true, Instant::now() + SOON).is_ok());
        // The layer had none.
        flight.none();
        assert!(flight.allows(false, true, Instant::now()).is_err_and(|wait| wait > REST / 2));
        assert!(flight.allows(true, true, Instant::now()).is_ok());
        flight.none();
        assert!(flight.allows(false, true, Instant::now()).is_ok(), "programmet bad om den medan frågan hängde");
        flight.none();
        assert!(flight.allows(false, true, Instant::now()).is_err(), "men bara en gång till");
    }

    #[test]
    fn en_yta_som_drojer_haller_inte_kvar_nagon() {
        let (slow, woken) = (Arc::new(AtomicBool::new(false)), Arc::new(AtomicUsize::new(0)));
        let (a, b) = (slow.clone(), woken.clone());
        let get = move |(size, _): Kind| {
            if a.load(SeqCst) {
                std::thread::sleep(Duration::from_millis(600));
                return None;
            }
            Some(size[0])
        };
        let fetch = Fetch::new(get, move || _ = b.fetch_add(1, SeqCst)).unwrap();
        let long = Duration::from_secs(5);
        assert!(matches!(fetch.take(([7, 1], 0), long), Got::One(7)));
        assert!(matches!(fetch.take(([8, 1], 0), long), Got::One(8)));
        assert!(!fetch.is_busy());
        slow.store(true, SeqCst);
        let begun = Instant::now();
        assert!(matches!(fetch.take(([9, 1], 0), Duration::from_millis(10)), Got::Late));
        assert!(fetch.is_busy() && begun.elapsed() < Duration::from_millis(300), "{:?}", begun.elapsed());
        while woken.load(SeqCst) == 0 {
            assert!(begun.elapsed() < long);
            std::thread::sleep(Duration::from_millis(1));
        }
        assert!(matches!(fetch.take(([9, 1], 0), long), Got::Nothing), "svaret hämtas en gång");
        // The size changes while the surface is on its way.
        slow.store(false, SeqCst);
        assert!(matches!(fetch.take(([1, 1], 0), Duration::ZERO), Got::Late | Got::One(1)));
        assert!(matches!(fetch.take(([2, 1], 0), long), Got::One(2)));
        slow.store(true, SeqCst);
        std::thread::sleep(Duration::from_millis(50));
        let before = woken.load(SeqCst);
        // Dropped in the middle of a question.
        assert!(matches!(fetch.take(([9, 1], 0), Duration::from_millis(10)), Got::Late));
        let begun = Instant::now();
        drop(fetch);
        assert!(begun.elapsed() < Duration::from_millis(300), "{:?}", begun.elapsed());
        std::thread::sleep(Duration::from_millis(700));
        assert_eq!(woken.load(SeqCst), before, "ingen väcks efteråt");
    }
}
