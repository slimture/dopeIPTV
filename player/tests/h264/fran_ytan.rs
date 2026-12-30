//! The surface from VA-API straight into OpenGL: Mesa's real EGL and OpenGL import the memory, and
//! the fake GPU objects if a surface gets a new picture too early. See tests/gpu/prime.rs.
use crate::common::{alone, play, same};
use crate::direkt::{self, Screen};
use crate::gpu::prime::{self, Refuse, Way};
use crate::gpu::ytor::{Fail, Setup, Worlds, sound, vaapi};
use crate::rapport::SAMPLES;
use crate::tools;
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::gl::Renderer;
use dopeplayer::video::card::Choice;
use dopeplayer::video::{Decoder, Picture, Pixels};
use std::sync::atomic::Ordering;
use std::sync::{Arc, MutexGuard};
use std::time::Duration;

const LONG: Duration = Duration::from_secs(600);
const DIRECT: &str = "the picture is shown straight from the GPU";

/// Only one test at a time: who draws applies to the whole program, and the files are counted.
fn alone_here() -> MutexGuard<'static, ()> {
    crate::fran_kortet::ONE.lock().unwrap_or_else(|e| e.into_inner())
}

fn screen(refuse: Refuse) -> (Renderer, Screen) {
    let screen = Screen::find(|s| s.name().contains("llvmpipe").then_some(s)).unwrap();
    prime::refuse(refuse);
    let real = screen.get();
    // SAFETY: the context is active until `screen` is dropped, and the renderer is dropped first.
    let mut renderer = unsafe { Renderer::new(&prime::over(Box::new(real))) }.unwrap();
    renderer.set_software(false); // The fake GPU counts as a graphics card.
    (renderer, screen)
}

fn film(size: &str, count: u32, options: &str) -> Vec<Packet> {
    tools::packets(&tools::encode(&format!("testsrc2=size={size}:rate=25"), count, &["-x264-params", options]))
}

const PLAIN: &str = "bframes=2:keyint=15:ref=3";
const WAY: Way = Way { apart: false, silent: false, odd: false, tiled: false };

fn direct() -> Setup {
    Setup { prime: Some(WAY), late: 1, ..Setup::default() }
}

fn card(setup: Setup) -> (Choice, Worlds) {
    let (maker, worlds) = vaapi(move |_| setup);
    (Choice::Engine(maker, LONG), worlds)
}

/// The GPU is torn down, nothing is being read and nothing holds a surface. Mesa closes its own files
/// only when something more is drawn, so some may remain until the context is gone.
fn clean(worlds: &Worlds, what: &str) {
    sound(worlds, what);
    assert_eq!((prime::still_read(), prime::held()), (0, 0), "{what}");
    assert!(prime::open_files() <= 16, "{what}: {} filer", prime::open_files());
}

/// After that every file is closed.
fn end((renderer, screen): (Renderer, Screen)) {
    drop(renderer);
    drop(screen);
    prime::refuse(Refuse::Nothing);
    assert_eq!((prime::still_read(), prime::held(), prime::open_files()), (0, 0, 0));
}

/// Draws the film from the GPU and compares every picture with the software. Returns whether everything
/// went directly, and the text. With ten bits the rounding may differ by one step, as in the Vulkan
/// path.
fn drawn(codec: Codec, packets: &[Packet], setup: Setup, (renderer, screen): &mut (Renderer, Screen), what: &str) -> (bool, String) {
    let (choice, worlds) = card(setup);
    let mut out = String::new();
    let good = direkt::compare(codec, packets, 0, &choice, screen, renderer, &mut out).unwrap();
    println!("{what}\n{out}");
    clean(&worlds, what);
    let all = good || out.lines().any(|l| l.split_once(" were exactly as").is_some_and(|(n, _)| n.split_once(" of ").is_some_and(|(a, b)| a == b && a != "0")));
    assert!(all, "{what}: {out}");
    (good, out)
}

