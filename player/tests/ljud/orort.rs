//! Sound that is passed through untouched, against FFmpeg's own packing for S/PDIF.
use crate::common::ffmpeg;
use crate::dts::{encoded, frames, lossless, substream};
use crate::tools::*;
use dopeplayer::audio::mp2::Format;
use dopeplayer::audio::passthrough::{Kind, Kinds, Line, Packer};
use dopeplayer::demux::Codec;

struct Packed {
    lines: Vec<Line>,
    data: Vec<u8>,
    /// Where each burst started in what was fed in, and how long it is.
    bursts: Vec<(u64, usize)>,
    raw: Vec<u8>,
}

fn pack(codec: Codec, allowed: &str, data: &[u8], chunk: usize) -> Packed {
    let mut packer = Packer::new(codec, Kinds::parse(allowed).unwrap()).unwrap();
    let mut packed = Packed { lines: Vec::new(), data: Vec::new(), bursts: Vec::new(), raw: Vec::new() };
    let mut take = |packer: &mut Packer, end: bool| {
        while let Some(burst) = packer.next_burst(end) {
            let burst = burst.expect("går att skicka");
            packed.bursts.push((burst.position, burst.data.len()));
            packed.data.extend(burst.data);
            packed.raw.extend(burst.raw);
            if packed.lines.last() != Some(&burst.line) {
                packed.lines.push(burst.line);
            }
        }
    };
    for part in data.chunks(chunk) {
        packer.push(part);
        take(&mut packer, false);
    }
    take(&mut packer, true);
    packed
}

fn theirs(format: &str, data: &[u8], more: &str) -> Vec<u8> {
    let more: Vec<&str> = more.split_whitespace().collect();
    ffmpeg(&[&["-f", format, "-i", "pipe:0", "-c", "copy", "-f", "spdif"], &more[..]].concat(), data)
}

/// Everything FFmpeg writes we must write too. We sometimes write one more burst at the end.
fn same(name: &str, packed: &Packed, theirs: &[u8]) {
    let period = packed.bursts[0].1;
    let bursts = theirs.len() / period;
    println!("{name}: {bursts} varv om {period} byte, {:?}", packed.lines);
    assert!(bursts > 1 && theirs.len().is_multiple_of(period), "{name}: {}", theirs.len());
    let extra = packed.data.len() as i64 - theirs.len() as i64;
    assert!((0..=period as i64).contains(&extra), "{name}: {extra}");
    if let Some(at) = theirs.iter().zip(&packed.data).position(|(a, b)| a != b) {
        panic!("{name}: skiljer i varv {} vid {}", at / period, at % period);
    }
}

fn line(kind: Kind, rate: u32, channels: usize) -> Vec<Line> {
    vec![Line { kind, format: Format { rate, channels } }]
}

#[test]
fn dolby_som_ffmpeg() {
    for (rate, kbit) in [(48_000, 448), (48_000, 640), (44_100, 384), (32_000, 192)] {
        let data = encode(&source(rate, "5.1(side)", 1.0), &format!("-c:a ac3 -b:a {kbit}k -f ac3"));
        for chunk in [100, 1 << 20] {
            let packed = pack(Codec::Ac3, "ac3", &data, chunk);
            same(&format!("ac3 {rate} {kbit}"), &packed, &theirs("ac3", &data, ""));
            assert_eq!(packed.lines, line(Kind::Ac3, rate, 2));
            assert!(packed.raw == data);
        }
    }
    // So high that the encoder makes frames with fewer than six blocks.
    for (rate, kbit) in [(48_000, 256), (48_000, 3000), (48_000, 6000), (44_100, 640)] {
        let data = encode(&source(rate, "5.1(side)", 1.0), &format!("-c:a eac3 -b:a {kbit}k -f eac3"));
        let packed = pack(Codec::Eac3, "ac3,eac3", &data, 777);
        println!("{} ramar per varv", (data.len() / packed.bursts.len()) / ((usize::from(data[2] & 7) << 8 | usize::from(data[3])) * 2 + 2));
        same(&format!("eac3 {rate} {kbit}"), &packed, &theirs("eac3", &data, ""));
        assert_eq!(packed.lines, line(Kind::Eac3, 4 * rate, 2));
        // The last burst may lack blocks, and then it is not sent.
        assert!(data.starts_with(&packed.raw) && data.len() - packed.raw.len() < 5 * data.len() / packed.bursts.len());
    }
}

