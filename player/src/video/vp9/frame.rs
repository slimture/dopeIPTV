//! Avkodade bilder och minnet de ligger i.
//!
//! En bild delas mellan trådar: några skriver i den, medan andra läser
//! raderna som är färdiga åt senare bilder. Därför ligger punkterna bakom
//! råa pekare. Vem som får röra vad styrs av `Progress` här och av
//! radernas ordning i `work.rs`.
use crate::demux::ColourInfo;
use crate::video::budget::{self, Charge, Ledger};
use crate::video::{Colour, Kind, Memory, Picture, Pixels, Sampling, VideoFormat};
use std::alloc::{Layout, alloc_zeroed, dealloc, handle_alloc_error};
use std::io::Write;
use std::mem::ManuallyDrop;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, Weak};

use super::header::ColourSpace;

pub use crate::video::{Samples, View as Plane};

/// En bildpunkt: en byte för åtta bitar, annars två.
pub trait Pixel: Copy + Default + Send + Sync + 'static {
    const BYTES: usize;
    fn from_i32(value: i32) -> Self;
    fn to_i32(self) -> i32;
    /// Lägger samma tal på alla punkter i raden, som stannar vid 0 och `max`.
    fn lift(row: &mut [Self], by: i32, max: i32);
    /// `to.len()` punkter under varandra. De samlas i ett register och skrivs på en
    /// gång: annars får den som läser dem tillsammans vänta på dem.
    ///
    /// # Safety
    /// Punkterna ska gå att läsa.
    unsafe fn column(from: *const Self, stride: usize, to: &mut [Self]);
}

macro_rules! column {
    ($each:literal) => {
        #[inline(always)]
        unsafe fn column(from: *const Self, stride: usize, to: &mut [Self]) {
            for (part, to) in to.chunks_mut($each).enumerate() {
                let mut all = 0;
                for i in 0..to.len() {
                    // SAFETY: lovat av den som anropar.
                    let one = u64::from(unsafe { *from.add((part * $each + i) * stride) });
                    all |= one << (Self::BITS as usize * i);
                }
                for (i, to) in to.iter_mut().enumerate() {
                    *to = (all >> (Self::BITS as usize * i)) as Self;
                }
            }
        }
    };
}

impl Pixel for u8 {
    const BYTES: usize = 1;
    #[inline(always)]
    fn from_i32(value: i32) -> Self {
        value as u8
    }
    #[inline(always)]
    fn to_i32(self) -> i32 {
        i32::from(self)
    }
    #[inline(always)]
    fn lift(row: &mut [Self], by: i32, _: i32) {
        // En av dem är noll.
        let (up, down) = (by.clamp(0, 255) as u8, by.saturating_neg().clamp(0, 255) as u8);
        row.iter_mut().for_each(|p| *p = p.saturating_add(up).saturating_sub(down));
    }
    column!(8);
}

impl Pixel for u16 {
    const BYTES: usize = 2;
    #[inline(always)]
    fn from_i32(value: i32) -> Self {
        value as u16
    }
    #[inline(always)]
    fn to_i32(self) -> i32 {
        i32::from(self)
    }
    #[inline(always)]
    fn lift(row: &mut [Self], by: i32, max: i32) {
        // Punkterna har högst tolv bitar, så summan ryms.
        let (by, max) = (by.clamp(-max, max) as i16, max as i16);
        row.iter_mut().for_each(|p| *p = (*p as i16).wrapping_add(by).clamp(0, max) as u16);
    }
    column!(4);
}

/// Bildens form.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Format {
    pub width: usize,
    pub height: usize,
    /// Bitar per punkt.
    pub depth: u8,
    /// Log2 av hur mycket färgplanen är förminskade: 1, 1 är 4:2:0.
    pub sx: u8,
    pub sy: u8,
}

