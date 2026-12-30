//! Bitmap subtitles from Blu-ray (PGS) and DVD (VobSub), against FFmpeg.
use crate::common::{Temp, ffmpeg, ffprobe};
use crate::dvb::{broadcast, picture};
use crate::tools::{Random, bitmap, canvas, decode, difference, pictures};
use crate::writer::{self, Region};
use dopeplayer::demux::{Codec, Packet, Track};
use dopeplayer::text::pgs::Pgs;
use dopeplayer::text::vobsub::VobSub;
use dopeplayer::text::{Cue, Decoder, Event, SECOND};

pub fn part(kind: u8, body: &[u8]) -> Vec<u8> {
    [&[kind][..], &(body.len() as u16).to_be_bytes(), body].concat()
}

pub fn words(list: &[usize]) -> Vec<u8> {
    list.iter().flat_map(|&v| (v as u16).to_be_bytes()).collect()
}

/// The object's number, place, flag (0x40 forced, 0x80 cropped) and cropping.
pub struct Placed(pub u16, pub usize, pub usize, pub u8, pub [usize; 4]);

pub fn composition(size: (u32, u32), state: u8, palette: u8, list: &[Placed]) -> Vec<u8> {
    let mut d = words(&[size.0 as usize, size.1 as usize]);
    d.extend([0x10, 0, 0, state, if state == 0 { 0x80 } else { 0 }, palette, list.len() as u8]);
    for Placed(id, x, y, flag, crop) in list {
        d.extend(id.to_be_bytes());
        d.extend([0, *flag]);
        d.extend(words(&[*x, *y]));
        if flag & 0x80 != 0 {
            d.extend(words(crop));
        }
    }
    part(0x16, &d)
}

pub fn window(size: (u32, u32)) -> Vec<u8> {
    part(0x17, &[&[1, 0][..], &words(&[0, 0, size.0 as usize, size.1 as usize])].concat())
}

pub fn palette(id: u8, colors: &[[u8; 4]]) -> Vec<u8> {
    let mut d = vec![id, 0];
    for (n, color) in colors.iter().enumerate() {
        d.push(n as u8);
        d.extend(color);
    }
    part(0x14, &d)
}

/// The picture in at most `piece` bytes per part.
pub fn object(id: u16, width: usize, dots: &[u8], piece: usize) -> Vec<u8> {
    let mut packed = Vec::new();
    for line in dots.chunks(width) {
        let mut at = 0;
        while at < width {
            let color = line[at];
            let run = line[at..].iter().take_while(|&&c| c == color).count().min(16383);
            at += run;
            let (high, low) = ((run >> 8) as u8, run as u8);
            match (color, run) {
                (0, 64..) => packed.extend([0, 0x40 | high, low]),
                (0, _) => packed.extend([0, low]),
                (_, 1..3) => packed.extend(std::iter::repeat_n(color, run)),
                (_, 64..) => packed.extend([0, 0xc0 | high, low, color]),
                _ => packed.extend([0, 0x80 | low, color]),
            }
        }
        packed.extend([0, 0]);
    }
    let length = (packed.len() + 4) as u32;
    let mut data = length.to_be_bytes()[1..].to_vec();
    data.extend(words(&[width, dots.len() / width]));
    data.extend(packed);
    let count = data.chunks(piece).count();
    let mut out = Vec::new();
    for (n, bit) in data.chunks(piece).enumerate() {
        let flag = if n == 0 { 0x80 } else { 0 } | if n + 1 == count { 0x40 } else { 0 };
        out.extend(part(0x15, &[&id.to_be_bytes()[..], &[0, flag], bit].concat()));
    }
    out
}

/// A `.sup` file: each part with the time in front.
fn sup(sets: &[(u32, Vec<u8>)]) -> Vec<u8> {
    let mut out = Vec::new();
    for (time, set) in sets {
        let mut rest = &set[..];
        while !rest.is_empty() {
            let size = 3 + usize::from(u16::from_be_bytes([rest[1], rest[2]]));
            out.extend(b"PG");
            out.extend(time.to_be_bytes());
            out.extend([0; 4]);
            out.extend(&rest[..size]);
            rest = &rest[size..];
        }
    }
    out
}

