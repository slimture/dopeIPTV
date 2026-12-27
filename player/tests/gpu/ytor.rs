//! Kort på låtsas, för de system där kortet avkodar till numrerade ytor: Direct3D 11
//! (`dxva.rs`) och VA-API (`va.rs`). Bilderna byggs av det som systemet skulle få och
//! avkodas av vår programvara. Varje prov körs för båda.
use super::strom::{Decoded, Soft};
use crate::common::{Seen, play, same};
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::video::card::surfaces::{Buffers, Card, Mapped, Needs, STAGES, Session, System, Words};
use dopeplayer::video::card::{Choice, Engine, Fault, Maker, Reply, Route};
use dopeplayer::video::d3d11::dxva::Dxva;
use dopeplayer::video::vaapi::params::Va;
use dopeplayer::video::{av1, h264, hevc, vp9};
use std::collections::HashSet;
use std::marker::PhantomData;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

pub type Res<T> = Result<T, String>;

/// Vad som går fel, och vid vilken gång i ordningen.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fail {
    Open,
    Decode,
    Copy,
    Read,
    Hang,
}

/// Hur ett låtsaskort är.
#[derive(Debug, Clone, Copy, Default)]
pub struct Setup {
    /// Extra byte efter var rad.
    pub gap: usize,
    /// Så många gånger är bilden inte klar när någon frågar.
    pub late: usize,
    pub fail: Option<(Fail, usize)>,
}

pub fn setups() -> Vec<Setup> {
    vec![Setup::default(), Setup { gap: 112, late: 2, fail: None }]
}

/// Bilden som just nu lämnas till kortet, så som strömmen beskriver den.
enum Truth {
    H264(Box<h264::Picture>),
    Hevc(Box<hevc::Picture>),
    Vp9(Box<vp9::Coded>),
    Av1(Box<av1::Coded>),
}

#[derive(Default)]
pub struct World {
    setup: Setup,
    /// Bilderna i den ordning de kommer: två när de är fält.
    truth: Mutex<Vec<Truth>>,
    pub wrong: Mutex<Vec<String>>,
    pub decoded: AtomicUsize,
    alive: AtomicUsize,
    copies: AtomicUsize,
    reads: AtomicUsize,
}

impl World {
    fn fails(&self, how: Fail, at: usize) -> Result<(), Fault> {
        if self.setup.fail == Some((how, at)) { Err(Fault::Gone(format!("låtsasfel: {how:?}"))) } else { Ok(()) }
    }

    fn complain(&self, why: String) -> Fault {
        self.wrong.lock().unwrap().push(why.clone());
        Fault::Gone(why)
    }
}

/// Lägger undan det som strömmen säger innan kortet får bilden.
struct Watch<L: Language>(Card<Fake<L>>, Arc<World>);

impl<L: Language> Watch<L> {
    fn tell(&self, truth: Vec<Truth>) {
        *self.1.truth.lock().unwrap() = truth;
    }
}

impl<L: Language> Engine for Watch<L> {
    fn name(&self) -> String {
        self.0.name()
    }

    fn driver(&self) -> String {
        self.0.driver()
    }

    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Result<(), Fault> {
        self.tell(fields.iter().map(|&f| Truth::H264(Box::new(f.clone()))).collect());
        self.0.h264(fields, reply)
    }

    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Result<(), Fault> {
        self.tell(vec![Truth::Hevc(Box::new(picture.clone()))]);
        self.0.hevc(picture, reply)
    }

    fn vp9(&mut self, picture: &vp9::Coded, reply: Reply) -> Result<(), Fault> {
        self.tell(vec![Truth::Vp9(Box::new(picture.clone()))]);
        self.0.vp9(picture, reply)
    }

    fn av1(&mut self, picture: &av1::Coded, reply: Reply) -> Result<(), Fault> {
        self.tell(vec![Truth::Av1(Box::new(picture.clone()))]);
        self.0.av1(picture, reply)
    }
}

