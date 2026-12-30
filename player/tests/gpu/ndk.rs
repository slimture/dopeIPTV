//! A mock Android: `libmediandk.so`, where the chip is our own software. It only gets
//! bytes and times, like a real chip, and leaves the pictures in buffers that can be laid out in
//! all the ways that those of a phone can. Everything created is counted, and what is released too early
//! or used afterwards shows.
use crate::common::{Seen, play, same};
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::video::card::{Choice, Codec as Stream, Engine, Fault, Route};
use dopeplayer::video::mediacodec::ndk::{Crop, END, FLEXIBLE, Info, Ndk, P010, READ, SAMPLED};
use dopeplayer::video::mediacodec::Card;
use dopeplayer::video::{Decoder, Pixels, Samples};
use std::collections::{HashMap, VecDeque};
use std::ffi::{CStr, c_char, c_int, c_long, c_void};
use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, Mutex, Weak};
use std::time::Duration;

type Raw = *mut c_void;

/// The functions that can go wrong.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Call {
    Create,
    Configure,
    Start,
    Flush,
    Input,
    Room,
    Queue,
    Output,
    Release,
    Reader,
    Window,
    Acquire,
    Shape,
    Plane,
    Hardware,
}

pub const CALLS: [Call; 15] = [
    Call::Create, Call::Configure, Call::Start, Call::Flush, Call::Input, Call::Room, Call::Queue, Call::Output, Call::Release, Call::Reader, Call::Window,
    Call::Acquire, Call::Shape, Call::Plane, Call::Hardware,
];

/// How eight bits are laid out. Ten are always laid out as P010.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Order {
    #[default]
    Nv12,
    Nv21,
    Three,
}

/// Which part of the picture the buffer has, and what the chip says about it.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Cut {
    /// Everything, and where the visible part is.
    #[default]
    Said,
    /// Everything, without a word about it.
    Silent,
    /// Only the visible part.
    Visible,
}

#[derive(Debug, Clone, Copy, Default)]
pub struct Setup {
    pub order: Order,
    pub cut: Cut,
    /// The rows are an even multiple of this many bytes, and the rows this many.
    pub align: usize,
    /// The chip holds on to this many finished pictures until it gets more.
    pub delay: usize,
    /// This many times the next picture is not done when someone asks.
    pub late: usize,
    /// The times are handed out in order of size, whosever they were.
    pub sorts: bool,
    /// The chip only starts on an IDR picture.
    pub only_idr: bool,
    /// Only a decoder in software.
    pub software: bool,
    pub nameless: bool,
    /// Ten bits become eight.
    pub shallow: bool,
    /// The picture with that number never comes out.
    pub drops: Option<usize>,
    pub fail: Option<(Call, usize)>,
    pub hang: Option<(Call, usize)>,
}

pub fn setups() -> Vec<Setup> {
    vec![
        Setup { align: 1, ..Setup::default() },
        Setup { order: Order::Nv21, align: 64, delay: 4, late: 2, sorts: true, ..Setup::default() },
        Setup { order: Order::Three, cut: Cut::Silent, align: 32, delay: 1, nameless: true, ..Setup::default() },
        Setup { cut: Cut::Visible, align: 128, delay: 8, late: 1, ..Setup::default() },
    ]
}

#[derive(Default)]
pub struct World {
    pub setup: Setup,
    pub wrong: Mutex<Vec<String>>,
    calls: Mutex<HashMap<Call, usize>>,
    /// Things that exist: decoders, formats, readers and pictures.
    pub alive: [AtomicIsize; 4],
    pub decoded: AtomicUsize,
    /// Pictures that OpenGL has open.
    pub opened: AtomicIsize,
    pub flushes: AtomicUsize,
    over: AtomicBool,
}

const CODECS: usize = 0;
const FORMATS: usize = 1;
const READERS: usize = 2;
const IMAGES: usize = 3;

impl World {
    pub fn new(setup: Setup) -> Arc<Self> {
        Arc::new(Self { setup, ..Self::default() })
    }

    pub fn wrong(&self, what: impl Into<String>) {
        self.wrong.lock().unwrap().push(what.into());
    }

    pub fn times(&self, call: Call) -> usize {
        self.calls.lock().unwrap().get(&call).copied().unwrap_or(0)
    }

    /// Counts the call. True when it should go wrong.
    fn fails(&self, call: Call) -> bool {
        let at = {
            let mut calls = self.calls.lock().unwrap();
            let count = calls.entry(call).or_default();
            *count += 1;
            *count - 1
        };
        if self.setup.hang == Some((call, at)) {
            while !self.over.load(SeqCst) {
                std::thread::sleep(Duration::from_millis(5));
            }
            return true;
        }
        self.setup.fail == Some((call, at))
    }
}

/// An error that nothing in the player recognizes.
const BROKEN: i32 = -4242;

