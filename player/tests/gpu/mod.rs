//! Hela vägen genom src/video/gpu, på en låtsasdrivrutin.
#![allow(dead_code)]
pub mod drivrutin;
// Direct3D och VA-API finns inte hos Apple.
#[cfg(not(target_vendor = "apple"))]
mod dxva;
#[cfg(not(target_vendor = "apple"))]
pub mod dxgl;
mod lager;
#[cfg(unix)]
pub mod lavapipe;
#[cfg(not(target_vendor = "apple"))]
pub mod egl;
#[cfg(not(target_vendor = "apple"))]
pub mod ndk;
pub mod ogl;
#[cfg(target_os = "linux")]
pub mod prime;
mod strom;
#[cfg(not(target_vendor = "apple"))]
mod va;
#[cfg(not(target_vendor = "apple"))]
pub mod ytor;

use crate::common::{Seen, play, same};
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::video::card::{Choice, Engine, Fault, Route};
use dopeplayer::video::gpu::{Card, Device};
use drivrutin::{Fail, NEXT, Setup, World};
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};
use std::time::Duration;

/// Ett nytt kort för varje gång det öppnas, och alla som har öppnats.
pub struct Cards {
    pub choice: Choice,
    pub worlds: Arc<Mutex<Vec<Arc<World>>>>,
}

pub fn cards(retry: Duration, setup: impl Fn(usize) -> Setup + Send + Sync + 'static) -> Cards {
    shown(retry, false, setup)
}

/// Med `direct` stannar bilderna på kortet när någon kan rita dem därifrån.
pub fn shown(retry: Duration, direct: bool, setup: impl Fn(usize) -> Setup + Send + Sync + 'static) -> Cards {
    let worlds = Arc::new(Mutex::new(Vec::new()));
    let made = worlds.clone();
    let make = move |codec| -> Result<Box<dyn Engine>, Fault> {
        let world = {
            let mut made = made.lock().unwrap();
            let world = World::new(setup(made.len()));
            made.push(world.clone());
            world
        };
        NEXT.set(Some(world));
        let mut card = Card::new(Device::open(lager::entry(), codec, true)?);
        if direct {
            card.show_direct();
        }
        Ok(Box::new(card))
    };
    Cards { choice: Choice::Engine(Arc::new(make), retry), worlds }
}

impl Cards {
    /// Inget gjordes fel och inget är kvar. Ger antalet bilder på kortet.
    pub fn sound(&self, what: &str) -> usize {
        let mut decoded = 0;
        for world in self.worlds.lock().unwrap().iter() {
            // Trådarna som levererar kan ha en stund kvar.
            for _ in 0..15000 {
                if world.instances.load(Ordering::Relaxed) == 0 {
                    break;
                }
                std::thread::sleep(Duration::from_millis(2));
            }
            let hangs = matches!(world.setup.fail, Some((Fail::Hang, _)));
            if hangs {
                world.read_again();
            }
            assert_eq!(*world.wrong.lock().unwrap(), Vec::<String>::new(), "{what}: {:?}", world.setup);
            assert!(hangs || world.instances.load(Ordering::Relaxed) == 0, "{what}: kortet är inte rivet, {:?}", world.setup);
            decoded += world.decoded.load(Ordering::Relaxed);
        }
        decoded
    }
}

const LONG: Duration = Duration::from_secs(600);

/// Alla sorters kort som skiljer sig så att vår kod gör olika.
pub fn setups() -> Vec<Setup> {
    let first = Setup::default();
    vec![
        first,
        Setup { separate: false, granularity: 64, size_alignment: 1, ..first },
        Setup { coincide: false, copy_queue: false, coherent: true, ..first },
        Setup { coincide: false, separate: false, status: false, granularity: 1, ..first },
        Setup { copy_queue: false, status: false, size_alignment: 4096, ..first },
    ]
}

/// Spelar på ett kort hela vägen och jämför med programvaran.
pub fn whole(codec: Codec, private: &[u8], packets: &[Packet], software: &[Seen], setup: Setup, what: &str) -> usize {
    let cards = cards(LONG, move |_| setup);
    let (pictures, routes) = play(codec, private, packets, &cards.choice, Duration::ZERO);
    let decoded = cards.sound(what);
    same(&pictures, software, &format!("{what}: {setup:?}"));
    assert!(routes.len() == 1 && routes[0].card.is_some(), "{what}: {routes:?}");
    decoded
}

/// En ström på alla sorters kort, och på kort som går sönder överallt.
pub fn all(codec: Codec, private: &[u8], packets: &[Packet], what: &str) {
    let software = crate::common::alone(codec, private, packets);
    let mut counts = Vec::new();
    for setup in setups() {
        counts.push(whole(codec, private, packets, &software, setup, what));
    }
    assert!(counts.iter().all(|&count| count == counts[0] && count > 5), "{what}: {counts:?}");
    let broken = |setup: Setup| {
        let cards = cards(LONG, move |_| setup);
        let (pictures, routes) = play(codec, private, packets, &cards.choice, Duration::ZERO);
        cards.sound(what);
        same(&pictures, &software, &format!("{what}: {setup:?}"));
        (cards, routes)
    };
    let lost = |routes: &[Route]| routes.last().is_some_and(|r| r.card.is_none() && !r.why.is_empty());
    for setup in [Setup::default(), Setup { coincide: false, separate: false, copy_queue: false, ..Setup::default() }] {
        // Vart och ett av allt som skapas när kortet öppnas går fel en gång.
        for at in 0.. {
            let (cards, routes) = broken(Setup { fail: Some((Fail::Create, at)), ..setup });
            if cards.worlds.lock().unwrap()[0].times(Fail::Create) <= at {
                assert!(at > 20, "{what}: bara {at} saker skapas");
                break;
            }
            assert!(lost(&routes), "{what}: {routes:?} vid {at}");
        }
        let count = counts[0];
        for how in [Fail::Submit, Fail::Decode, Fail::Hang] {
            let places = if how == Fail::Hang { vec![count] } else { vec![0, 1, 2, count / 3, count / 2, count - 1] };
            for at in places {
                let (_, routes) = broken(Setup { fail: Some((how, at)), ..setup });
                assert!(lost(&routes), "{what}: {routes:?} vid {how:?} {at}");
            }
        }
    }
    println!("{what}: {} bilder, {} på varje kort", software.len(), counts[0]);
}

/// Spelar en ström som kortet kanske inte klarar hela vägen.
pub fn either(codec: Codec, packets: &[Packet], setup: Setup, what: &str, compare: impl FnOnce(&[Seen], &str)) -> usize {
    let cards = cards(LONG, move |_| setup);
    let (pictures, _) = play(codec, &[], packets, &cards.choice, Duration::ZERO);
    let decoded = cards.sound(what);
    compare(&pictures, what);
    decoded
}

/// Det provprogrammet skriver om ett kort.
pub fn describe(setup: Setup) -> String {
    NEXT.set(Some(World::new(setup)));
    dopeplayer::video::gpu::describe_from(Ok(lager::entry())).unwrap()
}
