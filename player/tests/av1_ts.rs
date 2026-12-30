//! AV1 from transport streams: as FFmpeg writes it, and as AOMedia's
//! "Carriage of AV1 in MPEG-2 TS" describes it. FFmpeg is only used as the reference.
use dopeplayer::demux::{Codec, Demuxer, Packet, Track, ts::TsDemuxer, ts_file::TsFile};
use dopeplayer::video::Decoder;
use std::collections::HashMap;
use std::sync::OnceLock;

mod common;
use common::{Temp, ffmpeg, ffprobe, hash};

const VIDEO: u16 = 0x100;
/// PES numbers for private data, as AOMedia's text requires, and for video, as FFmpeg writes.
const PRIVATE: u8 = 0xbd;
const PICTURE: u8 = 0xe0;
/// The descriptors in the program table according to 2.1 and 2.2.
const REGISTRATION: [u8; 6] = [0x05, 4, b'A', b'V', b'0', b'1'];
const DESCRIPTOR: [u8; 6] = [0x80, 4, 0x81, 0x0d, 0x0c, 0xd3];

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

/// Thirty pictures from libaom in IVF, with a key frame every tenth.
fn film() -> &'static [u8] {
    static FILM: OnceLock<Vec<u8>> = OnceLock::new();
    FILM.get_or_init(|| {
        let source = ["-f", "lavfi", "-i", "testsrc2=size=128x96:rate=25", "-frames:v", "30"];
        let coder = ["-c:v", "libaom-av1", "-cpu-used", "8", "-g", "10", "-threads", "2", "-f", "ivf"];
        ffmpeg(&[&source[..], &coder].concat(), &[])
    })
}

/// The pictures in an IVF file: the time in the file's own time base, and the data.
fn ivf(data: &[u8]) -> Vec<(u64, &[u8])> {
    assert_eq!(&data[..4], b"DKIF");
    let mut at = usize::from(u16::from_le_bytes([data[6], data[7]]));
    let mut frames = Vec::new();
    while at + 12 <= data.len() {
        let size = u32::from_le_bytes(data[at..at + 4].try_into().unwrap()) as usize;
        let pts = u64::from_le_bytes(data[at + 4..at + 12].try_into().unwrap());
        frames.push((pts, &data[at + 12..at + 12 + size]));
        at += 12 + size;
    }
    frames
}

fn leb128(mut size: usize) -> Vec<u8> {
    let mut out = Vec::new();
    while size > 0x7f {
        out.push(size as u8 | 0x80);
        size >>= 7;
    }
    out.push(size as u8);
    out
}

/// An OBU: the type, with or without a size field, and perhaps a byte about layers.
fn obu(kind: u8, sized: bool, layer: Option<u8>, payload: &[u8]) -> Vec<u8> {
    let mut out = vec![kind << 3 | u8::from(layer.is_some()) << 2 | u8::from(sized) << 1];
    out.extend(layer);
    if sized {
        out.extend(leb128(payload.len()));
    }
    out.extend_from_slice(payload);
    out
}

/// Splits a sequence of OBUs with size fields. Nothing if something does not add up exactly.
fn split(mut data: &[u8]) -> Option<Vec<&[u8]>> {
    let mut all = Vec::new();
    while !data.is_empty() {
        if data[0] & 0x82 != 2 {
            return None;
        }
        let mut at = 1 + usize::from(data[0] >> 2 & 1);
        let mut size = 0;
        for shift in (0..56).step_by(7) {
            let byte = *data.get(at)?;
            at += 1;
            size |= usize::from(byte & 0x7f) << shift;
            if byte < 0x80 {
                break;
            }
        }
        let (one, rest) = data.split_at_checked(at.checked_add(size)?)?;
        all.push(one);
        data = rest;
    }
    Some(all)
}

/// The content of an OBU with a size field.
fn payload(one: &[u8]) -> &[u8] {
    let mut at = 1 + usize::from(one[0] >> 2 & 1);
    while one[at] >= 0x80 {
        at += 1;
    }
    &one[at + 1..]
}

/// Does the picture have a sequence header? A decoder can start there.
fn key(frame: &[u8]) -> bool {
    split(frame).unwrap().iter().any(|o| o[0] >> 3 == 1)
}

/// The same picture with the last OBU without a size field, as MP4 and Matroska allow.
fn unsized_last(frame: &[u8]) -> Vec<u8> {
    let obus = split(frame).unwrap();
    let (last, before) = obus.split_last().unwrap();
    [before.concat(), obu(last[0] >> 3, false, None, payload(last))].concat()
}

/// The film with the last OBU in each picture without a size field.
fn short_film() -> Vec<u8> {
    let mut short = film()[..32].to_vec();
    for (time, frame) in ivf(film()) {
        let frame = unsized_last(frame);
        short.extend([&(frame.len() as u32).to_le_bytes()[..], &time.to_le_bytes(), &frame].concat());
    }
    short
}

/// 3.2 in AOMedia's text: the start code, and a three after two zeros when the next byte is at most
/// three.
fn ts_obu(obu: &[u8]) -> Vec<u8> {
    let mut out = vec![0, 0, 1];
    let mut zeros = 0;
    for &byte in obu {
        if zeros >= 2 && byte <= 3 {
            out.push(3);
            zeros = 0;
        }
        out.push(byte);
        zeros = if byte == 0 { zeros + 1 } else { 0 };
    }
    out
}

