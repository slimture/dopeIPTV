//! Files and streams made to fill the memory. Each one is small, or comes in small pieces, but asks for
//! a lot.
use super::{MB, alone, mb, most};
use dopeplayer::audio::decoder;
use dopeplayer::demux::{AudioInfo, Codec, Demuxer, auto::Auto};
use dopeplayer::net::dash::mpd;
use dopeplayer::net::url::Url;
use dopeplayer::text::{Content, Cue, Event, Line, Span, Text, Timeline};

/// An element in Matroska.
fn element(id: u32, body: &[u8]) -> Vec<u8> {
    let id = id.to_be_bytes();
    let from = id.iter().position(|b| *b != 0).unwrap();
    [&id[from..], &(1u64 << 56 | body.len() as u64).to_be_bytes(), body].concat()
}

/// `count` zeros packed with zlib: one zero, and then the same 258 over and over.
fn zeros(count: usize) -> Vec<u8> {
    let (mut out, mut held, mut bits) = (vec![0x78, 0x01], 0u32, 0);
    let mut put = |value: u32, size: u32, out: &mut Vec<u8>| {
        for n in 0..size {
            held |= (value >> (size - 1 - n) & 1) << bits;
            bits += 1;
            if bits == 8 {
                out.push(held as u8);
                (held, bits) = (0, 0);
            }
        }
    };
    put(1, 1, &mut out);
    put(0b10, 2, &mut out); // Fixed codes, with the lowest bit first.
    assert_eq!(count % 258, 1);
    put(0x30, 8, &mut out);
    for _ in 0..count / 258 {
        put(0b1100_0101, 8, &mut out);
        put(0, 5, &mut out);
    }
    put(0, 7, &mut out);
    put(0, ((3 + 8 + count / 258 * 13 + 7) as u32).wrapping_neg() % 8, &mut out);
    out.extend(((count % 65521) as u32 * 65536 + 1).to_be_bytes());
    out
}

fn matroska(encodings: &[u8], block: &[u8], blocks: usize) -> Vec<u8> {
    let track = [
        element(0xd7, &[1]), element(0x73c5, &[1]), element(0x83, &[2]), element(0x86, b"A_PCM/INT/LIT"),
        element(0xe1, &[element(0xb5, &48_000f32.to_be_bytes()), element(0x9f, &[1]), element(0x6264, &[16])].concat()), encodings.to_vec(),
    ];
    let head = [
        element(0x1a45_dfa3, &element(0x4282, b"matroska")),
        // Segment without a known length.
        vec![0x18, 0x53, 0x80, 0x67, 0x01, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff],
        element(0x1654_ae6b, &element(0xae, &track.concat())),
    ];
    let inside: Vec<u8> = (0..blocks as u16).flat_map(|n| element(0xa3, &[&[0x81][..], &n.to_be_bytes(), &[0x80], block].concat())).collect();
    [head.concat(), element(0x1f43_b675, &[element(0xe7, &[0]), inside].concat())].concat()
}

/// Like the reader does, but the packets are fetched only when everything has been read.
fn read(file: &[u8]) -> (usize, usize) {
    let (total, most) = most(|| {
        let mut demuxer = Auto::new(None, Default::default());
        file.chunks(64 << 10).for_each(|piece| demuxer.push(piece));
        demuxer.finish();
        std::iter::from_fn(|| demuxer.next_packet()).map(|p| p.data.len()).sum()
    });
    (total, most)
}

#[test]
fn packade_block_i_matroska_vaxer_inte_hur_mycket_som_helst() {
    let _alone = alone();
    let one = |body: &[u8]| element(0x6240, body);
    let zlib = one(&element(0x5034, &element(0x4254, &[0])));
    let block = zeros(258 * 16_000 + 1);
    let few = matroska(&element(0x6d80, &zlib), &block, 5);
    assert_eq!(read(&few).0, 5 * (258 * 16_000 + 1), "de vanliga ska gå igenom");
    let many = matroska(&element(0x6d80, &zlib), &block, 200);
    let (total, taken) = read(&many);
    println!("{:.1} MB blev {:.0} MB och tog {:.0}", mb(many.len()), mb(total), mb(taken));
    assert!(total > 32 * MB && taken < 160 * MB, "{:.0} MB", mb(taken));
    // Packed twice cannot be read at all.
    let twice = matroska(&element(0x6d80, &[one(&element(0x5034, &element(0x4254, &[0]))), one(&[element(0x5031, &[1]), element(0x5034, &element(0x4254, &[0]))].concat())].concat()), &block, 5);
    assert_eq!(read(&twice).0, 0);
}

fn crc(data: &[u8]) -> [u8; 4] {
    let mut sum = u32::MAX;
    for byte in data {
        sum ^= u32::from(*byte) << 24;
        for _ in 0..8 {
            sum = sum << 1 ^ if sum >> 31 == 1 { 0x04c1_1db7 } else { 0 };
        }
    }
    sum.to_be_bytes()
}

fn packet(pid: u16, start: bool, counter: usize, body: &[u8]) -> Vec<u8> {
    let mut out = vec![0x47, u8::from(start) << 6 | (pid >> 8) as u8, pid as u8, 0x10 | (counter & 15) as u8];
    out.extend(body);
    out.resize(188, 0xff);
    out
}

fn table(id: u8, body: &[u8]) -> Vec<u8> {
    let length = (body.len() + 9) as u16;
    let mut out = vec![id, 0xb0 | (length >> 8) as u8, length as u8, 0, 1, 0xc1, 0, 0];
    out.extend(body);
    out.extend(crc(&out));
    out
}