pub fn table(r: &mut Random, count: usize) -> Vec<[u8; 4]> {
    let mut dot = || 16 + r.below(220) as u8;
    let mut list: Vec<_> = (0..count).map(|_| [dot(), dot(), dot(), dot()]).collect();
    list[0][3] = 0;
    list
}

#[test]
fn pgs_i_matroska_som_ffmpeg() {
    let mut r = Random(21);
    let (mut count, mut worst) = (0, 0);
    for size in [(720, 480), (720, 576), (1280, 720), (1920, 1080)] {
        let mut sets = Vec::new();
        for n in 0..5u32 {
            let (w1, h1) = (8 + r.below(500), 1 + r.below(80));
            let (w2, h2) = (8 + r.below(300), 1 + r.below(60));
            let colors = [4, 30, 256][r.below(3)];
            let places = |x: usize| [Placed(1, x, 20, 0, [0; 4]), Placed(2, 90, 300 + x, 0, [0; 4])];
            let x = r.below(100);
            let time = 90_000 * (4 * n + 1);
            let mut set = composition(size, 0x80, 0, &places(x));
            set.extend(window(size));
            set.extend(palette(0, &table(&mut r, colors)));
            set.extend(object(1, w1, &picture(&mut r, w1, h1, colors), 100 + r.below(4000)));
            set.extend(object(2, w2, &picture(&mut r, w2, h2, colors), 60_000));
            set.extend(part(0x80, &[]));
            sets.push((time, set));
            // Only new colors, as when the text is faded out.
            let fade = [composition(size, 0, 0, &places(x)), palette(0, &table(&mut r, colors)), part(0x80, &[])];
            sets.push((time + 90_000, fade.concat()));
            sets.push((time + 180_000, [composition(size, 0, 0, &[]), part(0x80, &[])].concat()));
        }
        let data = sup(&sets);
        let file = Temp::with("pgs.sup", &data);
        let ours = decode(&ffmpeg(&["-copyts", "-i", &file.0, "-map", "0", "-c", "copy", "-f", "matroska"], &[]));
        assert_eq!(ours.len(), 15);
        for (event, (time, _)) in ours.iter().zip(&sets) {
            let (Event::Page(Cue { start, .. }) | Event::Clear(start)) = event else { panic!("{event:?}") };
            assert!((start - i64::from(*time)).abs() <= 90);
        }
        let shown: Vec<_> = ours.iter().map(canvas).filter(|c| !c.is_empty()).collect();
        let mut theirs = pictures("pgs-ref.sup", &data, size, &[]);
        theirs.retain(|c| c.iter().any(|&b| b != 0));
        assert_eq!((shown.len(), theirs.len()), (10, 10));
        for (a, b) in shown.iter().zip(&theirs) {
            let (most, dots) = difference(a, b);
            assert!(most <= 2, "{size:?}: {most}, {dots} punkter");
            worst = worst.max(most);
            count += 1;
        }
    }
    println!("{count} bilder, störst skillnad {worst} av 255");
}

const WHITE: [u8; 4] = [235, 128, 128, 255];
const CLEAR: [u8; 4] = [16, 128, 128, 0];

