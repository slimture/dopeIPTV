//! Ytorna som är på väg till skärmen, och de som hämtas. Utan något från Apple, så att reglerna går
//! att prova överallt.
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

/// Har systemet inte sagt något om en bild på så länge väntar inte ett nytt försök på den. Lagret får
/// frågan i stället, och den hänger i en egen tråd tills det finns en yta. Med ett täckt fönster hör
/// ingen av sig, och då kan den som väntar längre stå still sedan fönstret syns igen.
const SOON: Duration = Duration::from_millis(100);
/// Fanns ingen yta frågar vi igen efter så lång tid, om inte programmet ber om det. Frågan hänger i
/// en egen tråd, så det är bara till för att inte snurra om svaret kommer genast.
const REST: Duration = Duration::from_millis(50);

pub(super) struct Flight {
    most: usize,
    out: usize,
    /// Så många av dem har en begärd tid.
    timed: usize,
    /// Ökar när vi slutar räkna med dem som är på väg.
    round: u64,
    last: Instant,
    /// Tråden väntar på att någon ska synas.
    waiting: bool,
    rest: Option<Instant>,
    /// Programmet har bett om en bild som inte är lämnad än.
    asked: bool,
}

impl Flight {
    pub(super) fn new(most: usize) -> Self {
        Self { most, out: 0, timed: 0, round: 0, last: Instant::now(), waiting: false, rest: None, asked: false }
    }

    pub(super) fn forget(&mut self) {
        (self.out, self.timed, self.round, self.waiting, self.rest) = (0, 0, self.round + 1, false, None);
    }

    /// Får en bild lämnas nu? Annars hur länge det är värt att vänta, om ingen väcker före det.
    ///
    /// En omritning väntar på bilderna som har en tid. Lämnas den medan de är på väg kan den synas
    /// före dem. Går filmen kommer nästa bild först, och då är det nya redan med i den.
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

    /// Programmet bad om en bild medan något annat stod i vägen.
    pub(super) fn hold(&mut self, asked: bool) {
        self.asked |= asked;
    }

    /// Så länge är det värt att vänta på dem som är på väg, eller inget när alla är framme.
    pub(super) fn flying(&mut self, now: Instant) -> Option<Duration> {
        let left = SOON.saturating_sub(now.saturating_duration_since(self.last));
        self.waiting = self.out > 0 && !left.is_zero();
        self.waiting.then_some(left)
    }

    /// Som `allows`, och ingen fråga om en yta får hänga.
    pub(super) fn ready<T: Send>(&mut self, fetch: Option<&Fetch<T>>, asked: bool, fresh: bool) -> Result<(), Duration> {
        self.allows(asked, fresh, Instant::now())?;
        if fetch.is_some_and(Fetch::is_busy) { Err(super::LONG) } else { Ok(()) }
    }

    /// En bild är lämnad. Ger varvet som den hör till.
    pub(super) fn left(&mut self, timed: bool) -> u64 {
        (self.out, self.timed, self.last) = (self.out + 1, self.timed + usize::from(timed), Instant::now());
        self.asked = false;
        self.round
    }

    /// En bild har synts, eller kommer aldrig att göra det. Sant när tråden ska väckas.
    pub(super) fn back(&mut self, round: u64, timed: bool) -> bool {
        if self.round != round {
            return false;
        }
        (self.out, self.timed) = (self.out.saturating_sub(1), self.timed.saturating_sub(timed.into()));
        std::mem::take(&mut self.waiting)
    }

    /// Det fanns ingen yta. Bad programmet om bilden medan frågan hängde frågar vi genast igen.
    pub(super) fn none(&mut self) {
        self.rest = (!std::mem::take(&mut self.asked)).then(|| Instant::now() + REST);
    }
}

/// Vad det blev av frågan om en yta.
pub(super) enum Got<T> {
    One(T),
    /// Den är inte här än. Tråden väcks när den är det.
    Late,
    Nothing,
}

/// Ytans storlek, och hur många gånger lagret har ställts om.
pub(super) type Kind = ([i32; 2], u64);

struct Desk<T> {
    ask: Option<Kind>,
    busy: bool,
    /// Frågan är besvarad, och svaret är inte hämtat.
    answer: Option<(Option<T>, Kind)>,
    wake: bool,
    quit: bool,
}

type Shared<T> = Arc<(Mutex<Desk<T>>, Condvar)>;

fn open<T>(desk: &Mutex<Desk<T>>) -> MutexGuard<'_, Desk<T>> {
    desk.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Hämtar ytor i en egen tråd, för systemet kan vänta en sekund med svaret när fönstret är dolt.
/// Den som släpper `Fetch` väntar aldrig: tråden slutar själv när den får sitt svar.
pub(super) struct Fetch<T: Send + 'static>(Shared<T>);

impl<T: Send + 'static> Fetch<T> {
    /// `get` hämtar en yta av en viss sort, och `wake` väcker den som ritar.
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

    /// Sant när en fråga inte är besvarad. Då väcks den som ritar när svaret kommer.
    pub(super) fn is_busy(&self) -> bool {
        let mut desk = open(&self.0.0);
        desk.wake = desk.busy;
        desk.busy
    }

    /// Väntar högst `most`.
    pub(super) fn take(&self, kind: Kind, most: Duration) -> Got<T> {
        let until = Instant::now() + most;
        let mut old = Vec::new(); // Släpps efter låset.
        let mut desk = open(&self.0.0);
        loop {
            match desk.answer.take() {
                Some((Some(one), of)) if of == kind => return Got::One(one),
                Some((None, _)) => return Got::Nothing,
                // En yta av en gammal sort går tillbaka till lagret.
                other => old.extend(other),
            }
            if !desk.busy {
                (desk.ask, desk.busy) = (Some(kind), true);
                self.0.1.notify_all();
            }
            desk.wake = false; // Vi väntar själva.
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
        // Både när programmet ber om det och annars.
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
        // Utan tid kommer de i tur och ordning, som bilder till musik.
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
        // Det som programmet bad om under tiden glöms inte: när svaret blir nej frågas det genast igen.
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
        // Systemet säger inget, som när fönstret är täckt. Då frågas lagret, fast ingen har bett om det.
        assert!(flight.allows(false, true, Instant::now() + SOON).is_ok());
        flight.left(true);
        assert!(!flight.back(round, true), "hör till ett gammalt varv");
        (0..3).for_each(|_| _ = flight.left(true));
        assert!(flight.allows(false, true, Instant::now() + SOON).is_ok());
        // Lagret hade ingen.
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
        // Storleken ändras medan ytan är på väg.
        slow.store(false, SeqCst);
        assert!(matches!(fetch.take(([1, 1], 0), Duration::ZERO), Got::Late | Got::One(1)));
        assert!(matches!(fetch.take(([2, 1], 0), long), Got::One(2)));
        slow.store(true, SeqCst);
        std::thread::sleep(Duration::from_millis(50));
        let before = woken.load(SeqCst);
        // Släpps mitt i en fråga.
        assert!(matches!(fetch.take(([9, 1], 0), Duration::from_millis(10)), Got::Late));
        let begun = Instant::now();
        drop(fetch);
        assert!(begun.elapsed() < Duration::from_millis(300), "{:?}", begun.elapsed());
        std::thread::sleep(Duration::from_millis(700));
        assert_eq!(woken.load(SeqCst), before, "ingen väcks efteråt");
    }
}