impl Format {
    pub fn plane(&self, index: usize) -> (usize, usize) {
        if index == 0 {
            (self.width, self.height)
        } else {
            (self.width.div_ceil(1 << self.sx), self.height.div_ceil(1 << self.sy))
        }
    }

    pub fn bytes(&self) -> usize {
        if self.depth > 8 { 2 } else { 1 }
    }

    /// Bredd och höjd i minnet för ett plan: hela rutor, med det som läsning och
    /// kantfilter behöver bredvid.
    fn room(&self, index: usize) -> (usize, usize, usize) {
        let (sx, sy) = if index == 0 { (0, 0) } else { (self.sx, self.sy) };
        let blocks = self.height.div_ceil(BLOCK);
        let stride = (self.width.next_multiple_of(BLOCK) >> sx).next_multiple_of(BLOCK) + PAD;
        let rows = (blocks * BLOCK) >> sy;
        (stride, rows, stride * (rows + blocks) * self.bytes() + 2 * PAD)
    }

    /// Så många byte tar en bild i minnet.
    pub fn memory(&self) -> usize {
        (0..3).map(|i| self.room(i).2).sum()
    }

    /// Går det att bygga på en bild med den formen? (8.5.2.3)
    pub fn can_use(&self, reference: &Self) -> bool {
        2 * self.width >= reference.width
            && 2 * self.height >= reference.height
            && self.width <= 16 * reference.width
            && self.height <= 16 * reference.height
    }
}

/// Rutor om 64x64 som bilden täcker.
const BLOCK: usize = 64;

/// Läsning med SIMD får gå så här långt förbi en rad.
const PAD: usize = 64;

struct Store {
    data: *mut u8,
    layout: Layout,
    /// I bildpunkter, liksom resten.
    stride: usize,
    /// Minnets höjd: hela rutor.
    rows: usize,
    width: usize,
    height: usize,
}

impl Store {
    fn new(format: &Format, index: usize) -> Self {
        let (width, height) = format.plane(index);
        let (stride, rows, bytes) = format.room(index);
        let layout = Layout::from_size_align(bytes, 64).expect("bildens storlek");
        // SAFETY: storleken är inte noll.
        let data = unsafe { alloc_zeroed(layout) };
        if data.is_null() {
            handle_alloc_error(layout);
        }
        Self { data, layout, stride, rows, width, height }
    }
}

impl Drop for Store {
    fn drop(&mut self) {
        // SAFETY: samma pekare och layout som vid allokeringen.
        unsafe { dealloc(self.data, self.layout) }
    }
}

struct Block {
    format: Format,
    planes: [Store; 3],
}

// SAFETY: minnet ägs av en i taget, och pekarna följer med ägaren.
unsafe impl Send for Block {}

/// Bildminnen att använda igen. En bild lämnar tillbaka sitt när den
/// siste som håller den släpper taget.
#[derive(Default)]
pub struct Recycler {
    spare: Mutex<Vec<Block>>,
}

/// Så många lediga minnen sparas som mest.
const SPARE: usize = 6;

impl Recycler {
    /// En bild att avkoda till. Punkterna i den är vad som helst.
    pub fn frame(self: &Arc<Self>, format: Format, lent: &Ledger) -> FrameBuf {
        let memory = {
            let mut spare = self.spare.lock().unwrap_or_else(|e| e.into_inner());
            spare.retain(|memory| memory.format == format);
            spare.pop()
        };
        let memory = memory.unwrap_or_else(|| Block { format, planes: [0, 1, 2].map(|i| Store::new(&format, i)) });
        FrameBuf {
            format,
            memory: ManuallyDrop::new(memory),
            home: Arc::downgrade(self),
            _charge: lent.charge(format.memory()),
            rows: Progress::default(),
            damaged: AtomicBool::new(false),
        }
    }

    /// Högst `most` byte ligger kvar lediga.
    pub fn shrink(&self, most: usize) {
        budget::shrink(&mut self.spare.lock().unwrap_or_else(|e| e.into_inner()), most, |memory| memory.format.memory());
    }
}