#[test]
fn pgs_beskuren_tvingad_och_trasig() {
    let dots: Vec<u8> = (0..60).map(|n| (n % 7 % 2) as u8).collect();
    let crop = Placed(1, 5, 6, 0xc0, [2, 1, 4, 3]);
    let whole = [
        composition((720, 576), 0x80, 0, &[crop]),
        palette(0, &[CLEAR, WHITE]),
        object(1, 10, &dots, 20),
        part(0x80, &[]),
    ];
    let mut pgs = Pgs::default();
    let events = pgs.decode(&whole.concat(), SECOND, None);
    let [Event::Page(cue)] = &events[..] else { panic!("{events:?}") };
    let map = bitmap(cue);
    assert!(map.forced);
    let part_ = &map.parts[0];
    assert_eq!((part_.x, part_.y, part_.width, part_.height), (5, 6, 4, 3));
    let expected: Vec<u8> = (1..4).flat_map(|y| dots[y * 10 + 2..][..4].to_vec()).collect();
    assert_eq!(part_.pixels, expected);
    // Only what is forced: of two objects the marked one remains, and without a mark it is empty.
    let shown = |marks: [u8; 2]| {
        let list = marks.map(|mark| Placed(1, 5, 6 + usize::from(mark), mark, [0; 4]));
        let set = [composition((720, 576), 0x80, 0, &list), whole[1].clone(), whole[2].clone(), whole[3].clone()].concat();
        let mut pgs = Pgs::default();
        pgs.only_forced = true;
        pgs.reset(); // As after a seek.
        pgs.decode(&set, SECOND, None)
    };
    let [Event::Page(cue)] = &shown([0, 0x40])[..] else { panic!() };
    assert_eq!(bitmap(cue).parts.iter().map(|p| p.y).collect::<Vec<_>>(), [70]);
    assert!(matches!(shown([0, 0])[..], [Event::Clear(SECOND)]));
    // The picture lost a piece: nothing is shown, rather that than half a text.
    let parts = object(1, 10, &dots, 20);
    let broken = [&whole[0][..], &whole[1], &parts[..parts.len() - 24], &whole[3]].concat();
    assert!(matches!(Pgs::default().decode(&broken, 0, None)[..], [Event::Clear(0)]));
    // The same thing one part at a time.
    let mut pgs = Pgs::default();
    let one: Vec<Event> = whole.iter().flat_map(|w| pgs.decode(w, SECOND, None)).collect();
    assert_eq!(one, events);
}

/// Pictures in the DVD format from FFmpeg's encoder, made from our DVB pictures.
#[test]
fn vobsub_i_matroska_som_ffmpeg() {
    let mut r = Random(22);
    let mut sets = Vec::new();
    for n in 0..8u32 {
        let (w, h) = (20 + 2 * r.below(300), 2 * (5 + r.below(40)));
        let mut colors = vec![CLEAR, WHITE, [16, 128, 128, 255], [81, 240, 90, 255]];
        colors[1][0] = 100 + r.below(100) as u8;
        let set = [
            composition((720, 576), 0x80, 0, &[Placed(1, 2 * r.below(40), 2 * r.below(200), 0, [0; 4])]),
            palette(0, &colors),
            object(1, w, &picture(&mut r, w, h, 4), 9000),
            part(0x80, &[]),
        ];
        sets.push((90_000 * (3 * n + 1), set.concat()));
        sets.push((90_000 * (3 * n + 3), [composition((720, 576), 0, 0, &[]), part(0x80, &[])].concat()));
    }
    let source = Temp::with("vobsub-in.sup", &sup(&sets));
    let args = ["-copyts", "-i", &source.0, "-c:s", "dvdsub", "-s", "720x576", "-f", "matroska"];
    let data = ffmpeg(&args, &[]);
    let ours = decode(&data);
    let shown: Vec<_> = ours.iter().map(canvas).filter(|c| !c.is_empty()).collect();
    let mut theirs = pictures("vobsub.mkv", &data, (720, 576), &[]);
    theirs.retain(|c| c.iter().any(|&b| b != 0));
    assert_eq!((shown.len(), theirs.len()), (8, 8));
    for (a, b) in shown.iter().zip(&theirs) {
        assert_eq!(difference(a, b).0, 0);
    }
    for (n, event) in ours.iter().filter(|e| matches!(e, Event::Page(_))).enumerate() {
        let Event::Page(cue) = event else { unreachable!() };
        let start = 90_000 * (3 * n as i64 + 1);
        assert!((cue.start - start).abs() <= 90, "{} {start}", cue.start);
    }
}

