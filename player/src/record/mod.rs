//! Sparar en ström till en fil, utan att koda om den. Den kommer från en
//! egen förbindelse, eller från den som redan spelas. En tråd skriver, så att en
//! långsam disk inte stör det som spelas.
mod container;
mod disk;
mod fail;
mod frames;
mod media;
mod mkv;
mod mp4;
mod mux;
mod options;
mod order;
mod peek;
mod place;
mod recode;
mod remake;
mod sets;
mod shape;
pub(crate) mod source;
mod timeline;
mod ts;
mod vtt;
mod wav;

pub use container::Format;
pub use fail::Fail;
pub use options::{Goal, Options, Sound, Taker};
pub use remake::{Pictures, Way};
pub use source::{start, start_as};
pub(crate) use peek::Peek;
pub(crate) use source::{Listener, read, start_with};

use crate::demux::{Packet, Track};
use crate::net::{Cause, cancel::Cancel, http::Trouble};
pub(crate) use disk::explain;
use mux::Mux;
use place::Place;
use remake::Link;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

/// Så mycket får vänta på disken: den som läser själv väntar då.
const PATIENT: usize = 32 << 20;
/// Det som spelas får aldrig vänta. Då hoppas en bit över i filen i stället.
const HURRIED: usize = 128 << 20;
/// Så många paket tas i taget när bilden görs om.
const FEW: usize = 16;
/// Så många händelser sparas.
const NOTES: usize = 100;

