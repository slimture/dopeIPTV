//! Avkodning med Androids MediaCodec. Den tolkar strömmen själv, håller i sina egna
//! referenser och lämnar bilderna i visningsordning, så den får bilderna så som de låg i
//! strömmen. Bilden kommer genom en AImageReader: OpenGL kan rita bufferten som den är
//! (src/gl/hardware.rs), och annars kopieras den till datorns minne.
//!
//! Här görs strömmen om till det kretsen vill ha. Allt som rör kretsen sker i en egen tråd
//! (worker.rs), så att en krets som hänger aldrig håller fast spelaren.
pub mod ndk;
mod surface;
mod worker;

use super::card::{Codec, Engine, Fault, Reply, SILENT};
use super::gpu::params;
use super::{Raw, av1, h264, hevc, vp9};
use ndk::Ndk;
use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::atomic::Ordering::Relaxed;
use std::sync::mpsc::{Sender, channel};
use std::sync::Arc;
use std::time::Duration;
pub use surface::{Shape, Surface, Viewer, hinder, refuse};
use worker::{Begin, Job, Shared, Worker};

/// Så länge får kretsen på sig att öppnas, och att stängas innan tråden lämnas åt sig själv.
const OPENING: Duration = Duration::from_secs(2);
const CLOSING: Duration = Duration::from_millis(300);
/// Fält flätas ihop i datorns minne, så de ska dit ändå.
const INTERLACED: &str = "den är sammanflätad";

/// Tiderna som kretsen får, i mikrosekunder. De är våra egna, och följer visningsordningen:
/// de skiljer bilderna åt också när strömmen saknar tider eller har samma två gånger.
/// Den riktiga tiden bär förledet.
struct Clock {
    base: i64,
    top: i64,
    recent: VecDeque<i64>,
}

/// Mellan två sekvenser. Bilder kan visas före den första i sin.
const GAP: i64 = 4_000_000;
const FRAME: i64 = 40_000;

impl Clock {
    /// När bilderna kommer i den ordning de visas.
    fn next(&mut self) -> i64 {
        self.top += FRAME;
        self.top
    }

    /// `fresh`: allt före visas före det här.
    fn time(&mut self, order: i64, step: i64, fresh: bool) -> i64 {
        if fresh {
            self.base = self.top + GAP - order * step;
        }
        let mut time = (self.base + order * step).max(0);
        while self.recent.contains(&time) {
            time += 1;
        }
        self.top = self.top.max(time);
        self.recent.push_back(time);
        if self.recent.len() > 128 {
            self.recent.pop_front();
        }
        time
    }
}

/// Går det att börja på bilden?
#[derive(Clone, Copy, PartialEq, Eq)]
enum Start {
    No,
    /// Bilden behöver inget före sig, men andra kan göra det.
    Open,
    Clean,
}

pub struct Card {
    ndk: Arc<Ndk>,
    codec: Codec,
    jobs: Option<Sender<Job>>,
    shared: Arc<Shared>,
    name: String,
    version: String,
    direct: bool,
    /// Den senaste bilden är fält.
    fields: bool,
    /// Formen kretsen är i gång med. Ingen när nästa bild måste gå att börja på.
    shape: Option<Shape>,
    clock: Clock,
    /// Den första bilden i en sekvens, eller den efter en nollställd ordning (MMCO 5).
    fresh: bool,
    /// Bilder som kretsen har fått och kan ha kvar.
    given: HashSet<u32>,
    /// Varje PPS som kretsen har, efter nummer.
    sent: HashMap<u8, Raw>,
    /// Dolda bilder, som ska med i samma paket som nästa som visas.
    hidden: Vec<Vec<u8>>,
}

impl Card {
    /// `any`: också Googles avkodare i programvara duger.
    pub fn new(ndk: Arc<Ndk>, codec: Codec, any: bool, version: String) -> Result<Self, Fault> {
        if ndk.stuck.load(Relaxed) > 0 {
            return Err(Fault::Gone(SILENT.into()));
        }
        let (jobs, queue) = channel();
        let (opened, answer) = channel();
        let shared = Arc::new(Shared::default());
        let worker = (ndk.clone(), shared.clone());
        std::thread::Builder::new()
            .name("mediacodec".into())
            .spawn(move || Worker::run(worker.0, worker.1, codec, any, queue, opened))
            .map_err(|e| Fault::Gone(format!("tråden gick inte att starta: {e}")))?;
        let clock = Clock { base: 0, top: 0, recent: VecDeque::new() };
        let mut card = Self {
            ndk,
            codec,
            jobs: Some(jobs),
            shared,
            name: String::new(),
            version,
            direct: false,
            fields: false,
            shape: None,
            clock,
            fresh: true,
            given: HashSet::new(),
            sent: HashMap::new(),
            hidden: Vec::new(),
        };
        // Går det fel här stängs tråden när `card` släpps.
        card.name = answer.recv_timeout(OPENING).unwrap_or_else(|_| Err(Fault::Gone(SILENT.into())))?;
        Ok(card)
    }

