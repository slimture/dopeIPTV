//! MPEG program stream (ISO 13818-1, 2.5, and ISO 11172-1), which .mpg, .vob and VCD use. DVD puts
//! audio and text in a private stream with numbers of its own.
use super::ts::{self, PesHead, pes_header};
use super::ts_file::Unindexed;
use super::{AudioInfo, Codec, Demuxer, Packet, Track};
use std::collections::{BTreeMap, VecDeque};

const PACK: u8 = 0xba;
const PRIVATE: u8 = 0xbd;
/// This much is read before the tracks count as known. Only the beginning of the file says what there
/// is, and not always even that.
const PROBE_TIME: u64 = 60_000;
const PROBE_BYTES: usize = 768 << 10;
/// Between the packets there may be zeros, and a little else. VCD has 28 bytes from the disc there.
const FILLING: usize = 64;
/// A picture without an end must not eat the memory.
const MOST: usize = 8 << 20;
/// And all tracks together.
const MOST_ALL: usize = 64 << 20;

pub fn looks_like(data: &[u8]) -> bool {
    match data {
        // VCD files are the track from the disc with a header from Windows.
        [b'R', b'I', b'F', b'F', _, _, _, _, b'C', b'D', b'X', b'A', ..] => true,
        [0, 0, 1, PACK, next, ..] => next >> 6 == 1 || next >> 4 == 2,
        // Cut in the middle.
        [0, 0, 1, 0xbb | PRIVATE | 0xbe | 0xc0..=0xef, ..] => true,
        _ => false,
    }
}

/// What is collected into whole pictures or texts.
#[derive(Default)]
struct Joined {
    data: Vec<u8>,
    /// Start codes have been searched for up to here.
    searched: usize,
    /// Times, and how long before them to decode, from this byte on.
    times: VecDeque<(usize, u64, Option<u64>)>,
    /// The first picture in `data`, and whether any of it has arrived.
    picture: Option<usize>,
    body: bool,
    /// Some picture has got a time of its own.
    timed: bool,
    lost: bool,
}

#[derive(Default)]
pub struct PsDemuxer {
    buffer: Vec<u8>,
    tracks: Vec<Track>,
    /// What the table says about the streams.
    told: BTreeMap<u8, Track>,
    joined: BTreeMap<u32, Joined>,
    out: VecDeque<Packet>,
    /// The size of the picture, which the texts are drawn in.
    size: Option<(u32, u32)>,
    /// The tracks are known, and the packets may go out.
    ready: bool,
    read: usize,
    /// The first time, and the latest.
    times: Option<(u64, u64)>,
    /// This much other than zeros has been skipped since the latest whole packet.
    strayed: usize,
    pub losses: u64,
}

impl Unindexed for PsDemuxer {
    fn fork(&self) -> Self {
        Self { tracks: self.tracks.clone(), told: self.told.clone(), size: self.size, ready: self.ready, ..Self::default() }
    }
}

impl PsDemuxer {
    pub fn new() -> Self {
        Self::default()
    }

    fn lose(&mut self) {
        self.losses += 1;
        for joined in self.joined.values_mut() {
            *joined = Joined { lost: true, ..Joined::default() };
        }
        for track in &self.tracks {
            self.joined.entry(track.id).or_default().lost = true;
        }
    }

