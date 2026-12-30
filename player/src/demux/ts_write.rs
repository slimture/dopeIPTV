//! Puts streams in MPEG-TS, so that what comes in other ways can be read as an ordinary channel, and
//! for recordings.
use super::ts::crc32;

const TABLE: u16 = 0x1000;
const FIRST: u16 = 0x100;
/// The time is counted in 90 kHz and wraps around here.
const WRAP: u64 = 1 << 33;

struct Stream {
    kind: u8,
    about: Vec<u8>,
    counter: u8,
    /// The latest packet has no length.
    open: bool,
    /// Is in the table.
    listed: bool,
}

/// What comes before the content, apart from the time.
#[derive(Debug, Clone, Copy, Default)]
pub struct Head {
    pub pts: Option<u64>,
    /// When it is to be decoded, if that is not at `pts`.
    pub dts: Option<u64>,
    /// The clock of the broadcast (PCR) right here, in 90 kHz.
    pub clock: Option<u64>,
    /// Decoding can start here.
    pub key: bool,
}

pub struct TsWriter {
    streams: Vec<Stream>,
    /// The counters for the two tables.
    counters: [u8; 2],
    version: u8,
    /// The stream that carries the clock.
    clock: usize,
}

fn packets(pid: u16, counter: &mut u8, first: &[u8], data: &[u8], out: &mut Vec<u8>) {
    let mut left = data;
    while !left.is_empty() {
        let start = left.len() == data.len();
        // The extra field: one byte for the length, and then the flags.
        let extra = if start { first } else { &[] };
        let least = if extra.is_empty() { 0 } else { 1 + extra.len() };
        let count = left.len().min(184 - least);
        let field = 184 - count;
        let what = if field > 0 { 0x30 } else { 0x10 };
        out.extend([0x47, if start { 0x40 } else { 0 } | (pid >> 8) as u8, pid as u8, what | *counter]);
        *counter = (*counter + 1) & 15;
        if field > 0 {
            let end = out.len() + field;
            out.push(field as u8 - 1);
            out.extend_from_slice(extra);
            out.extend((field > 1 && extra.is_empty()).then_some(0));
            out.resize(end, 0xff);
        }
        out.extend_from_slice(&left[..count]);
        left = &left[count..];
    }
}

fn stamp(kind: u8, time: u64, head: &mut Vec<u8>) {
    let part = |shift: u32| (time >> shift << 1) as u8 | 1;
    head.extend([kind << 4 | part(30) & 0x0f, (time >> 22) as u8, part(15), (time >> 7) as u8, part(0)]);
}

impl TsWriter {
    /// The type and descriptions of the streams. At most 16 streams, with short descriptions.
    pub fn new(streams: Vec<(u8, Vec<u8>)>) -> Self {
        let mut this = Self { streams: Vec::new(), counters: [0; 2], version: 0, clock: 0 };
        streams.into_iter().for_each(|(kind, about)| {
            let _ = this.add(kind, about);
        });
        this.version = 0;
        this
    }

    /// One more stream. Write the tables afterwards.
    pub fn add(&mut self, kind: u8, about: Vec<u8>) -> usize {
        self.version = (self.version + 1) & 31;
        self.streams.push(Stream { kind, about, counter: 0, open: false, listed: true });
        self.streams.len() - 1
    }

    /// The stream no longer exists. The number is never used for another one.
    pub fn remove(&mut self, at: usize) {
        self.version = (self.version + 1) & 31;
        self.streams[at].listed = false;
    }

    /// The stream is something else from now on, with the same number. Answers whether the tables need to
    /// be written.
    pub fn change(&mut self, at: usize, kind: u8, about: Vec<u8>) -> bool {
        let stream = &mut self.streams[at];
        if stream.listed && (stream.kind, &stream.about) == (kind, &about) {
            return false;
        }
        (stream.kind, stream.about, stream.listed) = (kind, about, true);
        self.version = (self.version + 1) & 31;
        true
    }

    /// The stream that `Head::clock` is written in.
    pub fn set_clock(&mut self, at: usize) {
        if self.clock != at {
            (self.clock, self.version) = (at, (self.version + 1) & 31);
        }
    }

    pub fn clock(&self) -> usize {
        self.clock
    }

    /// The number the stream gets in the reader.
    pub fn id(at: usize) -> u32 {
        u32::from(FIRST) + at as u32
    }

    /// Must come first, and preferably now and then.
    pub fn tables(&mut self, out: &mut Vec<u8>) {
        let version = 0xc1 | self.version << 1;
        let section = |id: u8, version: u8, body: &[u8]| {
            // The pointer to the start comes before.
            let mut section = vec![0, id, 0xb0 | (body.len() + 9 >> 8) as u8, (body.len() + 9) as u8, 0, 1, version, 0, 0];
            section.extend_from_slice(body);
            section.extend(crc32(&section[1..]).to_be_bytes());
            section
        };
        let first = section(0, 0xc1, &[0, 1, 0xe0 | (TABLE >> 8) as u8, TABLE as u8]);
        packets(0, &mut self.counters[0], &[], &first, out);
        let clock = FIRST + self.clock as u16;
        let mut body = vec![0xe0 | (clock >> 8) as u8, clock as u8, 0xf0, 0];
        for (at, stream) in self.streams.iter().enumerate().filter(|s| s.1.listed) {
            let pid = FIRST + at as u16;
            let length = stream.about.len();
            body.extend([stream.kind, 0xe0 | (pid >> 8) as u8, pid as u8, 0xf0 | (length >> 8) as u8, length as u8]);
            body.extend_from_slice(&stream.about);
        }
        packets(TABLE, &mut self.counters[1], &[], &section(2, version, &body), out);
    }

