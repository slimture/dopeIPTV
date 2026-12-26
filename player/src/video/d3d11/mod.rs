//! Avkodning på grafikkortet i Windows, genom Direct3D 11 (D3D11VA). Se
//! docs/grafikkort.md.
//!
//! Allt utom själva anropen till Windows ligger bakom `System`, och går att
//! prova på andra datorer. Strömtolkningen är densamma som för programvaran.
//! Allt som kortet inte klarar ger ett fel här, och då tar programvaran över.
pub mod dxva;
#[cfg(windows)]
pub mod system;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use self::dxva::{Plain, Stream};
use super::card::pixels::planes;
use super::card::{Codec, Engine, Fault, Reply, lists};
use super::gpu::params;
use super::{av1, h264, hevc, vp9};

type Res<T> = Result<T, Fault>;

/// Det som en ström kräver av kortet.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Needs {
    pub codec: Codec,
    /// 8 eller 10.
    pub depth: u8,
    /// Den kodade bildens mått, alltid jämna.
    pub width: u32,
    pub height: u32,
    /// Bilder i kortets minne.
    pub surfaces: u32,
}

impl Needs {
    /// Måtten på ytorna: drivrutiner vill ha jämna block.
    pub fn room(&self) -> (u32, u32) {
        let block = if matches!(self.codec, Codec::Hevc | Codec::Av1) { 128 } else { 16 };
        (self.width.next_multiple_of(block), self.height.next_multiple_of(block))
    }
}

/// Det som kortet får om en bild, så som DXVA vill ha det.
pub struct Buffers<'a> {
    pub picture: &'a [u8],
    pub matrix: Option<&'a [u8]>,
    pub control: &'a [u8],
    pub data: &'a [u8],
}

/// En hämtad bild: var rad börjar `pitch` byte efter den förra.
pub struct Mapped<'a> {
    pub luma: &'a [u8],
    pub chroma: &'a [u8],
    pub pitch: usize,
}

/// Det som behövs av systemet.
pub trait System: Send {
    type Session: Session;
    fn name(&self) -> String;
    fn open(&self, needs: &Needs) -> Res<Self::Session>;
}

/// En avkodare med sina ytor, och `STAGES` bilder i vanligt minne.
pub trait Session: Send + Sync + 'static {
    /// Avkodar en bild, eller ett fält, till ytan.
    fn decode(&self, surface: usize, buffers: &Buffers) -> Res<()>;
    /// Ber kortet lägga ytan i vanligt minne när den är avkodad.
    fn copy(&self, surface: usize, stage: usize) -> Res<()>;
    /// Lämnar bilden till `take`, eller falskt när kortet inte är klart än.
    fn read(&self, stage: usize, take: &mut dyn FnMut(Mapped)) -> Res<bool>;
}

/// Så många bilder får vara på väg. Förledet släpper aldrig fram fler än åtta.
pub const STAGES: usize = 8;
/// Ytor utöver referenserna, så att nästa bild sällan får vänta på en.
const SPARE: u32 = 4;
/// Så länge får kortet hålla på med en bild innan vi ger upp det.
const PATIENCE: Duration = Duration::from_secs(2);

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

/// En bild som ska hämtas.
struct Ask {
    stage: usize,
    reply: Reply,
}

/// Det som tråden som hämtar delar med den som avkodar.
struct Shared<T> {
    session: T,
    needs: Needs,
    free: Mutex<Vec<usize>>,
    /// Ingen vill ha bilderna längre.
    closed: AtomicBool,
}

impl<T: Session> Shared<T> {
    fn serve(&self, asks: Receiver<Ask>) {
        for Ask { stage, reply } in asks {
            let result = self.wait(stage);
            // Platsen ska vara ledig när svaret kommer, för då kan nästa bild börja.
            lock(&self.free).push(stage);
            match result {
                // DXVA säger inte säkert hur det gick, så trasiga bilder syns
                // bara på det som förledet vet.
                Ok(pixels) => reply.done(pixels, true),
                Err(fault) => reply.fail(fault),
            }
        }
    }