#[test]
fn dts_som_ffmpeg() {
    for (rate, layout, kbit) in [(48_000, "5.1(side)", 1509), (48_000, "stereo", 768), (44_100, "5.1(side)", 1411), (32_000, "stereo", 512)] {
        let data = encoded(rate, layout, kbit, 1.0);
        let packed = pack(Codec::Dts, "dts,dts-hd", &data, 1000);
        same(&format!("dts {rate} {kbit}"), &packed, &theirs("dts", &data, ""));
        assert_eq!(packed.lines, line(Kind::Dts, rate, 2));
    }
    // With an extension substream: everything, or only the core.
    let mut random = Random(9);
    let core = encoded(48_000, "5.1(side)", 1509, 1.0);
    for (name, mask, most, line_rate, channels) in [("MA", 0x200, 9000, 768_000, 8), ("HRA", 0x20, 1500, 192_000, 2)] {
        let data: Vec<u8> = frames(&core).iter().flat_map(|f| {
            let noise: Vec<u8> = (0..4 * (100 + random.next() % (most / 4))).map(|_| random.next() as u8 & 0x3f).collect();
            [f.to_vec(), vec![0; f.len().next_multiple_of(4) - f.len()], substream(mask, &noise, 6, 15, None)].concat()
        }).collect();
        let packed = pack(Codec::Dts, "dts,dts-hd", &data, 5000);
        same(name, &packed, &theirs("dts", &data, &format!("-dtshd_rate {line_rate}")));
        assert_eq!(packed.lines, line(Kind::DtsHd, 192_000, channels));
        assert!(packed.raw == data, "{name}");
        let packed = pack(Codec::Dts, "dts", &data, 5000);
        same(&format!("{name}, bara kärnan"), &packed, &theirs("dts", &data, ""));
        assert_eq!(packed.lines, line(Kind::Dts, 48_000, 2));
    }
    // Truly lossless.
    let (data, _) = lossless(&mut random, 1, true);
    let packed = pack(Codec::Dts, "dts-hd", &data, 5000);
    same("XLL", &packed, &theirs("dts", &data, "-dtshd_rate 768000"));
}

/// The frames in a stream with TrueHD.
pub fn units(data: &[u8]) -> Vec<Vec<u8>> {
    let mut rest = data;
    std::iter::from_fn(|| {
        let size = usize::from(u16::from_be_bytes([*rest.first()?, rest[1]]) & 0xfff) * 2;
        let (unit, after) = rest.split_at(size);
        rest = after;
        Some(unit.to_vec())
    }).collect()
}

#[test]
fn truehd_som_ffmpeg() {
    for (rate, layout, line_rate) in [
        (48_000, "5.1(side)", 192_000), (96_000, "5.1(side)", 192_000), (192_000, "stereo", 192_000),
        (44_100, "stereo", 176_400), (88_200, "5.1(side)", 176_400),
    ] {
        let data = encode(&source(rate, layout, 1.0), "-c:a truehd -strict -2 -sample_fmt s32p -f truehd");
        for chunk in [500, 1 << 20] {
            let packed = pack(Codec::TrueHd, "truehd", &data, chunk);
            same(&format!("truehd {rate} {layout}"), &packed, &theirs("truehd", &data, ""));
            assert_eq!(packed.lines, line(Kind::TrueHd, line_rate, 8));
            assert!(packed.raw == data);
        }
        // The times in a real stream are uneven, since large frames are sent in advance.
        let mut random = Random(rate);
        let samples = 40 * (rate / 44_100) as u16;
        let mut early = 0;
        let uneven: Vec<u8> = units(&data).into_iter().enumerate().flat_map(|(n, mut unit)| {
            early = (early + random.next() as u16 % 9).min(8 + random.next() as u16 % 24) / 2;
            let time = (n as u16).wrapping_mul(samples).wrapping_sub(early);
            let before = unit[..4].iter().fold(0, |p, b| p ^ b);
            unit[2..4].copy_from_slice(&time.to_be_bytes());
            // The sum of all half bytes must be the same.
            let now = unit[..4].iter().fold(0, |p, b| p ^ b);
            let change = before ^ now;
            unit[0] ^= (change >> 4 ^ change & 15) << 4;
            unit
        }).collect();
        let packed = pack(Codec::TrueHd, "truehd", &uneven, 3000);
        assert!(packed.data[..61_440] != pack(Codec::TrueHd, "truehd", &data, 3000).data[..61_440]);
        same(&format!("truehd {rate}, ojämn"), &packed, &theirs("truehd", &uneven, ""));
    }
}

