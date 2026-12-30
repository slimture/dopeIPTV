//! H.264 on a fake GPU: the same pictures as in software, whatever happens.
use crate::common::{all, alone, choice, play, same, sound, whole_same, Log};
use crate::tools::{self, Random};
use crate::{corrupt, holes, invented, writer};
use dopeplayer::demux::{Codec, Packet};
use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::Duration;

fn whole(options: &[&str]) -> Vec<Packet> {
    tools::packets(&tools::encode("testsrc2=size=160x96:rate=25", 60, options))
}

#[test]
fn kortet_gar_sonder_i_helbilder() {
    all(Codec::H264, &[], &whole(&["-x264-params", "bframes=3:b-pyramid=normal:keyint=12:ref=4:slices=2:weightp=2"]), "B-bilder", false);
    all(Codec::H264, &[], &whole(&["-x264-params", "bframes=2:keyint=15:open-gop=1"]), "öppna grupper", true);
}

#[test]
fn kortet_gar_sonder_i_falt() {
    all(Codec::H264, &[], &whole(&["-flags", "+ilme+ildct", "-x264-params", "bframes=2:ref=3:keyint=15"]), "MBAFF", false);
    all(Codec::H264, &[], &holes::broadcast(), "fältpar", true);
}

#[test]
fn pahittade_strommar_pa_kortet() {
    let mut used = 0;
    for n in 0..60 {
        let packets = [Packet { data: writer::stream(&invented::made(n)), ..Packet::default() }];
        let software = alone(Codec::H264, &[], &packets);
        let log = Arc::new(Log::default());
        let (pictures, _) = play(Codec::H264, &[], &packets, &choice(&log, Duration::from_secs(600), |_| None), Duration::ZERO);
        same(&pictures, &software, &format!("omgång {n}"));
        sound(&log);
        used += log.decoded.load(Ordering::Relaxed);
    }
    println!("{used} bilder på kortet");
    assert!(used > 300);
}

