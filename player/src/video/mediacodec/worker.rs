//! Tråden som har kretsen. Den matar in bilderna, tar ut dem i den ordning kretsen lämnar
//! dem, och svarar i den ordning de kom.
use super::ndk::{Codec as Decoder, END, Ndk, Output, P010, FLEXIBLE, READ, Reader, SAMPLED, Settings, TAKEN};
use super::surface::{Shape, Surface, grey, hinder, most};
use crate::video::card::{Codec, Fault, Reply, SILENT};
use crate::video::Pixels;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicUsize, Ordering::Relaxed};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, TryRecvError};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// En ny början.
pub struct Begin {
    pub shape: Shape,
    /// csd-0 och csd-1.
    pub private: [Vec<u8>; 2],
    /// Bilderna ska kunna ritas som de är.
    pub direct: bool,
    /// Första bilden är inte en ren nyckelbild.
    pub open: bool,
}

pub enum Job {
    Begin(Begin),
    Picture { data: Vec<u8>, time: i64, direct: bool, reply: Reply },
    /// Kretsen avkodar bilden men lämnar den aldrig.
    Silent { data: Vec<u8>, time: i64, reply: Reply },
    /// Bildens data ligger i nästa paket.
    Hidden(Reply),
    End,
}

impl Job {
    fn reply(self) -> Option<Reply> {
        match self {
            Self::Picture { reply, .. } | Self::Silent { reply, .. } | Self::Hidden(reply) => Some(reply),
            Self::Begin(_) | Self::End => None,
        }
    }
}

#[derive(Clone, Copy, Default, PartialEq, Eq)]
enum Life {
    #[default]
    Runs,
    Over,
    /// Ingen väntar på tråden längre.
    Left,
}

/// Det tråden delar med den som matar den.
#[derive(Default)]
pub struct Shared {
    closed: AtomicBool,
    life: Mutex<Life>,
    changed: Condvar,
    /// Varför den senaste bilden gick genom minnet, fast någon kunde rita den.
    obstacle: AtomicU8,
    /// Någon väntar på nästa bild.
    hungry: AtomicBool,
}

const OBSTACLES: [Option<&str>; 3] = [None, Some("kretsens bilder går inte att dela"), Some("för många bilder väntar på att ritas")];

impl Shared {
    pub fn close(&self) {
        self.closed.store(true, Relaxed);
    }

    pub fn hurry(&self, late: bool) {
        self.hungry.store(late, Relaxed);
    }

    pub fn obstacle(&self) -> Option<&'static str> {
        OBSTACLES[usize::from(self.obstacle.load(Relaxed))]
    }

    fn life(&self) -> MutexGuard<'_, Life> {
        self.life.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Väntar in att tråden slutar. Annars har den fastnat i kretsen, och lämnas.
    pub fn wait(&self, ndk: &Ndk, time: Duration) {
        let runs = |life: &mut Life| *life == Life::Runs;
        let (mut life, _) = self.changed.wait_timeout_while(self.life(), time, runs).unwrap_or_else(|e| e.into_inner());
        if *life == Life::Runs {
            *life = Life::Left;
            ndk.stuck.fetch_add(1, Relaxed);
        }
    }
}

/// Säger till när tråden är slut, hur den än tog slut.
struct Guard(Arc<Ndk>, Arc<Shared>);

impl Drop for Guard {
    fn drop(&mut self) {
        let mut life = self.1.life();
        if std::mem::replace(&mut *life, Life::Over) == Life::Left {
            self.0.stuck.fetch_sub(1, Relaxed);
        }
        self.1.changed.notify_all();
    }
}

enum State {
    /// Kretsen har den.
    Waiting { time: i64, direct: bool },
    Hidden,
    Ready { time: i64, pixels: Pixels },
}

struct Entry {
    state: State,
    reply: Reply,
}