#[test]
fn varje_yta_ritas_som_fran_minnet() {
    let _one = alone_here();
    let mut here = screen(Refuse::Nothing);
    // The visible part is smaller than the coded one. With eight bits every pixel is exactly the same.
    let odd = film("162x90", 60, PLAIN);
    for (n, (apart, silent, tiled, gap, late)) in [(false, false, false, 0, 0), (true, false, false, 112, 2), (false, true, false, 256, 1), (true, true, false, 0, 3), (true, false, true, 0, 1)].into_iter().enumerate() {
        let sharpness = if n % 2 == 1 { 2.0 } else { 0.0 };
        here.0.set_view(dopeplayer::draw::view::View { sharpness, ..Default::default() }, 0);
        let setup = Setup { gap, late, prime: Some(Way { apart, silent, odd: false, tiled }), ..Setup::default() };
        let (good, out) = drawn(Codec::H264, &odd, setup, &mut here, &format!("{setup:?}"));
        assert!(good && out.contains(DIRECT) && out.contains("60 of 60 were exactly as"), "{out}");
    }
    assert_eq!(prime::imported(), 5 * 60 * 2);
    end(here);
}

/// All four formats, with eight and ten bits.
#[test]
fn provstrommarna_ritas_direkt_fran_ytan() {
    let _one = alone_here();
    let mut here = screen(Refuse::Nothing);
    let wanted = ["H.264 1280x720", "HEVC 1920x1080", "HEVC 1920x1080 ten bits", "VP9 1920x1080", "VP9 3840x2160 ten bits", "AV1 1920x1080", "AV1 3840x2160 ten bits"];
    for sample in SAMPLES.iter().filter(|s| wanted.contains(&s.name)) {
        for left in (0..3).rev() {
            let (good, out) = drawn(sample.codec(), &sample.packets(), direct(), &mut here, sample.name);
            // The fake GPU computes in software, and does not always keep up.
            if left > 0 && out.contains("the GPU does not answer") {
                println!("mäts om: {}", sample.name);
                continue;
            }
            assert!(good, "{out}");
            break;
        }
    }
    end(here);
}

/// NVIDIA's driver has only 32 surfaces. If they run out the decoder waits, or the picture goes through
/// memory.
#[test]
fn fa_ytor_racker() {
    let _one = alone_here();
    let mut here = screen(Refuse::Nothing);
    let many = film("160x96", 80, "bframes=8:b-pyramid=normal:keyint=80:ref=16");
    let av1 = SAMPLES.iter().find(|s| s.name == "AV1 1920x1080").unwrap();
    for (codec, packets, limit, all) in [(av1.codec(), av1.packets(), 32, true), (Codec::H264, many.clone(), 32, false), (Codec::H264, many, 20, false)] {
        let (good, out) = drawn(codec, &packets, Setup { limit: Some(limit), ..direct() }, &mut here, &format!("{codec:?} med {limit} ytor"));
        assert!(!out.contains("in software") && (good || !all), "{out}");
    }
    end(here);
}

#[test]
fn storleken_byts_medan_ytorna_visas() {
    let _one = alone_here();
    let mut here = screen(Refuse::Nothing);
    let (small, large) = (film("160x96", 30, PLAIN), film("322x178", 30, "bframes=3:b-pyramid=normal:keyint=12:ref=4"));
    let (good, out) = drawn(Codec::H264, &[&small[..], &large, &small, &large].concat(), direct(), &mut here, "storleksbyten");
    assert!(good && out.contains("120 of 120 pictures were drawn straight"), "{out}");
    end(here);
}