    /// Takes one packet from the start of `d`. Zero when more is needed, and None when it is not a
    /// packet.
    fn part(&mut self, d: &[u8], end: bool) -> Option<usize> {
        let &[0, 0, 1, id, ..] = d else { return None };
        match id {
            PACK => {
                let Some(&next) = d.get(4) else { return Some(0) };
                let size = match (next >> 6, next >> 4) {
                    (1, _) => 14 + usize::from(d.get(13).copied().unwrap_or(0) & 7),
                    (_, 2) => 12,
                    _ => return None,
                };
                Some(if d.len() < size.max(14) { 0 } else { size })
            }
            0xb9 => Some(4),
            0xbb.. => {
                let Some(length) = d.get(4..6) else { return Some(0) };
                let mut size = 6 + usize::from(u16::from_be_bytes([length[0], length[1]]));
                if size == 6 {
                    return None;
                }
                // What follows must start afresh. Otherwise the length is wrong, if a new packet shows inside it,
                // and what came before that one is perhaps whole.
                let Some(after) = d.get(size..size + 4) else {
                    if !end || d.len() < size {
                        return Some(0);
                    }
                    self.pes(id, &d[..size]);
                    return Some(size);
                };
                if after[..3] != [0, 0, 1] && after != [0; 4] {
                    let inside = d[6..size].windows(4).position(|w| w == [0, 0, 1, PACK]);
                    if let Some(at) = inside {
                        self.lose();
                        size = 6 + at;
                        return Some(size);
                    }
                }
                self.pes(id, &d[..size]);
                Some(size)
            }
            _ => None,
        }
    }

    fn pes(&mut self, id: u8, d: &[u8]) {
        match id {
            0xbc => return self.map(&d[6..]),
            PRIVATE | 0xc0..=0xef => {}
            _ => return,
        }
        let Some((pts, ahead, from)) = pes_header(d).or_else(|| first_header(d)) else { return self.lose() };
        let data = &d[from..];
        if let Some(pts) = pts {
            let times = self.times.get_or_insert((pts, pts));
            times.1 = pts;
        }
        if id == PRIVATE {
            return self.private(data, pts);
        }
        let number = u32::from(id);
        if !self.tracks.iter().any(|t| t.id == number) {
            let codec = sniff(id, data);
            let told = self.told.get(&id).filter(|t| !matches!(t.codec, Codec::Unknown(_)));
            self.add(told.cloned().unwrap_or(Track::new(number, codec)));
        }
        let codec = self.tracks.iter().find(|t| t.id == number).map(|t| t.codec);
        if !codec.is_some_and(Codec::is_video) {
            return self.give(number, data.to_vec(), pts, ahead);
        }
        if self.size.is_none() && let Some(at) = data.windows(4).position(|w| w == [0, 0, 1, 0xb3]) {
            // Twelve bits each, in the sequence header.
            self.size = data[at + 4..].first_chunk().map(|&[a, b, c]| (u32::from(a) << 4 | u32::from(b) >> 4, u32::from(b & 15) << 8 | u32::from(c)));
        }
        self.picture(number, codec.unwrap(), data, pts.map(|p| (p, ahead)));
    }

    /// The private stream of the DVD: the number first, and then a header of its own for each kind.
    fn private(&mut self, d: &[u8], pts: Option<u64>) {
        let Some(&kind) = d.first() else { return };
        let number = u32::from(PRIVATE) << 8 | u32::from(kind);
        // Where the first frame that starts here is, counted from after the field.
        let first = if let Some(&[a, b]) = d.get(2..4).and_then(|d| d.first_chunk()) { usize::from(a) << 8 | usize::from(b) } else { 0 };
        match kind {
            // Recordings from TV have a single stream, without a number.
            0x0b if d.starts_with(&[0x0b, 0x77]) => {
                let number = u32::from(PRIVATE);
                self.need(number, Codec::Ac3);
                self.give(number, d.to_vec(), pts, None);
            }
            0x20..=0x3f if d.get(1..3) != Some(&[0, 0x0f]) => {
                self.need(number, Codec::VobSub);
                self.text(number, &d[1..], pts);
            }
            0x80..=0x8f if d.len() > 4 => {
                self.need(number, if kind < 0x88 { Codec::Ac3 } else { Codec::Dts });
                // The time is for the frame that starts here, not for the rest of the previous one.
                let split = first.saturating_sub(1);
                let (rest, own) = d[4..].split_at_checked(split).filter(|p| !p.1.is_empty()).unwrap_or((&[], &d[4..]));
                if !rest.is_empty() {
                    self.give(number, rest.to_vec(), None, None);
                }
                self.give(number, own.to_vec(), pts, None);
            }
            0xa0..=0xa7 if d.len() > 7 => {
                let bits = [16, 20, 24, 0][usize::from(d[5] >> 6)];
                let rate = [48_000, 96_000, 44_100, 32_000][usize::from(d[5] >> 4 & 3)];
                let info = AudioInfo { rate, channels: u32::from(d[5] & 7) + 1, bits: if bits == 20 { 24 } else { bits } };
                if bits == 0 {
                    return;
                }
                self.need(number, Codec::Pcm { big_endian: true, float: false });
                let track = self.tracks.iter_mut().find(|t| t.id == number).unwrap();
                if track.audio != Some(info) {
                    (track.audio, track.private) = (Some(info), info.to_bytes());
                }
                // A group of samples can be split between two packets. After a seek the first whole one starts where
                // the field points.
                let channels = info.channels as usize;
                let (group, count) = if bits == 16 { (2 * channels, 1) } else { (channels * bits as usize / 4, 2) };
                let joined = self.joined.entry(number).or_default();
                let first = first.saturating_sub(4);
                let skip = if joined.lost { joined.data.clear(); first.min(d.len() - 7) } else { 0 };
                // This starts this many samples before the one the time is for.
                let before = (joined.data.len() + first - skip.min(first)) / group * count;
                joined.data.extend_from_slice(&d[7 + skip..]);
                let whole = joined.data.len() / group * group;
                let data = samples(&joined.data[..whole], bits, channels);
                joined.data.drain(..whole);
                let pts = pts.map(|p| p.saturating_sub(before as u64 * 90_000 / u64::from(rate)));
                if !data.is_empty() {
                    self.give(number, data, pts, None);
                }
            }
            _ => {}
        }
    }

