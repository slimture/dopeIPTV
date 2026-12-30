//! Compares with FFmpeg, which is only used as a reference, on two kinds of streams:
//! those that FFmpeg's encoder makes, and our own random frames that test what it never
//! uses. The noise is turned off in the stream itself, so that every sample can be compared.
use std::cell::{Cell, RefCell};
use std::collections::BTreeSet;

use super::frame::{self, Marks};
use super::header::{Header, Kind, crc};
use super::{Decoder, Format, Noise};

#[path = "../../../tests/common/mod.rs"]
mod common;
#[path = "generator.rs"]
mod generator;
use common::ffmpeg;
use generator::{Case, Random};

thread_local! {
    /// Read the table for hebap 4 like FFmpeg, see `slumpad_hybridtransform`.
    pub static SHIFTED: Cell<bool> = const { Cell::new(false) };
    /// Impossible values in a random frame, when the generator wants them.
    pub static BAD: RefCell<Option<Vec<usize>>> = const { RefCell::new(None) };
}

#[derive(Default)]
pub struct Writer {
    pub bits: Vec<bool>,
}

impl Writer {
    pub fn put(&mut self, value: u32, count: usize) {
        self.bits.extend((0..count).rev().map(|i| value >> i & 1 == 1));
    }

    pub fn copy(&mut self, data: &[u8], range: std::ops::Range<usize>) {
        self.bits.extend(range.map(|i| data[i / 8] >> (7 - i % 8) & 1 == 1));
    }

    pub fn bytes(&self) -> Vec<u8> {
        self.bits.chunks(8).map(|c| c.iter().enumerate().fold(0, |b, (i, &v)| b | u8::from(v) << (7 - i))).collect()
    }
}

/// The last word is redone so that the whole frame is right.
pub fn seal(frame: &mut [u8]) {
    let end = frame.len() - 2;
    let sum = crc(&frame[2..end]);
    frame[end..].copy_from_slice(&sum.to_be_bytes());
}

fn marks(h: &Header, data: &[u8]) -> (Marks, usize) {
    let audio = frame::decode(h, data, &mut Noise { state: 1, on: false }).unwrap();
    (audio.marks, audio.info.full)
}

/// The same stream, but where no value is replaced by noise.
fn without_dither(stream: &[u8], features: &mut BTreeSet<&'static str>) -> Vec<u8> {
    let mut out = Vec::new();
    let mut at = 0;
    while at < stream.len() {
        let h = Header::parse(&stream[at..]).expect("ramarna ska ligga tätt");
        let data = &stream[at..at + h.size];
        at += h.size;
        let (marks, full) = marks(&h, data);
        features.extend(&marks.features);
        let mut w = Writer::default();
        if h.kind == Kind::Ac3 {
            w.copy(data, 0..data.len() * 8);
            for start in marks.dither {
                w.bits[start..start + full].fill(false);
            }
        } else {
            assert_eq!(data[marks.dither_syntax / 8] >> (7 - marks.dither_syntax % 8) & 1, 0);
            w.copy(data, 0..marks.dither_syntax);
            w.put(1, 1);
            let mut from = marks.dither_syntax + 1;
            for (start, end) in marks.dither.into_iter().zip(marks.ends) {
                w.copy(data, from..start);
                w.put(0, full);
                w.copy(data, start..end);
                from = end;
            }
            w.bits.resize((w.bits.len() + 18).div_ceil(16) * 16, false);
            let words = w.bits.len() as u32 / 16 - 1;
            for i in 0..11 {
                w.bits[21 + i] = words >> (10 - i) & 1 == 1;
            }
        }
        let mut frame = w.bytes();
        seal(&mut frame);
        out.extend(frame);
    }
    out
}

fn floats(raw: &[u8]) -> Vec<f32> {
    raw.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect()
}

