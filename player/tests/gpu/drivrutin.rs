//! A mock driver for Vulkan Video. It decodes in our software, and
//! records everything that a real GPU must not be exposed to: wrong order,
//! wrong layout, slots that do not exist, what is destroyed while in use, and
//! what is left behind.
#![allow(non_snake_case, clippy::missing_safety_doc, clippy::too_many_arguments)]
use super::strom::{self, Av1Std, Decoded, Parameters, Reference, Soft, Std, Vp9Std};
use dopeplayer::video::gpu::vk::*;
use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::ffi::{CStr, c_char, c_void};
use std::ptr::null_mut;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

type Res<T> = Result<T, String>;

/// What goes wrong, and at which time in order.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Fail {
    /// Something cannot be created, because the memory is full.
    Create,
    /// The GPU is lost when something is submitted.
    Submit,
    /// The GPU is lost in the middle of a picture.
    Decode,
    /// The GPU never finishes.
    Hang,
    /// The GPU says that the picture could not be decoded.
    Status,
    /// The memory cannot be exported.
    Export,
}

/// What the GPU is like.
#[derive(Debug, Clone, Copy)]
pub struct Setup {
    pub codecs: u32,
    pub coincide: bool,
    pub separate: bool,
    pub granularity: u32,
    pub size_alignment: u64,
    pub copy_queue: bool,
    pub status: bool,
    pub coherent: bool,
    pub max: u32,
    pub slots: u32,
    pub interlaced: bool,
    pub deep: bool,
    /// The GPU exports memory, and semaphores.
    pub share: (bool, bool),
    pub fail: Option<(Fail, usize)>,
}

impl Default for Setup {
    fn default() -> Self {
        Self {
            codecs: H264 | HEVC | VP9 | AV1,
            coincide: true,
            separate: true,
            granularity: 16,
            size_alignment: 256,
            copy_queue: true,
            status: true,
            coherent: false,
            max: 4096,
            slots: 17,
            interlaced: true,
            deep: true,
            share: (true, true),
            fail: None,
        }
    }
}

const H264: u32 = VK_VIDEO_CODEC_OPERATION_DECODE_H264_BIT_KHR;
const HEVC: u32 = VK_VIDEO_CODEC_OPERATION_DECODE_H265_BIT_KHR;
const VP9: u32 = VK_VIDEO_CODEC_OPERATION_DECODE_VP9_BIT_KHR;
const AV1: u32 = VK_VIDEO_CODEC_OPERATION_DECODE_AV1_BIT_KHR;
/// The queues: the one that draws, the one that decodes, and the one that computes.
const DECODE: u32 = 1;

/// A mock GPU with everything that is on it.
#[derive(Default)]
pub struct World {
    pub setup: Setup,
    state: Mutex<State>,
    moved: Condvar,
    pub wrong: Mutex<Vec<String>>,
    pub decoded: AtomicUsize,
    /// Instances that have not been destroyed.
    pub instances: AtomicUsize,
}

#[derive(Default)]
struct State {
    last: u64,
    objects: HashMap<u64, Object>,
    /// The memory is full when this much is taken. Only counted.
    times: HashMap<Fail, usize>,
    lost: bool,
    hung: bool,
}

struct Object {
    /// Commands on their way that use it.
    busy: usize,
    what: What,
}

enum What {
    Memory { data: Memory, coherent: bool, mapped: bool, visible: bool },
    Buffer { size: u64, usage: u32, memory: Option<Memory>, unread: bool },
    Image { extent: VkExtent3D, usage: u32, shared: bool, memory: bool, layers: Vec<Layer> },
    View { image: u64, layer: usize },
    Semaphore(u64),
    /// A semaphore that only toggles. It is true when it is waiting for someone.
    Switch(bool),
    /// An ordinary picture that can be exported.
    Sheet(Sheet),
    Queries(Vec<Query>),
    Pool { family: u32, buffers: Vec<usize> },
    Session(Session),
    /// `source` is the address of the chain that they were created from.
    Parameters { session: u64, inner: Arc<Parameters>, source: usize },
}

pub struct Sheet {
    extent: VkExtent3D,
    /// Bytes in a pixel.
    pixel: usize,
    memory: Option<Memory>,
    layout: VkImageLayout,
    written: Stamp,
    /// OpenGL has it.
    outside: bool,
    filled: bool,
}

/// The memory, and what the processor sees of it until it asks for more.
#[derive(Clone, Copy)]
struct Memory {
    data: *mut u8,
    view: *mut u8,
    size: usize,
}

// SAFETY: the test makes sure that one at a time touches the memory, as with a real GPU.
unsafe impl Send for Memory {}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Query {
    Unknown,
    Reset,
    Active,
    Done(i32),
}

#[derive(Default, Clone)]
struct Layer {
    layout: VkImageLayout,
    content: Option<Content>,
    /// The submission that wrote, and the one that read in another queue.
    written: Stamp,
    read: Stamp,
    /// Written by the decoder, and not visible to it yet.
    hidden: bool,
}

#[derive(Default, Clone, Copy, PartialEq, Eq, Debug)]
struct Stamp {
    semaphore: u64,
    value: u64,
}

#[derive(Clone)]
struct Content {
    id: u32,
    /// `None` when only one field is finished, and in that case whether it is the bottom one.
    data: Option<Arc<Decoded>>,
    bottom: bool,
    poc: i32,
}

struct Session {
    /// Can apply film grain.
    grain: bool,
    codec: u32,
    extent: VkExtent2D,
    slots: Vec<Option<Resource>>,
    active: u32,
    memory: bool,
    reset: bool,
    soft: Option<Box<Soft>>,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct Resource {
    image: u64,
    layer: usize,
    size: (u32, u32),
}

/// A handle that the loader must be able to read: first a number that is shared
/// by everything in the same instance or device.
#[repr(C)]
struct Handle {
    key: usize,
    world: Arc<World>,
    kind: Kind,
}

enum Kind {
    Instance { card: usize },
    Card,
    Device { queues: Mutex<Vec<(u32, usize)>>, instance: usize },
    Queue { family: u32, tasks: Mutex<Option<Sender<Submission>>>, thread: Mutex<Option<std::thread::JoinHandle<()>>> },
    Commands { pool: u64, family: u32, tape: Mutex<Tape> },
}

/// What is recorded in a command buffer.
#[derive(Default)]
struct Tape {
    phase: Phase,
    commands: Vec<Command>,
    uses: HashSet<u64>,
}

#[derive(Default, PartialEq, Eq, Debug, Clone, Copy)]
enum Phase {
    #[default]
    Initial,
    Recording,
    Ready,
    Pending,
    Done,
}

#[derive(Clone)]
struct Change {
    image: u64,
    layer: usize,
    from: VkImageLayout,
    to: VkImageLayout,
}

struct Picture {
    std: Std,
    refs: Vec<(Resource, Reference)>,
    setup: (Resource, Reference),
    target: Resource,
    buffer: u64,
    range: (u64, u64),
    offsets: Vec<u32>,
}

enum Command {
    Barrier { changes: Vec<Change>, decoded: bool, host: bool },
    Reset(u64, usize),
    Ask(u64, usize),
    Asked(u64, usize),
    Begin { session: u64, parameters: u64, bound: Vec<(i32, Resource)> },
    Control,
    Decode(Box<Picture>),
    End,
    Copy { image: u64, layout: VkImageLayout, buffer: u64, regions: Vec<VkBufferImageCopy> },
    /// From the decoder's picture to one that can be exported.
    Move { image: u64, sheet: u64, region: VkImageCopy },
    /// Such a picture changes layout, and perhaps owner.
    Hand { sheet: u64, from: VkImageLayout, to: VkImageLayout, out: Option<bool> },
}

struct Submission {
    waits: Vec<Stamp>,
    signals: Vec<Stamp>,
    commands: usize,
    uses: Vec<u64>,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

/// The handles that are valid right now.
static LIVE: Mutex<Option<HashSet<usize>>> = Mutex::new(None);
static KEYS: AtomicUsize = AtomicUsize::new(1);

fn handle(key: usize, world: &Arc<World>, kind: Kind) -> usize {
    let new = Box::into_raw(Box::new(Handle { key, world: world.clone(), kind })) as usize;
    lock(&LIVE).get_or_insert_default().insert(new);
    new
}

fn at<'a>(handle: usize) -> &'a Handle {
    if !lock(&LIVE).get_or_insert_default().contains(&handle) {
        eprintln!("ett handtag som inte finns: {handle:#x}\n{}", std::backtrace::Backtrace::force_capture());
        std::process::abort();
    }
    // SAFETY: it exists, and is only removed by `drop_handle`.
    unsafe { &*(handle as *const Handle) }
}

fn drop_handle(handle: usize) {
    at(handle);
    lock(&LIVE).get_or_insert_default().remove(&handle);
    // SAFETY: created by `handle`, and was removed from the list just now.
    drop(unsafe { Box::from_raw(handle as *mut Handle) });
}

fn slice<'a, T>(data: *const T, count: u32) -> &'a [T] {
    // SAFETY: the caller of Vulkan promises that there are this many there.
    if count == 0 { &[] } else { unsafe { std::slice::from_raw_parts(data, count as usize) } }
}

/// All chains start like this.
#[repr(C)]
struct Link {
    kind: VkStructureType,
    next: *mut Link,
}

/// The one in the chain that is of type `T`.
fn chain<'a, T: Default>(mut next: *const c_void) -> Option<&'a mut T> {
    let sample = T::default();
    // SAFETY: everything in a chain starts as `Link`.
    unsafe {
        let kind = (*(&raw const sample).cast::<Link>()).kind;
        while !next.is_null() {
            let link = next.cast::<Link>();
            if (*link).kind == kind {
                return Some(&mut *next.cast_mut().cast());
            }
            next = (*link).next.cast();
        }
    }
    None
}

impl World {
    pub fn new(setup: Setup) -> Arc<Self> {
        Arc::new(Self { setup, ..Self::default() })
    }

    pub fn complain(&self, what: impl Into<String>) {
        let mut wrong = lock(&self.wrong);
        if wrong.len() < 50 {
            wrong.push(what.into());
        }
    }

    /// Rereads what the parameters were created from, as NVIDIA does. A GPU that has hung
    /// can do that at any time, also when the player has gone over to software.
    pub fn read_again(&self) -> usize {
        let state = lock(&self.state);
        let made = state.objects.values().filter_map(|o| if let What::Parameters { inner, source, .. } = &o.what { Some((inner, source)) } else { None });
        let made: Vec<_> = made.collect();
        for (inner, source) in &made {
            if !read_parameters(**source as *const c_void).is_ok_and(|again| again.same(inner)) {
                self.complain("parametrarnas minne är släppt fast kortet har hängt sig");
            }
        }
        made.len()
    }

    /// Should this go wrong now?
    fn fails(&self, state: &mut State, how: Fail) -> bool {
        let time = state.times.entry(how).or_default();
        *time += 1;
        self.setup.fail == Some((how, *time - 1))
    }

    /// How many times it has happened.
    pub fn times(&self, how: Fail) -> usize {
        lock(&self.state).times.get(&how).copied().unwrap_or(0)
    }

    pub fn create(&self, what: What2, out: *mut u64) -> VkResult {
        let mut state = lock(&self.state);
        if self.fails(&mut state, Fail::Create) {
            return VK_ERROR_OUT_OF_DEVICE_MEMORY;
        }
        state.last += 1;
        let last = state.last;
        state.objects.insert(last, Object { busy: 0, what: what.0 });
        // SAFETY: `out` belongs to the caller.
        unsafe { *out = last };
        VK_SUCCESS
    }

    fn destroy(&self, id: u64, kind: &str, fits: impl Fn(&What) -> bool) -> Option<What> {
        if id == 0 {
            return None;
        }
        let mut state = lock(&self.state);
        let Some(object) = state.objects.remove(&id) else {
            self.complain(format!("{kind} {id} rivs men finns inte"));
            return None;
        };
        if object.busy > 0 && !state.lost {
            self.complain(format!("{kind} {id} rivs medan kortet använder det"));
        }
        if !fits(&object.what) {
            self.complain(format!("{kind} {id} är något annat"));
        }
        Some(object.what)
    }
}

/// Only so that `What` does not need to be public.
pub struct What2(What);

impl State {
    fn sheet(&mut self, id: u64) -> Res<&mut Sheet> {
        match self.what(id)? {
            What::Sheet(sheet) => Ok(sheet),
            _ => Err("inte en bild att lämna ut".into()),
        }
    }

    /// Has the semaphore got that far?
    fn passed(&mut self, stamp: &Stamp) -> bool {
        match self.what(stamp.semaphore) {
            Ok(What::Semaphore(value)) => *value >= stamp.value,
            Ok(What::Switch(on)) => *on,
            _ => false,
        }
    }

    fn what(&mut self, id: u64) -> Res<&mut What> {
        self.objects.get_mut(&id).map(|o| &mut o.what).ok_or(format!("objekt {id} finns inte"))
    }

    fn layer(&mut self, image: u64, layer: usize) -> Res<&mut Layer> {
        match self.what(image)? {
            What::Image { layers, .. } => layers.get_mut(layer).ok_or("lagret finns inte".into()),
            _ => Err("inte en bild".into()),
        }
    }

