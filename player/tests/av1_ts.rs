//! AV1 ur transportströmmar: så som FFmpeg skriver det, och så som AOMedias
//! "Carriage of AV1 in MPEG-2 TS" beskriver det. FFmpeg används bara som facit.
use dopeplayer::demux::{Codec, Demuxer, Packet, Track, ts::TsDemuxer, ts_file::TsFile};
use dopeplayer::video::Decoder;
use std::collections::HashMap;
use std::sync::OnceLock;

mod common;
use common::{Temp, ffmpeg, ffprobe, hash};

const VIDEO: u16 = 0x100;
/// PES-nummer för privat data, som AOMedias text kräver, och för bild, som FFmpeg skriver.
const PRIVATE: u8 = 0xbd;
const PICTURE: u8 = 0xe0;
/// Beskrivningarna i programmets tabell enligt 2.1 och 2.2.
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

/// Trettio bilder från libaom i IVF, med en nyckelbild var tionde.
fn film() -> &'static [u8] {
    static FILM: OnceLock<Vec<u8>> = OnceLock::new();
    FILM.get_or_init(|| {
        let source = ["-f", "lavfi", "-i", "testsrc2=size=128x96:rate=25", "-frames:v", "30"];
        let coder = ["-c:v", "libaom-av1", "-cpu-used", "8", "-g", "10", "-threads", "2", "-f", "ivf"];
        ffmpeg(&[&source[..], &coder].concat(), &[])
    })
}

/// Bilderna i en IVF-fil: tiden i filens egen takt, och datat.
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

/// En OBU: sorten, med eller utan storleksfält, och kanske en byte om lager.
fn obu(kind: u8, sized: bool, layer: Option<u8>, payload: &[u8]) -> Vec<u8> {
    let mut out = vec![kind << 3 | u8::from(layer.is_some()) << 2 | u8::from(sized) << 1];
    out.extend(layer);
    if sized {
        out.extend(leb128(payload.len()));
    }
    out.extend_from_slice(payload);
    out
}

/// Delar en följd av OBU:er med storleksfält. Inget om något inte går jämnt ut.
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

/// Innehållet i en OBU med storleksfält.
fn payload(one: &[u8]) -> &[u8] {
    let mut at = 1 + usize::from(one[0] >> 2 & 1);
    while one[at] >= 0x80 {
        at += 1;
    }
    &one[at + 1..]
}

/// Har bilden ett sekvenshuvud? Där kan en avkodare börja.
fn key(frame: &[u8]) -> bool {
    split(frame).unwrap().iter().any(|o| o[0] >> 3 == 1)
}

/// Samma bild med den sista OBU:n utan storleksfält, som MP4 och Matroska tillåter.
fn unsized_last(frame: &[u8]) -> Vec<u8> {
    let obus = split(frame).unwrap();
    let (last, before) = obus.split_last().unwrap();
    [before.concat(), obu(last[0] >> 3, false, None, payload(last))].concat()
}

/// Filmen med den sista OBU:n i varje bild utan storleksfält.
fn short_film() -> Vec<u8> {
    let mut short = film()[..32].to_vec();
    for (time, frame) in ivf(film()) {
        let frame = unsized_last(frame);
        short.extend([&(frame.len() as u32).to_le_bytes()[..], &time.to_le_bytes(), &frame].concat());
    }
    short
}

/// 3.2 i AOMedias text: startkoden, och en trea efter två nollor när nästa byte är högst tre.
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

/// Skriver en transportström för hand, utan kod från läsaren.
#[derive(Default)]
struct Ts {
    data: Vec<u8>,
    counters: HashMap<u16, u8>,
}

struct Pes<'a> {
    id: u8,
    pts: u64,
    dts: Option<u64>,
    /// Utan längd är paketet slut först när nästa börjar.
    length: bool,
    /// random_access_indicator, som 3.4 kräver vid nyckelbilder.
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

    /// Ett program med de här strömmarna: PID, typ och beskrivningar.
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
            // Det första paketet har alltid ett fält för flaggan, och fälten fyller ut.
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

/// En ström enligt AOMedias text: varje bild i en egen PES, med startkod före
/// varje OBU. En bild som inte visas har samma tid för visning som för avkodning (3.5).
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

/// Bilderna var för sig, som AOMedias text vill ha dem: utan temporal delimiter och
/// med vartannat storleksfält borttaget. Den sista i varje bild ur IVF är den som visas.
fn access_units(frames: &[(u64, &[u8])]) -> Vec<(Vec<Vec<u8>>, bool)> {
    let mut units = Vec::new();
    for (_, frame) in frames {
        let mut unit = Vec::new();
        for (n, one) in split(frame).unwrap()[1..].iter().enumerate() {
            // libaom skriver storleksfälten så korta som det går, och inga lager.
            assert_eq!(obu(one[0] >> 3, true, None, payload(one)), *one);
            unit.push(obu(one[0] >> 3, n % 2 == 0, None, payload(one)));
            // libaom skriver varje bild som en enda OBU, och visar en gammal med bara ett huvud.
            if matches!(one[0] >> 3, 3 | 6) {
                units.push((std::mem::take(&mut unit), false));
            }
        }
        assert!(unit.is_empty());
        units.last_mut().unwrap().1 = true;
    }
    units
}

