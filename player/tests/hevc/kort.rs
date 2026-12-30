//! HEVC on a fake GPU: the same pictures as in software, whatever happens.
use crate::common::{all, alone, choice, play, sound, whole_same, Log};
use crate::tools::{self, Random};
use crate::trasigt;
use dopeplayer::demux::{Codec, Packet};
use std::sync::Arc;
use std::time::Duration;

fn made(options: &[&str], params: &str) -> Vec<Packet> {
    tools::packets(&tools::encode("testsrc2=size=160x96:rate=25", 50, options, params))
}

#[test]
fn kortet_gar_sonder() {
    all(Codec::Hevc, &[], &made(&[], "ctu=32:bframes=4:b-pyramid=1:ref=4:keyint=12:min-keyint=12:open-gop=1:weightb=1"), "öppna grupper", true);
    all(Codec::Hevc, &[], &made(&["-pix_fmt", "yuv420p10le"], "ctu=16:slices=2:bframes=2:keyint=15:open-gop=0:aud=1"), "tio bitar", false);
}

#[test]
fn kortet_gar_sonder_i_falt() {
    let source = "testsrc2=size=160x96:rate=50,interlace";
    all(Codec::Hevc, &[], &tools::packets(&tools::encode(source, 40, &["-flags", "+ilme"], "interlace=tff:bframes=2:keyint=16")), "fält", true);
}

#[test]
fn trasiga_strommar_pa_kortet() {
    let (mut shown, mut differ) = (0, 0);
    let sources = trasigt::sources();
    for n in 0..150 {
        let mut r = Random::round(0xcafe, n);
        let mut nals = sources[r.below(trasigt::OWN)].clone();
        for _ in 0..1 + r.below(4) {
            trasigt::damage(&mut r, &mut nals, sources);
        }
        let packets: Vec<Packet> = nals
            .iter()
            .enumerate()
            .map(|(at, nal)| Packet { data: tools::stream([nal.as_slice()]), pts: Some(at as u64 * 3600), ..Packet::default() })
            .collect();
        let software = alone(Codec::Hevc, &[], &packets);
        let log = Arc::new(Log::default());
        let (pictures, _) = play(Codec::Hevc, &[], &packets, &choice(&log, Duration::from_secs(600), |_| None), Duration::ZERO);
        sound(&log);
        shown += pictures.len();
        differ += usize::from(whole_same(&pictures, &software, &format!("omgång {n}")));
    }
    println!("{shown} bilder, {differ} strömmar med en bild färre");
    assert!(differ < 5);
}

/// The same streams through Vulkan, on the fake driver.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn vulkan() {
    crate::gpu::all(Codec::Hevc, &[], &made(&[], "ctu=32:bframes=4:b-pyramid=1:ref=4:keyint=12:min-keyint=12:open-gop=1:weightb=1"), "öppna grupper");
    crate::gpu::all(Codec::Hevc, &[], &made(&["-pix_fmt", "yuv420p10le"], "ctu=16:slices=2:bframes=2:keyint=15:open-gop=0:aud=1"), "tio bitar");
}

#[cfg(not(target_vendor = "apple"))]
#[test]
fn vulkan_trasiga_strommar() {
    let (mut used, mut differ) = (0, 0);
    let sources = trasigt::sources();
    for n in 0..150 {
        let mut r = Random::round(0xcafe, n);
        let mut nals = sources[r.below(trasigt::OWN)].clone();
        for _ in 0..1 + r.below(4) {
            trasigt::damage(&mut r, &mut nals, sources);
        }
        let packets: Vec<Packet> =
            nals.iter().enumerate().map(|(at, nal)| Packet { data: tools::stream([nal.as_slice()]), pts: Some(at as u64 * 3600), ..Packet::default() }).collect();
        let software = alone(Codec::Hevc, &[], &packets);
        let setups: Vec<_> = crate::gpu::setups().into_iter().filter(|s| s.status).collect();
        used += crate::gpu::either(Codec::Hevc, &packets, setups[n as usize % setups.len()], &format!("omgång {n}"), |card, what| differ += usize::from(whole_same(card, &software, what)));
    }
    println!("{used} bilder på kortet, {differ} strömmar med en bild färre");
    assert!(used > 500 && differ < 5);
}