    fn session(&mut self, id: u64) -> Res<&mut Session> {
        match self.what(id)? {
            What::Session(session) => Ok(session),
            _ => Err("inte en session".into()),
        }
    }

    fn query(&mut self, id: u64, n: usize) -> Res<&mut Query> {
        match self.what(id)? {
            What::Queries(list) => list.get_mut(n).ok_or("frågan finns inte".into()),
            _ => Err("inte frågor".into()),
        }
    }

    fn value(&mut self, id: u64) -> Res<&mut u64> {
        match self.what(id)? {
            What::Semaphore(value) => Ok(value),
            _ => Err("inte en semafor".into()),
        }
    }
}

/// What applies while a submission runs.
struct Run<'a> {
    world: &'a World,
    waits: Vec<Stamp>,
    own: Stamp,
    coding: Option<Coding>,
    query: Option<(u64, usize)>,
}

struct Coding {
    session: u64,
    parameters: Arc<Parameters>,
    bound: Vec<(i32, Resource)>,
}

impl Run<'_> {
    /// Have we waited for what happened then? The same queue goes in order.
    fn after(&self, then: Stamp) -> bool {
        then == Stamp::default() || then.semaphore == self.own.semaphore || self.waits.iter().any(|w| w.semaphore == then.semaphore && w.value >= then.value)
    }

    fn step(&mut self, command: &Command) -> Res<()> {
        let mut state = lock(&self.world.state);
        // If the GPU is lost everything counts as finished, and then the player may destroy what
        // we are using. So this is checked with the same lock that looks it up.
        if state.lost {
            return Ok(());
        }
        match command {
            Command::Barrier { changes, decoded, host } => {
                for object in state.objects.values_mut() {
                    match &mut object.what {
                        What::Image { layers, .. } if *decoded => layers.iter_mut().for_each(|l| l.hidden = false),
                        What::Buffer { unread, .. } if *host => *unread = false,
                        _ => {}
                    }
                }
                for change in changes {
                    let own = self.own;
                    let layer = state.layer(change.image, change.layer)?;
                    if !self.after(layer.written) || !self.after(layer.read) {
                        return Err(format!("layouten byts utan att vänta: {:?} {:?}, väntar på {:?}", layer.written, layer.read, self.waits));
                    }
                    if change.from == VK_IMAGE_LAYOUT_UNDEFINED {
                        layer.content = None;
                    } else if change.from != layer.layout {
                        return Err(format!("layouten är {} men sägs vara {}", layer.layout, change.from));
                    }
                    layer.layout = change.to;
                    layer.read = own;
                }
            }
            Command::Reset(pool, n) => *state.query(*pool, *n)? = Query::Reset,
            Command::Ask(pool, n) => {
                let query = state.query(*pool, *n)?;
                if *query != Query::Reset {
                    return Err(format!("frågan ställs utan att vara nollställd: {query:?}"));
                }
                *query = Query::Active;
                self.query = Some((*pool, *n));
            }
            Command::Asked(pool, n) => {
                if self.query.take() != Some((*pool, *n)) {
                    return Err("en annan fråga avslutas".into());
                }
                if let query @ Query::Active = state.query(*pool, *n)? {
                    *query = Query::Done(0);
                }
            }
            Command::Begin { session, parameters, bound } => {
                let inner = if *parameters == 0 {
                    if state.session(*session)?.codec != VP9 {
                        return Err("parametrarna saknas".into());
                    }
                    Arc::new(Parameters::None)
                } else {
                    let What::Parameters { inner, session: owner, source } = state.what(*parameters)? else { return Err("inte parametrar".into()) };
                    if owner != session {
                        return Err("parametrarna hör till en annan session".into());
                    }
                    // Like NVIDIA: what was pointed out is read again for each picture.
                    if !read_parameters(*source as *const c_void)?.same(inner) {
                        return Err("det som parametrarna skapades ur är borta".into());
                    }
                    inner.clone()
                };
                let opened = state.session(*session)?;
                if !opened.memory {
                    return Err("sessionen saknar minne".into());
                }
                for (slot, resource) in bound.iter().filter(|(slot, _)| *slot >= 0) {
                    if opened.slots.get(*slot as usize).copied().flatten() != Some(*resource) {
                        return Err(format!("plats {slot} har inte den bilden: {:?} mot {resource:?}", opened.slots.get(*slot as usize)));
                    }
                }
                self.coding = Some(Coding { session: *session, parameters: inner, bound: bound.clone() });
            }
            Command::Control => {
                let coding = self.coding.as_ref().ok_or("ingen session är öppen")?;
                let session = state.session(coding.session)?;
                session.reset = true;
                session.slots.fill(None);
            }
            Command::End => {
                self.coding.take().ok_or("ingen session är öppen")?;
            }
            Command::Decode(picture) => {
                drop(state);
                self.decode(picture)?;
            }
            Command::Hand { sheet, from, to, out } => {
                let own = self.own;
                let written = state.sheet(*sheet)?.written;
                // The one that reads to memory has waited in its own thread.
                let waited = self.after(written) || state.passed(&written);
                let place = state.sheet(*sheet)?;
                if !waited {
                    return Err("en bild att lämna ut används utan att vänta".into());
                }
                if place.outside && *out != Some(false) && *from != VK_IMAGE_LAYOUT_UNDEFINED {
                    return Err("bilden är hos OpenGL".into());
                }
                if *from == VK_IMAGE_LAYOUT_UNDEFINED {
                    (place.filled, place.outside) = (false, false);
                    if place.memory.is_some_and(|m| super::ogl::reading(m.data)) {
                        return Err("skriver i en bild som OpenGL läser".into());
                    }
                } else if *from != place.layout {
                    return Err(format!("layouten är {} men sägs vara {from}", place.layout));
                }
                (place.layout, place.written) = (*to, own);
                place.outside = out.unwrap_or(place.outside);
            }
            Command::Move { image, sheet, region } => {
                let own = self.own;
                let layer = state.layer(*image, region.srcSubresource.baseArrayLayer as usize)?.clone();
                if layer.layout != VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL || !self.after(layer.written) {
                    return Err(format!("kopierar till OpenGL för tidigt, ur layout {}", layer.layout));
                }
                let data = layer.content.and_then(|c| c.data).ok_or("kopierar en tom eller halv bild")?;
                let first = region.srcSubresource.aspectMask == VK_IMAGE_ASPECT_PLANE_0_BIT;
                let source = if first { &data.luma } else { &data.chroma };
                let whole = if first { (data.width, data.height) } else { (data.width / 2, data.height / 2) };
                let place = state.sheet(*sheet)?;
                let row = whole.0 * place.pixel;
                let (x, y) = (region.srcOffset.x as usize, region.srcOffset.y as usize);
                let (w, h) = (region.extent.width as usize, region.extent.height as usize);
                let same = (place.extent.width as usize, place.extent.height as usize) == (w, h) && region.dstOffset.x == 0 && region.dstOffset.y == 0;
                if source.len() != row * whole.1 || x + w > whole.0 || y + h > whole.1 || !same || place.layout != VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL || place.outside {
                    return Err("kopierar fel del till OpenGL".into());
                }
                let memory = place.memory.ok_or("bilden saknar minne")?;
                if super::ogl::reading(memory.data) {
                    return Err("skriver i en bild som OpenGL läser".into());
                }
                for line in 0..h {
                    let from = &source[(y + line) * row + x * place.pixel..][..w * place.pixel];
                    // SAFETY: the memory holds the picture, row by row.
                    unsafe { std::ptr::copy_nonoverlapping(from.as_ptr(), memory.data.add(line * w * place.pixel), from.len()) };
                }
                (place.filled, place.written) = (true, own);
            }
            Command::Copy { image, buffer, regions, .. } if matches!(state.what(*image)?, What::Sheet(_)) => {
                let place = state.sheet(*image)?;
                let (w, h, pixel) = (place.extent.width as usize, place.extent.height as usize, place.pixel);
                if place.outside || !place.filled || place.layout != VK_IMAGE_LAYOUT_GENERAL {
                    return Err("läser en bild som är hos OpenGL eller är tom".into());
                }
                let from = place.memory.ok_or("bilden saknar minne")?;
                let [region] = regions[..] else { return Err("en del i taget".into()) };
                let What::Buffer { size, memory, unread, .. } = state.what(*buffer)? else { return Err("inte en buffert".into()) };
                let memory = memory.ok_or("bufferten saknar minne")?;
                let row = region.bufferRowLength as usize * pixel;
                if region.bufferOffset as usize + row * (h - 1) + w * pixel > *size as usize || (region.imageExtent.width as usize, region.imageExtent.height as usize) != (w, h) {
                    return Err("bufferten räcker inte".into());
                }
                *unread = true;
                for line in 0..h {
                    // SAFETY: checked above.
                    unsafe { std::ptr::copy_nonoverlapping(from.data.add(line * w * pixel), memory.data.add(region.bufferOffset as usize + line * row), w * pixel) };
                }
            }
            Command::Copy { image, layout, buffer, regions } => {
                for region in regions {
                    let part = &region.imageSubresource;
                    let layer = state.layer(*image, part.baseArrayLayer as usize)?;
                    if layer.layout != *layout || *layout != VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL {
                        return Err(format!("kopierar ur layout {}", layer.layout));
                    }
                    if !self.after(layer.written) {
                        return Err("kopierar utan att vänta på avkodningen".into());
                    }
                    let content = layer.content.as_ref().ok_or("kopierar en tom bild")?;
                    let data = content.data.clone().ok_or("kopierar en halv bild")?;
                    let first = part.aspectMask == VK_IMAGE_ASPECT_PLANE_0_BIT;
                    let source = if first { &data.luma } else { &data.chroma };
                    let whole = if first { (data.width, data.height) } else { (data.width / 2, data.height / 2) };
                    if (region.imageExtent.width as usize, region.imageExtent.height as usize) != whole || part.layerCount != 1 || !first && part.aspectMask != VK_IMAGE_ASPECT_PLANE_1_BIT {
                        return Err("kopierar något annat än hela bilden".into());
                    }
                    let What::Buffer { size, memory, unread, .. } = state.what(*buffer)? else { return Err("inte en buffert".into()) };
                    let memory = memory.ok_or("bufferten saknar minne")?;
                    if region.bufferOffset + source.len() as u64 > *size || !region.bufferOffset.is_multiple_of(if data.luma.len() > whole.0 * whole.1 * 4 { 4 } else { 2 }) {
                        return Err("bufferten räcker inte".into());
                    }
                    *unread = true;
                    // SAFETY: the buffer is large enough and its memory lives while it is used.
                    unsafe { std::ptr::copy_nonoverlapping(source.as_ptr(), memory.data.add(region.bufferOffset as usize), source.len()) };
                }
            }
        }
        Ok(())
    }