fn random(seed: &mut u64, limit: usize) -> usize {
    *seed ^= *seed << 13;
    *seed ^= *seed >> 7;
    *seed ^= *seed << 17;
    (*seed % limit as u64) as usize
}

/// Writes a transport stream by hand, without code from the reader.
#[derive(Default)]
struct Ts {
    data: Vec<u8>,
    counters: HashMap<u16, u8>,
}

struct Pes<'a> {
    id: u8,
    pts: u64,
    dts: Option<u64>,
    /// Without a length the packet does not end until the next one starts.
    length: bool,
    /// random_access_indicator, which 3.4 requires at key frames.
    key: bool,
    payload: &'a [u8],
}

fn stamp(prefix: u8, t: u64) -> [u8; 5] {
    [prefix << 4 | (t >> 29) as u8 & 0x0e | 1, (t >> 22) as u8, (t >> 14) as u8 | 1, (t >> 7) as u8, (t << 1) as u8 | 1]
}

impl Ts {
    fn header(&mut self, pid: u16, start: bool, field: bool) {
        let counter = self.counters.entry(pid).or_default();
        self.data.extend([0x47, u8::from(start) << 6 | (pid >> 8) as u8, pid as u8, if field { 0x30 } else { 0x10 } | *counter]);
        *counter = (*counter + 1) & 15;
    }

    fn section(&mut self, pid: u16, id: u8, body: &[u8]) {
        let length = body.len() + 9;
        let mut section = vec![id, 0xb0 | (length >> 8) as u8, length as u8, 0, 1, 0xc1, 0, 0];
        section.extend_from_slice(body);
        let crc = section.iter().fold(!0u32, |crc, &byte| {
            (0..8).fold(crc ^ u32::from(byte) << 24, |c, _| if c >> 31 != 0 { c << 1 ^ 0x04c1_1db7 } else { c << 1 })
        });
        section.extend(crc.to_be_bytes());
        self.header(pid, true, false);
        self.data.push(0);
        self.data.extend(section);
        self.data.resize(self.data.len().next_multiple_of(188), 0xff);
    }

    /// A program with these streams: PID, type and descriptors.
    fn tables(&mut self, streams: &[(u16, u8, &[u8])]) {
        self.section(0, 0, &[0, 1, 0xf0, 0]);
        let mut body = vec![0xe0 | (VIDEO >> 8) as u8, VIDEO as u8, 0xf0, 0];
        for (pid, kind, about) in streams {
            body.extend([*kind, 0xe0 | (pid >> 8) as u8, *pid as u8, 0xf0 | (about.len() >> 8) as u8, about.len() as u8]);
            body.extend_from_slice(about);
        }
        self.section(0x1000, 2, &body);
    }

    fn pes(&mut self, pid: u16, p: Pes) {
        let mut pes = vec![0, 0, 1, p.id, 0, 0, 0x84];
        match p.dts {
            Some(dts) => pes.extend([&[0xc0, 10][..], &stamp(3, p.pts), &stamp(1, dts)].concat()),
            None => pes.extend([&[0x80, 5][..], &stamp(2, p.pts)].concat()),
        }
        pes.extend_from_slice(p.payload);
        if p.length && pes.len() - 6 <= 0xffff {
            (pes[4], pes[5]) = ((pes.len() - 6 >> 8) as u8, (pes.len() - 6) as u8);
        }
        let mut left = &pes[..];
        let mut start = true;
        while !left.is_empty() {
            // The first packet always has a field for the flag, and the fields fill up the rest.
            let room = if start { 182 } else { 184 };
            let take = left.len().min(room);
            let fill = room - take;
            self.header(pid, start, start || fill > 0);
            if start {
                self.data.extend([1 + fill as u8, u8::from(p.key) << 6]);
                self.data.resize(self.data.len() + fill, 0xff);
            } else if fill > 0 {
                self.data.push(fill as u8 - 1);
                self.data.extend((fill > 1).then_some(0));
                self.data.resize(self.data.len() + fill.saturating_sub(2), 0xff);
            }
            self.data.extend_from_slice(&left[..take]);
            (left, start) = (&left[take..], false);
        }
    }
}

/// A stream according to AOMedia's text: each picture in a PES of its own, with a start code before
/// each OBU. A picture that is not shown has the same time for display as for decoding (3.5).
fn by_the_text(units: &[(Vec<Vec<u8>>, bool)], length: bool) -> Vec<u8> {
    let mut ts = Ts::default();
    for (n, (unit, shown)) in units.iter().enumerate() {
        if n % 4 == 0 {
            ts.tables(&[(VIDEO, 6, &[REGISTRATION, DESCRIPTOR].concat()[..])]);
        }
        let payload: Vec<u8> = unit.iter().flat_map(|o| ts_obu(o)).collect();
        let key = unit.iter().any(|o| o[0] >> 3 == 1);
        let time = 90_000 + 3600 * n as u64;
        let pts = if *shown { time + 7200 } else { time };
        ts.pes(VIDEO, Pes { id: PRIVATE, pts, dts: Some(time), length, key, payload: &payload });
    }
    ts.data
}