/// En bild, ett ljud eller en text på väg till filen. Tiderna är i 90 kHz.
#[derive(Debug, Clone, Default)]
struct Unit {
    pts: Option<i64>,
    /// När den ska avkodas, och platsen bland de andra.
    order: i64,
    key: bool,
    data: Vec<u8>,
    /// Något fattas före den.
    fresh: bool,
    /// Hur länge en text syns, och var, när strömmen säger det.
    duration: Option<i64>,
    settings: Vec<u8>,
    /// För bilder som ska göras om och text som ska brännas in: spåret, när den kom,
    /// och om något inuti den fattas.
    track: Option<Arc<Track>>,
    arrived: Option<Instant>,
    torn: bool,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Phase {
    /// Kopplar upp, eller väntar på en nyckelbild.
    #[default]
    Waiting,
    Recording,
    Done,
    /// Varför står i `error`. Det som hann skrivas är kvar.
    Failed,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Status {
    pub phase: Phase,
    pub bytes: u64,
    /// Så lång är inspelningen.
    pub seconds: f64,
    /// Gånger förbindelsen bröts och en ny öppnades.
    pub reconnects: u64,
    /// Gånger tiden fogades ihop, för att något saknades eller tiderna hoppade.
    pub joined: u64,
    /// Bilder som inte är med, för att det de bygger på saknades.
    pub skipped: u64,
    /// Paket som inte är med, för att disken inte hann, och bilder som datorn inte hann
    /// göra om.
    pub dropped: u64,
    /// Spår som inte går att spara.
    pub omitted: Vec<String>,
    /// Spår som någon bad om men som inte finns.
    pub lacks: Vec<String>,
    /// Så många sekunder in i källan började det, när det går att veta.
    pub started: Option<f64>,
    /// Bitar i en lista som inte fanns på servern och hoppades över.
    pub missing: u64,
    /// Varför det tog slut, eller varför det står still just nu.
    pub error: Option<String>,
    /// Det senaste som är värt att berätta, med samma sorts nummer som i loggen och
    /// sekunderna sedan den började.
    pub notes: VecDeque<(u64, f64, String)>,
    /// Orsaken till `error`.
    pub cause: Option<Cause>,
}

impl Status {
    fn failed(&mut self, fail: Fail) {
        (self.error, self.cause) = (Some(fail.text), Some(fail.cause));
    }

    /// Det som är värt att säga: felet, eller vad som inte kom med fast det gick.
    pub fn told(&self) -> Option<Fail> {
        if let Some(error) = &self.error {
            return Some(Fail::new(self.cause.unwrap_or(Cause::Other), error.clone()));
        }
        let missing = match self.missing {
            0 => None,
            1 => Some("en del saknades på servern och är inte med".into()),
            n => Some(format!("{n} delar saknades på servern och är inte med")),
        };
        let cause = if self.omitted.is_empty() { Cause::Missing } else { Cause::Container };
        let all: Vec<String> = self.omitted.iter().chain(&self.lacks).cloned().chain(missing).collect();
        (!all.is_empty()).then(|| Fail::new(cause, all.join(", ")))
    }
}

#[derive(Debug)]
enum Item {
    Tracks(Vec<Track>),
    /// Och när det kom.
    Packet(Packet, Instant),
    /// Förbindelsen bröts och är tillbaka.
    Lost,
    Hole,
    New,
    /// Så lång blir den ungefär, i sekunder.
    Expect(f64),
    /// Nästa pakets tid är den här i källan, i 90 kHz, eller den som står i paketet.
    Landed(Option<i64>),
}

#[derive(Default)]
struct Queue {
    items: VecDeque<Item>,
    bytes: usize,
    /// Det kommer inget mer.
    closed: bool,
    /// Ingen skriver längre.
    dead: bool,
    /// Något fick inte plats. Sägs innan nästa kommer.
    hole: bool,
    /// Det som läses kommer i sin egen takt.
    live: bool,
    /// Den som gör om bilden har något klart.
    ready: bool,
    status: Status,
}

#[derive(Default)]
struct Shared {
    queue: Mutex<Queue>,
    changed: Condvar,
    /// Någon vill sluta nu. Bilder som ska göras om hinner då inte med.
    stopped: Arc<AtomicBool>,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, Queue> {
        self.queue.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn close(&self) {
        self.lock().closed = true;
        self.changed.notify_all();
    }
}

/// Det som läsaren matar. Slutar inspelningen när den släpps.
pub(crate) struct Tap {
    shared: Arc<Shared>,
    /// Vänta när kön är full, i stället för att hoppa över.
    patient: bool,
    /// Det kommer från nätet.
    net: bool,
    format: Format,
    options: Options,
    /// Har något paket kommit?
    given: AtomicBool,
    lands: AtomicBool,
}

impl Item {
    fn size(&self) -> usize {
        if let Self::Packet(p, _) = self { p.data.len() + size_of::<Packet>() } else { 0 }
    }
}

impl Tap {
    /// Falskt när inspelningen är slut.
    fn push(&self, item: Item) -> bool {
        let size = item.size();
        let mut queue = self.shared.lock();
        while self.patient && queue.bytes > PATIENT && !queue.closed && !queue.dead {
            queue = self.shared.changed.wait(queue).unwrap_or_else(|e| e.into_inner());
        }
        if queue.closed || queue.dead {
            return false;
        }
        if size > 0 && queue.bytes > HURRIED {
            queue.hole = true;
            queue.status.dropped += 1;
            return true;
        }
        if std::mem::take(&mut queue.hole) {
            queue.items.push_back(Item::Hole);
        }
        queue.bytes += size;
        queue.items.push_back(item);
        drop(queue);
        self.shared.changed.notify_all();
        true
    }

    pub fn tracks(&self, tracks: &[Track]) -> bool {
        self.push(Item::Tracks(tracks.to_vec()))
    }

    pub fn packet(&self, packet: Packet) -> bool {
        self.given.store(true, Ordering::Relaxed);
        self.push(Item::Packet(packet, Instant::now()))
    }

    /// Förbindelsen bröts och är tillbaka. Något kan saknas, eller komma igen.
    pub fn lost(&self) -> bool {
        self.shared.lock().status.reconnects += 1;
        self.push(Item::Lost)
    }

    pub fn hole(&self) -> bool {
        self.push(Item::Hole)
    }

    /// Så lång blir den ungefär. Sägs före det första paketet.
    pub fn expect(&self, seconds: f64) -> bool {
        self.push(Item::Expect(seconds))
    }

    /// Är det en sändning, utan slut?
    pub fn endless(&self, endless: bool) {
        self.shared.lock().live = endless && self.net || !self.patient;
    }

    /// Så många bitar har inte funnits på servern.
    pub fn missing(&self, count: u64) {
        self.shared.lock().status.missing = count;
    }

    /// Nästa pakets tid i källan, i 90 kHz. Inget: den som står i paketet.
    pub fn landed(&self, time: Option<i64>) -> bool {
        self.lands.store(true, Ordering::Relaxed);
        self.push(Item::Landed(time))
    }

    /// Vet inspelningen var i källan den är?
    pub fn is_placed(&self) -> bool {
        self.lands.load(Ordering::Relaxed)
    }

    /// Något annat börjar.
    pub fn new_part(&self) -> bool {
        self.push(Item::New)
    }

    /// Finns det något här som går att spara?
    pub fn is_worth(&self, tracks: &[Track]) -> bool {
        mux::worth(tracks, self.format, &self.options)
    }

    pub fn has_any(&self) -> bool {
        self.given.load(Ordering::Relaxed)
    }

    pub fn is_over(&self) -> bool {
        let queue = self.shared.lock();
        queue.closed || queue.dead
    }

    /// Det blir inget mer, och varför. Det som är läst skrivs klart.
    pub fn fail(&self, error: Fail) {
        let mut queue = self.shared.lock();
        if queue.status.error.is_none() {
            queue.status.failed(error);
        }
        queue.closed = true;
        drop(queue);
        self.shared.changed.notify_all();
    }
}

impl Drop for Tap {
    fn drop(&mut self) {
        self.shared.close();
    }
}

/// Får veta hur det gick, precis innan `is_over` säger att det är slut.
pub(crate) type Done = Box<dyn FnOnce(&Status) + Send>;

/// En inspelning som pågår, eller som är klar.
pub struct Recording {
    shared: Arc<Shared>,
    threads: Vec<JoinHandle<()>>,
    cancels: Vec<Cancel>,
    trouble: Option<Trouble>,
}

impl Recording {
    /// Öppnar filen och börjar vänta på något att skriva.
    pub(crate) fn new(goal: Goal, options: Options, patient: bool, remember: bool, done: Option<Done>) -> Result<(Self, Tap), Fail> {
        let format = goal.format(&options);
        let mut mux = Mux::new(format, options.clone(), goal.name(), remember);
        let place = Place::new(goal, format)?;
        let shared = Arc::new(Shared::default());
        let s = shared.clone();
        s.lock().live = !patient;
        let waker = Arc::downgrade(&shared);
        mux.remake.link = Link {
            stopped: shared.stopped.clone(),
            wake: Arc::new(move || {
                if let Some(shared) = waker.upgrade() {
                    shared.lock().ready = true;
                    shared.changed.notify_all();
                }
            }),
        };
        let writer = std::thread::spawn(move || {
            let _dead = Dead(&s);
            let result = write(&s, place, mux);
            let mut status = s.lock().status.clone();
            result.err().into_iter().for_each(|e| status.failed(e));
            status.phase = if status.error.is_some() { Phase::Failed } else { Phase::Done };
            if let Some(done) = done {
                done(&status);
            }
            s.lock().status = status;
        });
        let tap = Tap { shared: shared.clone(), patient, net: remember, format, options, lands: AtomicBool::new(false), given: AtomicBool::new(false) };
        Ok((Self { shared, threads: vec![writer], cancels: Vec::new(), trouble: None }, tap))
    }

    pub fn status(&self) -> Status {
        let mut status = self.shared.lock().status.clone();
        if matches!(status.phase, Phase::Waiting | Phase::Recording) && let Some(trouble) = &self.trouble {
            let trouble = trouble.lock().unwrap_or_else(|e| e.into_inner());
            if let (None, Some(error)) = (&status.error, &*trouble) {
                status.failed(error.into());
            }
        }
        status
    }

    pub fn is_over(&self) -> bool {
        matches!(self.shared.lock().status.phase, Phase::Done | Phase::Failed)
    }

    /// Slutar läsa genast. Det som är läst skrivs klart, och `is_over` säger när.
    pub fn stop(&self) {
        self.shared.stopped.store(true, Ordering::Relaxed);
        self.shared.close();
        self.cancels.iter().for_each(Cancel::cancel);
    }

    /// Slutar och väntar tills filen är klar och förbindelsen är stängd.
    pub fn finish(mut self) -> Status {
        self.join();
        self.status()
    }

    fn join(&mut self) {
        self.stop();
        for thread in self.threads.drain(..) {
            let _ = thread.join();
        }
    }
}

impl Drop for Recording {
    fn drop(&mut self) {
        self.join();
    }
}

/// Säger till den som väntar att ingen skriver mer, även om tråden gick sönder.
struct Dead<'a>(&'a Shared);

impl Drop for Dead<'_> {
    fn drop(&mut self) {
        let mut queue = self.0.lock();
        queue.dead = true;
        (queue.items, queue.bytes) = (VecDeque::new(), 0);
        if !matches!(queue.status.phase, Phase::Done | Phase::Failed) {
            queue.status.phase = Phase::Failed;
            queue.status.failed("internt fel".into());
        }
        drop(queue);
        self.0.changed.notify_all();
    }
}

fn write(shared: &Shared, mut place: Place, mut mux: Mux) -> Result<(), Fail> {
    const IDLE: Duration = Duration::from_millis(500);
    let (mut any, mut lost, begun) = (false, false, Instant::now());
    loop {
        let mut queue = shared.lock();
        if queue.items.is_empty() && !queue.closed && !queue.ready {
            queue = shared.changed.wait_timeout(queue, IDLE).unwrap_or_else(|e| e.into_inner()).0;
        }
        // Att göra om bilden tar tid. Lite i taget når det som är klart fram i tid.
        let slow = mux.remake.is_wanted() && !shared.stopped.load(Ordering::Relaxed);
        let count = if slow { queue.items.len().min(FEW) } else { queue.items.len() };
        let items: Vec<Item> = queue.items.drain(..count).collect();
        queue.bytes -= items.iter().map(Item::size).sum::<usize>();
        queue.ready = false;
        mux.remake.live = queue.live;
        let end = queue.closed && queue.items.is_empty();
        drop(queue);
        shared.changed.notify_all();
        let mut result = Ok(());
        for item in items {
            if mux.remake.is_on() && shared.stopped.load(Ordering::Relaxed) {
                break;
            }
            match item {
                Item::Tracks(tracks) => {
                    any |= mux.is_worth(&tracks);
                    result = mux.tracks(tracks);
                }
                Item::Packet(packet, arrived) => mux.packet(packet, arrived),
                Item::Lost => mux.lost(),
                Item::Hole => mux.hole(),
                Item::New => mux.new_part(),
                Item::Expect(seconds) => mux.expect(seconds),
                Item::Landed(time) => mux.landed(time),
            }
            mux.drain(false);
            result = result.and_then(|()| place.write(&mut mux.out, mux.file.leaves()));
            if result.is_err() {
                break;
            }
        }
        mux.drain(false);
        let result = result.and_then(|()| if mux.remake.failed() { Err("internt fel när bilden gjordes om".into()) } else { Ok(()) });
        let last = if end && result.is_ok() { mux.finish() } else { Vec::new() };
        // Läget ska stämma också när det går fel.
        let result = result.and_then(|()| place.write(&mut mux.out, mux.file.leaves())).and_then(|()| if end { place.finish(last) } else { Ok(()) });
        let mut queue = shared.lock();
        let status = &mut queue.status;
        (status.bytes, status.seconds) = (place.written(), mux.seconds());
        (status.joined, status.skipped, status.started) = (mux.joined(), mux.skipped, mux.started());
        if status.omitted.len() != mux.omitted.len() {
            status.omitted = mux.omitted.clone();
        }
        if status.lacks.len() != mux.lacks.len() {
            status.lacks = mux.lacks.clone();
        }
        let (behind, mut notes) = mux.remake.news();
        notes.append(&mut mux.notes);
        if !lost && let Some(why) = mux.unread(end) {
            lost = true;
            notes.push(why.into());
        }
        status.dropped += behind;
        for note in notes {
            status.notes.push_back((crate::player::pulse::number(), begun.elapsed().as_secs_f64(), note));
            if status.notes.len() > NOTES {
                status.notes.pop_front();
            }
        }
        if mux.has_begun() {
            status.phase = Phase::Recording;
        }
        result?;
        if end {
            // Den som slutar innan något har kommit har inte gjort fel.
            let status = &mut queue.status;
            return match status.error.take() {
                Some(error) => Err(Fail::new(status.cause.take().unwrap_or(Cause::Other), error)),
                None if !any && mux.omitted.is_empty() && !mux.lacks.is_empty() => Err(Fail::new(Cause::Missing, mux.lacks.join(", "))),
                None if !any && !mux.omitted.is_empty() => Err(Fail::new(Cause::Container, mux.omitted.join(", "))),
                None => Ok(()),
            };
        }
    }
}
