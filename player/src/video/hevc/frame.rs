//! Avkodade bilder och minnet de ligger i.
//!
//! En bild som avkodas delas mellan trådar: tråden som avkodar skriver, och
//! trådar som avkodar senare bilder läser raderna som är färdiga. Därför
//! ligger punkterna bakom råa pekare. Ordningen hålls av `Progress`: ingen
//! läser en rad innan den är utlämnad, och ingen skriver i den efteråt.
use std::alloc::{Layout, alloc_zeroed, dealloc, handle_alloc_error};
use std::io::Write;
use std::mem::ManuallyDrop;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, Weak};

use super::picture::{Colour, Kind, Shown, Trust};
use super::sei::PicTiming;
use crate::demux::{ColourInfo, Mastering};
use crate::video::budget::{self, Charge, Ledger};
use crate::video::{self as shared, Memory as Owner, Pixels, Sampling};

pub use crate::video::{Samples, View as Plane};

/// Talen som interpolationen räknar i (8.5.3.3.3).
pub trait Wide: Copy + Default {
    fn from_tap(tap: i8) -> Self;
    /// self + tap * sample
    fn mul_add(self, tap: Self, sample: Self) -> Self;
    /// self >> shift, som ryms i 16 bitar.
    fn narrow(self, shift: u32) -> i16;
}

impl Wide for i16 {
    #[inline(always)]
    fn from_tap(tap: i8) -> Self {
        i16::from(tap)
    }
    #[inline(always)]
    fn mul_add(self, tap: Self, sample: Self) -> Self {
        self.wrapping_add(tap.wrapping_mul(sample))
    }
    #[inline(always)]
    fn narrow(self, shift: u32) -> i16 {
        self >> shift
    }
}

impl Wide for i32 {
    #[inline(always)]
    fn from_tap(tap: i8) -> Self {
        i32::from(tap)
    }
    #[inline(always)]
    fn mul_add(self, tap: Self, sample: Self) -> Self {
        self + tap * sample
    }
    #[inline(always)]
    fn narrow(self, shift: u32) -> i16 {
        (self >> shift) as i16
    }
}

/// En bildpunkt: en byte upp till åtta bitar, annars två.
pub trait Pixel: Copy + Default + PartialEq + Send + Sync + 'static {
    const BYTES: usize;
    /// Summan av åtta punkter gånger filtrets koefficienter ryms i 16
    /// bitar när punkterna har åtta.
    type Sum: Wide;
    /// Värdet ska redan ligga inom bitdjupet.
    fn from_i32(value: i32) -> Self;
    fn to_i32(self) -> i32;
    fn to_sum(self) -> Self::Sum;
    /// Punkterna som byte, när de är det.
    fn bytes(from: &[Self]) -> Option<&[u8]>;
    fn bytes_mut(from: &mut [Self]) -> Option<&mut [u8]>;
}

impl Pixel for u8 {
    const BYTES: usize = 1;
    type Sum = i16;
    #[inline(always)]
    fn from_i32(value: i32) -> Self {
        value as u8
    }
    #[inline(always)]
    fn to_i32(self) -> i32 {
        i32::from(self)
    }
    #[inline(always)]
    fn to_sum(self) -> i16 {
        i16::from(self)
    }
    #[inline(always)]
    fn bytes(from: &[Self]) -> Option<&[u8]> {
        Some(from)
    }
    #[inline(always)]
    fn bytes_mut(from: &mut [Self]) -> Option<&mut [u8]> {
        Some(from)
    }
}

impl Pixel for u16 {
    const BYTES: usize = 2;
    type Sum = i32;
    #[inline(always)]
    fn from_i32(value: i32) -> Self {
        value as u16
    }
    #[inline(always)]
    fn to_i32(self) -> i32 {
        i32::from(self)
    }
    #[inline(always)]
    fn to_sum(self) -> i32 {
        i32::from(self)
    }
    #[inline(always)]
    fn bytes(_: &[Self]) -> Option<&[u8]> {
        None
    }
    #[inline(always)]
    fn bytes_mut(_: &mut [Self]) -> Option<&mut [u8]> {
        None
    }
}

