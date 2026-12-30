//! AV1 on the GPU: all the way through src/video/gpu, on the mock GPU.
use crate::common::{Seen, alone, play, same};
use crate::gpu::{self, drivrutin::{Fail, Setup}};
use crate::spelare::{MOVING, aomenc, bare, ivf_packets, raw, read, remux};
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::video::av1;
use dopeplayer::video::card::Event;
use std::time::Duration;

fn film(source: &str, format: &str, frames: usize, options: &[&str]) -> Vec<Packet> {
    ivf_packets(&aomenc(source, format, frames, options))
}

/// Hidden pictures, and pictures that are shown again.
const HIDDEN: &[&str] = &["--lag-in-frames=25", "--auto-alt-ref=1", "--kf-max-dist=24"];

#[derive(Default, Debug)]
struct Kinds {
    hidden: usize,
    again: usize,
    /// Key frames that were decoded hidden and shown later.
    forward: usize,
    grain: usize,
    superres: usize,
    /// With the highest secondary strength of CDEF, which is written in another way.
    strong: usize,
    tiles: usize,
    several: usize,
}

fn kinds(packets: &[Packet]) -> Kinds {
    let mut front = av1::Frontend::default();
    packets.iter().for_each(|p| front.push(&p.data, p.pts));
    let mut kinds = Kinds::default();
    while let Some(event) = front.next() {
        match event {
            Event::Decode(p) => {
                kinds.hidden += usize::from(!p.header.show_frame);
                kinds.grain += usize::from(p.header.film_grain_params.apply_grain);
                kinds.superres += usize::from(p.header.use_superres);
                kinds.strong += usize::from(p.header.cdef_y_sec_strength.contains(&4) || p.header.cdef_uv_sec_strength.contains(&4));
                kinds.tiles += usize::from(p.tiles.len() > 1);
                kinds.several += usize::from(p.data[p.start] >> 3 & 15 == 3);
            }
            Event::Show(s) => {
                kinds.again += usize::from(s.again.is_some());
                kinds.forward += usize::from(s.again.is_some() && s.header.refresh_frame_flags != 0);
            }
            _ => {}
        }
    }
    kinds
}

#[test]
fn av1_pa_alla_sorters_kort() {
    let packets = film(MOVING, "yuv420p", 30, HIDDEN);
    let found = kinds(&packets);
    assert!(found.hidden > 2 && found.again > 0, "{found:?}");
    gpu::all(Codec::Av1, &[], &packets, "vanlig ström");
}

/// The first key frame, rewritten to a hidden one that is shown later: three more
/// fields in the header, and the rest of the bits moved. How long it becomes is
/// only noticed when it is decoded.
fn hide(packet: &Packet) -> [Packet; 2] {
    let mut front = av1::Frontend::default();
    front.push(&packet.data, packet.pts);
    let Some(Event::Decode(key)) = front.next() else { panic!("ingen bild") };
    let (h, seq) = (&key.header, &key.header.seq);
    let unit = av1::obu::obu_header(&key.data[key.start..]).unwrap();
    let from = key.start + unit.header_len;
    let (head, tile) = (&key.data[from..key.tiles[0].0 as usize], &key.data[key.tiles[0].0 as usize..]);
    let bits: Vec<bool> = head.iter().flat_map(|byte| (0..8).map(move |i| byte << i & 128 != 0)).collect();
    // disable_cdf_update, allow_screen_content_tools, force_integer_mv,
    // frame_size_override_flag and order_hint.
    let tools = seq.seq_force_screen_content_tools == 2;
    let kept = 1 + usize::from(tools) + usize::from(h.allow_screen_content_tools && seq.seq_force_integer_mv == 2) + 1 + usize::from(seq.order_hint_bits);
    let mut new = vec![false, false, false, false, true, false];
    new.extend(&bits[4..4 + kept]);
    new.extend([false, false, false, false, false, true, false, false]);
    new.extend(&bits[4 + kept..]);
    let right = alone(Codec::Av1, &[], std::slice::from_ref(packet));
    let show = Packet { data: vec![0x12, 0, 0x1a, 1, 0xa8], pts: packet.pts, ..Packet::default() };
    for bytes in [head.len() + 1, head.len() + 2] {
        let whole = (0..bytes).map(|at| (0..8).map(|i| u8::from(new.get(8 * at + i) == Some(&true)) << (7 - i)).sum::<u8>());
        let body: Vec<u8> = whole.chain(tile.iter().copied()).collect();
        let mut data = key.data[..key.start].to_vec();
        data.extend([0x32, body.len() as u8 | 0x80, (body.len() >> 7) as u8 | 0x80, (body.len() >> 14) as u8]);
        data.extend(body);
        let pair = [Packet { data, pts: packet.pts, ..Packet::default() }, show.clone()];
        if alone(Codec::Av1, &[], &pair) == right {
            return pair;
        }
    }
    panic!("bilden gick inte att skriva om");
}