#[test]
fn trasiga_strommar_pa_kortet() {
    let (mut shown, mut differ) = (0, 0);
    for n in 0..200 {
        let mut r = Random::round(0xcafe, n);
        let nals = corrupt::broken(&mut r);
        let packets: Vec<Packet> = nals
            .iter()
            .enumerate()
            .map(|(at, nal)| Packet { data: writer::stream([nal]), pts: Some(at as u64 * 3600), ..Packet::default() })
            .collect();
        let software = alone(Codec::H264, &[], &packets);
        let log = Arc::new(Log::default());
        let (pictures, _) = play(Codec::H264, &[], &packets, &choice(&log, Duration::from_secs(600), |_| None), Duration::ZERO);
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
fn vulkan_helbilder() {
    crate::gpu::all(Codec::H264, &[], &whole(&["-x264-params", "bframes=3:b-pyramid=normal:keyint=12:ref=4:slices=2:weightp=2"]), "B-bilder");
}

#[cfg(not(target_vendor = "apple"))]
#[test]
fn vulkan_falt() {
    crate::gpu::all(Codec::H264, &[], &whole(&["-flags", "+ilme+ildct", "-x264-params", "bframes=2:ref=3:keyint=15"]), "MBAFF");
    crate::gpu::all(Codec::H264, &[], &holes::broadcast(), "fältpar");
}

#[cfg(not(target_vendor = "apple"))]
#[test]
fn vulkan_pahittade_strommar() {
    let mut used = 0;
    for n in 0..120 {
        let packets = [Packet { data: writer::stream(&invented::made(n)), ..Packet::default() }];
        let software = alone(Codec::H264, &[], &packets);
        let setups = crate::gpu::setups();
        used += crate::gpu::either(Codec::H264, &packets, setups[n as usize % setups.len()], &format!("omgång {n}"), |card, what| same(card, &software, what));
    }
    println!("{used} bilder på kortet");
    assert!(used > 200);
}

#[cfg(not(target_vendor = "apple"))]
#[test]
fn vulkan_trasiga_strommar() {
    let (mut used, mut differ) = (0, 0);
    for n in 0..200 {
        let nals = corrupt::broken(&mut Random::round(0xcafe, n));
        let packets: Vec<Packet> =
            nals.iter().enumerate().map(|(at, nal)| Packet { data: writer::stream([nal]), pts: Some(at as u64 * 3600), ..Packet::default() }).collect();
        let software = alone(Codec::H264, &[], &packets);
        // Only a GPU that says how it went can show the same pictures.
        let setups: Vec<_> = crate::gpu::setups().into_iter().filter(|s| s.status).collect();
        used += crate::gpu::either(Codec::H264, &packets, setups[n as usize % setups.len()], &format!("omgång {n}"), |card, what| differ += usize::from(whole_same(card, &software, what)));
    }
    println!("{used} bilder på kortet, {differ} strömmar med en bild färre");
    assert!(used > 500 && differ < 5);
}

/// The same streams through Direct3D 11, on a fake Windows.
#[cfg(not(target_vendor = "apple"))]
#[cfg(not(target_vendor = "apple"))]
#[test]
fn ytor() {
    crate::gpu::ytor::all(Codec::H264, &whole(&["-x264-params", "bframes=3:b-pyramid=normal:keyint=12:ref=4:slices=2:weightp=2"]), "B-bilder");
    crate::gpu::ytor::all(Codec::H264, &holes::broadcast(), "fältpar");
    crate::gpu::ytor::back(Codec::H264, &whole(&["-x264-params", "bframes=2:keyint=15"]), "slutna grupper");
}

#[cfg(not(target_vendor = "apple"))]
#[cfg(not(target_vendor = "apple"))]
#[test]
fn ytor_sorters_strommar() {
    crate::gpu::ytor::whole(Codec::H264, &whole(&["-flags", "+ilme+ildct", "-x264-params", "bframes=2:ref=3:keyint=15"]), "MBAFF");
    crate::gpu::ytor::whole(Codec::H264, &whole(&["-x264-params", "cabac=0:8x8dct=0:bframes=0:constrained-intra=1"]), "CAVLC");
    crate::gpu::ytor::whole(Codec::H264, &whole(&["-x264-params", "cqm=jvt:8x8dct=1:bframes=2:direct=temporal"]), "egna tabeller");
    let small = whole(&["-x264-params", "bframes=2:keyint=15"]);
    let large = tools::packets(&tools::encode("testsrc2=size=320x176:rate=25", 40, &["-x264-params", "bframes=2:keyint=15:ref=2"]));
    assert_eq!(crate::gpu::ytor::whole(Codec::H264, &[&small[..], &large, &small, &large].concat(), "storleksbyten"), 200);
}

#[cfg(not(target_vendor = "apple"))]
#[cfg(not(target_vendor = "apple"))]
#[test]
fn ytor_pahittade_strommar() {
    let mut used = 0;
    for n in 0..120 {
        let packets = [Packet { data: writer::stream(&invented::made(n)), ..Packet::default() }];
        let software = alone(Codec::H264, &[], &packets);
        let setups = crate::gpu::ytor::setups();
        used += crate::gpu::ytor::either(Codec::H264, &packets, setups[n as usize % setups.len()], &format!("omgång {n}"), |card, what| same(card, &software, what));
    }
    println!("{used} bilder på kortet");
    assert!(used > 200);
}

#[cfg(not(target_vendor = "apple"))]
#[cfg(not(target_vendor = "apple"))]
#[test]
fn ytor_trasiga_strommar() {
    let (mut compared, mut used) = (0, 0);
    for n in 0..200 {
        let nals = corrupt::broken(&mut Random::round(0xcafe, n));
        let packets: Vec<Packet> =
            nals.iter().enumerate().map(|(at, nal)| Packet { data: writer::stream([nal]), pts: Some(at as u64 * 3600), ..Packet::default() }).collect();
        let (one, count) = crate::gpu::ytor::as_vulkan(Codec::H264, &packets, &format!("omgång {n}"));
        (compared, used) = (compared + one, used + count);
    }
    println!("{compared} strömmar jämförda, {used} bilder på kortet");
    assert!(compared > 70 && used > 500);
}

/// The test program's report, when the GPU does right and when it breaks.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn rapporten_sager_hur_det_gick() {
    use crate::gpu::{cards, drivrutin::{Fail, Setup}};
    let packets = whole(&["-x264-params", "bframes=2:keyint=15"]);
    let long = Duration::from_secs(600);
    let report = |fail| {
        let cards = cards(long, move |_| Setup { fail, ..Setup::default() });
        let mut out = Vec::new();
        let good = crate::rapport::compare(Codec::H264, &[], &packets, 1, &cards.choice, &mut out).unwrap();
        cards.sound("rapporten");
        (good, String::from_utf8(out).unwrap())
    };
    let (good, text) = report(None);
    println!("{text}");
    assert!(good && text.contains("60 of 60 pictures are exactly equal") && text.contains("låtsaskort"), "{text}");
    let (good, text) = report(Some((Fail::Submit, 30)));
    assert!(!good && text.contains("in software") && text.contains("the GPU was lost"), "{text}");
}

/// The test program's own streams go all the way on a GPU that is good enough. The fake GPU computes in
/// software, and if the computer is fully loaded it does not always finish a 4K picture in the two
/// seconds a GPU gets. Then the stream is redone, but the pictures must be right anyway.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn provstrommarna_blir_ratt() {
    for sample in crate::rapport::SAMPLES {
        for left in (0..3).rev() {
            let cards = crate::gpu::cards(Duration::from_secs(600), |_| Default::default());
            let mut out = Vec::new();
            let good = sample.compare(&cards.choice, false, &mut out).unwrap();
            let text = String::from_utf8_lossy(&out);
            println!("{}\n{text}", sample.name);
            let whole = text.lines().filter_map(|l| l.split_once(" pictures are exactly equal")).any(|(n, rest)| rest.is_empty() && n.split_once(" of ").is_some_and(|(a, b)| a == b));
            assert!(whole, "{}", sample.name);
            if good {
                cards.sound(sample.name);
                break;
            }
            // A GPU that does not answer is left on purpose, and is therefore not torn down.
            for world in cards.worlds.lock().unwrap().iter() {
                assert_eq!(*world.wrong.lock().unwrap(), Vec::<String>::new(), "{}", sample.name);
            }
            let slow = ["the GPU does not answer", "the GPU does not give back its buffers"].iter().any(|why| text.contains(why));
            assert!(left > 0 && slow, "{}", sample.name);
            println!("mäts om: {}, låtsaskortet hann inte", sample.name);
        }
    }
    println!("{}", crate::gpu::describe(Default::default()));
}

