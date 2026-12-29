//! Avkodning av H.264 i mjukvara (ITU-T H.264, kapitel 7 till 9): från
//! det `Frontend` lämnar ut till färdiga bilder i visningsordning.
//!
//! Varje bild avkodas av en egen tråd, och en bild som hämtar från en
//! annan väntar på de rader den behöver. Så går flera bilder samtidigt
//! också när varje bild är en enda skiva.
mod bits;
pub(super) mod cabac;
mod cavlc;
mod conceal;
pub(super) mod deblock;
mod filter;
pub(super) mod inter;
pub(super) mod intra;
mod job;
mod mb;
mod motion;
#[cfg(target_arch = "aarch64")]
pub(super) mod neon;
mod picture;
pub(super) mod pixel;
mod recon;
mod scribe;
#[cfg(target_arch = "x86_64")]
pub(super) mod sse2;
mod surface;
mod syntax;
pub(super) mod tables;
pub(super) mod transform;

use std::collections::{HashMap, VecDeque};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;

use self::job::{Rewrite, Share};
use self::picture::Frame;
use self::pixel::Pixel;
use self::surface::{Pool, Progress, Surface, Writer};
use super::{Event, Frontend, Picture, Shown, Structure, Trust};
use crate::demux::{ColourInfo, Packet};
use crate::video as shared;
use crate::video::effort;
use crate::video::lanes::Path;
use crate::video::budget::{Budget, Ledger, TOO_MUCH};

pub use self::mb::Coverage;
pub(in crate::video) use self::tables::{SCAN_4X4, SCAN_8X8};
pub use self::mb::seen::NAMES as COVERAGE_NAMES;

/// För proven: med `on` räknas allt ett prov i taget, också där det
/// finns en snabbare väg med SIMD. Gäller alla avkodare i processen.
#[doc(hidden)]
pub fn plain(on: bool) {
    let best = Path::all().pop().unwrap_or(Path::PLAIN);
    if on { Path::PLAIN } else { best }.choose();
}

type Task = Box<dyn FnOnce() + Send>;
type Waker = Arc<dyn Fn() + Send + Sync>;

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

struct Queue {
    tasks: VecDeque<Task>,
    /// Bilder som väntar eller avkodas.
    busy: usize,
    quit: bool,
}

/// Det trådarna delar.
struct Crew {
    queue: Mutex<Queue>,
    more: Condvar,
    less: Condvar,
    waker: Mutex<Option<Waker>>,
    panics: AtomicU64,
}

impl Crew {
    fn run(&self, task: Task) {
        // En bild som inte gick att avkoda får inte ta resten med sig:
        // dess yta märks som skadad när den som skriver försvinner.
        if catch_unwind(AssertUnwindSafe(task)).is_err() {
            self.panics.fetch_add(1, Ordering::Relaxed);
        }
    }

    fn done(&self) {
        lock(&self.queue).busy -= 1;
        self.less.notify_all();
        let waker = lock(&self.waker).clone();
        if let Some(waker) = waker {
            waker();
        }
    }
}

/// Trådarna som avkodar. Utan trådar avkodas bilden där den lämnas in.
struct Threads {
    crew: Arc<Crew>,
    handles: Vec<JoinHandle<()>>,
}

impl Threads {
    fn new(count: usize) -> Self {
        let crew = Arc::new(Crew {
            queue: Mutex::new(Queue { tasks: VecDeque::new(), busy: 0, quit: false }),
            more: Condvar::new(),
            less: Condvar::new(),
            waker: Mutex::new(None),
            panics: AtomicU64::new(0),
        });
        let handles = (0..if count > 1 { count } else { 0 })
            .map(|_| {
                let (crew, effort) = (crew.clone(), effort::here());
                std::thread::spawn(move || {
                    effort::join(effort);
                    loop {
                        let task = {
                            let mut queue = lock(&crew.queue);
                            loop {
                                if queue.quit {
                                    return;
                                }
                                if let Some(task) = queue.tasks.pop_front() {
                                    break task;
                                }
                                queue = crew.more.wait(queue).unwrap_or_else(|e| e.into_inner());
                            }
                        };
                        crew.run(task);
                        effort::tick();
                        crew.done();
                    }
                })
            })
            .collect();
        Self { crew, handles }
    }

