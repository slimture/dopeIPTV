//! GPUs that decode to numbered surfaces and read the bits of the stream themselves: Direct3D 11 in
//! Windows (`d3d11`) and VA-API in Linux (`vaapi`). See docs/grafikkort.md.
//!
//! The actual calls to the system are behind `System`, and what the GPU is given is filled in by
//! `Words`. Everything else can therefore be tested on a computer without the GPU. The stream parsing is
//! the same as for software, which takes over when something here gives an error.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use super::pixels::Shelves;
use super::{Codec, Engine, Fault, Reply, SILENT, lists};
use super::loan::{Lend, Lent, Loan, OWN, most};
use crate::video::gpu::{INTERLACED, params};
use crate::video::{Pixels, av1, h264, hevc, vp9};

pub type Res<T> = Result<T, Fault>;

/// What a stream requires of the GPU.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Needs {
    pub codec: Codec,
    /// 8 or 10.
    pub depth: u8,
    /// The dimensions of the coded picture, always even.
    pub width: u32,
    pub height: u32,
    /// Pictures in the GPU's memory.
    pub surfaces: u32,
}

impl Needs {
    /// The dimensions of the surfaces: drivers want whole blocks.
    pub fn room(&self) -> (u32, u32) {
        let block = if matches!(self.codec, Codec::Hevc | Codec::Av1) { 128 } else { 16 };
        (self.width.next_multiple_of(block), self.height.next_multiple_of(block))
    }
}

/// What the GPU is given about a picture, the way the system wants it.
pub struct Buffers {
    pub picture: Vec<u8>,
    pub matrix: Option<Vec<u8>>,
    /// An entry for every slice or tile.
    pub control: Vec<u8>,
    pub data: Vec<u8>,
}

/// A system's way of describing a picture. `surface` gives the name of the surface for one
/// of the stream's pictures, or nothing when it is not on the GPU.
pub trait Words {
    /// How it appears in the log.
    const NAME: &str;
    /// Surfaces on top of the references, so that the next picture seldom has to wait for one.
    const SPARE: u32;
    /// The surface must not be used again until the picture is fetched. Otherwise the GPU has
    /// already put it aside, in the right order.
    const HOLDS: bool;
    fn h264(picture: &h264::Picture, refs: &[h264::RefFrame], number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers>;
    fn hevc(picture: &hevc::Picture, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers>;
    fn vp9(picture: &vp9::Coded, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers>;
    fn av1(picture: &av1::Coded, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers>;
}

/// A fetched picture: each row starts `pitch` bytes after the previous one.
pub struct Mapped<'a> {
    pub luma: &'a [u8],
    pub chroma: &'a [u8],
    pub pitch: usize,
}

/// What is needed from the system.
pub trait System: Send {
    type Session: Session;
    type Words: Words;
    fn name(&self) -> String;
    fn driver(&self) -> String;
    /// How many surfaces a session may have at most.
    fn limit(&self) -> u32 {
        u32::MAX
    }
    fn open(&self, needs: &Needs) -> Res<Self::Session>;
}

/// The visible part: where it starts, width and height.
pub type Visible = (u32, u32, u32, u32);

/// A picture that the one drawing can reach on the GPU, when the GPU is done with it.
pub trait Shown: crate::video::Card {
    fn ready(&self) -> Res<bool>;
}

/// A decoder with its surfaces, and `STAGES` places for pictures that are to be fetched.
pub trait Session: Send + Sync + 'static {
    /// The system's name for a surface.
    fn surface(&self, slot: usize) -> u32 {
        slot as u32
    }
    /// Decodes a picture, or a field, to the surface.
    fn decode(&self, surface: usize, buffers: &Buffers) -> Res<()>;
    /// The picture on the surface is to be fetched when it is decoded. The surface must not get a new
    /// picture until `read` has delivered this one.
    fn copy(&self, surface: usize, stage: usize) -> Res<()>;
    /// Puts the visible part where the one drawing can reach it, or says why it has to go
    /// through memory.
    fn show(&self, _surface: usize, _visible: Visible) -> Result<Arc<dyn Shown>, &'static str> {
        Err("the GPU can't hand out its memory")
    }
    /// What the log should say about the pictures shown directly, when it is out of the ordinary.
    fn note(&self) -> Option<&'static str> {
        None
    }
    /// Hands the picture to `take`, or gives false when the GPU is not done yet.
    fn read(&self, stage: usize, take: &mut dyn FnMut(Mapped)) -> Res<bool>;