/// Ett systems sätt att beskriva en bild, läst från andra hållet.
pub trait Language: Words + Send + Sync + Sized + 'static {
    /// Namnet på den första ytan. De andra följer efter.
    const FIRST: u32;
    fn h264(state: &mut State, needs: &Needs, surface: usize, buffers: &Buffers, truth: &h264::Picture) -> Res<()>;
    fn hevc(state: &mut State, needs: &Needs, surface: usize, buffers: &Buffers, truth: &hevc::Picture) -> Res<()>;
    fn vp9(state: &mut State, surface: usize, buffers: &Buffers, truth: &vp9::Coded) -> Res<()>;
    fn av1(state: &mut State, surface: usize, buffers: &Buffers, truth: &av1::Coded) -> Res<()>;
}

struct Fake<L>(Arc<World>, PhantomData<L>);

impl<L: Language> System for Fake<L> {
    type Session = FakeSession<L>;
    type Words = L;

    fn name(&self) -> String {
        "låtsaskort".into()
    }

    fn driver(&self) -> String {
        "låtsad 1.0".into()
    }

    fn open(&self, needs: &Needs) -> Result<FakeSession<L>, Fault> {
        self.0.fails(Fail::Open, 0)?;
        let (width, height) = needs.room();
        if width < needs.width || height < needs.height || width % 16 != 0 || height % 16 != 0 || !matches!(needs.depth, 8 | 10) {
            return Err(self.0.complain(format!("konstiga mått: {needs:?}")));
        }
        self.0.alive.fetch_add(1, Ordering::Relaxed);
        Ok(FakeSession {
            language: PhantomData,
            world: self.0.clone(),
            needs: *needs,
            state: Mutex::new(State { first: L::FIRST, soft: Soft::default(), surfaces: (0..needs.surfaces).map(|_| None).collect(), half: None, number: 0 }),
            stages: std::array::from_fn(|_| Mutex::new(None)),
        })
    }
}

/// Det som ligger på en yta.
pub struct Surface {
    /// Ett nytt nummer för varje bild, och strömmens eget.
    pub id: u32,
    pub name: u32,
    picture: Option<Arc<Decoded>>,
}

pub struct State {
    first: u32,
    pub soft: Soft,
    pub surfaces: Vec<Option<Surface>>,
    /// Ytan som har fått ett fält och väntar på det andra.
    pub half: Option<usize>,
    number: u32,
}

pub struct FakeSession<L> {
    language: PhantomData<L>,
    world: Arc<World>,
    needs: Needs,
    state: Mutex<State>,
    /// Bilden, hur många gånger till den inte är klar, och ytan med bildens nummer.
    stages: [Mutex<Option<(Arc<Decoded>, usize, (usize, u32))>>; STAGES],
}

impl<L> Drop for FakeSession<L> {
    fn drop(&mut self) {
        self.world.alive.fetch_sub(1, Ordering::Relaxed);
    }
}

impl<L: Language> Session for FakeSession<L> {
    fn surface(&self, slot: usize) -> u32 {
        L::FIRST + slot as u32
    }

    fn decode(&self, surface: usize, buffers: &Buffers) -> Result<(), Fault> {
        self.world.fails(Fail::Decode, self.world.decoded.fetch_add(1, Ordering::Relaxed))?;
        let truth = self.world.truth.lock().unwrap().remove(0);
        let mut state = self.state.lock().unwrap();
        state.number += 1;
        state.decode::<L>(&self.needs, surface, buffers, &truth).map_err(|why| self.world.complain(why))
    }

    fn copy(&self, surface: usize, stage: usize) -> Result<(), Fault> {
        self.world.fails(Fail::Copy, self.world.copies.fetch_add(1, Ordering::Relaxed))?;
        let state = self.state.lock().unwrap();
        let (picture, id) = state.surfaces[surface].as_ref().and_then(|s| Some((s.picture.clone()?, s.id))).ok_or_else(|| self.world.complain("ytan är tom, eller har bara ett fält".into()))?;
        drop(state);
        if self.stages[stage].lock().unwrap().replace((picture, self.world.setup.late, (surface, id))).is_some() {
            return Err(self.world.complain("bilden i minnet skrevs över".into()));
        }
        Ok(())
    }