    /// Decodes a picture.
    fn decode(&mut self, picture: &Picture) -> Res<()> {
        let coding = self.coding.as_ref().ok_or("ingen session är öppen")?;
        let setup = &self.world.setup;
        let mut state = lock(&self.world.state);
        if state.lost {
            return Ok(());
        }
        let bad = self.world.fails(&mut state, Fail::Status);
        if self.world.fails(&mut state, Fail::Decode) {
            state.lost = true;
            return Ok(());
        }
        let extent = match &*coding.parameters {
            Parameters::H264(sps, _) => sps.coded_size(),
            Parameters::Hevc(sps, _) => (sps.width, sps.height),
            Parameters::Av1(p) => (u32::from(p.0.max_frame_width_minus_1) + 1, u32::from(p.0.max_frame_height_minus_1) + 1),
            Parameters::None => picture.target.size,
        };
        let session = state.session(coding.session)?;
        if !session.reset {
            return Err("sessionen är inte nollställd".into());
        }
        let fields = |r: &Reference| {
            use StdVideoDecodeH264ReferenceInfoFlags as R;
            if session.codec == H264 && r.h264.flags.0 & R::top_field_flag != 0 && r.h264.flags.0 & R::bottom_field_flag != 0 { 2 } else { 1 }
        };
        let active: u32 = picture.refs.iter().map(|(_, r)| fields(r)).sum();
        if active > session.active {
            return Err(format!("{active} referenser, men sessionen har {}", session.active));
        }
        let own = picture.setup.1.slot;
        if own < 0 || own as usize >= session.slots.len() {
            return Err(format!("plats {own} finns inte"));
        }
        for (resource, reference) in &picture.refs {
            if !coding.bound.contains(&(reference.slot, *resource)) {
                return Err(format!("referensen på plats {} är inte bunden", reference.slot));
            }
            if session.slots[reference.slot as usize] != Some(*resource) {
                return Err(format!("plats {} är inte i bruk", reference.slot));
            }
        }
        if !coding.bound.iter().any(|(_, r)| *r == picture.setup.0) {
            return Err("platsen för bilden är inte bunden".into());
        }
        let coincide = picture.target == picture.setup.0;
        if picture.std.grain() && !session.grain {
            return Err("sessionen kan inte lägga på korn".into());
        }
        // With grain the picture to show is always a separate one.
        if coincide != (setup.coincide && !picture.std.grain()) {
            return Err("bilden att visa och platsen i bildminnet".into());
        }
        // Another slot that is in use must not be overwritten.
        let held: Vec<(usize, Resource)> = session.slots.iter().enumerate().filter_map(|(i, s)| Some((i, (*s)?))).collect();
        if held.iter().any(|(i, r)| *i != own as usize && (r.image, r.layer) == (picture.setup.0.image, picture.setup.0.layer)) {
            return Err("skriver över en bild på en annan plats".into());
        }
        let mut soft = session.soft.take().ok_or("sessionen används redan")?;
        let mut touched = vec![(picture.setup.0, true)];
        touched.extend(picture.refs.iter().filter(|(r, _)| *r != picture.setup.0).map(|(r, _)| (*r, false)));
        if !coincide {
            touched.push((picture.target, true));
        }
        for (n, (resource, write)) in touched.iter().enumerate() {
            if resource.size != extent {
                return Err(format!("bilden är {:?} men strömmen {extent:?}", resource.size));
            }
            let layer = state.layer(resource.image, resource.layer)?;
            let wanted = if !coincide && n + 1 == touched.len() { VK_IMAGE_LAYOUT_VIDEO_DECODE_DST_KHR } else { VK_IMAGE_LAYOUT_VIDEO_DECODE_DPB_KHR };
            if layer.layout != wanted {
                return Err(format!("layouten är {} och skulle vara {wanted}", layer.layout));
            }
            if !self.after(layer.read) || !self.after(layer.written) {
                return Err("avkodar utan att vänta på kopian".into());
            }
            if layer.hidden {
                return Err("det som skrevs före är inte synligt".into());
            }
            if *write {
                layer.written = self.own;
                layer.hidden = true;
            }
        }
        // The half that already exists, when this is the second field.
        let field = picture.std.field();
        let half = state.layer(picture.setup.0.image, picture.setup.0.layer)?.content.clone();
        let second = match (&half, field) {
            (None, _) => false,
            (Some(half), Some(bottom)) if half.data.is_none() && half.bottom != bottom => true,
            _ => return Err("skriver över en bild som inte är tömd".into()),
        };
        let id = half.as_ref().filter(|_| second).map_or_else(
            || {
                state.last += 1;
                state.last as u32
            },
            |half| half.id,
        );
        let mut refs = Vec::new();
        for (resource, reference) in &picture.refs {
            let content = state.layer(resource.image, resource.layer)?.content.as_ref().ok_or("en tom referens")?;
            if matches!(picture.std, Std::Hevc(_)) && reference.hevc.PicOrderCntVal != content.poc {
                return Err(format!("referensen är bild {} och inte {}", content.poc, reference.hevc.PicOrderCntVal));
            }
            refs.push(Reference { id: content.id, ..*reference });
        }
        let mut live = HashSet::from([id]);
        for (_, resource) in &held {
            live.extend(state.layer(resource.image, resource.layer)?.content.as_ref().map(|c| c.id));
        }
        let What::Buffer { memory, .. } = state.what(picture.buffer)? else { return Err("inte en buffert".into()) };
        let memory = memory.ok_or("bufferten saknar minne")?;
        // With the lock: if the GPU is lost the buffer may be destroyed while we decode.
        // SAFETY: `range` is checked against the buffer, which exists now.
        let data = unsafe { std::slice::from_raw_parts(memory.data.add(picture.range.0 as usize), picture.range.1 as usize) }.to_vec();
        drop(state);
        let done = soft.decode(&coding.parameters, &picture.std, &refs, &live, id, second, &data, &picture.offsets);
        let mut state = lock(&self.world.state);
        if state.lost {
            return Ok(());
        }
        let done = done?;
        if done.is_some() {
            self.world.decoded.fetch_add(1, Ordering::Relaxed);
        }
        let damaged = bad || done.as_ref().is_some_and(|d| !d.sound);
        let poc = picture.setup.1.hevc.PicOrderCntVal;
        let content = Content { id, data: done.map(Arc::new), bottom: field == Some(true), poc };
        for resource in [picture.setup.0, picture.target] {
            state.layer(resource.image, resource.layer)?.content = Some(content.clone());
        }
        let session = state.session(coding.session)?;
        session.soft = Some(soft);
        session.slots[own as usize] = picture.std.reference().then_some(picture.setup.0);
        if let Some((pool, n)) = self.query
            && damaged
        {
            *state.query(pool, n)? = Query::Done(-1);
        }
        Ok(())
    }
}

/// A queue: what is submitted runs in order.
fn serve(world: &World, tasks: Receiver<Submission>) {
    for task in tasks {
        let mut state = lock(&world.state);
        if world.fails(&mut state, Fail::Hang) {
            state.hung = true;
        }
        while !state.lost && (state.hung || task.waits.iter().any(|w| !state.passed(w))) {
            if state.hung {
                // What hangs never finishes, but the test must end.
                return;
            }
            state = world.moved.wait_timeout(state, Duration::from_millis(100)).unwrap_or_else(|e| e.into_inner()).0;
        }
        for wait in &task.waits {
            if let Ok(What::Switch(on)) = state.what(wait.semaphore) {
                *on = false;
            }
        }
        let lost = state.lost;
        drop(state);
        let Kind::Commands { tape, .. } = &at(task.commands).kind else { unreachable!() };
        let mut tape = lock(tape);
        if !lost {
            let own = task.signals.first().copied().unwrap_or_default();
            let mut run = Run { world, waits: task.waits, own, coding: None, query: None };
            for command in &tape.commands {
                if lock(&world.state).lost {
                    break;
                }
                if let Err(what) = run.step(command) {
                    world.complain(what);
                    // So that the test does not go on with errors that follow.
                    lock(&world.state).lost = true;
                    break;
                }
            }
        }
        tape.phase = Phase::Done;
        drop(tape);
        let mut state = lock(&world.state);
        // The other queue may have lost the GPU in the middle of it.
        let lost = state.lost;
        for id in &task.uses {
            if let Some(object) = state.objects.get_mut(id) {
                object.busy -= 1;
                if matches!(object.what, What::Buffer { unread: true, .. }) && !lost {
                    world.complain("kopian är inte synlig för processorn");
                }
            }
        }
        if !state.lost {
            for signal in &task.signals {
                if let Ok(What::Switch(on)) = state.what(signal.semaphore) {
                    if std::mem::replace(on, true) {
                        world.complain("en semafor slår om två gånger utan att någon väntar");
                    }
                    continue;
                }
                match state.value(signal.semaphore) {
                    Ok(value) if *value < signal.value => *value = signal.value,
                    _ => world.complain("tidslinjen går bakåt"),
                }
            }
        }
        world.moved.notify_all();
    }
}

// ---- The instance and the GPU ----

thread_local! {
    /// The GPU that the next instance on this thread gets.
    pub static NEXT: RefCell<Option<Arc<World>>> = const { RefCell::new(None) };
}

unsafe extern "system" fn vkCreateInstance(_: *const VkInstanceCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkInstance) -> VkResult {
    let Some(world) = NEXT.take() else { return VK_ERROR_INCOMPATIBLE_DRIVER };
    let key = KEYS.fetch_add(1, Ordering::Relaxed) << 4;
    let card = handle(key, &world, Kind::Card);
    world.instances.fetch_add(1, Ordering::Relaxed);
    unsafe { *out = handle(key, &world, Kind::Instance { card }) };
    VK_SUCCESS
}

unsafe extern "system" fn vkDestroyInstance(instance: VkInstance, _: *const VkAllocationCallbacks) {
    let (world, Kind::Instance { card }) = (&at(instance).world, &at(instance).kind) else { unreachable!() };
    world.instances.fetch_sub(1, Ordering::Relaxed);
    drop_handle(*card);
    drop_handle(instance);
}

/// Lists are handed out like this: first the count, then as many as there is room for.
unsafe fn list<T: Copy>(all: &[T], count: *mut u32, out: *mut T) -> VkResult {
    unsafe {
        if out.is_null() {
            *count = all.len() as u32;
            return VK_SUCCESS;
        }
        let fits = all.len().min(*count as usize);
        std::ptr::copy_nonoverlapping(all.as_ptr(), out, fits);
        *count = fits as u32;
        if fits < all.len() { VK_INCOMPLETE } else { VK_SUCCESS }
    }
}

unsafe extern "system" fn vkEnumeratePhysicalDevices(instance: VkInstance, count: *mut u32, out: *mut VkPhysicalDevice) -> VkResult {
    let Kind::Instance { card } = at(instance).kind else { unreachable!() };
    unsafe { list(&[card], count, out) }
}

fn name<const N: usize>(text: &str) -> [c_char; N] {
    std::array::from_fn(|i| text.as_bytes().get(i).map_or(0, |&b| b as c_char))
}

unsafe extern "system" fn vkGetPhysicalDeviceProperties(_: VkPhysicalDevice, out: *mut VkPhysicalDeviceProperties) {
    let mut p = VkPhysicalDeviceProperties { apiVersion: 1 << 22 | 3 << 12, driverVersion: 1, vendorID: 0x10000, deviceID: 1, deviceType: VK_PHYSICAL_DEVICE_TYPE_CPU, deviceName: name("låtsaskort"), ..Default::default() };
    let l = &mut p.limits;
    (l.maxImageDimension1D, l.maxImageDimension2D, l.maxImageDimension3D, l.maxImageDimensionCube, l.maxImageArrayLayers) = (4096, 4096, 256, 4096, 256);
    (l.maxMemoryAllocationCount, l.bufferImageGranularity, l.nonCoherentAtomSize, l.minMemoryMapAlignment) = (4096, 1, 64, 64);
    (l.optimalBufferCopyOffsetAlignment, l.optimalBufferCopyRowPitchAlignment, l.maxPushConstantsSize) = (1, 1, 128);
    (l.maxBoundDescriptorSets, l.maxFramebufferWidth, l.maxFramebufferHeight, l.maxFramebufferLayers) = (4, 4096, 4096, 256);
    unsafe { *out = p };
}

unsafe extern "system" fn vkGetPhysicalDeviceProperties2(card: VkPhysicalDevice, out: *mut VkPhysicalDeviceProperties2) {
    unsafe {
        vkGetPhysicalDeviceProperties(card, &mut (*out).properties);
        if let Some(driver) = chain::<VkPhysicalDeviceDriverProperties>((*out).pNext) {
            (driver.driverName, driver.driverInfo) = (name("låtsasdrivrutin"), name("för proven"));
        }
        if let Some(id) = chain::<VkPhysicalDeviceIDProperties>((*out).pNext) {
            (id.deviceUUID, id.driverUUID) = (super::ogl::DEVICE, super::ogl::DRIVER);
        }
        if let Some(v11) = chain::<VkPhysicalDeviceVulkan11Properties>((*out).pNext) {
            (v11.maxMemoryAllocationSize, v11.maxPerSetDescriptors) = (1 << 30, 1024);
        }
        if let Some(v13) = chain::<VkPhysicalDeviceVulkan13Properties>((*out).pNext) {
            v13.maxBufferSize = 1 << 30;
        }
        if let Some(v12) = chain::<VkPhysicalDeviceVulkan12Properties>((*out).pNext) {
            v12.maxTimelineSemaphoreValueDifference = 1 << 31;
        }
        if let Some(timeline) = chain::<VkPhysicalDeviceTimelineSemaphoreProperties>((*out).pNext) {
            timeline.maxTimelineSemaphoreValueDifference = 1 << 31;
        }
        if let Some(m3) = chain::<VkPhysicalDeviceMaintenance3Properties>((*out).pNext) {
            (m3.maxMemoryAllocationSize, m3.maxPerSetDescriptors) = (1 << 30, 1024);
        }
        if let Some(m4) = chain::<VkPhysicalDeviceMaintenance4Properties>((*out).pNext) {
            m4.maxBufferSize = 1 << 30;
        }
    }
}

unsafe extern "system" fn vkGetPhysicalDeviceFeatures(_: VkPhysicalDevice, out: *mut VkPhysicalDeviceFeatures) {
    unsafe { *out = VkPhysicalDeviceFeatures::default() };
}

unsafe extern "system" fn vkGetPhysicalDeviceFeatures2(_: VkPhysicalDevice, out: *mut VkPhysicalDeviceFeatures2) {
    unsafe {
        let next = (*out).pNext;
        if let Some(f) = chain::<VkPhysicalDeviceVulkan13Features>(next) {
            f.synchronization2 = 1;
        }
        if let Some(f) = chain::<VkPhysicalDeviceVulkan12Features>(next) {
            f.timelineSemaphore = 1;
        }
        if let Some(f) = chain::<VkPhysicalDeviceVulkan11Features>(next) {
            f.samplerYcbcrConversion = 1;
        }
        if let Some(f) = chain::<VkPhysicalDeviceVideoDecodeVP9FeaturesKHR>(next) {
            f.videoDecodeVP9 = 1;
        }
    }
}

