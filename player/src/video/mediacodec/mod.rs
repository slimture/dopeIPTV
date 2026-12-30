//! Decoding with Android's MediaCodec. It parses the stream itself, keeps its own references
//! and delivers the pictures in display order, so it gets the pictures as they were in the
//! stream. The picture comes through an AImageReader: OpenGL can draw the buffer as it is
//! (src/gl/hardware.rs), and otherwise it is copied to the computer's memory.
//!
//! Here the stream is turned into what the chip wants. Everything that touches the chip happens
//! in a thread of its own (worker.rs), so that a chip that hangs never holds up the player.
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

/// The chip gets this long to open, and to close before the thread is left to itself.
const OPENING: Duration = Duration::from_secs(2);
const CLOSING: Duration = Duration::from_millis(300);
/// Fields are woven together in the computer's memory, so they have to go there anyway.
const INTERLACED: &str = "it is interlaced";

/// The times the chip gets, in microseconds. They are our own, and follow the display order:
/// they tell the pictures apart even when the stream lacks times or has the same one twice. The
/// front end carries the real time.
struct Clock {
    base: i64,
    top: i64,
    recent: VecDeque<i64>,
}

/// Between two sequences. Pictures can be shown before the first one in theirs.
const GAP: i64 = 4_000_000;
const FRAME: i64 = 40_000;

impl Clock {
    /// When the pictures come in the order they are shown.
    fn next(&mut self) -> i64 {
        self.top += FRAME;
        self.top
    }

    /// `fresh`: everything before is shown before this one.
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

/// Is it possible to start at the picture?
#[derive(Clone, Copy, PartialEq, Eq)]
enum Start {
    No,
    /// The picture needs nothing before it, but others may.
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
    /// The latest picture is fields.
    fields: bool,
    /// The shape the chip is running with. None when the next picture must be one it is possible to
    /// start at.
    shape: Option<Shape>,
    clock: Clock,
    /// The first picture in a sequence, or the one after a reset order (MMCO 5).
    fresh: bool,
    /// Pictures that the chip has been given and may still have.
    given: HashSet<u32>,
    /// Every PPS that the chip has, by number.
    sent: HashMap<u8, Raw>,
    /// Hidden pictures, which go in the same packet as the next one that is shown.
    hidden: Vec<Vec<u8>>,
}

impl Card {
    /// `any`: Google's software decoder will do too.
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
            .map_err(|e| Fault::Gone(format!("the thread could not be started: {e}")))?;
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
        // If this goes wrong, the thread is closed when `card` is dropped.
        card.name = answer.recv_timeout(OPENING).unwrap_or_else(|_| Err(Fault::Gone(SILENT.into())))?;
        Ok(card)
    }

    fn send(&self, job: Job) -> Result<(), Fault> {
        let sent = self.jobs.as_ref().is_some_and(|jobs| jobs.send(job).is_ok());
        if sent { Ok(()) } else { Err(Fault::Gone("the thread has ended".into())) }
    }

    /// Makes sure the chip is running with the right shape. `Ok(true)` when it starts over here.
    fn begin(&mut self, shape: Shape, start: Start, private: impl FnOnce() -> [Vec<u8>; 2]) -> Result<bool, Fault> {
        if self.shape == Some(shape) {
            return Ok(false);
        }
        match start {
            Start::No if self.shape.is_some() => return Err(Fault::Never("the picture changes size midway".into())),
            Start::No => return Err(Fault::Gone("the chip can only start on a key frame".into())),
            Start::Open if self.ndk.no_open.load(Relaxed) & 1 << self.codec as u8 != 0 => return Err(Fault::Never("the chip only starts on whole key frames".into())),
            _ => {}
        }
        self.given.clear();
        self.sent.clear();
        self.hidden.clear();
        self.shape = Some(shape);
        self.send(Job::Begin(Begin { shape, private: private(), direct: self.direct && !self.fields, open: start == Start::Open }))?;
        Ok(true)
    }

    /// The chip must have everything that the picture fetches from. `kept` are the pictures that
    /// remain.
    fn holds(&mut self, id: u32, used: impl IntoIterator<Item = u32>, kept: impl Fn(u32) -> bool) -> Result<(), Fault> {
        if used.into_iter().any(|used| used != id && !self.given.contains(&used)) {
            return Err(Fault::Gone("the chip does not have what the picture builds on".into()));
        }
        self.given.retain(|&id| kept(id));
        self.given.insert(id);
        Ok(())
    }