/// What is behind a pointer. The shell is never released, so that anyone using something
/// too late shows up instead of reading junk.
struct Shell<T> {
    world: Weak<World>,
    kind: usize,
    alive: AtomicBool,
    inside: Mutex<T>,
}

impl<T> Shell<T> {
    fn make(world: &Arc<World>, kind: usize, inside: T) -> Raw {
        world.alive[kind].fetch_add(1, SeqCst);
        Box::into_raw(Box::new(Self { world: Arc::downgrade(world), kind, alive: AtomicBool::new(true), inside: Mutex::new(inside) })).cast()
    }

    /// The world is gone when the test has ended and a thread has hung.
    unsafe fn get(raw: Raw) -> Option<(Arc<World>, &'static Self)> {
        let shell = unsafe { &*raw.cast::<Self>() };
        let world = shell.world.upgrade()?;
        if !shell.alive.load(SeqCst) {
            world.wrong(format!("sort {} används efter att den släppts", shell.kind));
        }
        Some((world, shell))
    }

    unsafe fn delete(raw: Raw) -> Option<(Arc<World>, &'static Self)> {
        let (world, shell) = unsafe { Self::get(raw) }?;
        if shell.alive.swap(false, SeqCst) {
            world.alive[shell.kind].fetch_sub(1, SeqCst);
        }
        Some((world, shell))
    }
}

#[derive(Default)]
struct Format {
    texts: HashMap<String, String>,
    numbers: HashMap<String, i32>,
    bytes: HashMap<String, Vec<u8>>,
}

/// A picture in the chip's buffer.
pub struct Buffer {
    pub size: (usize, usize),
    pub crop: Crop,
    pub deep: bool,
    /// All planes in sequence, as bytes.
    pub data: Vec<u8>,
    /// Where each plane starts, bytes per row and per sample.
    pub planes: [(usize, usize, usize); 3],
    /// Only for OpenGL to see it.
    pub reads: AtomicIsize,
}

struct ReaderInside {
    format: i32,
    usage: u64,
    most: usize,
    taken: usize,
    coming: VecDeque<(Arc<Buffer>, i64)>,
}

pub struct Image {
    pub world: Weak<World>,
    pub buffer: Arc<Buffer>,
    reader: usize,
    usage: u64,
}

struct CodecInside {
    codec: Codec,
    reader: usize,
    decoder: Option<Decoder>,
    input: Vec<Vec<u8>>,
    free: Vec<bool>,
    ready: VecDeque<(i64, Option<Arc<Buffer>>, u32)>,
    out: HashMap<usize, (i64, Option<Arc<Buffer>>)>,
    next: usize,
    /// Times that have not come out, for the one that sorts.
    times: Vec<i64>,
    asked: usize,
    ended: bool,
    begun: bool,
    seen: usize,
}

const SLOTS: usize = 32;
static WORLDS: Mutex<[Weak<World>; SLOTS]> = Mutex::new([const { Weak::new() }; SLOTS]);

fn world<const N: usize>() -> Option<Arc<World>> {
    WORLDS.lock().unwrap()[N].upgrade()
}

/// The functions that get no pointer to find their world with, one of each per slot.
macro_rules! slots {
    ($name:ident) => {
        slots!($name; 0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31)
    };
    ($name:ident; $($n:literal)*) => { [$($name::<$n> as *const c_void),*] };
}

/// The library in that world.
pub fn load(world: &Arc<World>) -> Arc<Ndk> {
    let slot = loop {
        let mut worlds = WORLDS.lock().unwrap();
        if let Some(slot) = worlds.iter().position(|world| world.strong_count() == 0) {
            worlds[slot] = Arc::downgrade(world);
            break slot;
        }
        drop(worlds);
        std::thread::sleep(Duration::from_millis(5));
    };
    let nameless = world.setup.nameless;
    let find = move |name: &CStr| -> *const c_void {
        match name.to_str().unwrap() {
            "AMediaCodec_createDecoderByType" => slots!(create)[slot],
            "AMediaFormat_new" => slots!(format_new)[slot],
            "AImageReader_newWithUsage" => slots!(reader_new)[slot],
            "AMediaCodec_delete" => codec_delete as *const c_void,
            "AMediaCodec_configure" => configure as *const c_void,
            "AMediaCodec_start" => start as *const c_void,
            "AMediaCodec_stop" => stop as *const c_void,
            "AMediaCodec_flush" => flush as *const c_void,
            "AMediaCodec_dequeueInputBuffer" => dequeue_input as *const c_void,
            "AMediaCodec_getInputBuffer" => input as *const c_void,
            "AMediaCodec_queueInputBuffer" => queue_input as *const c_void,
            "AMediaCodec_dequeueOutputBuffer" => dequeue_output as *const c_void,
            "AMediaCodec_releaseOutputBuffer" => release_output as *const c_void,
            "AMediaCodec_getName" if !nameless => name_of as *const c_void,
            "AMediaCodec_releaseName" if !nameless => name_release as *const c_void,
            "AMediaFormat_delete" => format_delete as *const c_void,
            "AMediaFormat_setInt32" => format_number as *const c_void,
            "AMediaFormat_setString" => format_text as *const c_void,
            "AMediaFormat_setBuffer" => format_bytes as *const c_void,
            "AImageReader_delete" => reader_delete as *const c_void,
            "AImageReader_getWindow" => window as *const c_void,
            "AImageReader_acquireNextImage" => acquire as *const c_void,
            "AImage_delete" => image_delete as *const c_void,
            "AImage_getWidth" => width as *const c_void,
            "AImage_getHeight" => height as *const c_void,
            "AImage_getCropRect" => crop as *const c_void,
            "AImage_getPlaneData" => plane_data as *const c_void,
            "AImage_getPlaneRowStride" => row_stride as *const c_void,
            "AImage_getPlanePixelStride" => pixel_stride as *const c_void,
            "AImage_getHardwareBuffer" => hardware as *const c_void,
            other if nameless && other.contains("ame") => std::ptr::null(),
            other => panic!("{other} finns inte i låtsasbiblioteket"),
        }
    };
    unsafe { Ndk::load(&find) }.unwrap()
}