/// What cannot be drawn as it is goes through memory, and the log says why.
#[test]
fn det_som_inte_gar_fran_ytan_gar_genom_minnet() {
    let _one = alone_here();
    let packets = film("160x96", 50, PLAIN);
    let odd = Way { odd: true, ..WAY };
    let fail = |how, at| Setup { fail: Some((how, at)), ..direct() };
    let cases = [
        (Refuse::Glx, direct(), 0, "OpenGL does not go through EGL"),
        (Refuse::NoExtension, direct(), 0, "EGL lacks what is needed to receive surfaces"),
        (Refuse::NoCard, direct(), 0, "EGL does not say which GPU is drawing"),
        (Refuse::OtherCard, direct(), 0, "OpenGL draws on another GPU"),
        (Refuse::Luma, direct(), 0, "OpenGL did not accept the surface"),
        (Refuse::Chroma, direct(), 0, "OpenGL did not accept the surface"),
        (Refuse::Texture, direct(), 0, "OpenGL did not accept the surface"),
        (Refuse::OldWay, direct(), 50, DIRECT),
        (Refuse::Nothing, Setup { prime: Some(odd), ..direct() }, 0, "the surface is laid out in a way that we can't draw"),
        // How many were exported before the error was noticed depends on timing, so the requirement stands
        // separately below.
        (Refuse::Nothing, fail(Fail::Export, 0), 1, "the driver does not hand out the surface"),
        (Refuse::Nothing, fail(Fail::Export, 7), 7, "the driver does not hand out the surface"),
        (Refuse::Nothing, fail(Fail::Decode, 31), 1, "in software: "),
        (Refuse::Nothing, fail(Fail::Hang, 20), 1, "in software: the GPU does not answer"),
        (Refuse::Nothing, fail(Fail::Copy, 31), 1, "in software: "),
    ];
    for (refuse, setup, least, why) in cases {
        let what = format!("{refuse:?}, {setup:?}");
        let mut here = screen(refuse);
        let (_, out) = drawn(Codec::H264, &packets, setup, &mut here, &what);
        let count: usize = out.lines().find_map(|l| l.split_once(" of 50 pictures were drawn straight")).unwrap().0.parse().unwrap();
        let right = match least {
            0 => count == 0,
            _ if setup.fail == Some((Fail::Export, 0)) => count <= 10,
            _ => count >= least,
        };
        assert!(out.contains(why) && right, "{what}: {out}");
        assert!(!out.contains("OpenGL reports error"), "{what}: {out}");
        end(here);
    }
}

/// Interlaced must be converted in memory, and a picture that does not start in the corner goes there
/// too.
#[test]
fn ytor_som_inte_passar() {
    let _one = alone_here();
    let mut here = screen(Refuse::Nothing);
    for (what, packets, why) in [
        ("interlaced", tools::packets(&tools::encode("testsrc2=size=160x96:rate=25", 30, &["-flags", "+ilme+ildct", "-x264-params", PLAIN])), "it is interlaced"),
        ("beskuren", film("160x96", 30, "bframes=2:keyint=15:crop-rect=4,2,0,0"), "the picture does not start in the corner of the surface"),
    ] {
        let (_, out) = drawn(Codec::H264, &packets, direct(), &mut here, what);
        assert!(out.contains(&format!("the picture goes through the computer's memory: {why}")) && out.contains("0 of 30 pictures were drawn straight"), "{out}");
    }
    end(here);
}

/// Whoever reads a surface on loan gets the same pixels, as a screenshot does.
#[test]
fn ytan_gar_att_lasa() {
    let _one = alone_here();
    let (mut renderer, screen) = screen(Refuse::Nothing);
    let deep = SAMPLES.iter().find(|s| s.name == "HEVC 1920x1080 ten bits").unwrap();
    for (codec, packets, on) in [(Codec::H264, film("162x90", 50, PLAIN), true), (Codec::Hevc, deep.packets(), true), (Codec::H264, film("162x90", 50, PLAIN), false)] {
        let software = alone(codec, &[], &packets);
        // Without someone who draws, everything goes through memory.
        renderer.set_direct(on);
        let (choice, worlds) = card(direct());
        let (pictures, routes) = play(codec, &[], &packets, &choice, Duration::ZERO);
        clean(&worlds, "läst");
        same(&pictures, &software, "läst från ytan");
        assert!(routes.len() == 2 && routes[1].to_string() == if on { DIRECT } else { "the picture goes through the computer's memory: OpenGL has not started drawing" }, "{routes:?}");
    }
    end((renderer, screen));
}

fn pull(decoder: &mut Decoder, packets: &[Packet], at: &mut usize) -> Option<Arc<Picture>> {
    loop {
        if let Some(picture) = decoder.next_picture(false) {
            return Some(picture);
        }
        match packets.get(*at) {
            Some(packet) => decoder.push(packet),
            None if *at == packets.len() => decoder.finish(),
            None => return decoder.next_picture(true),
        }
        *at += 1;
    }
}