/// Rörelsen i en ruta om 16x16, sparad åt senare bilder (8.5.3.2.9).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(super) struct ColMv {
    pub mv: [[i16; 2]; 2],
    /// Bildordningen för bilden som varje lista pekade på.
    pub poc: [i32; 2],
    /// Bit 0 och 1: listan används. Bit 2 och 3: den pekade på en lång referens.
    pub flags: u8,
}

/// Bildens form: det som måste stämma för att en bild ska gå att bygga på.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Format {
    /// Kodad storlek i lumapunkter, före beskärning.
    pub width: usize,
    pub height: usize,
    /// chroma_format_idc: 0 är svartvitt, 1 är 4:2:0, 2 är 4:2:2 och 3 är 4:4:4.
    pub chroma: u8,
    pub depth_luma: u8,
    pub depth_chroma: u8,
}

impl Format {
    /// Log2 av hur mycket färgplanen är förminskade, vågrätt och lodrätt.
    pub fn shift(&self) -> (usize, usize) {
        match self.chroma {
            1 => (1, 1),
            2 => (1, 0),
            _ => (0, 0),
        }
    }

    /// Byte per bildpunkt i minnet.
    pub fn bytes(&self) -> usize {
        if self.depth_luma > 8 || self.depth_chroma > 8 { 2 } else { 1 }
    }

    /// Storleken på plan `index`.
    pub fn plane(&self, index: usize) -> (usize, usize) {
        let (sx, sy) = self.shift();
        match (index, self.chroma) {
            (0, _) => (self.width, self.height),
            (_, 0) => (0, 0),
            _ => (self.width >> sx, self.height >> sy),
        }
    }

    /// Så många byte tar en bild i minnet, med rörelsen.
    pub fn memory(&self) -> usize {
        let planes: usize = [0, 1, 2].map(|i| self.plane(i)).iter().map(|(w, h)| w.next_multiple_of(32) * h * self.bytes()).sum();
        planes + self.width.div_ceil(16) * self.height.div_ceil(16) * size_of::<ColMv>()
    }
}

struct Store {
    data: *mut u8,
    /// I bildpunkter.
    stride: usize,
    width: usize,
    height: usize,
}

/// Planen i en enda följd, så lång att systemet kan ge stora sidor.
struct Block {
    data: *mut u8,
    layout: Layout,
}

impl Block {
    fn new(sizes: [usize; 3]) -> (Self, [*mut u8; 3]) {
        let sizes = sizes.map(|size| size.next_multiple_of(64));
        let layout = Layout::from_size_align(sizes.iter().sum::<usize>().max(64), 64).expect("bildens storlek");
        // SAFETY: storleken är inte noll.
        let data = unsafe { alloc_zeroed(layout) };
        if data.is_null() {
            handle_alloc_error(layout);
        }
        // SAFETY: planen ryms efter varandra.
        let planes = [0, sizes[0], sizes[0] + sizes[1]].map(|at| unsafe { data.add(at) });
        (Self { data, layout }, planes)
    }
}

impl Drop for Block {
    fn drop(&mut self) {
        // SAFETY: samma pekare och layout som vid allokeringen.
        unsafe { dealloc(self.data, self.layout) }
    }
}

/// Hur långt en bild har hunnit, för dem som bygger på den.
struct Progress {
    rows: AtomicUsize,
    lock: Mutex<()>,
    wake: Condvar,
}

/// Minnet under en bild: punkterna och rörelsen.
struct Memory {
    format: Format,
    planes: [Store; 3],
    _block: Block,
    col: Box<[std::cell::UnsafeCell<ColMv>]>,
}

// SAFETY: minnet ägs av en i taget, och pekarna följer med ägaren.
unsafe impl Send for Memory {}

impl Memory {
    fn new(format: Format) -> Self {
        let bytes = format.bytes();
        let size = |i| format.plane(i);
        let (block, data) = Block::new([0, 1, 2].map(|i| size(i).0.next_multiple_of(32) * size(i).1 * bytes));
        let planes = [0, 1, 2].map(|i| Store { data: data[i], stride: size(i).0.next_multiple_of(32), width: size(i).0, height: size(i).1 });
        let col = (0..format.width.div_ceil(16) * format.height.div_ceil(16)).map(|_| Default::default()).collect();
        Self { format, planes, _block: block, col }
    }
}