/// A key frame that is only shown later replaces all references. The software
/// must be able to take over after it too.
#[test]
fn nyckelbilder_som_visas_senare() {
    let clean = film(MOVING, "yuv420p", 14, &["--lag-in-frames=10", "--kf-max-dist=9999"]);
    let packets: Vec<Packet> = clean.iter().chain(&hide(&clean[0])).chain(&clean[1..]).cloned().enumerate().map(|(n, p)| Packet { pts: Some(n as u64 * 3600), ..p }).collect();
    assert_eq!(kinds(&packets).forward, 1);
    let points = |packets: &[Packet]| bare(packets).iter().map(|p| raw(p)).collect::<Vec<_>>();
    let once = points(&clean);
    assert!(points(&packets) == [&once[..], &once[..]].concat(), "omskriven till en annan ström");
    gpu::all(Codec::Av1, &[], &packets, "nyckelbild senare");
}

#[test]
fn filmkorn_pa_kortet() {
    let packets = film(MOVING, "yuv420p10le", 24, &["--film-grain-test=5", "--bit-depth=10", "--lag-in-frames=19"]);
    assert!(kinds(&packets).grain > 20);
    gpu::all(Codec::Av1, &[], &packets, "filmkorn");
}

#[test]
fn sorters_strommar() {
    let large = "testsrc2=size=1280x720:rate=25";
    let (mut superres, mut tiles, mut several, mut strong) = (0, 0, 0, 0);
    let cases: [(&str, &str, &str, usize, &[&str]); 10] = [
        ("tio bitar", MOVING, "yuv420p10le", 16, &["--bit-depth=10", "--kf-max-dist=8"]),
        ("rutor", large, "yuv420p", 6, &["--tile-columns=2", "--tile-rows=1"]),
        ("rutor i flera delar", large, "yuv420p10le", 6, &["--tile-columns=1", "--tile-rows=2", "--bit-depth=10", "--num-tile-groups=3"]),
        ("superres", MOVING, "yuv420p", 12, &["--superres-mode=2"]),
        ("tåliga bilder", MOVING, "yuv420p", 12, &["--error-resilient=1", "--lag-in-frames=0"]),
        ("segment och delta", MOVING, "yuv420p", 12, &["--aq-mode=1", "--deltaq-mode=1", "--enable-qm=1"]),
        ("skärm", MOVING, "yuv420p", 10, &["--tune-content=screen"]),
        ("utan förlust", MOVING, "yuv420p", 4, &["--lossless=1"]),
        ("brus", "testsrc2=size=352x288:rate=25,noise=alls=40:allf=t", "yuv420p", 10, &["--end-usage=q", "--cq-level=60", "--cpu-used=2"]),
        ("inte jämna block", "testsrc2=size=130x74:rate=25", "yuv420p", 12, &["--sb-size=64"]),
    ];
    for (name, source, format, frames, options) in cases {
        let packets = film(source, format, frames, options);
        let found = kinds(&packets);
        (superres, tiles, several, strong) = (superres + found.superres, tiles + found.tiles, several + found.several, strong + found.strong);
        println!("{name}: {found:?}");
        let software = alone(Codec::Av1, &[], &packets);
        for setup in gpu::setups() {
            assert!(gpu::whole(Codec::Av1, &[], &packets, &software, setup, name) >= frames, "{name}");
        }
    }
    assert!(superres > 2 && tiles > 10 && several > 4 && strong > 0, "{superres} {tiles} {several} {strong}");
}