unsafe extern "C" fn create<const N: usize>(mime: *const c_char) -> Raw {
    let Some(world) = world::<N>().filter(|world| !world.fails(Call::Create)) else { return std::ptr::null_mut() };
    let codec = match unsafe { CStr::from_ptr(mime) }.to_str().unwrap() {
        "video/avc" => Codec::H264,
        "video/hevc" => Codec::Hevc,
        "video/x-vnd.on2.vp9" => Codec::Vp9,
        "video/av01" => Codec::Av1,
        other => {
            world.wrong(format!("okänt format {other}"));
            return std::ptr::null_mut();
        }
    };
    let inside = CodecInside {
        codec,
        reader: 0,
        decoder: None,
        input: vec![Vec::new(); 3],
        free: vec![true; 3],
        ready: VecDeque::new(),
        out: HashMap::new(),
        next: 0,
        times: Vec::new(),
        asked: 0,
        ended: false,
        begun: false,
        seen: 0,
    };
    Shell::make(&world, CODECS, inside)
}

type CodecShell = Shell<CodecInside>;

unsafe extern "C" fn codec_delete(raw: Raw) -> i32 {
    if let Some((_, shell)) = unsafe { CodecShell::delete(raw) } {
        let mut c = shell.inside.lock().unwrap();
        (c.decoder, c.reader) = (None, 0);
        c.ready.clear();
        c.out.clear();
    }
    0
}

unsafe extern "C" fn name_of(raw: Raw, out: *mut *mut c_char) -> i32 {
    let Some((world, _)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    let name = if world.setup.software { c"c2.android.avc.decoder" } else { c"c2.prov.decoder" };
    unsafe { *out = name.to_owned().into_raw() };
    0
}

unsafe extern "C" fn name_release(_: Raw, name: *mut c_char) {
    drop(unsafe { std::ffi::CString::from_raw(name) });
}

unsafe extern "C" fn configure(raw: Raw, format: Raw, window: Raw, crypto: Raw, flags: u32) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    let Some((_, format)) = (unsafe { Shell::<Format>::get(format) }) else { return BROKEN };
    if world.fails(Call::Configure) {
        return BROKEN;
    }
    let (mut c, format) = (shell.inside.lock().unwrap(), format.inside.lock().unwrap());
    if window.is_null() || !crypto.is_null() || flags != 0 {
        world.wrong("fel sorts inställning");
    }
    if format.numbers.get("allow-frame-drop") != Some(&0) || !["width", "height", "max-input-size"].iter().all(|key| format.numbers.get(*key).is_some_and(|n| *n > 0)) {
        world.wrong(format!("fel tal i formatet: {:?}", format.numbers));
    }
    let kinds = |key: &str, shift: u8, mask: u8| -> Vec<u8> {
        let data = format.bytes.get(key).cloned().unwrap_or_default();
        data.windows(5).filter(|w| w[..4] == [0, 0, 0, 1]).map(|w| w[4] >> shift & mask).collect()
    };
    let fine = match c.codec {
        Codec::H264 => kinds("csd-0", 0, 31) == [7] && { let pps = kinds("csd-1", 0, 31); !pps.is_empty() && pps.iter().all(|k| *k == 8) },
        Codec::Hevc => { let all = kinds("csd-0", 1, 63); all.starts_with(&[32, 33, 34]) && all[2..].iter().all(|k| *k == 34) && !format.bytes.contains_key("csd-1") },
        _ => format.bytes.is_empty(),
    };
    if !fine {
        world.wrong(format!("fel csd: {:?}", format.bytes));
    }
    let largest = format.numbers["max-input-size"] as usize;
    c.input.iter_mut().for_each(|input| *input = vec![0; largest]);
    c.reader = window as usize;
    0
}