    fn need(&mut self, id: u32, codec: Codec) {
        if !self.tracks.iter().any(|t| t.id == id) {
            self.add(Track::new(id, codec));
        }
    }

    fn add(&mut self, mut track: Track) {
        if let (Codec::VobSub, Some((w, h))) = (track.codec, self.size) {
            track.private = format!("size: {w}x{h}\n").into_bytes();
        }
        let at = self.tracks.partition_point(|t| t.id < track.id);
        self.tracks.insert(at, track);
    }

    /// Program stream map (2.5.4): what the streams contain.
    fn map(&mut self, d: &[u8]) {
        let length = |d: &[u8], at: usize| Some(usize::from(u16::from_be_bytes(*d.get(at..)?.first_chunk()?)));
        let Some(mut rest) = length(d, 2).and_then(|info| d.get(6 + info..)) else { return };
        while let [kind, id, a, b, after @ ..] = rest {
            // The checksum at the end is four bytes, just like an empty description.
            let Some((descriptors, next)) = after.split_at_checked(usize::from(*a) << 8 | usize::from(*b)) else { return };
            if *id >= 0xc0 {
                self.told.insert(*id, ts::track((*id).into(), *kind, false, descriptors));
            }
            rest = next;
        }
    }

    fn give(&mut self, track: u32, data: Vec<u8>, pts: Option<u64>, ahead: Option<u64>) {
        let discontinuity = self.joined.get_mut(&track).is_some_and(|j| std::mem::take(&mut j.lost));
        self.out.push_back(Packet { track, pts, ahead, discontinuity, data, ..Packet::default() });
    }

    /// The pictures are chopped into small pieces regardless of where they start. Here they become whole.
    fn picture(&mut self, track: u32, codec: Codec, data: &[u8], time: Option<(u64, Option<u64>)>) {
        let mut joined = self.joined.remove(&track).unwrap_or_default();
        if let Some((pts, ahead)) = time {
            joined.times.push_back((joined.data.len(), pts, ahead));
        }
        joined.data.extend_from_slice(data);
        let mut at = joined.searched;
        while let Some(found) = joined.data.get(at..).and_then(|d| d.windows(5).position(|w| w[..3] == [0, 0, 1])) {
            let start = at + found;
            at = start + 3;
            let (begins, picture, body) = role(codec, joined.data[start + 3], joined.data[start + 4]);
            if begins && joined.body {
                self.cut(track, &mut joined, start);
                at = 3;
            }
            if picture && joined.picture.is_none() {
                joined.picture = Some(at - 3);
            }
            joined.body |= body;
        }
        joined.searched = at.max(joined.data.len().saturating_sub(4));
        let others = || self.joined.values().map(|j| j.data.len()).sum::<usize>();
        if joined.data.len() > MOST || joined.data.len() > MOST / 16 && joined.data.len() + others() > MOST_ALL {
            joined = Joined { lost: true, ..Joined::default() };
        }
        self.joined.insert(track, joined);
    }