/// (a) Samma OBU:er per bild som i IVF, med FFmpegs tider och nyckelbilder.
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
    // FFmpeg läser samma ström som okänd data, men med tiderna och innehållet i varje PES.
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
    // Blu-ray har fyra byte mellan paketen.
    let m2ts = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-mpegts_m2ts_mode", "1", "-f", "mpegts"], film());
    let (tracks, packets) = read(&m2ts, 1000);
    assert_eq!(tracks[0].codec, Codec::Av1);
    assert!(packets.iter().map(|p| (&p.data[..], p.keyframe)).eq(frames.iter().zip(&keys).map(|(f, k)| (f.1, *k))));
}

/// Ur Matroska skriver FFmpeg samma sak utan temporal delimiter.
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

/// MP4 och Matroska låter den sista OBU:n i varje bild sakna storleksfält, och
/// FFmpeg för den vidare som den är. Ut kommer den med storleksfält.
#[test]
fn ffmpeg_med_sista_obu_utan_storleksfalt() {
    let frames = ivf(film());
    let short = short_film();
    let mkv = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-f", "matroska"], &short);
    // Med temporal delimiter rakt ur IVF, och utan ur Matroska.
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
            // Det FFmpeg bär saknar fältet, och ibland är den enda OBU:n i paketet utan.
            assert_eq!(hash(&unsized_last(frame)[2 - delimiter..]), theirs[n]["data_hash"], "bild {n}");
            assert!(packet.data == frame[2 - delimiter..], "bild {n}");
            assert_eq!(packet.keyframe, key(frame), "bild {n}");
        }
    }
    // Tre paket i rad med en ensam OBU utan storleksfält säger för lite och kommer ut
    // som de är. Sedan börjar filmen, och dess första paket börjar med ett sekvenshuvud.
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

/// Spåret blir AV1 först när flera paket i rad har stämt, men inget paket går
/// förlorat på vägen, och tabellen som kommer igen ändrar inget.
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
            // Paketen kommer först när spåret är känt.
            assert_eq!(codec, Some(Codec::Av1));
            assert!(packet.data == frames[count].1);
            count += 1;
        }
    }
    assert_eq!(codecs, [None, Some(Codec::Unknown(6)), Some(Codec::Av1)]);
    assert_eq!(count, frames.len() - 1);
    // En enda bild räcker när strömmen tar slut där.
    let one = ffmpeg(&["-f", "ivf", "-i", "pipe:0", "-c", "copy", "-frames:v", "1", "-f", "mpegts"], film());
    let (tracks, packets) = read(&one, 188);
    assert_eq!((tracks[0].codec, packets.len(), packets[0].keyframe), (Codec::Av1, 1, true));
    assert!(packets[0].data == frames[0].1);
    // Efter ett avbrott är spåret fortfarande AV1, och paketet säger att något saknas.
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