    /// Something is missing here. What came before is whole.
    pub fn lost(&mut self, at: usize, out: &mut Vec<u8>) {
        if self.streams[at].open {
            // A picture without a length is not finished until the next one starts.
            self.packet(at, None, &[], out);
        }
        self.streams[at].counter = (self.streams[at].counter + 1) & 15;
    }

    /// A picture, or one or more whole audio frames. The time is in 90 kHz.
    pub fn packet(&mut self, at: usize, pts: Option<u64>, data: &[u8], out: &mut Vec<u8>) {
        self.write(at, Head { pts, ..Head::default() }, data, out);
    }

    pub fn write(&mut self, at: usize, info: Head, data: &[u8], out: &mut Vec<u8>) {
        let stream = &mut self.streams[at];
        let teletext = stream.kind == 6 && stream.about.first() == Some(&0x56);
        let name = match stream.kind {
            1 | 2 | 0x10 | 0x1b | 0x24 | 0xdb => 0xe0,
            3 | 4 | 0x0f | 0x11 | 0xcf => 0xc0,
            _ => 0xbd,
        };
        let mut head = vec![0, 0, 1, name, 0, 0, 0x84, 0, 0];
        if let Some(pts) = info.pts {
            let dts = info.dts.filter(|&dts| dts != pts);
            head[7] = if dts.is_some() { 0xc0 } else { 0x80 };
            stamp(if dts.is_some() { 3 } else { 2 }, pts, &mut head);
            dts.into_iter().for_each(|dts| stamp(1, dts, &mut head));
        }
        if teletext {
            head.resize(9 + 36, 0xff); // EN 300 472, 4.2: always this long.
        }
        head[8] = head.len() as u8 - 9;
        let length = head.len() - 6 + data.len();
        // With the length the packet comes out directly at the other end. Only pictures may lack it.
        if length <= 0xffff && !data.is_empty() {
            (head[4], head[5]) = ((length >> 8) as u8, length as u8);
        }
        head.extend_from_slice(data);
        stream.open = length > 0xffff;
        let mut extra = Vec::new();
        if info.key || info.clock.is_some() {
            extra.push(if info.key { 0x40 } else { 0 } | if info.clock.is_some() { 0x10 } else { 0 });
        }
        if let Some(clock) = info.clock {
            let clock = clock % WRAP;
            extra.extend([(clock >> 25) as u8, (clock >> 17) as u8, (clock >> 9) as u8, (clock >> 1) as u8, (clock << 7) as u8 | 0x7e, 0]);
        }
        packets(FIRST + at as u16, &mut stream.counter, &extra, &head, out);
    }
}

#[cfg(test)]
mod tests {
    use super::super::{Codec, Demuxer, ts::TsDemuxer};
    use super::*;

    #[test]
    fn lases_tillbaka() {
        let mut writer = TsWriter::new(vec![(0x1b, vec![]), (0x0f, vec![0x0a, 4, b's', b'w', b'e', 0])]);
        let (mut out, mut sent) = (Vec::new(), [Vec::new(), Vec::new()]);
        for n in 0..500u64 {
            if n % 40 == 0 {
                writer.tables(&mut out);
            }
            let at = (n % 3 == 0) as usize;
            let data: Vec<u8> = (0..1 + n * 7 % 1000).map(|b| (b * n) as u8).collect();
            let pts = (n != 7).then_some(((1 << 33) - 100 + n * 3600) % (1 << 33));
            let lost = n % 50 == 49;
            if lost {
                writer.lost(at, &mut out);
            }
            let data = if n == 47 { vec![9; 70_000] } else { data };
            writer.packet(at, pts, &data, &mut out);
            sent[at].push((pts, data, lost));
        }
        assert_eq!(out.len() % 188, 0);
        let mut demuxer = TsDemuxer::new();
        demuxer.push(&out);
        demuxer.finish();
        let codecs: Vec<_> = demuxer.tracks().iter().map(|t| (t.id, t.codec, t.language.clone())).collect();
        assert_eq!(codecs, [(TsWriter::id(0), Codec::H264, None), (TsWriter::id(1), Codec::Aac, Some("swe".into()))]);
        while let Some(packet) = demuxer.next_packet() {
            let (pts, data, lost) = sent[(packet.track - TsWriter::id(0)) as usize].remove(0);
            assert!((packet.pts, packet.data, packet.discontinuity) == (pts, data, lost), "{pts:?}");
        }
        assert!(sent.iter().all(Vec::is_empty));
    }
}
