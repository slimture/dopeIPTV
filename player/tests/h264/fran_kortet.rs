//! Bilden direkt ur kortets minne till OpenGL: låtsaskortet och Mesa tillsammans.
use crate::common::{alone, play, same};
use crate::direkt::{self, Screen};
use crate::gpu::{drivrutin::{Fail, Setup}, ogl, setups, shown};
use crate::rapport::SAMPLES;
use crate::tools;
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::gl::Renderer;
use dopeplayer::video::Pixels;
use std::time::Duration;

const LONG: Duration = Duration::from_secs(600);

/// OpenGL med låtsaskortets tillägg. Resten är Mesas programvara.
fn screen() -> (Renderer, Screen) {
    let screen = Screen::find(Some).unwrap();
    let real = screen.get();
    // SAFETY: sammanhanget är aktivt tills `screen` släpps, och ritaren släpps först.
    let mut renderer = unsafe { Renderer::new(&ogl::over(Box::new(real))) }.unwrap();
    renderer.set_software(false); // Låtsaskortet är ett grafikkort.
    (renderer, screen)
}

fn film(size: &str, count: u32) -> Vec<Packet> {
    tools::packets(&tools::encode(&format!("testsrc2=size={size}:rate=25"), count, &["-x264-params", "bframes=2:keyint=15:ref=3"]))
}

/// Bara ett prov i taget: vem som ritar gäller hela programmet.
pub static ONE: std::sync::Mutex<()> = std::sync::Mutex::new(());

#[test]
fn varje_bild_ritas_som_fran_minnet() {
    let _one = ONE.lock().unwrap_or_else(|e| e.into_inner());
    let (mut renderer, mut screen) = screen();
    // Den synliga delen är mindre än den kodade.
    let odd = film("162x90", 60);
    for (n, setup) in setups().into_iter().enumerate() {
        // Varannan gång med skärpa: den ska bli densamma åt båda hållen.
        let sharpness = if n % 2 == 1 { 2.0 } else { 0.0 };
        renderer.set_view(dopeplayer::draw::view::View { sharpness, ..Default::default() }, 0);
        // Kön som bara avkodar och kopierar får inte lämna ut något.
        let able = setup.copy_queue;
        let cards = shown(LONG, true, move |_| setup);
        let mut out = String::new();
        let good = direkt::compare(Codec::H264, &odd, 1, &cards.choice, &mut screen, &mut renderer, &mut out).unwrap();
        println!("{setup:?}\n{out}");
        cards.sound("direkt");
        assert_eq!(good, able, "{out}");
        assert!(out.contains(if able { "bilden visas direkt från kortet" } else { "bilden går genom datorns minne: kortet kan inte lämna ut sitt minne" }), "{out}");
        assert!(out.contains("60 av 60 blev exakt som"), "{out}");
    }
    assert!(ogl::waits() > 200);
}

#[test]
fn provstrommarna_ritas_direkt() {
    let _one = ONE.lock().unwrap_or_else(|e| e.into_inner());
    let (mut renderer, mut screen) = screen();
    for sample in SAMPLES.iter().filter(|s| ["H.264 1280x720", "HEVC 1920x1080 tio bitar", "VP9 1920x1080", "AV1 1920x1080 tio bitar med filmkorn"].contains(&s.name)) {
        for left in (0..3).rev() {
            let cards = shown(LONG, true, |_| Setup::default());
            let mut out = String::new();
            let good = direkt::compare(sample.codec(), &sample.packets(), 0, &cards.choice, &mut screen, &mut renderer, &mut out).unwrap();
            println!("{}\n{out}", sample.name);
            // Låtsaskortet räknar i programvara. Hinner det inte svara lämnas det med flit, och är
            // alltså inte rivet, men bilderna ska vara rätt ändå.
            if left > 0 && out.contains("kortet svarar inte") {
                assert!(out.lines().any(|l| l.split_once(" blev exakt som").is_some_and(|(n, _)| n.split_once(" av ").is_some_and(|(a, b)| a == b))), "{out}");
                println!("mäts om: {}, låtsaskortet hann inte", sample.name);
                continue;
            }
            cards.sound(sample.name);
            assert!(good, "{out}");
            break;
        }
    }
}