fn reference(stream: &[u8], enhanced: bool, compression: u32) -> Vec<f32> {
    let name = if enhanced { "eac3" } else { "ac3" };
    floats(&ffmpeg(
        &["-drc_scale", &compression.to_string(), "-f", name, "-i", "pipe:0", "-f", "f32le"],
        stream,
    ))
}

fn play(stream: &[u8], compression: u32) -> (Format, Vec<f32>) {
    let mut decoder = Decoder::new();
    decoder.compression = compression as f32;
    decoder.dither = false;
    decoder.push(stream);
    let (mut format, mut pcm) = (None, Vec::new());
    while let Some(frame) = decoder.next_frame(true) {
        let (f, p) = frame.unwrap();
        assert!(format.is_none_or(|old| old == f));
        format = Some(f);
        pcm.extend(p);
    }
    assert_eq!((decoder.skipped, decoder.damaged), (0, 0));
    (format.unwrap(), pcm)
}

/// The largest difference, and the strongest point.
fn compare(ours: &[f32], theirs: &[f32]) -> (f32, f32) {
    assert_eq!(ours.len(), theirs.len());
    let worst = ours.iter().zip(theirs).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max);
    (worst, theirs.iter().fold(0.0, |m, v| m.max(v.abs())))
}

/// Runs the cases on several threads.
fn parallel<T: Sync>(cases: &[T], run: impl Fn(&T) + Sync) {
    let next = std::sync::atomic::AtomicUsize::new(0);
    std::thread::scope(|scope| {
        for _ in 0..8 {
            scope.spawn(|| {
                while let Some(case) = cases.get(next.fetch_add(1, std::sync::atomic::Ordering::Relaxed)) {
                    run(case);
                }
            });
        }
    });
}

/// Sweeps, noise and attacks, different in each channel.
fn encoded(name: &str, rate: u32, layout: &str, channels: usize, kbps: u32, extra: &[&str]) -> Vec<u8> {
    let sound: Vec<String> = (0..channels)
        .map(|c| {
            let start = 60 + 170 * c;
            format!(
                "0.25*sin(2*PI*({start}*t+{}*t*t))+0.1*(random({c})-0.5)+0.5*lt(mod(t+0.0{c}\\,0.31)\\,0.004)*(random({})-0.5)",
                rate / 6, c + 10
            )
        })
        .collect();
    let source = format!("aevalsrc={}:s={rate}:d=2:c={layout}", sound.join("|"));
    let rate = format!("{kbps}k");
    let mut args = vec!["-f", "lavfi", "-i", &source, "-c:a", name, "-b:a", &rate];
    args.extend(extra);
    args.extend(["-f", name]);
    ffmpeg(&args, &[])
}

fn check_encoded(name: &str) {
    let mut cases = vec![
        (48_000, "mono", 1, 64), (48_000, "stereo", 2, 96), (48_000, "stereo", 2, 192), (48_000, "stereo", 2, 448),
        (48_000, "2.1", 3, 224), (48_000, "3.0", 3, 192), (48_000, "3.0(back)", 3, 192), (48_000, "4.0", 4, 256),
        (48_000, "quad(side)", 4, 256), (48_000, "3.1", 4, 256), (48_000, "4.1", 5, 320), (48_000, "5.0(side)", 5, 320),
        (48_000, "5.1(side)", 6, 192), (48_000, "5.1(side)", 6, 384), (48_000, "5.1(side)", 6, 640),
        (44_100, "mono", 1, 96), (44_100, "stereo", 2, 128), (44_100, "5.1(side)", 6, 448),
        (32_000, "mono", 1, 48), (32_000, "stereo", 2, 128), (32_000, "5.1(side)", 6, 384),
    ];
    if name == "eac3" {
        cases.extend([(48_000, "stereo", 2, 50), (48_000, "5.1(side)", 6, 1500), (32_000, "stereo", 2, 640)]);
    }
    let all = std::sync::Mutex::new(BTreeSet::new());
    parallel(&cases, |&(rate, layout, channels, kbps)| {
        let mut features = BTreeSet::new();
        let stream = without_dither(&encoded(name, rate, layout, channels, kbps, &[]), &mut features);
        let theirs = reference(&stream, name == "eac3", 0);
        let (format, ours) = play(&stream, 0);
        assert_eq!((format.rate, format.channels), (rate, channels));
        let (worst, loudest) = compare(&ours, &theirs);
        println!("{name} {rate} Hz {layout} {kbps} kbit/s: störst skillnad {worst:e}, toppnivå {loudest}");
        assert!(loudest > 0.1);
        assert!(worst < 1.0 / 65536.0, "{name} {rate} {layout} {kbps}: {worst}");
        all.lock().unwrap().extend(features);
    });
    println!("{name}: FFmpegs kodare använde {:?}", all.lock().unwrap());
}