    fn wait(&self, stage: usize) -> Res<super::Pixels> {
        let needs = &self.needs;
        let start = Instant::now();
        let mut pixels = None;
        loop {
            let mut take = |m: Mapped| pixels = Some(planes(m.luma, m.chroma, m.pitch, needs.width as usize, needs.height as usize, needs.depth > 8));
            if self.session.read(stage, &mut take)? {
                return pixels.ok_or_else(|| Fault::Gone("kortet lämnade ingen bild".into()));
            }
            if self.closed.load(Ordering::Relaxed) {
                return Err(Fault::Gone("strömmen är slut".into()));
            }
            if start.elapsed() > PATIENCE {
                return Err(Fault::Gone("kortet svarar inte".into()));
            }
            std::thread::sleep(Duration::from_millis(1));
        }
    }
}

struct Current<T: Session> {
    shared: Arc<Shared<T>>,
    asks: Option<Sender<Ask>>,
    reader: Option<JoinHandle<()>>,
    /// Bilden på varje yta.
    slots: Vec<Option<u32>>,
    last: usize,
}

impl<T: Session> Current<T> {
    fn new(session: T, needs: Needs) -> Res<Self> {
        let shared = Arc::new(Shared { session, needs, free: Mutex::new((0..STAGES).collect()), closed: AtomicBool::new(false) });
        let (asks, queue) = channel();
        let thread = shared.clone();
        let reader = std::thread::Builder::new().name("grafikkort".into()).spawn(move || thread.serve(queue));
        let reader = reader.map_err(|e| Fault::Gone(format!("tråden gick inte att starta: {e}")))?;
        Ok(Self { shared, asks: Some(asks), reader: Some(reader), slots: vec![None; needs.surfaces as usize], last: 0 })
    }

    fn slot(&self, id: u32) -> Option<usize> {
        self.slots.iter().position(|slot| *slot == Some(id))
    }

    /// Släpper bilderna som strömmen inte längre pekar på.
    fn keep(&mut self, ids: impl Fn(u32) -> bool) {
        for slot in &mut self.slots {
            *slot = slot.filter(|&id| ids(id));
        }
    }

    /// Ytan för en ny bild: den som varit ledig längst, så att kortet är klart med den.
    fn take(&mut self, id: u32) -> Res<()> {
        let count = self.slots.len();
        let free = (1..=count).map(|n| (self.last + n) % count).find(|&n| self.slots[n].is_none());
        self.last = free.ok_or_else(|| Fault::Gone("alla ytor är upptagna".into()))?;
        self.slots[self.last] = Some(id);
        Ok(())
    }

    fn decode(&self, id: u32, picture: &[u8], matrix: Option<&[u8]>, stream: &Stream) -> Res<()> {
        let surface = self.slot(id).ok_or_else(|| Fault::Gone("bilden har ingen yta".into()))?;
        self.shared.session.decode(surface, &Buffers { picture, matrix, control: &stream.control, data: &stream.data })
    }
}

impl<T: Session> Drop for Current<T> {
    /// Väntar in svaren på allt som är på väg.
    fn drop(&mut self) {
        self.asks = None;
        if let Some(reader) = self.reader.take() {
            let _ = reader.join();
        }
    }
}

