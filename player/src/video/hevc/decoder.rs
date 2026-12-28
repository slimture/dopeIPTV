//! Avkodaren: från paket till färdiga bilder i visningsordning.
//!
//! Med flera trådar avkodas flera bilder samtidigt. En bild som bygger på
//! en annan väntar in raderna den behöver, se `frame.rs`.
use std::any::Any;
use std::collections::VecDeque;
use std::panic::{AssertUnwindSafe, catch_unwind, resume_unwind};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;

use super::cabac::Cabac;
use super::ctu::Info;
use super::frame::{Format, Frame, FrameBuf, FrameInfo, Recycler};
use super::frontend::Frontend;
use super::picture::{Event, Picture, Shown};
use super::rows;
use super::sps::Sps;
use crate::demux::Packet;
use crate::video::budget::{Budget, Charge, TOO_MUCH};
use crate::video::effort;

/// En bild att avkoda, med bilderna den bygger på i samma ordning som
/// `Picture::refs`.
struct Job {
    number: u64,
    picture: Box<Picture>,
    frame: Arc<FrameBuf>,
    refs: Vec<Arc<FrameBuf>>,
    verify: bool,
    coarse: bool,
}

/// Hur det gick. `hash` är om bildens kontrollsumma stämde, när den
/// fanns och skulle jämföras.
struct Outcome {
    number: u64,
    hash: Option<bool>,
    /// Avkodningen gick sönder, se `Decoder::survive`.
    panic: Option<Box<dyn Any + Send>>,
}

/// Arbetsminne som följer med från bild till bild.
#[derive(Default)]
struct Bench {
    info: Info,
    cabac: Cabac,
}

/// Ser till att bilden blir färdig vad som än händer, så att ingen blir
/// stående och väntar på den.
struct Finish<'a>(&'a FrameBuf);

impl Drop for Finish<'_> {
    fn drop(&mut self) {
        if std::thread::panicking() {
            self.0.set_damaged();
        }
        self.0.finish();
    }
}

fn run(job: &Job, bench: &mut Bench) -> Outcome {
    let (picture, frame) = (&*job.picture, &*job.frame);
    let finish = Finish(frame);
    let refs: Vec<&FrameBuf> = job.refs.iter().map(|frame| &**frame).collect();
    if frame.format.bytes() == 1 {
        rows::decode::<u8>(picture, job.coarse, frame, &refs, &mut bench.info, &mut bench.cabac);
    } else {
        rows::decode::<u16>(picture, job.coarse, frame, &refs, &mut bench.info, &mut bench.cabac);
    }
    // En bild är inte helare än dem den bygger på.
    for reference in &refs[..picture.curr_refs().min(refs.len())] {
        reference.wait(usize::MAX);
        if reference.damaged() {
            frame.inherit();
        }
    }
    let hash = picture.hash.as_ref().filter(|_| job.verify).map(|hash| frame.matches(hash));
    if hash == Some(false) {
        frame.set_damaged();
    }
    drop(finish);
    Outcome { number: job.number, hash, panic: None }
}

/// Som `run`, men ett fel i avkodaren själv stannar här och följer med
/// i svaret. Bilden är då skadad.
fn guarded(job: &Job, bench: &mut Bench) -> Outcome {
    catch_unwind(AssertUnwindSafe(|| run(job, bench))).unwrap_or_else(|panic| {
        // Arbetsminnet går inte att lita på efter det.
        *bench = Bench::default();
        Outcome { number: job.number, hash: None, panic: Some(panic) }
    })
}

/// Anropas från en annan tråd när en bild har blivit färdig.
type Waker = Arc<dyn Fn() + Send + Sync>;

/// Trådarna som avkodar. De tar bilderna i den ordning de kommer.
struct Pool {
    jobs: Option<Sender<Job>>,
    outcomes: Receiver<Outcome>,
    workers: Vec<JoinHandle<()>>,
}

impl Pool {
    fn new(threads: usize, waker: &Arc<Mutex<Option<Waker>>>) -> Self {
        let (jobs, queue) = channel::<Job>();
        let (report, outcomes) = channel();
        let queue = Arc::new(Mutex::new(queue));
        let workers = (0..threads)
            .map(|_| {
                let (queue, report, waker) = (queue.clone(), report.clone(), waker.clone());
                let effort = effort::here();
                std::thread::spawn(move || {
                    effort::join(effort);
                    let mut bench = Bench::default();
                    loop {
                        let job = queue.lock().unwrap_or_else(|e| e.into_inner()).recv();
                        let Ok(job) = job else { break };
                        let outcome = guarded(&job, &mut bench);
                        drop(job);
                        effort::tick();
                        if report.send(outcome).is_err() {
                            break;
                        }
                        let waker = waker.lock().unwrap_or_else(|e| e.into_inner()).clone();
                        if let Some(waker) = waker {
                            waker();
                        }
                    }
                })
            })
            .collect();
        Self { jobs: Some(jobs), outcomes, workers }
    }
}

