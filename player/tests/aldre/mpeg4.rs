//! MPEG-4 part 2: frame by frame against FFmpeg, in all containers.
use super::bild::windows;
use super::common::{Temp, ffmpeg};
use super::{random, straight, tid};
use dopeplayer::demux::{Codec, Demuxer, Packet};
use dopeplayer::video::{Decoder, Kind, Picture};
use std::sync::Arc;
use std::time::Duration;

const SIZE: &str = "352x288";

fn stream(name: &str, size: &str, options: &str) -> Vec<u8> {
    let file = Temp::new(name);
    // The picture moves, rotates and has noise, so that every kind of block is included.
    let source = format!("testsrc2=s={size}:r=50:d=1.6,noise=alls=10:allf=t,rotate=0.05*sin(3*t):bilinear=1,format=yuv420p");
    let options: Vec<_> = options.split_whitespace().collect();
    ffmpeg(&[&["-f", "lavfi", "-i", &source][..], &options, &["-y", &file.0, "-t", "0", "-f", "null"]].concat(), &[]);
    file.read()
}

fn decode(packets: &[Packet], private: &[u8]) -> Vec<Arc<Picture>> {
    let mut decoder = Decoder::new(Codec::Mpeg4, private).unwrap();
    let mut out = Vec::new();
    for packet in packets {
        decoder.push(packet);
        out.extend(std::iter::from_fn(|| decoder.next_picture(false)));
    }
    decoder.finish();
    out.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    out
}

fn play(data: &[u8]) -> Vec<Arc<Picture>> {
    let (demuxer, packets) = straight(data, 5000);
    let track = &demuxer.tracks()[0];
    assert_eq!(track.codec, Codec::Mpeg4, "{}", track.codec_id);
    decode(&packets, &track.private)
}

fn visible(p: &Picture) -> Vec<u8> {
    let mut out = Vec::new();
    p.write(&mut out).unwrap();
    out
}

fn compare(name: &str, data: &[u8], ours: &[Arc<Picture>], most: u8, share: f64) {
    // With several threads FFmpeg computes direct blocks in interlaced B pictures wrong.
    // An accurate transform and FFmpeg's exact quantization, so that only real errors show.
    let raw = ffmpeg(
        &["-threads", "1", "-flags", "+bitexact", "-idct", "faani", "-i", "pipe:0", "-map", "0:v", "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv420p"],
        data,
    );
    let frame = visible(&ours[0]).len();
    assert_eq!(raw.len() / frame, ours.len(), "{name}: antal bilder");
    let (mut worst, mut different, mut total) = (0, 0u64, 0u64);
    for (index, (picture, theirs)) in ours.iter().zip(raw.chunks_exact(frame)).enumerate() {
        assert!(!picture.damaged, "{name}: bild {index} är märkt som skadad");
        let mut local = 0;
        for (a, b) in visible(picture).iter().zip(theirs) {
            let difference = a.abs_diff(*b);
            local = local.max(difference);
            different += u64::from(difference > 0);
            total += 1;
        }
        assert!(local <= most, "{name}: bild {index} ({:?}) skiljer {local}", picture.kind);
        worst = worst.max(local);
    }
    let part = different as f64 / total as f64;
    let kinds = [Kind::I, Kind::P, Kind::B].map(|k| ours.iter().filter(|p| p.kind == k).count());
    println!("{name}: {} bilder (I, P, B: {kinds:?}), störst skillnad {worst}, {:.4} % av punkterna", ours.len(), part * 100.0);
    assert!(part < share, "{name}: {part}");
    let times: Vec<u64> = ours.iter().map(|p| p.pts.unwrap()).collect();
    assert!(times.is_sorted_by(|a, b| a < b), "{name}: {times:?}");
}