    fn submit(&self, task: Task) {
        if self.handles.is_empty() {
            self.crew.run(task);
            return;
        }
        let mut queue = lock(&self.crew.queue);
        queue.tasks.push_back(task);
        queue.busy += 1;
        drop(queue);
        self.crew.more.notify_one();
    }

    fn busy(&self) -> usize {
        lock(&self.crew.queue).busy
    }

    /// Väntar tills färre än `limit` bilder är på gång.
    fn wait_below(&self, limit: usize) {
        let mut queue = lock(&self.crew.queue);
        while queue.busy >= limit {
            queue = self.crew.less.wait(queue).unwrap_or_else(|e| e.into_inner());
        }
    }
}

impl Drop for Threads {
    fn drop(&mut self) {
        let tasks = {
            let mut queue = lock(&self.crew.queue);
            queue.quit = true;
            std::mem::take(&mut queue.tasks)
        };
        // Det som aldrig började släpper sina ytor, så att ingen blir
        // stående och väntar på dem.
        drop(tasks);
        self.crew.more.notify_all();
        for handle in self.handles.drain(..) {
            let _ = handle.join();
        }
    }
}

/// Vad som har hänt hittills.
#[derive(Debug, Clone, Default)]
pub struct Stats {
    /// Vad strömmarna har innehållit.
    pub coverage: Coverage,
    /// Avkodade bilder: helbilder och fält.
    pub decoded: u64,
    /// Bilder där något saknades eller inte gick att avkoda.
    pub damaged: u64,
    /// Bilder som inte avkodades alls.
    pub skipped: u64,
    /// Något i strömmen som vi inte stöder, om något.
    pub unsupported: Option<&'static str>,
    /// Det första felet som märkte en bild som skadad: bildens nummer i
    /// avkodningsordning, makroblockets adress och vad som var fel.
    pub first_fault: Option<(u64, usize, &'static str)>,
}

/// Det en bild behöver veta om sin plats i strömmen.
struct Ticket {
    /// Bildens nummer i avkodningsordning.
    counter: u64,
    /// Skador äldre än så här är läkta när bilden visas.
    heal_before: u64,
    stats: Arc<Mutex<Stats>>,
    rewrite: Option<Arc<Rewrite>>,
}

/// Första fältet lämnar över ytan till det andra.
enum Handoff<P: Pixel> {
    /// Första fältet avkodas, och inget är känt om det andra.
    Running,
    /// Första fältet är klart och väntar. Det var det nedre om sant.
    Waiting(Writer<P>, bool),
    /// Det andra fältet har kommit och väntar på det första.
    Next(Box<(Frame<P>, Ticket)>),
    /// Det andra fältet kommer aldrig.
    Closed,
}

/// Avkodar en bild och gör ytan färdig, eller lämnar den vidare.
fn run<P: Pixel>(frame: Frame<P>, mut writer: Writer<P>, share: Share, ticket: Ticket, handoff: Option<Arc<Mutex<Handoff<P>>>>) {
    let outcome = job::decode(&frame, &mut writer, share, ticket.rewrite.as_deref().map(|rewrite| (rewrite, ticket.counter)));
    let own = outcome.damaged.then_some(ticket.counter);
    let inherited = outcome.inherited.filter(|&origin| origin >= ticket.heal_before);
    writer.taint(outcome.damaged, own.max(inherited));
    match frame.field {
        Some(bottom) => writer.set_field(bottom),
        None => {
            writer.set_field(false);
            writer.set_field(true);
        }
    }
    {
        let mut stats = lock(&ticket.stats);
        stats.coverage.add(&outcome.seen);
        stats.decoded += 1;
        stats.damaged += u64::from(outcome.damaged);
        if outcome.note.is_some() {
            stats.unsupported = outcome.note;
        }
        if let Some((addr, what)) = outcome.fault
            && stats.first_fault.is_none_or(|(counter, _, _)| counter > ticket.counter)
        {
            stats.first_fault = Some((ticket.counter, addr, what));
        }
    }
    let bottom = frame.field == Some(true);
    drop(frame);
    let Some(handoff) = handoff.filter(|_| share == Share::First) else {
        writer.finish();
        return;
    };
    let mut state = lock(&handoff);
    match std::mem::replace(&mut *state, Handoff::Running) {
        Handoff::Next(next) => {
            drop(state);
            let (frame, ticket) = *next;
            run(frame, writer, Share::Second, ticket, None);
        }
        Handoff::Closed => {
            drop(state);
            job::fill_missing_field(&mut writer, bottom);
            writer.finish();
        }
        _ => *state = Handoff::Waiting(writer, bottom),
    }
}

/// En färdig yta med åtta eller fler bitar per prov.
#[derive(Clone)]
enum Done {
    Eight(Arc<Surface<u8>>),
    Deep(Arc<Surface<u16>>),
}

impl Done {
    fn progress(&self) -> Progress {
        match self {
            Done::Eight(surface) => surface.progress(),
            Done::Deep(surface) => surface.progress(),
        }
    }