unsafe extern "C" fn start(raw: Raw) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    if world.fails(Call::Start) {
        return BROKEN;
    }
    let mut c = shell.inside.lock().unwrap();
    c.decoder = Decoder::with_threads(c.codec, &[], 1);
    0
}

unsafe extern "C" fn stop(raw: Raw) -> i32 {
    unsafe { CodecShell::get(raw) };
    0
}

unsafe extern "C" fn flush(raw: Raw) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    if world.fails(Call::Flush) {
        return BROKEN;
    }
    world.flushes.fetch_add(1, SeqCst);
    let mut c = shell.inside.lock().unwrap();
    c.decoder = Decoder::with_threads(c.codec, &[], 1);
    c.ready.clear();
    c.times.clear();
    if !c.out.is_empty() {
        world.wrong("bilder som inte är släppta när kretsen töms");
    }
    (c.ended, c.begun) = (false, false);
    c.free.fill(true);
    0
}

unsafe extern "C" fn dequeue_input(raw: Raw, _: i64) -> isize {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN as isize };
    if world.fails(Call::Input) {
        return BROKEN as isize;
    }
    let mut c = shell.inside.lock().unwrap();
    // With too many finished pictures the chip has no room for more.
    if c.ready.len() >= 6 + world.setup.delay {
        return -1;
    }
    let Some(at) = c.free.iter().position(|free| *free) else { return -1 };
    c.free[at] = false;
    at as isize
}

unsafe extern "C" fn input(raw: Raw, at: usize, size: *mut usize) -> *mut u8 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return std::ptr::null_mut() };
    if world.fails(Call::Room) {
        return std::ptr::null_mut();
    }
    let mut c = shell.inside.lock().unwrap();
    if c.free[at] {
        world.wrong("skriver i en plats som inte är hämtad");
    }
    unsafe { *size = c.input[at].len() };
    c.input[at].as_mut_ptr()
}

unsafe extern "C" fn queue_input(raw: Raw, at: usize, offset: c_long, size: usize, time: u64, flags: u32) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    if world.fails(Call::Queue) {
        return BROKEN;
    }
    let mut c = shell.inside.lock().unwrap();
    let c = &mut *c;
    if c.ended {
        world.wrong("en bild efter slutet");
    }
    c.free[at] = true;
    let data = c.input[at][offset as usize..][..size].to_vec();
    let time = time as i64;
    let Some(decoder) = &mut c.decoder else {
        world.wrong("avkodaren är inte i gång");
        return BROKEN;
    };
    if flags & END != 0 {
        c.ended = true;
        decoder.finish();
    } else {
        if c.times.contains(&time) {
            world.wrong(format!("två bilder med tiden {time}"));
        }
        c.begun |= !world.setup.only_idr || data.windows(5).any(|w| w[..4] == [0, 0, 0, 1] && w[4] & 31 == 5);
        if !c.begun {
            return 0;
        }
        c.times.push(time);
        world.decoded.fetch_add(1, SeqCst);
        decoder.push(&Packet { data, pts: Some(time as u64), ..Packet::default() });
    }
    while let Some(picture) = decoder.next_picture(true) {
        let own = picture.pts.unwrap() as i64;
        let time = if world.setup.sorts { *c.times.iter().min().unwrap_or(&own) } else { own };
        c.times.retain(|t| *t != time);
        c.seen += 1;
        if world.setup.drops == Some(c.seen - 1) {
            continue;
        }
        let Some((_, reader)) = (unsafe { Shell::<ReaderInside>::get(c.reader as Raw) }) else { return BROKEN };
        let format = reader.inside.lock().unwrap().format;
        let buffer = laid(&world.setup, &picture);
        if buffer.deep && format != P010 && format != FLEXIBLE || !buffer.deep && format != FLEXIBLE && !world.setup.shallow {
            world.wrong("bufferten passar inte läsaren");
        }
        c.ready.push_back((time, Some(Arc::new(buffer)), 0));
    }
    if c.ended {
        c.ready.push_back((0, None, END));
    }
    0
}