/// En avkodare i gång. Den släpps före sin läsare.
struct Run {
    codec: Decoder,
    reader: Arc<Reader>,
    begin: Begin,
    /// Bilderna går att rita som de är.
    shared: bool,
    /// Bilder in och ut sedan början.
    given: usize,
    got: usize,
    since: Instant,
    /// Kretsen vet att inget mer kommer, och har lämnat allt.
    ended: bool,
    empty: bool,
}

pub struct Worker {
    ndk: Arc<Ndk>,
    shared: Arc<Shared>,
    codec: Codec,
    run: Option<Run>,
    /// Öppnad men inte i gång än.
    fresh: Option<Decoder>,
    jobs: VecDeque<Job>,
    entries: VecDeque<Entry>,
    /// En färdig bild som väntar på en plats: dess nummer hos kretsen, tid, och sedan när.
    held: Option<(usize, i64, Instant)>,
    /// Den senaste bilden väntade förgäves på en plats. Tills en blir ledig gör ingen om det.
    tight: bool,
    /// Bilder som någon har kvar och inte har ritat.
    out: Arc<AtomicUsize>,
    /// En tom bild, för dolda bilder.
    blank: Option<(Shape, Pixels)>,
}

/// Så länge får en färdig bild dröja till läsaren.
const ARRIVAL: Duration = Duration::from_secs(1);
/// Så länge väntar en bild på att en plats blir ledig, när någon vill ha den, innan den
/// kopieras i stället.
const ROOM: Duration = Duration::from_millis(30);

fn gone(why: &str) -> Fault {
    Fault::Gone(why.into())
}

fn broke(code: i32) -> Fault {
    Fault::Gone(format!("MediaCodec slutade fungera ({code})"))
}

fn mime(codec: Codec) -> &'static std::ffi::CStr {
    match codec {
        Codec::H264 => c"video/avc",
        Codec::Hevc => c"video/hevc",
        Codec::Vp9 => c"video/x-vnd.on2.vp9",
        Codec::Av1 => c"video/av01",
    }
}

fn first(ndk: &Arc<Ndk>, codec: Codec, any: bool) -> Result<(Decoder, String), Fault> {
    let decoder = Decoder::new(ndk, mime(codec)).ok_or_else(|| Fault::Never("telefonen har ingen avkodare för formatet".into()))?;
    let name = decoder.name();
    // Googles egna i programvara. "c2.google." är däremot kretsar i deras telefoner.
    if !any && name.as_ref().is_some_and(|name| name.starts_with("OMX.google.") || name.starts_with("c2.android.")) {
        return Err(Fault::Never("telefonen har bara en avkodare i programvara för formatet".into()));
    }
    Ok((decoder, name.map_or("MediaCodec".into(), |name| format!("{name} (MediaCodec)"))))
}

impl Worker {
    pub fn run(ndk: Arc<Ndk>, shared: Arc<Shared>, codec: Codec, any: bool, queue: Receiver<Job>, opened: Sender<Result<String, Fault>>) {
        let _guard = Guard(ndk.clone(), shared.clone());
        let decoder = match first(&ndk, codec, any) {
            Ok((decoder, name)) => {
                let _ = opened.send(Ok(name));
                decoder
            }
            Err(fault) => {
                let _ = opened.send(Err(fault));
                return;
            }
        };
        let (jobs, entries, out) = (VecDeque::new(), VecDeque::new(), Arc::default());
        let mut worker = Self { ndk, shared, codec, run: None, fresh: Some(decoder), jobs, entries, held: None, tight: false, out, blank: None };
        if let Some(fault) = worker.work(&queue) {
            // Det första svaret säger felet. De andra släpps.
            let replies = worker.entries.drain(..).map(|entry| entry.reply).chain(worker.jobs.drain(..).filter_map(Job::reply)).collect::<Vec<_>>();
            for reply in replies {
                reply.fail(fault.clone());
            }
            drop(worker);
            queue.into_iter().filter_map(Job::reply).for_each(|reply| reply.fail(fault.clone()));
        }
    }

