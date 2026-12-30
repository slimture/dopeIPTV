//! VP9 on the GPU: all the way through src/video/gpu, on the pretend GPU.
use crate::common::{Seen, alone, play, same};
use crate::gpu::{self, drivrutin::Setup};
use crate::kodade::encode;
use crate::slump::{BASE, Kind, stream};
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::video::card::{Choice, Event, Route};
use dopeplayer::video::{Decoder, vp9};
use std::time::Duration;

const MOVING: &str = "testsrc2=size=352x288:rate=25";

fn film(source: &str, frames: usize, options: &[&str]) -> Vec<Packet> {
    let file = encode(source, frames, "webm", "libvpx-vp9", options);
    crate::tools::packets(&file).into_iter().enumerate().map(|(n, data)| Packet { data, pts: Some(90_000 + n as u64 * 3600), ..Packet::default() }).collect()
}

const HIDDEN: &[&str] = &["-auto-alt-ref", "6", "-lag-in-frames", "25", "-deadline", "good", "-cpu-used", "2", "-g", "24"];

#[test]
fn vp9_pa_alla_sorters_kort() {
    let packets = film(MOVING, 40, HIDDEN);
    gpu::all(Codec::Vp9, &[], &packets, "vanlig ström");
}

#[test]
fn sorters_strommar() {
    for (name, source, frames, options) in [
        ("tio bitar", MOVING, 20, &["-pix_fmt", "yuv420p10le", "-g", "8"][..]),
        ("rutor", "testsrc2=size=1280x720:rate=25", 8, &["-tile-columns", "2", "-tile-rows", "2"]),
        ("oberoende bilder", MOVING, 20, &["-error-resilient", "default", "-frame-parallel", "1"]),
        ("segment", MOVING, 20, &["-aq-mode", "3", "-b:v", "400k"]),
        ("utan förlust", MOVING, 8, &["-lossless", "1"]),
        ("inte jämna block", "testsrc2=size=130x74:rate=25", 12, &[]),
    ] {
        let packets = film(source, frames, options);
        let software = alone(Codec::Vp9, &[], &packets);
        for setup in gpu::setups() {
            assert!(gpu::whole(Codec::Vp9, &[], &packets, &software, setup, name) >= frames, "{name}");
        }
    }
}

/// Random pictures with everything in the header: hidden pictures that are shown later, independent
/// pictures, reset probabilities, tiles and references in both directions.
#[test]
fn slumpade_strommar() {
    let kinds = [BASE, Kind { profile: 2, depth: 10, ..BASE }, Kind { resize: true, ..BASE }];
    let (mut decoded, mut hidden, mut again, mut whole) = (0, 0, 0, 0);
    for seed in 1..240 {
        let kind = &kinds[seed as usize % 3];
        let packets: Vec<Packet> =
            stream(kind, seed, 12).into_iter().enumerate().map(|(n, data)| Packet { data, pts: Some(n as u64 * 3600), ..Packet::default() }).collect();
        let mut front = vp9::Frontend::default();
        packets.iter().for_each(|p| front.push(&p.data, p.pts));
        while let Some(event) = front.next() {
            match event {
                Event::Decode(p) => hidden += usize::from(!p.header.show),
                Event::Show(s) => again += usize::from(s.again.is_some()),
                _ => {}
            }
        }
        let software = alone(Codec::Vp9, &[], &packets);
        whole += software.iter().filter(|s| !s.damaged).count();
        let setups = gpu::setups();
        decoded += gpu::either(Codec::Vp9, &packets, setups[seed as usize % setups.len()], &format!("slump {seed}"), |card, what| same(card, &software, what));
    }
    println!("{decoded} bilder på kortet, {whole} hela, {hidden} dolda, {again} visade igen");
    assert!(decoded > 500 && hidden > 50 && again > 20);
}

/// What the GPU cannot handle goes to the software, from the first picture.
#[test]
fn andra_farger_far_programvaran() {
    for options in [&["-pix_fmt", "yuv444p"][..], &["-pix_fmt", "yuv420p12le"]] {
        let packets = film(MOVING, 6, options);
        let cards = gpu::cards(Duration::from_secs(600), |_| Setup::default());
        let (pictures, routes) = play(Codec::Vp9, &[], &packets, &cards.choice, Duration::ZERO);
        cards.sound("andra färger");
        same(&pictures, &alone(Codec::Vp9, &[], &packets), "andra färger");
        assert!(routes.last().is_some_and(|r| r.card.is_none()), "{routes:?}");
    }
    let mut vp8 = Decoder::new(Codec::Vp8, &[]).unwrap();
    assert!(vp8.use_card(&Choice::Yes).is_some_and(|r| r.card.is_none()));
}

/// The GPU disappears, and is taken into use again at the next key frame.
#[test]
fn kortet_kommer_tillbaka() {
    let packets = film(MOVING, 60, HIDDEN);
    let cards = gpu::cards(Duration::ZERO, |time| Setup { fail: (time == 0).then_some((gpu::drivrutin::Fail::Decode, 7)), ..Setup::default() });
    let (pictures, routes) = play(Codec::Vp9, &[], &packets, &cards.choice, Duration::ZERO);
    cards.sound("tillbaka");
    same(&pictures, &alone(Codec::Vp9, &[], &packets), "tillbaka");
    let kinds: Vec<bool> = routes.iter().map(|r: &Route| r.card.is_some()).collect();
    assert_eq!(kinds, [true, false, true], "{routes:?}");
}