/// Only what is allowed is sent, and what does not work is given back whole.
#[test]
fn det_som_inte_gar_lamnas_tillbaka() {
    assert_eq!(Kinds::parse("ac3,finns-inte"), None);
    assert_eq!(Kinds::parse(""), Some(Kinds::default()));
    let data = encode(&source(48_000, "stereo", 0.5), "-c:a ac3 -f ac3");
    let mut packer = Packer::new(Codec::Ac3, Kinds::parse("dts,truehd,eac3").unwrap()).unwrap();
    packer.push(&data);
    assert!(packer.next_burst(false).is_some_and(|b| b.is_err()) && packer.rest() == data);
    assert!(Packer::new(Codec::Aac, Kinds::parse("ac3").unwrap()).is_none());
}

/// Damaged data may never crash, hang or give more than what came in is enough for.
#[test]
fn skadat_orort_ljud() {
    let mut random = Random(17);
    let source = source(48_000, "5.1(side)", 0.5);
    let streams = [
        (Codec::Ac3, encode(&source, "-c:a ac3 -f ac3"), 1536.0), (Codec::Eac3, encode(&source, "-c:a eac3 -f eac3"), 1536.0),
        (Codec::Dts, lossless(&mut random, 1, true).0, 512.0),
        (Codec::TrueHd, encode(&source, "-c:a truehd -strict -2 -f truehd"), 960.0),
    ];
    for round in 0..400 {
        let (codec, data, _) = &streams[round % 4];
        let mut data = data.clone();
        for _ in 0..1 + random.next() % 40 {
            let at = random.next() % data.len();
            data[at] = random.next() as u8;
        }
        if round % 3 == 0 {
            let from = random.next() % data.len();
            data.drain(from..(from + random.next() % 3000).min(data.len()));
        }
        let mut packer = Packer::new(*codec, Kinds::parse("ac3,eac3,dts,dts-hd,truehd").unwrap()).unwrap();
        let mut count = 0;
        for part in data.chunks(1 + random.next() % 5000) {
            packer.push(part);
            while let Some(burst) = packer.next_burst(false) {
                let Ok(burst) = burst else {
                    packer.reset();
                    continue;
                };
                assert!(burst.data.len() <= 65_536 && burst.data.len().is_multiple_of(burst.line.frame()));
                count += 1;
            }
        }
        assert!(count <= data.len() / 20 + 5, "{codec:?} {count}");
    }
}

/// All the way through libasound, to a fake device that writes down what comes and
/// what it was told. It is read from the environment, so the test runs itself once more.
#[cfg(target_os = "linux")]
#[test]
fn genom_alsa() {
    use dopeplayer::audio::{Card, Sink};
    let cases = [("ac3", Codec::Ac3, "-c:a ac3 -f ac3", 48_000, "iec958", "0x02"), ("truehd", Codec::TrueHd, "-c:a truehd -strict -2 -f truehd", 48_000, "hdmi", "0x0e"),
        ("eac3", Codec::Eac3, "-c:a eac3 -f eac3", 44_100, "hdmi:CARD=0", "0x0c")];
    let send = |name: &str, codec, args: &str, rate, device| {
        let packed = pack(codec, name, &encode(&source(rate, "5.1(side)", 0.5), args), 4096);
        if let Ok(folder) = std::env::var("DOPE_ALSA") {
            let mut card = Card::new(device);
            card.pass(packed.lines[0]).unwrap_or_else(|e| panic!("{folder} {name}: {e}"));
            packed.data.chunks(packed.bursts[0].1).for_each(|b| card.write_raw(b).unwrap());
            assert!(card.underruns() == 0 && Card::new("plughw:0").pass(packed.lines[0]).is_err());
        }
        packed.data
    };
    if std::env::var("DOPE_ALSA").is_ok() {
        cases.iter().for_each(|&(name, codec, args, rate, device, _)| drop(send(name, codec, args, rate, device)));
        return;
    }
    let folder = std::env::temp_dir().join(format!("dope-alsa-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    let card = |name: &str| format!(
        "pcm.{name} {{\n @args [ CARD AES0 AES1 AES2 AES3 ]\n @args.CARD {{ type string default none }}\n{}\n type file\n slave.pcm {{ type null }}\n format raw\n file {{ @func concat strings [ \"{}/{name}-\" $AES0 \"-\" $AES1 \"-\" $AES3 ] }}\n}}\n",
        ["AES0", "AES1", "AES2", "AES3"].map(|a| format!(" @args.{a} {{ type string default none }}")).join("\n"), folder.display(),
    );
    std::fs::write(folder.join("asound.conf"), card("iec958") + &card("hdmi")).unwrap();
    let ran = std::process::Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "orort::genom_alsa", "--nocapture"])
        .envs([("DOPE_ALSA", folder.as_path()), ("ALSA_CONFIG_PATH", &folder.join("asound.conf"))])
        .status().unwrap();
    let files: Vec<_> = std::fs::read_dir(&folder).unwrap().map(|f| f.unwrap().file_name().into_string().unwrap()).collect();
    let checked = std::panic::catch_unwind(|| {
        assert!(ran.success());
        for (name, codec, args, rate, device, code) in cases {
            let wanted = format!("{}-0x06-0x82-{code}", device.split(':').next().unwrap());
            let written = std::fs::read(folder.join(&wanted)).unwrap_or_else(|_| panic!("{wanted} saknas: {files:?}"));
            assert!(written == send(name, codec, args, rate, device), "{name}: {}", written.len());
        }
    });
    std::fs::remove_dir_all(&folder).unwrap();
    checked.unwrap();
}