/// Bildminnen som går att använda igen. En bild lämnar tillbaka sitt
/// minne när den siste som håller den släpper taget.
#[derive(Default)]
pub(super) struct Recycler {
    spare: Mutex<Vec<Memory>>,
}

/// Så många lediga minnen sparas som mest.
const SPARE: usize = 8;

impl Recycler {
    /// En bild att avkoda till. Punkterna i den är vad som helst.
    pub fn frame(self: &Arc<Self>, format: Format, lent: &Ledger) -> FrameBuf {
        let memory = {
            let mut spare = self.spare.lock().unwrap_or_else(|e| e.into_inner());
            // Efter ett byte av format är de gamla minnena till ingen nytta.
            spare.retain(|memory| memory.format == format);
            spare.pop()
        };
        FrameBuf::with(memory.unwrap_or_else(|| Memory::new(format)), Arc::downgrade(self), lent)
    }

    /// Högst `most` byte ligger kvar lediga.
    pub fn shrink(&self, most: usize) {
        budget::shrink(&mut self.spare.lock().unwrap_or_else(|e| e.into_inner()), most, |memory| memory.format.memory());
    }
}

pub(super) struct FrameBuf {
    pub format: Format,
    memory: ManuallyDrop<Memory>,
    home: Weak<Recycler>,
    _charge: Charge,
    /// Antal rutor om 16x16 på bredden.
    pub col_width: usize,
    progress: Progress,
    /// Avkodaren fann fel i bilden, eller fick fylla i delar av den.
    damaged: AtomicBool,
    /// Bilden bygger på något skadat.
    inherited: AtomicBool,
}

// SAFETY: se modulens inledning. Allt som delas är antingen oföränderligt,
// atomärt, eller skyddat av ordningen i `Progress`.
unsafe impl Send for FrameBuf {}
unsafe impl Sync for FrameBuf {}

impl Drop for FrameBuf {
    fn drop(&mut self) {
        // SAFETY: minnet tas bara här, och ingen använder bilden efteråt.
        let memory = unsafe { ManuallyDrop::take(&mut self.memory) };
        if let Some(home) = self.home.upgrade() {
            let mut spare = home.spare.lock().unwrap_or_else(|e| e.into_inner());
            if spare.len() < SPARE {
                spare.push(memory);
            }
        }
    }
}

impl Owner for FrameBuf {
    fn plane(&self, index: usize) -> Plane<'_> {
        self.view(index)
    }
}

impl FrameBuf {
    fn with(memory: Memory, home: Weak<Recycler>, lent: &Ledger) -> Self {
        let format = memory.format;
        let progress = Progress { rows: AtomicUsize::new(0), lock: Mutex::new(()), wake: Condvar::new() };
        let col_width = format.width.div_ceil(16);
        Self { format, memory: ManuallyDrop::new(memory), home, _charge: lent.charge(format.memory()), col_width, progress, damaged: AtomicBool::new(false), inherited: AtomicBool::new(false) }
    }

    /// En grå bild utan rörelse, att bygga på när den rätta saknas (8.3.3.2).
    pub fn grey(format: Format, lent: &Ledger) -> Self {
        let frame = Self::with(Memory::new(format), Weak::new(), lent);
        for (index, store) in frame.memory.planes.iter().enumerate() {
            let depth = if index == 0 { format.depth_luma } else { format.depth_chroma };
            let value = 1u16 << (depth - 1);
            let count = store.stride * store.height;
            // SAFETY: ingen annan har bilden än, och minnet rymmer `count` punkter.
            unsafe {
                if format.bytes() == 1 {
                    std::slice::from_raw_parts_mut(store.data, count).fill(value as u8);
                } else {
                    std::slice::from_raw_parts_mut(store.data.cast::<u16>(), count).fill(value);
                }
            }
        }
        frame.damaged.store(true, Ordering::Relaxed);
        frame.finish();
        frame
    }