/// From a file, where the sequence header can be only in the track description.
#[test]
fn ur_filer() {
    let stream = aomenc(MOVING, "yuv420p", 20, &["--kf-max-dist=10"]);
    for (container, strip) in [("matroska", false), ("mp4", false), ("mp4", true), ("mpegts", false)] {
        let (track, mut packets) = read(&remux(&stream, container));
        if strip {
            for packet in &mut packets {
                packet.data = av1::obu::split(&packet.data).filter(|unit| unit[0] >> 3 & 15 != 1).flatten().copied().collect();
            }
        }
        let software = alone(Codec::Av1, &track.private, &packets);
        assert_eq!(software.len(), 20);
        assert!(gpu::whole(Codec::Av1, &track.private, &packets, &software, Setup::default(), container) >= 20);
        let cards = gpu::cards(Duration::from_secs(600), |_| Setup { fail: Some((Fail::Decode, 14)), ..Setup::default() });
        let (pictures, _) = play(Codec::Av1, &track.private, &packets, &cards.choice, Duration::ZERO);
        cards.sound(container);
        same(&pictures, &software, container);
    }
}

/// The software gets what the GPU cannot handle.
#[test]
fn andra_strommar_far_programvaran() {
    let cases: [(&str, &str, &[&str]); 5] = [
        ("4:4:4", "yuv444p", &["--profile=1"]),
        ("tolv bitar", "yuv420p12le", &["--profile=2", "--bit-depth=12"]),
        ("svartvitt", "yuv420p", &["--monochrome"]),
        ("skalade bilder", "yuv420p", &["--resize-mode=1", "--resize-denominator=14", "--resize-kf-denominator=9"]),
        ("skalat på måfå", "yuv420p", &["--resize-mode=2"]),
    ];
    for (name, format, options) in cases {
        let packets = film(MOVING, format, 12, options);
        let cards = gpu::cards(Duration::from_secs(600), |_| Setup::default());
        let (pictures, routes) = play(Codec::Av1, &[], &packets, &cards.choice, Duration::ZERO);
        cards.sound(name);
        same(&pictures, &alone(Codec::Av1, &[], &packets), name);
        assert!(routes.last().is_some_and(|r| r.card.is_none()), "{name}: {routes:?}");
    }
}

/// The GPU disappears, and is taken into use again at the next key frame.
#[test]
fn kortet_kommer_tillbaka() {
    let packets = film(MOVING, "yuv420p", 60, &["--kf-max-dist=12", "--lag-in-frames=10"]);
    let cards = gpu::cards(Duration::ZERO, |time| Setup { fail: (time == 0).then_some((Fail::Decode, 7)), ..Setup::default() });
    let (pictures, routes) = play(Codec::Av1, &[], &packets, &cards.choice, Duration::ZERO);
    cards.sound("tillbaka");
    same(&pictures, &alone(Codec::Av1, &[], &packets), "tillbaka");
    assert_eq!(routes.iter().map(|r| r.card.is_some()).collect::<Vec<_>>(), [true, false, true], "{routes:?}");
}

/// Missing packets: what is whole is as in the software. The GPU does not reliably
/// notice changed bits, but nothing may break because of them.
#[test]
fn trasiga_strommar_till_kortet() {
    let clean = film(MOVING, "yuv420p", 48, HIDDEN);
    let mut seed = 7u32;
    let mut random = |below: usize| {
        seed ^= seed << 13;
        seed ^= seed >> 17;
        seed ^= seed << 5;
        seed as usize % below
    };
    let mut shown = 0;
    for round in 0..40 {
        let mut packets = clean.clone();
        for _ in 0..1 + random(3) {
            let at = random(packets.len() - 1);
            if round % 2 == 0 {
                packets.remove(at);
                packets[at].discontinuity = true;
            } else {
                let place = random(packets[at].data.len());
                packets[at].data[place] ^= 1 << random(8);
            }
        }
        let software = alone(Codec::Av1, &[], &packets);
        let setups: Vec<_> = gpu::setups().into_iter().filter(|s| s.status).collect();
        gpu::either(Codec::Av1, &packets, setups[round % setups.len()], &format!("omgång {round}"), |card, what| {
            let right: Vec<&Seen> = software.iter().filter(|s| !s.damaged).collect();
            for picture in card.iter().filter(|s| round % 2 == 0 && !s.damaged) {
                assert!(right.contains(&picture), "{what}: en bild som programvaran inte har, {picture:?}");
            }
            shown += card.len();
        });
    }
    assert!(shown > 20 * 20, "bara {shown} bilder");
}