/// Real sound with Atmos from the folder PROVA_ATMOS (.eac3 and .thd): the mark shows, and everything
/// gets through untouched.
#[test]
fn atmos_ur_riktiga_filer() {
    let Ok(folder) = std::env::var("PROVA_ATMOS") else { return println!("PROVA_ATMOS är inte satt: inget provat") };
    for path in std::fs::read_dir(folder).unwrap().map(|f| f.unwrap().path()) {
        let data = std::fs::read(&path).unwrap();
        let (codec, name, format) = if path.extension().is_some_and(|e| e == "thd") { (Codec::TrueHd, "truehd", "truehd") } else { (Codec::Eac3, "ac3,eac3", "eac3") };
        assert_eq!(dopeplayer::audio::atmos::seen(codec, &data[..data.len().min(8192)]), Some(true), "{path:?}");
        let packed = pack(codec, name, &data, 4096);
        same(&path.to_string_lossy(), &packed, &theirs(format, &data, ""));
        // Every byte that came in is on the wire, except a last burst that was not complete.
        println!("{} av {} byte", packed.raw.len(), data.len());
        assert!(data.starts_with(&packed.raw));
    }
}

/// As on Blu-ray: one AC-3 frame, and the channels beyond 5.1 in E-AC-3 after it.
#[test]
fn ac3_med_kanaler_i_eac3() {
    let noise = |codec: &str, rate: &str| ffmpeg(&["-f", "lavfi", "-i", "anoisesrc=d=0.5:r=48000,aformat=channel_layouts=stereo", "-c:a", codec, "-b:a", rate, "-f", codec], &[]);
    let (core, mut more) = (noise("ac3", "192k"), noise("eac3", "192k"));
    let size = |d: &[u8]| 2 * ((usize::from(d[2] & 7) << 8 | usize::from(d[3])) + 1);
    let each = size(&more);
    // The type is the first two bits after the sync: 1 belongs with the frame before.
    more.chunks_exact_mut(each).for_each(|frame| frame[2] = frame[2] & 0x3f | 0x40);
    let (parts, extra) = (core.chunks_exact(768), more.chunks_exact(each));
    let data: Vec<u8> = parts.clone().zip(extra).flat_map(|(a, b)| [a, b].concat()).collect();
    for codec in [Codec::Ac3, Codec::Eac3] {
        let packed = pack(codec, "ac3,eac3", &data, 1000);
        assert_eq!(packed.lines, line(Kind::Eac3, 192_000, 2));
        assert!(data == packed.raw, "allt ska med");
        // The comparison with FFmpeg is done on real files above. Here: the mark, the type and the length, and
        // then the sound.
        let (first, length) = (&data[..768 + each], (768 + each) as u16);
        let wanted = [&[0xf8, 0x72, 0x4e, 0x1f, 0, 0x15][..], &length.to_be_bytes(), first].concat();
        assert!(packed.data.chunks_exact(2).flat_map(|p| [p[1], p[0]]).take(wanted.len()).eq(wanted));
    }
    // Whoever takes only AC-3 gets that frame whole, and nothing else.
    let packed = pack(Codec::Ac3, "ac3", &data, 1000);
    let alone: Vec<u8> = parts.take(data.len() / (768 + each)).flatten().copied().collect();
    assert_eq!(packed.lines, line(Kind::Ac3, 48_000, 2));
    assert!(data == packed.raw && packed.data == pack(Codec::Ac3, "ac3", &alone, 1000).data);
}