    /// Hands out the picture that ends here. The time is the latest one before its start.
    fn cut(&mut self, track: u32, joined: &mut Joined, end: usize) {
        let data: Vec<u8> = joined.data.drain(..end).collect();
        let start = joined.picture.take().unwrap_or(0);
        joined.body = false;
        let mut time = None;
        while let Some(next) = joined.times.pop_front_if(|t| t.0 <= start) {
            // A time that comes between the header and the picture itself belongs to that picture according to
            // the standard, but to the next picture from FFmpeg. Then the frame rate is preferred.
            if next.0 == 0 || !joined.timed {
                time = Some(next);
            }
        }
        joined.timed |= time.is_some();
        joined.times.iter_mut().for_each(|t| t.0 = t.0.saturating_sub(end));
        let discontinuity = std::mem::take(&mut joined.lost);
        if !data.is_empty() {
            let (pts, ahead) = (time.map(|t| t.1), time.and_then(|t| t.2));
            self.out.push_back(Packet { track, pts, ahead, discontinuity, data, ..Packet::default() });
        }
    }

    /// A picture subtitle from DVD, which itself says how long it is.
    fn text(&mut self, track: u32, data: &[u8], pts: Option<u64>) {
        let joined = self.joined.entry(track).or_default();
        if let Some(pts) = pts {
            (joined.data.clear(), joined.times.clear());
            joined.times.push_back((0, pts, None));
        }
        joined.data.extend_from_slice(data);
        let whole = joined.data.first_chunk().map_or(usize::MAX, |&d| u16::from_be_bytes(d).into());
        if whole > 0 && joined.data.len() >= whole {
            let time = joined.times.pop_front().map(|t| t.1);
            let mut data = std::mem::take(&mut joined.data);
            data.truncate(whole);
            if time.is_some() {
                self.give(track, data, time, None);
            }
        }
    }

    fn process(&mut self, end: bool) {
        let buffer = std::mem::take(&mut self.buffer);
        let mut at = 0;
        while at < buffer.len() {
            let left = &buffer[at..];
            match if left.len() < 4 { Some(0) } else { self.part(left, end) } {
                Some(0) => break,
                Some(size) => (at, self.strayed) = (at + size, 0),
                None => {
                    // To the next start code. A little padding is in order.
                    let next = left[1..].windows(4).position(|w| w[..3] == [0, 0, 1] && w[3] >= 0xb9);
                    let count = next.map_or(left.len().saturating_sub(4), |n| n) + 1;
                    let was = self.strayed;
                    self.strayed += left[..count].iter().filter(|&&b| b != 0).count();
                    if was <= FILLING && self.strayed > FILLING {
                        self.lose();
                    }
                    at += count;
                }
            }
        }
        self.buffer = buffer[at.min(buffer.len())..].to_vec();
        let far = self.times.is_some_and(|(first, last)| last.saturating_sub(first) >= PROBE_TIME);
        self.ready |= end || far || self.read >= PROBE_BYTES;
    }
}