#[test]
fn ac3_samma_ljud_som_ffmpeg() {
    check_encoded("ac3");
}

#[test]
fn eac3_samma_ljud_som_ffmpeg() {
    check_encoded("eac3");
}

fn check_generated(cases: &[Case], frames: usize, limit: f32) -> BTreeSet<&'static str> {
    let all = std::sync::Mutex::new((0f32, BTreeSet::new()));
    parallel(cases, |case| {
        let mut random = Random(case.seed * 7919 + 1, true);
        let stream: Vec<u8> = (0..frames).flat_map(|_| generator::program(case, &mut random)).collect();
        for compression in [0, 1] {
            let mut theirs = reference(&stream, case.enhanced, compression);
            let (_, mut ours) = play(&stream, compression);
            if case.mode == 0 && case.lfe && compression == 1 {
                // Two separate programs with a shared bass: the standard does not say whose
                // leveling the bass follows, and we choose differently.
                for pcm in [&mut ours, &mut theirs] {
                    pcm.iter_mut().skip(2).step_by(3).for_each(|v| *v = 0.0);
                }
            }
            let (worst, loudest) = compare(&ours, &theirs);
            // Random frames can become much stronger than one, so the error is measured against the level.
            let error = worst / loudest.max(1.0);
            if error > limit {
                println!("{case:?} utjämning {compression}: {worst:e} av {loudest}");
            }
            let mut all = all.lock().unwrap();
            all.0 = all.0.max(error);
        }
        let mut at = 0;
        while at < stream.len() {
            let h = Header::parse(&stream[at..]).unwrap();
            all.lock().unwrap().1.extend(marks(&h, &stream[at..at + h.size]).0.features);
            at += h.size;
        }
    });
    let (worst, features) = all.into_inner().unwrap();
    println!("{} slumpade strömmar: störst skillnad {worst:e} av toppnivån, med {features:?}", cases.len());
    assert!(worst <= limit, "{worst}");
    features
}

#[test]
fn slumpade_ac3_ramar() {
    let cases: Vec<Case> = (0..96)
        .map(|seed| Case { seed, mode: (seed % 8) as u8, lfe: seed / 8 % 2 == 1, rate: seed as usize % 3, ..Case::default() })
        .collect();
    let features = check_generated(&cases, 6, 1e-6);
    for wanted in ["coupling", "phase bits", "short blocks", "sum and difference", "changed bit allocation"] {
        assert!(features.contains(wanted), "{wanted}");
    }
}

#[test]
fn kopplingens_andrade_band_pa_bada_satten() {
    let mut changed = 0;
    for seed in 0..24 {
        let mut pcm = [false, true].map(|absolute| {
            let case = Case { seed, mode: (2 + seed % 6) as u8, absolute, ..Case::default() };
            let mut r = Random(seed * 31 + 5, true);
            let stream: Vec<u8> = (0..6).flat_map(|_| generator::program(&case, &mut r)).collect();
            (play(&stream, 0).1, stream)
        });
        let (a, b) = pcm.split_at_mut(1);
        assert_eq!(a[0].0, b[0].0, "{seed}");
        changed += usize::from(a[0].1 != b[0].1);
    }
    assert!(changed > 12, "{changed}");
}