/// Lays out the picture the way this phone does it. Everything outside is junk.
fn laid(setup: &Setup, picture: &dopeplayer::video::Picture) -> Buffer {
    let Pixels::Memory { owner, at } = &picture.pixels else { panic!("bilden är inte i minnet") };
    let (w, h) = (picture.format.width, picture.format.height);
    let whole = owner.plane(0);
    let (from, size) = match setup.cut {
        Cut::Visible => (*at, (w.next_multiple_of(2), h.next_multiple_of(2))),
        // Our own can have a wider buffer than the coded picture.
        _ => ((0, 0), ((at.0 + w).next_multiple_of(16).min(whole.width), (at.1 + h).next_multiple_of(16).min(whole.height).next_multiple_of(2))),
    };
    let size = if setup.cut == Cut::Visible { size } else { (size.0.next_multiple_of(2), size.1) };
    let crop = match setup.cut {
        Cut::Said => Crop { left: at.0 as i32, top: at.1 as i32, right: (at.0 + w) as i32, bottom: (at.1 + h) as i32 },
        Cut::Visible => Crop { left: 0, top: 0, right: w as i32, bottom: h as i32 },
        Cut::Silent => Crop { left: 0, top: 0, right: size.0 as i32, bottom: size.1 as i32 },
    };
    let deep = picture.format.depth.0 > 8 && !setup.shallow;
    let one = if deep { 2 } else { 1 };
    let align = setup.align.max(1);
    let row = (size.0 * one).next_multiple_of(align);
    let rows = size.1.next_multiple_of(if align > 1 { 16 } else { 1 });
    let half = if setup.order == Order::Three && !deep { (row / 2).next_multiple_of(align) } else { row };
    let base = row * rows;
    let planes = match setup.order {
        Order::Nv21 if !deep => [(0, row, 1), (base + 1, row, 2), (base, row, 2)],
        Order::Three if !deep => [(0, row, 1), (base, half, 1), (base + half * rows / 2, half, 1)],
        _ => [(0, row, one), (base, row, 2 * one), (base + one, row, 2 * one)],
    };
    let mut data = vec![0xAA; base + 2 * half * rows.div_ceil(2)];
    for (n, (begin, row, step)) in planes.into_iter().enumerate() {
        let shift = usize::from(n > 0);
        let view = owner.plane(n);
        for y in 0..size.1 >> shift {
            for x in 0..size.0 >> shift {
                // The visible part can be odd, and then there is nothing more.
                let from = (from.1 / (1 << shift) + y).min(view.height - 1) * view.stride + (from.0 / (1 << shift) + x).min(view.width - 1);
                let to = begin + y * row + x * step;
                match view.samples {
                    Samples::U8(s) => data[to] = s[from],
                    Samples::U16(s) if deep => data[to..to + 2].copy_from_slice(&(s[from] << 6).to_le_bytes()),
                    Samples::U16(s) => data[to] = (s[from] >> 2) as u8,
                }
            }
        }
    }
    Buffer { size, crop, deep, data, planes, reads: AtomicIsize::new(0) }
}

unsafe extern "C" fn dequeue_output(raw: Raw, info: *mut Info, _: i64) -> isize {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN as isize };
    if world.fails(Call::Output) {
        return BROKEN as isize;
    }
    let mut c = shell.inside.lock().unwrap();
    if c.asked == 0 && c.next == 0 && !c.ready.is_empty() {
        c.asked = 1;
        return -2;
    }
    if c.ready.is_empty() || !c.ended && c.ready.len() <= world.setup.delay {
        return -1;
    }
    c.asked += 1;
    if c.asked <= world.setup.late + 1 {
        return -1;
    }
    c.asked = 1;
    let (time, buffer, flags) = c.ready.pop_front().unwrap();
    let at = c.next;
    c.next += 1;
    unsafe { *info = Info { offset: 0, size: i32::from(buffer.is_some()), time, flags } };
    c.out.insert(at, (time, buffer));
    at as isize
}

unsafe extern "C" fn release_output(raw: Raw, at: usize, render: bool) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    if world.fails(Call::Release) {
        return BROKEN;
    }
    let mut c = shell.inside.lock().unwrap();
    let Some((time, buffer)) = c.out.remove(&at) else {
        world.wrong("en plats släpps två gånger");
        return BROKEN;
    };
    if let Some(buffer) = buffer.filter(|_| render) {
        let Some((_, reader)) = (unsafe { Shell::<ReaderInside>::get(c.reader as Raw) }) else { return BROKEN };
        reader.inside.lock().unwrap().coming.push_back((buffer, time));
    }
    0
}

unsafe extern "C" fn format_new<const N: usize>() -> Raw {
    world::<N>().map_or(std::ptr::null_mut(), |world| Shell::make(&world, FORMATS, Format::default()))
}

unsafe extern "C" fn format_delete(raw: Raw) -> i32 {
    unsafe { Shell::<Format>::delete(raw) };
    0
}

fn text(raw: *const c_char) -> String {
    unsafe { CStr::from_ptr(raw) }.to_str().unwrap().into()
}

unsafe extern "C" fn format_number(raw: Raw, name: *const c_char, value: i32) {
    if let Some((_, shell)) = unsafe { Shell::<Format>::get(raw) } {
        shell.inside.lock().unwrap().numbers.insert(text(name), value);
    }
}

unsafe extern "C" fn format_text(raw: Raw, name: *const c_char, value: *const c_char) {
    if let Some((_, shell)) = unsafe { Shell::<Format>::get(raw) } {
        shell.inside.lock().unwrap().texts.insert(text(name), text(value));
    }
}