/// The pictures separately, as AOMedia's text wants them: without temporal delimiter and
/// with every other size field removed. The last one in each picture from IVF is the one shown.
fn access_units(frames: &[(u64, &[u8])]) -> Vec<(Vec<Vec<u8>>, bool)> {
    let mut units = Vec::new();
    for (_, frame) in frames {
        let mut unit = Vec::new();
        for (n, one) in split(frame).unwrap()[1..].iter().enumerate() {
            // libaom writes the size fields as short as possible, and no layers.
            assert_eq!(obu(one[0] >> 3, true, None, payload(one)), *one);
            unit.push(obu(one[0] >> 3, n % 2 == 0, None, payload(one)));
            // libaom writes each picture as a single OBU, and shows an old one with just a header.
            if matches!(one[0] >> 3, 3 | 6) {
                units.push((std::mem::take(&mut unit), false));
            }
        }
        assert!(unit.is_empty());
        units.last_mut().unwrap().1 = true;
    }
    units
}

/// (a) The same OBUs per picture as in IVF, with FFmpeg's times and key frames.
#[test]
fn ffmpeg_ger_samma_obu_som_ivf() {
    let frames = ivf(film());
    assert_eq!(frames.len(), 30);
    let file = Temp::with("av1.ivf", film());
    let keys: Vec<bool> = ffprobe(&["-show_entries", "packet=flags"], &file.0).iter().map(|r| r["flags"].contains('K')).collect();
    assert!((2..frames.len()).contains(&keys.iter().filter(|k| **k).count()));
    assert!(keys.iter().copied().eq(frames.iter().map(|f| key(f.1))));
    let ts = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-f", "mpegts"], film());
    let (tracks, packets) = read(&ts, 1316);
    assert_eq!(tracks.len(), 1);
    assert_eq!((tracks[0].codec, &tracks[0].private[..]), (Codec::Av1, &[][..]));
    assert_eq!(packets.len(), frames.len());
    // FFmpeg reads the same stream as unknown data, but with the times and the content of each PES.
    let file = Temp::with("av1.ts", &ts);
    let theirs = ffprobe(&["-show_entries", "packet=pts,data_hash"], &file.0);
    assert_eq!(theirs.len(), frames.len());
    for (n, (packet, (time, frame))) in packets.iter().zip(&frames).enumerate() {
        assert!(packet.data == *frame, "bild {n}");
        assert!(split(&packet.data).is_some_and(|o| o[0] == [0x12, 0]), "bild {n}");
        assert_eq!(hash(&packet.data), theirs[n]["data_hash"], "bild {n}");
        assert_eq!(packet.pts, theirs[n]["pts"].parse().ok(), "bild {n}");
        assert_eq!(packet.pts.unwrap() - packets[0].pts.unwrap(), time * 3600, "bild {n}");
        assert_eq!((packet.keyframe, packet.discontinuity, packet.track), (keys[n], false, tracks[0].id), "bild {n}");
    }
    for chunk in [1, 7, 188, 4000, ts.len()] {
        assert!(read(&ts, chunk) == (tracks.clone(), packets.clone()), "{chunk}");
    }
    // Blu-ray has four bytes between the packets.
    let m2ts = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-mpegts_m2ts_mode", "1", "-f", "mpegts"], film());
    let (tracks, packets) = read(&m2ts, 1000);
    assert_eq!(tracks[0].codec, Codec::Av1);
    assert!(packets.iter().map(|p| (&p.data[..], p.keyframe)).eq(frames.iter().zip(&keys).map(|(f, k)| (f.1, *k))));
}

/// From Matroska FFmpeg writes the same thing without temporal delimiter.
#[test]
fn ffmpeg_utan_temporal_delimiter() {
    let frames = ivf(film());
    let mkv = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-f", "matroska"], film());
    let ts = ffmpeg(&["-f", "matroska", "-i", "pipe:0", "-c", "copy", "-f", "mpegts"], &mkv);
    let (tracks, packets) = read(&ts, 1000);
    assert_eq!(tracks[0].codec, Codec::Av1);
    assert_eq!(packets.len(), frames.len());
    for (n, (packet, (_, frame))) in packets.iter().zip(&frames).enumerate() {
        assert!(frame.starts_with(&[0x12, 0]) && packet.data == frame[2..], "bild {n}");
        assert_eq!(packet.keyframe, key(frame), "bild {n}");
        assert_eq!(packet.pts.unwrap() - packets[0].pts.unwrap(), 3600 * n as u64, "bild {n}");
    }
}

