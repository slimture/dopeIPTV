//! The picture from Direct3D 11 to OpenGL without main memory: the fake GPU, fake extensions
//! and Mesa's real OpenGL. Everything except the actual calls to Windows is the player's own code.
use crate::common::{alone, play, same};
use crate::direkt::{self, Screen};
use crate::fran_kortet::ONE;
use crate::gpu::dxgl::{self, Driver, Refuse};
use crate::gpu::ytor::{Fail, Setup, shown, sound};
use crate::rapport::SAMPLES;
use crate::tools;
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::gl::{Renderer, dx};
use dopeplayer::video::{Decoder, Picture, Pixels, card::Choice};
use std::sync::{Arc, MutexGuard};
use std::sync::atomic::Ordering;
use std::time::Duration;

/// One test at a time, since who draws applies to the whole program.
struct Turn(#[allow(dead_code)] MutexGuard<'static, ()>);

impl Turn {
    fn take() -> Self {
        let one = ONE.lock().unwrap_or_else(|e| e.into_inner());
        dx::HERE.store(true, Ordering::Relaxed);
        Self(one)
    }
}

impl Drop for Turn {
    fn drop(&mut self) {
        dx::HERE.store(false, Ordering::Relaxed);
    }
}

fn interop() -> Driver {
    Driver { interop: true, ..Driver::default() }
}

fn objects() -> Driver {
    Driver { objects: true, ..Driver::default() }
}

fn both() -> Driver {
    Driver { interop: true, objects: true, ..Driver::default() }
}

fn screen(driver: Driver) -> (Renderer, Screen) {
    let screen = Screen::find(Some).unwrap();
    // SAFETY: the context is active until `screen` is dropped, and the renderer is dropped first.
    let mut renderer = unsafe { Renderer::new(&dxgl::over(Box::new(screen.get()), driver)) }.unwrap();
    renderer.set_software(false); // The fake GPU counts as a graphics card.
    (renderer, screen)
}

fn film(size: &str, count: u32, options: &[&str]) -> Vec<Packet> {
    tools::packets(&tools::encode(&format!("testsrc2=size={size}:rate=25"), count, &[options, &["-x264-params", "bframes=2:keyint=15:ref=3"]].concat()))
}

/// Draws the film on such a GPU. Returns whether everything went directly, and what was said.
fn draw(codec: Codec, packets: &[Packet], setup: Setup, renderer: &mut Renderer, screen: &mut Screen, what: &str) -> (bool, String) {
    let (choice, worlds) = shown(setup);
    let mut out = String::new();
    let good = direkt::compare(codec, packets, 1, &choice, screen, renderer, &mut out).unwrap();
    println!("{what}, {setup:?}\n{out}");
    sound(&worlds, what);
    let exact = out.lines().any(|l| l.split_once(" were exactly as").is_some_and(|(n, _)| n.split_once(" of ").is_some_and(|(a, b)| a == b)));
    assert!(exact, "{what}: {out}");
    (good, out)
}

const DIRECT: &str = "the picture is shown straight from the GPU";

#[test]
fn varje_bild_ritas_som_fran_minnet() {
    let _turn = Turn::take();
    // The visible part is smaller than the coded one.
    let odd = film("162x90", 60, &[]);
    for (n, driver) in [interop(), objects(), both()].into_iter().enumerate() {
        let (mut renderer, mut screen) = screen(driver);
        for late in [0, 3] {
            let sharpness = if n == late { 2.0 } else { 0.0 };
            renderer.set_view(dopeplayer::draw::view::View { sharpness, ..Default::default() }, 0);
            let (good, out) = draw(Codec::H264, &odd, Setup { late, ..Setup::default() }, &mut renderer, &mut screen, "udda mått");
            assert!(good && out.contains(DIRECT) && out.contains("60 of 60 pictures were drawn straight"), "{out}");
        }
        assert!(dxgl::locks() >= 240, "{}", dxgl::locks());
        drop(renderer);
        assert_eq!(dxgl::left(), 0);
    }
}

#[test]
fn storleken_byts_mitt_i() {
    let _turn = Turn::take();
    let (small, large) = (film("162x90", 20, &[]), film("320x176", 20, &[]));
    let mixed = [&small[..], &large, &small, &large].concat();
    for driver in [interop(), objects()] {
        let (mut renderer, mut screen) = screen(driver);
        let (good, out) = draw(Codec::H264, &mixed, Setup::default(), &mut renderer, &mut screen, "storleksbyten");
        assert!(good && out.contains("80 of 80 pictures were drawn straight"), "{out}");
        drop(renderer);
        assert_eq!(dxgl::left(), 0);
    }
}

#[test]
fn provstrommarna_ritas_direkt() {
    let _turn = Turn::take();
    let (mut renderer, mut screen) = screen(both());
    let names = ["H.264 1280x720", "HEVC 1920x1080", "HEVC 1920x1080 ten bits", "VP9 1920x1080", "VP9 3840x2160 ten bits", "AV1 1920x1080", "AV1 3840x2160 ten bits"];
    for sample in SAMPLES.iter().filter(|s| names.contains(&s.name)) {
        let (choice, worlds) = shown(Setup::default());
        let mut out = String::new();
        let good = direkt::compare(sample.codec(), &sample.packets(), 0, &choice, &mut screen, &mut renderer, &mut out).unwrap();
        println!("{}\n{out}", sample.name);
        sound(&worlds, sample.name);
        assert!(good, "{}: {out}", sample.name);
    }
}

/// What must be converted in memory goes there, and the reason is given.
#[test]
fn sammanflatat_gar_genom_minnet() {
    let _turn = Turn::take();
    let (mut renderer, mut screen) = screen(interop());
    let packets = film("160x96", 30, &["-flags", "+ilme+ildct"]);
    let (good, out) = draw(Codec::H264, &packets, Setup::default(), &mut renderer, &mut screen, "sammanflätat");
    assert!(!good && out.contains("the computer's memory: it is interlaced") && !out.contains(DIRECT), "{out}");
}

#[test]
fn fel_kort_eller_gammal_drivrutin() {
    let _turn = Turn::take();
    let packets = film("160x96", 30, &[]);
    for (driver, why) in [
        (Driver { elsewhere: true, ..objects() }, "OpenGL draws on another GPU"),
        (Driver { elsewhere: true, ..both() }, "OpenGL draws on another GPU"),
        (Driver::default(), "OpenGL lacks WGL_NV_DX_interop2"),
    ] {
        let (mut renderer, mut screen) = screen(driver);
        let (good, out) = draw(Codec::H264, &packets, Setup::default(), &mut renderer, &mut screen, why);
        assert!(!good && out.contains(why) && !out.contains(DIRECT), "{out}");
        drop(renderer);
        assert_eq!((dxgl::left(), dxgl::locks()), (0, 0));
    }
}

/// Every step in OpenGL fails. With both paths the other one takes over, otherwise memory.
#[test]
fn opengl_sager_nej() {
    let _turn = Turn::take();
    let packets = film("160x96", 40, &[]);
    let first = |n: usize| [Refuse::Register(n), Refuse::Lock(n), Refuse::Unlock(n)];
    let second = |n: usize| [Refuse::Import(n), Refuse::Storage(n), Refuse::Acquire(n), Refuse::Release(n)];
    for refuse in [vec![Refuse::Open]].into_iter().chain([0, 1, 5].into_iter().flat_map(first).map(|r| vec![r])) {
        for spare in [false, true] {
            let what = format!("{refuse:?}, reserv {spare}");
            let (mut renderer, mut screen) = screen(Driver { interop: true, objects: spare, refuse: refuse.clone(), ..Driver::default() });
            let (good, out) = draw(Codec::H264, &packets, Setup::default(), &mut renderer, &mut screen, &what);
            assert!(!good && out.contains("OpenGL did not accept the GPU's memory") != spare, "{what}: {out}");
            if spare {
                let direct: usize = out.lines().find_map(|l| l.split_once(" of 40 pictures were drawn straight")).unwrap().0.parse().unwrap();
                assert!(direct > 15, "{what}: {out}");
            }
            drop(renderer);
            assert_eq!(dxgl::left(), 0, "{what}");
        }
    }
    for refuse in [0, 1, 6].into_iter().flat_map(second) {
        let (mut renderer, mut screen) = screen(Driver { refuse: vec![refuse], ..objects() });
        let (good, out) = draw(Codec::H264, &packets, Setup::default(), &mut renderer, &mut screen, &format!("{refuse:?}"));
        assert!(!good && out.contains("OpenGL did not accept the GPU's memory"), "{refuse:?}: {out}");
        drop(renderer);
        assert_eq!(dxgl::left(), 0, "{refuse:?}");
    }
}

/// The lock waits long for every picture: the other way is taken without any picture being wrong or
/// going through memory. If that one is no better, or does not work, the first one is used again.
#[test]
fn langsamt_las_byter_satt() {
    let _turn = Turn::take();
    let packets = film("160x96", 200, &[]);
    let slow = |slow: [u64; 2]| Driver { slow, ..both() };
    let cases = [
        (slow([25, 0]), None, 200, vec![dx::OTHER_WAY], vec![dx::BACK, dx::NO_OTHER]),
        (slow([25, 20]), None, 200, vec![dx::OTHER_WAY, dx::BACK], vec![dx::NO_OTHER]),
        (Driver { objects: false, ..slow([25, 0]) }, None, 200, vec![dx::NO_OTHER], vec![dx::OTHER_WAY]),
        (Driver { refuse: vec![Refuse::Import(0)], ..slow([25, 0]) }, None, 150, vec![dx::OTHER_WAY, dx::BACK], vec![]),
        (Driver { refuse: vec![Refuse::Acquire(9)], ..slow([25, 0]) }, None, 150, vec![dx::OTHER_WAY, dx::BACK], vec![]),
        (slow([25, 0]), Some((Fail::Locked, 0)), 150, vec!["the memory on the GPU was not enough for a picture", dx::BACK], vec![dx::OTHER_WAY]),
        (slow([0, 0]), None, 200, vec![DIRECT], vec![dx::OTHER_WAY, dx::BACK, dx::NO_OTHER]),
    ];
    for (driver, fail, least, said, unsaid) in cases {
        let what = format!("{driver:?}");
        let (mut renderer, mut screen) = screen(driver);
        let (_, out) = draw(Codec::H264, &packets, Setup { fail, ..Setup::default() }, &mut renderer, &mut screen, &what);
        let direct: usize = out.lines().find_map(|l| l.split_once(" of 200 pictures were drawn straight")).unwrap().0.trim().parse().unwrap();
        assert!(direct >= least, "{what}: {out}");
        assert!(said.iter().all(|text| out.contains(text)) && !unsaid.iter().any(|text| out.contains(text)), "{what}: {out}");
        drop(renderer);
        assert_eq!(dxgl::left(), 0, "{what}");
    }
}

/// Every step on the GPU fails.
#[test]
fn kortet_sager_nej() {
    let _turn = Turn::take();
    let packets = film("160x96", 40, &[]);
    let (mut renderer, mut screen) = screen(interop());
    for (how, at, why) in [
        (Fail::Room, 0, "the memory on the GPU was not enough for a picture"),
        (Fail::Room, 3, "the memory on the GPU was not enough for a picture"),
        (Fail::Split, 0, "låtsasfel"),
        (Fail::Split, 11, "låtsasfel"),
        (Fail::Decode, 7, "in software: "),
        (Fail::Ready, 0, "in software: "),
        (Fail::Ready, 9, "in software: "),
        (Fail::Never, 12, "in software: the GPU does not answer"),
    ] {
        let setup = Setup { fail: Some((how, at)), ..Setup::default() };
        let (_, out) = draw(Codec::H264, &packets, setup, &mut renderer, &mut screen, why);
        assert!(out.contains(why), "{how:?} {at}: {out}");
    }
    drop(renderer);
    assert_eq!(dxgl::left(), 0);
}

/// Whoever reads a picture that is on the GPU gets the same pixels.
#[test]
fn bilden_gar_att_lasa_fran_kortet() {
    let _turn = Turn::take();
    let packets = film("162x90", 50, &[]);
    let software = alone(Codec::H264, &[], &packets);
    for driver in [interop(), objects()] {
        let (renderer, _screen) = screen(driver);
        let (choice, worlds) = shown(Setup { late: 1, ..Setup::default() });
        let (pictures, routes) = play(Codec::H264, &[], &packets, &choice, Duration::ZERO);
        sound(&worlds, "läst");
        same(&pictures, &software, "läst från kortet");
        assert_eq!(worlds.lock().unwrap()[0].loads.load(Ordering::Relaxed), 100);
        assert!(routes.len() == 2 && routes[1].to_string() == DIRECT, "{routes:?}");
        drop(renderer);
        let (choice, worlds) = shown(Setup::default());
        let (pictures, routes) = play(Codec::H264, &[], &packets, &choice, Duration::ZERO);
        sound(&worlds, "ingen ritar");
        same(&pictures, &software, "ingen ritar");
        assert!(routes[1].to_string().starts_with("the picture goes through the computer's memory: "), "{routes:?}");
    }
}

/// Pictures that are held: the limit is reached and the rest go through memory, they outlive the GPU, one
/// that has already been shown comes back, and another thread reads at the same time as OpenGL draws.
#[test]
fn bilder_lever_langre_an_kortet() {
    let _turn = Turn::take();
    let packets = film("160x96", 60, &[]);
    for driver in [interop(), objects()] {
        let (mut renderer, mut screen) = screen(driver);
        screen.resize(160, 96).unwrap();
        let (choice, worlds) = shown(Setup::default());
        let mut held = Vec::new();
        let decode = |held: &mut Vec<_>| {
            let mut decoder = Decoder::new(Codec::H264, &[]).unwrap();
            decoder.use_card(&choice);
            packets.iter().for_each(|p| decoder.push(p));
            decoder.finish();
            held.extend(std::iter::from_fn(|| decoder.next_picture(true)));
        };
        decode(&mut held);
        assert_eq!(held.len(), 60);
        assert_eq!(held.iter().filter(|p| matches!(p.pixels, Pixels::Card { .. })).count(), 40);
        let (mut a, mut b) = (Vec::new(), Vec::new());
        let software: Vec<_> = {
            let mut decoder = Decoder::new(Codec::H264, &[]).unwrap();
            decoder.use_card(&Choice::No);
            packets.iter().for_each(|p| decoder.push(p));
            decoder.finish();
            std::iter::from_fn(|| decoder.next_picture(true)).collect()
        };
        std::thread::scope(|scope| {
            let (pictures, soft) = (&held, &software);
            // Each picture is read just as it is drawn. The channel closes if either side breaks.
            let (now, next) = std::sync::mpsc::sync_channel(0);
            scope.spawn(move || {
                for n in next {
                    let (picture, other): (&Arc<Picture>, &Arc<Picture>) = (&pictures[n], &soft[n]);
                    let (a, b) = (picture.plane(0), other.plane(0));
                    assert_eq!((a.width, a.height), (b.width, b.height));
                }
            });
            for n in (0..60).chain([0, 20, 0, 39, 59, 1]) {
                now.send(n).unwrap();
                renderer.draw(Some(&held[n]), None, screen.framebuffer, 160, 96, true);
                assert_eq!(renderer.direct(), n < 40);
                screen.read(&mut a);
                renderer.draw(Some(&software[n]), None, screen.framebuffer, 160, 96, true);
                screen.read(&mut b);
                assert!(a == b, "bild {n}");
            }
            drop(now);
        });
        renderer.draw(None, None, screen.framebuffer, 160, 96, true);
        held.clear();
        // The next stream on the same GPU, and a new GPU: the old one is closed.
        decode(&mut held);
        renderer.draw(Some(&held[0]), None, screen.framebuffer, 160, 96, true);
        assert!(renderer.direct());
        held.clear();
        renderer.draw(None, None, screen.framebuffer, 160, 96, true);
        sound(&worlds, "bilder som hålls kvar");
        drop(renderer);
        assert_eq!((dxgl::left(), screen.error()), (0, 0));
    }
}

/// The next picture is fetched while the previous one is seen. What is seen stays as it is, also when
/// it is drawn again, when the next one is skipped, and when the size changes.
#[test]
fn nasta_bild_hamtas_i_forvag() {
    let _turn = Turn::take();
    let packets = [film("160x96", 15, &[]), film("96x64", 15, &[])].concat();
    let decode = |choice: &Choice| -> Vec<Arc<Picture>> {
        let mut decoder = Decoder::new(Codec::H264, &[]).unwrap();
        decoder.use_card(choice);
        packets.iter().for_each(|p| decoder.push(p));
        decoder.finish();
        std::iter::from_fn(|| decoder.next_picture(true)).collect()
    };
    let software = decode(&Choice::No);
    for driver_locks_both in [true, false] {
        let (mut renderer, mut screen) = screen(if driver_locks_both { interop() } else { objects() });
        // SAFETY: the context is active until `screen` is dropped, and the renderer is dropped first.
        let mut plain = unsafe { Renderer::new(&screen.get()) }.unwrap();
        plain.set_software(false);
        screen.resize(160, 96).unwrap();
        let (choice, worlds) = shown(Setup::default());
        let held = decode(&choice);
        assert_eq!((held.len(), software.len()), (30, 30));
        let (mut a, mut b) = (Vec::new(), Vec::new());
        let mut compare = |renderer: &mut Renderer, n: usize, locks: usize| {
            let before = dxgl::locks();
            renderer.draw(Some(&held[n]), None, screen.framebuffer, 160, 96, true);
            assert!(renderer.direct(), "bild {n}");
            assert_eq!(dxgl::locks() - before, locks, "bild {n} låstes när den skulle ritas");
            screen.read(&mut a);
            // Drawn by another one, so that this one keeps its picture.
            plain.draw(Some(&software[n]), None, screen.framebuffer, 160, 96, true);
            screen.read(&mut b);
            assert!(a == b, "bild {n}");
        };
        // The one way locks both textures at once, and the other one each by itself.
        let once = if driver_locks_both { 1 } else { 2 };
        compare(&mut renderer, 0, once);
        for n in 1..30 {
            renderer.prepare(&held[n]);
            renderer.prepare(&held[n]);
            compare(&mut renderer, n - 1, 0); // The one that is seen.
            if n % 7 == 3 {
                renderer.prepare(&held[(n + 5) % 30]); // It was another one after all.
                compare(&mut renderer, n, once);
            } else {
                compare(&mut renderer, n, 0);
            }
        }
        renderer.prepare(&held[3]);
        drop(held);
        renderer.draw(None, None, screen.framebuffer, 160, 96, true);
        sound(&worlds, "i förväg");
        drop((renderer, plain));
        assert_eq!((dxgl::left(), screen.error()), (0, 0));
    }
}

/// The GPU is gone when someone wants to read: the picture turns black, and nothing crashes.
#[test]
fn bilden_som_inte_gar_att_hamta_blir_svart() {
    let _turn = Turn::take();
    let (_renderer, _screen) = screen(interop());
    let (choice, worlds) = shown(Setup { fail: Some((Fail::Load, 0)), ..Setup::default() });
    let mut decoder = Decoder::new(Codec::H264, &[]).unwrap();
    decoder.use_card(&choice);
    film("160x96", 10, &[]).iter().for_each(|p| decoder.push(p));
    let picture = decoder.next_picture(true).unwrap();
    let dopeplayer::video::Samples::U8(light) = picture.plane(0).samples else { panic!() };
    assert!(light.iter().all(|&v| v == 16));
    drop((picture, decoder));
    sound(&worlds, "svart");
}