/// Den som läser en bild som ligger på kortet får samma punkter.
#[test]
fn bilden_gar_att_lasa_fran_kortet() {
    let _one = ONE.lock().unwrap_or_else(|e| e.into_inner());
    let (renderer, screen) = screen();
    let packets = film("162x90", 50);
    let software = alone(Codec::H264, &[], &packets);
    let cards = shown(LONG, true, |_| Setup::default());
    let (pictures, routes) = play(Codec::H264, &[], &packets, &cards.choice, Duration::ZERO);
    cards.sound("läst");
    same(&pictures, &software, "läst från kortet");
    println!("{routes:?}");
    assert!(routes.len() == 2 && routes[1].to_string() == "bilden visas direkt från kortet");
    // Utan den som ritar går allt genom minnet.
    drop(renderer);
    let cards = shown(LONG, true, |_| Setup::default());
    let (pictures, routes) = play(Codec::H264, &[], &packets, &cards.choice, Duration::ZERO);
    cards.sound("ingen ritar");
    same(&pictures, &software, "ingen ritar");
    assert!(routes[1].to_string().starts_with("bilden går genom datorns minne: "), "{routes:?}");
    drop(screen);
}

/// OpenGL tar inte emot, kortet får slut på minne, och kortet försvinner.
#[test]
fn det_som_gar_fel_gar_genom_minnet() {
    let _one = ONE.lock().unwrap_or_else(|e| e.into_inner());
    let packets = film("160x96", 50);
    for (what, refuse, fail) in [
        ("OpenGL säger nej", true, None),
        ("inget går att lämna ut", false, Some((Fail::Export, 0))),
        ("andra bilden går inte att lämna ut", false, Some((Fail::Export, 2))),
        ("kortet tappas", false, Some((Fail::Submit, 31))),
    ] {
        let (mut renderer, mut screen) = screen();
        ogl::REFUSE.set(refuse);
        let cards = shown(LONG, true, move |_| Setup { fail, ..Setup::default() });
        let mut out = String::new();
        let good = direkt::compare(Codec::H264, &packets, 0, &cards.choice, &mut screen, &mut renderer, &mut out).unwrap();
        ogl::REFUSE.set(false);
        println!("{what}\n{out}");
        cards.sound(what);
        assert!(!good && out.contains("50 av 50 blev exakt som"), "{what}: {out}");
        assert!(out.contains(if fail.is_some_and(|f| f.0 == Fail::Submit) { "i programvara: " } else { "OpenGL tog inte emot kortets minne" }), "{what}: {out}");
        drop(renderer);
    }
}

/// Vartenda steg när kortets minne tar slut: några bilder kommer genom minnet, och alla blir rätt.
#[test]
fn minnet_pa_kortet_tar_slut() {
    let _one = ONE.lock().unwrap_or_else(|e| e.into_inner());
    let packets = film("160x96", 30);
    let (mut renderer, mut screen) = screen();
    for at in 0.. {
        let cards = shown(LONG, true, move |_| Setup { fail: Some((Fail::Create, at)), ..Setup::default() });
        let mut out = String::new();
        direkt::compare(Codec::H264, &packets, 0, &cards.choice, &mut screen, &mut renderer, &mut out).unwrap();
        cards.sound("minnet tar slut");
        assert!(out.contains("30 av 30 blev exakt som"), "{at}: {out}");
        if cards.worlds.lock().unwrap()[0].times(Fail::Create) <= at {
            assert!(at > 60, "bara {at}");
            break;
        }
    }
}

