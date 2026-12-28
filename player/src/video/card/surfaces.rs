//! Kort som avkodar till numrerade ytor och själva läser strömmens bitar: Direct3D 11 i
//! Windows (`d3d11`) och VA-API i Linux (`vaapi`). Se docs/grafikkort.md.
//!
//! Själva anropen till systemet ligger bakom `System`, och det som kortet får fylls i av
//! `Words`. Därför går allt annat att prova på en dator utan kortet. Strömtolkningen är
//! densamma som för programvaran, som tar över när något här ger ett fel.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use super::pixels::planes;
use super::{Codec, Engine, Fault, Reply, SILENT, lists};
use super::loan::{Lend, Lent, Loan, OWN, most};
use crate::video::gpu::{INTERLACED, params};
use crate::video::{Pixels, av1, h264, hevc, vp9};

pub type Res<T> = Result<T, Fault>;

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

/// Det som kortet får om en bild, så som systemet vill ha det.
pub struct Buffers {
    pub picture: Vec<u8>,
    pub matrix: Option<Vec<u8>>,
    /// En post för varje skiva eller ruta.
    pub control: Vec<u8>,
    pub data: Vec<u8>,
}

/// Ett systems sätt att beskriva en bild. `surface` ger namnet på ytan för en
/// av strömmens bilder, eller inget när den inte finns på kortet.
pub trait Words {
    /// Hur det syns i journalen.
    const NAME: &str;
    /// Ytor utöver referenserna, så att nästa bild sällan får vänta på en.
    const SPARE: u32;
    /// Ytan får inte användas igen förrän bilden är hämtad. Annars har kortet
    /// redan lagt den åt sidan, i rätt ordning.
    const HOLDS: bool;
    fn h264(picture: &h264::Picture, refs: &[h264::RefFrame], number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers>;
    fn hevc(picture: &hevc::Picture, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers>;
    fn vp9(picture: &vp9::Coded, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers>;
    fn av1(picture: &av1::Coded, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers>;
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
    type Words: Words;
    fn name(&self) -> String;
    fn driver(&self) -> String;
    /// Så många ytor får en session ha som mest.
    fn limit(&self) -> u32 {
        u32::MAX
    }
    fn open(&self, needs: &Needs) -> Res<Self::Session>;
}

/// Den synliga delen: var den börjar, bredd och höjd.
pub type Visible = (u32, u32, u32, u32);

/// En bild som den som ritar når på kortet, när kortet är klart med den.
pub trait Shown: crate::video::Card {
    fn ready(&self) -> Res<bool>;
}

/// En avkodare med sina ytor, och `STAGES` platser för bilder som ska hämtas.
pub trait Session: Send + Sync + 'static {
    /// Systemets namn på en yta.
    fn surface(&self, slot: usize) -> u32 {
        slot as u32
    }
    /// Avkodar en bild, eller ett fält, till ytan.
    fn decode(&self, surface: usize, buffers: &Buffers) -> Res<()>;
    /// Bilden på ytan ska hämtas när den är avkodad. Ytan får inte en ny bild
    /// förrän `read` har lämnat den här.
    fn copy(&self, surface: usize, stage: usize) -> Res<()>;
    /// Lägger den synliga delen där den som ritar når den, eller säger varför den får gå
    /// genom minnet.
    fn show(&self, _surface: usize, _visible: Visible) -> Result<Arc<dyn Shown>, &'static str> {
        Err("kortet kan inte lämna ut sitt minne")
    }
    /// Lämnar bilden till `take`, eller falskt när kortet inte är klart än.
    fn read(&self, stage: usize, take: &mut dyn FnMut(Mapped)) -> Res<bool>;

    /// Kan ytorna ritas som de är? Då får sessionen fler av dem, och metoderna nedan används.
    const LENDS: bool = false;
    /// Varför ingen kan rita en bild med den synliga delen `(x, y, bredd, höjd)` just nu.
    fn hinder(&self, _visible: Visible) -> Option<&'static str> {
        Some("det går inte i det här systemet än")
    }
    /// Lämnar ut bilden på platsen när den är avkodad. Blir det `Lend::Not` hämtas den med `read`.
    fn lend(&self, _stage: usize, _visible: Visible) -> Res<Lend> {
        Ok(Lend::Not("det går inte i det här systemet än"))
    }
    /// Lämnar punkterna på en yta som är utlånad, och alltså redan avkodad.
    fn load(&self, _surface: usize, _take: &mut dyn FnMut(Mapped)) -> Res<()> {
        Err("ytan går inte att hämta".into())
    }
}

/// Så många bilder får vara på väg. Förledet släpper aldrig fram fler än åtta.
pub const STAGES: usize = 8;
/// Så länge får kortet hålla på med en bild innan vi ger upp det.
const PATIENCE: Duration = Duration::from_secs(2);

pub(in crate::video) fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

/// En bild som ska hämtas.
struct Ask {
    surface: usize,
    place: Place,
    reply: Reply,
}

/// Var bilden som ska hämtas hamnar.
enum Place {
    /// Plats för datorns minne, om inte ytan går att låna ut som den är.
    Stage(usize, Option<(Loan, Visible)>),
    Card(Arc<dyn Shown>),
}

/// Det som tråden som hämtar delar med den som avkodar.
pub(super) struct Shared<T> {
    pub session: T,
    pub needs: Needs,
    free: Mutex<Vec<usize>>,
    /// Ytor med bilder som inte är hämtade än.
    unread: Mutex<Vec<usize>>,
    /// Det som är utlånat till den som ritar.
    pub lent: Lent,
    /// Ingen vill ha bilderna längre.
    closed: AtomicBool,
}

impl<T: Session> Shared<T> {
    fn serve(&self, asks: Receiver<Ask>) {
        for Ask { surface, mut place, reply } in asks {
            let result = match &mut place {
                Place::Stage(stage, loan) => self.fetch(*stage, loan.take()),
                Place::Card(shown) => self.wait(|| shown.ready()).map(|()| Pixels::Card { owner: shown.clone(), at: (0, 0) }),
            };
            // Platsen ska vara ledig när svaret kommer, för då kan nästa bild börja.
            lock(&self.unread).retain(|&s| s != surface);
            if let Place::Stage(stage, _) = place {
                lock(&self.free).push(stage);
            }
            match result {
                // Systemen säger inte säkert hur det gick, så trasiga bilder syns
                // bara på det som förledet vet.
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
                    // Ytan är inte utlånad längre, och resten av strömmen går samma väg.
                    Lend::Not(why) => self.lent.refuse(why),
                }
            }
            self.session.read(stage, &mut |m| pixels = Some(self.planes(m)))
        })?;
        pixels.ok_or_else(|| Fault::Gone("kortet lämnade ingen bild".into()))
    }

    fn wait(&self, mut ready: impl FnMut() -> Res<bool>) -> Res<()> {
        let start = Instant::now();
        while !ready()? {
            if self.closed.load(Ordering::Relaxed) {
                return Err(Fault::Gone("strömmen är slut".into()));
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
        planes(m.luma, m.chroma, m.pitch, needs.width as usize, needs.height as usize, needs.depth > 8)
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
    /// `needs` är utan de `lent` ytor som kan vara utlånade.
    fn new(session: T, needs: Needs, lent: Lent) -> Res<Self> {
        let count = needs.surfaces as usize + lent.most;
        let shared = Arc::new(Shared { session, needs, lent, free: Mutex::new((0..STAGES).collect()), unread: Mutex::default(), closed: AtomicBool::new(false) });
        let (asks, queue) = channel();
        let thread = shared.clone();
        let reader = std::thread::Builder::new().name("grafikkort".into()).spawn(move || thread.serve(queue));
        let reader = reader.map_err(|e| Fault::Gone(format!("tråden gick inte att starta: {e}")))?;
        Ok(Self { shared, asks: Some(asks), reader: Some(reader), slots: vec![None; count], last: 0 })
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
        let (count, start) = (self.slots.len(), Instant::now());
        self.last = loop {
            let unread = lock(&self.shared.unread).clone();
            let free = (1..=count).map(|n| (self.last + n) % count).find(|&n| self.slots[n].is_none() && !unread.contains(&n) && !self.shared.lent.has(n));
            match free {
                Some(free) => break free,
                // Den som hämtar bilder lämnar snart en.
                None if !unread.is_empty() && start.elapsed() < PATIENCE => std::thread::sleep(Duration::from_millis(1)),
                None => return Err(Fault::Gone("alla ytor är upptagna".into())),
            }
        };
        self.slots[self.last] = Some(id);
        Ok(())
    }

    /// Systemets namn på ytan där bilden ligger.
    fn name(&self, id: u32) -> Option<u32> {
        self.slot(id).map(|slot| self.shared.session.surface(slot))
    }

    fn decode(&self, id: u32, buffers: &Buffers) -> Res<()> {
        let surface = self.slot(id).ok_or_else(|| Fault::Gone("bilden har ingen yta".into()))?;
        self.shared.session.decode(surface, buffers)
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
    /// Bilder som kortet har fått.
    count: u32,
    /// Bilderna ska stanna på kortet när det går, och varför den senaste inte gjorde det.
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

    /// Avkodaren för strömmen, och numret på nästa bild.
    fn prepare(&mut self, codec: Codec, depth: u8, width: u32, height: u32, refs: u32) -> Res<(&mut Current<S::Session>, u32)> {
        // Är ytorna få går de hellre till bilder som visas direkt. `take` väntar när de tar slut.
        let few = self.direct && S::Session::LENDS && self.system.limit() < refs + 1 + S::Words::SPARE + OWN + refs;
        let needs = Needs { codec, depth, width, height, surfaces: refs + 1 + if few { 2 } else { S::Words::SPARE } };
        if self.current.as_ref().is_none_or(|current| current.shared.needs != needs) {
            // Den gamla ger tillbaka sitt minne före den nya.
            self.current = None;
            let more = if self.direct && S::Session::LENDS { most(&needs, refs).min(self.system.limit().saturating_sub(needs.surfaces) as usize) } else { 0 };
            let session = |lent: usize| self.system.open(&Needs { surfaces: needs.surfaces + lent as u32, ..needs });
            let (session, lent) = match session(more) {
                Err(_) if more > 0 => (session(0)?, Lent::none("minnet på kortet räckte inte till ytorna")),
                opened => (opened?, Lent::new(more, refs)),
            };
            self.current = Some(Current::new(session, needs, lent)?);
        }
        // Noll betyder att ingen vill veta.
        self.count = self.count % 0xffff_fff0 + 1;
        let current = self.current.as_mut().ok_or("ingen avkodare")?;
        Ok((current, self.count))
    }

    /// Hämtar bilden, som är helt avkodad, eller låter den synliga delen stanna på kortet:
    /// ytan själv som ett lån, eller en kopia på kortet.
    fn fetch(&mut self, id: u32, visible: Result<Visible, &'static str>, reply: Reply) -> Res<()> {
        let current = self.current.as_ref().ok_or("ingen avkodare")?;
        let gone = |why: &str| Fault::Gone(why.into());
        let surface = current.slot(id).ok_or_else(|| gone("bilden har ingen yta"))?;
        let (session, visible) = (&current.shared.session, visible.and_then(|visible| if self.direct { Ok(visible) } else { Err("det är valt så") }));
        // En yta som lånas ut går först samma väg som de som hämtas, tills kortet är klart med den.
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
                let stage = lock(&current.shared.free).pop().ok_or_else(|| gone("för många bilder på väg"))?;
                session.copy(surface, stage)?;
                Place::Stage(stage, loan)
            }
        };
        if S::Words::HOLDS {
            lock(&current.shared.unread).push(surface);
        }
        let asks = current.asks.as_ref().ok_or_else(|| gone("tråden är slut"))?;
        asks.send(Ask { surface, place, reply }).map_err(|_| gone("tråden är slut"))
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
        self.current.as_ref().filter(|_| self.direct)?;
        Some(self.hinder.map_or("bilden visas direkt från kortet".into(), |why| format!("bilden går genom datorns minne: {why}")))
    }

    fn waiting(&self) -> usize {
        if self.direct { 8 } else { super::WAITING }
    }

    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Res<()> {
        fields.iter().try_for_each(|field| self.h264_picture(field))?;
        // Fält flätas ihop i datorns minne, så de ska dit ändå.
        let sps = &fields[0].sps;
        self.fetch(fields[0].id, if sps.frame_mbs_only { Ok(sps.visible()) } else { Err(INTERLACED) }, reply)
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
            return Err("AV1 med udda mått".into());
        }
        if (seq.max_frame_width_minus_1 + 1, seq.max_frame_height_minus_1 + 1) != (width, height) {
            return Err("AV1 med bilder i olika storlek".into());
        }
        let (current, number) = self.prepare(Codec::Av1, seq.bit_depth, width, height, 8)?;
        current.keep(|id| picture.held.iter().flatten().any(|held| held.id == id));
        current.take(picture.id)?;
        current.decode(picture.id, &S::Words::av1(picture, number, |id| current.name(id))?)?;
        self.fetch(picture.id, Ok((0, 0, width, height)), reply)
    }
}
