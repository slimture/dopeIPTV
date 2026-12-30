//! Broken data: nothing may crash, hang or eat memory, and the next whole picture must come out right.
use crate::discs;
use crate::dvb::picture;
use crate::files;
use crate::tid;
use crate::tools::{Random, peak};
use crate::writer::{self, Flags, Line, Region, Ts, header, row, teletext_pes};
use dopeplayer::demux::{Codec, Demuxer, Packet, PageKind, TextPage, Track, ts::TsDemuxer};
use dopeplayer::text::{Decoder, Event, SECOND, Timeline, file};
use std::time::{Duration, Instant};

fn damage(r: &mut Random, data: &mut Vec<u8>) {
    for _ in 0..1 + r.below(6) {
        if data.is_empty() {
            return;
        }
        let at = r.below(data.len());
        // Often in the beginning, where the fields with lengths are.
        let at = if r.flag() { at } else { at.min(r.below(60)) };
        match r.below(7) {
            0 | 1 => data[at] ^= 1 << r.below(8),
            2 => data[at] = [0, 0xff, 0x0f, 0x80, 0x7f][r.below(5)],
            3 => data[at] = r.next() as u8,
            4 => data.truncate(at),
            5 => {
                let end = (at + r.below(40)).min(data.len());
                data.drain(at..end);
            }
            _ => {
                let end = (at + r.below(200)).min(data.len());
                let copy = data[at..end].to_vec();
                let to = r.below(data.len());
                data.splice(to..to, copy);
            }
        }
    }
}

fn track(codec: Codec, private: &[u8], pages: Vec<TextPage>) -> Track {
    // The rest of the fields do not matter for text.
    let mut demuxer = TsDemuxer::new();
    demuxer.push(&Ts::new(&[(0x100, 6, vec![0x59, 0])]).data);
    let track = demuxer.tracks().first().cloned().expect("inget spår i tabellen");
    Track { codec, private: private.to_vec(), pages, ..track }
}

fn packet(data: Vec<u8>) -> Packet {
    Packet {
        track: 0,
        pts: None,
        ahead: None,
        duration: None,
        keyframe: true,
        trim_start: 0,
        trim_end: 0,
        discontinuity: false,
        torn: false,
        lock: Default::default(),
        data,
        settings: Vec::new(),
        placed: false,
        seal: None,
    }
}

fn teletext_page(r: &mut Random) -> Vec<u8> {
    let flags = Flags { subtitle: true, erase: true, ..Flags::default() };
    let mut lines: Vec<Line> = vec![header(1, 0x99, flags, b"")];
    for y in 0..1 + r.below(4) {
        let words: Vec<u8> = (0..20).map(|_| b'a' + r.below(26) as u8).collect();
        lines.push(row(1, 18 + y as u8, &[b"\x0b\x0b", &words[..], b"\x0a\x0a"].concat()));
        lines.push(writer::enhancement(1, 26, y as u8, &[writer::triplet(40 + 18, 4, 0), writer::triplet(3, 0x11, b'a'.into())]));
    }
    lines.push(header(1, 0xff, Flags { subcode: 0x3f7e, ..Flags::default() }, b""));
    teletext_pes(&lines)
}

fn dvb_page(r: &mut Random) -> Vec<u8> {
    let depth = [2, 4, 8][r.below(3)];
    let dots = picture(r, 60, 20, 1 << depth);
    let region = Region { id: 0, width: 60, height: 20, depth, clut: 0, fill: Some(0), objects: vec![(1, 0, 0)] };
    writer::dvb_pes(&[
        writer::composition(1, 5, 2, &[(0, 10, 10)]),
        region.write(1),
        writer::clut(1, 0, depth, true, &[(1, [200, 100, 90, 0]), (2, [90, 100, 90, 0])]),
        writer::object(1, 1, 60, &dots, depth, &[], false),
        writer::segment(0x80, 1, &[]),
    ])
}

fn pgs_page(r: &mut Random) -> Vec<u8> {
    let size = (720, 576);
    [
        discs::composition(size, 0x80, 0, &[discs::Placed(1, 30, 40, 0x80, [2, 2, 50, 10])]),
        discs::palette(0, &discs::table(r, 20)),
        discs::object(1, 60, &picture(r, 60, 20, 20), 100),
        discs::part(0x80, &[]),
    ]
    .concat()
}