    fn picture(&mut self, data: Vec<u8>, time: i64, reply: Reply) -> Result<(), Fault> {
        self.send(Job::Picture { data, time, direct: self.direct && !self.fields, reply })
    }

    /// The picture that is shown, with the hidden ones before it, or a hidden one that has to wait.
    fn bundled(&mut self, data: Vec<u8>, show: bool, wrap: fn(Vec<Vec<u8>>) -> Vec<u8>, reply: Reply) -> Result<(), Fault> {
        self.hidden.push(data);
        if !show {
            // As many as fit in a VP9 packet, with the one that is shown.
            if self.hidden.len() > 7 {
                return Err(Fault::Never("too many hidden pictures in a row".into()));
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

/// A NAL unit with its start code.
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
        self.direct.then(|| why().map_or("the picture is shown straight from the GPU".into(), |why| format!("the picture goes through the computer's memory: {why}")))
    }

    fn streams(&self) -> bool {
        true
    }

    /// The chip does not release a picture until it has been given several.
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
            return Err("slice groups are decoded in software".into());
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
        // The settings come in the stream too at every new start, because the chip can forget them
        // when it starts over.
        if start != Start::No {
            unit(&mut data, &sps.raw.0);
            self.sent.clear();
            data.extend(units(&first.known[..]));
        }
        if begun && start == Start::Open {
            // A recovery point (D.1.8): the pictures are right from this one on.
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
            return Err("HEVC with extensions".into());
        }
        let Some(vps) = &picture.vps else { return Err(Fault::Gone("the stream has no VPS yet".into())) };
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
        // A picture that is not to be shown never comes out.
        if picture.output { self.picture(data, time, reply) } else { self.send(Job::Silent { data, time, reply }) }
    }

    fn vp9(&mut self, picture: &vp9::Coded, reply: Reply) -> Result<(), Fault> {
        let (h, f) = (&picture.header, &picture.header.format);
        if (f.sx, f.sy) != (1, 1) || !matches!((h.profile, f.depth), (0, 8) | (2, 10)) {
            return Err("VP9 with anything but 4:2:0 in 8 or 10 bits".into());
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
        // Before the picture there can be a key frame that is only shown again. The chip has already
        // been given it, in `again`.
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
            return Err(Fault::Gone("the chip can only start on a key frame".into()));
        }
        self.bundled(data.to_vec(), true, if self.codec == Codec::Av1 { temporal } else { superframe }, reply)
    }
}

impl Card {
    /// Adds a PPS that the chip does not have.
    fn pps(&mut self, id: u8, raw: &Raw, data: &mut Vec<u8>) {
        if self.sent.get(&id).is_none_or(|sent| sent.0 != raw.0) {
            unit(data, &raw.0);
            self.sent.insert(id, raw.clone());
        }
    }
}

/// VP9 and AV1 can have odd dimensions. The chroma is then rounded up.
fn even((width, height): (usize, usize), depth: u8) -> Shape {
    Shape { coded: (width.next_multiple_of(2), height.next_multiple_of(2)), visible: (0, 0, width, height), deep: depth > 8 }
}

/// The pictures in a VP9 packet (annex B): after them their sizes.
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

/// A temporal unit in AV1: a delimiter, and then everything up to and including the picture
/// that is shown.
fn temporal(frames: Vec<Vec<u8>>) -> Vec<u8> {
    let mut out = vec![0x12, 0];
    frames.iter().for_each(|frame| out.extend(frame));
    out
}

/// The system's chip.
#[cfg(target_os = "android")]
pub fn open(codec: Codec, any: bool) -> Result<Card, Fault> {
    Card::new(ndk::system().map_err(Fault::Missing)?, codec, any, version())
}

/// For example "Android 15, manufacturer model".
#[cfg(target_os = "android")]
pub fn version() -> String {
    let [release, maker, model] = [c"ro.build.version.release", c"ro.product.manufacturer", c"ro.product.model"].map(ndk::property);
    format!("Android {release}, {maker} {model}")
}