    fn wait(&self) -> Progress {
        match self {
            Done::Eight(surface) => surface.wait_done(),
            Done::Deep(surface) => surface.wait_done(),
        }
    }
}

/// Ytorna för ett slags prov: åtta bitar, eller fler.
struct Core<P: Pixel> {
    pool: Arc<Pool<P>>,
    surfaces: HashMap<u32, Arc<Surface<P>>>,
    /// Ett första fält som väntar på sitt par.
    open: Option<(u32, Arc<Mutex<Handoff<P>>>)>,
    /// Den senaste bilden, att ta till när inget annat finns.
    previous: Option<Arc<Surface<P>>>,
    /// Bilden före den: ett andra fält får inte ta sin egen yta.
    older: Option<Arc<Surface<P>>>,
}

impl<P: Pixel> Core<P> {
    fn new(lent: &Ledger) -> Self {
        Self { pool: Pool::new(lent.clone()), surfaces: HashMap::new(), open: None, previous: None, older: None }
    }

    /// Är bilden det andra fältet i en yta som redan finns?
    fn completes(&self, picture: &Picture) -> bool {
        picture.second_field && self.open.as_ref().is_some_and(|(open, _)| *open == picture.id)
    }

    /// Det öppna fältet får inget par: det fyller bilden ensamt.
    fn close(&mut self) {
        let Some((_, handoff)) = self.open.take() else { return };
        let mut state = lock(&handoff);
        if let Handoff::Waiting(mut writer, bottom) = std::mem::replace(&mut *state, Handoff::Closed) {
            drop(state);
            job::fill_missing_field(&mut writer, bottom);
            writer.finish();
        }
    }

    fn decode(&mut self, picture: Box<Picture>, coarse: bool, ticket: Ticket, threads: &Threads) {
        let id = picture.id;
        let second = self.completes(&picture);
        if !second {
            self.close();
            if self.surfaces.contains_key(&id) {
                // Ytan är redan stängd: fältet kom för sent.
                lock(&ticket.stats).skipped += 1;
                return;
            }
        }
        let surfaces = picture.refs.iter().map(|r| self.surfaces.get(&r.id).cloned()).collect();
        let first = picture.structure != Structure::Frame && !second;
        let mut frame = Frame::new(picture, surfaces, if second { self.older.clone() } else { self.previous.clone() });
        frame.coarse = coarse;
        if second {
            let Some((_, handoff)) = self.open.take() else { return };
            let mut state = lock(&handoff);
            match std::mem::replace(&mut *state, Handoff::Running) {
                Handoff::Waiting(writer, _) => {
                    drop(state);
                    threads.submit(Box::new(move || run(frame, writer, Share::Second, ticket, None)));
                }
                Handoff::Running => *state = Handoff::Next(Box::new((frame, ticket))),
                other => *state = other,
            }
            return;
        }
        let writer = Surface::new(frame.geometry, &self.pool);
        self.surfaces.insert(id, writer.surface().clone());
        // Bara ett andra fält frågar efter den.
        self.older = self.previous.replace(writer.surface().clone()).filter(|_| first);
        if first {
            let handoff = Arc::new(Mutex::new(Handoff::Running));
            self.open = Some((id, handoff.clone()));
            threads.submit(Box::new(move || run(frame, writer, Share::First, ticket, Some(handoff))));
        } else {
            threads.submit(Box::new(move || run(frame, writer, Share::Whole, ticket, None)));
        }
    }
}

/// Proven i en avkodad bild som de är, bara den synliga delen.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Planes {
    pub width: usize,
    pub height: usize,
    /// chroma_format_idc: 0 utan färg, 1 för 4:2:0, 2 för 4:2:2 och 3 för 4:4:4.
    pub chroma: u8,
    pub depth: u8,
    /// Ljushet, Cb och Cr, rad för rad utan mellanrum.
    pub data: [Vec<u16>; 3],
}