/// All modes with different numbers of blocks per frame.
fn enhanced(count: u32) -> Vec<Case> {
    (0..count)
        .map(|seed| Case {
            seed: seed + 1000,
            mode: (seed % 8) as u8,
            lfe: seed / 8 % 2 == 1,
            rate: seed as usize % 3,
            enhanced: true,
            blocks: 3 - seed / 16 % 4,
            ..Case::default()
        })
        .collect()
}

#[test]
fn slumpade_eac3_ramar() {
    let mut cases = enhanced(96);
    cases.iter_mut().skip(80).for_each(|c| (c.blocks, c.late) = (3, true));
    check_generated(&cases, 8, 1e-6);
}

/// FFmpeg reads the quality per block differently from what the standard says (one bit in the first
/// block, then nothing), so here the reference is the same values sent once per frame.
#[test]
fn kvalitet_per_block_ger_samma_ljud_som_per_ram() {
    for case in enhanced(64) {
        let [once, shared, each] = [0, 1, 2].map(|snr| {
            let mut r = Random(case.seed, true);
            let case = Case { snr, late: true, ..case.clone() };
            let stream: Vec<u8> = (0..4).flat_map(|_| generator::program(&case, &mut r)).collect();
            play(&stream, 1).1
        });
        assert!(once == shared, "{case:?}");
        assert!(once == each, "{case:?}");
    }
}

#[test]
fn slumpad_spektral_utokning() {
    let mut cases = enhanced(96);
    cases.iter_mut().for_each(|c| c.extension = true);
    check_generated(&cases, 8, 1e-6);
}

/// The coefficients in a long block, computed from the audio. The neighboring blocks cancel out.
fn coefficients(pcm: &[f32], window: &[f32; 256]) -> [f32; 256] {
    let turn: Vec<f64> = (0..2048).map(|i| (std::f64::consts::PI / 1024.0 * f64::from(i)).cos()).collect();
    let weighted: Vec<f64> =
        pcm.iter().enumerate().map(|(n, &v)| f64::from(v) * f64::from(window[n.min(511 - n)])).collect();
    std::array::from_fn(|k| {
        let sum: f64 = weighted.iter().enumerate().map(|(n, v)| v * turn[(2 * n + 257) * (2 * k + 1) % 2048]).sum();
        (sum * -2.0 / 512.0) as f32
    })
}

/// In AHT FFmpeg puts noise where nothing is sent even when noise is turned off, so here
/// the noise is on. Only what is the same with two different noises is compared exactly; the rest
/// is compared in strength. FFmpeg's table for hebap 4 lacks the standard's first row and
/// has zeros last, so the test reads it the same way. Otherwise the standard is followed.
#[test]
fn slumpad_hybridtransform() {
    let mut cases = enhanced(48);
    cases.iter_mut().for_each(|c| (c.hybrid, c.dither, c.blocks) = (true, true, 3));
    let all = std::sync::Mutex::new((0f32, 0usize, 0usize, [0f64; 2], BTreeSet::new()));
    let window = super::transform::Transform::new().window;
    parallel(&cases, |case| {
        let mut random = Random(case.seed * 7919 + 1, true);
        let frames: Vec<Vec<u8>> = (0..4).map(|_| generator::program(case, &mut random)).collect();
        let theirs = reference(&frames.concat(), true, 0);
        let loudest = theirs.iter().fold(1f32, |m, v| m.max(v.abs()));
        let decode = |data: &[u8], state| {
            SHIFTED.set(true);
            let h = Header::parse(data).unwrap();
            let audio = frame::decode(&h, data, &mut Noise { state, on: true }).unwrap();
            SHIFTED.set(false);
            audio
        };
        for (index, data) in frames.iter().enumerate() {
            let (a, b) = (decode(data, 1), decode(data, 99));
            let channels = a.info.speakers.len();
            for block in 0..6 {
                let from = (index * 6 + block) * 256 * channels;
                if from + 512 * channels > theirs.len() {
                    continue;
                }
                for c in (0..channels).filter(|&c| !a.block(block, c).1) {
                    // The audio is in output order, the coefficients in the stream's.
                    let place = a.info.speakers.iter().filter(|&&s| s < a.info.speakers[c]).count();
                    let pcm: Vec<f32> =
                        theirs[from + place..from + 512 * channels].iter().step_by(channels).copied().collect();
                    let found = coefficients(&pcm, &window);
                    let mut all = all.lock().unwrap();
                    for (bin, &found) in found.iter().enumerate() {
                        let (one, two) = (a.block(block, c).0[bin], b.block(block, c).0[bin]);
                        if one == two {
                            let error = (one - found).abs() / loudest;
                            all.0 = all.0.max(error);
                            all.1 += 1;
                        } else {
                            all.2 += 1;
                            all.3[0] += f64::from(one).powi(2);
                            all.3[1] += f64::from(found).powi(2);
                        }
                    }
                }
            }
            all.lock().unwrap().4.extend(a.marks.features);
        }
    });
    let (worst, exact, noisy, [ours, theirs], features) = all.into_inner().unwrap();
    let level = 10.0 * (ours / theirs).log10();
    println!("AHT: {exact} lika värden, störst skillnad {worst:e}; {noisy} med brus, vårt {level:.2} dB starkare; {features:?}");
    assert!(features.contains("AHT"));
    assert!(worst < 1e-6, "{worst}");
    assert!(level.abs() < 0.5, "{level}");
}

