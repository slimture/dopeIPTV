//! The picture directly from the decoder chip's buffer to OpenGL ES: the fake phone and Mesa together.
use crate::common::{alone, same};
use crate::direkt::{self, Screen};
use crate::gpu::egl::{self, Driver, Place};
use crate::gpu::ndk::{CALLS, Call, Cut, LONG, Order, Setup, phone, setups};
use crate::rapport::SAMPLES;
use crate::{holes, tools};
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::gl::Renderer;
use dopeplayer::video::{Decoder, Pixels};
use crate::fran_kortet::ONE;
use std::sync::MutexGuard;

/// Only one test at a time: who draws applies to the whole program.

fn one() -> MutexGuard<'static, ()> {
    ONE.lock().unwrap_or_else(|e| e.into_inner())
}

fn screen(driver: Driver) -> (Renderer, Screen) {
    let screen = Screen::find_in(true, Some).unwrap();
    let real = screen.get();
    // SAFETY: the context is active until `screen` is dropped, and the renderer is dropped first.
    let mut renderer = unsafe { Renderer::new(&egl::over(Box::new(real), driver)) }.unwrap();
    renderer.set_software(false); // The fake phone has a GPU.
    (renderer, screen)
}

fn film(size: &str, count: u32) -> Vec<Packet> {
    tools::packets(&tools::encode(&format!("testsrc2=size={size}:rate=25"), count, &["-x264-params", "bframes=2:keyint=15:ref=3"]))
}

const DIRECT: &str = "the picture is shown straight from the GPU";
const MEMORY: &str = "the picture goes through the computer's memory: ";

/// Draws everything from the decoder chip and from the software, and compares.
fn draw(codec: Codec, packets: &[Packet], setup: Setup, screen: &mut Screen, renderer: &mut Renderer) -> (bool, String) {
    let phone = phone(setup, true, LONG);
    let mut out = String::new();
    let good = direkt::compare(codec, packets, 0, &phone.choice, screen, renderer, &mut out).unwrap();
    phone.sound(&out);
    (good, out)
}

fn exact(out: &str, count: usize) {
    assert!(out.contains(&format!("{count} of {count} were exactly as")), "{out}");
}

#[test]
fn telefon_varje_bild_ritas_som_fran_minnet() {
    let _one = one();
    // The visible part is smaller than the coded one.
    let odd = film("162x90", 60);
    let (mut renderer, mut screen) = screen(Driver::default());
    for (n, setup) in setups().into_iter().enumerate() {
        // Every other time with sharpening: it must be the same both ways.
        let sharpness = if n % 2 == 1 { 2.0 } else { 0.0 };
        renderer.set_view(dopeplayer::draw::view::View { sharpness, ..Default::default() }, 0);
        let (good, out) = draw(Codec::H264, &odd, setup, &mut screen, &mut renderer);
        assert!(good && out.contains(DIRECT), "{setup:?}\n{out}");
        exact(&out, 60);
    }
    let small = [&film("162x90", 20)[..], &film("320x176", 20), &film("162x90", 20)].concat();
    let (good, out) = draw(Codec::H264, &small, setups()[1], &mut screen, &mut renderer);
    assert!(good, "storleksbyte\n{out}");
    exact(&out, 60);
    drop(renderer);
    assert_eq!(egl::count().1, 0, "bilder som är öppna");
}

/// Every kind of driver: the right colors directly, or through memory.
#[test]
fn telefon_drivrutiner_som_lagger_ut_fargen_olika() {
    let _one = one();
    let film = film("162x90", 40);
    for (place, able) in [(Place::Middle, true), (Place::Left, true), (Place::Corner, true), (Place::Nearest, true), (Place::Blurs, false), (Place::Converts, false)] {
        let (mut renderer, mut screen) = screen(Driver { place, ..Driver::default() });
        for order in [Order::Nv12, Order::Nv21, Order::Three] {
            let (good, out) = draw(Codec::H264, &film, Setup { order, align: 64, ..Setup::default() }, &mut screen, &mut renderer);
            assert_eq!(good, able, "{place:?}\n{out}");
            exact(&out, 40);
            assert!(able || out.contains(&format!("{MEMORY}OpenGL does not give the picture's own colors")), "{place:?}\n{out}");
        }
        drop(renderer);
        assert_eq!(egl::count().1, 0, "bilder som är öppna");
    }
}

/// A picture without color proves nothing. The modes that are wrong must show when the color comes.
#[test]
fn telefon_grater_blir_inte_bevis() {
    let _one = one();
    let grey = tools::packets(&tools::encode("color=gray:size=160x96:rate=25", 15, &["-x264-params", "bframes=0:keyint=15"]));
    let packets = [&grey[..], &film("160x96", 30), &grey].concat();
    for place in [Place::Left, Place::Corner, Place::Blurs] {
        let (mut renderer, mut screen) = screen(Driver { place, ..Driver::default() });
        let (good, out) = draw(Codec::H264, &packets, setups()[0], &mut screen, &mut renderer);
        assert_eq!(good, place != Place::Blurs, "{out}");
        exact(&out, 60);
    }
}

