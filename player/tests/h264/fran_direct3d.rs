//! Bilden från Direct3D 11 till OpenGL utan datorns minne: låtsaskortet, låtsade tillägg
//! och Mesas riktiga OpenGL. Allt utom själva anropen till Windows är spelarens egen kod.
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

/// Ett prov i taget, för vem som ritar gäller hela programmet.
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
    // SAFETY: sammanhanget är aktivt tills `screen` släpps, och ritaren släpps först.
    let mut renderer = unsafe { Renderer::new(&dxgl::over(Box::new(screen.get()), driver)) }.unwrap();
    renderer.set_software(false); // Låtsaskortet är ett grafikkort.
    (renderer, screen)
}

fn film(size: &str, count: u32, options: &[&str]) -> Vec<Packet> {
    tools::packets(&tools::encode(&format!("testsrc2=size={size}:rate=25"), count, &[options, &["-x264-params", "bframes=2:keyint=15:ref=3"]].concat()))
}

/// Ritar filmen på ett sådant kort. Ger om allt gick direkt, och det som sades.
fn draw(codec: Codec, packets: &[Packet], setup: Setup, renderer: &mut Renderer, screen: &mut Screen, what: &str) -> (bool, String) {
    let (choice, worlds) = shown(setup);
    let mut out = String::new();
    let good = direkt::compare(codec, packets, 1, &choice, screen, renderer, &mut out).unwrap();
    println!("{what}, {setup:?}\n{out}");
    sound(&worlds, what);
    let exact = out.lines().any(|l| l.split_once(" blev exakt som").is_some_and(|(n, _)| n.split_once(" av ").is_some_and(|(a, b)| a == b)));
    assert!(exact, "{what}: {out}");
    (good, out)
}

const DIRECT: &str = "bilden visas direkt från kortet";

