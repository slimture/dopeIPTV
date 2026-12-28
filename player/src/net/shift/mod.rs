//! Paus och spolning bakåt i en sändning. En egen tråd äger den enda
//! förbindelsen och fyller en ring i minnet eller på disken, som spelaren läser
//! ur. En inspelning läser ur samma ring på egen hand, så paus och spolning stör
//! den inte. Kommer sändningen i bitar från en lista är det `list` som gäller.
pub mod list;
mod store;

use super::error::{Error, Kind};
use super::http::{Note, Options, Trouble};
use super::{Chunk, Feed, cancel::Cancel};
use crate::protect::Vault;
use std::collections::VecDeque;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::Duration;
use store::{Body, Limits, Store};

const SECOND: i64 = 90_000;
/// Så långt före målet börjar det läsas, för att få med en nyckelbild.
const BEFORE: i64 = 5 * SECOND / 2;
/// Så nära sändningen går det att spola: där finns en liten reserv.
const EDGE: i64 = SECOND;
/// Mindre än så är inget att spola i.
const LEAST: i64 = 5 * SECOND;
/// Hoppar tiden så långt har källan bytts. Då räknas den vidare ändå.
const BACK: i64 = SECOND;
const LEAP: i64 = 10 * SECOND;
/// Så mycket kan komma en gång till efter ett avbrott.
const AGAIN: i64 = 60 * SECOND;
/// Tätare än så behöver ingen veta var bilderna är.
const APART: i64 = SECOND / 5;
/// Så länge får läsaren vänta innan den får veta att inget har kommit. Under
/// tiden kan någon vilja spola.
const NAP: Duration = Duration::from_millis(100);
/// Det kopieringsskyddade hamnar aldrig i en fil.
const ONLY_MEMORY: &str = "sändningen är kopieringsskyddad och sparas bara i minnet";

/// Det som sparas för en sändning.
fn limits(options: &Options) -> Limits {
    Limits { most: options.timeshift, folder: options.timeshift_folder.clone(), time: options.timeshift_time }
}

/// Numret på en del, och platsen i den.
type Place = (u64, usize);

enum Item {
    Data(Arc<Body>),
    /// Och titeln, om det är en sådan.
    Event(Chunk, Vec<u8>),
}

/// En bild börjar här: platsen, tiden som den står, och räknad i ett.
#[derive(Debug, Clone, Copy)]
struct Mark {
    at: Place,
    raw: u64,
    time: i64,
}

/// Hittar bildernas tider i MPEG-TS, eller ljudets när ingen bild finns.
#[derive(Default)]
struct Scanner {
    part: Vec<u8>,
    /// Räknaren slår runt efter 2^33: den senaste utan det.
    whole: Option<i64>,
    offset: i64,
    last: Option<i64>,
    video: bool,
    /// Efter ett avbrott kan samma sak komma en gång till.
    again: bool,
}

impl Scanner {
    /// `found` får också veta hur många bytes före slutet av `data` paketet börjar.
    fn push(&mut self, data: &[u8], mut found: impl FnMut(u64, i64, bool, usize)) {
        self.part.extend_from_slice(data);
        let mut at = 0;
        while self.part.len() - at >= 189 {
            if self.part[at] != 0x47 || self.part[at + 188] != 0x47 {
                at += 1;
                continue;
            }
            if let Some((raw, video)) = pes_time(&self.part[at..at + 188]) {
                let first_video = video && !self.video;
                self.video |= video;
                if video == self.video {
                    if first_video {
                        self.last = None;
                    }
                    if let Some(time) = self.count(raw) {
                        found(raw, time, first_video, self.part.len() - at);
                    }
                }
            }
            at += 188;
        }
        self.part.drain(..at);
    }