/// The size of the picture changes midway, and the viewer changes channel over and over.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn vulkan_storleksbyten_och_kanalbyten() {
    let small = whole(&["-x264-params", "bframes=2:keyint=15"]);
    let large = tools::packets(&tools::encode("testsrc2=size=320x176:rate=25", 40, &["-x264-params", "bframes=2:keyint=15:ref=2"]));
    let packets = [&small[..], &large, &small, &large].concat();
    let software = alone(Codec::H264, &[], &packets);
    for setup in crate::gpu::setups() {
        let count = crate::gpu::whole(Codec::H264, &[], &packets, &software, setup, "storleksbyten");
        assert_eq!(count, 200);
    }
    // The channel is changed in the middle of a group of pictures, while the GPU works.
    let cards = crate::gpu::cards(Duration::from_secs(600), |n| crate::gpu::setups()[n % 5]);
    for n in 0..300 {
        let start = n % 7;
        play(Codec::H264, &[], &small[start..start + 5 + n % 11], &cards.choice, Duration::ZERO);
    }
    assert!(cards.sound("kanalbyten") > 500);
}

/// Writes src/prov/strommar/h264_udda.264: streams that a GPU must handle completely, with
/// separate fields, MBAFF, long-term references and weights, in several sizes.
#[cfg(not(target_vendor = "apple"))]
#[test]
#[ignore = "skriver provprogrammets ström"]
fn skriver_udda() {
    let mut out = Vec::new();
    let mut add = |packets: &[Packet]| {
        for packet in packets {
            out.extend([0, 0, 0, 1, 9, 0xf0]);
            out.extend(&packet.data);
        }
    };
    let mut kept = 0;
    for n in 0..200 {
        let packets = [Packet { data: writer::stream(&invented::made(n)), ..Packet::default() }];
        let software = alone(Codec::H264, &[], &packets);
        // Real GPUs take nothing narrower than 48 pixels.
        if software.iter().any(|p| p.size.0 < 48 || p.damaged) {
            continue;
        }
        let cards = crate::gpu::cards(Duration::from_secs(600), |_| Default::default());
        let (pictures, routes) = play(Codec::H264, &[], &packets, &cards.choice, Duration::ZERO);
        if routes.len() == 1 && routes[0].card.is_some() && pictures == software && kept < 25 {
            kept += 1;
            add(&packets);
        }
    }
    println!("{kept} strömmar, {} byte", out.len());
    std::fs::write("src/prov/strommar/h264_udda.264", out).unwrap();
}

/// The same streams through MediaCodec, on a fake phone.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn telefon() {
    use crate::gpu::ndk::{self, Setup};
    let closed = whole(&["-x264-params", "bframes=2:keyint=15"]);
    ndk::all(Codec::H264, &whole(&["-x264-params", "bframes=3:b-pyramid=normal:keyint=12:ref=4:slices=2:weightp=2"]), "B-bilder");
    ndk::all(Codec::H264, &holes::broadcast(), "fältpar");
    ndk::back(Codec::H264, &closed, "slutna grupper");
    ndk::pause(Codec::H264, &[&closed[..20], &closed, &closed[..7]], "uppehåll");
    ndk::refused(Codec::H264, &closed, Setup { software: true, ..Setup::default() }, "only has a software decoder");
}