/// En bild att visa.
pub struct Output {
    pub shown: Shown,
    /// Hur mycket bilden går att lita på, efter det som avkodningen
    /// själv har sett: en bild där något saknades, eller som bygger på
    /// en sådan, är `Broken`.
    pub trust: Trust,
    /// Något saknades eller gick inte att avkoda, här eller i en bild
    /// som den här bygger på.
    pub damaged: bool,
    /// Felet är bildens eget, och inte bara ärvt.
    pub torn: bool,
    done: Done,
}

fn crop<P: Pixel>(surface: &Surface<P>, plane: usize, (x, y, w, h): (usize, usize, usize, usize), mut put: impl FnMut(&[P])) {
    let stride = surface.geometry.stride(plane);
    let data = surface.plane(plane);
    for row in y..y + h {
        if let Some(line) = data.get(row * stride + x..row * stride + x + w) {
            put(line);
        }
    }
}

impl Output {
    /// Proven som de avkodades, utan omräkning.
    pub fn planes(&self) -> Planes {
        let sps = &self.shown.sps;
        let (_, _, width, height) = self.shown.window(0);
        let data = [0, 1, 2].map(|plane| {
            let window = self.shown.window(plane);
            let mut out = Vec::with_capacity(window.2 * window.3);
            match &self.done {
                Done::Eight(surface) => crop(surface, plane, window, |line| out.extend(line.iter().map(|&v| u16::from(v)))),
                Done::Deep(surface) => crop(surface, plane, window, |line| out.extend_from_slice(line)),
            }
            out
        });
        Planes { width, height, chroma: sps.chroma_array_type(), depth: sps.bit_depth_luma, data }
    }

    /// Det strömmen säger om färgerna.
    pub fn colour_info(&self) -> ColourInfo {
        self.shown.colour_info()
    }

    /// Bilden så som spelaren använder den: bara den synliga delen, i samma
    /// minne.
    pub fn picture(&self) -> shared::Picture {
        self.described(None)
    }

    /// Samma, med det som filen säger om färgerna när strömmen inget säger.
    pub fn described(&self, file: Option<ColourInfo>) -> shared::Picture {
        let owner: Arc<dyn shared::Memory> = match &self.done {
            Done::Eight(surface) => surface.clone(),
            Done::Deep(surface) => surface.clone(),
        };
        self.shown.picture(|at| shared::Pixels::Memory { owner, at }, self.damaged, file)
    }
}

impl Shown {
    /// Den synliga delen i ett plan: x, y, bredd och höjd.
    pub(in crate::video) fn window(&self, plane: usize) -> (usize, usize, usize, usize) {
        let sps = &self.sps;
        let (x, y, w, h) = sps.visible();
        let (cw, ch) = sps.coded_size();
        let (x, y) = (x.min(cw) as usize, y.min(ch) as usize);
        let (w, h) = (w.min(cw - x as u32) as usize, h.min(ch - y as u32) as usize);
        match (plane, sps.chroma_array_type()) {
            (0, _) | (_, 3) => (x, y, w, h),
            (_, 1) => (x / 2, y / 2, w.div_ceil(2), h.div_ceil(2)),
            (_, 2) => (x / 2, y, w.div_ceil(2), h),
            _ => (0, 0, 0, 0),
        }
    }