#[test]
fn telefon_andra_format_och_tio_bitar() {
    let _one = one();
    for sixteen in [false, true] {
        let (mut renderer, mut screen) = screen(Driver { sixteen, ..Driver::default() });
        for sample in SAMPLES.iter().filter(|s| ["HEVC 1920x1080 ten bits", "VP9 1920x1080", "AV1 1920x1080 ten bits with film grain"].contains(&s.name)) {
            let (good, out) = draw(sample.codec(), &sample.packets(), setups()[1], &mut screen, &mut renderer);
            println!("{}, {sixteen}\n{out}", sample.name);
            assert!(good && out.contains(DIRECT), "{out}");
        }
    }
}

/// What is missing or fails: everything through memory, no picture lost, and the reason is given.
#[test]
fn telefon_utan_det_som_behovs() {
    let _one = one();
    let packets = film("162x90", 40);
    for (driver, why) in [
        (Driver { without: true, ..Driver::default() }, "OpenGL lacks EXT_YUV_target, and would convert the colors itself"),
        (Driver { no_egl: true, ..Driver::default() }, "EGL can't open the chip's pictures"),
        (Driver { refuse: Some(0), ..Driver::default() }, "OpenGL did not accept the chip's picture"),
        (Driver { refuse: Some(9), ..Driver::default() }, "OpenGL did not accept the chip's picture"),
        (Driver { broken: Some(0), ..Driver::default() }, "OpenGL did not accept the chip's picture"),
        (Driver { broken: Some(11), ..Driver::default() }, "OpenGL did not accept the chip's picture"),
    ] {
        let (mut renderer, mut screen) = screen(driver);
        let (good, out) = draw(Codec::H264, &packets, setups()[1], &mut screen, &mut renderer);
        assert!(!good && out.contains(&format!("{MEMORY}{why}")), "{driver:?}\n{out}");
        exact(&out, 40);
        drop(renderer);
        assert_eq!(egl::count().1, 0, "bilder som är öppna");
    }
    let (mut renderer, mut screen) = screen(Driver::default());
    let (good, out) = draw(Codec::H264, &holes::broadcast(), setups()[1], &mut screen, &mut renderer);
    assert!(!good && out.contains(&format!("{MEMORY}it is interlaced")), "{out}");
    drop((renderer, screen));
    let phone = phone(setups()[0], true, LONG);
    let (pictures, routes) = phone.play(Codec::H264, &packets);
    phone.sound("ingen ritar");
    same(&pictures, &alone(Codec::H264, &[], &packets), "ingen ritar");
    assert!(routes[1].to_string().starts_with(MEMORY), "{routes:?}");
}

/// The decoder chip breaks at every point while the pictures are drawn directly.
#[test]
fn telefon_som_gar_sonder_medan_den_ritar() {
    let _one = one();
    let packets = film("160x96", 40);
    let (mut renderer, mut screen) = screen(Driver::default());
    for call in CALLS {
        for at in [0, 1, 9, 30] {
            let (_, out) = draw(Codec::H264, &packets, Setup { fail: Some((call, at)), ..setups()[1] }, &mut screen, &mut renderer);
            exact(&out, 40);
        }
    }
    for hang in [(Call::Release, 9), (Call::Queue, 12)] {
        let (_, out) = draw(Codec::H264, &packets, Setup { hang: Some(hang), ..setups()[1] }, &mut screen, &mut renderer);
        exact(&out, 40);
        assert!(out.contains("in software: the GPU does not answer"), "{out}");
    }
}

/// Whoever reads a picture that is in the decoder chip's buffer gets the same pixels, also when someone
/// holds so many that the chip has no more.
#[test]
fn telefon_bilden_gar_att_lasa_och_halla_kvar() {
    let _one = one();
    let (mut renderer, mut screen) = screen(Driver::default());
    screen.resize(160, 96).unwrap();
    let packets = film("160x96", 70);
    let software = alone(Codec::H264, &[], &packets);
    for setup in [setups()[1], Setup { cut: Cut::Silent, align: 256, ..Setup::default() }] {
        let phone = phone(setup, true, LONG);
        let (pictures, routes) = phone.play(Codec::H264, &packets);
        same(&pictures, &software, "läst från kretsen");
        assert!(routes.len() == 2 && routes[1].to_string() == DIRECT, "{routes:?}");

        let mut decoder = Decoder::new(Codec::H264, &[]).unwrap();
        decoder.use_card(&phone.choice);
        packets.iter().for_each(|p| decoder.push(p));
        decoder.finish();
        let held: Vec<_> = std::iter::from_fn(|| decoder.next_picture(true)).collect();
        drop(decoder);
        let direct = held.iter().filter(|p| matches!(p.pixels, Pixels::Card { .. })).count();
        assert!(held.len() == 70 && direct == 24, "{direct} av {}", held.len());
        for picture in [&held[0], &held[20], &held[69], &held[0]] {
            renderer.draw(Some(picture), None, screen.framebuffer, 160, 96, true);
            assert_eq!(renderer.direct(), matches!(picture.pixels, Pixels::Card { .. }));
        }
        same(&held.iter().map(|p| crate::common::seen(p)).collect::<Vec<_>>(), &software, "kvar efter kretsen");
        renderer.draw(None, None, screen.framebuffer, 160, 96, true);
        drop(held);
        phone.sound("bilder som hålls kvar");
    }
}
