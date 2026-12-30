//! All the way from TS and Matroska: the tracks, the languages and the text.
use crate::common::{Temp, ffprobe};
use crate::tools::text;
use crate::writer::{self, Flags, Region, Ts};
use dopeplayer::demux::{Codec, Demuxer, Packet, PageKind, TextPage, Track, ts::TsDemuxer};
use dopeplayer::text::{Content, Decoder, Event, Timeline};

fn teletext_info() -> Vec<u8> {
    [&[0x56, 15][..], b"swe", &[2 << 3 | 1, 0x99], b"FIN", &[5 << 3, 0x88], b"nor", &[1 << 3 | 1, 0]].concat()
}

fn dvb_info() -> Vec<u8> {
    [&[0x59, 16][..], b"swe", &[0x10, 0, 1, 0, 2], b"dan", &[0x24, 0, 3, 0, 3]].concat()
}

/// A broadcast with teletext and pictures: two texts each, and finally none.
fn broadcast(start: u64) -> Vec<u8> {
    let mut ts = Ts::new(&[(0x200, 6, teletext_info()), (0x201, 6, dvb_info())]);
    let flags = Flags { erase: true, subtitle: true, hide_header: true, option: 2, serial: true, ..Flags::default() };
    let end = writer::header(1, 0xff, flags, b"");
    for (n, words) in ["F|rsta", "Andra", ""].into_iter().enumerate() {
        let time = (start + n as u64 * 90_000) & ((1 << 33) - 1);
        let line = writer::row(1, 20, &[b"\x0b\x0b", words.as_bytes(), b"\x0a\x0a"].concat());
        ts.pes(0x200, time, &writer::teletext_pes(&[writer::header(1, 0x99, flags, b""), line, end]));
        let region = Region { id: 1, width: 8, height: 2, depth: 4, clut: 0, fill: Some(0), objects: vec![(1, 0, 0)] };
        let shown: &[(u8, u16, u16)] = if words.is_empty() { &[] } else { &[(1, 100, 200)] };
        let parts = [
            writer::composition(1, 30, 2, shown),
            region.write(1),
            writer::object(1, 1, 8, &[1 + n as u8; 16], 4, &[], false),
            writer::segment(0x80, 1, &[]),
        ];
        ts.pes(0x201, time, &writer::dvb_pes(&parts));
    }
    ts.data
}

fn read(data: &[u8], chunk: usize) -> (Vec<Track>, Vec<Packet>) {
    let mut demuxer = TsDemuxer::new();
    let mut packets = Vec::new();
    for part in data.chunks(chunk) {
        demuxer.push(part);
        packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
    }
    demuxer.finish();
    packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
    (demuxer.tracks().to_vec(), packets)
}

#[test]
fn sidorna_i_sandningens_tabell() {
    let data = broadcast(0);
    let (tracks, _) = read(&data, 1000);
    assert_eq!((tracks[0].codec, tracks[1].codec), (Codec::Teletext, Codec::DvbSubtitle));
    let page = |language: &str, hearing_impaired, kind| TextPage { language: Some(language.into()), hearing_impaired, kind };
    let teletext = |magazine, page, subtitle| PageKind::Teletext { magazine, page, subtitle };
    assert_eq!(tracks[0].pages, [
        page("swe", false, teletext(1, 0x99, true)),
        page("fin", true, teletext(8, 0x88, true)),
        page("nor", false, teletext(1, 0, false)),
    ]);
    assert_eq!(tracks[1].pages, [
        page("swe", false, PageKind::Dvb { composition: 1, ancillary: 2 }),
        page("dan", true, PageKind::Dvb { composition: 3, ancillary: 3 }),
    ]);
    // FFmpeg reads the same descriptions.
    let file = Temp::with("sidor.ts", &data);
    let theirs = ffprobe(&["-show_streams"], &file.0);
    assert_eq!((theirs[0]["codec_name"].as_str(), theirs[1]["codec_name"].as_str()), ("dvb_teletext", "dvb_subtitle"));
    assert_eq!((theirs[0]["tag:language"].as_str(), theirs[1]["tag:language"].as_str()), ("swe,FIN,nor", "swe,dan"));
}

/// Broken descriptions: what can be read must be included.
#[test]
fn trasiga_beskrivningar() {
    let mut info = teletext_info();
    info[1] = 200;
    let ts = Ts::new(&[(0x200, 6, info), (0x201, 6, vec![0x59]), (0x202, 6, vec![0x59, 3, 1, 2, 3]), (0x203, 6, vec![])]);
    let (tracks, _) = read(&ts.data, 188);
    assert_eq!(tracks[0].pages.len(), 3);
    assert_eq!((tracks[1].codec, tracks[1].pages.len()), (Codec::Unknown(6), 0));
    assert_eq!((tracks[2].codec, tracks[2].pages.len()), (Codec::DvbSubtitle, 0));
    assert_eq!(tracks[3].codec, Codec::Unknown(6));
}

/// All the way to the timeline, in pieces of different sizes and when the clock wraps around.
#[test]
fn fran_ts_till_tidslinje() {
    let start = (1u64 << 33) - 90_000 - 10;
    let data = broadcast(start);
    let (tracks, whole) = read(&data, data.len());
    for chunk in [1, 7, 188, 1000] {
        assert!(read(&data, chunk).1 == whole, "{chunk}");
    }
    for (track, page) in [(&tracks[0], 0), (&tracks[1], 0)] {
        let mut decoder = Decoder::new(track, page).unwrap();
        let mut line = Timeline::new();
        for packet in whole.iter().filter(|p| p.track == track.id) {
            let pts = packet.pts.unwrap() as i64;
            let time = if pts < 1 << 32 { pts + (1 << 33) } else { pts };
            line.extend(decoder.decode(packet, Some(time)));
        }
        line.extend(decoder.finish());
        let mut at = |seconds: f64| -> Option<String> {
            match &line.visible(start as i64 + (seconds * 90_000.0) as i64)[..] {
                [] => None,
                [cue] => Some(match &cue.content {
                    Content::Text(_) => text(cue).plain(),
                    Content::Bitmap(b) => b.parts[0].pixels[0].to_string(),
                }),
                more => panic!("{more:?}"),
            }
        };
        let words = if track.codec == Codec::Teletext { ["Första", "Andra"] } else { ["1", "2"] };
        assert_eq!(at(-0.1), None);
        assert_eq!(at(0.5).as_deref(), Some(words[0]));
        assert_eq!(at(1.5).as_deref(), Some(words[1]));
        assert_eq!(at(2.5), None);
    }
    // The Finnish page is in the table but is not sent.
    let mut decoder = Decoder::new(&tracks[0], 1).unwrap();
    let events: Vec<Event> = whole.iter().flat_map(|p| decoder.decode(p, Some(0))).collect();
    assert_eq!(events, []);
}