    /// Tills ingen vill ha bilderna längre, eller något går fel.
    fn work(&mut self, queue: &Receiver<Job>) -> Option<Fault> {
        let mut quiet = 0u32;
        loop {
            loop {
                match queue.try_recv() {
                    Ok(job) => self.jobs.push_back(job),
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => return None,
                }
            }
            match self.step() {
                Ok(true) => {
                    quiet = 0;
                    continue;
                }
                Ok(false) => quiet += 1,
                Err(fault) => return Some(fault),
            }
            // Kretsen säger inte till, så den tillfrågas. Alltmer sällan när inget händer,
            // som i paus.
            let next = if self.jobs.is_empty() && self.entries.is_empty() {
                queue.recv().map_err(|_| RecvTimeoutError::Disconnected)
            } else {
                let nap = if quiet > 60 { 50 } else { 10.min(1 << quiet.min(4)) };
                queue.recv_timeout(Duration::from_millis(nap))
            };
            match next {
                Ok(job) => self.jobs.push_back(job),
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => return None,
            }
        }
    }

    /// Ett varv. Falskt när inget hände.
    fn step(&mut self) -> Result<bool, Fault> {
        let given = self.input()?;
        let got = self.output()?;
        self.settle();
        if self.run.as_ref().is_some_and(|run| run.begin.open && run.got == 0 && run.given >= 20 && run.since.elapsed() > ARRIVAL) {
            self.ndk.no_open.fetch_or(1 << self.codec as u8, Relaxed);
            return Err(gone("kretsen började inte på bilden"));
        }
        Ok(given || got)
    }

    fn input(&mut self) -> Result<bool, Fault> {
        let mut moved = false;
        while let Some(job) = self.jobs.pop_front() {
            let back = self.job(job)?;
            if let Some(job) = back {
                self.jobs.push_front(job);
                break;
            }
            moved = true;
        }
        Ok(moved)
    }

    /// Lämnar tillbaka jobbet när kretsen inte har plats än.
    fn job(&mut self, job: Job) -> Result<Option<Job>, Fault> {
        match job {
            Job::Hidden(reply) => self.entries.push_back(Entry { state: State::Hidden, reply }),
            Job::Picture { data, time, direct, reply } => {
                if !self.give(&data, time)? {
                    return Ok(Some(Job::Picture { data, time, direct, reply }));
                }
                self.entries.push_back(Entry { state: State::Waiting { time, direct }, reply });
            }
            Job::Silent { data, time, reply } => {
                if !self.give(&data, time)? {
                    return Ok(Some(Job::Silent { data, time, reply }));
                }
                self.entries.push_back(Entry { state: State::Hidden, reply });
            }
            Job::End => {
                if !self.end()? {
                    return Ok(Some(Job::End));
                }
            }
            Job::Begin(begin) => {
                // Allt som är på väg ska ut först.
                if self.held.is_some() || self.entries.iter().any(|entry| matches!(entry.state, State::Waiting { .. })) {
                    self.end()?;
                    return Ok(Some(Job::Begin(begin)));
                }
                self.begin(begin)?;
            }
        }
        Ok(None)
    }

    fn give(&mut self, data: &[u8], time: i64) -> Result<bool, Fault> {
        let run = self.run.as_mut().filter(|run| !run.ended).ok_or_else(|| gone("ingen avkodare"))?;
        let given = run.codec.give(data, time as u64, 0).map_err(|code| if code == 0 { gone("bilden är större än kretsens plats") } else { broke(code) })?;
        if given {
            if run.given == 0 {
                run.since = Instant::now();
            }
            run.given += 1;
        }
        Ok(given)
    }