    /// Ett plan att skriva i.
    ///
    /// # Safety
    /// Bara tråden som avkodar bilden får hålla skrivbara plan, och den får
    /// inte röra rader som redan är utlämnade med `publish`.
    pub unsafe fn plane_mut<P: Pixel>(&self, index: usize) -> PlaneMut<'_, P> {
        assert_eq!(P::BYTES, self.format.bytes());
        let store = &self.memory.planes[index];
        let shift = if index == 0 { 0 } else { self.format.shift().1 };
        PlaneMut { data: store.data.cast(), stride: store.stride, width: store.width, height: store.height, published: &self.progress.rows, shift }
    }

    /// Ett plan att läsa. Den som läser väntar först in raderna med `wait`.
    pub fn plane<P: Pixel>(&self, index: usize) -> PlaneRef<'_, P> {
        assert_eq!(P::BYTES, self.format.bytes());
        let store = &self.memory.planes[index];
        let shift = if index == 0 { 0 } else { self.format.shift().1 };
        PlaneRef { data: store.data.cast(), stride: store.stride, width: store.width, height: store.height, published: &self.progress.rows, shift }
    }

    /// Så många lumarader är färdiga, uppifrån räknat.
    pub fn publish(&self, rows: usize) {
        if rows > self.progress.rows.load(Ordering::Relaxed) {
            self.progress.rows.store(rows, Ordering::Release);
            drop(self.progress.lock.lock());
            self.progress.wake.notify_all();
        }
    }

    /// Bilden är färdig: alla rader, och det som sägs om den.
    pub fn finish(&self) {
        self.publish(usize::MAX);
    }

    pub fn finished(&self) -> bool {
        self.progress.rows.load(Ordering::Acquire) == usize::MAX
    }

    /// Väntar tills de `rows` översta lumaraderna är färdiga.
    #[inline]
    pub fn wait(&self, rows: usize) {
        if self.progress.rows.load(Ordering::Acquire) < rows {
            self.wait_slow(rows);
        }
    }

    #[cold]
    fn wait_slow(&self, rows: usize) {
        let mut guard = self.progress.lock.lock().unwrap_or_else(|e| e.into_inner());
        while self.progress.rows.load(Ordering::Acquire) < rows {
            guard = self.progress.wake.wait(guard).unwrap_or_else(|e| e.into_inner());
        }
    }

    pub fn set_damaged(&self) {
        self.damaged.store(true, Ordering::Relaxed);
    }

    pub fn inherit(&self) {
        self.inherited.store(true, Ordering::Relaxed);
    }

    pub fn damaged(&self) -> bool {
        self.torn() || self.inherited.load(Ordering::Relaxed)
    }

    /// Något fattas i bilden själv, och inte bara i dem den bygger på.
    pub fn torn(&self) -> bool {
        self.damaged.load(Ordering::Relaxed)
    }

    /// Ett plan av en färdig bild.
    pub fn view(&self, index: usize) -> Plane<'_> {
        assert!(self.finished());
        self.samples(index)
    }

    /// Ett plan där alla rader är utlämnade, fast bilden inte behöver
    /// vara färdig i övrigt.
    pub fn samples(&self, index: usize) -> Plane<'_> {
        let store = &self.memory.planes[index];
        let count = if store.height == 0 { 0 } else { (store.height - 1) * store.stride + store.width };
        // SAFETY: raderna är utlämnade, så ingen skriver i dem.
        let samples = unsafe {
            if self.format.bytes() == 1 {
                Samples::U8(std::slice::from_raw_parts(store.data, count))
            } else {
                Samples::U16(std::slice::from_raw_parts(store.data.cast(), count))
            }
        };
        Plane { samples, stride: store.stride, width: store.width, height: store.height }
    }

    /// Sparar rörelsen för en ruta om 16x16. Bara den avkodande tråden.
    pub fn set_col(&self, index: usize, value: ColMv) {
        // SAFETY: rutan hör till rader som inte är utlämnade än.
        unsafe { *self.memory.col[index].get() = value }
    }

    /// Läser rörelsen i en ruta, efter att raderna är inväntade.
    pub fn col(&self, index: usize) -> ColMv {
        let rows = ((index / self.col_width + 1) * 16).min(self.format.height);
        debug_assert!(self.progress.rows.load(Ordering::Acquire) >= rows, "raderna är inte utlämnade");
        // SAFETY: ingen skriver i utlämnade rader.
        unsafe { *self.memory.col[index].get() }
    }
}

/// Ett plan i en bild som avkodas.
pub(super) struct PlaneMut<'a, P> {
    data: *mut P,
    pub stride: usize,
    pub width: usize,
    pub height: usize,
    /// Bildens utlämnade lumarader, och hur många lumarader en rad här
    /// motsvarar, som skift.
    published: &'a AtomicUsize,
    shift: usize,
}