unsafe extern "C" fn format_bytes(raw: Raw, name: *const c_char, data: *const c_void, size: usize) {
    if let Some((_, shell)) = unsafe { Shell::<Format>::get(raw) } {
        let data = unsafe { std::slice::from_raw_parts(data.cast::<u8>(), size) }.to_vec();
        shell.inside.lock().unwrap().bytes.insert(text(name), data);
    }
}

unsafe extern "C" fn reader_new<const N: usize>(width: i32, height: i32, format: i32, usage: u64, most: i32, out: *mut Raw) -> i32 {
    let Some(world) = world::<N>() else { return BROKEN };
    if world.fails(Call::Reader) {
        return BROKEN;
    }
    if width <= 0 || height <= 0 || !(2..=64).contains(&most) || usage & READ != READ {
        world.wrong(format!("en läsare med {width}x{height}, {usage:x}, {most}"));
    }
    unsafe { *out = Shell::make(&world, READERS, ReaderInside { format, usage, most: most as usize, taken: 0, coming: VecDeque::new() }) };
    0
}

unsafe extern "C" fn reader_delete(raw: Raw) {
    if let Some((world, shell)) = unsafe { Shell::<ReaderInside>::delete(raw) } {
        let mut reader = shell.inside.lock().unwrap();
        if reader.taken > 0 {
            world.wrong("läsaren släpps före sina bilder");
        }
        reader.coming.clear();
    }
}

unsafe extern "C" fn window(raw: Raw, out: *mut Raw) -> i32 {
    let Some((world, _)) = (unsafe { Shell::<ReaderInside>::get(raw) }) else { return BROKEN };
    if world.fails(Call::Window) {
        return BROKEN;
    }
    unsafe { *out = raw };
    0
}

unsafe extern "C" fn acquire(raw: Raw, out: *mut Raw) -> i32 {
    let Some((world, shell)) = (unsafe { Shell::<ReaderInside>::get(raw) }) else { return BROKEN };
    let mut reader = shell.inside.lock().unwrap();
    if reader.coming.is_empty() {
        return -30001;
    }
    if world.fails(Call::Acquire) {
        return BROKEN;
    }
    if reader.taken == reader.most {
        world.wrong("fler bilder än läsaren har");
        return -30002;
    }
    let (buffer, _) = reader.coming.pop_front().unwrap();
    reader.taken += 1;
    let image = Image { world: Arc::downgrade(&world), buffer, reader: raw as usize, usage: reader.usage };
    unsafe { *out = Shell::make(&world, IMAGES, image) };
    0
}

type ImageShell = Shell<Image>;

unsafe extern "C" fn image_delete(raw: Raw) {
    let Some((world, shell)) = (unsafe { ImageShell::delete(raw) }) else { return };
    let mut image = shell.inside.lock().unwrap();
    if image.buffer.reads.load(SeqCst) != 0 {
        world.wrong("bilden släpps medan OpenGL har den öppen");
    }
    // The chip writes the next picture into it at once.
    if let Some((_, reader)) = unsafe { Shell::<ReaderInside>::get(image.reader as Raw) } {
        reader.inside.lock().unwrap().taken -= 1;
    }
    image.buffer = Arc::new(Buffer { size: (0, 0), crop: Crop::default(), deep: false, data: Vec::new(), planes: [(0, 0, 0); 3], reads: AtomicIsize::new(0) });
}

unsafe fn with(raw: Raw, call: Option<Call>, f: impl FnOnce(&Image)) -> i32 {
    let Some((world, shell)) = (unsafe { ImageShell::get(raw) }) else { return BROKEN };
    if call.is_some_and(|call| world.fails(call)) {
        return BROKEN;
    }
    f(&shell.inside.lock().unwrap());
    0
}

unsafe extern "C" fn width(raw: Raw, out: *mut i32) -> i32 {
    unsafe { with(raw, Some(Call::Shape), |image| *out = image.buffer.size.0 as i32) }
}

unsafe extern "C" fn height(raw: Raw, out: *mut i32) -> i32 {
    unsafe { with(raw, None, |image| *out = image.buffer.size.1 as i32) }
}

unsafe extern "C" fn crop(raw: Raw, out: *mut Crop) -> i32 {
    unsafe { with(raw, None, |image| *out = image.buffer.crop) }
}

unsafe extern "C" fn plane_data(raw: Raw, n: c_int, out: *mut *mut u8, length: *mut c_int) -> i32 {
    let put = |image: &Image| {
        let (begin, row, step) = image.buffer.planes[n as usize];
        let rows = image.buffer.size.1 >> u32::from(n > 0);
        let points = image.buffer.size.0 >> u32::from(n > 0);
        // The last row is only as long as it needs to be.
        let one = if image.buffer.deep { 2 } else { 1 };
        unsafe {
            *out = image.buffer.data.as_ptr().add(begin).cast_mut();
            *length = ((rows - 1) * row + (points - 1) * step + one) as c_int;
        }
    };
    unsafe { with(raw, Some(Call::Plane), put) }
}