    /// Tiden räknad i ett, om det inte är något som redan har kommit.
    fn count(&mut self, raw: u64) -> Option<i64> {
        const ROUND: i64 = 1 << 33;
        let raw = raw as i64;
        let whole = self.whole.map_or(raw, |last| raw + (last - raw + ROUND / 2).div_euclid(ROUND) * ROUND);
        self.whole = Some(whole);
        let mut time = whole + self.offset;
        if std::mem::take(&mut self.again) && self.last.is_some_and(|last| (last - AGAIN..=last).contains(&time)) {
            self.again = true;
            return None;
        }
        if let Some(last) = self.last && (time < last - BACK || time > last + LEAP) {
            self.offset = last + SECOND / 25 - whole;
            time = whole + self.offset;
        }
        self.last = Some(self.last.map_or(time, |last| last.max(time)));
        Some(time)
    }
}

/// Tiden i början av en bild eller ett ljud, och om det är en bild.
fn pes_time(packet: &[u8]) -> Option<(u64, bool)> {
    let begins = packet[1] & 0x40 != 0 && packet[1] & 0x80 == 0 && packet[3] & 0x10 != 0 && packet[3] & 0xc0 == 0;
    let skip = if packet[3] & 0x20 != 0 { 5 + usize::from(packet[4]) } else { 4 };
    let pes = packet.get(skip..).filter(|_| begins)?;
    let [0, 0, 1, id, _, _, _, flags, _, a, b, c, d, e, ..] = *pes else { return None };
    let video = matches!(id, 0xe0..=0xef | 0xfd);
    if !video && !matches!(id, 0xc0..=0xdf | 0xbd) || flags & 0x80 == 0 {
        return None;
    }
    let bits = |byte: u8, from: u8| u64::from(byte >> from);
    Some((((bits(a, 1) & 7) << 30) | bits(b, 0) << 22 | bits(c, 1) << 15 | bits(d, 0) << 7 | bits(e, 1), video))
}

struct Ring {
    items: VecDeque<Item>,
    store: Store,
    /// Numret på den första delen, och platsen som läses.
    first: u64,
    next: Place,
    bytes: usize,
    marks: VecDeque<Mark>,
    /// Det som inte fick plats har kastats innan det lästes.
    lost: bool,
    end: Option<Result<Chunk, Error>>,
    quit: bool,
    /// Spelarens tid minus vår.
    apart: i64,
}

pub struct Shared {
    ring: Mutex<Ring>,
    changed: Condvar,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, Ring> {
        self.ring.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn wait<'a>(&self, ring: MutexGuard<'a, Ring>) -> MutexGuard<'a, Ring> {
        self.changed.wait_timeout(ring, NAP).unwrap_or_else(|e| e.into_inner()).0
    }
}

pub struct Shift {
    shared: Arc<Shared>,
    thread: Option<JoinHandle<()>>,
    cancel: Cancel,
    landing: Option<(u64, i64)>,
    /// Tittaren har spolat bakåt, och inte tillbaka till sändningen.
    chosen: bool,
    /// Protokollet som sändningen kommer genom.
    pub list: Option<&'static str>,
}

/// Det som finns vid en plats.
enum Found {
    Event(Chunk, Vec<u8>),
    Data(Arc<Body>, usize, usize),
}

impl Found {
    /// Disken kan vara långsam, så det här görs utan låset.
    fn read(self, out: &mut [u8]) -> Chunk {
        match self {
            Self::Event(chunk, title) => {
                // En titel ryms alltid: den är högst fyra kilobyte.
                let count = title.len().min(out.len());
                out[..count].copy_from_slice(&title[..count]);
                chunk
            }
            // Det som inte går att läsa från disken är borta.
            Self::Data(body, at, count) => body.read(at, &mut out[..count]).map_or(Chunk::Skipped, Chunk::Data),
        }
    }
}