fn families(setup: &Setup) -> Vec<(VkQueueFamilyProperties, u32)> {
    let family = |flags, size| VkQueueFamilyProperties { queueFlags: flags, queueCount: 1, timestampValidBits: 0, minImageTransferGranularity: VkExtent3D { width: size, height: size, depth: 1 } };
    let mut out = vec![
        (family(VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_TRANSFER_BIT | if setup.copy_queue { VK_QUEUE_COMPUTE_BIT } else { 0 }, 1), 0),
        (family(VK_QUEUE_VIDEO_DECODE_BIT_KHR | VK_QUEUE_TRANSFER_BIT, 1), setup.codecs),
    ];
    if setup.copy_queue {
        out.push((family(VK_QUEUE_COMPUTE_BIT | VK_QUEUE_TRANSFER_BIT, 1), 0));
    } else {
        // Without a queue for compute the one that decodes has to copy itself.
        out[0].0.queueFlags = VK_QUEUE_TRANSFER_BIT;
    }
    out
}

unsafe extern "system" fn vkGetPhysicalDeviceQueueFamilyProperties(card: VkPhysicalDevice, count: *mut u32, out: *mut VkQueueFamilyProperties) {
    let all: Vec<_> = families(&at(card).world.setup).into_iter().map(|f| f.0).collect();
    unsafe { list(&all, count, out) };
}

unsafe extern "system" fn vkGetPhysicalDeviceQueueFamilyProperties2(card: VkPhysicalDevice, count: *mut u32, out: *mut VkQueueFamilyProperties2) {
    let setup = &at(card).world.setup;
    let all = families(setup);
    unsafe {
        if out.is_null() {
            *count = all.len() as u32;
            return;
        }
        *count = (*count).min(all.len() as u32);
        for (i, (properties, codecs)) in all.into_iter().enumerate().take(*count as usize) {
            let out = &mut *out.add(i);
            out.queueFamilyProperties = properties;
            if let Some(video) = chain::<VkQueueFamilyVideoPropertiesKHR>(out.pNext) {
                video.videoCodecOperations = codecs;
            }
            if let Some(status) = chain::<VkQueueFamilyQueryResultStatusPropertiesKHR>(out.pNext) {
                status.queryResultStatusSupport = u32::from(codecs != 0 && setup.status);
            }
        }
    }
}

/// The memory on the GPU, the one both see, and the one the processor must ask for again.
const LOCAL: u32 = 0;
const BOTH: u32 = 1;
const CACHED: u32 = 2;

unsafe extern "system" fn vkGetPhysicalDeviceMemoryProperties(card: VkPhysicalDevice, out: *mut VkPhysicalDeviceMemoryProperties) {
    let mut p = VkPhysicalDeviceMemoryProperties { memoryTypeCount: 3, memoryHeapCount: 1, ..Default::default() };
    p.memoryHeaps[0] = VkMemoryHeap { size: 1 << 32, flags: VK_MEMORY_HEAP_DEVICE_LOCAL_BIT };
    let visible = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT;
    p.memoryTypes[LOCAL as usize].propertyFlags = VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT;
    p.memoryTypes[BOTH as usize].propertyFlags = visible | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
    p.memoryTypes[CACHED as usize].propertyFlags = visible | VK_MEMORY_PROPERTY_HOST_CACHED_BIT | if at(card).world.setup.coherent { VK_MEMORY_PROPERTY_HOST_COHERENT_BIT } else { 0 };
    unsafe { *out = p };
}

unsafe extern "system" fn vkGetPhysicalDeviceMemoryProperties2(card: VkPhysicalDevice, out: *mut VkPhysicalDeviceMemoryProperties2) {
    unsafe { vkGetPhysicalDeviceMemoryProperties(card, &mut (*out).memoryProperties) };
}

unsafe extern "system" fn vkGetPhysicalDeviceFormatProperties(_: VkPhysicalDevice, format: VkFormat, out: *mut VkFormatProperties) {
    let mut p = VkFormatProperties::default();
    if format == EIGHT || format == TEN {
        p.optimalTilingFeatures = VK_FORMAT_FEATURE_TRANSFER_SRC_BIT | VK_FORMAT_FEATURE_VIDEO_DECODE_OUTPUT_BIT_KHR | VK_FORMAT_FEATURE_VIDEO_DECODE_DPB_BIT_KHR;
    }
    if pixel(format).is_some() {
        p.optimalTilingFeatures = VK_FORMAT_FEATURE_TRANSFER_SRC_BIT | VK_FORMAT_FEATURE_TRANSFER_DST_BIT | VK_FORMAT_FEATURE_SAMPLED_IMAGE_BIT;
    }
    unsafe { *out = p };
}

unsafe extern "system" fn vkGetPhysicalDeviceFormatProperties2(card: VkPhysicalDevice, format: VkFormat, out: *mut VkFormatProperties2) {
    unsafe {
        vkGetPhysicalDeviceFormatProperties(card, format, &mut (*out).formatProperties);
        if let Some(three) = chain::<VkFormatProperties3>((*out).pNext) {
            three.optimalTilingFeatures = (*out).formatProperties.optimalTilingFeatures.into();
        }
    }
}

unsafe extern "system" fn vkGetPhysicalDeviceImageFormatProperties2(card: VkPhysicalDevice, info: *const VkPhysicalDeviceImageFormatInfo2, out: *mut VkImageFormatProperties2) -> VkResult {
    let format = unsafe { (*info).format };
    let setup = &at(card).world.setup;
    let outside = chain::<VkPhysicalDeviceExternalImageFormatInfo>(unsafe { (*info).pNext });
    if format != EIGHT && format != TEN && pixel(format).is_none() || outside.is_some_and(|o| !setup.share.0 || o.handleType != VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT) {
        return VK_ERROR_FORMAT_NOT_SUPPORTED;
    }
    if let Some(answer) = chain::<VkExternalImageFormatProperties>(unsafe { (*out).pNext }) {
        let kind = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT;
        answer.externalMemoryProperties = VkExternalMemoryProperties {
            externalMemoryFeatures: VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT | VK_EXTERNAL_MEMORY_FEATURE_IMPORTABLE_BIT,
            exportFromImportedHandleTypes: kind,
            compatibleHandleTypes: kind,
        };
    }
    let max = at(card).world.setup.max;
    let p = VkImageFormatProperties { maxExtent: VkExtent3D { width: max, height: max, depth: 1 }, maxMipLevels: 1, maxArrayLayers: 32, sampleCounts: VK_SAMPLE_COUNT_1_BIT, maxResourceSize: 1 << 30 };
    unsafe { (*out).imageFormatProperties = p };
    VK_SUCCESS
}

unsafe extern "system" fn vkGetPhysicalDeviceExternalSemaphoreProperties(card: VkPhysicalDevice, info: *const VkPhysicalDeviceExternalSemaphoreInfo, out: *mut VkExternalSemaphoreProperties) {
    let kind = VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_OPAQUE_FD_BIT;
    let timeline = chain::<VkSemaphoreTypeCreateInfo>(unsafe { (*info).pNext }).is_some_and(|t| t.semaphoreType == VK_SEMAPHORE_TYPE_TIMELINE);
    if at(card).world.setup.share.1 && unsafe { (*info).handleType } == kind && !timeline {
        unsafe {
            (*out).externalSemaphoreFeatures = VK_EXTERNAL_SEMAPHORE_FEATURE_EXPORTABLE_BIT | VK_EXTERNAL_SEMAPHORE_FEATURE_IMPORTABLE_BIT;
            ((*out).compatibleHandleTypes, (*out).exportFromImportedHandleTypes) = (kind, kind);
        }
    }
}

fn extensions(setup: &Setup) -> Vec<VkExtensionProperties> {
    let mut all = vec![VK_KHR_VIDEO_QUEUE_EXTENSION_NAME, VK_KHR_VIDEO_DECODE_QUEUE_EXTENSION_NAME];
    all.extend((setup.codecs & H264 != 0).then_some(VK_KHR_VIDEO_DECODE_H264_EXTENSION_NAME));
    all.extend(setup.share.0.then_some(VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME));
    all.extend(setup.share.1.then_some(VK_KHR_EXTERNAL_SEMAPHORE_FD_EXTENSION_NAME));
    all.extend((setup.codecs & VP9 != 0).then_some(VK_KHR_VIDEO_DECODE_VP9_EXTENSION_NAME));
    all.extend((setup.codecs & AV1 != 0).then_some(VK_KHR_VIDEO_DECODE_AV1_EXTENSION_NAME));
    all.extend((setup.codecs & HEVC != 0).then_some(VK_KHR_VIDEO_DECODE_H265_EXTENSION_NAME));
    all.iter().map(|n| VkExtensionProperties { extensionName: name(n.to_str().unwrap()), specVersion: 8 }).collect()
}

unsafe extern "system" fn vkEnumerateDeviceExtensionProperties(card: VkPhysicalDevice, _: *const c_char, count: *mut u32, out: *mut VkExtensionProperties) -> VkResult {
    unsafe { list(&extensions(&at(card).world.setup), count, out) }
}

const EIGHT: VkFormat = VK_FORMAT_G8_B8R8_2PLANE_420_UNORM;
const TEN: VkFormat = VK_FORMAT_G10X6_B10X6R10X6_2PLANE_420_UNORM_3PACK16;

/// Bytes in a pixel, for the pictures that can be exported.
fn pixel(format: VkFormat) -> Option<usize> {
    match format {
        VK_FORMAT_R8_UNORM => Some(1),
        VK_FORMAT_R8G8_UNORM | VK_FORMAT_R16_UNORM => Some(2),
        VK_FORMAT_R16G16_UNORM => Some(4),
        _ => None,
    }
}

/// The format for a profile, if the GPU can handle it.
fn profile(setup: &Setup, p: &VkVideoProfileInfoKHR) -> Result<VkFormat, VkResult> {
    if p.videoCodecOperation & setup.codecs == 0 || p.videoCodecOperation.count_ones() != 1 {
        return Err(VK_ERROR_VIDEO_PROFILE_OPERATION_NOT_SUPPORTED_KHR);
    }
    let deep = p.lumaBitDepth == VK_VIDEO_COMPONENT_BIT_DEPTH_10_BIT_KHR;
    if p.chromaSubsampling != VK_VIDEO_CHROMA_SUBSAMPLING_420_BIT_KHR || p.lumaBitDepth != p.chromaBitDepth || !deep && p.lumaBitDepth != VK_VIDEO_COMPONENT_BIT_DEPTH_8_BIT_KHR || deep && !setup.deep {
        return Err(VK_ERROR_VIDEO_PROFILE_FORMAT_NOT_SUPPORTED_KHR);
    }
    let fits = if p.videoCodecOperation == H264 {
        chain::<VkVideoDecodeH264ProfileInfoKHR>(p.pNext).is_some_and(|c| {
            [66, 77, 100].contains(&c.stdProfileIdc) && !deep && (setup.interlaced || c.pictureLayout == VK_VIDEO_DECODE_H264_PICTURE_LAYOUT_PROGRESSIVE_KHR as u32)
        })
    } else if p.videoCodecOperation == VP9 {
        chain::<VkVideoDecodeVP9ProfileInfoKHR>(p.pNext).is_some_and(|c| c.stdProfile == if deep { 2 } else { 0 })
    } else if p.videoCodecOperation == AV1 {
        chain::<VkVideoDecodeAV1ProfileInfoKHR>(p.pNext).is_some_and(|c| c.stdProfile == 0)
    } else {
        chain::<VkVideoDecodeH265ProfileInfoKHR>(p.pNext).is_some_and(|c| c.stdProfileIdc == if deep { 2 } else { 1 })
    };
    if fits { Ok(if deep { TEN } else { EIGHT }) } else { Err(VK_ERROR_VIDEO_PROFILE_CODEC_NOT_SUPPORTED_KHR) }
}