    /// Can the surfaces be drawn as they are? Then the session gets more of them, and the methods below are used.
    const LENDS: bool = false;
    /// Why nobody can draw a picture with the visible part `(x, y, width, height)` right now.
    fn hinder(&self, _visible: Visible) -> Option<&'static str> {
        Some("it does not work on this system yet")
    }
    /// Lends out the picture in the place when it is decoded. If it is `Lend::Not` it is fetched with `read`.
    fn lend(&self, _stage: usize, _visible: Visible) -> Res<Lend> {
        Ok(Lend::Not("it does not work on this system yet"))
    }
    /// Hands over the pixels of a surface that is lent out, and thus already decoded.
    fn load(&self, _surface: usize, _take: &mut dyn FnMut(Mapped)) -> Res<()> {
        Err("the surface can't be fetched".into())
    }
}

/// How many pictures may be on their way. The front end never lets through more than eight.
pub const STAGES: usize = 8;
/// How long the GPU may work on a picture before we give up on it.
const PATIENCE: Duration = Duration::from_secs(2);

pub(in crate::video) fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

/// A picture that is to be fetched.
struct Ask {
    surface: usize,
    place: Place,
    reply: Reply,
}

/// Where the picture to be fetched ends up.
enum Place {
    /// A place for system memory, unless the surface can be lent out as it is.
    Stage(usize, Option<(Loan, Visible)>),
    Card(Arc<dyn Shown>),
}

/// What the fetching thread shares with the decoding one.
pub(super) struct Shared<T> {
    pub session: T,
    pub needs: Needs,
    free: Mutex<Vec<usize>>,
    /// Surfaces with pictures that are not fetched yet.
    unread: Mutex<Vec<usize>>,
    /// What is lent out to the one drawing.
    pub lent: Lent,
    /// Nobody wants the pictures any more.
    closed: AtomicBool,
    /// Memory for what is fetched.
    shelves: Shelves,
}

impl<T: Session> Shared<T> {
    fn serve(&self, asks: Receiver<Ask>) {
        for Ask { surface, mut place, reply } in asks {
            let result = match &mut place {
                Place::Stage(stage, loan) => self.fetch(*stage, loan.take()),
                Place::Card(shown) => self.wait(|| shown.ready()).map(|()| Pixels::Card { owner: shown.clone(), at: (0, 0) }),
            };
            // The place must be free when the reply comes, because then the next picture can start.
            lock(&self.unread).retain(|&s| s != surface);
            if let Place::Stage(stage, _) = place {
                lock(&self.free).push(stage);
            }
            match result {
                // The systems do not say reliably how it went, so broken pictures only
                // show in what the front end knows.
                Ok(pixels) => reply.done(pixels, true),
                Err(fault) => reply.fail(fault),
            }
        }
    }

    fn fetch(&self, stage: usize, mut loan: Option<(Loan, Visible)>) -> Res<Pixels> {
        let mut pixels = None;
        self.wait(|| {
            if let Some((own, visible)) = loan.take() {
                match self.session.lend(stage, visible)? {
                    Lend::Ready(show) => {
                        pixels = Some(Pixels::Card { owner: show(own), at: (0, 0) });
                        return Ok(true);
                    }
                    Lend::Later => {
                        loan = Some((own, visible));
                        return Ok(false);
                    }
                    // The surface is no longer lent out, and the rest of the stream goes the same way.
                    Lend::Not(why) => self.lent.refuse(why),
                }
            }
            self.session.read(stage, &mut |m| pixels = Some(self.planes(m)))
        })?;
        pixels.ok_or_else(|| Fault::Gone("the GPU gave no picture".into()))
    }

