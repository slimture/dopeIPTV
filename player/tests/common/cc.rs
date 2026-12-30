//! A small encoder for closed captions, only for the tests: line 21 (CEA-608) and the
//! digital one (CEA-708), and what puts them into a finished stream.
use dopeplayer::demux::{Codec, Demuxer, ts::TsDemuxer, ts_write::{Head, TsWriter}};
use std::collections::BTreeMap;

pub const RCL: u8 = 0x20;
pub const EDM: u8 = 0x2c;
pub const CR: u8 = 0x2d;
pub const ENM: u8 = 0x2e;
pub const EOC: u8 = 0x2f;
pub const RU2: u8 = 0x25;
pub const RU3: u8 = 0x26;
pub const RDC: u8 = 0x29;

/// With odd parity, as everything on line 21.
pub fn odd(byte: u8) -> u8 {
    byte & 0x7f | if (byte & 0x7f).count_ones() % 2 == 0 { 0x80 } else { 0 }
}

/// What is in each picture, three bytes at a time: the type and two bytes.
#[derive(Default, Clone)]
pub struct Coder {
    pub frames: BTreeMap<usize, Vec<[u8; 3]>>,
    number: u8,
}

/// A control code in one of the channels 1 to 4, twice.
pub fn control(channel: u8, a: u8, b: u8) -> Vec<[u8; 2]> {
    // The second field has a number of its own for the ordinary codes.
    let a = if a == 0x14 && b < 0x40 && channel > 2 { 0x15 } else { a };
    vec![[odd(a | (channel - 1 & 1) << 3), odd(b)]; 2]
}

pub fn command(channel: u8, b: u8) -> Vec<[u8; 2]> {
    control(channel, 0x14, b)
}

/// Row 1 to 15 and column 0 to 31.
pub fn place(channel: u8, row: u8, column: u8) -> Vec<[u8; 2]> {
    let (a, high) = [
        (0x11, 0), (0x11, 1), (0x12, 0), (0x12, 1), (0x15, 0), (0x15, 1), (0x16, 0), (0x16, 1), (0x17, 0), (0x17, 1), (0x10, 0),
        (0x13, 0), (0x13, 1), (0x14, 0), (0x14, 1),
    ][usize::from(row) - 1];
    let mut out = control(channel, a, 0x50 | high << 5 | column / 4 << 1);
    if column % 4 > 0 {
        out.extend(control(channel, 0x17, 0x20 + column % 4));
    }
    out
}

pub fn letters(text: &str) -> Vec<[u8; 2]> {
    text.as_bytes().chunks(2).map(|c| [odd(c[0]), c.get(1).map_or(0x80, |b| odd(*b))]).collect()
}

/// A text that is written in the hidden memory.
pub fn hidden(channel: u8, rows: &[(u8, u8, &str)]) -> Vec<[u8; 2]> {
    let mut out = [command(channel, ENM), command(channel, RCL)].concat();
    for (row, column, text) in rows {
        out.extend(place(channel, *row, *column));
        out.extend(letters(text));
    }
    out
}

impl Coder {
    /// One pair in each picture from `frame` on. Returns the picture after the last one.
    pub fn line(&mut self, frame: usize, channel: u8, pairs: &[[u8; 2]]) -> usize {
        for (n, [a, b]) in pairs.iter().enumerate() {
            self.frames.entry(frame + n).or_default().push([u8::from(channel > 2), *a, *b]);
        }
        frame + pairs.len()
    }

    /// The text shows from `frame` on, and is loaded just before.
    pub fn pop(&mut self, frame: usize, channel: u8, rows: &[(u8, u8, &str)]) {
        let pairs = hidden(channel, rows);
        let from = frame.checked_sub(pairs.len()).expect("texten hinner inte läsas in");
        self.line(from, channel, &pairs);
        self.line(frame, channel, &command(channel, EOC));
    }

    /// A block for a digital service, in a packet of its own. Everything in the same picture.
    pub fn service(&mut self, frame: usize, service: u8, data: &[u8]) {
        assert!(data.len() < 32);
        let mut body = if service > 6 { vec![0xe0 | data.len() as u8, service] } else { vec![service << 5 | data.len() as u8] };
        body.extend(data);
        self.packet(frame, &body);
    }

    pub fn packet(&mut self, frame: usize, body: &[u8]) {
        let mut data = vec![self.number << 6 | (body.len() as u8 + 2) / 2];
        self.number = (self.number + 1) & 3;
        data.extend(body);
        data.resize(data.len().next_multiple_of(2), 0);
        let triplets = data.chunks(2).enumerate().map(|(n, c)| [if n == 0 { 3 } else { 2 }, c[0], c[1]]);
        self.frames.entry(frame).or_default().extend(triplets);
    }