/// (b) En ström byggd för hand efter AOMedias text.
#[test]
fn byggd_efter_aomedias_text() {
    let mut seed = 0x0a51u64;
    // Mest nollor och låga tal, så att skyddet verkligen behövs.
    let mut tricky = |length: usize| -> Vec<u8> { (0..length).map(|_| [0, 0, 0, 1, 2, 3, 4, 0xff][random(&mut seed, 8)]).collect() };
    let fixed: Vec<Vec<u8>> = vec![
        vec![0, 0, 1, 0, 0, 3, 0, 0, 0, 0, 0, 2, 0, 0, 4, 0, 0],
        vec![0, 0, 3],
        vec![0, 0, 3, 3, 0, 0, 1, 1],
        vec![0; 9],
        vec![],
    ];
    // (det som bärs, det som ska komma ut)
    let mut units: Vec<(Vec<Vec<u8>>, Vec<Vec<u8>>)> = Vec::new();
    for n in 0..40 {
        let payload = fixed.get(n).cloned().unwrap_or_else(|| tricky([1, 5, 130, 3000, 20_000][n % 5]));
        let layer = (n % 3 == 0).then_some(0x28);
        let sized = n % 2 == 0;
        let mut carried = vec![obu(6, sized, layer, &payload)];
        let mut wanted = vec![obu(6, true, layer, &payload)];
        if n % 10 == 0 {
            // En nyckelbild: temporal delimiter, sekvenshuvud och metadata före bilden.
            let head = [obu(2, true, None, &[]), obu(1, n % 20 == 0, None, &tricky(12)), obu(5, true, None, &tricky(40))];
            carried.splice(0..0, head.iter().cloned());
            wanted.splice(0..0, [head[0].clone(), obu(1, true, None, &head[1][1 + usize::from(n % 20 == 0)..]), head[2].clone()]);
        }
        if n % 7 == 3 {
            // En bild som huvud och rutor för sig, och utfyllnad sist.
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

/// Samma bilder som i IVF när de bärs enligt AOMedias text: en bild i varje PES,
/// utan temporal delimiter och med vartannat storleksfält borttaget.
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

/// Hela vägen till bilder, genom avkodaren: samma bilder som FFmpeg ger ur IVF,
/// och tiden från det paket som bilden visas med.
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
    // Som FFmpeg skriver det, och ur Matroska med den sista OBU:n utan storleksfält.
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
    // Enligt AOMedias text, där bilder som inte visas ligger i egna PES med en tid utan mening.
    let units = access_units(&frames);
    let (packets, pictures, times) = decode(&by_the_text(&units, true));
    assert!(pictures == truth);
    assert!(times.iter().eq(packets.iter().zip(&units).filter(|(_, u)| u.1).map(|(p, _)| &p.pts)));
}

/// Avvikelser som en läsare ändå ska klara: skyddsbyte sist, nollor före
/// startkoden, flera OBU:er efter samma startkod, och OBU:erna som de är fast
/// tabellen säger AV1.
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
    // En trea efter nollorna sist i paketet hör inte till bilden.
    assert_eq!(one(&[&ts_obu(&frame)[..], &[3]].concat()).data, frame);
    // Utan den hör nollorna ändå till bilden, också när nästa startkod följer direkt.
    assert_eq!(one(&[ts_obu(&frame), ts_obu(&header)].concat()).data, [&frame[..], &header].concat());
    // Fyra byte startkod, som i H.264: nollan före är utfyllnad.
    assert_eq!(one(&[&[0][..], &ts_obu(&header), &[0], &ts_obu(&frame)].concat()).data, [&header[..], &frame].concat());
    // Utan storleksfält går nollan inte att skilja från bilden, och den skadar inte.
    assert_eq!(one(&[&ts_obu(&obu(6, false, None, &[9, 1]))[..], &[0], &ts_obu(&header)].concat()).data, [&obu(6, true, None, &[9, 1, 0])[..], &header].concat());
    // Flera OBU:er efter samma startkod.
    let packet = one(&ts_obu(&[&header[..], &frame, &obu(4, false, None, &[7; 200])].concat()));
    assert_eq!(packet.data, [&header[..], &frame, &obu(4, true, None, &[7; 200])].concat());
    assert!(packet.keyframe);
    // Som FFmpeg och GStreamer skriver: OBU:erna som de är, och då är nollor och ettor inuti bara data.
    let raw = [&obu(2, true, None, &[])[..], &obu(1, true, None, &[0, 0, 1, 0, 0, 3, 0]), &obu(6, true, None, &[0, 0, 0, 1])].concat();
    assert_eq!((one(&raw).data, one(&raw).keyframe), (raw.clone(), true));
    assert!(!one(&frame).keyframe);
    // Beskrivningen fyller bara i när den är som den ska.
    let cases: [(&[u8], &[u8]); 4] = [(&[0x80, 4, 0x81, 1, 2, 0xff], &[0x81, 1, 2, 0x1f]), (&[0x80, 4, 0x01, 1, 2, 3], &[]), (&[0x80, 3, 0x81, 1, 2], &[]), (&[0x80, 4, 0x82, 1, 2, 3], &[])];
    for (about, private) in cases {
        let mut ts = Ts::default();
        ts.tables(&[(VIDEO, 6, &[&REGISTRATION[..], about].concat()[..]), (0x101, 6, about), (0x102, 0x1b, &REGISTRATION[..])]);
        let (tracks, _) = read(&ts.data, 188);
        assert_eq!((tracks[0].codec, &tracks[0].private[..]), (Codec::Av1, private));
        // Utan namnet AV01 betyder 0x80 något annat, och namnet gäller bara privat data.
        assert_eq!((tracks[1].codec, &tracks[1].private[..], tracks[2].codec), (Codec::Unknown(6), &[][..], Codec::H264));
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Then {
    /// Inget paket ser ut som AV1: allt kommer ut precis som förut, i samma ordning.
    Untouched,
    /// Några paket väntar en stund, men spåret blir inte AV1.
    Waited,
    Av1,
}

/// Privat data som inte är AV1 från FFmpeg kommer ut precis som förut.
#[test]
fn annan_privat_data_ar_inte_av1() {
    let frames = ivf(film());
    let good: Vec<&[u8]> = frames.iter().map(|f| f.1).collect();
    let junk: &[u8] = &[0x0b, 0x77, 1, 2, 3];
    let nine = |payload: &'static [u8]| vec![payload; 9];
    // (PES-nummer, beskrivningar, innehållet, vad som väntas)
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
        ("reserverad bit", PICTURE, &[][..], nine(&[0x12, 0, 0x33, 1, 5]), Then::Untouched),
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
            // Samma paket i samma ordning, vad spåret än blev.
            assert!(ours.iter().map(|p| &p.data[..]).eq(payloads.iter().copied()), "{name}");
            assert!(ours.iter().enumerate().all(|(n, p)| p.pts == Some(3600 * n as u64)), "{name}");
            assert_eq!(ours.iter().any(|p| p.keyframe), then == Then::Av1, "{name}");
            let sound: Vec<u8> = packets.iter().filter(|p| p.track == 0x101).map(|p| p.data[0]).collect();
            assert!(sound.iter().copied().eq(0..payloads.len() as u8), "{name}");
            // Utan längd är en PES slut först när nästa börjar, så då kommer ljudet före.
            let order: Vec<u32> = packets.iter().map(|p| p.track).collect();
            let turns = order.chunks(2).all(|pair| pair == if length { [u32::from(VIDEO), 0x101] } else { [0x101, u32::from(VIDEO)] });
            assert_eq!(turns, then == Then::Untouched, "{name}: {order:?}");
        }
    }
}

/// Genom läsaren för filer: samma paket, en längd, och spolning som inte tappar spåret.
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
                // Slutet kan vara ett svar på vägen till rätt plats.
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

/// (d) Skräp och avklippta strömmar: ingen panik, inget som växer, och det som
/// kommer ut ur ett AV1-spår är alltid hela OBU:er med storleksfält.
#[test]
fn skrap_ger_ingen_panik() {
    let whole = |data: &[u8], chunk: usize| {
        let mut demuxer = TsDemuxer::new();
        let mut packets = Vec::new();
        for part in data.chunks(chunk).chain([&[][..]]) {
            // Det som kom ut innan innehållet hade visat att spåret är AV1 är som det var.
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
    // Det som kan gå snett i en PES enligt AOMedias text.
    let frame = obu(6, true, None, &[1, 2, 3, 4, 5, 6, 7, 8]);
    let broken: Vec<Vec<u8>> = vec![
        vec![],
        vec![0, 0, 1],
        vec![0, 0, 1, 0, 0, 1, 0, 0, 1],
        vec![0, 0, 0, 0, 0, 0, 0, 1],
        vec![0, 0, 1, 0, 0, 3],
        vec![0, 0, 1, 0, 0, 3, 0, 0, 3],
        // Storleksfält som pekar utanför, aldrig tar slut eller är orimligt.
        vec![0, 0, 1, 0x32, 0x7f, 1, 2],
        vec![0, 0, 1, 0x32, 0xff, 0xff, 0xff],
        vec![0, 0, 1, 0x32, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff],
        vec![0, 0, 1, 0x32, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x7f, 1],
        // Förbjuden bit, och en byte om lager som saknas.
        vec![0, 0, 1, 0xb2, 1, 5],
        vec![0, 0, 1, 0x36],
        vec![0, 0, 1, 0x34],
        // En startkod mitt i en OBU: det som är trasigt faller bort, resten kommer med.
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
            // Den sista får aldrig något slut.
            ts.data.truncate(ts.data.len() - 188);
            let packets = whole(&ts.data, 188);
            assert!(packets.len() <= 3);
        }
    }
    // Det sista exemplet: bilden före och efter den trasiga biten kommer med.
    let mut ts = Ts::default();
    ts.tables(&[(VIDEO, 6, &REGISTRATION[..])]);
    ts.pes(VIDEO, Pes { id: PRIVATE, pts: 0, dts: None, length: true, key: false, payload: &broken[broken.len() - 2] });
    assert_eq!(whole(&ts.data, 188)[0].data, [&frame[..], &frame].concat());
    // En PES utan slut blir aldrig större än läsaren tillåter.
    let mut ts = Ts::default();
    ts.tables(&[(VIDEO, 6, &REGISTRATION[..])]);
    ts.pes(VIDEO, Pes { id: PRIVATE, pts: 0, dts: None, length: false, key: false, payload: &[&[0, 0, 1, 0x30][..], &vec![0; 9 << 20]].concat() });
    ts.pes(VIDEO, Pes { id: PRIVATE, pts: 1, dts: None, length: true, key: false, payload: &ts_obu(&frame) });
    let packets = whole(&ts.data, 1 << 16);
    assert!(packets.len() == 1 && packets[0].data == frame && packets[0].discontinuity);
    // Slumpade fel i riktiga strömmar, i båda formerna.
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