/// If someone holds all the pictures the loans run out. Then the rest come through memory, and the
/// decoder never runs out of surfaces. When the pictures are released it goes directly again.
#[test]
fn lanen_tar_slut_och_kommer_tillbaka() {
    let _one = alone_here();
    let (mut renderer, mut screen) = screen(Refuse::Nothing);
    screen.resize(160, 96).unwrap();
    let packets = film("160x96", 150, PLAIN);
    let software = alone(Codec::H264, &[], &packets);
    let (choice, worlds) = card(direct());
    let mut decoder = Decoder::new(Codec::H264, &[]).unwrap();
    decoder.use_card(&choice);
    let on_card = |picture: &Picture| matches!(picture.pixels, Pixels::Card { .. });
    let (mut at, mut held, mut seen) = (0, Vec::new(), Vec::new());
    for n in 0..150 {
        let picture = pull(&mut decoder, &packets, &mut at).unwrap();
        renderer.draw(Some(&picture), None, screen.framebuffer, 160, 96, true);
        assert_eq!(renderer.direct(), on_card(&picture), "bild {n}");
        seen.push(crate::common::seen(&picture));
        held.push(picture);
        if n == 70 {
            let lent = held.iter().filter(|p| on_card(p)).count();
            println!("{lent} utlånade av {}", held.len());
            assert!((20..=40).contains(&lent) && !on_card(&held[70]));
            assert!(prime::open_files() <= 2 * 60, "{} filer", prime::open_files());
            held.clear();
        }
    }
    assert!(held.iter().any(|p| on_card(p)), "det går aldrig direkt igen");
    same(&seen, &software, "lånen tar slut");
    let said: Vec<_> = std::iter::from_fn(|| decoder.news()).map(|r| r.to_string()).collect();
    assert!(said.iter().any(|s| s.contains("the memory on the GPU was not enough for a picture")), "{said:?}");
    drop((held, decoder));
    renderer.draw(None, None, screen.framebuffer, 160, 96, true);
    clean(&worlds, "lånen");
    end((renderer, screen));
}

/// Pictures that are held when the GPU changes stream, and after the renderer is gone.
#[test]
fn ytor_lever_langre_an_avkodaren() {
    let _one = alone_here();
    let (mut renderer, mut screen) = screen(Refuse::Nothing);
    screen.resize(160, 96).unwrap();
    let packets = film("160x96", 30, PLAIN);
    let (choice, worlds) = card(direct());
    let mut held = Vec::new();
    for _ in 0..3 {
        let mut decoder = Decoder::new(Codec::H264, &[]).unwrap();
        decoder.use_card(&choice);
        let mut at = 0;
        for _ in 0..9 {
            let picture = pull(&mut decoder, &packets, &mut at).unwrap();
            renderer.draw(Some(&picture), None, screen.framebuffer, 160, 96, true);
            assert!(renderer.direct());
            held.push(picture);
        }
    }
    // A picture that has already been shown comes back.
    for picture in [&held[0], &held[20], &held[0]] {
        renderer.draw(Some(picture), None, screen.framebuffer, 160, 96, true);
        assert!(renderer.direct());
    }
    drop(renderer);
    assert_eq!(prime::still_read(), 0);
    let first = held[0].plane(0);
    assert_eq!((first.width, first.height), (160, 96));
    assert!(worlds.lock().unwrap().iter().all(|w| w.exports.load(Ordering::Relaxed) > 0));
    drop(held);
    drop(screen);
    assert_eq!(prime::open_files(), 0);
    clean(&worlds, "bilder som hålls kvar");
}

/// Channel changes while the GPU works: nothing is left behind.
#[test]
fn manga_kanalbyten() {
    let _one = alone_here();
    let (mut renderer, mut screen) = screen(Refuse::Nothing);
    screen.resize(160, 96).unwrap();
    let packets = film("160x96", 30, PLAIN);
    let (choice, worlds) = card(direct());
    for n in 0..100 {
        let mut decoder = Decoder::new(Codec::H264, &[]).unwrap();
        decoder.use_card(&choice);
        packets[..3 + n % 25].iter().for_each(|p| decoder.push(p));
        for _ in 0..n % 4 {
            if let Some(picture) = decoder.next_picture(n % 3 == 0) {
                renderer.draw(Some(&picture), None, screen.framebuffer, 160, 96, true);
            }
        }
    }
    renderer.draw(None, None, screen.framebuffer, 160, 96, true);
    assert_eq!(worlds.lock().unwrap().len(), 100);
    clean(&worlds, "kanalbyten");
    end((renderer, screen));
}