    fn wait(&self, mut ready: impl FnMut() -> Res<bool>) -> Res<()> {
        let start = Instant::now();
        while !ready()? {
            if self.closed.load(Ordering::Relaxed) {
                return Err(Fault::Gone("the stream has ended".into()));
            }
            if start.elapsed() > PATIENCE {
                return Err(Fault::Gone(SILENT.into()));
            }
            std::thread::sleep(Duration::from_millis(1));
        }
        Ok(())
    }
}

impl<T> Shared<T> {
    pub fn planes(&self, m: Mapped) -> Pixels {
        let needs = &self.needs;
        self.shelves.planes(m.luma, m.chroma, m.pitch, needs.width as usize, needs.height as usize, needs.depth > 8)
    }
}

struct Current<T: Session> {
    shared: Arc<Shared<T>>,
    asks: Option<Sender<Ask>>,
    reader: Option<JoinHandle<()>>,
    /// The picture on each surface.
    slots: Vec<Option<u32>>,
    last: usize,
}

impl<T: Session> Current<T> {
    /// `needs` is without the `lent` surfaces that may be lent out.
    fn new(session: T, needs: Needs, lent: Lent) -> Res<Self> {
        let count = needs.surfaces as usize + lent.most;
        let shared = Arc::new(Shared { session, needs, lent, free: Mutex::new((0..STAGES).collect()), unread: Mutex::default(), closed: AtomicBool::new(false), shelves: Shelves::default() });
        let (asks, queue) = channel();
        let thread = shared.clone();
        let reader = std::thread::Builder::new().name("gpu".into()).spawn(move || thread.serve(queue));
        let reader = reader.map_err(|e| Fault::Gone(format!("the thread could not be started: {e}")))?;
        Ok(Self { shared, asks: Some(asks), reader: Some(reader), slots: vec![None; count], last: 0 })
    }

    fn slot(&self, id: u32) -> Option<usize> {
        self.slots.iter().position(|slot| *slot == Some(id))
    }

    /// Releases the pictures that the stream no longer points at.
    fn keep(&mut self, ids: impl Fn(u32) -> bool) {
        for slot in &mut self.slots {
            *slot = slot.filter(|&id| ids(id));
        }
    }

    /// The surface for a new picture: the one that has been free the longest, so that the GPU is done with it.
    fn take(&mut self, id: u32) -> Res<()> {
        let (count, start) = (self.slots.len(), Instant::now());
        self.last = loop {
            let unread = lock(&self.shared.unread).clone();
            let free = (1..=count).map(|n| (self.last + n) % count).find(|&n| self.slots[n].is_none() && !unread.contains(&n) && !self.shared.lent.has(n));
            match free {
                Some(free) => break free,
                // The one fetching pictures will soon hand one back.
                None if !unread.is_empty() && start.elapsed() < PATIENCE => std::thread::sleep(Duration::from_millis(1)),
                None => return Err(Fault::Gone("all surfaces are busy".into())),
            }
        };
        self.slots[self.last] = Some(id);
        Ok(())
    }

    /// The system's name for the surface where the picture is.
    fn name(&self, id: u32) -> Option<u32> {
        self.slot(id).map(|slot| self.shared.session.surface(slot))
    }

    fn decode(&self, id: u32, buffers: &Buffers) -> Res<()> {
        let surface = self.slot(id).ok_or_else(|| Fault::Gone("the picture has no surface".into()))?;
        self.shared.session.decode(surface, buffers)
    }
}

impl<T: Session> Drop for Current<T> {
    /// Waits for the replies to everything that is on its way.
    fn drop(&mut self) {
        self.asks = None;
        if let Some(reader) = self.reader.take() {
            let _ = reader.join();
        }
    }
}

/// The GPU, the way a decoder uses it.
pub struct Card<S: System> {
    system: S,
    current: Option<Current<S::Session>>,
    /// Pictures that the GPU has been given.
    count: u32,
    /// The pictures are to stay on the GPU when possible, and why the latest one did not.
    direct: bool,
    hinder: Option<&'static str>,
}