impl Shift {
    /// `feed` har redan börjat, och så mycket som `options` säger sparas.
    pub fn new(mut feed: Feed, options: &Options) -> Self {
        let shared = Arc::new(Shared { ring: Mutex::new(Ring::new(Store::new(&limits(options)))), changed: Condvar::new() });
        let (s, cancel, list) = (shared.clone(), feed.cancel(), feed.list());
        let thread = std::thread::spawn(move || {
            let mut scanner = Scanner::default();
            let mut part = vec![0; 64 << 10];
            let supply = feed.supply();
            loop {
                supply.keep(s.lock().waiting());
                let result = feed.read(&mut part);
                let mut ring = s.lock();
                let done = !matches!(result, Ok(chunk) if chunk != Chunk::End);
                if done || ring.quit {
                    ring.end = Some(result);
                    s.changed.notify_all();
                    return; // Förbindelsen stängs med `feed`.
                }
                if let Ok(chunk) = result && chunk != Chunk::Nothing {
                    ring.add(chunk, &part, &mut scanner);
                    s.changed.notify_all();
                }
                if feed.is_sealed() && ring.store.seal() {
                    feed.note(Note::Disk(ONLY_MEMORY.into()));
                }
                if let Some(error) = ring.store.trouble() {
                    feed.note(Note::Disk(crate::record::explain(&error)));
                }
            }
        });
        Self { shared, thread: Some(thread), cancel, landing: None, chosen: false, list }
    }

    pub fn read(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        let mut ring = self.shared.lock();
        for turn in 0..2 {
            if std::mem::take(&mut ring.lost) {
                return Ok(Chunk::Skipped);
            }
            let mut next = ring.next;
            if let Some(found) = ring.take(&mut next, out.len()) {
                ring.next = next;
                drop(ring);
                return Ok(found.read(out));
            }
            if let Some(end) = &ring.end {
                return end.clone();
            }
            if self.cancel.is_cancelled() {
                return Err(Kind::Cancelled.into());
            }
            if turn == 0 {
                ring = self.shared.wait(ring);
            }
        }
        Ok(Chunk::Nothing)
    }

    /// Paketet med tiden `raw` visas vid `time`. Så hänger våra tider ihop
    /// med spelarens, även när den har hoppat över något.
    pub fn placed(&mut self, raw: u64, time: i64) {
        let mut ring = self.shared.lock();
        let until = ring.marks.partition_point(|m| m.at <= ring.next);
        if let Some(mark) = ring.marks.iter().take(until).rev().take(100).find(|m| m.raw == raw) {
            ring.apart = time - mark.time;
        }
    }

    /// Från och till vilken tid det går att spola.
    pub fn window(&self) -> Option<(i64, i64)> {
        let (first, last) = self.range()?;
        (last - EDGE - first >= LEAST).then_some((first, last - EDGE))
    }

    /// Från och till vilken tid det finns något.
    pub fn range(&self) -> Option<(i64, i64)> {
        let ring = self.shared.lock();
        Some((ring.marks.front()?.time + ring.apart, ring.marks.back()?.time + ring.apart))
    }

    /// Ligger spelaren efter sändningen med flit?
    pub fn is_behind(&self) -> bool {
        self.chosen || self.shared.lock().waiting() > 3.0
    }

    pub fn seek(&mut self, time: i64) {
        let mut ring = self.shared.lock();
        let Some(mark) = ring.before(time) else { return };
        (ring.next, ring.lost) = (mark.at, false);
        self.chosen = ring.marks.back().is_some_and(|last| last.time - (time - ring.apart) > 3 * SECOND);
        self.landing = Some((mark.raw, mark.time + ring.apart));
    }

    /// Efter en spolning: tiden på bilden som kommer först, som den står och
    /// som den ska räknas.
    pub fn landing(&mut self) -> Option<(u64, i64)> {
        self.landing.take()
    }

    pub fn tail(&self) -> Arc<Shared> {
        self.shared.clone()
    }
}

/// Läser ringen en gång till, från en egen plats och utan att röra spelarens.
pub struct Follow {
    shared: Arc<Shared>,
    cancel: Cancel,
    next: Place,
    /// Den första tiden, som den står och som den ska räknas.
    pub landing: Option<(u64, i64)>,
}

impl Follow {
    pub fn read(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        let mut ring = self.shared.lock();
        loop {
            if self.next.0 < ring.first {
                self.next = (ring.first, 0); // Vi hann inte med.
                return Ok(Chunk::Skipped);
            }
            if self.cancel.is_cancelled() {
                return Err(Kind::Cancelled.into());
            }
            if let Some(found) = ring.take(&mut self.next, out.len()) {
                drop(ring);
                return Ok(found.read(out));
            }
            match &ring.end {
                // Kanalen byttes. Allt som hann komma helt är med, och det är inget fel.
                Some(Err(error)) if error.is_cancelled() => self.cancel.cancel(),
                Some(end) => return end.clone(),
                None => ring = self.shared.wait(ring),
            }
        }
    }
}