#[test]
fn varje_bild_ritas_som_fran_minnet() {
    let _turn = Turn::take();
    // Den synliga delen är mindre än den kodade.
    let odd = film("162x90", 60, &[]);
    for (n, driver) in [interop(), objects(), both()].into_iter().enumerate() {
        let (mut renderer, mut screen) = screen(driver);
        for late in [0, 3] {
            let sharpness = if n == late { 2.0 } else { 0.0 };
            renderer.set_view(dopeplayer::draw::view::View { sharpness, ..Default::default() }, 0);
            let (good, out) = draw(Codec::H264, &odd, Setup { late, ..Setup::default() }, &mut renderer, &mut screen, "udda mått");
            assert!(good && out.contains(DIRECT) && out.contains("60 av 60 bilder ritades direkt"), "{out}");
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
        assert!(good && out.contains("80 av 80 bilder ritades direkt"), "{out}");
        drop(renderer);
        assert_eq!(dxgl::left(), 0);
    }
}

#[test]
fn provstrommarna_ritas_direkt() {
    let _turn = Turn::take();
    let (mut renderer, mut screen) = screen(both());
    let names = ["H.264 1280x720", "HEVC 1920x1080", "HEVC 1920x1080 tio bitar", "VP9 1920x1080", "VP9 3840x2160 tio bitar", "AV1 1920x1080", "AV1 3840x2160 tio bitar"];
    for sample in SAMPLES.iter().filter(|s| names.contains(&s.name)) {
        let (choice, worlds) = shown(Setup::default());
        let mut out = String::new();
        let good = direkt::compare(sample.codec(), &sample.packets(), 0, &choice, &mut screen, &mut renderer, &mut out).unwrap();
        println!("{}\n{out}", sample.name);
        sound(&worlds, sample.name);
        assert!(good, "{}: {out}", sample.name);
    }
}

/// Det som ska räknas om i minnet går dit, och det sägs varför.
#[test]
fn sammanflatat_gar_genom_minnet() {
    let _turn = Turn::take();
    let (mut renderer, mut screen) = screen(interop());
    let packets = film("160x96", 30, &["-flags", "+ilme+ildct"]);
    let (good, out) = draw(Codec::H264, &packets, Setup::default(), &mut renderer, &mut screen, "sammanflätat");
    assert!(!good && out.contains("genom datorns minne: den är sammanflätad") && !out.contains(DIRECT), "{out}");
}

#[test]
fn fel_kort_eller_gammal_drivrutin() {
    let _turn = Turn::take();
    let packets = film("160x96", 30, &[]);
    for (driver, why) in [
        (Driver { elsewhere: true, ..objects() }, "OpenGL ritar på ett annat kort"),
        (Driver { elsewhere: true, ..both() }, "OpenGL ritar på ett annat kort"),
        (Driver::default(), "OpenGL saknar WGL_NV_DX_interop2"),
    ] {
        let (mut renderer, mut screen) = screen(driver);
        let (good, out) = draw(Codec::H264, &packets, Setup::default(), &mut renderer, &mut screen, why);
        assert!(!good && out.contains(why) && !out.contains(DIRECT), "{out}");
        drop(renderer);
        assert_eq!((dxgl::left(), dxgl::locks()), (0, 0));
    }
}

/// Varje steg i OpenGL går fel. Med båda vägarna tar den andra över, annars minnet.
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
            assert!(!good && out.contains("OpenGL tog inte emot kortets minne") != spare, "{what}: {out}");
            if spare {
                let direct: usize = out.lines().find_map(|l| l.split_once(" av 40 bilder ritades direkt")).unwrap().0.parse().unwrap();
                assert!(direct > 15, "{what}: {out}");
            }
            drop(renderer);
            assert_eq!(dxgl::left(), 0, "{what}");
        }
    }
    for refuse in [0, 1, 6].into_iter().flat_map(second) {
        let (mut renderer, mut screen) = screen(Driver { refuse: vec![refuse], ..objects() });
        let (good, out) = draw(Codec::H264, &packets, Setup::default(), &mut renderer, &mut screen, &format!("{refuse:?}"));
        assert!(!good && out.contains("OpenGL tog inte emot kortets minne"), "{refuse:?}: {out}");
        drop(renderer);
        assert_eq!(dxgl::left(), 0, "{refuse:?}");
    }
}

/// Varje steg på kortet går fel.
#[test]
fn kortet_sager_nej() {
    let _turn = Turn::take();
    let packets = film("160x96", 40, &[]);
    let (mut renderer, mut screen) = screen(interop());
    for (how, at, why) in [
        (Fail::Room, 0, "minnet på kortet räckte inte till en bild"),
        (Fail::Room, 3, "minnet på kortet räckte inte till en bild"),
        (Fail::Split, 0, "låtsasfel"),
        (Fail::Split, 11, "låtsasfel"),
        (Fail::Decode, 7, "i programvara: "),
        (Fail::Ready, 0, "i programvara: "),
        (Fail::Ready, 9, "i programvara: "),
        (Fail::Never, 12, "i programvara: kortet svarar inte"),
    ] {
        let setup = Setup { fail: Some((how, at)), ..Setup::default() };
        let (_, out) = draw(Codec::H264, &packets, setup, &mut renderer, &mut screen, why);
        assert!(out.contains(why), "{how:?} {at}: {out}");
    }
    drop(renderer);
    assert_eq!(dxgl::left(), 0);
}

/// Den som läser en bild som ligger på kortet får samma punkter.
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
        assert!(routes[1].to_string().starts_with("bilden går genom datorns minne: "), "{routes:?}");
    }
}

/// Bilder som hålls kvar: taket nås och resten går genom minnet, de överlever kortet, en
/// som redan har visats kommer tillbaka, och en annan tråd läser samtidigt som OpenGL ritar.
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
            // Varje bild läses just när den ritas. Kanalen stängs om någon sida går sönder.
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
        // Nästa ström på samma kort, och ett nytt kort: det gamla stängs.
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

/// Kortet är borta när någon vill läsa: bilden blir svart, och inget kraschar.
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