    fn read(&self, stage: usize, take: &mut dyn FnMut(Mapped)) -> Result<bool, Fault> {
        let at = self.world.reads.load(Ordering::Relaxed);
        if self.world.setup.fail == Some((Fail::Hang, at)) {
            return Ok(false);
        }
        let mut place = self.stages[stage].lock().unwrap();
        let (picture, late, (surface, id)) = place.as_mut().ok_or_else(|| self.world.complain("ingen bild att läsa".into()))?;
        if *late > 0 {
            *late -= 1;
            return Ok(false);
        }
        if L::HOLDS && self.state.lock().unwrap().surfaces[*surface].as_ref().map(|s| s.id) != Some(*id) {
            return Err(self.world.complain("ytan fick en ny bild innan den gamla var hämtad".into()));
        }
        let picture = picture.clone();
        *place = None;
        self.world.reads.fetch_add(1, Ordering::Relaxed);
        self.world.fails(Fail::Read, at)?;
        let size = if self.needs.depth > 8 { 2 } else { 1 };
        if (picture.width, picture.height, picture.luma.len()) != (self.needs.width as usize, self.needs.height as usize, picture.width * picture.height * size) {
            return Err(self.world.complain(format!("bilden är {}x{}, men {:?}", picture.width, picture.height, self.needs)));
        }
        let row = picture.width * size;
        let pitch = self.needs.room().0 as usize * size + self.world.setup.gap;
        let spread = |rows: &[u8]| rows.chunks(row).flat_map(|r| r.iter().copied().chain(std::iter::repeat_n(0xa5, pitch - row))).collect::<Vec<u8>>();
        let (luma, chroma) = (spread(&picture.luma), spread(&picture.chroma));
        // Efter sista raden finns inget att läsa.
        take(Mapped { luma: &luma[..luma.len() - (pitch - row)], chroma: &chroma[..chroma.len() - (pitch - row)], pitch });
        Ok(true)
    }
}

/// Så många bitar från en plats, som ett tal.
pub fn bits(value: u32, at: u32, count: u32) -> u32 {
    value >> at & ((1 << count) - 1)
}

/// Bitarna i ordning, och inget efter dem.
pub fn told(value: u32, list: &[bool]) -> bool {
    list.iter().enumerate().all(|(at, &on)| (value >> at & 1 != 0) == on) && value >> list.len() == 0
}

pub fn judge(what: &str, list: &[(&str, bool)]) -> Res<()> {
    list.iter().find(|(_, right)| !right).map_or(Ok(()), |(name, _)| Err(format!("{what}: {name} stämmer inte")))
}

impl State {
    fn decode<L: Language>(&mut self, needs: &Needs, surface: usize, buffers: &Buffers, truth: &Truth) -> Res<()> {
        if surface >= self.surfaces.len() {
            return Err("ytan finns inte".into());
        }
        match truth {
            Truth::H264(truth) => <L as Language>::h264(self, needs, surface, buffers, truth),
            Truth::Hevc(truth) => <L as Language>::hevc(self, needs, surface, buffers, truth),
            Truth::Vp9(truth) => <L as Language>::vp9(self, surface, buffers, truth),
            Truth::Av1(truth) => <L as Language>::av1(self, surface, buffers, truth),
        }
    }

    /// Den nya bilden på ytan, som tar bort det som låg där.
    pub fn place(&mut self, surface: usize, name: u32) -> u32 {
        self.surfaces[surface] = Some(Surface { id: self.number, name, picture: None });
        self.number
    }

    pub fn live(&self) -> HashSet<u32> {
        self.surfaces.iter().flatten().map(|s| s.id).collect()
    }

    pub fn done(&mut self, surface: usize, picture: Decoded) {
        self.surfaces[surface].as_mut().unwrap().picture = Some(Arc::new(picture));
    }

    /// Bilden på en yta som kortet får namnet på.
    pub fn there(&self, name: u32) -> Res<&Surface> {
        name.checked_sub(self.first).and_then(|slot| self.surfaces.get(slot as usize)).and_then(Option::as_ref).ok_or(format!("yta {name:#x} är tom"))
    }