#[test]
fn hundra_spar_i_ts_delar_pa_utrymmet() {
    let _alone = alone();
    const TRACKS: u16 = 150;
    let pmt: Vec<u8> = [0xe1, 0, 0xf0, 0].into_iter().chain((0..TRACKS).flat_map(|n| [0x1b, 0xe2 + (n >> 8) as u8, n as u8, 0xf0, 0])).collect();
    let pmt = [&[0][..], &table(2, &pmt)].concat();
    let mut head = packet(0, true, 0, &[&[0][..], &table(0, &[0, 1, 0xe1, 1])].concat());
    for (n, part) in pmt.chunks(184).enumerate() {
        head.extend(packet(0x101, n == 0, n, part));
    }
    let (packets, taken) = most(|| {
        let mut demuxer = Auto::new(None, Default::default());
        demuxer.push(&head);
        // All of them start a picture that never ends.
        for turn in 0..8000usize {
            let start = [0, 0, 1, 0xe0, 0, 0, 0x80, 0, 0];
            let row: Vec<u8> = (0..TRACKS).flat_map(|n| packet(0x200 + n, turn == 0, turn, if turn == 0 { &start } else { &[0x55; 184] })).collect();
            demuxer.push(&row);
        }
        assert_eq!(demuxer.tracks().len(), usize::from(TRACKS));
        std::iter::from_fn(|| demuxer.next_packet()).count()
    });
    println!("{TRACKS} spår i TS, {:.0} MB in: {packets} paket, {:.0} MB", mb(8000 * 188 * usize::from(TRACKS)), mb(taken));
    assert!(taken < 160 * MB, "{:.0} MB", mb(taken));
}

#[test]
fn manga_langa_texter_kastar_de_aldsta() {
    let _alone = alone();
    let (left, taken) = most(|| {
        let mut line = Timeline::new();
        for n in 0..500 {
            let span = Span { text: "x".repeat(MB), ..Span::default() };
            let text = Text { lines: vec![Line { spans: vec![span], cell: None }], ..Text::default() };
            line.push(Event::Cue(Cue { start: n * 90_000, end: Some((n + 1) * 90_000), content: Content::Text(text) }));
        }
        // The latest is still there, and the first is gone.
        (line.visible(499 * 90_000).len(), line.visible(0).len())
    });
    println!("500 MB text: {:.0} MB", mb(taken));
    assert_eq!(left, (1, 0));
    assert!(taken < 80 * MB, "{:.0} MB", mb(taken));
}

#[test]
fn pahittade_takter_i_ljudet_avvisas() {
    let _alone = alone();
    let codec = Codec::Pcm { big_endian: false, float: false };
    let ((), taken) = most(|| {
        for (rate, fine) in [(1, false), (999, false), (8000, true), (768_000, true), (u32::MAX, false)] {
            let mut decoder = decoder::Decoder::new(codec, &AudioInfo { rate, channels: 2, bits: 16 }.to_bytes()).unwrap();
            decoder.push(&[1; 4000]);
            assert_eq!(decoder.next_frame(true).unwrap().is_ok(), fine, "{rate}");
        }
        let mut decoder = decoder::Decoder::new(codec, &AudioInfo { rate: 48_000, channels: 1, bits: 8 }.to_bytes()).unwrap();
        decoder.push(&vec![1; 40 * MB]);
        assert!(decoder.next_frame(true).is_none());
    });
    println!("påhittade takter: {:.0} MB", mb(taken));
    assert!(taken < 100 * MB, "{:.0} MB", mb(taken));
}

#[test]
fn en_liten_mpd_blir_inte_stor() {
    let _alone = alone();
    let url = Url::parse("http://a/b.mpd").unwrap();
    let whole = |inner: &str| format!("<MPD mediaPresentationDuration='PT90000S'><Period>{inner}</Period></MPD>");
    let set = |inner: &str| whole(&format!("<AdaptationSet mimeType='video/mp4'>{inner}</AdaptationSet>"));
    let long = "a".repeat(4 * MB);
    let forms = "<Representation id='v'/>".repeat(1900);
    let addresses = "<SegmentURL media='abcdefghijklmnopqrstuvwxyz'/>".repeat(100_000);
    let (_, taken) = most(|| {
        // A long template in many qualities.
        let text = set(&format!("<SegmentTemplate media='{long}$Number$' duration='1'/>{forms}"));
        assert!(mpd::parse(text.as_bytes(), &url).is_err());
        // A long name many times in the same template, and a long template in many segments.
        for template in ["$RepresentationID$".repeat(5000), format!("{}$Number$", "b".repeat(5000))] {
            let text = set(&format!("<SegmentTemplate media='{template}' duration='1'/><Representation id='{}'/>", "i".repeat(MB)));
            let mpd = mpd::parse(text.as_bytes(), &url).unwrap();
            let form = &mpd.periods[0].sets[0].forms[0];
            assert!(form.pieces.list(form, 0.0, Some(90_000.0), None).is_err());
        }
        // A list that applies to all qualities exists only once.
        let text = set(&format!("<SegmentList duration='1'>{addresses}</SegmentList>{forms}"));
        let mpd = mpd::parse(text.as_bytes(), &url).unwrap();
        assert_eq!(mpd.periods[0].sets[0].forms.len(), 1900);
        // There are no more qualities than that.
        assert!(mpd::parse(set(&"<Representation id='v'/>".repeat(100_000)).as_bytes(), &url).is_err());
    });
    println!("elaka MPD: {:.0} MB", mb(taken));
    assert!(taken < 200 * MB, "{:.0} MB", mb(taken));
}