    /// Det strömmen säger om färgerna.
    pub fn colour_info(&self) -> ColourInfo {
        self.sps.vui.as_ref().map_or(ColourInfo::default(), |v| ColourInfo {
            primaries: v.colour_primaries,
            transfer: v.transfer_characteristics,
            matrix: v.matrix_coefficients,
            full_range: v.video_signal_type_present.then_some(v.full_range),
            ..ColourInfo::default()
        })
    }

    /// Bilden så som spelaren använder den. `pixels` får veta var i den kodade
    /// bilden den synliga delen börjar.
    pub(in crate::video) fn picture(&self, pixels: impl FnOnce((usize, usize)) -> shared::Pixels, damaged: bool, file: Option<ColourInfo>) -> shared::Picture {
        let sps = &self.sps;
        let (x, y, width, height) = self.window(0);
        let frame = !self.field_coded && matches!(self.pic_struct, None | Some(0 | 7 | 8)) && sps.frame_mbs_only;
        let vui = sps.vui.as_ref();
        let aspect = vui.filter(|v| v.sar.0 > 0 && v.sar.1 > 0).map_or((0, 0), |v| {
            let (a, b) = (width as u64 * u64::from(v.sar.0), height as u64 * u64::from(v.sar.1));
            let common = gcd(a, b).max(1);
            ((a / common) as u32, (b / common) as u32)
        });
        let format = shared::VideoFormat {
            width,
            height,
            aspect,
            rate: sps.frame_rate().unwrap_or((25, 1)),
            progressive: sps.frame_mbs_only,
            sampling: match sps.chroma_array_type() {
                0 => shared::Sampling::Mono,
                1 => shared::Sampling::C420,
                2 => shared::Sampling::C422,
                _ => shared::Sampling::C444,
            },
            depth: (sps.bit_depth_luma, sps.bit_depth_luma),
            colour: shared::Colour::new(self.colour_info().or(file), vui.and_then(|v| v.chroma_loc).map_or(0, |loc| loc.0)),
        };
        shared::Picture {
            format,
            kind: match self.kind {
                super::Kind::I => shared::Kind::I,
                super::Kind::P => shared::Kind::P,
                super::Kind::B => shared::Kind::B,
            },
            pixels: pixels((x, y)),
            pts: self.pts,
            progressive: frame,
            top_first: !self.bottom_field_first(),
            repeat_first: matches!(self.pic_struct, Some(5 | 6)),
            damaged,
            dolby: None,
        }
    }
}

fn gcd(a: u64, b: u64) -> u64 {
    if b == 0 { a } else { gcd(b, a % b) }
}

/// Så många färdiga bilder får vänta på att hämtas med `poll` eller
/// `next` innan avkodaren låter resten av det inmatade ligga.
const WAITING: usize = 32;

/// Avkodare för H.264: paket in, bilder ut i visningsordning. Hämta
/// bilderna efter varje inmatning: avkodaren går inte vidare när för
/// många väntar.
pub struct Decoder {
    front: Frontend,
    /// Händelser att ta före dem i förledet, se `resume`.
    early: VecDeque<Event>,
    /// Stanna vid nästa startpunkt, och om det har hänt.
    pause: bool,
    paused: bool,
    eight: Core<u8>,
    deep: Core<u16>,
    outputs: VecDeque<(Shown, Done)>,
    stats: Arc<Mutex<Stats>>,
    counter: u64,
    /// Skador äldre än så här är läkta för alla bilder som kommer.
    healed: u64,
    /// En återhämtning som är nådd: bilder från den här bildordningen
    /// och framåt bär inga skador äldre än gränsen.
    heal: Option<(i32, u64)>,
    /// En utlovad återhämtning: bilden med det här frame_num når den,
    /// och gränsen är bilden där löftet stod.
    promised: Option<(u32, u64)>,
    /// Så många bilder får vara på gång samtidigt: en per tråd. En till i kö
    /// tog bara minne.
    limit: usize,
    pub(in crate::video) budget: Budget,
    /// Nästa bild ryms först när de som väntar har hämtats.
    cramped: bool,
    /// Strömmen är slut, och det sista öppna fältet ska stängas när
    /// allt inmatat är tolkat.
    finishing: bool,
    coarse: bool,
    /// Bilder och fält som inte filtrerades, se `set_coarse`.
    pub coarsened: u64,
    /// För proven: makroblocken hittas på.
    rewrite: Option<Arc<Rewrite>>,
    // Sist, så att trådarna slutar först när inget mer lämnas in.
    threads: Threads,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

impl Decoder {
    /// Med så många trådar som datorn har kärnor, men högst 16.
    pub fn new() -> Self {
        Self::with_threads(std::thread::available_parallelism().map_or(1, |n| n.get()).min(16))
    }