/// MP4 and Matroska let the last OBU in each picture lack a size field, and
/// FFmpeg passes it on as it is. It comes out with a size field.
#[test]
fn ffmpeg_med_sista_obu_utan_storleksfalt() {
    let frames = ivf(film());
    let short = short_film();
    let mkv = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-f", "matroska"], &short);
    // With temporal delimiter straight from IVF, and without from Matroska.
    let streams = [
        (2, ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-f", "mpegts"], &short)),
        (0, ffmpeg(&["-f", "matroska", "-i", "pipe:0", "-c", "copy", "-f", "mpegts"], &mkv)),
    ];
    for (delimiter, ts) in streams {
        let file = Temp::with("av1-kort.ts", &ts);
        let theirs = ffprobe(&["-show_entries", "packet=data_hash"], &file.0);
        let (tracks, packets) = read(&ts, 1000);
        assert_eq!((tracks[0].codec, packets.len(), theirs.len()), (Codec::Av1, frames.len(), frames.len()));
        for (n, (packet, (_, frame))) in packets.iter().zip(&frames).enumerate() {
            // What FFmpeg carries lacks the field, and sometimes the only OBU in the packet is without it.
            assert_eq!(hash(&unsized_last(frame)[2 - delimiter..]), theirs[n]["data_hash"], "bild {n}");
            assert!(packet.data == frame[2 - delimiter..], "bild {n}");
            assert_eq!(packet.keyframe, key(frame), "bild {n}");
        }
    }
    // Three packets in a row with a lone OBU without a size field say too little and come out
    // as they are. Then the film starts, and its first packet starts with a sequence header.
    let after: Vec<Vec<u8>> = frames.iter().map(|f| unsized_last(f.1)[2..].to_vec()).collect();
    let carried = [vec![obu(6, false, None, &[1, 5]); 3], after].concat();
    let mut ts = Ts::default();
    ts.tables(&[(VIDEO, 6, &[][..])]);
    for (n, payload) in carried.iter().enumerate() {
        ts.pes(VIDEO, Pes { id: PICTURE, pts: 3600 * n as u64, dts: None, length: false, key: false, payload });
    }
    let (tracks, packets) = read(&ts.data, 188);
    assert_eq!((tracks[0].codec, packets.len()), (Codec::Av1, carried.len()));
    for (n, packet) in packets.iter().enumerate() {
        assert!(packet.data == if n < 3 { &carried[n][..] } else { &frames[n - 3].1[2..] }, "bild {n}");
        assert_eq!((packet.pts, packet.keyframe), (Some(3600 * n as u64), n >= 3 && key(frames[n - 3].1)), "bild {n}");
    }
}

/// The track becomes AV1 only when several packets in a row have matched, but no packet is
/// lost on the way, and the table that comes again changes nothing.
#[test]
fn gissningen_haller_och_tappar_inget() {
    let frames = ivf(film());
    let ts = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-f", "mpegts"], film());
    let mut demuxer = TsDemuxer::new();
    let (mut codecs, mut count) = (Vec::new(), 0);
    for part in ts.chunks(188) {
        demuxer.push(part);
        let codec = demuxer.tracks().first().map(|t| t.codec);
        if codecs.last() != Some(&codec) {
            codecs.push(codec);
        }
        while let Some(packet) = demuxer.next_packet() {
            // The packets do not come until the track is known.
            assert_eq!(codec, Some(Codec::Av1));
            assert!(packet.data == frames[count].1);
            count += 1;
        }
    }
    assert_eq!(codecs, [None, Some(Codec::Unknown(6)), Some(Codec::Av1)]);
    assert_eq!(count, frames.len() - 1);
    // A single picture is enough when the stream ends there.
    let one = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-frames:v", "1", "-f", "mpegts"], film());
    let (tracks, packets) = read(&one, 188);
    assert_eq!((tracks[0].codec, packets.len(), packets[0].keyframe), (Codec::Av1, 1, true));
    assert!(packets[0].data == frames[0].1);
    // After an interruption the track is still AV1, and the packet says that something is missing.
    let (start, rest) = ts.split_at(ts.len() / 2 / 188 * 188);
    let mut demuxer = TsDemuxer::new();
    demuxer.push(start);
    demuxer.discontinuity();
    while demuxer.next_packet().is_some() {}
    demuxer.push(&rest[188 * 3..]);
    demuxer.finish();
    assert_eq!(demuxer.tracks()[0].codec, Codec::Av1);
    let after: Vec<Packet> = std::iter::from_fn(|| demuxer.next_packet()).collect();
    assert!(after[0].discontinuity && after[1..].iter().all(|p| !p.discontinuity));
    assert!(after.iter().rev().map(|p| &p.data).eq(frames.iter().rev().take(after.len()).map(|f| &f.1)));
}

/// (b) A stream built by hand from AOMedia's text.
#[test]
fn byggd_efter_aomedias_text() {
    let mut seed = 0x0a51u64;
    // Mostly zeros and low numbers, so that the emulation prevention is really needed.
    let mut tricky = |length: usize| -> Vec<u8> { (0..length).map(|_| [0, 0, 0, 1, 2, 3, 4, 0xff][random(&mut seed, 8)]).collect() };
    let fixed: Vec<Vec<u8>> = vec![
        vec![0, 0, 1, 0, 0, 3, 0, 0, 0, 0, 0, 2, 0, 0, 4, 0, 0],
        vec![0, 0, 3],
        vec![0, 0, 3, 3, 0, 0, 1, 1],
        vec![0; 9],
        vec![],
    ];
    // (what is carried, what must come out)
    let mut units: Vec<(Vec<Vec<u8>>, Vec<Vec<u8>>)> = Vec::new();
    for n in 0..40 {
        let payload = fixed.get(n).cloned().unwrap_or_else(|| tricky([1, 5, 130, 3000, 20_000][n % 5]));
        let layer = (n % 3 == 0).then_some(0x28);
        let sized = n % 2 == 0;
        let mut carried = vec![obu(6, sized, layer, &payload)];
        let mut wanted = vec![obu(6, true, layer, &payload)];
        if n % 10 == 0 {
            // A key frame: temporal delimiter, sequence header and metadata before the picture.
            let head = [obu(2, true, None, &[]), obu(1, n % 20 == 0, None, &tricky(12)), obu(5, true, None, &tricky(40))];
            carried.splice(0..0, head.iter().cloned());
            wanted.splice(0..0, [head[0].clone(), obu(1, true, None, &head[1][1 + usize::from(n % 20 == 0)..]), head[2].clone()]);
        }
        if n % 7 == 3 {
            // A picture as header and tiles separately, and padding last.
            carried = vec![obu(3, false, None, &tricky(9)), obu(4, true, None, &payload), obu(15, false, None, &[0, 0])];
            wanted = vec![obu(3, true, None, &carried[0][1..]), carried[1].clone(), obu(15, true, None, &[0, 0])];
        }
        units.push((carried, wanted));
    }
    let carried: Vec<(Vec<Vec<u8>>, bool)> = units.iter().map(|u| (u.0.clone(), true)).collect();
    for length in [false, true] {
        let ts = by_the_text(&carried, length);
        let (tracks, packets) = read(&ts, 1000);
        assert_eq!(tracks.len(), 1);
        assert_eq!((tracks[0].codec, &tracks[0].private[..]), (Codec::Av1, &[0x81, 0x0d, 0x0c, 0x13][..]));
        assert_eq!(packets.len(), units.len());
        for (n, (packet, (_, wanted))) in packets.iter().zip(&units).enumerate() {
            assert!(packet.data == wanted.concat(), "bild {n}");
            assert!(split(&packet.data).is_some_and(|o| o.len() == wanted.len()), "bild {n}");
            assert_eq!((packet.pts, packet.keyframe), (Some(97_200 + 3600 * n as u64), n % 10 == 0 && n % 7 != 3), "bild {n}");
        }
        for chunk in [1, 188, 5000] {
            assert!(read(&ts, chunk).1 == packets, "{chunk}");
        }
    }
}

/// The same pictures as in IVF when they are carried according to AOMedia's text: one picture in each
/// PES, without temporal delimiter and with every other size field removed.
#[test]
fn aomedias_form_med_riktiga_bilder() {
    let frames = ivf(film());
    let units = access_units(&frames);
    assert!(units.len() > frames.len(), "filmen ska ha bilder som inte visas");
    let (tracks, packets) = read(&by_the_text(&units, false), 1000);
    assert_eq!(tracks[0].codec, Codec::Av1);
    assert_eq!(packets.len(), units.len());
    let ours: Vec<u8> = packets.iter().flat_map(|p| p.data.clone()).collect();
    let theirs: Vec<u8> = frames.iter().flat_map(|f| f.1[2..].to_vec()).collect();
    assert!(ours == theirs);
    assert_eq!(packets.iter().filter(|p| p.keyframe).count(), frames.iter().filter(|f| key(f.1)).count());
}

/// All the way to pictures, through the decoder: the same pictures as FFmpeg gives from IVF,
/// and the time from the packet that the picture is shown with.
#[test]
fn hela_vagen_till_bilder() {
    let frames = ivf(film());
    let truth = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-f", "rawvideo", "-pix_fmt", "yuv420p"], film());
    assert_eq!(truth.len(), frames.len() * 128 * 96 * 3 / 2);
    let decode = |ts: &[u8]| {
        let (tracks, packets) = read(ts, 1000);
        let mut decoder = Decoder::new(tracks[0].codec, &tracks[0].private).unwrap();
        let (mut pictures, mut times) = (Vec::new(), Vec::new());
        for packet in packets.iter().map(Some).chain([None]) {
            match packet {
                Some(packet) => decoder.push(packet),
                None => decoder.finish(),
            }
            while let Some(picture) = decoder.next_picture(packet.is_none()) {
                assert!(!picture.damaged);
                picture.write(&mut pictures).unwrap();
                times.push(picture.pts);
            }
        }
        (packets, pictures, times)
    };
    // As FFmpeg writes it, and from Matroska with the last OBU without a size field.
    let short = short_film();
    let mkv = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-f", "matroska"], &short);
    let streams = [
        ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-f", "mpegts"], film()),
        ffmpeg(&["-f", "matroska", "-i", "pipe:0", "-c", "copy", "-f", "mpegts"], &mkv),
    ];
    for ts in streams {
        let (packets, pictures, times) = decode(&ts);
        assert!(pictures == truth);
        assert!(times.iter().eq(packets.iter().map(|p| &p.pts)));
    }
    // According to AOMedia's text, where pictures that are not shown are in PES of their own with a time
    // without meaning.
    let units = access_units(&frames);
    let (packets, pictures, times) = decode(&by_the_text(&units, true));
    assert!(pictures == truth);
    assert!(times.iter().eq(packets.iter().zip(&units).filter(|(_, u)| u.1).map(|(p, _)| &p.pts)));
}

/// Deviations that a reader must handle anyway: an emulation prevention byte last, zeros before
/// the start code, several OBUs after the same start code, and the OBUs as they are although
/// the table says AV1.
#[test]
fn aomedias_form_med_avvikelser() {
    let one = |payload: &[u8]| -> Packet {
        let mut ts = Ts::default();
        ts.tables(&[(VIDEO, 6, &REGISTRATION[..])]);
        ts.pes(VIDEO, Pes { id: PRIVATE, pts: 1000, dts: None, length: true, key: false, payload });
        let (tracks, mut packets) = read(&ts.data, 188);
        assert_eq!((tracks[0].codec, &tracks[0].private[..], packets.len()), (Codec::Av1, &[][..], 1));
        packets.remove(0)
    };
    let frame = obu(6, true, None, &[9, 0, 0]);
    let header = obu(1, true, None, &[1, 2, 3]);
    // A three after the zeros last in the packet does not belong to the picture.
    assert_eq!(one(&[&ts_obu(&frame)[..], &[3]].concat()).data, frame);
    // Without it the zeros do belong to the picture, also when the next start code follows directly.
    assert_eq!(one(&[ts_obu(&frame), ts_obu(&header)].concat()).data, [&frame[..], &header].concat());
    // Four bytes of start code, as in H.264: the zero before is padding.
    assert_eq!(one(&[&[0][..], &ts_obu(&header), &[0], &ts_obu(&frame)].concat()).data, [&header[..], &frame].concat());
    // Without a size field the zero cannot be told from the picture, and it does no harm.
    assert_eq!(one(&[&ts_obu(&obu(6, false, None, &[9, 1]))[..], &[0], &ts_obu(&header)].concat()).data, [&obu(6, true, None, &[9, 1, 0])[..], &header].concat());
    // Several OBUs after the same start code.
    let packet = one(&ts_obu(&[&header[..], &frame, &obu(4, false, None, &[7; 200])].concat()));
    assert_eq!(packet.data, [&header[..], &frame, &obu(4, true, None, &[7; 200])].concat());
    assert!(packet.keyframe);
    // As FFmpeg and GStreamer write: the OBUs as they are, and then zeros and ones inside are just data.
    let raw = [&obu(2, true, None, &[])[..], &obu(1, true, None, &[0, 0, 1, 0, 0, 3, 0]), &obu(6, true, None, &[0, 0, 0, 1])].concat();
    assert_eq!((one(&raw).data, one(&raw).keyframe), (raw.clone(), true));
    assert!(!one(&frame).keyframe);
    // The descriptor only fills in when it is as it should be.
    let cases: [(&[u8], &[u8]); 4] = [(&[0x80, 4, 0x81, 1, 2, 0xff], &[0x81, 1, 2, 0x1f]), (&[0x80, 4, 0x01, 1, 2, 3], &[]), (&[0x80, 3, 0x81, 1, 2], &[]), (&[0x80, 4, 0x82, 1, 2, 3], &[])];
    for (about, private) in cases {
        let mut ts = Ts::default();
        ts.tables(&[(VIDEO, 6, &[&REGISTRATION[..], about].concat()[..]), (0x101, 6, about), (0x102, 0x1b, &REGISTRATION[..])]);
        let (tracks, _) = read(&ts.data, 188);
        assert_eq!((tracks[0].codec, &tracks[0].private[..]), (Codec::Av1, private));
        // Without the name AV01, 0x80 means something else, and the name only applies to private data.
        assert_eq!((tracks[1].codec, &tracks[1].private[..], tracks[2].codec), (Codec::Unknown(6), &[][..], Codec::H264));
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Then {
    /// No packet looks like AV1: everything comes out exactly as before, in the same order.
    Untouched,
    /// Some packets wait a while, but the track does not become AV1.
    Waited,
    Av1,
}

/// Private data that is not AV1 from FFmpeg comes out exactly as before.
#[test]
fn annan_privat_data_ar_inte_av1() {
    let frames = ivf(film());
    let good: Vec<&[u8]> = frames.iter().map(|f| f.1).collect();
    let junk: &[u8] = &[0x0b, 0x77, 1, 2, 3];
    let nine = |payload: &'static [u8]| vec![payload; 9];
    // (PES number, descriptors, the content, what is expected)
    let cases: Vec<(&str, u8, &[u8], Vec<&[u8]>, Then)> = vec![
        ("som FFmpeg", PICTURE, &[][..], good.clone(), Then::Av1),
        ("skräp först", PICTURE, &[][..], [&[junk; 5][..], &good[5..]].concat(), Then::Av1),
        ("bara två i rad som stämmer", PICTURE, &[][..], vec![good[0], good[1], junk, good[3], good[4], junk, good[6], junk], Then::Waited),
        ("inte numrerad som bild", PRIVATE, &[][..], good.clone(), Then::Untouched),
        ("med en beskrivning", PICTURE, &[0x52, 1, 7][..], good.clone(), Then::Untouched),
        ("text-tv enligt tabellen", PICTURE, &[0x56, 5, b's', b'w', b'e', 0x09, 0][..], good.clone(), Then::Untouched),
        ("avklippta", PICTURE, &[][..], good.iter().map(|g| &g[..g.len() - 1]).collect(), Then::Untouched),
        ("en byte för mycket", PICTURE, &[][..], nine(&[0x12, 0, 0x32, 1, 5, 0]), Then::Untouched),
        ("utan bild", PICTURE, &[][..], nine(&[0x12, 0, 0x0a, 1, 5]), Then::Untouched),
        ("temporal delimiter mitt i", PICTURE, &[][..], nine(&[0x32, 1, 5, 0x12, 0]), Then::Untouched),
        ("ensamma utan storleksfält", PICTURE, &[][..], nine(&[0x30, 1, 5]), Then::Waited),
        ("storleksfält som saknas mitt i", PICTURE, &[][..], nine(&[0x12, 0, 0x08, 1, 0x32, 1, 5]), Then::Untouched),
        ("reserverad sort", PICTURE, &[][..], nine(&[0x12, 0, 0x32, 1, 5, 0x4a, 0]), Then::Untouched),
        ("reserved bit", PICTURE, &[][..], nine(&[0x12, 0, 0x33, 1, 5]), Then::Untouched),
        ("förbjuden bit", PICTURE, &[][..], nine(&[0x12, 0, 0xb2, 1, 5]), Then::Untouched),
    ];
    for (name, id, about, payloads, then) in cases {
        for length in [false, true] {
            let mut ts = Ts::default();
            for (n, payload) in payloads.iter().enumerate() {
                if n % 2 == 0 {
                    ts.tables(&[(VIDEO, 6, about), (0x101, 3, &[][..])]);
                }
                ts.pes(VIDEO, Pes { id, pts: 3600 * n as u64, dts: None, length, key: false, payload });
                ts.pes(0x101, Pes { id: 0xc0, pts: 3600 * n as u64, dts: None, length: true, key: false, payload: &[n as u8; 30] });
            }
            let (tracks, packets) = read(&ts.data, 188);
            let ours: Vec<&Packet> = packets.iter().filter(|p| p.track == u32::from(VIDEO)).collect();
            let wanted = if about.first() == Some(&0x56) { Codec::Teletext } else { Codec::Unknown(6) };
            assert_eq!(tracks[0].codec, if then == Then::Av1 { Codec::Av1 } else { wanted }, "{name}");
            // The same packets in the same order, whatever the track became.
            assert!(ours.iter().map(|p| &p.data[..]).eq(payloads.iter().copied()), "{name}");
            assert!(ours.iter().enumerate().all(|(n, p)| p.pts == Some(3600 * n as u64)), "{name}");
            assert_eq!(ours.iter().any(|p| p.keyframe), then == Then::Av1, "{name}");
            let sound: Vec<u8> = packets.iter().filter(|p| p.track == 0x101).map(|p| p.data[0]).collect();
            assert!(sound.iter().copied().eq(0..payloads.len() as u8), "{name}");
            // Without a length a PES does not end until the next one starts, so then the audio comes before.
            let order: Vec<u32> = packets.iter().map(|p| p.track).collect();
            let turns = order.chunks(2).all(|pair| pair == if length { [u32::from(VIDEO), 0x101] } else { [0x101, u32::from(VIDEO)] });
            assert_eq!(turns, then == Then::Untouched, "{name}: {order:?}");
        }
    }
}

/// Through the reader for files: the same packets, a length, and seeking that does not lose the track.
#[test]
fn i_en_fil_med_ljud() {
    let source = ["-f", "lavfi", "-i", "testsrc2=size=128x96:rate=25:duration=5", "-f", "lavfi", "-i", "sine=440:duration=5"];
    let coder = ["-c:v", "libaom-av1", "-cpu-used", "8", "-g", "25", "-threads", "2", "-c:a", "mp2", "-f", "mpegts"];
    let ts = ffmpeg(&[&source[..], &coder].concat(), &[]);
    let (tracks, straight) = read(&ts, 4000);
    assert_eq!(tracks.iter().map(|t| t.codec).collect::<Vec<_>>(), [Codec::Av1, Codec::MpegAudio]);
    let mut file = TsFile::new(ts.len() as u64);
    let mut at = 0;
    let mut rest = |file: &mut TsFile| -> Vec<Packet> {
        let mut out = Vec::new();
        for _ in 0..10_000 {
            if let Some(to) = file.jump() {
                at = to as usize;
            }
            let part = &ts[at..(at + 4000).min(ts.len())];
            at += part.len();
            if !part.is_empty() {
                file.push(part);
            } else {
                file.finish();
                // The end can be an answer on the way to the right place.
                let Some(to) = file.jump() else {
                    out.extend(std::iter::from_fn(|| file.next_packet()));
                    return out;
                };
                at = to as usize;
            }
            out.extend(std::iter::from_fn(|| file.next_packet()));
        }
        panic!("läser om och om igen");
    };
    let whole = rest(&mut file);
    assert_eq!(file.tracks(), tracks);
    assert!(whole.iter().map(|p| (p.track, &p.data, p.keyframe)).eq(straight.iter().map(|p| (p.track, &p.data, p.keyframe))));
    assert!(whole.iter().filter(|p| p.track == tracks[0].id && p.keyframe).count() >= 2);
    assert!(file.duration().is_some_and(|d| d.abs_diff(5 * 90_000) < 27_000), "{:?}", file.duration());
    for goal in [4, 1, 3] {
        file.seek(goal * 90_000, None);
        let found = rest(&mut file);
        assert_eq!(file.tracks(), tracks);
        let video: Vec<&Packet> = found.iter().filter(|p| p.track == tracks[0].id).collect();
        assert!(!video.is_empty() && video[0].pts.unwrap() <= goal * 90_000);
        let all: Vec<&Packet> = whole.iter().filter(|p| p.track == tracks[0].id).collect();
        assert!(video.iter().map(|p| (&p.data, p.pts)).eq(all[all.len() - video.len()..].iter().map(|p| (&p.data, p.pts))));
    }
}

/// (d) Junk and cut off streams: no panic, nothing that grows, and what
/// comes out of an AV1 track is always whole OBUs with size fields.
#[test]
fn skrap_ger_ingen_panik() {
    let whole = |data: &[u8], chunk: usize| {
        let mut demuxer = TsDemuxer::new();
        let mut packets = Vec::new();
        for part in data.chunks(chunk).chain([&[][..]]) {
            // What came out before the content had shown that the track is AV1 is as it was.
            let known: Vec<u32> = demuxer.tracks().iter().filter(|t| t.codec == Codec::Av1).map(|t| t.id).collect();
            if part.is_empty() { demuxer.finish() } else { demuxer.push(part) }
            while let Some(packet) = demuxer.next_packet() {
                assert!(!known.contains(&packet.track) || split(&packet.data).is_some());
                packets.push(packet);
            }
        }
        let size: usize = packets.iter().map(|p| p.data.len()).sum();
        assert!(size <= data.len() + 4 * packets.len());
        packets
    };
    // What can go wrong in a PES according to AOMedia's text.
    let frame = obu(6, true, None, &[1, 2, 3, 4, 5, 6, 7, 8]);
    let broken: Vec<Vec<u8>> = vec![
        vec![],
        vec![0, 0, 1],
        vec![0, 0, 1, 0, 0, 1, 0, 0, 1],
        vec![0, 0, 0, 0, 0, 0, 0, 1],
        vec![0, 0, 1, 0, 0, 3],
        vec![0, 0, 1, 0, 0, 3, 0, 0, 3],
        // Size fields that point outside, never end or are unreasonable.
        vec![0, 0, 1, 0x32, 0x7f, 1, 2],
        vec![0, 0, 1, 0x32, 0xff, 0xff, 0xff],
        vec![0, 0, 1, 0x32, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff],
        vec![0, 0, 1, 0x32, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x7f, 1],
        // Forbidden bit, and a missing byte about layers.
        vec![0, 0, 1, 0xb2, 1, 5],
        vec![0, 0, 1, 0x36],
        vec![0, 0, 1, 0x34],
        // A start code in the middle of an OBU: what is broken is dropped, the rest is included.
        [&ts_obu(&frame)[..5], &ts_obu(&frame)].concat(),
        [&ts_obu(&frame)[..], &[0, 0, 1, 0xff, 0, 0, 1], &frame].concat(),
        vec![0x47; 400],
    ];
    for payload in &broken {
        for length in [false, true] {
            let mut ts = Ts::default();
            ts.tables(&[(VIDEO, 6, &REGISTRATION[..])]);
            for n in 0..3 {
                ts.pes(VIDEO, Pes { id: PRIVATE, pts: n, dts: Some(n), length, key: true, payload });
            }
            // The last one never gets an end.
            ts.data.truncate(ts.data.len() - 188);
            let packets = whole(&ts.data, 188);
            assert!(packets.len() <= 3);
        }
    }
    // The last example: the pictures before and after the broken piece are included.
    let mut ts = Ts::default();
    ts.tables(&[(VIDEO, 6, &REGISTRATION[..])]);
    ts.pes(VIDEO, Pes { id: PRIVATE, pts: 0, dts: None, length: true, key: false, payload: &broken[broken.len() - 2] });
    assert_eq!(whole(&ts.data, 188)[0].data, [&frame[..], &frame].concat());
    // A PES without an end never gets larger than the reader allows.
    let mut ts = Ts::default();
    ts.tables(&[(VIDEO, 6, &REGISTRATION[..])]);
    ts.pes(VIDEO, Pes { id: PRIVATE, pts: 0, dts: None, length: false, key: false, payload: &[&[0, 0, 1, 0x30][..], &vec![0; 9 << 20]].concat() });
    ts.pes(VIDEO, Pes { id: PRIVATE, pts: 1, dts: None, length: true, key: false, payload: &ts_obu(&frame) });
    let packets = whole(&ts.data, 1 << 16);
    assert!(packets.len() == 1 && packets[0].data == frame && packets[0].discontinuity);
    // Random errors in real streams, in both forms.
    let frames = ivf(film());
    let units = access_units(&frames);
    let streams = [ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-f", "mpegts"], film()), by_the_text(&units, false), by_the_text(&units, true)];
    let mut seed = 0x5eedu64;
    for round in 0..300 {
        let mut data = streams[round % 3].clone();
        data.truncate(data.len() - random(&mut seed, data.len() / 2));
        for _ in 0..[1, 30, 2000][round / 3 % 3] {
            let at = random(&mut seed, data.len());
            data[at] = [0, 0, 1, 3, 0xff, random(&mut seed, 256) as u8][random(&mut seed, 6)];
        }
        let from = random(&mut seed, data.len());
        let to = (from + random(&mut seed, 3000)).min(data.len());
        data.drain(from..to);
        whole(&data, [188, 1000, 7][round % 3]);
    }
}