/// Hur långt något har kommit. Andra trådar kan vänta in det.
#[derive(Default)]
pub struct Progress {
    at: AtomicUsize,
    waiting: AtomicU32,
    lock: Mutex<()>,
    wake: Condvar,
}

impl Progress {
    pub fn get(&self) -> usize {
        self.at.load(Ordering::Acquire)
    }

    pub fn reach(&self, at: usize) {
        self.at.fetch_max(at, Ordering::SeqCst);
        if self.waiting.load(Ordering::SeqCst) > 0 {
            drop(self.lock.lock());
            self.wake.notify_all();
        }
    }

    #[inline(always)]
    pub fn wait(&self, at: usize) {
        if self.get() < at {
            self.wait_slow(at);
        }
    }

    #[cold]
    fn wait_slow(&self, at: usize) {
        // Oftast är det nästan klart.
        for _ in 0..200 {
            std::hint::spin_loop();
            if self.get() >= at {
                return;
            }
        }
        let mut guard = self.lock.lock().unwrap_or_else(|e| e.into_inner());
        self.waiting.fetch_add(1, Ordering::SeqCst);
        while self.at.load(Ordering::SeqCst) < at {
            guard = self.wake.wait(guard).unwrap_or_else(|e| e.into_inner());
        }
        self.waiting.fetch_sub(1, Ordering::SeqCst);
    }
}

pub struct FrameBuf {
    pub format: Format,
    memory: ManuallyDrop<Block>,
    home: Weak<Recycler>,
    _charge: Charge,
    /// Så många lumarader är färdiga, uppifrån räknat.
    rows: Progress,
    damaged: AtomicBool,
}

// SAFETY: se modulens inledning.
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

/// Ett plan som råa pekare.
#[derive(Clone, Copy)]
pub struct Raw<P> {
    pub data: *mut P,
    pub stride: usize,
    /// Minnets höjd: hela rutor.
    pub rows: usize,
    /// Bildens storlek.
    pub width: usize,
    pub height: usize,
}

impl FrameBuf {
    pub fn raw<P: Pixel>(&self, index: usize) -> Raw<P> {
        assert_eq!(P::BYTES, self.format.bytes());
        let store = &self.memory.planes[index];
        Raw {
            data: store.data.cast(),
            stride: store.stride,
            rows: store.rows,
            width: store.width,
            height: store.height,
        }
    }

    /// Raderna ner till `rows` ändras inte mer.
    pub fn publish(&self, rows: usize) {
        self.rows.reach(rows);
    }

    /// Bilden är färdig.
    pub fn finish(&self) {
        self.rows.reach(usize::MAX);
    }

    pub fn finished(&self) -> bool {
        self.rows.get() == usize::MAX
    }

    /// Väntar in raderna ovanför `rows`.
    #[inline(always)]
    pub fn wait(&self, rows: usize) {
        self.rows.wait(rows);
    }

    pub fn set_damaged(&self) {
        self.damaged.store(true, Ordering::Relaxed);
    }

    pub fn damaged(&self) -> bool {
        self.damaged.load(Ordering::Relaxed)
    }
}

impl Memory for FrameBuf {
    fn plane(&self, index: usize) -> Plane<'_> {
        self.wait(usize::MAX);
        let store = &self.memory.planes[index];
        let count = (store.height - 1) * store.stride + store.width;
        // SAFETY: bilden är färdig, så ingen skriver i den.
        let samples = unsafe {
            if self.format.bytes() == 1 {
                Samples::U8(std::slice::from_raw_parts(store.data, count))
            } else {
                Samples::U16(std::slice::from_raw_parts(store.data.cast(), count))
            }
        };
        Plane { samples, stride: store.stride, width: store.width, height: store.height }
    }
}