unsafe extern "C" fn row_stride(raw: Raw, n: c_int, out: *mut i32) -> i32 {
    unsafe { with(raw, None, |image| *out = image.buffer.planes[n as usize].1 as i32) }
}

unsafe extern "C" fn pixel_stride(raw: Raw, n: c_int, out: *mut i32) -> i32 {
    unsafe { with(raw, None, |image| *out = image.buffer.planes[n as usize].2 as i32) }
}

unsafe extern "C" fn hardware(raw: Raw, out: *mut Raw) -> i32 {
    let put = |image: &Image| {
        if image.usage & SAMPLED == 0
            && let Some(world) = image.world.upgrade()
        {
            world.wrong("OpenGL får inte läsa bufferten");
        }
        unsafe { *out = raw };
    };
    unsafe { with(raw, Some(Call::Hardware), put) }
}

/// The buffer behind what `AImage_getHardwareBuffer` gave, for the one that pretends to be EGL.
pub unsafe fn opened<R>(raw: Raw, f: impl FnOnce(&World, &Arc<Buffer>) -> R) -> Option<R> {
    let (world, shell) = unsafe { ImageShell::get(raw) }?;
    let image = shell.inside.lock().unwrap();
    Some(f(&world, &image.buffer))
}

/// The phone, and an engine on it every time someone opens the chip.
pub struct Phone {
    pub choice: Choice,
    pub world: Arc<World>,
    pub ndk: Arc<Ndk>,
}

pub const LONG: Duration = Duration::from_secs(600);

pub fn phone(setup: Setup, direct: bool, retry: Duration) -> Phone {
    let world = World::new(setup);
    let ndk = load(&world);
    let library = ndk.clone();
    let make = move |codec: Stream| -> Result<Box<dyn Engine>, Fault> {
        let mut card = Card::new(library.clone(), codec, false, "Android 0".into())?;
        if direct {
            card.show_direct();
        }
        Ok(Box::new(card))
    };
    Phone { choice: Choice::Engine(Arc::new(make), retry), world, ndk }
}

impl Drop for Phone {
    /// The one that has hung may go.
    fn drop(&mut self) {
        self.world.over.store(true, SeqCst);
    }
}

impl Phone {
    /// Nothing was done wrong and nothing is left. Returns the number of pictures that the chip got.
    pub fn sound(&self, what: &str) -> usize {
        let world = &self.world;
        let left = || world.alive.iter().map(|n| n.load(SeqCst)).collect::<Vec<_>>();
        if world.setup.hang.is_none() {
            for _ in 0..5000 {
                if left() == [0; 4] {
                    break;
                }
                std::thread::sleep(Duration::from_millis(2));
            }
            assert_eq!(left(), [0; 4], "{what}: avkodare, format, läsare och bilder som finns kvar, {:?}", world.setup);
            assert_eq!(self.ndk.stuck.load(SeqCst), 0, "{what}: en tråd har fastnat, {:?}", world.setup);
        }
        assert_eq!(*world.wrong.lock().unwrap(), Vec::<String>::new(), "{what}: {:?}", world.setup);
        world.decoded.load(SeqCst)
    }

    pub fn play(&self, codec: Codec, packets: &[Packet]) -> (Vec<Seen>, Vec<Route>) {
        play(codec, &[], packets, &self.choice, Duration::ZERO)
    }
}

/// The whole stream on the chip, the same as in the software.
pub fn whole(codec: Codec, packets: &[Packet], software: &[Seen], setup: Setup, what: &str) -> usize {
    let phone = phone(setup, false, LONG);
    let (pictures, routes) = phone.play(codec, packets);
    let decoded = phone.sound(what);
    assert!(routes.len() == 1 && routes[0].card.is_some(), "{what}: {routes:?}, {setup:?}");
    same(&pictures, software, &format!("{what}: {setup:?}"));
    decoded
}

/// A stream that the chip may not handle all the way. The pictures to `check`, and true when
/// it went all the way on the chip.
pub fn either(codec: Codec, packets: &[Packet], setup: Setup, what: &str, check: impl FnOnce(&[Seen], &str)) -> bool {
    let phone = phone(setup, false, LONG);
    let (pictures, routes) = phone.play(codec, packets);
    phone.sound(what);
    check(&pictures, &format!("{what}: {setup:?} {routes:?}"));
    assert!(routes.iter().all(|r| r.card.is_some() || !r.why.is_empty()), "{what}: {routes:?}");
    routes.len() == 1 && routes[0].card.is_some()
}