/// More channels than 5.1. New and replaced channels are compared with FFmpeg's decoding of
/// the whole stream, the untouched ones with the stream without substreams: FFmpeg sometimes mixes
/// them up. It also levels each part separately, so here the leveling is off.
#[test]
fn slumpade_beroende_delstrommar() {
    use super::Speaker::{self, *};
    let layouts: [(u8, bool, &[u32], u8, &[Speaker]); 6] = [
        (7, true, &[3, 4, 6], 6, &[SideLeft, SideRight, BackLeft, BackRight]),
        (7, true, &[6], 2, &[BackLeft, BackRight]),
        (7, false, &[7], 1, &[BackCenter]),
        (7, true, &[0, 2, 3, 4], 6, &[FrontLeft, FrontRight, SideLeft, SideRight]),
        (2, false, &[1, 3, 4], 3, &[FrontCenter, SideLeft, SideRight]),
        (7, true, &[10], 2, &[WideLeft, WideRight]),
    ];
    let cases: Vec<_> = (0..48u32).map(|seed| (seed + 1, layouts[seed as usize % 6])).collect();
    let all = std::sync::Mutex::new(0f32);
    parallel(&cases, |&(seed, (mode, lfe, places, part, new))| {
        let map = places.iter().fold(0, |m, p| m | 1 << (15 - p));
        let case = Case {
            seed, mode, lfe, enhanced: true, long: true, blocks: 3 - seed / 6 % 4,
            extension: seed % 2 == 0, parts: vec![(Some(map), part, false)], ..Case::default()
        };
        let mut random = Random(seed * 7919 + 1, true);
        let stream: Vec<u8> = (0..4).flat_map(|_| generator::program(&case, &mut random)).collect();
        let (mut alone, mut at) = (Vec::new(), 0);
        while at < stream.len() {
            let h = Header::parse(&stream[at..]).unwrap();
            if h.kind == Kind::Independent {
                alone.extend(&stream[at..at + h.size]);
            }
            at += h.size;
        }
        let (format, ours) = play(&stream, 0);
        let (main, plain) = play(&alone, 0);
        let (whole, apart) = (reference(&stream, true, 0), reference(&alone, true, 0));
        assert_eq!((ours.len(), plain.len()), (whole.len(), apart.len()));
        let loudest = whole.iter().fold(1f32, |m, v| m.max(v.abs()));
        for (index, speaker) in format.speakers().enumerate() {
            let (theirs, step, from) = if new.contains(&speaker) {
                (&whole, format.channels, index)
            } else {
                (&apart, main.channels, main.speakers().position(|s| s == speaker).unwrap())
            };
            let ours = ours.iter().skip(index).step_by(format.channels);
            let error = ours.zip(theirs.iter().skip(from).step_by(step)).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max);
            if error / loudest > 1e-6 {
                println!("{seed} {places:?} {speaker:?}: {error:e} av {loudest}");
            }
            let mut all = all.lock().unwrap();
            *all = all.max(error / loudest);
        }
    });
    let worst = all.into_inner().unwrap();
    println!("{} strömmar med delströmmar: störst skillnad {worst:e} av toppnivån", cases.len());
    assert!(worst < 1e-6, "{worst}");
}