/// The same streams through Direct3D 11, on a mock Windows.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn ytor() {
    let packets = film(MOVING, "yuv420p", 30, HIDDEN);
    gpu::ytor::all(Codec::Av1, &packets, "vanlig ström");
    gpu::ytor::back(Codec::Av1, &packets, "vanlig ström");
    let large = "testsrc2=size=1280x720:rate=25";
    let cases: [(&str, &str, &str, usize, &[&str]); 7] = [
        ("tio bitar", MOVING, "yuv420p10le", 16, &["--bit-depth=10", "--kf-max-dist=8"]),
        ("rutor i flera delar", large, "yuv420p10le", 6, &["--tile-columns=1", "--tile-rows=2", "--bit-depth=10", "--num-tile-groups=3"]),
        ("tåliga bilder", MOVING, "yuv420p", 12, &["--error-resilient=1", "--lag-in-frames=0"]),
        ("segment och delta", MOVING, "yuv420p", 12, &["--aq-mode=1", "--deltaq-mode=1", "--enable-qm=1"]),
        ("skärm", MOVING, "yuv420p", 10, &["--tune-content=screen"]),
        ("brus", "testsrc2=size=352x288:rate=25,noise=alls=40:allf=t", "yuv420p", 10, &["--end-usage=q", "--cq-level=60", "--cpu-used=2"]),
        ("inte jämna block", "testsrc2=size=130x74:rate=25", "yuv420p", 12, &["--sb-size=64"]),
    ];
    let mut strong = 0;
    for (name, source, format, frames, options) in cases {
        let packets = film(source, format, frames, options);
        strong += kinds(&packets).strong;
        assert!(gpu::ytor::whole(Codec::Av1, &packets, name) >= frames, "{name}");
    }
    assert!(strong > 0);
}

/// Film grain and superres are not checked against any real GPU through
/// Direct3D or VA-API, so they take the software.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn ytor_det_som_programvaran_tar() {
    let grain = film(MOVING, "yuv420p10le", 24, &["--film-grain-test=5", "--bit-depth=10", "--lag-in-frames=19"]);
    let superres = film(MOVING, "yuv420p", 12, &["--superres-mode=2"]);
    for (packets, name) in [(grain, "filmkorn"), (superres, "superres")] {
        gpu::ytor::software(Codec::Av1, &packets, name);
    }
}

/// The same streams through MediaCodec, on a mock phone.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn telefon() {
    use gpu::ndk;
    let packets = film(MOVING, "yuv420p", 30, HIDDEN);
    ndk::all(Codec::Av1, &packets, "vanlig ström");
    ndk::back(Codec::Av1, &film(MOVING, "yuv420p", 60, &["--kf-max-dist=12", "--lag-in-frames=10"]), "vanlig ström");
    ndk::pause(Codec::Av1, &[&packets[..20], &packets, &packets[..7]], "uppehåll");
    let clean = film(MOVING, "yuv420p", 14, &["--lag-in-frames=10", "--kf-max-dist=9999"]);
    let later: Vec<Packet> = clean.iter().chain(&hide(&clean[0])).chain(&clean[1..]).cloned().enumerate().map(|(n, p)| Packet { pts: Some(n as u64 * 3600), ..p }).collect();
    for (packets, name) in [
        (later, "nyckelbild senare"),
        (film(MOVING, "yuv420p10le", 24, &["--film-grain-test=5", "--bit-depth=10", "--lag-in-frames=19"]), "filmkorn"),
        (film(MOVING, "yuv420p", 12, &["--superres-mode=2"]), "superres"),
        (film(MOVING, "yuv420p", 12, &["--error-resilient=1", "--lag-in-frames=0"]), "tåliga bilder"),
        (film("testsrc2=size=131x75:rate=25", "yuv420p", 12, &["--sb-size=64"]), "udda mått"),
    ] {
        let software = alone(Codec::Av1, &[], &packets);
        for setup in ndk::setups() {
            assert!(ndk::whole(Codec::Av1, &packets, &software, setup, name) > 5, "{name}");
        }
    }
}