    /// Säger att inget mer kommer, så att kretsen lämnar allt den har.
    fn end(&mut self) -> Result<bool, Fault> {
        if let Some(run) = self.run.as_mut().filter(|run| !run.ended) {
            run.ended = run.codec.give(&[], 0, END).map_err(broke)?;
            return Ok(run.ended);
        }
        Ok(true)
    }

    fn begin(&mut self, begin: Begin) -> Result<(), Fault> {
        // Samma form: då räcker det att kretsen glömmer det den har.
        if let Some(run) = self.run.as_mut().filter(|run| run.begin.shape == begin.shape && run.begin.direct == begin.direct)
            && run.codec.flush().is_ok()
        {
            (run.begin, run.given, run.got, run.ended, run.empty) = (begin, 0, 0, false, false);
            return Ok(());
        }
        // Den gamla ger tillbaka kretsen före den nya.
        self.run = None;
        let shape = begin.shape;
        let formats = if shape.deep { &[P010, FLEXIBLE][..] } else { &[FLEXIBLE] };
        let usages = if begin.direct { &[READ | SAMPLED, READ][..] } else { &[READ] };
        let images = if begin.direct { most(&shape) + 2 } else { 4 };
        let (_, _, w, h) = shape.visible;
        let settings = Settings { mime: mime(self.codec), size: (w, h), most: (shape.coded.0 * shape.coded.1 * 3 / 4).max(512 << 10), private: [&begin.private[0], &begin.private[1]] };
        let mut code = 0;
        for (&usage, &format) in usages.iter().flat_map(|usage| formats.iter().map(move |format| (usage, format))) {
            let made = Reader::new(&self.ndk, shape.coded, format, usage, images).and_then(|reader| Ok((reader.window()?, reader)));
            let (window, reader) = match made {
                Ok((window, reader)) => (window, Arc::new(reader)),
                Err(error) => {
                    code = error;
                    continue;
                }
            };
            let codec = self.fresh.take().or_else(|| Decoder::new(&self.ndk, mime(self.codec)));
            let mut codec = codec.ok_or_else(|| gone("kretsen är upptagen"))?;
            match codec.start(&settings, window) {
                Ok(()) => {
                    let shared = usage & SAMPLED != 0;
                    self.run = Some(Run { codec, reader, begin, shared, given: 0, got: 0, since: Instant::now(), ended: false, empty: false });
                    return Ok(());
                }
                Err(error) if TAKEN.contains(&error) => return Err(Fault::Gone(format!("kretsen är upptagen ({error})"))),
                Err(error) => code = error,
            }
        }
        Err(Fault::Never(format!("MediaCodec klarar inte strömmen ({code})")))
    }

    fn output(&mut self) -> Result<bool, Fault> {
        let Some(run) = &mut self.run else { return Ok(false) };
        if self.held.is_none() {
            if run.empty {
                return Ok(false);
            }
            match run.codec.output().map_err(broke)? {
                Output::Nothing => return Ok(false),
                Output::News => return Ok(true),
                Output::Picture(at, info) => {
                    run.empty = info.flags & END != 0;
                    let wanted = |entry: &Entry| matches!(entry.state, State::Waiting { time, .. } if time == info.time);
                    if run.empty && info.size == 0 || !self.entries.iter().any(wanted) {
                        run.codec.release(at, false).map_err(broke)?;
                    } else {
                        self.held = Some((at, info.time, Instant::now()));
                    }
                }
            }
        }
        if !self.fetch()? {
            return Ok(false);
        }
        let empty = self.run.as_ref().is_some_and(|run| run.empty);
        self.missing(empty)?;
        Ok(true)
    }