/// Without a map the substream's own channel mode applies. FFmpeg does not handle that case,
/// so the reference is the same substream with the map written out.
#[test]
fn delstrom_utan_kanalkarta() {
    for seed in 1..9 {
        let [with, without] = [Some(0b1011_1000 << 8), None].map(|map| {
            let case = Case { seed, mode: 7, lfe: true, enhanced: true, blocks: 3, parts: vec![(map, 6, false)], ..Case::default() };
            let mut random = Random(seed * 7919 + 1, true);
            play(&generator::program(&case, &mut random), 1).1
        });
        assert!(with == without, "{seed}");
    }
}

/// FFmpeg has no enhanced coupling. With powers of two as gains and the same bands
/// it must sound exactly like the ordinary one, which is compared with FFmpeg. The four lowest
/// subbands and the gains in between are not tested by anything independent.
#[test]
fn forbattrad_koppling_som_den_vanliga() {
    let mut coupled = 0;
    for seed in 0..48 {
        let [plain, fine] = [false, true].map(|fine| {
            let case = Case {
                seed, mode: (2 + seed % 6) as u8, enhanced: true, blocks: 3 - seed / 6 % 4,
                late: true, twin: Some(fine), ..Case::default()
            };
            let mut random = Random(seed * 7919 + 1, true);
            let stream: Vec<u8> = (0..3).flat_map(|_| generator::program(&case, &mut random)).collect();
            coupled += usize::from(marks(&Header::parse(&stream).unwrap(), &stream).0.features.contains("enhanced coupling"));
            play(&stream, 1).1
        });
        assert!(plain == fine, "{seed}");
    }
    assert!(coupled > 30, "{coupled}");
}

/// FFmpeg also mixes to Lo/Ro with the stream's levels, but without the bass.
#[test]
fn stereomix_som_ffmpeg() {
    let cases = [
        ("mono", 1, "0.707", "0.707"), ("3.0", 3, "0.707", "0.707"), ("3.0(back)", 3, "0.707", "0.5"),
        ("4.0", 4, "0.595", "0.5"), ("quad(side)", 4, "0.707", "0.707"), ("5.0(side)", 5, "0.5", "0.5"),
        ("5.1(side)", 6, "0.595", "0.5"), ("5.1(side)", 6, "0.707", "0.707"), ("5.1(side)", 6, "0.5", "0.0"),
    ];
    let all = std::sync::Mutex::new(0f32);
    parallel(&cases, |&(layout, channels, center, surround)| {
        for name in ["ac3", "eac3"] {
            let options = if name == "ac3" { ["-center_mixlev", "-surround_mixlev"] } else { ["-loro_cmixlev", "-loro_surmixlev"] };
            let levels = [options[0], center, options[1], surround];
            let levels = if channels < 3 { &[] } else { &levels[..] };
            let stream = without_dither(&encoded(name, 48_000, layout, channels, 640, levels), &mut BTreeSet::new());
            let raw = ffmpeg(
                &["-drc_scale", "0", "-downmix", "stereo", "-f", name, "-i", "pipe:0", "-ac", "2", "-f", "f32le"],
                &stream,
            );
            let mut decoder = Decoder::new();
            (decoder.compression, decoder.dither) = (0.0, false);
            decoder.push(&stream);
            let mut ours = Vec::new();
            while let Some(frame) = decoder.next_frame(true) {
                let (format, pcm) = frame.unwrap();
                ours.extend(super::downmix(&format, &decoder.mix, &pcm));
            }
            let (worst, loudest) = compare(&ours, &floats(&raw));
            println!("{name} {layout} {center} {surround}: störst skillnad {worst:e}, toppnivå {loudest}, {:?}", decoder.mix);
            let mut all = all.lock().unwrap();
            *all = all.max(worst);
        }
    });
    let worst = all.into_inner().unwrap();
    assert!(worst < 1.0 / 65536.0, "{worst}");
}