impl Drop for Pool {
    fn drop(&mut self) {
        // Kön stängs, och trådarna gör klart det som ligger i den.
        self.jobs = None;
        for worker in self.workers.drain(..) {
            let _ = worker.join();
        }
    }
}

/// En bild som ska visas när den är färdig.
struct Pending {
    frame: Arc<FrameBuf>,
    info: FrameInfo,
}

/// Avkodar HEVC i programvara. Mata in med `push` (byteström, bilaga B)
/// eller `configure` och `push_sample` (Matroska och MP4), och hämta
/// bilderna med `next_frame`.
pub struct Decoder {
    frontend: Frontend,
    /// Händelser att ta före dem i förledet, se `resume`.
    early: VecDeque<Event>,
    /// Stanna vid nästa startpunkt, och om det har hänt.
    pause: bool,
    paused: bool,
    /// Ytorna som bildminnet håller, efter nummer.
    surfaces: Vec<(u32, Arc<FrameBuf>)>,
    recycler: Arc<Recycler>,
    pub(in crate::video) budget: Budget,
    /// Trådarnas arbetsminne för bilder av den formen.
    benches: Option<(Format, Charge)>,
    /// Grå bild att bygga på när den rätta saknas.
    grey: Option<Arc<FrameBuf>>,
    bench: Bench,
    threads: usize,
    pool: Option<Pool>,
    waker: Arc<Mutex<Option<Waker>>>,
    /// Bilderna som avkodas just nu.
    running: Vec<u64>,
    jobs: u64,
    /// Bilder i visningsordning som väntar på att bli färdiga.
    pending: VecDeque<Pending>,
    /// Strömmen är slut: vänta in allt.
    flushing: bool,
    /// Jämför varje bild med kontrollsumman i strömmen, när den finns.
    /// En bild som inte stämmer räknas som skadad.
    pub verify_hash: bool,
    /// Bilder vars kontrollsumma stämde, och som inte stämde.
    pub hash_matches: u64,
    pub hash_mismatches: u64,
    /// Bilder som inte gick att avkoda för att strömmen använder något
    /// vi inte stöder, och vad det senast var.
    pub refused: u64,
    /// Bilder som inte filtrerades, se `set_coarse`.
    pub coarsened: u64,
    coarse: bool,
    pub unsupported: Option<&'static str>,
    /// Ett fel i avkodaren själv (en panik) medan en bild avkodas går
    /// vidare till den som anropar, i vilken tråd det än hände. Med
    /// `survive` blir bilden i stället skadad och felet räknas i
    /// `crashes`, så att resten av strömmen går att se.
    pub survive: bool,
    pub crashes: u64,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

/// Bildens form enligt sekvensens parametrar.
pub(in crate::video) fn format(sps: &Sps) -> Format {
    Format {
        width: sps.width as usize,
        height: sps.height as usize,
        chroma: sps.chroma_array_type(),
        depth_luma: sps.bit_depth_luma,
        depth_chroma: sps.bit_depth_chroma,
    }
}

impl Decoder {
    pub fn new() -> Self {
        Self {
            frontend: Frontend::new(),
            early: VecDeque::new(),
            pause: false,
            paused: false,
            surfaces: Vec::new(),
            recycler: Arc::default(),
            budget: Budget::default(),
            benches: None,
            grey: None,
            bench: Bench::default(),
            threads: 1,
            pool: None,
            waker: Arc::default(),
            running: Vec::new(),
            jobs: 0,
            pending: VecDeque::new(),
            flushing: false,
            verify_hash: true,
            hash_matches: 0,
            hash_mismatches: 0,
            refused: 0,
            coarsened: 0,
            coarse: false,
            unsupported: None,
            survive: false,
            crashes: 0,
        }
    }

    /// Hur många trådar som avkodar. Med fler än en avkodas flera bilder
    /// samtidigt, och bilderna kommer då ut senare: som mest en bild färre
    /// än det finns trådar. Efter `finish` kommer allt ut.
    pub fn set_threads(&mut self, threads: usize) {
        let threads = threads.clamp(1, 64);
        if threads != self.threads {
            while !self.running.is_empty() {
                self.collect(true);
            }
            self.pool = None;
            self.benches = None;
            self.threads = threads;
        }
    }