/// Härifrån går det att läsa det som är sparat, och det som kommer sedan.
#[derive(Clone)]
pub struct Tail {
    pub(super) from: Kept,
    pub(super) options: Options,
    pub(super) trouble: Trouble,
    pub(super) vault: Vault,
}

#[derive(Clone)]
pub(super) enum Kept {
    Whole(Arc<Shared>),
    List(Arc<list::Shared>),
}

impl Tail {
    /// Från en nyckelbild strax före `time`, eller allt. Öppnar ingen förbindelse.
    /// `None` när det inte går att se var bilderna är.
    pub fn follow(&self, time: Option<i64>) -> Option<(Feed, Trouble)> {
        let cancel = Cancel::new().ok()?;
        let source = match &self.from {
            Kept::Whole(shared) => {
                let ring = shared.lock();
                let (next, mark) = match time {
                    Some(time) => ring.before(time).map(|m| (m.at, m))?,
                    None => ring.marks.front().map(|m| ((ring.first, 0), *m))?,
                };
                let landing = Some((mark.raw, mark.time + ring.apart));
                Follower::Whole(Follow { shared: shared.clone(), cancel: cancel.clone(), next, landing })
            }
            Kept::List(shared) => Follower::List(list::Follow::new(shared, time, cancel.clone())?),
        };
        Some((Feed::follow(source, self.options.clone(), cancel, self.vault.clone()), self.trouble.clone()))
    }
}

pub(super) enum Follower {
    Whole(Follow),
    List(list::Follow),
}

/// Platsen så många bytes före slutet. Ett paket kan ha börjat i en tidigare del, och
/// den som läser ska få det från första byten: mitt i ser det ut som något annat.
fn back(items: &VecDeque<Item>, first: u64, mut left: usize) -> Place {
    for (n, item) in items.iter().enumerate().rev() {
        if let Item::Data(body) = item {
            if left <= body.len() {
                return (first + n as u64, body.len() - left);
            }
            left -= body.len();
        }
    }
    (first, 0)
}

impl Ring {
    fn new(store: Store) -> Self {
        Self { items: VecDeque::new(), store, first: 0, next: (0, 0), bytes: 0, marks: VecDeque::new(), lost: false, end: None, quit: false, apart: 0 }
    }

    /// Så många sekunder har spelaren inte läst än.
    fn waiting(&self) -> f64 {
        let here = self.marks.partition_point(|m| m.at < self.next);
        self.marks.get(here).zip(self.marks.back()).map_or(0.0, |(a, b)| (b.time - a.time) as f64 / SECOND as f64)
    }

    /// Där det går att börja läsa för att få med det som visas vid `time`.
    fn before(&self, time: i64) -> Option<Mark> {
        let wanted = time - self.apart - BEFORE;
        self.marks.get(self.marks.partition_point(|m| m.time <= wanted).saturating_sub(1)).copied()
    }

    /// Det som finns vid en plats, som flyttas fram. Den sista delen kan växa.
    fn take(&self, next: &mut Place, most: usize) -> Option<Found> {
        loop {
            match self.items.get((next.0 - self.first) as usize)? {
                Item::Event(chunk, title) => {
                    *next = (next.0 + 1, 0);
                    return Some(Found::Event(*chunk, title.clone()));
                }
                Item::Data(body) => {
                    let count = body.len().saturating_sub(next.1).min(most);
                    if count > 0 {
                        next.1 += count;
                        return Some(Found::Data(body.clone(), next.1 - count, count));
                    }
                    if next.0 + 1 == self.first + self.items.len() as u64 {
                        return None;
                    }
                    *next = (next.0 + 1, 0);
                }
            }
        }
    }