    /// Så att ungefär `threads` trådar arbetar. Med en eller ingen avkodas
    /// varje bild färdigt där den lämnas in. Annars startas en eller två till:
    /// i snitt står ett par och väntar på rader ur en annan bild.
    pub fn with_threads(threads: usize) -> Self {
        let threads = if threads > 1 { threads + (threads / 4).clamp(1, 2) } else { threads };
        let budget = Budget::default();
        Self {
            front: Frontend::new(),
            early: VecDeque::new(),
            pause: false,
            paused: false,
            eight: Core::new(&budget.lent),
            deep: Core::new(&budget.lent),
            budget,
            cramped: false,
            outputs: VecDeque::new(),
            stats: Arc::new(Mutex::new(Stats::default())),
            counter: 0,
            healed: 0,
            heal: None,
            promised: None,
            limit: threads.max(1),
            finishing: false,
            coarse: false,
            coarsened: 0,
            rewrite: None,
            threads: Threads::new(threads),
        }
    }

    /// För proven: en avkodare som själv hittar på vad som står i
    /// skivorna, i stället för att läsa det. Huvudena ska vara riktiga;
    /// resten av varje skiva kan vara vad som helst.
    /// Bilderna som kommer ut är de som den omskrivna strömmen ger.
    /// Med `wary` skrivs inget av det som FFmpeg avkodar på annat sätt
    /// än standarden, så att FFmpeg kan vara facit.
    #[doc(hidden)]
    pub fn rewriting(seed: u64, wary: bool) -> Self {
        Self { rewrite: Some(Arc::new(Rewrite { seed, wary, written: Mutex::new(Vec::new()) })), ..Self::with_threads(0) }
    }

    /// Skivorna som har skrivits om sedan sist, i avkodningsordning:
    /// NAL-enheten som kom och den som ska stå i dess ställe.
    #[doc(hidden)]
    pub fn rewritten(&mut self) -> Vec<(Vec<u8>, Vec<u8>)> {
        self.rewrite.as_ref().map_or(Vec::new(), |rewrite| std::mem::take(&mut *lock(&rewrite.written)))
    }

    /// Anropas från en annan tråd varje gång en bild blir färdig, så att
    /// den som väntar på `poll` vet när det är värt att fråga igen.
    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        *lock(&self.threads.crew.waker) = Some(waker);
    }

    /// Ett paket ur en byteström, till exempel från en transportström.
    pub fn push(&mut self, packet: &Packet) {
        self.front.push(packet);
        self.drain();
    }

    /// En NAL-enhet utan startkod.
    pub fn push_nal(&mut self, nal: &[u8], pts: Option<u64>) {
        self.front.push_nal(nal, pts);
        self.drain();
    }

    /// Åtkomstenheten är slut: bilden behöver inte vänta på nästa.
    pub fn end_of_access_unit(&mut self) {
        self.front.end_of_access_unit();
        self.drain();
    }

    /// Något saknas före nästa paket.
    pub fn discontinuity(&mut self) {
        self.front.discontinuity();
        self.drain();
    }

    /// Strömmen är slut: allt som väntar ska ut.
    pub fn finish(&mut self) {
        self.front.finish();
        self.finishing = true;
        self.drain();
    }

    /// Fortsätter där någon annan slutade, med dess förled och det som den
    /// inte hann med.
    #[doc(hidden)]
    pub fn resume(&mut self, front: Frontend, events: VecDeque<Event>) {
        (self.front, self.pause, self.paused) = (front, false, false);
        self.early.extend(events);
        self.drain();
    }