impl<S: System> Drop for Card<S> {
    fn drop(&mut self) {
        if let Some(current) = &self.current {
            current.shared.closed.store(true, Ordering::Relaxed);
        }
    }
}

impl<S: System> Card<S> {
    pub fn new(system: S) -> Self {
        Self { system, current: None, count: 0, direct: false, hinder: None }
    }

    /// The decoder for the stream, and the number of the next picture.
    fn prepare(&mut self, codec: Codec, depth: u8, width: u32, height: u32, refs: u32) -> Res<(&mut Current<S::Session>, u32)> {
        // If the surfaces are few they rather go to pictures shown directly. `take` waits when they run out.
        let few = self.direct && S::Session::LENDS && self.system.limit() < refs + 1 + S::Words::SPARE + OWN + refs;
        let needs = Needs { codec, depth, width, height, surfaces: refs + 1 + if few { 2 } else { S::Words::SPARE } };
        if self.current.as_ref().is_none_or(|current| current.shared.needs != needs) {
            // The old one gives its memory back before the new one.
            self.current = None;
            let more = if self.direct && S::Session::LENDS { most(&needs, refs).min(self.system.limit().saturating_sub(needs.surfaces) as usize) } else { 0 };
            let session = |lent: usize| self.system.open(&Needs { surfaces: needs.surfaces + lent as u32, ..needs });
            let (session, lent) = match session(more) {
                Err(_) if more > 0 => (session(0)?, Lent::none("the memory on the GPU was not enough for the surfaces")),
                opened => (opened?, Lent::new(more, refs)),
            };
            self.current = Some(Current::new(session, needs, lent)?);
        }
        // Zero means that nobody wants to know.
        self.count = self.count % 0xffff_fff0 + 1;
        let current = self.current.as_mut().ok_or("no decoder")?;
        Ok((current, self.count))
    }

    /// Fetches the picture, which is completely decoded, or lets the visible part stay on the GPU:
    /// the surface itself as a loan, or a copy on the GPU.
    fn fetch(&mut self, id: u32, visible: Result<Visible, &'static str>, reply: Reply) -> Res<()> {
        let current = self.current.as_ref().ok_or("no decoder")?;
        let gone = |why: &str| Fault::Gone(why.into());
        let surface = current.slot(id).ok_or_else(|| gone("the picture has no surface"))?;
        let (session, visible) = (&current.shared.session, visible.and_then(|visible| if self.direct { Ok(visible) } else { Err("it is set that way") }));
        // A surface that is lent out first goes the same way as those that are fetched, until the GPU is
        // done with it.
        let (shown, loan) = if S::Session::LENDS {
            let loan = visible.and_then(|visible| match session.hinder(visible) {
                Some(why) => Err(why),
                None => Ok((Loan::new(&current.shared, surface)?, visible)),
            });
            self.hinder = loan.as_ref().err().copied();
            (None, loan.ok())
        } else {
            let shown = visible.and_then(|visible| session.show(surface, visible));
            self.hinder = shown.as_ref().err().copied();
            (shown.ok(), None)
        };
        let place = match shown {
            Some(shown) => Place::Card(shown),
            None => {
                let stage = lock(&current.shared.free).pop().ok_or_else(|| gone("too many pictures on their way"))?;
                session.copy(surface, stage)?;
                Place::Stage(stage, loan)
            }
        };
        if S::Words::HOLDS {
            lock(&current.shared.unread).push(surface);
        }
        let asks = current.asks.as_ref().ok_or_else(|| gone("the thread has ended"))?;
        asks.send(Ask { surface, place, reply }).map_err(|_| gone("the thread has ended"))
    }