    /// As the player gets it.
    pub fn plain(&self, frame: usize) -> Vec<u8> {
        self.frames.get(&frame).map_or(Vec::new(), |f| f.concat())
    }

    /// ATSC A/53: with padding on line 21 when nothing is said, as in a broadcast.
    pub fn user_data(&self, frame: usize) -> Vec<u8> {
        let mut all: Vec<[u8; 3]> = self.frames.get(&frame).cloned().unwrap_or_default();
        for field in [1, 0] {
            if !all.iter().any(|t| t[0] == field) {
                all.insert(0, [field, 0x80, 0x80]);
            }
        }
        // Line 21 first, and the first field before the second.
        all.sort_by_key(|t| t[0].min(2));
        let mut out = b"GA94\x03".to_vec();
        out.extend([0x40 | all.len() as u8 + 1, 0xff]);
        assert!(all.len() < 31);
        all.iter().for_each(|[kind, a, b]| out.extend([0xfc | kind, *a, *b]));
        out.extend([0xfa, 0, 0, 0xff]); // One that is not valid.
        out
    }
}

/// The message in a unit of its own for H.264 or HEVC, or as MPEG-2 wants it.
fn unit(codec: Codec, user_data: &[u8]) -> Vec<u8> {
    let mut out = vec![0, 0, 1];
    if codec == Codec::Mpeg2Video {
        out.push(0xb2);
        out.extend(user_data);
        return out;
    }
    out.extend(if codec == Codec::H264 { &[6][..] } else { &[39 << 1, 1] });
    let body = [&[4, user_data.len() as u8 + 3, 0xb5, 0, 0x31], user_data, &[0x80]].concat();
    let mut zeros = 0;
    for b in body {
        if zeros >= 2 && b <= 3 {
            out.push(3);
            zeros = 0;
        }
        zeros = if b == 0 { zeros + 1 } else { 0 };
        out.push(b);
    }
    out
}

/// Puts the captions into a picture, before the first of the picture itself.
pub fn insert(codec: Codec, picture: &[u8], user_data: &[u8]) -> Vec<u8> {
    let slice = |head: u8| match codec {
        Codec::H264 => matches!(head & 0x1f, 1 | 5),
        Codec::Hevc => head >> 1 & 0x3f < 32,
        _ => (1..0xb0).contains(&head),
    };
    let at = picture.windows(4).position(|w| w[..3] == [0, 0, 1] && slice(w[3])).expect("ingen bild");
    [&picture[..at], &unit(codec, user_data), &picture[at..]].concat()
}

/// The same stream in TS, with the captions in the order the pictures are shown. `about` is
/// the descriptor of the video in the table. The times of the pictures start from zero.
pub fn with_captions(ts: &[u8], about: &[u8], coder: &Coder) -> Vec<u8> {
    let mut demuxer = TsDemuxer::new();
    demuxer.push(ts);
    demuxer.finish();
    let packets: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).collect();
    let tracks = demuxer.tracks().to_vec();
    let kind = |codec| match codec {
        Codec::Mpeg2Video => 2,
        Codec::H264 => 0x1b,
        Codec::Hevc => 0x24,
        Codec::MpegAudio => 3,
        other => panic!("{other:?}"),
    };
    let picture = tracks.iter().position(|t| t.codec.is_video()).unwrap();
    let mut times: Vec<u64> = packets.iter().filter(|p| p.track == tracks[picture].id).map(|p| p.pts.unwrap()).collect();
    times.sort_unstable();
    let about = |at| if at == picture { about.to_vec() } else { Vec::new() };
    let mut writer = TsWriter::new(tracks.iter().enumerate().map(|(n, t)| (kind(t.codec), about(n))).collect());
    let mut out = Vec::new();
    for (n, p) in packets.iter().enumerate() {
        if n % 20 == 0 {
            writer.tables(&mut out);
        }
        let at = tracks.iter().position(|t| t.id == p.track).unwrap();
        let pts = p.pts.unwrap();
        let head = Head { pts: Some(pts), dts: p.ahead.map(|a| pts - a), ..Head::default() };
        if at == picture {
            let frame = times.binary_search(&pts).unwrap();
            writer.write(at, head, &insert(tracks[picture].codec, &p.data, &coder.user_data(frame)), &mut out);
        } else {
            writer.write(at, head, &p.data, &mut out);
        }
    }
    out
}

#[allow(dead_code)]
/// The descriptor in the table: language, and digital with a number or which field.
pub fn descriptor(services: &[(&str, bool, u8)]) -> Vec<u8> {
    let mut out = vec![0x86, 1 + 6 * services.len() as u8, 0xe0 | services.len() as u8];
    for (language, digital, number) in services {
        out.extend(language.as_bytes());
        out.push(if *digital { 0xc0 | number } else { 0x7e | u8::from(*number > 2) });
        out.extend([0x3f, 0xff]);
    }
    out
}