/// A stream on all kinds of phones, and on those that break everywhere.
pub fn all(codec: Codec, packets: &[Packet], what: &str) {
    let software = crate::common::alone(codec, &[], packets);
    for setup in setups() {
        assert!(whole(codec, packets, &software, setup, what) > 5, "{what}");
    }
    let base = setups()[1];
    let mut tried = 0;
    let mut broken = |setup: Setup| {
        let phone = phone(setup, false, LONG);
        let (pictures, routes) = phone.play(codec, packets);
        phone.sound(what);
        same(&pictures, &software, &format!("{what}: {setup:?}"));
        tried += 1;
        (phone, routes)
    };
    let every;
    let lost = |routes: &[Route]| routes.last().is_some_and(|r| r.card.is_none() && !r.why.is_empty());
    let counts: HashMap<Call, usize> = {
        let (phone, _) = broken(base);
        every = phone.world.decoded.load(SeqCst);
        CALLS.iter().map(|&call| (call, phone.world.times(call))).collect()
    };
    for (call, count) in counts {
        let mut places = vec![0, 1, 2, count / 3, count / 2, count.saturating_sub(2)];
        places.retain(|&at| at < count);
        places.dedup();
        for at in places {
            let (phone, routes) = broken(Setup { fail: Some((call, at)), ..base });
            // How many times the chip is asked depends on how fast it goes, so the error can
            // come never or when all pictures are already out. Ten bits have one more reader to
            // try.
            let done = phone.world.decoded.load(SeqCst) == every;
            let polled = matches!(call, Call::Input | Call::Output) && (phone.world.times(call) <= at || done);
            let spare = matches!(call, Call::Configure | Call::Start | Call::Reader | Call::Window);
            assert!(lost(&routes) || polled || spare, "{what}: {routes:?} när {call:?} går fel gång {at}");
        }
    }
    for hang in [(Call::Create, 0), (Call::Configure, 0), (Call::Queue, 7), (Call::Release, 3), (Call::Acquire, 2)] {
        let begun = std::time::Instant::now();
        let (phone, routes) = broken(Setup { hang: Some(hang), ..base });
        assert!(lost(&routes) && phone.ndk.stuck.load(SeqCst) == 1, "{what}: {routes:?} när {hang:?} hänger");
        assert!(begun.elapsed() < Duration::from_secs(12), "{what}: {hang:?} höll fast spelaren");
        // As long as the thread is stuck no new one is opened.
        let (_, routes) = phone.play(codec, packets);
        assert!(routes.len() == 1 && routes[0].card.is_none(), "{routes:?}");
    }
    for at in [0, 3, software.len() / 2] {
        let (_, routes) = broken(Setup { drops: Some(at), ..base });
        assert!(lost(&routes), "{what}: {routes:?} när bild {at} försvann");
    }
    println!("{what}: {} bilder, {tried} omgångar", software.len());
}

/// A pause in the middle: everything must come out, and the next picture starts over on the same chip.
pub fn pause(codec: Codec, parts: &[&[Packet]], what: &str) {
    let run = |choice: &Choice| {
        let mut decoder = Decoder::new(codec, &[]).unwrap();
        decoder.use_card(choice);
        let mut times = Vec::new();
        for part in parts {
            part.iter().for_each(|packet| decoder.push(packet));
            decoder.finish();
            while let Some(picture) = decoder.next_picture(true) {
                times.push(crate::common::seen(&picture));
            }
        }
        (times, std::iter::from_fn(|| decoder.news()).filter(|route| route.card.is_none()).count())
    };
    let (software, _) = run(&Choice::No);
    for setup in setups() {
        let phone = phone(setup, false, LONG);
        let (card, lost) = run(&phone.choice);
        same(&card, &software, &format!("{what}: {setup:?}"));
        assert_eq!(lost, 0, "{what}: {setup:?}");
        assert!(phone.world.flushes.load(SeqCst) >= parts.len() - 1, "{what}: kretsen tömdes inte");
        phone.sound(what);
    }
}

/// The chip disappears once, and is taken into use again at the next key frame.
pub fn back(codec: Codec, packets: &[Packet], what: &str) {
    let phone = phone(Setup { fail: Some((Call::Release, 5)), ..setups()[1] }, false, Duration::ZERO);
    let (pictures, routes) = phone.play(codec, packets);
    phone.sound(what);
    same(&pictures, &crate::common::alone(codec, &[], packets), what);
    assert_eq!(routes.iter().map(|r| r.card.is_some()).collect::<Vec<_>>(), [true, false, true], "{what}: {routes:?}");
}

/// Streams that the chip must not get, or cannot handle: the software from the first picture.
pub fn refused(codec: Codec, packets: &[Packet], setup: Setup, why: &str) {
    let phone = phone(setup, false, LONG);
    let (pictures, routes) = phone.play(codec, packets);
    phone.sound(why);
    same(&pictures, &crate::common::alone(codec, &[], packets), why);
    assert!(routes.last().is_some_and(|r| r.card.is_none() && r.why.contains(why)), "{why}: {routes:?}");
}