    fn h264_picture(&mut self, picture: &h264::Picture) -> Res<()> {
        let sps = &picture.sps;
        params::h264_profile(sps)?;
        let refs = u32::from(sps.max_num_ref_frames.max(1));
        let (current, number) = self.prepare(Codec::H264, 8, sps.mb_width() * 16, sps.mb_height() * 16, refs)?;
        current.keep(|id| id == picture.id || picture.refs.iter().any(|r| r.id == id));
        let refs = lists::listed(picture, |id| current.slot(id).is_some())?;
        if !picture.second_field {
            current.take(picture.id)?;
        }
        current.decode(picture.id, &S::Words::h264(picture, &refs, number, |id| current.name(id))?)
    }
}

impl<S: System> Engine for Card<S> {
    fn name(&self) -> String {
        format!("{} ({})", self.system.name(), S::Words::NAME)
    }

    fn driver(&self) -> String {
        self.system.driver()
    }

    fn show_direct(&mut self) {
        self.direct = true;
    }

    fn path(&self) -> Option<String> {
        let current = self.current.as_ref().filter(|_| self.direct)?;
        let fine = || current.shared.session.note().unwrap_or("the picture is shown straight from the GPU").into();
        Some(self.hinder.map_or_else(fine, |why| format!("the picture goes through the computer's memory: {why}")))
    }

    fn waiting(&self) -> usize {
        if self.direct { 8 } else { super::WAITING }
    }

    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Res<()> {
        fields.iter().try_for_each(|field| self.h264_picture(field))?;
        // Fields are interleaved in system memory, so they have to go there anyway.
        let sps = &fields[0].sps;
        self.fetch(fields[0].id, if sps.frame_mbs_only { Ok(sps.visible()) } else { Err(INTERLACED) }, reply)
    }

    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Res<()> {
        let (sps, pps) = (&picture.sps, &picture.pps);
        params::hevc_profile(sps)?;
        if pps.range != Default::default() {
            return Err("HEVC with extensions".into());
        }
        let refs = sps.ordering.last().map_or(16, |o| u32::from(o.0)).saturating_sub(1).max(1);
        let (current, number) = self.prepare(Codec::Hevc, sps.bit_depth_luma, sps.width, sps.height, refs)?;
        current.keep(|id| picture.refs.iter().any(|r| r.id == Some(id)));
        current.take(picture.id)?;
        current.decode(picture.id, &S::Words::hevc(picture, number, |id| current.name(id))?)?;
        let interlaced = sps.vui.as_ref().is_some_and(|vui| vui.field_seq) || sps.ptl.interlaced_source && !sps.ptl.progressive_source;
        self.fetch(picture.id, if interlaced { Err(INTERLACED) } else { Ok(sps.visible()) }, reply)
    }

    fn vp9(&mut self, picture: &vp9::Coded, reply: Reply) -> Res<()> {
        let h = &picture.header;
        params::vp9_profile(h)?;
        let (current, number) = self.prepare(Codec::Vp9, h.format.depth, h.format.width as u32, h.format.height as u32, 8)?;
        current.keep(|id| picture.held.contains(&Some(id)));
        current.take(picture.id)?;
        current.decode(picture.id, &S::Words::vp9(picture, number, |id| current.name(id))?)?;
        self.fetch(picture.id, Ok((0, 0, h.format.width as u32, h.format.height as u32)), reply)
    }

    fn av1(&mut self, picture: &av1::Coded, reply: Reply) -> Res<()> {
        let (h, seq) = (&picture.header, &picture.header.seq);
        params::av1_profile(seq)?;
        let (width, height) = (h.upscaled_width as u32, h.frame_height as u32);
        if width % 2 != 0 || height % 2 != 0 {
            return Err("AV1 with odd dimensions".into());
        }
        if (seq.max_frame_width_minus_1 + 1, seq.max_frame_height_minus_1 + 1) != (width, height) {
            return Err("AV1 with pictures of different sizes".into());
        }
        let (current, number) = self.prepare(Codec::Av1, seq.bit_depth, width, height, 8)?;
        current.keep(|id| picture.held.iter().flatten().any(|held| held.id == id));
        current.take(picture.id)?;
        current.decode(picture.id, &S::Words::av1(picture, number, |id| current.name(id))?)?;
        self.fetch(picture.id, Ok((0, 0, width, height)), reply)
    }
}