/// The checksum is right here, so the damage reaches all the way into the decoder.
#[test]
fn skador_med_ratt_kontrollsumma_kraschar_inte() {
    let mut cases = enhanced(64);
    for (seed, case) in cases.iter_mut().enumerate() {
        (case.extension, case.hybrid) = (seed % 2 == 0, seed % 3 == 0);
        if case.hybrid {
            case.blocks = 3;
        }
        case.enhanced = seed % 5 != 0;
        if case.enhanced && seed % 4 == 0 {
            (case.mode, case.lfe) = (7, true);
            case.parts = vec![(Some(0b1_1010 << 8), 6, false)];
        }
        if !case.enhanced {
            (case.extension, case.hybrid, case.blocks) = (false, false, 3);
        }
    }
    let count = std::sync::atomic::AtomicUsize::new(0);
    parallel(&cases, |case| {
        let mut random = Random(case.seed * 7919 + 1, true);
        let stream: Vec<u8> = (0..2).flat_map(|_| generator::program(case, &mut random)).collect();
        for _ in 0..40 {
            let (mut broken, mut at) = (stream.clone(), 0);
            while at < stream.len() {
                let size = Header::parse(&stream[at..]).unwrap().size;
                let frame = &mut broken[at..at + size];
                for _ in 0..random.within(1, 6) {
                    // Mostly at the start, where the fields that control everything are.
                    let most = if random.chance(70) { 80.min(size - 3) } else { size - 3 };
                    let place = random.within(5, most as u32) as usize;
                    frame[place] ^= 1 << random.within(0, 7);
                }
                seal(frame);
                at += size;
            }
            let mut decoder = Decoder::new();
            decoder.push(&broken);
            while let Some(frame) = decoder.next_frame(true) {
                if let Ok((format, pcm)) = frame {
                    assert!(format.channels <= 22 && pcm.len() <= 1536 * format.channels);
                    super::downmix(&format, &decoder.mix, &pcm);
                }
            }
            count.fetch_add(decoder.damaged as usize, std::sync::atomic::Ordering::Relaxed);
        }
    });
    println!("{} skadade ramar upptäckta trots rätt kontrollsumma", count.into_inner());
}

#[test]
fn delstrommar_i_sma_bitar() {
    let case = Case {
        seed: 3, mode: 7, lfe: true, enhanced: true, blocks: 1, parts: vec![(Some(0b1_1010 << 8), 6, false)],
        ..Case::default()
    };
    let mut random = Random(77, true);
    let stream: Vec<u8> = (0..4).flat_map(|_| generator::program(&case, &mut random)).collect();
    let (format, whole) = play(&stream, 1);
    assert_eq!(format.channels, 8);
    for chunk in [1, 5, 6, 1000] {
        let mut decoder = Decoder::new();
        decoder.dither = false;
        let mut pcm = Vec::new();
        for part in stream.chunks(chunk) {
            decoder.push(part);
            while let Some(frame) = decoder.next_frame(false) {
                pcm.extend(frame.unwrap().1);
            }
        }
        while let Some(frame) = decoder.next_frame(true) {
            pcm.extend(frame.unwrap().1);
        }
        assert_eq!(pcm, whole, "{chunk}");
    }
}