/// DivX puts bitmap subtitles among the pictures in AVI.
#[test]
fn xsub_i_avi_som_ffmpeg() {
    let mut r = Random(23);
    let mut sets = Vec::new();
    for n in 0..8u32 {
        let (w, h) = (20 + 2 * r.below(300), 2 * (5 + r.below(40)));
        let colors = vec![CLEAR, WHITE, [16, 128, 128, 255], [81, 240, 90, 255]];
        let set = [
            composition((720, 576), 0x80, 0, &[Placed(1, 2 * r.below(40), 2 * r.below(200), 0, [0; 4])]),
            palette(0, &colors),
            object(1, w, &picture(&mut r, w, h, 4), 9000),
            part(0x80, &[]),
        ];
        sets.push((90_000 * (3 * n + 1), set.concat()));
        sets.push((90_000 * (3 * n + 3), [composition((720, 576), 0, 0, &[]), part(0x80, &[])].concat()));
    }
    let source = Temp::with("xsub-in.sup", &sup(&sets));
    let video = ["-f", "lavfi", "-i", "color=black:s=720x576:r=5:d=26", "-map", "1:v", "-map", "0:s", "-c:v", "mpeg4"];
    // Via DVD, because the encoder wants to know when each text ends.
    let dvd = ffmpeg(&["-copyts", "-i", &source.0, "-c:s", "dvdsub", "-s", "720x576", "-f", "matroska"], &[]);
    let dvd = Temp::with("xsub-in.mkv", &dvd);
    let data = ffmpeg(&[&["-copyts", "-i", &dvd.0][..], &video, &["-c:s", "xsub", "-f", "avi"]].concat(), &[]);
    let ours = decode(&data);
    let mut theirs = pictures("xsub.avi", &data, (720, 576), &[]);
    theirs.retain(|c| c.iter().any(|&b| b != 0));
    // The times are text first in each piece. FFmpeg reads them only in the decoder.
    let times: Vec<_> = data.windows(27).filter(|w| w.starts_with(b"[00:") && w.ends_with(b"]")).map(|w| String::from_utf8_lossy(w)).collect();
    assert_eq!((ours.len(), theirs.len(), times.len()), (8, 8, 8));
    for (n, ((ours, theirs), times)) in ours.iter().zip(&theirs).zip(&times).enumerate() {
        let Event::Page(cue) = ours else { panic!("{ours:?}") };
        assert_eq!(difference(&canvas(ours), theirs).0, 0);
        let clock = |t: i64| format!("{:02}:{:02}:{:02}.{:03}", t / SECOND / 3600, t / SECOND / 60 % 60, t / SECOND % 60, t % SECOND / 90);
        assert_eq!(cue.start, SECOND * (3 * n as i64 + 1));
        assert_eq!(*times, format!("[{}-{}]", clock(cue.start), clock(cue.end.unwrap())));
    }
}

/// The newer kind has coverage for each color.
#[test]
fn xsub_med_tackning() {
    let mut track = Track::new(1, Codec::Xsub);
    track.private = vec![1, 2, 0xd0, 1, 0xe0]; // 720x480
    let mut data = b"[00:00:01.000-00:00:02.500]".to_vec();
    data.extend([20, 2, 16, 32, 35, 33, 2].iter().flat_map(|v: &u16| v.to_le_bytes()));
    data.extend([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 0, 100, 200, 255]);
    // Four pixels of color 1, and the rest of the row color 2. Then a row of color 3.
    data.extend([0x11, 0x00, 0x02, 0x00, 0x03]);
    data.splice(39..41, 3u16.to_le_bytes());
    let packet = Packet { track: 1, data: data.clone(), ..Packet::default() };
    let mut decoder = Decoder::new(&track, 0).unwrap();
    let events = decoder.decode(&packet, Some(SECOND));
    let [Event::Page(cue)] = &events[..] else { panic!("{events:?}") };
    let map = bitmap(cue);
    assert_eq!((map.canvas, map.parts[0].x, map.parts[0].y), ((720, 480), 16, 32));
    let dots: Vec<_> = map.parts[0].rgba().chunks(4).map(|c| c.to_vec()).collect();
    let row = |a: [u8; 4], b: [u8; 4]| [vec![a.to_vec(); 4], vec![b.to_vec(); 16]].concat();
    assert_eq!(dots, [row([4, 5, 6, 100], [7, 8, 9, 200]), row([10, 11, 12, 255], [10, 11, 12, 255])].concat());
    // Cut off and garbled: never a crash.
    let mut r = Random(77);
    for _ in 0..20_000 {
        let mut bad = data[..r.below(data.len() + 1)].to_vec();
        for _ in 0..r.below(4) {
            let at = r.below(data.len());
            if let Some(byte) = bad.get_mut(at) {
                *byte = r.next() as u8;
            }
        }
        decoder.decode(&Packet { track: 1, data: bad, ..Packet::default() }, Some(0));
    }
}