fn vobsub_page(r: &mut Random) -> Vec<u8> {
    let rows: Vec<u8> = (0..60).map(|_| r.next() as u8).collect();
    let start = 4 + rows.len();
    let mut d = discs::words(&[start + 24, start]);
    d.extend(rows);
    d.extend(discs::words(&[0, start]));
    d.extend([1, 3, 0x32, 0x10, 4, 0xff, 0xf0, 5, 0x00, 0xa0, 0x31, 0x01, 0x40, 0x1f, 6, 0, 4, 0, 30, 0xff]);
    d
}

type Page = fn(&mut Random) -> Vec<u8>;

fn kinds() -> Vec<(&'static str, Track, Page)> {
    let page = |kind| vec![TextPage { language: None, hearing_impaired: false, kind }];
    let teletext = PageKind::Teletext { magazine: 1, page: 0x99, subtitle: true };
    let dvb = PageKind::Dvb { composition: 1, ancillary: 1 };
    let ass = b"[Script Info]\nPlayResX: 100\n[V4+ Styles]\nStyle: Default,A,9,&H0,&H0,&H0,&H0,0,0,0,0,100,100,0,0,1,1,0,2,1,1,1,1\n";
    let words: Page = |r| {
        let text = ["{\\an8\\pos(1,2)}hej<b>", "<i>på</i> &amp; <c.red>", "{\\p1}m 0 0{\\p0}\\N<font color=#123456>du"];
        let list: Vec<&str> = (0..4).map(|_| text[r.below(3)]).collect();
        format!("1,0,Default,,0,0,0,,{}", list.concat()).into_bytes()
    };
    let styled: Page = |r| {
        let mut out = [&[0, 9][..], "hej då!!".as_bytes(), &[0, 0, 0, 34], b"styl", &[0, 2]].concat();
        for _ in 0..2 {
            let from = r.below(9) as u8;
            out.extend([0, from, 0, from + 1 + r.below(5) as u8, 0, 1, r.below(8) as u8, 18, 9, 8, 7, 255]);
        }
        out
    };
    let document: Page = |r| {
        let text = ["<span style=\"a\" region=\"r\">hej</span>", "<br/> &amp; &#229;", "<span tts:color=\"red\" xml:space=\"preserve\"> du</span>"];
        let rows: String = (0..3).map(|_| format!("<p>x{}</p>", text[r.below(3)])).collect();
        format!("<tt ttp:frameRate=\"25\"><head><styling><style xml:id=\"a\" style=\"a\" tts:fontSize=\"2c\"/></styling><layout><region xml:id=\"r\" tts:origin=\"1% 2%\" tts:extent=\"9c 10px\"/></layout></head><body><div>{rows}</div></body></tt>").into_bytes()
    };
    vec![
        ("text-tv", track(Codec::Teletext, b"", page(teletext)), teletext_page),
        ("dvb", track(Codec::DvbSubtitle, b"", page(dvb)), dvb_page),
        ("pgs", track(Codec::Pgs, b"", Vec::new()), pgs_page),
        ("vobsub", track(Codec::VobSub, b"palette: 0, ff, ff00, ff0000", Vec::new()), vobsub_page),
        ("srt", track(Codec::Text, b"", Vec::new()), words),
        ("webvtt", track(Codec::WebVtt, b"", Vec::new()), words),
        ("ttml", track(Codec::Ttml, b"", Vec::new()), document),
        ("ass", track(Codec::Ass, ass, Vec::new()), words),
        ("tx3g", track(Codec::Tx3g, &[1; 30], Vec::new()), styled),
    ]
}