/// En bild att visa. Den kan visas flera gånger.
#[derive(Clone)]
pub struct Frame {
    pub(crate) buf: Arc<FrameBuf>,
    /// I 90 kHz, från paketet som visade bilden.
    pub pts: Option<u64>,
    /// En nyckelbild: här går det att börja.
    pub key: bool,
    /// Något var fel i den, eller i en bild den bygger på.
    pub damaged: bool,
    /// Storleken bilden är tänkt att visas i.
    pub render: (u32, u32),
    pub colour: ColourSpace,
    /// Hela skalan används, inte bara 16 till 235.
    pub full_range: bool,
    /// Det filen säger om färgerna, från `Decoder::described`.
    pub described: Option<ColourInfo>,
}

/// Det som bilden säger om hur den ska visas, utan punkterna.
pub struct Look {
    pub format: Format,
    pub render: (u32, u32),
    pub colour: ColourSpace,
    pub full_range: bool,
    pub described: Option<ColourInfo>,
}

impl Look {
    /// Allt som är känt om färgerna. VP9 säger själv bara matris och
    /// skala; PQ, HLG och ljusstyrkor står i filen.
    fn colour_info(&self) -> ColourInfo {
        let mut info = self.described.unwrap_or_default();
        if self.colour.matrix() != 2 {
            info.matrix = self.colour.matrix();
        }
        info.full_range = Some(self.full_range);
        info
    }

    /// Bilden för spelaren. Takten är okänd.
    pub fn picture(&self, pixels: Pixels, pts: Option<u64>, key: bool, damaged: bool) -> Picture {
        let format = self.format;
        let (width, height) = (format.width, format.height);
        let render = (self.render.0 as usize, self.render.1 as usize);
        let aspect = if render == (width, height) || render.0 == 0 || render.1 == 0 { (0, 0) } else { self.render };
        let sampling = match (format.sx, format.sy) {
            (0, 0) => Sampling::C444,
            (1, 0) => Sampling::C422,
            _ => Sampling::C420,
        };
        let depth = (format.depth, format.depth);
        Picture {
            format: VideoFormat { width, height, aspect, rate: (0, 1), progressive: true, sampling, depth, colour: Colour::new(self.colour_info(), 0) },
            kind: if key { Kind::I } else { Kind::P },
            pixels,
            pts,
            progressive: true,
            top_first: false,
            repeat_first: false,
            damaged,
            dolby: None,
        }
    }
}

impl Frame {
    fn look(&self) -> Look {
        Look { format: self.format(), render: self.render, colour: self.colour, full_range: self.full_range, described: self.described }
    }

    pub fn picture(&self) -> Picture {
        self.look().picture(Pixels::Memory { owner: self.buf.clone(), at: (0, 0) }, self.pts, self.key, self.damaged)
    }

    /// Allt som är känt om färgerna.
    pub fn colour_info(&self) -> ColourInfo {
        self.look().colour_info()
    }

    pub fn format(&self) -> Format {
        self.buf.format
    }

    /// Plan 0 är luma, 1 är Cb och 2 är Cr.
    pub fn plane(&self, index: usize) -> Plane<'_> {
        self.buf.plane(index)
    }

    /// Rad för rad, plan för plan, med två byte per punkt (låg byte
    /// först) när den har mer än åtta bitar.
    pub fn write(&self, out: &mut impl Write) -> std::io::Result<()> {
        let mut line = Vec::new();
        for index in 0..3 {
            let plane = self.plane(index);
            for y in 0..plane.height {
                let row = y * plane.stride..y * plane.stride + plane.width;
                match plane.samples {
                    Samples::U8(samples) => out.write_all(&samples[row])?,
                    Samples::U16(samples) => {
                        line.clear();
                        line.extend(samples[row].iter().flat_map(|s| s.to_le_bytes()));
                        out.write_all(&line)?;
                    }
                }
            }
        }
        Ok(())
    }
}