unsafe extern "system" fn vkGetPhysicalDeviceVideoCapabilitiesKHR(card: VkPhysicalDevice, info: *const VkVideoProfileInfoKHR, out: *mut VkVideoCapabilitiesKHR) -> VkResult {
    let setup = &at(card).world.setup;
    let (info, out) = unsafe { (&*info, &mut *out) };
    if let Err(e) = profile(setup, info) {
        return e;
    }
    let codec = info.videoCodecOperation;
    out.flags = if setup.separate { VK_VIDEO_CAPABILITY_SEPARATE_REFERENCE_IMAGES_BIT_KHR } else { 0 };
    (out.minBitstreamBufferOffsetAlignment, out.minBitstreamBufferSizeAlignment) = (setup.size_alignment, setup.size_alignment);
    out.pictureAccessGranularity = VkExtent2D { width: setup.granularity, height: setup.granularity };
    out.minCodedExtent = VkExtent2D { width: 16, height: 16 };
    out.maxCodedExtent = VkExtent2D { width: setup.max, height: setup.max };
    (out.maxDpbSlots, out.maxActiveReferencePictures) = (setup.slots, 32);
    let text = match codec {
        H264 => VK_STD_VULKAN_VIDEO_CODEC_H264_DECODE_EXTENSION_NAME,
        VP9 => VK_STD_VULKAN_VIDEO_CODEC_VP9_DECODE_EXTENSION_NAME,
        AV1 => VK_STD_VULKAN_VIDEO_CODEC_AV1_DECODE_EXTENSION_NAME,
        _ => VK_STD_VULKAN_VIDEO_CODEC_H265_DECODE_EXTENSION_NAME,
    };
    out.stdHeaderVersion = VkExtensionProperties { extensionName: name(text.to_str().unwrap()), specVersion: 1 << 22 };
    let Some(decode) = chain::<VkVideoDecodeCapabilitiesKHR>(out.pNext) else { return VK_ERROR_INITIALIZATION_FAILED };
    decode.flags = if setup.coincide { VK_VIDEO_DECODE_CAPABILITY_DPB_AND_OUTPUT_COINCIDE_BIT_KHR } else { VK_VIDEO_DECODE_CAPABILITY_DPB_AND_OUTPUT_DISTINCT_BIT_KHR };
    if codec == H264 {
        let Some(h264) = chain::<VkVideoDecodeH264CapabilitiesKHR>(out.pNext) else { return VK_ERROR_INITIALIZATION_FAILED };
        h264.maxLevelIdc = STD_VIDEO_H264_LEVEL_IDC_6_2;
    } else if codec == VP9 {
        let Some(vp9) = chain::<VkVideoDecodeVP9CapabilitiesKHR>(out.pNext) else { return VK_ERROR_INITIALIZATION_FAILED };
        vp9.maxLevel = STD_VIDEO_VP9_LEVEL_6_2;
        // More are never needed, and this is what real GPUs say.
        out.maxActiveReferencePictures = 3;
    } else if codec == AV1 {
        let Some(av1) = chain::<VkVideoDecodeAV1CapabilitiesKHR>(out.pNext) else { return VK_ERROR_INITIALIZATION_FAILED };
        av1.maxLevel = STD_VIDEO_AV1_LEVEL_6_3;
        out.maxActiveReferencePictures = 7;
    } else {
        let Some(hevc) = chain::<VkVideoDecodeH265CapabilitiesKHR>(out.pNext) else { return VK_ERROR_INITIALIZATION_FAILED };
        hevc.maxLevelIdc = STD_VIDEO_H265_LEVEL_IDC_6_2;
    }
    VK_SUCCESS
}

/// May pictures be used like this?
fn usable(setup: &Setup, usage: u32) -> bool {
    let (dpb, dst, copy) = (VK_IMAGE_USAGE_VIDEO_DECODE_DPB_BIT_KHR, VK_IMAGE_USAGE_VIDEO_DECODE_DST_BIT_KHR, VK_IMAGE_USAGE_TRANSFER_SRC_BIT);
    let video = usage & (dpb | dst);
    usage & !(dpb | dst | copy) == 0 && if setup.coincide { video != 0 } else { video == dpb || video == dst }
}

unsafe extern "system" fn vkGetPhysicalDeviceVideoFormatPropertiesKHR(
    card: VkPhysicalDevice,
    info: *const VkPhysicalDeviceVideoFormatInfoKHR,
    count: *mut u32,
    out: *mut VkVideoFormatPropertiesKHR,
) -> VkResult {
    let (setup, info) = (&at(card).world.setup, unsafe { &*info });
    let Some(profiles) = chain::<VkVideoProfileListInfoKHR>(info.pNext) else { return VK_ERROR_INITIALIZATION_FAILED };
    let format = match profile(setup, &slice(profiles.pProfiles, profiles.profileCount)[0]) {
        Ok(format) => format,
        Err(e) => return e,
    };
    if !usable(setup, info.imageUsage) {
        return VK_ERROR_IMAGE_USAGE_NOT_SUPPORTED_KHR;
    }
    unsafe {
        if out.is_null() {
            *count = 1;
        } else if *count > 0 {
            *count = 1;
            let next = (*out).pNext;
            *out = VkVideoFormatPropertiesKHR {
                pNext: next,
                format,
                imageCreateFlags: 0,
                imageType: VK_IMAGE_TYPE_2D,
                imageTiling: VK_IMAGE_TILING_OPTIMAL,
                imageUsageFlags: VK_IMAGE_USAGE_TRANSFER_SRC_BIT
                    | if setup.coincide { VK_IMAGE_USAGE_VIDEO_DECODE_DPB_BIT_KHR | VK_IMAGE_USAGE_VIDEO_DECODE_DST_BIT_KHR } else { info.imageUsage },
                ..Default::default()
            };
        }
    }
    VK_SUCCESS
}

// ---- The device ----

unsafe extern "system" fn vkCreateDevice(card: VkPhysicalDevice, info: *const VkDeviceCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkDevice) -> VkResult {
    let world = at(card).world.clone();
    let info = unsafe { &*info };
    let there = extensions(&world.setup);
    let vp9 = chain::<VkPhysicalDeviceVideoDecodeVP9FeaturesKHR>(info.pNext).is_some_and(|f| f.videoDecodeVP9 != 0);
    if vp9 != (world.setup.codecs & VP9 != 0) {
        world.complain("VP9 är inte påslaget");
    }
    for &wanted in slice(info.ppEnabledExtensionNames, info.enabledExtensionCount) {
        let wanted = unsafe { CStr::from_ptr(wanted) };
        if !there.iter().any(|e| unsafe { CStr::from_ptr(e.extensionName.as_ptr()) } == wanted) {
            return VK_ERROR_EXTENSION_NOT_PRESENT;
        }
    }
    if world.fails(&mut lock(&world.state), Fail::Create) {
        return VK_ERROR_INITIALIZATION_FAILED;
    }
    let key = KEYS.fetch_add(1, Ordering::Relaxed) << 4;
    let mut queues = Vec::new();
    for queue in slice(info.pQueueCreateInfos, info.queueCreateInfoCount) {
        if queues.iter().any(|(f, _)| *f == queue.queueFamilyIndex) {
            world.complain("samma kö två gånger");
        }
        let (tasks, queued) = channel();
        let inner = world.clone();
        let thread = std::thread::spawn(move || serve(&inner, queued));
        let kind = Kind::Queue { family: queue.queueFamilyIndex, tasks: Mutex::new(Some(tasks)), thread: Mutex::new(Some(thread)) };
        queues.push((queue.queueFamilyIndex, handle(key, &world, kind)));
    }
    unsafe { *out = handle(key, &world, Kind::Device { queues: Mutex::new(queues), instance: card }) };
    VK_SUCCESS
}

unsafe extern "system" fn vkDestroyDevice(device: VkDevice, _: *const VkAllocationCallbacks) {
    let Kind::Device { queues, instance } = &at(device).kind else { unreachable!() };
    at(*instance);
    let world = at(device).world.clone();
    for (_, queue) in lock(queues).drain(..) {
        let Kind::Queue { tasks, thread, .. } = &at(queue).kind else { unreachable!() };
        drop(lock(tasks).take());
        if let Some(thread) = lock(thread).take() {
            let _ = thread.join();
        }
        drop_handle(queue);
    }
    let mut state = lock(&world.state);
    if state.hung {
        world.complain("enheten rivs fast den inte är klar");
    }
    for object in std::mem::take(&mut state.objects).into_values() {
        world.complain(format!("{} finns kvar", kind(&object.what)));
    }
    drop(state);
    drop_handle(device);
}

fn kind(what: &What) -> &'static str {
    match what {
        What::Memory { .. } => "minne",
        What::Buffer { .. } => "en buffert",
        What::Image { .. } => "a picture",
        What::View { .. } => "en vy",
        What::Semaphore(_) | What::Switch(_) => "en semafor",
        What::Sheet(_) => "en bild att lämna ut",
        What::Queries(_) => "frågor",
        What::Pool { .. } => "kommandobuffertar",
        What::Session(_) => "en session",
        What::Parameters { .. } => "parametrar",
    }
}

unsafe extern "system" fn vkGetDeviceQueue(device: VkDevice, family: u32, index: u32, out: *mut VkQueue) {
    let Kind::Device { queues, .. } = &at(device).kind else { unreachable!() };
    let found = lock(queues).iter().find(|(f, _)| *f == family && index == 0).map(|q| q.1);
    unsafe { *out = found.expect("kön finns inte") };
}

unsafe extern "system" fn vkDeviceWaitIdle(device: VkDevice) -> VkResult {
    let world = &at(device).world;
    let mut state = lock(&world.state);
    while !state.lost && !state.hung && state.objects.values().any(|o| o.busy > 0) {
        state = world.moved.wait_timeout(state, Duration::from_millis(100)).unwrap_or_else(|e| e.into_inner()).0;
    }
    if state.lost { VK_ERROR_DEVICE_LOST } else { VK_SUCCESS }
}

unsafe extern "system" fn vkAllocateMemory(device: VkDevice, info: *const VkMemoryAllocateInfo, _: *const VkAllocationCallbacks, out: *mut VkDeviceMemory) -> VkResult {
    let world = &at(device).world;
    let info = unsafe { &*info };
    let size = info.allocationSize as usize;
    let visible = info.memoryTypeIndex != LOCAL;
    let coherent = info.memoryTypeIndex == BOTH || world.setup.coherent;
    // The pictures are not in the memory, so what is on the GPU needs nothing.
    let space = |real: bool| if real { Box::into_raw(vec![0xaau8; size].into_boxed_slice()).cast::<u8>() } else { null_mut() };
    let outside = chain::<VkExportMemoryAllocateInfo>(info.pNext).is_some();
    let data = space(visible || outside);
    let memory = Memory { data, view: if coherent || outside { data } else { space(visible) }, size };
    let result = world.create(What2(What::Memory { data: memory, coherent, mapped: false, visible }), out);
    if result != VK_SUCCESS {
        free(memory);
    }
    result
}

fn free(memory: Memory) {
    for data in [memory.data, if memory.view == memory.data { null_mut() } else { memory.view }] {
        if !data.is_null() {
            // SAFETY: created in `vkAllocateMemory` with that size.
            drop(unsafe { Box::from_raw(std::ptr::slice_from_raw_parts_mut(data, memory.size)) });
        }
    }
}

unsafe extern "system" fn vkFreeMemory(device: VkDevice, memory: VkDeviceMemory, _: *const VkAllocationCallbacks) {
    let world = &at(device).world;
    let used = |what: &What| match what {
        What::Buffer { memory: Some(m), .. } => Some(m.data),
        _ => None,
    };
    if let Some(What::Memory { data, .. }) = world.destroy(memory, "minne", |w| matches!(w, What::Memory { .. })) {
        // OpenGL can still have it, so it is left there.
        if super::ogl::handed(data.data) {
            return;
        }
        if !data.data.is_null() && lock(&world.state).objects.values().any(|o| o.busy > 0 && used(&o.what) == Some(data.data)) {
            world.complain("minnet rivs medan kortet använder det");
        }
        free(data);
    }
}

unsafe extern "system" fn vkMapMemory(device: VkDevice, memory: VkDeviceMemory, offset: u64, _: u64, _: u32, out: *mut *mut c_void) -> VkResult {
    let world = &at(device).world;
    let mut state = lock(&world.state);
    match state.what(memory) {
        Ok(What::Memory { data, mapped, visible: true, .. }) if !*mapped && offset == 0 => {
            *mapped = true;
            unsafe { *out = data.view.cast() };
            VK_SUCCESS
        }
        _ => {
            world.complain("minnet går inte att öppna");
            VK_ERROR_MEMORY_MAP_FAILED
        }
    }
}

unsafe extern "system" fn vkInvalidateMappedMemoryRanges(device: VkDevice, count: u32, ranges: *const VkMappedMemoryRange) -> VkResult {
    let world = &at(device).world;
    let mut state = lock(&world.state);
    for range in slice(ranges, count) {
        match state.what(range.memory) {
            Ok(What::Memory { data, coherent, mapped: true, .. }) if range.offset == 0 && range.size == VK_WHOLE_SIZE => {
                if !*coherent {
                    // SAFETY: both are the same size, and the GPU is done with the memory.
                    unsafe { std::ptr::copy_nonoverlapping(data.data, data.view, data.size) };
                }
            }
            _ => world.complain("fel i vkInvalidateMappedMemoryRanges"),
        }
    }
    VK_SUCCESS
}

unsafe extern "system" fn vkCreateBuffer(device: VkDevice, info: *const VkBufferCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkBuffer) -> VkResult {
    let (world, info) = (&at(device).world, unsafe { &*info });
    if info.usage & VK_BUFFER_USAGE_VIDEO_DECODE_SRC_BIT_KHR != 0 {
        let fits = chain::<VkVideoProfileListInfoKHR>(info.pNext).is_some_and(|l| slice(l.pProfiles, l.profileCount).iter().all(|p| profile(&world.setup, p).is_ok()));
        if !fits || !info.size.is_multiple_of(world.setup.size_alignment) {
            world.complain("bufferten för strömmen saknar profil eller är ojämn");
        }
    }
    world.create(What2(What::Buffer { size: info.size, usage: info.usage, memory: None, unread: false }), out)
}

unsafe extern "system" fn vkDestroyBuffer(device: VkDevice, buffer: VkBuffer, _: *const VkAllocationCallbacks) {
    at(device).world.destroy(buffer, "en buffert", |w| matches!(w, What::Buffer { .. }));
}