#[test]
fn trasiga_paket() {
    for (n, (name, track, make)) in kinds().into_iter().enumerate() {
        let mut r = Random(100 + n as u32);
        let mut decoder = Decoder::new(&track, 0).unwrap();
        let mut timeline = Timeline::new();
        let (mut slowest, mut shown) = (Duration::ZERO, 0);
        let mut most: f64 = 0.0;
        for round in 1..4000i64 {
            let time = round * 3 * SECOND;
            let mut data = make(&mut r);
            damage(&mut r, &mut data);
            let start = Instant::now();
            most = most.max(peak(|| {
                timeline.extend(decoder.decode(&packet(data), Some(time)));
                for part in 0..3 {
                    shown += timeline.visible(time + part * SECOND).len();
                    timeline.next_change(time);
                }
            }));
            slowest = slowest.max(start.elapsed());
            if round % 10 == 0 {
                // A whole picture afterward comes out exactly as for a new decoder.
                let clean = packet(make(&mut r));
                let mut fresh = Decoder::new(&track, 0).unwrap();
                let mut want = fresh.decode(&clean, Some(time + SECOND));
                want.extend(fresh.finish());
                let mut got = decoder.decode(&clean, Some(time + SECOND));
                got.extend(decoder.finish());
                assert!(!want.is_empty(), "{name}");
                // What was waiting in a broken page may come first.
                assert!(got.ends_with(&want), "{name} {round}:\n{got:?}\n{want:?}");
            }
        }
        println!("{name}: {shown} visade, långsammast {slowest:?}, högst {most:.1} MB");
        assert!(shown > 500, "{name}: {shown}");
        assert!(slowest < Duration::from_millis(500), "{name}: {slowest:?}");
        assert!(most < 80.0, "{name}: {most} MB");
    }
}

#[test]
fn rent_brus() {
    for (n, (name, track, _)) in kinds().into_iter().enumerate() {
        let mut r = Random(200 + n as u32);
        let mut decoder = Decoder::new(&track, 0).unwrap();
        for round in 0..2000 {
            let size = r.below(3000);
            let mut data: Vec<u8> = (0..size).map(|_| r.next() as u8).collect();
            if name == "dvb" && size > 8 {
                data[..8].copy_from_slice(&[0x20, 0, 0x0f, 0x10 + r.below(6) as u8, 0, 1, 0, r.next() as u8]);
            }
            decoder.decode(&packet(data), Some(round * SECOND));
        }
    }
}

#[test]
fn trasiga_filer() {
    let mut r = Random(300);
    let source = files::source(&mut r, 12);
    let ttml = files::ttml(&source);
    let (mut slowest, mut most, mut count) = (Duration::ZERO, 0.0f64, 0);
    for round in 0..3000 {
        let mut data = [&source.srt, &source.vtt, &source.ass, &ttml][round % 4].clone().into_bytes();
        for _ in 0..1 + r.below(4) {
            damage(&mut r, &mut data);
        }
        let start = Instant::now();
        most = most.max(peak(|| {
            let mut timeline = Timeline::of(file(&data));
            for second in 0..60 {
                count += timeline.visible(second * SECOND).len();
            }
        }));
        slowest = slowest.max(start.elapsed());
    }
    println!("{count} visade, långsammast {slowest:?}, högst {most:.1} MB");
    assert!(count > 10_000 && slowest < Duration::from_millis(200) && most < 10.0);
}

/// The worst we have come up with: characters that make the reader search ahead over and over.
#[test]
fn elaka_filer_tar_inte_lang_tid() {
    let many = |piece: &str| piece.repeat(1_000_000 / piece.len());
    let srt = "1\n00:00:01,000 --> 00:00:02,000\n";
    let vtt = "WEBVTT\n\n00:01.000 --> 00:02.000\n";
    let ass = "[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,";
    let ttml = "<tt><body><div><p begin=\"1s\" end=\"2s\">";
    let pieces = ["<br/>", "<span>", "<p>x</p>", "<!--", "<!DOCTYPE [", "<a b='", "<span begin=\"0.1s\">x</span>", "<", "&", "{\\", "{", "<b>", "</b>", "<i>x</i>", "{\\t(", "(", "\\", "{\\i1}x", "<font color=", "\\N", "\n", "&#"];
    for start in [srt, vtt, ass, ttml] {
        for piece in pieces {
            let data = format!("{start}{}", many(piece));
            let begin = tid::busy();
            let used = peak(|| {
                file(data.as_bytes());
            });
            let time = tid::busy() - begin;
            assert!(time < tid::seconds(1.0), "{start}{piece}: {time:?}");
            assert!(used < 200.0, "{start}{piece}: {used} MB");
        }
    }
    let times: String = (0..40_000).map(|n| format!("00:01.000 --> 00:02.000\nx{n}\n\n")).collect();
    for start in ["", "WEBVTT\n\n"] {
        let begin = tid::busy();
        let mut timeline = Timeline::of(file(format!("{start}{times}").as_bytes()));
        let count = timeline.visible(SECOND + 1).len();
        assert!(count > 10_000, "{start}{count}");
        assert!(tid::busy() - begin < tid::seconds(1.0));
    }
}