impl<P: Pixel> PlaneMut<'_, P> {
    /// Raderna från `y` och `count` rader framåt, som ett stycke där varje
    /// rad är `stride` lång utom den sista.
    #[inline(always)]
    pub fn rows_mut(&mut self, y: usize, count: usize) -> &mut [P] {
        assert!(count > 0 && y + count <= self.height);
        debug_assert!(self.published.load(Ordering::Relaxed) <= y << self.shift, "raderna är redan utlämnade");
        // SAFETY: inom planet, och `&mut self` hindrar två stycken samtidigt.
        unsafe { std::slice::from_raw_parts_mut(self.data.add(y * self.stride), (count - 1) * self.stride + self.width) }
    }

    #[inline(always)]
    pub fn rows(&self, y: usize, count: usize) -> &[P] {
        assert!(count > 0 && y + count <= self.height);
        // SAFETY: inom planet.
        unsafe { std::slice::from_raw_parts(self.data.add(y * self.stride), (count - 1) * self.stride + self.width) }
    }

    #[inline(always)]
    pub fn row(&self, y: usize) -> &[P] {
        self.rows(y, 1)
    }

    #[inline(always)]
    pub fn get(&self, x: usize, y: usize) -> P {
        assert!(x < self.width && y < self.height);
        // SAFETY: inom planet.
        unsafe { *self.data.add(y * self.stride + x) }
    }
}

/// Ett plan i en bild som andra bygger på.
#[derive(Clone, Copy)]
pub(super) struct PlaneRef<'a, P> {
    data: *const P,
    pub stride: usize,
    pub width: usize,
    pub height: usize,
    /// Bildens utlämnade lumarader, och hur många lumarader en rad här
    /// motsvarar, som skift.
    published: &'a AtomicUsize,
    shift: usize,
}

impl<'a, P: Pixel> PlaneRef<'a, P> {
    #[inline(always)]
    pub fn rows(&self, y: usize, count: usize) -> &'a [P] {
        assert!(count > 0 && y + count <= self.height);
        debug_assert!(self.published.load(Ordering::Acquire) >= (y + count) << self.shift, "raderna är inte utlämnade");
        // SAFETY: inom planet, och raderna är utlämnade.
        unsafe { std::slice::from_raw_parts(self.data.add(y * self.stride), (count - 1) * self.stride + self.width) }
    }

    #[inline(always)]
    pub fn row(&self, y: usize) -> &'a [P] {
        self.rows(y, 1)
    }
}

/// En färdig bild. Planen kan vara större än det som ska visas, se `crop`.
#[derive(Clone)]
pub struct Frame {
    buf: Arc<FrameBuf>,
    /// I 90 kHz.
    pub pts: Option<u64>,
    pub poc: i32,
    pub kind: Kind,
    /// IRAP-bild eller återhämtningspunkt: här går det att börja.
    pub key: bool,
    /// Hur säker bilden är enligt strömmen: vad som har gått förlorat.
    pub trust: Trust,
    /// Avkodaren fann fel i bilden eller i någon den bygger på, eller så
    /// stämde inte bildens kontrollsumma.
    pub damaged: bool,
    /// Felet är bildens eget, och inte bara ärvt.
    pub torn: bool,
    /// Det som ska visas: x, y, bredd och höjd i lumapunkter.
    pub crop: (usize, usize, usize, usize),
    pub colour: Colour,
    pub pic_timing: Option<PicTiming>,
    /// Bilder per sekund som bråk, om strömmen säger det.
    pub rate: Option<(u32, u32)>,
    /// Bildpunkternas form som bråk, om strömmen säger det.
    pub aspect: Option<(u32, u32)>,
    /// Strömmen säger att källan har radsprång: fälten ligger var för
    /// sig, eller två och två i varje bild.
    pub interlaced: bool,
}

pub(in crate::video) struct FrameInfo {
    pub pts: Option<u64>,
    pub poc: i32,
    pub kind: Kind,
    pub key: bool,
    pub trust: Trust,
    pub crop: (usize, usize, usize, usize),
    pub colour: Colour,
    pub pic_timing: Option<PicTiming>,
    pub rate: Option<(u32, u32)>,
    pub aspect: Option<(u32, u32)>,
    pub interlaced: bool,
}