/// Bilder som hålls kvar när kortet byter ström, och efter att ritaren är borta.
#[test]
fn bilder_lever_langre_an_kortet() {
    use dopeplayer::video::Decoder;
    let _one = ONE.lock().unwrap_or_else(|e| e.into_inner());
    let (mut renderer, mut screen) = screen();
    screen.resize(160, 96).unwrap();
    let packets = film("160x96", 30);
    let cards = shown(LONG, true, |_| Setup::default());
    let mut held = Vec::new();
    for _ in 0..3 {
        let mut decoder = Decoder::new(Codec::H264, &[]).unwrap();
        decoder.use_card(&cards.choice);
        packets.iter().for_each(|p| decoder.push(p));
        for _ in 0..9 {
            let picture = decoder.next_picture(true).unwrap();
            assert!(matches!(picture.pixels, Pixels::Card { .. }));
            renderer.draw(Some(&picture), None, screen.framebuffer, 160, 96, true);
            assert!(renderer.direct());
            held.push(picture);
        }
    }
    // En bild som redan har visats kommer tillbaka.
    for picture in [&held[0], &held[20], &held[0]] {
        renderer.draw(Some(picture), None, screen.framebuffer, 160, 96, true);
        assert!(renderer.direct());
    }
    let first = held[0].plane(0);
    assert_eq!((first.width, first.height), (160, 96));
    renderer.draw(None, None, screen.framebuffer, 160, 96, true);
    drop(renderer);
    drop(held);
    cards.sound("bilder som hålls kvar");
}

/// Riktiga drivrutiner på båda sidor: Mesas Vulkan lämnar minnet till Mesas OpenGL.
#[test]
#[ignore = "behöver LAVAPIPE=libvulkan_lvp.so, se tests/gpu/lavapipe.rs"]
fn mesa_lamnar_minnet_till_mesa() {
    use crate::gpu::lavapipe;
    use dopeplayer::video::{Decoder, card::{Choice, Engine}, gpu::{Card, Device}};
    use std::sync::Arc;
    let (w, h) = (320usize, 176usize);
    let packets = tools::packets(&tools::encode("testsrc2=size=320x176:rate=25", 150, &["-x264-params", "bframes=0:keyint=15:ref=2"]));
    let mut screen = Screen::find(|s| s.name().contains("llvmpipe").then_some(s)).unwrap();
    // SAFETY: sammanhanget är aktivt tills `screen` släpps, och ritaren släpps först.
    let mut renderer = unsafe {
        let mut device = [0; 16];
        let get = std::mem::transmute::<*const std::ffi::c_void, unsafe extern "system" fn(u32, u32, *mut u8)>(screen.get()(c"glGetUnsignedBytei_vEXT"));
        get(0x9597, 0, device.as_mut_ptr());
        lavapipe::DEVICE_ID.set(device).unwrap();
        Renderer::new(&screen.get())
    }
    .unwrap();
    screen.resize(w as i32, h as i32).unwrap();
    let make = |codec| {
        let mut card = Card::new(Device::open(lavapipe::entry, codec, true)?);
        card.show_direct();
        Ok(Box::new(card) as Box<dyn Engine>)
    };
    let mut decoder = Decoder::new(Codec::H264, &[]).unwrap();
    decoder.use_card(&Choice::Engine(Arc::new(make), LONG));
    let (mut n, mut a, mut b) = (0, Vec::new(), Vec::new());
    let mut check = |decoder: &mut Decoder, end| {
        while let Some(picture) = decoder.next_picture(end) {
            renderer.draw(Some(&picture), None, screen.framebuffer, w as i32, h as i32, true);
            assert!(renderer.direct(), "{:?}", std::iter::from_fn(|| decoder.news()).collect::<Vec<_>>());
            screen.read(&mut a);
            let data = lavapipe::pattern(n, w, h);
            let (luma, chroma) = data.split_at(w * h);
            let plane = |data: Vec<u8>, stride| dopeplayer::video::Plane { data, stride };
            let colour = |at| plane(chroma.iter().skip(at).step_by(2).copied().collect(), w / 2);
            let mut other = (*picture).clone();
            other.pixels = [plane(luma.to_vec(), w), colour(0), colour(1)].into();
            renderer.draw(Some(&Arc::new(other)), None, screen.framebuffer, w as i32, h as i32, true);
            screen.read(&mut b);
            assert!(a == b, "bild {n}");
            n += 1;
        }
    };
    for packet in &packets {
        decoder.push(packet);
        check(&mut decoder, false);
    }
    decoder.finish();
    check(&mut decoder, true);
    assert_eq!((n, screen.error()), (150, 0));
    println!("{n} bilder från {}", screen.name());
}