    /// Stannar vid nästa bild som det går att börja på.
    pub(in crate::video) fn pause(&mut self) {
        self.pause = true;
    }

    /// Lämnar ifrån sig strömmen, när avkodaren har stannat och allt före är
    /// hämtat.
    pub(in crate::video) fn release(&mut self) -> Option<(Frontend, VecDeque<Event>)> {
        if !self.paused || !self.outputs.is_empty() {
            return None;
        }
        (self.pause, self.paused) = (false, false);
        self.eight.surfaces.clear();
        self.deep.surfaces.clear();
        Some((std::mem::take(&mut self.front), std::mem::take(&mut self.early)))
    }

    /// Tar hand om det som förledet har fått.
    pub(in crate::video) fn advance(&mut self) {
        self.drain();
    }

    /// Från och med nästa bild som avkodas hoppas kantfiltret över i bilder som
    /// inga andra bygger på. Det går fortare, och felet syns bara i de bilderna.
    pub fn set_coarse(&mut self, coarse: bool) {
        self.coarse = coarse;
    }

    /// Strömtolkningen, för den som vill se dess räknare.
    pub fn frontend(&self) -> &Frontend {
        &self.front
    }

    pub fn frontend_mut(&mut self) -> &mut Frontend {
        &mut self.front
    }

    pub fn stats(&self) -> Stats {
        lock(&self.stats).clone()
    }

    /// Bilder vars avkodning avbröts av ett fel i avkodaren själv.
    pub fn panics(&self) -> u64 {
        self.threads.crew.panics.load(Ordering::Relaxed)
    }

    /// Bilder som väntar på att hämtas, färdiga eller inte.
    pub fn pending(&self) -> usize {
        self.outputs.len()
    }

    /// Är nästa bild färdig att hämta med `poll`?
    pub fn ready(&self) -> bool {
        self.outputs.front().is_some_and(|(_, done)| done.progress().done)
    }

    /// Nästa bild i visningsordning om den är färdig.
    pub fn poll(&mut self) -> Option<Output> {
        if self.outputs.is_empty() {
            self.drain();
        }
        let (_, done) = self.outputs.front()?;
        let progress = done.progress();
        if !progress.done {
            return None;
        }
        let (shown, done) = self.outputs.pop_front()?;
        let damaged = progress.taint.is_some();
        let trust = if damaged { Trust::Broken } else { shown.trust };
        // Nu finns det plats för mer av det inmatade, om det inte är minnet som är slut.
        if !self.cramped {
            self.drain();
        }
        Some(Output { shown, trust, damaged, torn: progress.damaged, done })
    }

    /// Nästa bild i visningsordning. Väntar tills den är färdig; `None`
    /// när ingen bild är på väg.
    pub fn next(&mut self) -> Option<Output> {
        if self.outputs.is_empty() {
            self.drain();
        }
        self.outputs.front()?.1.wait();
        self.poll()
    }

    /// Tar hand om det inmatade så långt det finns plats. Den som matar
    /// utan att hämta får inte fylla minnet med bilder: en ström kan ha
    /// tusentals små bilder i ett enda paket.
    fn drain(&mut self) {
        self.cramped = false;
        while self.outputs.len() < WAITING && !self.paused {
            let Some(event) = self.early.pop_front().or_else(|| self.front.next()) else {
                if std::mem::take(&mut self.finishing) {
                    self.eight.close();
                    self.deep.close();
                }
                break;
            };
            match event {
                Event::Decode(picture) if self.pause && picture.is_start() => {
                    self.early.push_front(Event::Decode(picture));
                    self.eight.close();
                    self.deep.close();
                    self.paused = true;
                }
                Event::Decode(picture) => {
                    if let Some(picture) = self.decode(picture) {
                        self.early.push_front(Event::Decode(picture));
                        self.cramped = true;
                        break;
                    }
                }
                Event::Show(shown) => {
                    // Bilden är så hel som den blir.
                    if self.eight.open.as_ref().is_some_and(|(id, _)| *id == shown.id) {
                        self.eight.close();
                    }
                    if self.deep.open.as_ref().is_some_and(|(id, _)| *id == shown.id) {
                        self.deep.close();
                    }
                    let eight = self.eight.surfaces.get(&shown.id).map(|s| Done::Eight(s.clone()));
                    let done = eight.or_else(|| self.deep.surfaces.get(&shown.id).map(|s| Done::Deep(s.clone())));
                    // Utan yta hoppades bilden över, och är redan räknad.
                    if let Some(done) = done {
                        self.outputs.push_back((shown, done));
                    }
                }
                Event::Free(id) => {
                    for open in [self.eight.open.as_ref().map(|o| o.0), self.deep.open.as_ref().map(|o| o.0)] {
                        if open == Some(id) {
                            self.eight.close();
                            self.deep.close();
                        }
                    }
                    self.eight.surfaces.remove(&id);
                    self.deep.surfaces.remove(&id);
                }
            }
        }
    }