impl FrameInfo {
    pub fn new(shown: &Shown) -> Self {
        let sps = &shown.sps;
        let (x, y, w, h) = sps.visible();
        let aspect = sps.vui.as_ref().filter(|vui| vui.aspect_ratio_info_present && vui.sar.0 != 0 && vui.sar.1 != 0);
        Self {
            pts: shown.pts,
            poc: shown.poc,
            kind: shown.kind,
            key: shown.key,
            trust: shown.trust,
            crop: (x as usize, y as usize, w as usize, h as usize),
            colour: shown.colour.clone(),
            pic_timing: shown.pic_timing,
            rate: sps.frame_rate(),
            aspect: aspect.map(|vui| (u32::from(vui.sar.0), u32::from(vui.sar.1))),
            interlaced: sps.vui.as_ref().is_some_and(|vui| vui.field_seq) || (sps.ptl.interlaced_source && !sps.ptl.progressive_source),
        }
    }

    /// Är bilden ett ensamt fält, och i så fall det övre? Så är det när
    /// strömmen lagrar fälten var för sig (tabell D.2).
    pub fn field(&self) -> Option<bool> {
        match self.pic_timing?.pic_struct {
            1 | 9 | 11 => Some(true),
            2 | 10 | 12 => Some(false),
            _ => None,
        }
    }

    /// Bilder per sekund som bråk. Säger strömmen inget är det 25 bilder,
    /// eller 50 fält.
    pub fn pace(&self) -> (u32, u32) {
        self.rate.unwrap_or(if self.field().is_some() { (50, 1) } else { (25, 1) })
    }

    /// Det strömmen säger om färgerna.
    pub fn colour_info(&self) -> ColourInfo {
        let colour = &self.colour;
        let silent = (colour.primaries, colour.matrix, colour.full_range) == (2, 2, false);
        ColourInfo {
            primaries: colour.primaries,
            transfer: colour.transfer(),
            matrix: colour.matrix,
            full_range: (!silent).then_some(colour.full_range),
            mastering: colour.mastering_display.map(|m| {
                let [green, blue, red] = m.primaries;
                Mastering { primaries: [red, green, blue], white: m.white_point, brightest: m.max_luminance, darkest: m.min_luminance }
            }),
            light: colour.content_light.map(|l| (l.max_content_light_level, l.max_pic_average_light_level)),
        }
    }

    /// Bilden så som spelaren använder den. `pixels` får veta var i den kodade
    /// bilden den synliga delen börjar.
    pub fn picture(&self, format: Format, pixels: impl FnOnce((usize, usize)) -> Pixels, damaged: bool, file: Option<ColourInfo>) -> shared::Picture {
        let (x, y, width, height) = self.crop;
        let aspect = self.aspect.filter(|sar| sar.0 > 0 && sar.1 > 0).map_or((0, 0), |sar| {
            let (a, b) = (width as u64 * u64::from(sar.0), height as u64 * u64::from(sar.1));
            let common = gcd(a, b).max(1);
            ((a / common) as u32, (b / common) as u32)
        });
        let sampling = match format.chroma {
            0 => Sampling::Mono,
            1 => Sampling::C420,
            2 => Sampling::C422,
            _ => Sampling::C444,
        };
        let place = self.colour.chroma_loc.map_or(0, |loc| loc.0);
        let colour = shared::Colour::new(self.colour_info().or(file), place);
        let told = self.colour.dolby.as_ref();
        let colour = shared::Colour { vision: told.map(|t| t.vision), ..colour };
        let dolby = told.and_then(|t| t.dolby.clone()).filter(|_| sampling != Sampling::Mono);
        let structure = self.pic_timing.map(|timing| timing.pic_struct);
        shared::Picture {
            format: shared::VideoFormat {
                width,
                height,
                aspect,
                rate: self.pace(),
                progressive: !self.interlaced,
                sampling,
                depth: (format.depth_luma, format.depth_chroma),
                colour: dolby.as_ref().map_or(colour, |d| d.colour(colour)),
            },
            kind: match self.kind {
                Kind::I => shared::Kind::I,
                Kind::P => shared::Kind::P,
                Kind::B => shared::Kind::B,
            },
            pixels: pixels((x, y)),
            pts: self.pts,
            // Två fält i samma bild, det övre först om inget annat sägs.
            progressive: !matches!(structure, Some(3..=6)),
            top_first: !matches!(structure, Some(4 | 6)),
            repeat_first: matches!(structure, Some(5 | 6)),
            damaged,
            dolby,
        }
    }
}