/// What a start code means: can it start a new picture, is it the picture's own, and is it its
/// content?
fn role(codec: Codec, code: u8, next: u8) -> (bool, bool, bool) {
    match codec {
        Codec::Mpeg2Video => (matches!(code, 0x00 | 0xb3 | 0xb8), code == 0, matches!(code, 0x01..=0xaf)),
        Codec::Mpeg4 => (matches!(code, 0x00..=0x2f | 0xb0 | 0xb3 | 0xb5 | 0xb6), code == 0xb6, code == 0xb6),
        Codec::H264 => {
            // A new picture starts with a header of its own, or with the first slice at zero.
            let (kind, slice) = (code & 0x1f, matches!(code & 0x1f, 1 | 5));
            (matches!(kind, 6..=9) || slice && next & 0x80 != 0, slice, slice)
        }
        Codec::Hevc => {
            let (kind, slice) = (code >> 1 & 0x3f, code >> 1 & 0x3f < 32);
            (matches!(kind, 32..=35 | 39), slice, slice)
        }
        _ => (true, true, true),
    }
}

/// Without a table the content has to say what it is.
fn sniff(id: u8, data: &[u8]) -> Codec {
    if id < 0xe0 {
        return if matches!(data, [0xff, b, ..] if b & 0xf6 == 0xf0) { Codec::Aac } else { Codec::MpegAudio };
    }
    let mut codes = data.windows(4).filter(|w| w[..3] == [0, 0, 1]).map(|w| w[3]);
    codes
        .find_map(|code| match code {
            0xb3 => Some(Codec::Mpeg2Video),
            0xb0 | 0x20..=0x26 | 0x28..=0x2f => Some(Codec::Mpeg4),
            0x09 | 0x27 | 0x47 | 0x67 => Some(Codec::H264),
            0x40 | 0x46 => Some(Codec::Hevc),
            _ => None,
        })
        .unwrap_or(Codec::Mpeg2Video)
}

/// The header in MPEG-1 (ISO 11172-1, 2.4.3.3): the time, how long before it to decode, and where the
/// content starts.
fn first_header(d: &[u8]) -> Option<PesHead> {
    let mut at = 6 + d.get(6..)?.iter().take(16).take_while(|&&b| b == 0xff).count();
    if d.get(at)? >> 6 == 1 {
        at += 2;
    }
    let time = |at: usize| d.get(at..at + 5).map(ts::time);
    match d.get(at)? >> 4 {
        2 => Some((Some(time(at)?), None, at + 5)),
        3 => {
            let (pts, dts) = (time(at)?, time(at + 5)?);
            Some((Some(pts), Some(pts.wrapping_sub(dts) % (1 << 33)).filter(|&a| a < 10 * 90_000), at + 10))
        }
        0 if d[at] == 0x0f => Some((None, None, at + 1)),
        _ => None,
    }
}

/// Uncompressed DVD audio. With more than 16 bits, two samples from each channel are stored together:
/// first the most significant part of all, and then the rest. Out come 16 or 24 bits in a row.
fn samples(d: &[u8], bits: u32, channels: usize) -> Vec<u8> {
    if bits == 16 {
        return d.to_vec();
    }
    let count = 2 * channels;
    let extra = if bits == 24 { count } else { channels };
    let mut out = Vec::with_capacity(d.len());
    for group in d.chunks_exact(2 * count + extra) {
        let (high, low) = group.split_at(2 * count);
        for (n, high) in high.chunks_exact(2).enumerate() {
            let low = match bits {
                24 => low[n],
                _ if n % 2 == 0 => low[n / 2] & 0xf0,
                _ => low[n / 2] << 4,
            };
            out.extend([high[0], high[1], low]);
        }
    }
    out
}

impl Demuxer for PsDemuxer {
    fn push(&mut self, data: &[u8]) {
        self.read = self.read.saturating_add(data.len());
        self.buffer.extend_from_slice(data);
        self.process(false);
    }

    fn finish(&mut self) {
        self.process(true);
        for (track, mut joined) in std::mem::take(&mut self.joined) {
            if joined.body {
                let end = joined.data.len();
                self.cut(track, &mut joined, end);
            }
        }
    }

    fn next_packet(&mut self) -> Option<Packet> {
        if self.ready { self.out.pop_front() } else { None }
    }

    fn tracks(&self) -> &[Track] {
        if self.ready { &self.tracks } else { &[] }
    }

    fn discontinuity(&mut self) {
        self.buffer.clear();
        self.strayed = 0;
        self.lose();
        self.losses -= 1;
    }
}