#[test]
fn samma_bilder_som_ffmpeg() {
    let cases: &[(&str, &str, &str)] = &[
        ("bara I", SIZE, "-c:v mpeg4 -g 1 -q:v 3"),
        ("I och P", SIZE, "-c:v mpeg4 -g 12 -q:v 4"),
        ("B-bilder", SIZE, "-c:v mpeg4 -g 12 -bf 2 -q:v 4"),
        ("låg kvalitet", SIZE, "-c:v mpeg4 -g 12 -bf 2 -q:v 28"),
        ("fyra vektorer", SIZE, "-c:v mpeg4 -g 12 -bf 2 -q:v 6 -flags +mv4 -mbd rd"),
        ("AC-förutsägelse", SIZE, "-c:v mpeg4 -g 4 -q:v 9 -flags +aic+mv4 -mbd rd"),
        ("fjärdedelar", SIZE, "-c:v mpeg4 -g 12 -q:v 5 -flags +qpel"),
        ("fjärdedelar, B och fyra", SIZE, "-c:v mpeg4 -g 12 -bf 2 -q:v 5 -flags +qpel+mv4 -mbd rd"),
        ("MPEG-kvantisering", SIZE, "-c:v mpeg4 -g 12 -bf 2 -q:v 5 -mpeg_quant 1"),
        ("paket", SIZE, "-c:v mpeg4 -g 12 -bf 2 -q:v 5 -ps 300"),
        ("delad efter innehåll", SIZE, "-c:v mpeg4 -g 12 -q:v 5 -ps 500 -data_partitioning 1"),
        ("sammanflätad", SIZE, "-vf interlace=lowpass=0 -c:v mpeg4 -g 12 -q:v 4 -flags +ildct+ilme"),
        ("sammanflätad, B", SIZE, "-vf interlace=lowpass=0 -c:v mpeg4 -g 12 -bf 2 -q:v 4 -flags +ildct+ilme+mv4 -mbd rd"),
        ("sammanflätad, undre först", SIZE, "-vf interlace=lowpass=0:scan=bff -c:v mpeg4 -g 12 -bf 2 -q:v 4 -flags +ildct+ilme -alternate_scan 1"),
        ("sammanflätad, fjärdedelar", SIZE, "-vf interlace=lowpass=0 -c:v mpeg4 -g 12 -bf 2 -q:v 4 -flags +ildct+ilme+qpel"),
        ("udda storlek", "338x270", "-c:v mpeg4 -g 12 -bf 2 -q:v 4 -flags +mv4"),
        ("full HD", "1920x1080", "-c:v mpeg4 -g 12 -bf 2 -q:v 5"),
        ("Xvid", SIZE, "-c:v libxvid -g 12 -bf 2 -q:v 4"),
        ("Xvid, fyra vektorer", SIZE, "-c:v libxvid -g 12 -bf 2 -q:v 4 -flags +mv4+aic -trellis 1"),
        ("Xvid, fjärdedelar", SIZE, "-c:v libxvid -g 12 -bf 2 -q:v 4 -flags +mv4+qpel"),
        ("Xvid, hela bilden rör sig", SIZE, "-c:v libxvid -g 12 -q:v 4 -gmc 1"),
        ("Xvid, allt", SIZE, "-c:v libxvid -g 12 -bf 2 -q:v 4 -gmc 1 -flags +mv4+qpel+aic -mpeg_quant 1"),
        ("Xvid, sammanflätad", SIZE, "-vf interlace=lowpass=0 -c:v libxvid -g 12 -bf 2 -q:v 4 -flags +ildct+ilme"),
    ];
    std::thread::scope(|scope| {
        for part in cases.chunks(4) {
            scope.spawn(move || {
                for (name, size, options) in part {
                    let data = stream(&format!("{}.avi", name.replace(' ', "-")), size, options);
                    compare(name, &data, &play(&data), 4, 0.12);
                }
            });
        }
    });
}

/// The chunks of the pictures in an AVI, as they are in the file.
fn chunks(avi: &[u8]) -> Vec<Vec<u8>> {
    let mut at = avi.windows(4).position(|w| w == b"movi").unwrap() + 4;
    let mut out = Vec::new();
    while let Some(head) = avi.get(at..at + 8).filter(|h| h[..2] == *b"00") {
        let size = u32::from_le_bytes(head[4..].try_into().unwrap()) as usize;
        out.push(avi[at + 8..at + 8 + size].to_vec());
        at += 8 + size.next_multiple_of(2);
    }
    out
}

/// The pictures and the times must be the same, whatever they are in.
#[test]
fn samma_bilder_i_alla_forpackningar() {
    let hash = |pictures: &[Arc<Picture>]| pictures.iter().map(|p| (visible(p), p.pts.unwrap().saturating_sub(pictures[1].pts.unwrap()))).collect::<Vec<_>>();
    let avi = stream("ursprung.avi", SIZE, "-c:v libxvid -g 12 -bf 2 -q:v 5");
    let right = hash(&play(&avi));
    assert_eq!(right.len(), 79);
    // Xvid leaves two places empty after the first picture.
    assert!(right.windows(2).skip(1).all(|w| w[1].1 - w[0].1 == 1800), "{:?}", right.iter().map(|r| r.1).collect::<Vec<_>>());
    let same = |name: &str, data: &[u8], right: &[(Vec<u8>, u64)]| {
        let found = hash(&play(data));
        let wrong = found.iter().zip(right).position(|(a, b)| a.0 != b.0 || a.1.abs_diff(b.1) > 90);
        assert!(found.len() == right.len() && wrong.is_none(), "{name}: {} bilder, fel vid {wrong:?}", found.len());
    };
    let packed = chunks(&avi);
    assert!(packed.iter().any(|c| c.len() == 6), "Xvid packar inte längre ihop bilder");
    same("Windows i Matroska", &windows(&packed, b"XVID", (352, 288), &[]), &right);
    let whole = Temp::with("forpackad.mkv", &stream("forpackad-forst.mkv", SIZE, "-c:v mpeg4 -g 12 -bf 2 -q:v 5"));
    let plain = hash(&play(&whole.read()));
    assert_eq!(plain.len(), 80);
    for (name, args) in [("TS", "-bsf:v dump_extra -f mpegts"), ("MP4", "-movflags empty_moov+default_base_moof -f mp4"), ("AVI", "-f avi")] {
        let args: Vec<_> = ["-i", &whole.0, "-c", "copy"].into_iter().chain(args.split(' ')).collect();
        same(name, &ffmpeg(&args, &[]), &plain);
    }
    // A picture split between two packets, as in streams that are cut in the wrong place.
    let (demuxer, packets) = straight(&avi, 1 << 16);
    let mut split = Vec::new();
    for (n, p) in packets.iter().enumerate() {
        let at = if n % 3 == 0 && p.data.len() > 2000 { p.data.len() / 2 } else { p.data.len() };
        split.push(Packet { data: p.data[..at].to_vec(), ..p.clone() });
        if at < p.data.len() {
            split.push(Packet { data: p.data[at..].to_vec(), pts: None, ..p.clone() });
        }
    }
    assert!(hash(&decode(&split, &demuxer.tracks()[0].private)) == right, "delade paket");
}