    /// En bild från före kortets start finns inte där.
    pub fn has(&self, name: u32) -> bool {
        self.surfaces.iter().flatten().any(|s| s.name == name)
    }
}

const LONG: Duration = Duration::from_secs(600);

pub type Worlds = Arc<Mutex<Vec<Arc<World>>>>;

/// Det som öppnar ett kort, ett nytt för varje gång, och alla som har öppnats.
fn maker<L: Language>(setup: impl Fn(usize) -> Setup + Send + Sync + 'static) -> (Maker, Worlds) {
    let worlds = Worlds::default();
    let made = worlds.clone();
    let make = move |_| -> Result<Box<dyn Engine>, Fault> {
        let mut made = made.lock().unwrap();
        let world = Arc::new(World { setup: setup(made.len()), ..World::default() });
        made.push(world.clone());
        Ok(Box::new(Watch(Card::<Fake<L>>::new(Fake(world.clone(), PhantomData)), world)))
    };
    (Arc::new(make), worlds)
}

/// Ett kort av varje sort, för den som spelar själv.
pub fn makers(setup: Setup) -> [(&'static str, Maker, Worlds); 2] {
    let ((dxva, d), (va, v)) = (maker::<Dxva>(move |_| setup), maker::<Va>(move |_| setup));
    [(Dxva::NAME, dxva, d), (Va::NAME, va, v)]
}

/// Spelar strömmen på kort som är som `setup` säger. Inget får ha gjorts fel eller vara kvar.
pub fn run<L: Language>(codec: Codec, private: &[u8], packets: &[Packet], retry: Duration, what: &str, setup: impl Fn(usize) -> Setup + Send + Sync + 'static) -> (Vec<Seen>, Vec<Route>, Vec<Arc<World>>) {
    let (make, worlds) = maker::<L>(setup);
    let (pictures, routes) = play(codec, private, packets, &Choice::Engine(make, retry), Duration::ZERO);
    let worlds = std::mem::take(&mut *worlds.lock().unwrap());
    for world in &worlds {
        assert_eq!(*world.wrong.lock().unwrap(), Vec::<String>::new(), "{what}: {:?}", world.setup);
        assert_eq!(world.alive.load(Ordering::Relaxed), 0, "{what}: kortet är inte rivet, {:?}", world.setup);
    }
    (pictures, routes, worlds)
}

/// Som `either` för Vulkan: strömmen får ta slut på kortet när som helst.
pub fn either(codec: Codec, packets: &[Packet], setup: Setup, what: &str, compare: impl Fn(&[Seen], &str)) -> usize {
    one_either::<Dxva>(codec, packets, setup, what, &compare).min(one_either::<Va>(codec, packets, setup, what, &compare))
}

fn one_either<L: Language>(codec: Codec, packets: &[Packet], setup: Setup, what: &str, compare: impl Fn(&[Seen], &str)) -> usize {
    let what = &format!("{}, {what}", L::NAME);
    let (pictures, _, worlds) = run::<L>(codec, &[], packets, LONG, what, move |_| setup);
    compare(&pictures, what);
    worlds.iter().map(|w| w.copies.load(Ordering::Relaxed)).sum()
}

/// Hela strömmen avkodas på kortet, med samma bilder som i programvaran.
pub fn whole(codec: Codec, packets: &[Packet], what: &str) -> usize {
    one_whole::<Dxva>(codec, packets, what).min(one_whole::<Va>(codec, packets, what))
}

fn one_whole<L: Language>(codec: Codec, packets: &[Packet], what: &str) -> usize {
    let what = &format!("{}, {what}", L::NAME);
    let software = crate::common::alone(codec, &[], packets);
    let mut count = 0;
    for setup in setups() {
        let (pictures, routes, worlds) = run::<L>(codec, &[], packets, LONG, what, move |_| setup);
        same(&pictures, &software, &format!("{what}: {setup:?}"));
        assert!(routes.len() == 1 && routes[0].card.is_some(), "{what}: {routes:?}");
        count = worlds[0].copies.load(Ordering::Relaxed);
    }
    assert!(count > 5, "{what}: bara {count} bilder på kortet");
    count
}

/// Hela strömmen, och kort som går sönder på alla sätt och ställen.
pub fn all(codec: Codec, packets: &[Packet], what: &str) {
    one_all::<Dxva>(codec, packets, what);
    one_all::<Va>(codec, packets, what);
}

fn one_all<L: Language>(codec: Codec, packets: &[Packet], what: &str) {
    let software = crate::common::alone(codec, &[], packets);
    let count = one_whole::<L>(codec, packets, what);
    let what = &format!("{}, {what}", L::NAME);
    for how in [Fail::Open, Fail::Decode, Fail::Copy, Fail::Read, Fail::Hang] {
        let places = match how {
            Fail::Open => vec![0],
            // Att vänta på ett kort som hänger tar två sekunder.
            Fail::Hang => vec![count / 2],
            _ => vec![0, 1, 2, count / 3, count / 2, count - 1],
        };
        for at in places {
            let (pictures, routes, _) = run::<L>(codec, &[], packets, LONG, what, move |_| Setup { fail: Some((how, at)), ..Setup::default() });
            same(&pictures, &software, &format!("{what}: {how:?} {at}"));
            assert!(routes.last().is_some_and(|r| r.card.is_none() && !r.why.is_empty()), "{what}: {routes:?} vid {how:?} {at}");
        }
    }
    println!("{what}: {} bilder, {count} på kortet", software.len());
}

/// Kortet försvinner en gång, och tas i bruk igen vid nästa startpunkt.
pub fn back(codec: Codec, packets: &[Packet], what: &str) {
    one_back::<Dxva>(codec, packets, what);
    one_back::<Va>(codec, packets, what);
}

fn one_back<L: Language>(codec: Codec, packets: &[Packet], what: &str) {
    let (pictures, routes, _) = run::<L>(codec, &[], packets, Duration::ZERO, what, move |n| Setup { fail: (n == 0).then_some((Fail::Decode, 3)), ..Setup::default() });
    same(&pictures, &crate::common::alone(codec, &[], packets), &format!("{what}: tillbaka"));
    assert_eq!(routes.iter().map(|r| r.card.is_some()).collect::<Vec<_>>(), [true, false, true], "{what}: {routes:?}");
}

/// Trasiga strömmar ger samma bilder som genom Vulkan, på ett kort som inte
/// heller säger hur det gick. Byts kortet ut mitt i beror det på tiden hur
/// många bilder det hann med, så då jämförs de inte. Ger antalet jämförda
/// strömmar och bilder på kortet.
pub fn as_vulkan(codec: Codec, packets: &[Packet], what: &str) -> (usize, usize) {
    let mut vulkan = Vec::new();
    super::either(codec, packets, super::Setup { status: false, ..Default::default() }, what, |card, _| vulkan = card.to_vec());
    let (one, other) = (one_as::<Dxva>(codec, packets, what, &vulkan), one_as::<Va>(codec, packets, what, &vulkan));
    (one.0.min(other.0), one.1.min(other.1))
}

fn one_as<L: Language>(codec: Codec, packets: &[Packet], what: &str, vulkan: &[Seen]) -> (usize, usize) {
    let (pictures, routes, worlds) = run::<L>(codec, &[], packets, LONG, what, |_| Setup::default());
    let whole = routes.len() == 1;
    if whole {
        same(&pictures, vulkan, &format!("{}, {what}", L::NAME));
    }
    (whole.into(), worlds.iter().map(|w| w.copies.load(Ordering::Relaxed)).sum())
}

/// Det som kortet inte får avkoda tar programvaran.
pub fn software(codec: Codec, packets: &[Packet], what: &str) {
    let right = crate::common::alone(codec, &[], packets);
    for (pictures, routes, _) in [run::<Dxva>(codec, &[], packets, LONG, what, |_| Setup::default()), run::<Va>(codec, &[], packets, LONG, what, |_| Setup::default())] {
        same(&pictures, &right, what);
        assert!(routes.last().is_some_and(|r| r.card.is_none()), "{what}: {routes:?}");
    }
}