unsafe extern "system" fn vkGetBufferMemoryRequirements(device: VkDevice, buffer: VkBuffer, out: *mut VkMemoryRequirements) {
    let mut state = lock(&at(device).world.state);
    let Ok(What::Buffer { size, .. }) = state.what(buffer) else { return };
    unsafe { *out = VkMemoryRequirements { size: size.next_multiple_of(64), alignment: 64, memoryTypeBits: 1 << BOTH | 1 << CACHED } };
}

unsafe extern "system" fn vkBindBufferMemory(device: VkDevice, buffer: VkBuffer, memory: VkDeviceMemory, offset: u64) -> VkResult {
    let world = &at(device).world;
    let mut state = lock(&world.state);
    let Ok(&mut What::Memory { data, .. }) = state.what(memory) else {
        world.complain("minnet finns inte");
        return VK_ERROR_OUT_OF_DEVICE_MEMORY;
    };
    match state.what(buffer) {
        Ok(What::Buffer { memory: place @ None, size, .. }) if offset == 0 && *size <= data.size as u64 => *place = Some(data),
        _ => world.complain("bufferten får fel minne"),
    }
    VK_SUCCESS
}

unsafe extern "system" fn vkCreateImage(device: VkDevice, info: *const VkImageCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkImage) -> VkResult {
    let (world, info) = (&at(device).world, unsafe { &*info });
    let setup = &world.setup;
    if chain::<VkExternalMemoryImageCreateInfo>(info.pNext).is_some() {
        let Some(pixel) = pixel(info.format).filter(|_| setup.share.0 && info.arrayLayers == 1) else {
            world.complain("bilden går inte att lämna ut");
            return VK_ERROR_FORMAT_NOT_SUPPORTED;
        };
        let sheet = Sheet { extent: info.extent, pixel, memory: None, layout: info.initialLayout, written: Stamp::default(), outside: false, filled: false };
        return world.create(What2(What::Sheet(sheet)), out);
    }
    let profiles = chain::<VkVideoProfileListInfoKHR>(info.pNext).map_or(&[][..], |l| slice(l.pProfiles, l.profileCount));
    let even = info.extent.width.is_multiple_of(setup.granularity) && info.extent.height.is_multiple_of(setup.granularity);
    if profiles.is_empty() || profiles.iter().any(|p| profile(setup, p) != Ok(info.format)) || !usable(setup, info.usage) || !even || info.extent.width > setup.max {
        world.complain(format!("bilden går inte: format {}, användning {:#x}, {}x{}", info.format, info.usage, info.extent.width, info.extent.height));
    }
    let what = What::Image {
        extent: info.extent,
        usage: info.usage,
        shared: info.sharingMode == VK_SHARING_MODE_CONCURRENT,
        memory: false,
        layers: vec![Layer { layout: info.initialLayout, ..Default::default() }; info.arrayLayers as usize],
    };
    world.create(What2(what), out)
}

unsafe extern "system" fn vkDestroyImage(device: VkDevice, image: VkImage, _: *const VkAllocationCallbacks) {
    at(device).world.destroy(image, "a picture", |w| matches!(w, What::Image { .. } | What::Sheet(_)));
}

unsafe extern "system" fn vkGetImageMemoryRequirements(device: VkDevice, image: VkImage, out: *mut VkMemoryRequirements) {
    let mut state = lock(&at(device).world.state);
    if let Ok(sheet) = state.sheet(image) {
        let size = sheet.extent.width as usize * sheet.extent.height as usize * sheet.pixel;
        unsafe { *out = VkMemoryRequirements { size: size.next_multiple_of(64) as u64, alignment: 64, memoryTypeBits: 1 << LOCAL } };
        return;
    }
    let Ok(What::Image { extent, layers, .. }) = state.what(image) else { return };
    let size = u64::from(extent.width) * u64::from(extent.height) * 3 * layers.len() as u64;
    unsafe { *out = VkMemoryRequirements { size, alignment: 1, memoryTypeBits: 1 << LOCAL } };
}

unsafe extern "system" fn vkBindImageMemory(device: VkDevice, image: VkImage, memory: VkDeviceMemory, _: u64) -> VkResult {
    let world = &at(device).world;
    let mut state = lock(&world.state);
    let given = match state.what(memory) {
        Ok(What::Memory { data, .. }) => Some(*data),
        _ => None,
    };
    match state.what(image) {
        Ok(What::Sheet(sheet)) if sheet.memory.is_none() && given.is_some_and(|m| !m.data.is_null()) => sheet.memory = given,
        Ok(What::Image { memory: bound @ false, .. }) => *bound = true,
        _ => world.complain("bilden har redan minne"),
    }
    VK_SUCCESS
}

unsafe extern "system" fn vkCreateImageView(device: VkDevice, info: *const VkImageViewCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkImageView) -> VkResult {
    let (world, info) = (&at(device).world, unsafe { &*info });
    let range = &info.subresourceRange;
    if !matches!(lock(&world.state).what(info.image), Ok(What::Image { memory: true, layers, .. }) if layers.len() > range.baseArrayLayer as usize && range.layerCount == 1) {
        world.complain("vyn är på en bild som inte går att använda");
    }
    world.create(What2(What::View { image: info.image, layer: range.baseArrayLayer as usize }), out)
}

unsafe extern "system" fn vkDestroyImageView(device: VkDevice, view: VkImageView, _: *const VkAllocationCallbacks) {
    at(device).world.destroy(view, "en vy", |w| matches!(w, What::View { .. }));
}

unsafe extern "system" fn vkCreateSemaphore(device: VkDevice, info: *const VkSemaphoreCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkSemaphore) -> VkResult {
    let next = unsafe { (*info).pNext };
    if chain::<VkExportSemaphoreCreateInfo>(next).is_some() {
        return at(device).world.create(What2(What::Switch(false)), out);
    }
    let kind = chain::<VkSemaphoreTypeCreateInfo>(next);
    let start = kind.filter(|k| k.semaphoreType == VK_SEMAPHORE_TYPE_TIMELINE).expect("bara tidslinjer").initialValue;
    at(device).world.create(What2(What::Semaphore(start)), out)
}

unsafe extern "system" fn vkDestroySemaphore(device: VkDevice, semaphore: VkSemaphore, _: *const VkAllocationCallbacks) {
    at(device).world.destroy(semaphore, "en semafor", |w| matches!(w, What::Semaphore(_) | What::Switch(_)));
}

unsafe extern "system" fn vkGetMemoryFdKHR(device: VkDevice, info: *const VkMemoryGetFdInfoKHR, out: *mut i32) -> VkResult {
    let world = &at(device).world;
    if world.fails(&mut lock(&world.state), Fail::Export) {
        return VK_ERROR_TOO_MANY_OBJECTS;
    }
    match lock(&world.state).what(unsafe { (*info).memory }) {
        Ok(What::Memory { data, .. }) if !data.data.is_null() => {
            unsafe { *out = super::ogl::file(super::ogl::File::Memory(data.data as usize, data.size)) };
            VK_SUCCESS
        }
        _ => VK_ERROR_TOO_MANY_OBJECTS,
    }
}

unsafe extern "system" fn vkGetSemaphoreFdKHR(device: VkDevice, info: *const VkSemaphoreGetFdInfoKHR, out: *mut i32) -> VkResult {
    unsafe { *out = super::ogl::file(super::ogl::File::Semaphore(at(device).world.clone(), (*info).semaphore)) };
    VK_SUCCESS
}

impl World {
    /// OpenGL waits for a semaphore. The copy must already be done.
    pub fn waited(&self, semaphore: u64) {
        match lock(&self.state).what(semaphore) {
            Ok(What::Switch(on)) if *on => *on = false,
            _ => self.complain("OpenGL väntar på något som aldrig händer"),
        }
    }
}

unsafe extern "system" fn vkWaitSemaphores(device: VkDevice, info: *const VkSemaphoreWaitInfo, timeout: u64) -> VkResult {
    let (world, info) = (&at(device).world, unsafe { &*info });
    let end = Instant::now() + Duration::from_nanos(timeout.min(1 << 40));
    let mut state = lock(&world.state);
    loop {
        if state.lost {
            return VK_ERROR_DEVICE_LOST;
        }
        let mut pairs = slice(info.pSemaphores, info.semaphoreCount).iter().zip(slice(info.pValues, info.semaphoreCount));
        if pairs.all(|(&semaphore, &value)| state.value(semaphore).is_ok_and(|v| *v >= value)) {
            return VK_SUCCESS;
        }
        let Some(left) = end.checked_duration_since(Instant::now()) else { return VK_TIMEOUT };
        state = world.moved.wait_timeout(state, left).unwrap_or_else(|e| e.into_inner()).0;
    }
}

unsafe extern "system" fn vkCreateQueryPool(device: VkDevice, info: *const VkQueryPoolCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkQueryPool) -> VkResult {
    let (world, info) = (&at(device).world, unsafe { &*info });
    if info.queryType != VK_QUERY_TYPE_RESULT_STATUS_ONLY_KHR || !world.setup.status || chain::<VkVideoProfileInfoKHR>(info.pNext).is_none() {
        world.complain("frågor som kortet inte svarar på");
    }
    world.create(What2(What::Queries(vec![Query::Unknown; info.queryCount as usize])), out)
}

unsafe extern "system" fn vkDestroyQueryPool(device: VkDevice, pool: VkQueryPool, _: *const VkAllocationCallbacks) {
    at(device).world.destroy(pool, "frågor", |w| matches!(w, What::Queries(_)));
}

unsafe extern "system" fn vkGetQueryPoolResults(device: VkDevice, pool: VkQueryPool, first: u32, count: u32, size: usize, out: *mut c_void, _: u64, flags: u32) -> VkResult {
    let world = &at(device).world;
    let mut state = lock(&world.state);
    if (count, size, flags) != (1, 4, VK_QUERY_RESULT_WITH_STATUS_BIT_KHR) {
        world.complain("frågan ställs på ett annat sätt");
    }
    match state.query(pool, first as usize) {
        Ok(Query::Done(status)) => {
            unsafe { *out.cast() = *status };
            VK_SUCCESS
        }
        other => {
            world.complain(format!("svaret hämtas för tidigt: {other:?}"));
            VK_NOT_READY
        }
    }
}

// ---- Commands ----

unsafe extern "system" fn vkCreateCommandPool(device: VkDevice, info: *const VkCommandPoolCreateInfo, _: *const VkAllocationCallbacks, out: *mut VkCommandPool) -> VkResult {
    at(device).world.create(What2(What::Pool { family: unsafe { (*info).queueFamilyIndex }, buffers: Vec::new() }), out)
}

unsafe extern "system" fn vkDestroyCommandPool(device: VkDevice, pool: VkCommandPool, _: *const VkAllocationCallbacks) {
    let world = &at(device).world;
    if let Some(What::Pool { buffers, .. }) = world.destroy(pool, "kommandobuffertar", |w| matches!(w, What::Pool { .. })) {
        for buffer in buffers {
            let Kind::Commands { tape, .. } = &at(buffer).kind else { unreachable!() };
            let pending = lock(tape).phase == Phase::Pending;
            if pending {
                if !lock(&world.state).lost {
                    world.complain("kommandona rivs medan kortet använder dem");
                }
                continue;
            }
            drop_handle(buffer);
        }
    }
}

unsafe extern "system" fn vkAllocateCommandBuffers(device: VkDevice, info: *const VkCommandBufferAllocateInfo, out: *mut VkCommandBuffer) -> VkResult {
    let (at, info) = (at(device), unsafe { &*info });
    let mut state = lock(&at.world.state);
    let Ok(What::Pool { family, buffers }) = state.what(info.commandPool) else { return VK_ERROR_OUT_OF_HOST_MEMORY };
    for i in 0..info.commandBufferCount as usize {
        let new = handle(at.key, &at.world, Kind::Commands { pool: info.commandPool, family: *family, tape: Mutex::default() });
        buffers.push(new);
        unsafe { *out.add(i) = new };
    }
    VK_SUCCESS
}

unsafe extern "system" fn vkBeginCommandBuffer(commands: VkCommandBuffer, _: *const VkCommandBufferBeginInfo) -> VkResult {
    let Kind::Commands { tape, .. } = &at(commands).kind else { unreachable!() };
    let mut tape = lock(tape);
    if matches!(tape.phase, Phase::Pending | Phase::Recording) && !lock(&at(commands).world.state).lost {
        at(commands).world.complain("kommandona börjar om medan de används");
    }
    *tape = Tape { phase: Phase::Recording, ..Default::default() };
    VK_SUCCESS
}

unsafe extern "system" fn vkEndCommandBuffer(commands: VkCommandBuffer) -> VkResult {
    let Kind::Commands { tape, .. } = &at(commands).kind else { unreachable!() };
    lock(tape).phase = Phase::Ready;
    VK_SUCCESS
}