#[cfg(not(target_vendor = "apple"))]
#[test]
fn telefon_sorters_strommar() {
    use crate::gpu::ndk;
    let small = whole(&["-x264-params", "bframes=2:keyint=15"]);
    let odd = tools::packets(&tools::encode("testsrc2=size=318x178:rate=25", 40, &["-x264-params", "bframes=2:keyint=15:ref=2"]));
    for (packets, name) in [
        (whole(&["-flags", "+ilme+ildct", "-x264-params", "bframes=2:ref=3:keyint=15"]), "MBAFF"),
        (whole(&["-x264-params", "cabac=0:8x8dct=0:bframes=0:constrained-intra=1"]), "CAVLC"),
        (whole(&["-x264-params", "cqm=jvt:8x8dct=1:bframes=2:direct=temporal"]), "egna tabeller"),
        (whole(&["-x264-params", "bframes=2:keyint=15:open-gop=1"]), "öppna grupper"),
        ([&small[..], &odd, &small, &odd].concat(), "storleksbyten"),
    ] {
        let software = alone(Codec::H264, &[], &packets);
        for setup in ndk::setups() {
            assert_eq!(ndk::whole(Codec::H264, &packets, &software, setup, name), packets.len(), "{name}");
        }
    }
}

/// The viewer comes in the middle of a stream whose key frames are open. A decoder chip that does not
/// start on such a one does not get another.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn telefon_borjar_pa_en_oppen_nyckelbild() {
    use crate::gpu::ndk::{self, Setup};
    let packets = whole(&["-x264-params", "bframes=2:keyint=15:open-gop=1"]);
    let late = &packets[8..];
    let software = alone(Codec::H264, &[], late);
    ndk::whole(Codec::H264, late, &software, ndk::setups()[1], "mitt i");
    let phone = ndk::phone(Setup { only_idr: true, ..ndk::setups()[1] }, false, ndk::LONG);
    for (time, why) in ["the chip did not start on the picture", "the chip only starts on whole key frames"].into_iter().enumerate() {
        let begun = std::time::Instant::now();
        let (pictures, routes) = phone.play(Codec::H264, late);
        same(&pictures, &software, why);
        assert!(routes.last().is_some_and(|r| r.why == why), "{routes:?}");
        assert!(time == 0 || begun.elapsed() < Duration::from_millis(900), "kretsen provades igen");
    }
    phone.sound("bara IDR");
}

#[cfg(not(target_vendor = "apple"))]
#[test]
fn telefon_pahittade_och_trasiga_strommar() {
    use crate::gpu::ndk;
    let (mut held, mut whole, mut compared) = (0, 0, 0);
    let setups = ndk::setups();
    for n in 0..120 {
        let packets = [Packet { data: writer::stream(&invented::made(n)), ..Packet::default() }];
        let software = alone(Codec::H264, &[], &packets);
        held += usize::from(ndk::either(Codec::H264, &packets, setups[n as usize % 4], &format!("omgång {n}"), |card, what| same(card, &software, what)));
    }
    for n in 0..200 {
        let nals = corrupt::broken(&mut Random::round(0xcafe, n));
        let packets: Vec<Packet> =
            nals.iter().enumerate().map(|(at, nal)| Packet { data: writer::stream([nal]), pts: Some(at as u64 * 3600), ..Packet::default() }).collect();
        whole += usize::from(ndk::either(Codec::H264, &packets, setups[n as usize % 4], &format!("trasig {n}"), |card, _| compared += card.len()));
    }
    println!("{held} av 120 påhittade och {whole} av 200 trasiga hela vägen på kretsen, {compared} bilder i de trasiga");
    assert!(held > 10 && compared > 500);
}

/// The viewer changes channel over and over, while the decoder chip works.
#[cfg(not(target_vendor = "apple"))]
#[test]
fn telefon_kanalbyten() {
    let small = whole(&["-x264-params", "bframes=2:keyint=15"]);
    let phone = crate::gpu::ndk::phone(crate::gpu::ndk::setups()[1], false, Duration::from_secs(600));
    for n in 0..200 {
        let mut decoder = dopeplayer::video::Decoder::new(Codec::H264, &[]).unwrap();
        decoder.use_card(&phone.choice);
        small[n % 7..][..5 + n % 23].iter().for_each(|packet| decoder.push(packet));
        for _ in 0..n % 5 {
            decoder.next_picture(false);
        }
    }
    assert!(phone.sound("kanalbyten") > 200);
}