/// Packets that are missing: what is whole is as in the software. Bits that change are not surely
/// noticed by the GPU, but nothing may break from them.
#[test]
fn trasiga_strommar() {
    let clean = film(MOVING, 48, HIDDEN);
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
        let software = alone(Codec::Vp9, &[], &packets);
        let setups: Vec<_> = gpu::setups().into_iter().filter(|s| s.status).collect();
        gpu::either(Codec::Vp9, &packets, setups[round % setups.len()], &format!("omgång {round}"), |card, what| {
            // The GPU waits for a key frame after a loss. The software can recover sooner.
            let right: Vec<&Seen> = software.iter().filter(|s| !s.damaged).collect();
            for picture in card.iter().filter(|s| round % 2 == 0 && !s.damaged) {
                assert!(right.contains(&picture), "{what}: en bild som programvaran inte har, {picture:?} mot {:?}", software.iter().filter(|s| s.time == picture.time).collect::<Vec<_>>());
            }
            shown += card.len();
        });
    }
    assert!(shown > 40 * 20, "bara {shown} bilder");
}

/// The same streams through Direct3D 11, on a pretend Windows.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn ytor() {
    let packets = film(MOVING, 40, HIDDEN);
    gpu::ytor::all(Codec::Vp9, &packets, "vanlig ström");
    gpu::ytor::back(Codec::Vp9, &packets, "vanlig ström");
    for (name, source, frames, options) in [
        ("tio bitar", MOVING, 20, &["-pix_fmt", "yuv420p10le", "-g", "8"][..]),
        ("rutor", "testsrc2=size=1280x720:rate=25", 8, &["-tile-columns", "2", "-tile-rows", "2"]),
        ("oberoende bilder", MOVING, 20, &["-error-resilient", "default", "-frame-parallel", "1"]),
        ("segment", MOVING, 20, &["-aq-mode", "3", "-b:v", "400k"]),
        ("inte jämna block", "testsrc2=size=130x74:rate=25", 12, &[]),
    ] {
        assert!(gpu::ytor::whole(Codec::Vp9, &film(source, frames, options), name) >= frames, "{name}");
    }
}

#[cfg(not(target_vendor = "apple"))]
#[test]
fn ytor_slumpade_strommar() {
    let kinds = [BASE, Kind { profile: 2, depth: 10, ..BASE }, Kind { resize: true, ..BASE }];
    let mut decoded = 0;
    for seed in 1..240 {
        let packets: Vec<Packet> =
            stream(&kinds[seed as usize % 3], seed, 12).into_iter().enumerate().map(|(n, data)| Packet { data, pts: Some(n as u64 * 3600), ..Packet::default() }).collect();
        let software = alone(Codec::Vp9, &[], &packets);
        let setups = gpu::ytor::setups();
        decoded += gpu::ytor::either(Codec::Vp9, &packets, setups[seed as usize % setups.len()], &format!("slump {seed}"), |card, what| same(card, &software, what));
    }
    println!("{decoded} bilder på kortet");
    assert!(decoded > 500);
}

/// The same streams through MediaCodec, on a pretend phone.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn telefon() {
    use gpu::ndk;
    let packets = film(MOVING, 40, HIDDEN);
    ndk::all(Codec::Vp9, &packets, "vanlig ström");
    ndk::back(Codec::Vp9, &film(MOVING, 60, &["-g", "12"]), "vanlig ström");
    ndk::pause(Codec::Vp9, &[&packets[..20], &packets, &packets[..7]], "uppehåll");
    for (name, source, frames, options) in [
        ("tio bitar", MOVING, 20, &["-pix_fmt", "yuv420p10le", "-g", "8"][..]),
        ("segment", MOVING, 20, &["-aq-mode", "3", "-b:v", "400k"]),
        ("udda mått", "testsrc2=size=131x75:rate=25", 12, &[]),
    ] {
        let packets = film(source, frames, options);
        let software = alone(Codec::Vp9, &[], &packets);
        for setup in ndk::setups() {
            assert!(ndk::whole(Codec::Vp9, &packets, &software, setup, name) >= frames, "{name}");
        }
    }
}

#[cfg(not(target_vendor = "apple"))]
#[test]
fn telefon_slumpade_strommar() {
    use gpu::ndk;
    let kinds = [BASE, Kind { profile: 2, depth: 10, ..BASE }, Kind { resize: true, ..BASE }];
    let mut whole = 0;
    for seed in 1..240 {
        let packets: Vec<Packet> =
            stream(&kinds[seed as usize % 3], seed, 12).into_iter().enumerate().map(|(n, data)| Packet { data, pts: Some(n as u64 * 3600), ..Packet::default() }).collect();
        let software = alone(Codec::Vp9, &[], &packets);
        whole += usize::from(ndk::either(Codec::Vp9, &packets, ndk::setups()[seed as usize % 4], &format!("slump {seed}"), |card, what| same(card, &software, what)));
    }
    println!("{whole} av 239 strömmar hela vägen på kretsen");
    assert!(whole > 60);
}