/// Kortet, så som en avkodare använder det.
pub struct Card<S: System> {
    system: S,
    current: Option<Current<S::Session>>,
    /// Bilder som kortet har fått, för StatusReportFeedbackNumber.
    count: u32,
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
        Self { system, current: None, count: 0 }
    }

    /// Avkodaren för strömmen, och numret på nästa bild.
    fn prepare(&mut self, codec: Codec, depth: u8, width: u32, height: u32, refs: u32) -> Res<(&mut Current<S::Session>, u32)> {
        let needs = Needs { codec, depth, width, height, surfaces: refs + 1 + SPARE };
        if self.current.as_ref().is_none_or(|current| current.shared.needs != needs) {
            // Den gamla ger tillbaka sitt minne före den nya.
            self.current = None;
            self.current = Some(Current::new(self.system.open(&needs)?, needs)?);
        }
        // Noll betyder att ingen vill veta.
        self.count = self.count % 0xffff_fff0 + 1;
        let current = self.current.as_mut().ok_or("ingen avkodare")?;
        Ok((current, self.count))
    }

    /// Hämtar bilden, som är helt avkodad.
    fn fetch(&mut self, id: u32, reply: Reply) -> Res<()> {
        let current = self.current.as_ref().ok_or("ingen avkodare")?;
        let gone = |why: &str| Fault::Gone(why.into());
        let surface = current.slot(id).ok_or_else(|| gone("bilden har ingen yta"))?;
        let stage = lock(&current.shared.free).pop().ok_or_else(|| gone("för många bilder på väg"))?;
        current.shared.session.copy(surface, stage)?;
        let asks = current.asks.as_ref().ok_or_else(|| gone("tråden är slut"))?;
        asks.send(Ask { stage, reply }).map_err(|_| gone("tråden är slut"))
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
        let (info, matrix) = dxva::h264(picture, &refs, number, |id| current.slot(id))?;
        let stream = dxva::slices(picture.slices.iter().map(|s| &picture.data[s.nal.clone()]));
        current.decode(picture.id, info.bytes(), Some(matrix.bytes()), &stream)
    }
}

impl<S: System> Engine for Card<S> {
    fn name(&self) -> String {
        format!("{} (D3D11VA)", self.system.name())
    }

    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Res<()> {
        fields.iter().try_for_each(|field| self.h264_picture(field))?;
        self.fetch(fields[0].id, reply)
    }

    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Res<()> {
        let (sps, pps) = (&picture.sps, &picture.pps);
        params::hevc_profile(sps)?;
        if pps.range != Default::default() {
            return Err("HEVC med tillägg".into());
        }
        let refs = sps.ordering.last().map_or(16, |o| u32::from(o.0)).saturating_sub(1).max(1);
        let (current, number) = self.prepare(Codec::Hevc, sps.bit_depth_luma, sps.width, sps.height, refs)?;
        current.keep(|id| picture.refs.iter().any(|r| r.id == Some(id)));
        current.take(picture.id)?;
        let (info, matrix) = dxva::hevc(picture, number, |id| current.slot(id))?;
        let stream = dxva::slices(picture.slices.iter().map(|s| &picture.data[s.nal.clone()]));
        current.decode(picture.id, info.bytes(), matrix.as_ref().map(Plain::bytes), &stream)?;
        self.fetch(picture.id, reply)
    }

    fn vp9(&mut self, picture: &vp9::Coded, reply: Reply) -> Res<()> {
        let h = &picture.header;
        params::vp9_profile(h)?;
        let (current, number) = self.prepare(Codec::Vp9, h.format.depth, h.format.width as u32, h.format.height as u32, 8)?;
        current.keep(|id| picture.held.contains(&Some(id)));
        current.take(picture.id)?;
        let info = dxva::vp9(picture, number, |id| current.slot(id))?;
        current.decode(picture.id, info.bytes(), None, &dxva::whole(&picture.data))?;
        self.fetch(picture.id, reply)
    }

    fn av1(&mut self, picture: &av1::Coded, reply: Reply) -> Res<()> {
        let (h, seq) = (&picture.header, &picture.header.seq);
        params::av1_profile(seq)?;
        let (width, height) = (h.upscaled_width as u32, h.frame_height as u32);
        if width % 2 != 0 || height % 2 != 0 {
            return Err("AV1 med udda mått".into());
        }
        if (seq.max_frame_width_minus_1 + 1, seq.max_frame_height_minus_1 + 1) != (width, height) {
            return Err("AV1 med bilder i olika storlek".into());
        }
        let (current, number) = self.prepare(Codec::Av1, seq.bit_depth, width, height, 8)?;
        current.keep(|id| picture.held.iter().flatten().any(|held| held.id == id));
        current.take(picture.id)?;
        let info = dxva::av1(picture, number, |id| current.slot(id))?;
        current.decode(picture.id, info.bytes(), None, &dxva::tiles(picture)?)?;
        self.fetch(picture.id, reply)
    }
}