/// Records a command, or notes what is wrong with it.
fn record(commands: VkCommandBuffer, uses: &[u64], video: bool, make: impl FnOnce(&mut State) -> Res<Command>) {
    let world = &at(commands).world;
    let Kind::Commands { tape, family, .. } = &at(commands).kind else { unreachable!() };
    let mut tape = lock(tape);
    if tape.phase != Phase::Recording || video && *family != DECODE {
        world.complain("ett kommando på fel ställe");
    }
    let mut state = lock(&world.state);
    if let Some(gone) = uses.iter().find(|id| !state.objects.contains_key(id)) {
        return world.complain(format!("kommandot använder {gone}, som inte finns"));
    }
    match make(&mut state) {
        Ok(command) => {
            tape.commands.push(command);
            tape.uses.extend(uses);
        }
        Err(what) => {
            drop(state);
            world.complain(what);
        }
    }
}

unsafe extern "system" fn vkCmdPipelineBarrier2(commands: VkCommandBuffer, info: *const VkDependencyInfo) {
    let info = unsafe { &*info };
    let Kind::Commands { family, .. } = at(commands).kind else { unreachable!() };
    let images = slice(info.pImageMemoryBarriers, info.imageMemoryBarrierCount);
    let uses: Vec<u64> = images.iter().map(|b| b.image).collect();
    let video = VK_PIPELINE_STAGE_2_VIDEO_DECODE_BIT_KHR;
    let mut hands = Vec::new();
    record(commands, &uses, false, |state| {
        let mut changes = Vec::new();
        let stage = |mask: u64| mask & !(VK_PIPELINE_STAGE_2_HOST_BIT | VK_PIPELINE_STAGE_2_COPY_BIT | if family == DECODE { video } else { 0 }) == 0;
        for b in images {
            if let Ok(What::Sheet(_)) = state.what(b.image) {
                let out = match (b.srcQueueFamilyIndex, b.dstQueueFamilyIndex) {
                    (VK_QUEUE_FAMILY_IGNORED, VK_QUEUE_FAMILY_IGNORED) => None,
                    (own, VK_QUEUE_FAMILY_EXTERNAL) if own == family => Some(true),
                    (VK_QUEUE_FAMILY_EXTERNAL, own) if own == family => Some(false),
                    _ => return Err("bilden byter ägare med fel kö".into()),
                };
                hands.push(Command::Hand { sheet: b.image, from: b.oldLayout, to: b.newLayout, out });
                continue;
            }
            let What::Image { shared, .. } = state.what(b.image)? else { return Err("inte en bild".into()) };
            if family != DECODE && !*shared {
                return Err("bilden hör till en annan kö".into());
            }
            if !stage(b.srcStageMask) || !stage(b.dstStageMask) {
                return Err("ett steg som kön inte har".into());
            }
            changes.push(Change { image: b.image, layer: b.subresourceRange.baseArrayLayer as usize, from: b.oldLayout, to: b.newLayout });
        }
        let memory = slice(info.pMemoryBarriers, info.memoryBarrierCount);
        let has = |from: u64, to: u64| memory.iter().any(|b| b.srcAccessMask & from != 0 && b.dstAccessMask & to != 0);
        Ok(Command::Barrier {
            changes,
            decoded: has(VK_ACCESS_2_VIDEO_DECODE_WRITE_BIT_KHR, VK_ACCESS_2_VIDEO_DECODE_READ_BIT_KHR),
            host: has(VK_ACCESS_2_TRANSFER_WRITE_BIT, VK_ACCESS_2_HOST_READ_BIT),
        })
    });
    hands.into_iter().for_each(|hand| record(commands, &[], false, |_| Ok(hand)));
}

unsafe extern "system" fn vkCmdCopyImageToBuffer(commands: VkCommandBuffer, image: VkImage, layout: VkImageLayout, buffer: VkBuffer, count: u32, regions: *const VkBufferImageCopy) {
    record(commands, &[image, buffer], false, |state| {
        if !matches!(state.what(image)?, What::Sheet(_)) && !matches!(state.what(image)?, What::Image { usage, .. } if *usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT != 0) {
            return Err("bilden får inte kopieras".into());
        }
        if !matches!(state.what(buffer)?, What::Buffer { usage, .. } if *usage & VK_BUFFER_USAGE_TRANSFER_DST_BIT != 0) {
            return Err("bufferten får inte ta emot".into());
        }
        Ok(Command::Copy { image, layout, buffer, regions: slice(regions, count).to_vec() })
    });
}

unsafe extern "system" fn vkCmdCopyImage(commands: VkCommandBuffer, image: VkImage, _: VkImageLayout, sheet: VkImage, _: VkImageLayout, count: u32, regions: *const VkImageCopy) {
    for &region in slice(regions, count) {
        record(commands, &[image, sheet], false, |state| {
            state.sheet(sheet)?;
            Ok(Command::Move { image, sheet, region })
        });
    }
}

unsafe extern "system" fn vkCmdResetQueryPool(commands: VkCommandBuffer, pool: VkQueryPool, first: u32, count: u32) {
    assert_eq!(count, 1);
    record(commands, &[pool], false, |_| Ok(Command::Reset(pool, first as usize)));
}

unsafe extern "system" fn vkCmdBeginQuery(commands: VkCommandBuffer, pool: VkQueryPool, query: u32, _: u32) {
    record(commands, &[pool], true, |_| Ok(Command::Ask(pool, query as usize)));
}

unsafe extern "system" fn vkCmdEndQuery(commands: VkCommandBuffer, pool: VkQueryPool, query: u32) {
    record(commands, &[pool], true, |_| Ok(Command::Asked(pool, query as usize)));
}

fn resource(state: &mut State, info: &VkVideoPictureResourceInfoKHR) -> Res<Resource> {
    let What::View { image, layer } = *state.what(info.imageViewBinding)? else { return Err("inte en vy".into()) };
    if (info.codedOffset.x, info.codedOffset.y, info.baseArrayLayer) != (0, 0, 0) {
        return Err("bilden börjar inte i hörnet".into());
    }
    Ok(Resource { image, layer, size: (info.codedExtent.width, info.codedExtent.height) })
}

unsafe extern "system" fn vkCmdBeginVideoCodingKHR(commands: VkCommandBuffer, info: *const VkVideoBeginCodingInfoKHR) {
    let info = unsafe { &*info };
    let slots = slice(info.pReferenceSlots, info.referenceSlotCount);
    let views = slots.iter().map(|s| unsafe { (*s.pPictureResource).imageViewBinding });
    let uses: Vec<u64> = views.chain([info.videoSession]).chain((info.videoSessionParameters != 0).then_some(info.videoSessionParameters)).collect();
    record(commands, &uses, true, |state| {
        let mut bound: Vec<(i32, Resource)> = Vec::new();
        for slot in slots {
            let new = (slot.slotIndex, resource(state, unsafe { &*slot.pPictureResource })?);
            if bound.iter().any(|b| b.1 == new.1 || b.0 == new.0) {
                return Err("samma plats eller bild två gånger".into());
            }
            bound.push(new);
        }
        let separate = at(commands).world.setup.separate;
        if !separate && bound.iter().any(|b| b.1.image != bound[0].1.image) {
            return Err("referenserna ligger i olika bilder".into());
        }
        Ok(Command::Begin { session: info.videoSession, parameters: info.videoSessionParameters, bound })
    });
}

unsafe extern "system" fn vkCmdControlVideoCodingKHR(commands: VkCommandBuffer, info: *const VkVideoCodingControlInfoKHR) {
    assert_eq!(unsafe { (*info).flags }, VK_VIDEO_CODING_CONTROL_RESET_BIT_KHR);
    record(commands, &[], true, |_| Ok(Command::Control));
}

unsafe extern "system" fn vkCmdEndVideoCodingKHR(commands: VkCommandBuffer, _: *const VkVideoEndCodingInfoKHR) {
    record(commands, &[], true, |_| Ok(Command::End));
}

unsafe extern "system" fn vkCmdDecodeVideoKHR(commands: VkCommandBuffer, info: *const VkVideoDecodeInfoKHR) {
    let (setup, info) = (&at(commands).world.setup, unsafe { &*info });
    let refs = slice(info.pReferenceSlots, info.referenceSlotCount);
    let views = refs.iter().map(|s| unsafe { (*s.pPictureResource).imageViewBinding });
    let uses: Vec<u64> = views.chain([info.srcBuffer, info.dstPictureResource.imageViewBinding]).collect();
    record(commands, &uses, true, |state| {
        let h264 = chain::<VkVideoDecodeH264PictureInfoKHR>(info.pNext);
        let hevc = chain::<VkVideoDecodeH265PictureInfoKHR>(info.pNext);
        let vp9 = chain::<VkVideoDecodeVP9PictureInfoKHR>(info.pNext);
        let av1 = chain::<VkVideoDecodeAV1PictureInfoKHR>(info.pNext);
        let (std, offsets) = match (h264, hevc) {
            (None, None) if av1.is_some() => {
                let p = av1.unwrap();
                (Std::Av1(Box::new(Av1Std::new(p)?)), slice(p.pTileOffsets, p.tileCount).to_vec())
            }
            (None, None) if vp9.is_some() => {
                let p = vp9.unwrap();
                (Std::Vp9(Vp9Std::new(p)?), vec![p.uncompressedHeaderOffset, p.compressedHeaderOffset, p.tilesOffset])
            }
            (Some(p), None) => (Std::H264(unsafe { *p.pStdPictureInfo }), slice(p.pSliceOffsets, p.sliceCount).to_vec()),
            (None, Some(p)) => (Std::Hevc(unsafe { *p.pStdPictureInfo }), slice(p.pSliceSegmentOffsets, p.sliceSegmentCount).to_vec()),
            _ => return Err("bilden saknar beskrivning".into()),
        };
        let (is_h264, is_vp9) = (matches!(std, Std::H264(_)), matches!(std, Std::Vp9(_)));
        let is_av1 = matches!(std, Std::Av1(_));
        let mut slot = |s: &VkVideoReferenceSlotInfoKHR| -> Res<(Resource, Reference)> {
            let mut out = Reference { id: 0, slot: s.slotIndex, h264: Default::default(), hevc: Default::default(), av1: Default::default() };
            if is_h264 {
                out.h264 = unsafe { *chain::<VkVideoDecodeH264DpbSlotInfoKHR>(s.pNext).ok_or("referensen saknar beskrivning")?.pStdReferenceInfo };
            } else if is_av1 {
                out.av1 = unsafe { *chain::<VkVideoDecodeAV1DpbSlotInfoKHR>(s.pNext).ok_or("referensen saknar beskrivning")?.pStdReferenceInfo };
            } else if !is_vp9 {
                out.hevc = unsafe { *chain::<VkVideoDecodeH265DpbSlotInfoKHR>(s.pNext).ok_or("referensen saknar beskrivning")?.pStdReferenceInfo };
            }
            Ok((resource(state, unsafe { &*s.pPictureResource })?, out))
        };
        let listed = refs.iter().map(&mut slot).collect::<Res<Vec<_>>>()?;
        let own = slot(unsafe { info.pSetupReferenceSlot.as_ref() }.ok_or("bilden får ingen plats")?)?;
        let target = resource(state, &info.dstPictureResource)?;
        let range = (info.srcBufferOffset, info.srcBufferRange);
        let What::Buffer { size, usage, .. } = state.what(info.srcBuffer)? else { return Err("inte en buffert".into()) };
        let even = range.0.is_multiple_of(setup.size_alignment) && range.1.is_multiple_of(setup.size_alignment);
        if !even || range.0 + range.1 > *size || *usage & VK_BUFFER_USAGE_VIDEO_DECODE_SRC_BIT_KHR == 0 || range.1 == 0 {
            return Err("strömmen ligger fel i bufferten".into());
        }
        if offsets.is_empty() || !offsets.is_sorted_by(|a, b| a < b) || offsets.iter().any(|&o| u64::from(o) >= range.1) {
            return Err("skivorna ligger fel".into());
        }
        Ok(Command::Decode(Box::new(Picture { std, refs: listed, setup: own, target, buffer: info.srcBuffer, range, offsets })))
    });
}

unsafe extern "system" fn vkQueueSubmit2(queue: VkQueue, count: u32, infos: *const VkSubmitInfo2, _: VkFence) -> VkResult {
    let world = &at(queue).world;
    let Kind::Queue { tasks, family, .. } = &at(queue).kind else { unreachable!() };
    let mut state = lock(&world.state);
    if world.fails(&mut state, Fail::Submit) {
        state.lost = true;
        world.moved.notify_all();
    }
    if state.lost {
        return VK_ERROR_DEVICE_LOST;
    }
    for info in slice(infos, count) {
        let stamps = |list: *const VkSemaphoreSubmitInfo, count| slice(list, count).iter().map(|s| Stamp { semaphore: s.semaphore, value: s.value }).collect::<Vec<_>>();
        let waits = stamps(info.pWaitSemaphoreInfos, info.waitSemaphoreInfoCount);
        let signals = stamps(info.pSignalSemaphoreInfos, info.signalSemaphoreInfoCount);
        assert!(info.commandBufferInfoCount == 1 && !signals.is_empty(), "låtsaskortet tar en i taget");
        let commands = unsafe { (*info.pCommandBufferInfos).commandBuffer };
        let Kind::Commands { tape, pool, family: own } = &at(commands).kind else { unreachable!() };
        let mut tape = lock(tape);
        if own != family || tape.phase != Phase::Ready {
            world.complain(format!("kommandona lämnas in när de är {:?}", tape.phase));
        }
        tape.phase = Phase::Pending;
        let mut uses: HashSet<u64> = tape.uses.iter().copied().chain([*pool]).chain(waits.iter().chain(&signals).map(|s| s.semaphore)).collect();
        // What a view or a session in turn builds on.
        for id in uses.clone() {
            if let Ok(What::View { image, .. }) = state.what(id) {
                uses.insert(*image);
            }
        }
        for id in &uses {
            match state.objects.get_mut(id) {
                Some(object) => object.busy += 1,
                None => world.complain(format!("kommandona använder {id}, som är rivet")),
            }
        }
        let task = Submission { waits, signals, commands, uses: uses.into_iter().collect() };
        let _ = lock(tasks).as_ref().unwrap().send(task);
    }
    VK_SUCCESS
}