/// The same streams through Direct3D 11, on a fake Windows.
#[cfg(not(target_vendor = "apple"))]
#[cfg(not(target_vendor = "apple"))]
#[test]
fn ytor() {
    crate::gpu::ytor::all(Codec::Hevc, &made(&[], "ctu=32:bframes=4:b-pyramid=1:ref=4:keyint=12:min-keyint=12:open-gop=1:weightb=1"), "öppna grupper");
    crate::gpu::ytor::all(Codec::Hevc, &made(&["-pix_fmt", "yuv420p10le"], "ctu=16:slices=2:bframes=2:keyint=15:open-gop=0:aud=1"), "tio bitar");
    crate::gpu::ytor::back(Codec::Hevc, &made(&[], "ctu=16:bframes=2:keyint=15:open-gop=0"), "slutna grupper");
    crate::gpu::ytor::whole(Codec::Hevc, &made(&[], "ctu=16:scaling-list=default:wpp=1:tskip=1:amp=1:rect=1:bframes=2"), "tabeller och vågor");
}

#[cfg(not(target_vendor = "apple"))]
#[cfg(not(target_vendor = "apple"))]
#[test]
fn ytor_trasiga_strommar() {
    let (mut compared, mut used) = (0, 0);
    let sources = trasigt::sources();
    for n in 0..150 {
        let mut r = Random::round(0xcafe, n);
        let mut nals = sources[r.below(trasigt::OWN)].clone();
        for _ in 0..1 + r.below(4) {
            trasigt::damage(&mut r, &mut nals, sources);
        }
        let packets: Vec<Packet> =
            nals.iter().enumerate().map(|(at, nal)| Packet { data: tools::stream([nal.as_slice()]), pts: Some(at as u64 * 3600), ..Packet::default() }).collect();
        let (one, count) = crate::gpu::ytor::as_vulkan(Codec::Hevc, &packets, &format!("omgång {n}"));
        (compared, used) = (compared + one, used + count);
    }
    println!("{compared} strömmar jämförda, {used} bilder på kortet");
    assert!(compared > 70 && used > 500);
}

/// The same streams through MediaCodec, on a fake phone.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn telefon() {
    use crate::gpu::ndk::{self, Setup};
    let ten = made(&["-pix_fmt", "yuv420p10le"], "ctu=16:slices=2:bframes=2:keyint=15:open-gop=0:aud=1");
    let closed = made(&[], "ctu=16:bframes=2:keyint=15:open-gop=0");
    ndk::all(Codec::Hevc, &made(&[], "ctu=32:bframes=4:b-pyramid=1:ref=4:keyint=12:min-keyint=12:open-gop=1:weightb=1"), "öppna grupper");
    ndk::all(Codec::Hevc, &ten, "tio bitar");
    ndk::back(Codec::Hevc, &closed, "slutna grupper");
    ndk::pause(Codec::Hevc, &[&closed[..20], &closed, &closed[..7]], "uppehåll");
    ndk::refused(Codec::Hevc, &ten, Setup { shallow: true, ..Setup::default() }, "the chip only gives eight bits");
    let odd = tools::packets(&tools::encode("testsrc2=size=318x178:rate=25", 40, &["-pix_fmt", "yuv420p10le"], "ctu=16:bframes=2:keyint=15"));
    for (packets, name) in [(made(&[], "ctu=16:scaling-list=default:wpp=1:tskip=1:amp=1:rect=1:bframes=2"), "tabeller och vågor"), ([&closed[..], &odd, &ten, &closed].concat(), "storlek och bitar byts")] {
        let software = alone(Codec::Hevc, &[], &packets);
        for setup in ndk::setups() {
            assert_eq!(ndk::whole(Codec::Hevc, &packets, &software, setup, name), packets.len(), "{name}");
        }
    }
}

#[cfg(not(target_vendor = "apple"))]
#[test]
fn telefon_trasiga_strommar() {
    use crate::gpu::ndk;
    let (mut whole, mut shown) = (0, 0);
    let sources = trasigt::sources();
    for n in 0..150 {
        let mut r = Random::round(0xcafe, n);
        let mut nals = sources[r.below(trasigt::OWN)].clone();
        for _ in 0..1 + r.below(4) {
            trasigt::damage(&mut r, &mut nals, sources);
        }
        let packets: Vec<Packet> =
            nals.iter().enumerate().map(|(at, nal)| Packet { data: tools::stream([nal.as_slice()]), pts: Some(at as u64 * 3600), ..Packet::default() }).collect();
        whole += usize::from(ndk::either(Codec::Hevc, &packets, ndk::setups()[n as usize % 4], &format!("omgång {n}"), |card, _| shown += card.len()));
    }
    println!("{whole} av 150 hela vägen på kretsen, {shown} bilder");
    assert!(shown > 500);
}