fn gcd(a: u64, b: u64) -> u64 {
    if b == 0 { a } else { gcd(b, a % b) }
}

impl Frame {
    /// Bilden ska vara färdig.
    pub(super) fn new(buf: Arc<FrameBuf>, info: FrameInfo) -> Self {
        debug_assert!(buf.finished());
        let (damaged, torn) = (buf.damaged(), buf.torn());
        Self {
            buf,
            pts: info.pts,
            poc: info.poc,
            kind: info.kind,
            key: info.key,
            trust: info.trust,
            damaged,
            torn,
            crop: info.crop,
            colour: info.colour,
            pic_timing: info.pic_timing,
            rate: info.rate,
            aspect: info.aspect,
            interlaced: info.interlaced,
        }
    }

    fn info(&self) -> FrameInfo {
        FrameInfo {
            pts: self.pts,
            poc: self.poc,
            kind: self.kind,
            key: self.key,
            trust: self.trust,
            crop: self.crop,
            colour: self.colour.clone(),
            pic_timing: self.pic_timing,
            rate: self.rate,
            aspect: self.aspect,
            interlaced: self.interlaced,
        }
    }

    /// Är bilden ett ensamt fält, och i så fall det övre? Så är det när
    /// strömmen lagrar fälten var för sig (tabell D.2).
    pub fn field(&self) -> Option<bool> {
        self.info().field()
    }

    /// Bilder per sekund som bråk. Säger strömmen inget är det 25 bilder,
    /// eller 50 fält.
    pub fn pace(&self) -> (u32, u32) {
        self.info().pace()
    }

    /// Det strömmen säger om färgerna.
    pub fn colour_info(&self) -> ColourInfo {
        self.info().colour_info()
    }

    /// Bilden så som spelaren använder den: bara den synliga delen, i samma
    /// minne. Ett ensamt fält blir en bild med halva höjden.
    pub fn picture(&self) -> shared::Picture {
        self.described(None)
    }

    /// Samma, med det som filen säger om färgerna när strömmen inget säger.
    pub fn described(&self, file: Option<ColourInfo>) -> shared::Picture {
        let owner = self.buf.clone();
        self.info().picture(self.buf.format, |at| Pixels::Memory { owner, at }, self.damaged, file)
    }

    pub fn format(&self) -> Format {
        self.buf.format
    }

    /// Plan 0 är luma, 1 är Cb och 2 är Cr. Svartvita bilder har tomma färgplan.
    pub fn plane(&self, index: usize) -> Plane<'_> {
        self.buf.view(index)
    }

    pub(super) fn buf(&self) -> &FrameBuf {
        &self.buf
    }

    /// Skriver bilden rad för rad, plan för plan, med två byte per punkt
    /// (låg byte först) när den har mer än åtta bitar. `crop` väljer mellan
    /// det som ska visas och hela den kodade bilden.
    pub fn write(&self, out: &mut impl Write, crop: bool) -> std::io::Result<()> {
        let format = self.buf.format;
        let (sx, sy) = format.shift();
        let mut line = Vec::new();
        for index in 0..3 {
            let plane = self.plane(index);
            if plane.height == 0 {
                continue;
            }
            let (x, y, w, h) = match (crop, index) {
                (false, _) => (0, 0, plane.width, plane.height),
                (true, 0) => self.crop,
                (true, _) => {
                    let (x, y, w, h) = self.crop;
                    (x >> sx, y >> sy, (x + w).div_ceil(1 << sx) - (x >> sx), (y + h).div_ceil(1 << sy) - (y >> sy))
                }
            };
            for row in y..y + h {
                let at = row * plane.stride + x;
                match plane.samples {
                    Samples::U8(samples) => out.write_all(&samples[at..at + w])?,
                    Samples::U16(samples) => {
                        line.clear();
                        line.extend(samples[at..at + w].iter().flat_map(|s| s.to_le_bytes()));
                        out.write_all(&line)?;
                    }
                }
            }
        }
        Ok(())
    }
}