// ---- The session ----

unsafe extern "system" fn vkCreateVideoSessionKHR(device: VkDevice, info: *const VkVideoSessionCreateInfoKHR, _: *const VkAllocationCallbacks, out: *mut VkVideoSessionKHR) -> VkResult {
    let (world, info) = (&at(device).world, unsafe { &*info });
    let (setup, p) = (&world.setup, unsafe { &*info.pVideoProfile });
    let max = info.maxCodedExtent;
    if profile(setup, p) != Ok(info.pictureFormat) || info.referencePictureFormat != info.pictureFormat || info.queueFamilyIndex != DECODE {
        world.complain("sessionen har fel profil, format eller kö");
    }
    if info.maxDpbSlots > setup.slots || info.maxActiveReferencePictures > 32 || max.width > setup.max || max.height > setup.max {
        world.complain("sessionen vill ha mer än kortet har");
    }
    let session = Session {
        codec: p.videoCodecOperation,
        grain: chain::<VkVideoDecodeAV1ProfileInfoKHR>(p.pNext).is_some_and(|p| p.filmGrainSupport != 0),
        extent: max,
        slots: vec![None; info.maxDpbSlots as usize],
        active: info.maxActiveReferencePictures,
        memory: false,
        reset: false,
        soft: Some(Box::default()),
    };
    world.create(What2(What::Session(session)), out)
}

unsafe extern "system" fn vkDestroyVideoSessionKHR(device: VkDevice, session: VkVideoSessionKHR, _: *const VkAllocationCallbacks) {
    let world = &at(device).world;
    if session != 0 && lock(&world.state).objects.values().any(|o| matches!(o.what, What::Parameters { session: owner, .. } if owner == session)) {
        world.complain("sessionen rivs före sina parametrar");
    }
    world.destroy(session, "en session", |w| matches!(w, What::Session(_)));
}

unsafe extern "system" fn vkGetVideoSessionMemoryRequirementsKHR(_: VkDevice, _: VkVideoSessionKHR, count: *mut u32, out: *mut VkVideoSessionMemoryRequirementsKHR) -> VkResult {
    let need = |index| VkVideoSessionMemoryRequirementsKHR { memoryBindIndex: index, memoryRequirements: VkMemoryRequirements { size: 4096, alignment: 256, memoryTypeBits: 1 << LOCAL }, ..Default::default() };
    // The numbers do not need to come in order.
    unsafe { list(&[need(4), need(1)], count, out) }
}

unsafe extern "system" fn vkBindVideoSessionMemoryKHR(device: VkDevice, session: VkVideoSessionKHR, count: u32, binds: *const VkBindVideoSessionMemoryInfoKHR) -> VkResult {
    let world = &at(device).world;
    let mut numbers: Vec<u32> = slice(binds, count).iter().map(|b| b.memoryBindIndex).collect();
    numbers.sort_unstable();
    match lock(&world.state).session(session) {
        Ok(session) if numbers == [1, 4] => session.memory = true,
        _ => world.complain("sessionen får fel minne"),
    }
    VK_SUCCESS
}

fn read_parameters(source: *const c_void) -> Result<Parameters, String> {
    let av1 = chain::<VkVideoDecodeAV1SessionParametersCreateInfoKHR>(source);
    match (chain::<VkVideoDecodeH264SessionParametersCreateInfoKHR>(source), chain::<VkVideoDecodeH265SessionParametersCreateInfoKHR>(source)) {
        (Some(h264), None) => strom::h264_parameters(h264),
        (None, Some(hevc)) => strom::hevc_parameters(hevc),
        (None, None) if av1.is_some() => strom::av1_parameters(av1.unwrap()),
        _ => Err("parametrar för inget format".into()),
    }
}

unsafe extern "system" fn vkCreateVideoSessionParametersKHR(
    device: VkDevice,
    info: *const VkVideoSessionParametersCreateInfoKHR,
    _: *const VkAllocationCallbacks,
    out: *mut VkVideoSessionParametersKHR,
) -> VkResult {
    let (world, info) = (&at(device).world, unsafe { &*info });
    let made = read_parameters(info.pNext);
    let mut state = lock(&world.state);
    let result = made.and_then(|made| {
        let session = state.session(info.videoSession)?;
        let (codec, size) = match &made {
            Parameters::H264(sps, _) => (H264, sps.coded_size()),
            Parameters::Hevc(sps, _) => (HEVC, (sps.width, sps.height)),
            Parameters::Av1(p) => (AV1, (u32::from(p.0.max_frame_width_minus_1) + 1, u32::from(p.0.max_frame_height_minus_1) + 1)),
            Parameters::None => unreachable!(),
        };
        if codec != session.codec || size.0 > session.extent.width || size.1 > session.extent.height {
            return Err("parametrarna passar inte sessionen".into());
        }
        Ok(made)
    });
    drop(state);
    match result {
        Ok(made) => world.create(What2(What::Parameters { session: info.videoSession, inner: Arc::new(made), source: info.pNext as usize }), out),
        Err(what) => {
            world.complain(what);
            VK_ERROR_INITIALIZATION_FAILED
        }
    }
}

unsafe extern "system" fn vkDestroyVideoSessionParametersKHR(device: VkDevice, parameters: VkVideoSessionParametersKHR, _: *const VkAllocationCallbacks) {
    at(device).world.destroy(parameters, "parametrar", |w| matches!(w, What::Parameters { .. }));
}

macro_rules! find {
    ($wanted:expr; $($name:ident: $kind:ident,)*) => {
        match $wanted {
            // SAFETY: the receiver of the function knows what type it has.
            $(stringify!($name) => Some(unsafe { std::mem::transmute::<$kind, unsafe extern "system" fn()>($name) }),)*
            _ => None,
        }
    };
}

pub unsafe extern "system" fn vkGetInstanceProcAddr(_: VkInstance, name: *const c_char) -> Option<unsafe extern "system" fn()> {
    find! { unsafe { CStr::from_ptr(name) }.to_str().unwrap_or_default();
        vkGetInstanceProcAddr: PFN_vkGetInstanceProcAddr,
        vkGetDeviceProcAddr: PFN_vkGetDeviceProcAddr,
        vkCreateInstance: PFN_vkCreateInstance,
        vkDestroyInstance: PFN_vkDestroyInstance,
        vkEnumeratePhysicalDevices: PFN_vkEnumeratePhysicalDevices,
        vkGetPhysicalDeviceProperties: PFN_vkGetPhysicalDeviceProperties,
        vkGetPhysicalDeviceProperties2: PFN_vkGetPhysicalDeviceProperties2,
        vkGetPhysicalDeviceFeatures: PFN_vkGetPhysicalDeviceFeatures,
        vkGetPhysicalDeviceFeatures2: PFN_vkGetPhysicalDeviceFeatures2,
        vkGetPhysicalDeviceQueueFamilyProperties: PFN_vkGetPhysicalDeviceQueueFamilyProperties,
        vkGetPhysicalDeviceQueueFamilyProperties2: PFN_vkGetPhysicalDeviceQueueFamilyProperties2,
        vkGetPhysicalDeviceMemoryProperties: PFN_vkGetPhysicalDeviceMemoryProperties,
        vkGetPhysicalDeviceMemoryProperties2: PFN_vkGetPhysicalDeviceMemoryProperties2,
        vkGetPhysicalDeviceFormatProperties: PFN_vkGetPhysicalDeviceFormatProperties,
        vkGetPhysicalDeviceFormatProperties2: PFN_vkGetPhysicalDeviceFormatProperties2,
        vkGetPhysicalDeviceImageFormatProperties2: PFN_vkGetPhysicalDeviceImageFormatProperties2,
        vkGetPhysicalDeviceExternalSemaphoreProperties: PFN_vkGetPhysicalDeviceExternalSemaphoreProperties,
        vkEnumerateDeviceExtensionProperties: PFN_vkEnumerateDeviceExtensionProperties,
        vkGetPhysicalDeviceVideoCapabilitiesKHR: PFN_vkGetPhysicalDeviceVideoCapabilitiesKHR,
        vkGetPhysicalDeviceVideoFormatPropertiesKHR: PFN_vkGetPhysicalDeviceVideoFormatPropertiesKHR,
        vkCreateDevice: PFN_vkCreateDevice,
        vkDestroyDevice: PFN_vkDestroyDevice,
        vkGetDeviceQueue: PFN_vkGetDeviceQueue,
        vkQueueSubmit2: PFN_vkQueueSubmit2,
        vkDeviceWaitIdle: PFN_vkDeviceWaitIdle,
        vkAllocateMemory: PFN_vkAllocateMemory,
        vkFreeMemory: PFN_vkFreeMemory,
        vkMapMemory: PFN_vkMapMemory,
        vkInvalidateMappedMemoryRanges: PFN_vkInvalidateMappedMemoryRanges,
        vkCreateBuffer: PFN_vkCreateBuffer,
        vkDestroyBuffer: PFN_vkDestroyBuffer,
        vkGetBufferMemoryRequirements: PFN_vkGetBufferMemoryRequirements,
        vkBindBufferMemory: PFN_vkBindBufferMemory,
        vkCreateImage: PFN_vkCreateImage,
        vkDestroyImage: PFN_vkDestroyImage,
        vkGetImageMemoryRequirements: PFN_vkGetImageMemoryRequirements,
        vkBindImageMemory: PFN_vkBindImageMemory,
        vkCreateImageView: PFN_vkCreateImageView,
        vkDestroyImageView: PFN_vkDestroyImageView,
        vkCreateSemaphore: PFN_vkCreateSemaphore,
        vkDestroySemaphore: PFN_vkDestroySemaphore,
        vkWaitSemaphores: PFN_vkWaitSemaphores,
        vkCreateQueryPool: PFN_vkCreateQueryPool,
        vkDestroyQueryPool: PFN_vkDestroyQueryPool,
        vkGetQueryPoolResults: PFN_vkGetQueryPoolResults,
        vkCreateCommandPool: PFN_vkCreateCommandPool,
        vkDestroyCommandPool: PFN_vkDestroyCommandPool,
        vkAllocateCommandBuffers: PFN_vkAllocateCommandBuffers,
        vkBeginCommandBuffer: PFN_vkBeginCommandBuffer,
        vkEndCommandBuffer: PFN_vkEndCommandBuffer,
        vkCmdPipelineBarrier2: PFN_vkCmdPipelineBarrier2,
        vkCmdCopyImageToBuffer: PFN_vkCmdCopyImageToBuffer,
        vkCmdCopyImage: PFN_vkCmdCopyImage,
        vkGetMemoryFdKHR: PFN_vkGetMemoryFdKHR,
        vkGetSemaphoreFdKHR: PFN_vkGetSemaphoreFdKHR,
        vkCmdResetQueryPool: PFN_vkCmdResetQueryPool,
        vkCmdBeginQuery: PFN_vkCmdBeginQuery,
        vkCmdEndQuery: PFN_vkCmdEndQuery,
        vkCreateVideoSessionKHR: PFN_vkCreateVideoSessionKHR,
        vkDestroyVideoSessionKHR: PFN_vkDestroyVideoSessionKHR,
        vkGetVideoSessionMemoryRequirementsKHR: PFN_vkGetVideoSessionMemoryRequirementsKHR,
        vkBindVideoSessionMemoryKHR: PFN_vkBindVideoSessionMemoryKHR,
        vkCreateVideoSessionParametersKHR: PFN_vkCreateVideoSessionParametersKHR,
        vkDestroyVideoSessionParametersKHR: PFN_vkDestroyVideoSessionParametersKHR,
        vkCmdBeginVideoCodingKHR: PFN_vkCmdBeginVideoCodingKHR,
        vkCmdControlVideoCodingKHR: PFN_vkCmdControlVideoCodingKHR,
        vkCmdDecodeVideoKHR: PFN_vkCmdDecodeVideoKHR,
        vkCmdEndVideoCodingKHR: PFN_vkCmdEndVideoCodingKHR,
    }
}

pub unsafe extern "system" fn vkGetDeviceProcAddr(_: VkDevice, name: *const c_char) -> Option<unsafe extern "system" fn()> {
    unsafe { vkGetInstanceProcAddr(0, name) }
}