    /// Finns det minne till bilden?
    fn make_room(&mut self, picture: &Picture) -> bool {
        let deep = picture.sps.bit_depth_luma > 8;
        if self.eight.completes(picture) || self.deep.completes(picture) {
            return true;
        }
        let geometry = picture::geometry(picture);
        let need = if deep { geometry.memory::<u16>() } else { geometry.memory::<u8>() };
        let (threads, eight, deep) = (&self.threads, &self.eight.pool, &self.deep.pool);
        let fewer = |least: usize| {
            let busy = threads.busy();
            busy > least && {
                threads.wait_below(busy);
                true
            }
        };
        self.budget.make_room(need, fewer, |most| _ = deep.shrink(most - eight.shrink(most))).is_ok()
    }

    /// Ger tillbaka bilden när den ryms först sedan de som väntar har hämtats.
    #[must_use]
    fn decode(&mut self, picture: Box<Picture>) -> Option<Box<Picture>> {
        let mut reason = picture::unsupported(&picture);
        if reason.is_none() && !self.make_room(&picture) {
            if !self.outputs.is_empty() {
                return Some(picture);
            }
            self.budget.refused += 1;
            reason = Some(TOO_MUCH);
        }
        if let Some(reason) = reason {
            let mut stats = lock(&self.stats);
            stats.unsupported = Some(reason);
            stats.skipped += 1;
            drop(stats);
            self.eight.close();
            self.deep.close();
            return None;
        }
        self.counter += 1;
        let poc = match picture.structure {
            Structure::Frame => picture.poc[0].min(picture.poc[1]),
            Structure::Top => picture.poc[0],
            Structure::Bottom => picture.poc[1],
        };
        if picture.idr {
            // Inget äldre går att nå härifrån.
            (self.healed, self.heal, self.promised) = (self.counter, None, None);
        }
        if let Some(point) = &picture.recovery_point {
            let target = (picture.frame_num + point.recovery_frame_cnt) % picture.sps.max_frame_num().max(1);
            self.promised = Some((target, self.counter));
        }
        if let Some((target, bound)) = self.promised
            && target == picture.frame_num
        {
            // Härifrån och framåt i visningsordning är bilderna hela
            // (D.2.8), vad som än hände före löftet.
            if let Some((_, old)) = self.heal.replace((poc, bound)) {
                self.healed = self.healed.max(old);
            }
            self.promised = None;
        }
        let heal_before = match self.heal {
            Some((from, bound)) if poc >= from => self.healed.max(bound),
            _ => self.healed,
        };
        let coarse = self.coarse && picture.is_alone();
        self.coarsened += u64::from(coarse);
        let ticket = Ticket { counter: self.counter, heal_before, stats: self.stats.clone(), rewrite: self.rewrite.clone() };
        self.threads.wait_below(self.limit);
        if picture.sps.bit_depth_luma > 8 {
            self.eight.close();
            self.deep.decode(picture, coarse, ticket, &self.threads);
        } else {
            self.deep.close();
            self.eight.decode(picture, coarse, ticket, &self.threads);
        }
        None
    }
}