/// The largest regions that can be asked for, drawn time after time.
#[test]
fn elaka_dvb_paket() {
    let list: Vec<(u8, u16, u16)> = (0..=255).map(|n| (n, 0, 0)).collect();
    let mut set = vec![writer::composition(1, 5, 2, &list)];
    for id in 0..=255 {
        let objects = vec![(1, 0, 0); 1000];
        set.push(Region { id, width: 4096, height: 4096, depth: 8, clut: 0, fill: Some(1), objects }.write(1));
    }
    let long: Vec<u8> = [0x12].into_iter().chain([0, 0xff, 5].repeat(15_000)).collect();
    let mut body = vec![0, 1, 0];
    body.extend((long.len() as u16).to_be_bytes());
    body.extend([0, 0]);
    body.extend(long);
    for _ in 0..50 {
        set.push(writer::segment(0x13, 1, &body));
    }
    let data = writer::dvb_pes(&set);
    let (_, track, _) = kinds().swap_remove(1);
    let mut decoder = Decoder::new(&track, 0).unwrap();
    let begin = tid::busy();
    let used = peak(|| {
        decoder.decode(&packet(data), Some(0));
    });
    let time = tid::busy() - begin;
    println!("{time:?}, {used:.1} MB");
    assert!(time < tid::seconds(1.0) && used < 80.0, "{time:?}, {used} MB");
}

fn events(data: &[u8], sizes: &mut dyn FnMut() -> usize) -> Vec<(u32, Event)> {
    let mut demuxer = TsDemuxer::new();
    let mut decoders: Vec<(u32, Decoder)> = Vec::new();
    let (mut out, mut rest) = (Vec::new(), data);
    while !rest.is_empty() {
        let (now, later) = rest.split_at(sizes().clamp(1, rest.len()));
        rest = later;
        demuxer.push(now);
        if rest.is_empty() {
            demuxer.finish();
        }
        while let Some(packet) = demuxer.next_packet() {
            if !decoders.iter().any(|d| d.0 == packet.track) {
                let track = demuxer.tracks().iter().find(|t| t.id == packet.track).unwrap();
                decoders.extend(Decoder::new(track, 0).map(|d| (track.id, d)));
            }
            if let Some((id, decoder)) = decoders.iter_mut().find(|d| d.0 == packet.track) {
                out.extend(decoder.decode(&packet, packet.pts.map(|t| t as i64)).into_iter().map(|e| (*id, e)));
            }
        }
    }
    out
}

#[test]
fn trasig_ts_i_olika_stora_bitar() {
    let mut r = Random(400);
    let info = |tag: u8, rest: &[u8]| [&[tag, rest.len() as u8 + 3][..], b"swe", rest].concat();
    let mut ts = Ts::new(&[(0x200, 6, info(0x56, &[0x11, 0x99])), (0x201, 6, info(0x59, &[0x10, 0, 1, 0, 1]))]);
    for n in 1..60 {
        ts.pes(0x200, n * 90_000, &teletext_page(&mut r));
        ts.pes(0x201, n * 90_000, &dvb_page(&mut r));
    }
    let clean = events(&ts.data, &mut || 188);
    assert!(clean.len() > 100, "{}", clean.len());
    let mut total = 0;
    for _ in 0..60 {
        let mut data = ts.data.clone();
        for _ in 0..r.below(5) {
            damage(&mut r, &mut data);
        }
        for _ in 0..r.below(300) {
            let at = r.below(data.len().max(1));
            data.iter_mut().skip(at).take(1).for_each(|b| *b ^= 1 << r.below(8));
        }
        let whole = events(&data, &mut || usize::MAX);
        let mut sizes = Random(r.next() | 1);
        assert!(events(&data, &mut || 1 + sizes.below(700)) == whole);
        total += whole.len();
    }
    println!("{total} händelser ur trasig TS, {} ur den hela", clean.len());
}