    fn send(&self, job: Job) -> Result<(), Fault> {
        let sent = self.jobs.as_ref().is_some_and(|jobs| jobs.send(job).is_ok());
        if sent { Ok(()) } else { Err(Fault::Gone("tråden är slut".into())) }
    }

    /// Ser till att kretsen är i gång med rätt form. `Ok(true)` när den börjar om här.
    fn begin(&mut self, shape: Shape, start: Start, private: impl FnOnce() -> [Vec<u8>; 2]) -> Result<bool, Fault> {
        if self.shape == Some(shape) {
            return Ok(false);
        }
        match start {
            Start::No if self.shape.is_some() => return Err(Fault::Never("bilden byter storlek mitt i".into())),
            Start::No => return Err(Fault::Gone("kretsen kan bara börja på en nyckelbild".into())),
            Start::Open if self.ndk.no_open.load(Relaxed) & 1 << self.codec as u8 != 0 => return Err(Fault::Never("kretsen börjar bara på hela nyckelbilder".into())),
            _ => {}
        }
        self.given.clear();
        self.sent.clear();
        self.hidden.clear();
        self.shape = Some(shape);
        self.send(Job::Begin(Begin { shape, private: private(), direct: self.direct && !self.fields, open: start == Start::Open }))?;
        Ok(true)
    }

    /// Kretsen måste ha allt som bilden hämtar ur. `kept` är de bilder som finns kvar.
    fn holds(&mut self, id: u32, used: impl IntoIterator<Item = u32>, kept: impl Fn(u32) -> bool) -> Result<(), Fault> {
        if used.into_iter().any(|used| used != id && !self.given.contains(&used)) {
            return Err(Fault::Gone("kretsen har inte det som bilden bygger på".into()));
        }
        self.given.retain(|&id| kept(id));
        self.given.insert(id);
        Ok(())
    }

    fn picture(&mut self, data: Vec<u8>, time: i64, reply: Reply) -> Result<(), Fault> {
        self.send(Job::Picture { data, time, direct: self.direct && !self.fields, reply })
    }

    /// Bilden som visas, med de dolda före sig, eller en dold som får vänta.
    fn bundled(&mut self, data: Vec<u8>, show: bool, wrap: fn(Vec<Vec<u8>>) -> Vec<u8>, reply: Reply) -> Result<(), Fault> {
        self.hidden.push(data);
        if !show {
            // Så många som får plats i ett VP9-paket, med den som visas.
            if self.hidden.len() > 7 {
                return Err(Fault::Never("för många dolda bilder i följd".into()));
            }
            return self.send(Job::Hidden(reply));
        }
        let data = wrap(std::mem::take(&mut self.hidden));
        let time = self.clock.next();
        self.picture(data, time, reply)
    }
}

impl Drop for Card {
    fn drop(&mut self) {
        self.shared.close();
        self.jobs = None;
        self.shared.wait(&self.ndk, CLOSING);
    }
}

fn shape(coded: (usize, usize), visible: (u32, u32, u32, u32), depth: u8) -> Shape {
    let (x, y, w, h) = visible;
    Shape { coded, visible: (x as usize, y as usize, w as usize, h as usize), deep: depth > 8 }
}

/// En NAL-enhet med sin startkod.
fn unit(out: &mut Vec<u8>, nal: &[u8]) {
    out.extend([0, 0, 0, 1]);
    out.extend(nal);
}

fn units<'a>(nals: impl IntoIterator<Item = &'a Raw>) -> Vec<u8> {
    let mut out = Vec::new();
    nals.into_iter().for_each(|nal| unit(&mut out, &nal.0));
    out
}

impl Engine for Card {
    fn name(&self) -> String {
        self.name.clone()
    }

    fn driver(&self) -> String {
        self.version.clone()
    }

    fn show_direct(&mut self) {
        self.direct = true;
    }

    fn path(&self) -> Option<String> {
        let shared = &self.shared;
        let why = || hinder().or(self.fields.then_some(INTERLACED)).or_else(|| shared.obstacle());
        self.direct.then(|| why().map_or("bilden visas direkt från kortet".into(), |why| format!("bilden går genom datorns minne: {why}")))
    }