    fn add(&mut self, chunk: Chunk, part: &[u8], scanner: &mut Scanner) {
        let lost = chunk == Chunk::Lost;
        let last = if let Some(Item::Data(body)) = self.items.back() { Some(body.clone()) } else { None };
        let mut data = &part[..0];
        if let Chunk::Data(count) = chunk {
            data = &part[..count];
            self.items.extend(self.store.add(last.as_ref(), data).map(Item::Data));
        } else {
            last.iter().for_each(|b| self.store.close(b));
            let title = if let Chunk::Title(count) = chunk { part[..count].to_vec() } else { Vec::new() };
            self.items.push_back(Item::Event(chunk, title));
        }
        let (items, first) = (&self.items, self.first);
        // Det sista hela paketet före ett avbrott väntar på nästas början.
        scanner.push(if lost { &[0x47] } else { data }, |raw, time, afresh, left| {
            let at = back(items, first, left - usize::from(lost));
            if afresh {
                self.marks.clear(); // Ljudets tider, tills bilden syntes.
            }
            if self.marks.back().is_none_or(|m| time - m.time >= APART) {
                self.marks.push_back(Mark { at, raw, time });
            }
        });
        if lost {
            scanner.part.clear();
            scanner.again = true;
        }
        self.bytes += data.len();
        let length = |marks: &VecDeque<Mark>, from: usize| marks.get(from).zip(marks.back()).map_or(0.0, |(a, b)| (b.time - a.time) as f64 / SECOND as f64);
        while self.items.len() > 1 && self.store.is_full(self.bytes, length(&self.marks, self.marks.partition_point(|m| m.at.0 <= self.first))) {
            if let Some(Item::Data(old)) = self.items.pop_front() {
                self.bytes -= old.len();
            }
            self.first += 1;
            if self.next.0 < self.first {
                (self.next, self.lost) = ((self.first, 0), true);
            }
            let gone = self.marks.partition_point(|m| m.at.0 < self.first);
            self.marks.drain(..gone);
        }
    }
}