    /// Från och med nästa bild som avkodas hoppas kantfiltret och SAO över i
    /// bilder som inga andra bygger på. Det går fortare, och felet syns bara i
    /// de bilderna.
    pub fn set_coarse(&mut self, coarse: bool) {
        self.coarse = coarse;
    }

    /// Tolken som avkodaren matar: där står vad som har hoppats över
    /// och gått förlorat, och där ställs tålamodet in.
    pub fn frontend(&mut self) -> &mut Frontend {
        &mut self.frontend
    }

    /// Fortsätter där någon annan slutade, med dess förled och det som den
    /// inte hann med.
    #[doc(hidden)]
    pub fn resume(&mut self, front: Frontend, events: VecDeque<Event>) {
        (self.frontend, self.pause, self.paused) = (front, false, false);
        self.early.extend(events);
    }

    /// Stannar vid nästa bild som det går att börja på.
    pub(in crate::video) fn pause(&mut self) {
        self.pause = true;
    }

    /// Lämnar ifrån sig strömmen, när avkodaren har stannat och allt före är
    /// hämtat.
    pub(in crate::video) fn release(&mut self) -> Option<(Frontend, VecDeque<Event>)> {
        if !self.paused || !self.pending.is_empty() {
            return None;
        }
        (self.pause, self.paused) = (false, false);
        self.surfaces.clear();
        Some((std::mem::take(&mut self.frontend), std::mem::take(&mut self.early)))
    }

    /// Förledet har fått mer.
    pub(in crate::video) fn advance(&mut self) {
        self.flushing = false;
    }

    /// Ett paket ur en byteström, till exempel från en transportström.
    /// Hämta bilderna med `next_frame` efter varje paket: det är då
    /// paketet avkodas.
    pub fn push(&mut self, packet: &Packet) {
        self.flushing = false;
        self.frontend.push(packet);
    }

    /// Spårets inställningar ur Matroska eller MP4 (hvcC).
    pub fn configure(&mut self, private: &[u8]) -> bool {
        self.frontend.configure(private)
    }

    /// En hel åtkomstenhet där varje NAL-enhet har sin längd före sig.
    pub fn push_sample(&mut self, data: &[u8], pts: Option<u64>) {
        self.flushing = false;
        self.frontend.push_sample(data, pts);
    }

    /// En NAL-enhet utan startkod.
    pub fn push_nal(&mut self, nal: &[u8], pts: Option<u64>) {
        self.flushing = false;
        self.frontend.push_nal(nal, pts);
    }

    pub fn end_of_access_unit(&mut self) {
        self.frontend.end_of_access_unit();
    }

    /// Något saknas före nästa inmatning.
    pub fn discontinuity(&mut self) {
        self.frontend.discontinuity();
    }

    /// Strömmen är slut: hämta det sista med `next_frame`.
    pub fn finish(&mut self) {
        self.frontend.finish();
        self.flushing = true;
    }

    /// Anropas från en annan tråd varje gång en bild blir färdig, så att
    /// den som väntar vet när det är värt att fråga `ready` igen.
    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        *self.waker.lock().unwrap_or_else(|e| e.into_inner()) = Some(waker);
    }

    /// Är nästa bild färdig att hämta med `next_frame`?
    pub fn ready(&self) -> bool {
        self.pending.front().is_some_and(|head| head.frame.finished())
    }

    /// Nästa bild i visningsordning. `None` när det inte finns någon
    /// färdig bild: mata in mer, eller säg `finish`.
    pub fn next_frame(&mut self) -> Option<Frame> {
        self.next(false)
    }

    /// Som `next_frame`, men väntar på bilder som håller på att avkodas.
    pub fn wait_frame(&mut self) -> Option<Frame> {
        self.next(true)
    }

    fn next(&mut self, wait: bool) -> Option<Frame> {
        loop {
            self.collect(false);
            if self.pending.front().is_some_and(|head| head.frame.finished()) {
                let head = self.pending.pop_front()?;
                return Some(Frame::new(head.frame, head.info));
            }
            // Fullt: en bild ska bli klar innan nästa tas in. Det gäller
            // också när så många bilder väntar på den som ska visas först.
            if self.running.len() >= self.threads || self.pending.len() >= self.threads {
                self.collect(true);
                continue;
            }
            let event = if self.paused { None } else { self.early.pop_front().or_else(|| self.frontend.next()) };
            match event {
                Some(Event::Decode(picture)) if self.pause && picture.irap => {
                    self.early.push_front(Event::Decode(picture));
                    self.paused = true;
                }
                Some(Event::Decode(picture)) => {
                    if let Some(picture) = self.decode(picture) {
                        // Bilderna före tar minnet. De ska ut först, och är färdiga.
                        self.early.push_front(Event::Decode(picture));
                    }
                }
                Some(Event::Show(shown)) => self.show(shown),
                Some(Event::Free(id)) => self.surfaces.retain(|(other, _)| *other != id),
                None if (self.flushing || wait) && !self.running.is_empty() => self.collect(true),
                None => return None,
            }
        }
    }