    fn streams(&self) -> bool {
        true
    }

    /// Kretsen släpper inte ifrån sig en bild förrän den har fått flera.
    fn busy(&self) -> usize {
        64
    }

    fn finish(&mut self) {
        self.shape = None;
        self.hidden.clear();
        let _ = self.send(Job::End);
    }

    fn hurry(&mut self, late: bool) {
        self.shared.hurry(late);
    }

    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Result<(), Fault> {
        let first = fields[0];
        let sps = &first.sps;
        let profile = params::h264_profile(sps)?;
        if first.pps.slice_groups.is_some() {
            return Err("skivgrupper avkodas i programvaran".into());
        }
        let start = match first {
            p if p.idr => Start::Clean,
            p if p.recovery_point.is_some() || p.kind == h264::Kind::I => Start::Open,
            _ => Start::No,
        };
        self.fields = !sps.frame_mbs_only;
        let (width, height) = sps.coded_size();
        let known = || first.known.iter().chain(fields.iter().map(|f| &f.pps.raw));
        let begun = self.begin(shape((width as usize, height as usize), sps.visible(), profile.depth), start, || [units([&sps.raw]), units(known())])?;
        self.holds(first.id, fields.iter().flat_map(|f| f.used_refs()), |id| fields.iter().any(|f| f.refs.iter().any(|r| r.id == id)))?;

        let mut data = Vec::with_capacity(fields.iter().map(|f| f.data.len() + 64).sum());
        // Inställningarna kommer också i strömmen vid varje ny början, för kretsen kan
        // glömma dem när den börjar om.
        if start != Start::No {
            unit(&mut data, &sps.raw.0);
            self.sent.clear();
            data.extend(units(&first.known[..]));
        }
        if begun && start == Start::Open {
            // En återhämtningspunkt (D.1.8): bilderna är rätta från och med den här.
            unit(&mut data, &[6, 6, 1, 0xc4, 0x80]);
        }
        for field in fields {
            self.pps(field.pps.id, &field.pps.raw, &mut data);
            field.slices.iter().for_each(|slice| unit(&mut data, &field.data[slice.nal.clone()]));
        }
        let own = |f: &h264::Picture| match f.structure {
            h264::Structure::Top => f.poc[0],
            h264::Structure::Bottom => f.poc[1],
            h264::Structure::Frame => f.poc[0].min(f.poc[1]),
        };
        let order = fields.iter().copied().map(own).min().unwrap_or(0);
        let time = self.clock.time(order.into(), FRAME / 2, first.idr || self.fresh);
        self.fresh = fields.iter().any(|f| f.resets());
        self.picture(data, time, reply)
    }

    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Result<(), Fault> {
        let (sps, pps) = (&picture.sps, &picture.pps);
        let profile = params::hevc_profile(sps)?;
        if pps.range != Default::default() {
            return Err("HEVC med tillägg".into());
        }
        let Some(vps) = &picture.vps else { return Err(Fault::Gone("strömmen har ingen VPS än".into())) };
        let start = match picture {
            p if p.idr => Start::Clean,
            p if p.irap => Start::Open,
            _ => Start::No,
        };
        self.fields = sps.vui.as_ref().is_some_and(|vui| vui.field_seq) || sps.ptl.interlaced_source && !sps.ptl.progressive_source;
        let sets = || [&vps.raw, &sps.raw].into_iter().chain(picture.known.iter());
        self.begin(shape((sps.width as usize, sps.height as usize), sps.visible(), profile.depth), start, || [units(sets().chain([&pps.raw])), Vec::new()])?;
        let lists = [&picture.st_curr_before, &picture.st_curr_after, &picture.lt_curr];
        let used = lists.into_iter().flatten().filter_map(|&at| picture.refs[usize::from(at)].id);
        self.holds(picture.id, used, |id| picture.refs.iter().any(|r| r.id == Some(id)))?;

        let mut data = Vec::with_capacity(picture.data.len() + 256);
        if start != Start::No {
            self.sent.clear();
            data.extend(units(sets()));
        }
        self.pps(pps.id, &pps.raw, &mut data);
        picture.slices.iter().for_each(|slice| unit(&mut data, &picture.data[slice.nal.clone()]));
        let time = self.clock.time(picture.poc.into(), FRAME, self.fresh || picture.irap && picture.no_rasl_output);
        self.fresh = false;
        // En bild som inte ska visas kommer aldrig ut.
        if picture.output { self.picture(data, time, reply) } else { self.send(Job::Silent { data, time, reply }) }
    }