    /// Hämtar bilden som väntar. Falskt när den får vänta på en plats.
    fn fetch(&mut self) -> Result<bool, Fault> {
        let (Some((at, time, since)), Some(run)) = (self.held, &mut self.run) else { return Ok(true) };
        let found = self.entries.iter_mut().find_map(|entry| match entry.state {
            State::Waiting { time: own, direct } if own == time => Some((entry, direct)),
            _ => None,
        });
        let Some((_, direct)) = found else { return Ok(true) };
        let wanted = direct && hinder().is_none();
        let most = most(&run.begin.shape);
        let full = self.out.load(Relaxed) >= most;
        if wanted && run.shared && full {
            // I paus är det gott om tid. Annars släpper den som ritar snart en, men är det vi
            // som har bilderna, för att de väntar på sin tur, kommer det ingen plats.
            let own = self.entries.iter().filter(|entry| matches!(entry.state, State::Ready { pixels: Pixels::Card { .. }, .. })).count();
            let patient = own + 3 < most && !self.tight && since.elapsed() < ROOM;
            if patient || !self.shared.hungry.load(Relaxed) {
                return Ok(false);
            }
        }
        self.tight = full;
        self.held = None;
        run.codec.release(at, true).map_err(broke)?;
        let start = Instant::now();
        let image = loop {
            match run.reader.next() {
                Ok(Some(image)) => break image,
                Ok(None) if self.shared.closed.load(Relaxed) => return Err(gone("strömmen är slut")),
                Ok(None) if start.elapsed() > ARRIVAL => return Err(gone(SILENT)),
                Ok(None) => std::thread::sleep(Duration::from_micros(300)),
                Err(code) if run.got == 0 => return Err(Fault::Never(format!("kretsens bild går inte att hämta ({code})"))),
                Err(code) => return Err(broke(code)),
            }
        };
        let surface = Surface::new(image, run.begin.shape).map_err(Fault::Never)?;
        if run.got == 0 {
            surface.readable().map_err(Fault::Never)?;
        }
        run.got += 1;
        let shared = run.shared && surface.hardware().is_some();
        self.shared.obstacle.store(if !wanted { 0 } else if !shared { 1 } else { 2 * u8::from(full) }, Relaxed);
        let pixels = if wanted && shared && !full {
            Pixels::Card { owner: Arc::new(surface.counted(&self.out)), at: (0, 0) }
        } else {
            surface.copy().map_err(Fault::Gone)?
        };
        for entry in &mut self.entries {
            if matches!(entry.state, State::Waiting { time: own, .. } if own == time) {
                entry.state = State::Ready { time, pixels };
                break;
            }
        }
        Ok(true)
    }

    /// Hoppade kretsen över en bild? Den lämnar dem i visningsordning, så när två senare
    /// har kommit kommer den inte.
    fn missing(&self, empty: bool) -> Result<(), Fault> {
        for entry in &self.entries {
            let State::Waiting { time, .. } = entry.state else { continue };
            let later = self.entries.iter().filter(|other| matches!(other.state, State::Ready { time: other, .. } if other > time)).count();
            if later >= 2 || empty {
                return Err(gone("kretsen hoppade över en bild"));
            }
        }
        Ok(())
    }

    /// Svarar på allt som är klart, i den ordning bilderna kom.
    fn settle(&mut self) {
        while self.entries.front().is_some_and(|entry| !matches!(entry.state, State::Waiting { .. })) {
            let Some(entry) = self.entries.pop_front() else { return };
            let pixels = match entry.state {
                State::Ready { pixels, .. } => pixels,
                _ => self.blank(),
            };
            // Kretsen säger inte om något i bilden var fel. Det syns bara på det som
            // förledet vet.
            entry.reply.done(pixels, true);
        }
    }

    fn blank(&mut self) -> Pixels {
        let shape = self.run.as_ref().map_or(Shape { coded: (2, 2), visible: (0, 0, 2, 2), deep: false }, |run| run.begin.shape);
        if self.blank.as_ref().is_none_or(|(old, _)| *old != shape) {
            self.blank = Some((shape, grey(&shape)));
        }
        self.blank.as_ref().map_or_else(|| grey(&shape), |(_, pixels)| pixels.clone())
    }
}