/// Damaged, cut off and pure junk: never a halt, and what is missing is not black.
#[test]
fn skadade_bilder_lagas() {
    let mut random = random(7);
    let mut slowest = Duration::ZERO;
    let (mut pictures, mut damaged) = (0, 0);
    for options in [
        "-c:v mpeg4 -g 12 -bf 2 -q:v 5 -ps 300", "-c:v mpeg4 -g 12 -q:v 5 -ps 500 -data_partitioning 1", "-c:v libxvid -g 12 -bf 2 -q:v 4 -gmc 1 -flags +mv4+qpel",
        "-vf interlace -c:v mpeg4 -g 12 -bf 2 -flags +ildct+ilme+qpel",
    ] {
        let data = stream("skadad.avi", SIZE, options);
        let (demuxer, packets) = straight(&data, 1 << 16);
        for round in 0..40 {
            let mut packets = packets.clone();
            for packet in &mut packets {
                match random(6) {
                    0 => packet.data.truncate(random(packet.data.len() + 1)),
                    1 | 2 => {
                        for _ in 0..=random(8) {
                            let at = random(packet.data.len());
                            packet.data[at] = random(256) as u8;
                        }
                    }
                    3 if round % 4 == 0 => packet.data.iter_mut().skip(5).for_each(|b| *b = random(256) as u8),
                    _ => {}
                }
            }
            let start = tid::busy();
            let out = decode(&packets, &demuxer.tracks()[0].private);
            slowest = slowest.max((tid::busy() - start) / packets.len() as u32);
            pictures += out.len();
            damaged += out.iter().filter(|p| p.damaged).count();
        }
    }
    println!("{pictures} bilder, {damaged} märkta som skadade, högst {slowest:?} per bild");
    assert!(pictures > 5000 && damaged > pictures / 4 && slowest < Duration::from_millis(40));

    // A lost part in the middle of a picture is filled from the picture before.
    let data = stream("lagad.avi", SIZE, "-c:v mpeg4 -g 50 -q:v 4 -ps 400");
    let (demuxer, mut packets) = straight(&data, 1 << 16);
    let right = decode(&packets, &demuxer.tracks()[0].private);
    let size = packets[20].data.len();
    packets[20].data.drain(size / 3..size / 2);
    let mended = decode(&packets, &demuxer.tracks()[0].private);
    let apart = |n: usize| {
        let (a, b) = (visible(&mended[n]), visible(&right[n]));
        a.iter().zip(&b).map(|(a, b)| f64::from(a.abs_diff(*b))).sum::<f64>() / a.len() as f64
    };
    println!("lagad bild: {:.2} steg fel i medeltal, tio bilder senare {:.2}", apart(20), apart(30));
    assert!(!mended[19].damaged && mended[20].damaged && mended[30].damaged && !mended[50].damaged);
    assert!(apart(19) == 0.0 && apart(20) > 0.0 && apart(20) < 12.0 && apart(50) == 0.0);
}

#[test]
fn farten() {
    let data = stream("fart.avi", "1920x1080", "-c:v mpeg4 -g 50 -bf 2 -b:v 12M -flags +qpel+mv4");
    let (demuxer, packets) = straight(&data, 1 << 16);
    let start = tid::busy();
    let count = decode(&packets, &demuxer.tracks()[0].private).len();
    let each = (tid::busy() - start).as_secs_f64() * 1000.0 / count as f64;
    println!("full HD med fjärdedelar: {each:.2} ms per bild på en tråd");
    assert!(cfg!(debug_assertions) || each < 20.0);
}