    fn vp9(&mut self, picture: &vp9::Coded, reply: Reply) -> Result<(), Fault> {
        let (h, f) = (&picture.header, &picture.header.format);
        if (f.sx, f.sy) != (1, 1) || !matches!((h.profile, f.depth), (0, 8) | (2, 10)) {
            return Err("VP9 med annat än 4:2:0 i 8 eller 10 bitar".into());
        }
        self.fields = false;
        let start = if h.key { Start::Clean } else { Start::No };
        self.begin(even((f.width, f.height), f.depth), start, Default::default)?;
        self.holds(picture.id, picture.refs().into_iter().flatten(), |id| picture.held.contains(&Some(id)))?;
        self.bundled(picture.data.clone(), h.show, superframe, reply)
    }

    fn av1(&mut self, picture: &av1::Coded, reply: Reply) -> Result<(), Fault> {
        let h = &picture.header;
        let profile = params::av1_profile(&h.seq)?;
        self.fields = false;
        let start = match h.frame_type {
            av1::consts::KEY_FRAME if h.show_frame => Start::Clean,
            av1::consts::KEY_FRAME => Start::Open,
            _ => Start::No,
        };
        self.begin(even((h.upscaled_width, h.frame_height), profile.depth), start, Default::default)?;
        self.holds(picture.id, picture.refs().into_iter().flatten().map(|held| held.id), |id| picture.held.iter().flatten().any(|held| held.id == id))?;
        // Före bilden kan det ligga en nyckelbild som bara visas igen. Kretsen har redan
        // fått den, i `again`.
        let mut data = Vec::with_capacity(picture.data.len());
        for part in av1::obu::split(&picture.data[..picture.start]) {
            if part[0] >> 3 & 15 != av1::consts::OBU_FRAME_HEADER {
                data.extend_from_slice(part);
            }
        }
        data.extend_from_slice(&picture.data[picture.start..]);
        self.bundled(data, h.show_frame, temporal, reply)
    }

    fn again(&mut self, data: &[u8], reply: Reply) -> Result<(), Fault> {
        if self.shape.is_none() {
            return Err(Fault::Gone("kretsen kan bara börja på en nyckelbild".into()));
        }
        self.bundled(data.to_vec(), true, if self.codec == Codec::Av1 { temporal } else { superframe }, reply)
    }
}

impl Card {
    /// Lägger till en PPS som kretsen inte har.
    fn pps(&mut self, id: u8, raw: &Raw, data: &mut Vec<u8>) {
        if self.sent.get(&id).is_none_or(|sent| sent.0 != raw.0) {
            unit(data, &raw.0);
            self.sent.insert(id, raw.clone());
        }
    }
}

/// VP9 och AV1 kan ha udda mått. Färgen är då avrundad uppåt.
fn even((width, height): (usize, usize), depth: u8) -> Shape {
    Shape { coded: (width.next_multiple_of(2), height.next_multiple_of(2)), visible: (0, 0, width, height), deep: depth > 8 }
}

/// Bilderna i ett VP9-paket (bilaga B): efter dem deras storlekar.
fn superframe(frames: Vec<Vec<u8>>) -> Vec<u8> {
    let largest = frames.iter().map(Vec::len).max().unwrap_or(0);
    let bytes = (1..4).find(|&n| largest >> (8 * n) == 0).unwrap_or(4);
    let mut out = frames.concat();
    if frames.len() > 1 {
        let marker = 0b110 << 5 | (bytes as u8 - 1) << 3 | (frames.len() as u8 - 1);
        out.push(marker);
        frames.iter().for_each(|frame| out.extend(&frame.len().to_le_bytes()[..bytes]));
        out.push(marker);
    }
    out
}

/// En tidpunkt i AV1: en avgränsare, och sedan allt till och med bilden som visas.
fn temporal(frames: Vec<Vec<u8>>) -> Vec<u8> {
    let mut out = vec![0x12, 0];
    frames.iter().for_each(|frame| out.extend(frame));
    out
}

/// Systemets krets.
#[cfg(target_os = "android")]
pub fn open(codec: Codec, any: bool) -> Result<Card, Fault> {
    Card::new(ndk::system().map_err(Fault::Missing)?, codec, any, version())
}

/// Till exempel "Android 15, tillverkare modell".
#[cfg(target_os = "android")]
pub fn version() -> String {
    let [release, maker, model] = [c"ro.build.version.release", c"ro.product.manufacturer", c"ro.product.model"].map(ndk::property);
    format!("Android {release}, {maker} {model}")
}