    /// Tar emot besked om bilder som är klara. Med `wait` väntar den på
    /// minst ett.
    fn collect(&mut self, mut wait: bool) {
        loop {
            let Some(pool) = &self.pool else { return };
            let outcome = if wait { pool.outcomes.recv().ok() } else { pool.outcomes.try_recv().ok() };
            let Some(outcome) = outcome else {
                if wait {
                    // Trådarna är borta: inget mer blir klart.
                    self.running.clear();
                }
                return;
            };
            wait = false;
            self.record(outcome);
        }
    }

    fn record(&mut self, outcome: Outcome) {
        self.running.retain(|&number| number != outcome.number);
        if let Some(panic) = outcome.panic {
            if !self.survive {
                resume_unwind(panic);
            }
            self.crashes += 1;
        }
        match outcome.hash {
            Some(true) => self.hash_matches += 1,
            Some(false) => self.hash_mismatches += 1,
            None => {}
        }
    }

    fn surface(&self, id: u32) -> Option<&Arc<FrameBuf>> {
        self.surfaces.iter().find(|(other, _)| *other == id).map(|(_, frame)| frame)
    }

    /// Finns det minne till en bild till, och till en grå i stället för dem som saknas?
    fn make_room(&mut self, format: Format) -> bool {
        if self.benches.as_ref().is_none_or(|(other, _)| *other != format) {
            self.benches = Some((format, self.budget.lent.charge(self.threads * Info::memory(&format))));
        }
        let budget = self.budget.clone();
        let recycler = self.recycler.clone();
        let fewer = |least: usize| {
            let more = self.running.len() > least;
            if more {
                self.collect(true);
            }
            more
        };
        budget.make_room(2 * format.memory(), fewer, |most| recycler.shrink(most)).is_ok()
    }

    /// Ger tillbaka bilden när den ryms först sedan de som väntar har hämtats.
    #[must_use]
    fn decode(&mut self, picture: Box<Picture>) -> Option<Box<Picture>> {
        let sps = &picture.sps;
        let refusal = sps.unsupported().or(sps.range.cabac_bypass_alignment_enabled.then_some("cabac_bypass_alignment"));
        if let Some(what) = refusal {
            self.refused += 1;
            self.unsupported = Some(what);
            return None;
        }
        let format = format(sps);
        if !self.make_room(format) {
            if self.pending.front().is_some_and(|head| head.frame.finished()) {
                return Some(picture);
            }
            self.refused += 1;
            self.budget.refused += 1;
            self.unsupported = Some(TOO_MUCH);
            return None;
        }
        let frame = Arc::new(self.recycler.frame(format, &self.budget.lent));
        // Bilder som saknas eller har en annan form ersätts med en grå.
        let mut refs = Vec::with_capacity(picture.refs.len());
        for reference in &picture.refs {
            let found = reference.id.and_then(|id| self.surface(id));
            match found.filter(|found| found.format == format) {
                Some(found) => refs.push(found.clone()),
                None => {
                    let grey = self.grey.take().filter(|grey| grey.format == format);
                    let grey = grey.unwrap_or_else(|| Arc::new(FrameBuf::grey(format, &self.budget.lent)));
                    refs.push(grey.clone());
                    self.grey = Some(grey);
                }
            }
        }
        self.jobs += 1;
        let id = picture.id;
        self.surfaces.retain(|(other, _)| *other != id);
        self.surfaces.push((id, frame.clone()));
        let coarse = self.coarse && picture.is_alone();
        self.coarsened += u64::from(coarse);
        // Summan gäller den filtrerade bilden.
        let job = Job { number: self.jobs, picture, frame, refs, verify: self.verify_hash && !coarse, coarse };
        if self.threads == 1 {
            let outcome = guarded(&job, &mut self.bench);
            self.record(outcome);
            return None;
        }
        let pool = self.pool.get_or_insert_with(|| Pool::new(self.threads, &self.waker));
        self.running.push(job.number);
        if let Some(jobs) = &pool.jobs
            && let Err(refused) = jobs.send(job)
        {
            // Ingen tråd tar emot: gör det här i stället.
            let outcome = guarded(&refused.0, &mut self.bench);
            self.record(outcome);
        }
        None
    }

    fn show(&mut self, shown: Shown) {
        let Some(frame) = self.surface(shown.id).cloned() else { return };
        let info = FrameInfo::new(&shown);
        self.pending.push_back(Pending { frame, info });
    }
}