#[test]
fn vobsub_slutar_nar_kodaren_sa() {
    let sets: Vec<_> = (0..3)
        .map(|_| {
            vec![
                writer::composition(1, 2, 2, &[(0, 100, 400)]),
                Region { id: 0, width: 20, height: 2, depth: 2, clut: 0, fill: Some(1), objects: vec![(1, 0, 0)] }.write(1),
                writer::clut(1, 0, 2, true, &[(1, [235, 128, 128, 0]), (2, [90, 128, 128, 0]), (2, [90, 128, 128, 0])]),
                writer::object(1, 1, 20, &[2; 40], 2, &[], false),
                writer::segment(0x80, 1, &[]),
            ]
        })
        .collect();
    let source = Temp::with("slut.ts", &broadcast(&sets));
    let data = ffmpeg(&["-i", &source.0, "-c:s", "dvdsub", "-f", "matroska"], &[]);
    let events = decode(&data);
    // FFmpeg shortens each text to the next, one second away, and does not hand out the last.
    let file = Temp::with("slut.mkv", &data);
    assert_eq!(events.len(), ffprobe(&["-show_entries", "packet=pts"], &file.0).len());
    assert_eq!(events.len(), 2);
    for event in &events {
        let Event::Page(cue) = event else { panic!("{event:?}") };
        let length = cue.end.unwrap() - cue.start;
        assert!((length - SECOND).abs() <= 1024, "{length}");
    }
}

#[test]
fn vobsub_for_hand() {
    // Two rows: four pixels of color 1, and the rest of the row color 2.
    let mut d = vec![0, 0, 0, 0, 0x11, 0x00, 0x02, 0x11, 0x00, 0x02];
    let commands = d.len();
    d.extend(words(&[0, commands + 24]));
    d.extend([0, 3, 0x32, 0x10, 4, 0x0f, 0xf0, 5, 0x00, 0xa0, 0x11, 0x01, 0x40, 0x15, 6, 0, 4, 0, 7, 0xff]);
    assert_eq!(d.len(), commands + 24);
    d.extend(words(&[90, commands + 24]));
    d.extend([2, 0xff]);
    let size = d.len();
    d[..4].copy_from_slice(&words(&[size, commands]));
    let private = b"size: 720x480\npalette: 000000, 112233, 445566, ffffff\n";
    let event = VobSub::new(private).decode(&d, SECOND, None).unwrap();
    let Event::Page(cue) = &event else { panic!("{event:?}") };
    assert_eq!((cue.start, cue.end), (SECOND, Some(SECOND + 90 * 1024)));
    let map = bitmap(cue);
    assert!(map.forced && map.canvas == (720, 480));
    let part = &map.parts[0];
    assert_eq!((part.x, part.y, part.width, part.height), (10, 20, 8, 2));
    assert_eq!(part.pixels, [1, 1, 1, 1, 2, 2, 2, 2, 1, 1, 1, 1, 2, 2, 2, 2]);
    assert_eq!(part.palette[1], [0x11, 0x22, 0x33, 255]);
    assert_eq!(part.palette[2], [0x44, 0x55, 0x66, 255]);
    assert_eq!(part.palette[0][3], 0);
    // Command zero is the forced one, and one is the ordinary one.
    let mut forced = VobSub::new(private);
    forced.only_forced = true;
    assert_eq!(forced.decode(&d, SECOND, None).unwrap(), event);
    d[commands + 4] = 1;
    assert_eq!(forced.decode(&d, SECOND, None).unwrap(), Event::Clear(SECOND));
}