impl Drop for Shift {
    fn drop(&mut self) {
        // Kontot ska vara ledigt när vi är klara här.
        self.shared.lock().quit = true;
        self.cancel.cancel();
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Ett paket som börjar en bild med den tiden.
    fn packet(id: u8, pts: u64) -> Vec<u8> {
        let mut p = vec![0x47, 0x41, 0, 0x10, 0, 0, 1, id, 0, 0, 0x80, 0x80, 5];
        p.extend([0x21 | (pts >> 29) as u8 & 14, (pts >> 22) as u8, (pts >> 14) as u8 | 1, (pts >> 7) as u8, (pts << 1) as u8 | 1]);
        p.resize(188, 0xff);
        p
    }

    #[test]
    fn hittar_tider_aven_i_fel_storlek_pa_bitar() {
        let times = [0u64, 3600, 7200, 1 << 32, (1 << 33) - 1];
        let data: Vec<u8> = [vec![1, 2, 3], times.iter().flat_map(|t| packet(0xe0, *t)).collect(), vec![0x47]].concat();
        for size in [1, 100, 188, 1000] {
            let (mut scanner, mut found) = (Scanner::default(), Vec::new());
            data.chunks(size).for_each(|part| scanner.push(part, |raw, _, _, _| found.push(raw)));
            assert_eq!(found, times, "{size}");
        }
    }

    #[test]
    fn ringen_haller_sig_under_gransen_och_minns_tiderna() {
        const MOST: usize = 188 * 2000;
        let mut ring = Ring::new(Store::new(&Limits { most: MOST, ..Limits::default() }));
        let mut scanner = Scanner::default();
        const STEP: u64 = 18_000;
        let add = |ring: &mut Ring, scanner: &mut Scanner, n: u64, raw: u64| {
            // Bilden är ett paket, och sedan fyllnad i bitar av olika storlek.
            ring.add(Chunk::Data(188), &packet(0xe0, raw), scanner);
            ring.add(Chunk::Data(188 * (1 + n as usize % 3)), &[0x47, 0x1f, 0xff, 0x10].iter().copied().chain([0xff; 184]).collect::<Vec<_>>().repeat(3), scanner);
        };
        for n in 0..1000u64 {
            // Källan börjar om vid 500, men tiden går vidare.
            add(&mut ring, &mut scanner, n, if n < 500 { 900_000 + n * STEP } else { (n - 500) * STEP });
        }
        assert!((MOST - 10_000..=MOST).contains(&ring.bytes) && ring.first > 0 && ring.lost && ring.next == (ring.first, 0), "{}", ring.bytes);
        // Efter bytet räknas en bild på 40 ms, för det vet ingen.
        let steps: Vec<i64> = ring.marks.iter().zip(ring.marks.iter().skip(1)).map(|(a, b)| b.time - a.time).collect();
        assert!(steps.iter().filter(|s| **s != STEP as i64).eq([&21_600]) && steps.len() > 300, "{steps:?}");
        assert!(ring.marks.front().unwrap().at.0 >= ring.first);
        // Läst från ett märke kommer bilden inom ett par paket.
        for mark in ring.marks.iter().step_by(17) {
            let (mut at, mut data) = (mark.at, Vec::new());
            while data.len() < 188 * 3 {
                let mut out = [0; 100];
                let Some(found) = ring.take(&mut at, 100) else { break };
                let Chunk::Data(count) = found.read(&mut out) else { panic!() };
                data.extend(&out[..count]);
            }
            let mut found = Vec::new();
            data.push(0x47);
            Scanner::default().push(&data, |raw, _, _, _| found.push(raw));
            assert!(found.contains(&mark.raw));
        }
        // Ett avbrott där de sista tio kommer igen: de räknas en gång.
        let (count, last) = (ring.marks.len(), ring.marks.back().unwrap().time);
        ring.add(Chunk::Lost, &[], &mut scanner);
        for n in 490..510u64 {
            add(&mut ring, &mut scanner, n, n * STEP);
        }
        assert_eq!(ring.marks.back().unwrap().time, last + 10 * STEP as i64);
        assert!(ring.marks.len() <= count + 10);
    }

    /// Började läsningen mitt i ett paket kunde det se ut som en ren ljudfil, och då kom
    /// det aldrig någon bild efter en spolning.
    #[test]
    fn marken_pekar_pa_paketets_forsta_byte() {
        let data: Vec<u8> = (0..200).flat_map(|n| [packet(0xe0, n * 9000), vec![0x47; 188]].concat()).collect();
        for size in [1, 50, 188, 189, 700, 1316, 5000] {
            // Med korta delar, så att paketen ofta ligger i två.
            let mut ring = Ring::new(Store::new(&Limits { most: 64 * 5000, ..Limits::default() }));
            let mut scanner = Scanner::default();
            for (n, part) in data.chunks(size).enumerate() {
                ring.add(Chunk::Data(part.len()), part, &mut scanner);
                if n % 40 == 7 {
                    ring.add(Chunk::Title(3), b"hej", &mut scanner);
                }
            }
            assert!(ring.marks.len() > 60, "{size}: {}", ring.marks.len());
            for mark in &ring.marks {
                let (mut at, mut got) = (mark.at, Vec::<u8>::new());
                while got.len() < 188 {
                    let mut out = [0; 188];
                    if let Chunk::Data(count) = ring.take(&mut at, 188 - got.len()).unwrap().read(&mut out) {
                        got.extend(&out[..count]);
                    }
                }
                assert_eq!(got, packet(0xe0, mark.raw), "{size}: {mark:?}");
            }
        }
    }

    #[test]
    fn tiden_har_ett_tak() {
        let mut ring = Ring::new(Store::new(&Limits { most: 1 << 30, folder: None, time: Some(20.0) }));
        ring.store = Store::new(&Limits { most: 64 * 5000, folder: None, time: Some(20.0) });
        let mut scanner = Scanner::default();
        for n in 0..900u64 {
            ring.add(Chunk::Data(188), &packet(0xe0, n * 9000), &mut scanner);
        }
        let length = (ring.marks.back().unwrap().time - ring.marks.front().unwrap().time) / SECOND;
        assert!((20..25).contains(&length), "{length}");
    }
}
