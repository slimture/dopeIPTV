//! Matroska and WebM (RFC 9559), the format many film files are in.
//!
//! Times: the clock of the file usually runs in milliseconds, and one millisecond is exactly 90 steps
//! in our clock of 90 kHz. Then nothing is lost, and pace and clock are shared with TS. If the clock
//! of the file is finer, everything is computed in nanoseconds and rounded once per packet: at most
//! 5.6 microseconds of error, which never grows. What must be exact is `trim_start` and `trim_end`,
//! and they are in nanoseconds.
use super::order::Order;
use super::{Chapter, Demuxer, Lock, Packet, Tags, Track};
use block::Encoding;
use ebml::{Bad, Elements, int, uint, vint};
use seek::Seeking;
use std::collections::VecDeque;
use std::sync::Arc;

mod block;
pub(super) mod ebml;
mod header;
pub(crate) use header::NAMELESS;
mod seek;

const EBML: u32 = 0x1a45_dfa3;
const SEGMENT: u32 = 0x1853_8067;
const SEEK_HEAD: u32 = 0x114d_9b74;
const INFO: u32 = 0x1549_a966;
const TRACKS: u32 = 0x1654_ae6b;
const CLUSTER: u32 = 0x1f43_b675;
const CUES: u32 = 0x1c53_bb6b;
const CHAPTERS: u32 = 0x1043_a770;
const TAGS: u32 = 0x1254_c367;
const ATTACHMENTS: u32 = 0x1941_a469;
const VOID: u32 = 0xec;
const CRC: u32 = 0xbf;
const TIMESTAMP: u32 = 0xe7;
const SIMPLE_BLOCK: u32 = 0xa3;
const BLOCK_GROUP: u32 = 0xa0;

/// Larger than this is not a frame, but a broken length.
const MAX_BLOCK: usize = 64 << 20;
const MAX_HEADER: usize = 16 << 20;
/// Unknown elements larger than this are probably garbage.
const MAX_UNKNOWN: u64 = 1 << 20;
/// This much is needed to decide whether a cluster is genuine.
const LOOK_AHEAD: usize = 16;

/// Nanoseconds to 90 kHz, to the nearest step.
fn to_ticks(ns: i64) -> i64 {
    ((i128::from(ns) * 9 + 50_000).div_euclid(100_000)) as i64
}

fn clamp(ns: i128) -> i64 {
    ns.clamp(i64::MIN.into(), i64::MAX.into()) as i64
}

struct Stream {
    id: u32,
    /// Pictures from Windows, which get their times here.
    order: Option<Order>,
    /// 1 is picture, 2 is audio.
    kind: u64,
    default: bool,
    readable: bool,
    encodings: Vec<Encoding>,
    /// Lines at the start of each packet that are not text.
    extra_lines: usize,
    webvtt: bool,
    frame_duration: Option<u64>,
    delay: i64,
    scale: f64,
    lost: bool,
    started: bool,
    /// After a seek: wait for a key frame from this time.
    gate: Option<i64>,
}

struct Cluster {
    offset: u64,
    /// Missing when the length is unknown, as in live streams.
    end: Option<u64>,
    /// In the steps of the file.
    time: Option<u64>,
}

/// Reads a stream or a file. This is how to seek in a file:
///
/// 1. Call `seek`.
/// 2. Ask `jump` before each read. If it gives a position, the next `push` must start there. There
///   can be several jumps before the right place is found.
/// 3. At the end of the file, or when the position is beyond it: call `finish` and ask `jump` once
///   more before you give up.
#[derive(Default)]
pub struct MkvDemuxer {
    buffer: Vec<u8>,
    /// This much of `buffer` has already been read.
    start: usize,
    /// Where in the file `buffer[start]` is.
    position: u64,
    skip: u64,
    /// Searching for the next cluster, after an error or a jump.
    searching: bool,
    segment: Option<u64>,
    segment_end: Option<u64>,
    /// Nanoseconds per step.
    scale: u64,
    cluster: Option<Cluster>,
    tracks: Vec<Track>,
    streams: Vec<Stream>,
    out: VecDeque<Packet>,
    /// This much is in `out`, since it was empty.
    waiting: usize,
    seeking: Seeking,
    /// The length of the whole file in 90 kHz, when it is stated in the file.
    pub duration: Option<u64>,
    pub chapters: Vec<Chapter>,
    tags: Option<Arc<Tags>>,
    /// Bytes skipped to find the way back after errors.
    pub skipped: u64,
    /// Places where something was broken.
    pub losses: u64,
}

impl MkvDemuxer {
    pub fn new() -> Self {
        Self { scale: 1_000_000, ..Self::default() }
    }

    fn data(&self) -> &[u8] {
        &self.buffer[self.start..]
    }

    fn consume(&mut self, count: usize) {
        self.start += count;
        self.position += count as u64;
    }

    fn process(&mut self) {
        while self.seeking.jump.is_none() && self.step() {}
        if self.start * 2 >= self.buffer.len() {
            self.buffer.drain(..self.start);
            self.start = 0;
        }
    }

    /// False when more data is needed.
    fn step(&mut self) -> bool {
        if self.skip > 0 {
            let count = self.skip.min(self.data().len() as u64);
            self.consume(count as usize);
            self.skip -= count;
            return self.skip == 0;
        }
        if self.searching {
            return self.search();
        }
        if self.cluster.as_ref().and_then(|c| c.end).is_some_and(|end| self.position >= end) {
            self.cluster = None;
        }
        let head = match ebml::id(self.data()) {
            Ok(None) => return false,
            Err(Bad) => None,
            Ok(Some((id, a))) => match vint(&self.data()[a..]) {
                Ok(None) => return false,
                Err(Bad) => None,
                Ok(Some((size, b))) => Some((id, a + b, size)),
            },
        };
        if self.wrong_landing(head.map(|h| h.0)) {
            return true;
        }
        match head {
            Some((id, header, size)) => self.element(id, header, size),
            None => self.lose(),
        }
    }

    fn element(&mut self, id: u32, header: usize, size: Option<u64>) -> bool {
        let content = self.position + header as u64;
        let end = size.map(|s| content.saturating_add(s));
        match id {
            SEGMENT => {
                self.segment = Some(content);
                self.segment_end = end;
                self.consume(header);
                return true;
            }
            CLUSTER => {
                // A length that goes outside the segment is wrong: read it as unknown.
                let end = end.filter(|&e| !self.outside(e));
                self.cluster = Some(Cluster { offset: self.position, end, time: None });
                let offset = self.position;
                self.consume(header);
                self.cluster_found(offset);
                return true;
            }
            _ => {}
        }
        // Only segments and clusters may have unknown length.
        let (Some(size), Some(end)) = (size, end) else { return self.lose() };
        let limit = match id {
            EBML => 4096,
            TIMESTAMP => 8,
            INFO | TRACKS | SEEK_HEAD | CHAPTERS => MAX_HEADER as u64,
            SIMPLE_BLOCK | BLOCK_GROUP | CUES => MAX_BLOCK as u64,
            ATTACHMENTS => u64::MAX,
            TAGS | VOID => MAX_BLOCK as u64,
            _ => MAX_UNKNOWN,
        };
        let top = matches!(id, EBML | INFO | TRACKS | SEEK_HEAD | CHAPTERS | CUES | TAGS | ATTACHMENTS);
        if top {
            // If any of these comes the cluster has ended, whatever its length says.
            self.cluster = None;
        }
        let cluster_end = self.cluster.as_ref().and_then(|c| c.end);
        if size > limit || cluster_end.is_some_and(|e| end > e) || id != EBML && self.outside(end) {
            return self.lose();
        }
        let wanted = match id {
            EBML | INFO | TRACKS | SEEK_HEAD | CHAPTERS | CUES => true,
            TAGS => size <= MAX_UNKNOWN,
            TIMESTAMP | SIMPLE_BLOCK | BLOCK_GROUP => self.cluster.is_some(),
            _ => false,
        };
        if !wanted {
            self.consume(header);
            self.skip = size;
            return true;
        }
        if id == EBML && self.seeking.active() {
            // Here the next file starts: the one we are searching in has ended.
            self.end_reached();
            return true;
        }
        let total = header + size as usize;
        if self.data().len() < total {
            return false;
        }
        // Lent out while the content is read, without being copied.
        let buffer = std::mem::take(&mut self.buffer);
        let data = &buffer[self.start + header..self.start + total];
        self.consume(total);
        match id {
            EBML => self.new_file(),
            INFO => {
                let info = header::info(data);
                self.scale = info.scale;
                self.duration = info.duration;
                if let Some(title) = info.title {
                    self.tag(|tags| tags.add("TITLE", &title));
                }
            }
            // They can be repeated in a live stream, but are then the same.
            TRACKS if self.tracks.is_empty() => (self.tracks, self.streams) = header::tracks(data),
            SEEK_HEAD => self.seek_head(data),
            CHAPTERS => self.chapters = header::chapters(data),
            CUES => self.cues(data),
            TAGS => self.tag(|tags| tags.matroska(data)),
            TIMESTAMP => self.cluster_time(uint(data).unwrap_or(0)),
            SIMPLE_BLOCK => self.block(data, None),
            BLOCK_GROUP => self.group(data),
            _ => {}
        }
        // A jump has already emptied the buffer.
        if self.seeking.jump.is_none() {
            self.buffer = buffer;
        }
        true
    }

    fn tag(&mut self, add: impl FnOnce(&mut Tags)) {
        let mut tags = self.tags.as_deref().cloned().unwrap_or_default();
        add(&mut tags);
        if self.tags.as_deref().is_none_or(|old| *old != tags) && !tags.is_empty() {
            self.tags = Some(Arc::new(tags));
        }
    }

    /// Is the end outside the segment, although the start is not?
    fn outside(&self, end: u64) -> bool {
        self.segment_end.is_some_and(|s| self.position < s && end > s)
    }

    /// A new file can start in the middle of the stream, for example when a broadcast restarts.
    fn new_file(&mut self) {
        self.segment = None;
        self.segment_end = None;
        self.scale = 1_000_000;
        self.tracks.clear();
        self.streams.clear();
        self.duration = None;
        self.chapters.clear();
        self.tags = None;
        self.forget_index();
    }

    fn lose(&mut self) -> bool {
        self.losses += 1;
        self.skipped += 1;
        self.consume(1);
        self.start_search();
        self.lose_all();
        true
    }

    fn lose_all(&mut self) {
        self.streams.iter_mut().for_each(|s| s.lost = true);
    }

    /// Hands out the pictures that waited for a later one.
    fn flush_order(&mut self) {
        for order in self.streams.iter_mut().filter_map(|s| s.order.as_mut()) {
            order.finish();
            self.out.extend(std::iter::from_fn(|| order.next()));
        }
    }

    fn start_search(&mut self) {
        self.cluster = None;
        self.searching = true;
    }

    fn search(&mut self) -> bool {
        let data = self.data();
        let found = data.windows(4).position(|w| {
            w[0] == 0x1f && w == CLUSTER.to_be_bytes() || w[0] == 0x1a && w == EBML.to_be_bytes()
        });
        let Some(at) = found else {
            let count = data.len().saturating_sub(3);
            self.pass(count);
            return false;
        };
        let Some(candidate) = data.get(at..at + LOOK_AHEAD) else {
            self.pass(at);
            return false;
        };
        if genuine(candidate) && (candidate[0] == 0x1f || !self.seeking.active()) {
            self.pass(at);
            self.searching = false;
        } else {
            self.pass(at + 1);
        }
        true
    }

    fn pass(&mut self, count: usize) {
        self.consume(count);
        if !self.seeking.active() {
            self.skipped += count as u64;
        }
    }

    fn group(&mut self, data: &[u8]) {
        let mut group = Group { keyframe: true, duration: None, padding: 0, settings: &[] };
        let mut block = None;
        for (id, d) in Elements(data) {
            match id {
                0xa1 => block = Some(d),
                0x9b => group.duration = uint(d),
                0xfb => group.keyframe = false,
                0x75a2 => group.padding = int(d).unwrap_or(0),
                0x75a1 => group.settings = block::addition(d),
                _ => {}
            }
        }
        match block {
            Some(block) => self.block(block, Some(group)),
            None => self.losses += 1,
        }
    }

    fn block(&mut self, data: &[u8], group: Option<Group<'_>>) {
        let Ok(Some((Some(number), n))) = vint(data) else {
            self.losses += 1;
            return self.lose_all();
        };
        let Some(at) = self.streams.iter().position(|s| u64::from(s.id) == number) else { return };
        let frames = match data[n..] {
            [a, b, flags, ref rest @ ..] => block::frames(rest, flags >> 1 & 3).map(|f| (a, b, flags, f)),
            _ => None,
        };
        let time = self.cluster.as_ref().and_then(|c| c.time);
        let (Some((a, b, flags, frames)), Some(time)) = (frames, time) else {
            self.losses += 1;
            self.streams[at].lost = true;
            return;
        };
        let stream = &self.streams[at];
        let scaled = |steps: i128| match stream.scale {
            1.0 => steps * i128::from(self.scale),
            scale => (steps as f64 * scale * self.scale as f64).round() as i128,
        };
        let relative = i16::from_be_bytes([a, b]);
        let raw = clamp(i128::from(time) * i128::from(self.scale) + scaled(relative.into()));
        let keyframe = group.as_ref().map_or(flags & 0x80 != 0, |g| g.keyframe);
        // The length is for the whole block.
        let duration = group.as_ref().and_then(|g| g.duration).map(|d| clamp(scaled(d.into())));
        if self.seeking.active() {
            return self.block_seen(at, to_ticks(raw), keyframe);
        }
        let end = duration.filter(|_| self.streams[at].kind == seek::TEXT).map(|d| to_ticks(raw.saturating_add(d)));
        if !self.seeking.wanted(self.cluster.as_ref().map_or(0, |c| c.offset), end) {
            return;
        }
        let stream = &mut self.streams[at];
        if !stream.readable || !stream.open(to_ticks(raw), keyframe) {
            return;
        }
        let count = frames.len() as i64;
        let (padding, added) = group.map_or((0, &[][..]), |g| (g.padding, g.settings));
        if self.out.is_empty() {
            self.waiting = 0;
        }
        // Packed blocks can become a thousand times larger, so all that are waiting share the space.
        let mut room = MAX_BLOCK.saturating_sub(self.waiting);
        for (n, frame) in frames.into_iter().enumerate() {
            let limit = room;
            let Some(mut data) = Encoding::undo(&stream.encodings, frame, limit) else {
                self.losses += 1;
                stream.lost = true;
                continue;
            };
            room = room.saturating_sub(data.len());
            self.waiting += data.len();
            // The positioning: line two in WebM, the first line next to the block in Matroska.
            let mut settings = Vec::new();
            for _ in 0..stream.extra_lines {
                let line = data.iter().position(|&b| b == b'\n').map_or(0, |n| n + 1);
                settings = data.drain(..line).collect();
            }
            if stream.webvtt && stream.extra_lines == 0 {
                settings = added.split(|&b| b == b'\n').next().unwrap_or(&[]).to_vec();
            }
            let n = n as i64;
            // Only the time of the first frame is in the block.
            let after = match (stream.frame_duration, duration) {
                _ if n == 0 => Some(0),
                (Some(one), _) => Some(i128::from(one) * i128::from(n)),
                (None, Some(all)) => Some(i128::from(all) * i128::from(n) / i128::from(count)),
                (None, None) => None,
            };
            let time = after.map(|a| clamp(i128::from(raw) + a - i128::from(stream.delay)));
            let discontinuity = std::mem::take(&mut stream.lost);
            // What is before zero must be decoded but never heard. It is said once: the following times are
            // rounded, and would remove slightly too much.
            let first = !std::mem::replace(&mut stream.started, true) || discontinuity;
            let mut trim_start = time.filter(|_| first).map_or(0, |t| t.min(0).unsigned_abs());
            if n == 0 {
                trim_start = trim_start.saturating_add(padding.min(0).unsigned_abs());
            }
            let length = duration.map(|d| (d / count) as u64).or(stream.frame_duration);
            let packet = Packet {
                track: stream.id,
                ahead: None,
                placed: false,
                pts: time.map(|t| to_ticks(t.max(0)) as u64),
                duration: length.map(|l| to_ticks(l.min(i64::MAX as u64) as i64) as u64),
                keyframe,
                trim_start,
                trim_end: if n == count - 1 { padding.max(0) as u64 } else { 0 },
                discontinuity,
                torn: false,
                lock: Lock::Same,
                data,
                settings,
                seal: None,
            };
            let Some(order) = &mut stream.order else {
                self.out.push_back(packet);
                continue;
            };
            order.push(packet, stream.frame_duration.map_or(0, |d| to_ticks(d as i64) as u64));
            self.out.extend(std::iter::from_fn(|| order.next()));
        }
    }
}

struct Group<'a> {
    keyframe: bool,
    duration: Option<u64>,
    /// Silence that has been padded: above zero at the end, below zero at the start.
    padding: i64,
    /// What is next to the block.
    settings: &'a [u8],
}

impl Stream {
    /// May the block be handed out, or is the track waiting for a key frame?
    fn open(&mut self, time: i64, keyframe: bool) -> bool {
        const GIVE_UP: i64 = 10 * 90_000;
        if let Some(gate) = self.gate {
            // If the index points at a picture that is not marked, it has to do.
            let good = keyframe && time + 1 >= gate || time == gate;
            if !good && time < gate.saturating_add(GIVE_UP) {
                return false;
            }
            self.gate = None;
        }
        true
    }
}

/// Four correct bytes can appear by chance: also look at what follows.
fn genuine(d: &[u8]) -> bool {
    let Ok(Some((size, n))) = vint(&d[4..]) else { return false };
    let Ok(Some((child, _))) = ebml::id(&d[4 + n..]) else { return false };
    if d[0] == 0x1a {
        return size.is_some_and(|s| s <= 4096)
            && matches!(child, 0x4286 | 0x42f7 | 0x42f2 | 0x42f3 | 0x4282 | 0x4287 | 0x4285 | CRC | VOID);
    }
    matches!(child, TIMESTAMP | CRC | VOID | 0xa7 | 0xab | 0x5854)
}

impl Demuxer for MkvDemuxer {
    fn push(&mut self, data: &[u8]) {
        if self.seeking.jump.is_some() {
            return; // This is from the wrong place.
        }
        self.buffer.extend_from_slice(data);
        self.process();
    }

    fn finish(&mut self) {
        if self.seeking.jump.is_none() {
            self.process();
            self.flush_order();
            self.end_reached();
        }
    }

    /// What comes now may be a new file, or only clusters when the head came by itself. An element that is half
    /// read must not swallow the beginning of it, and get the time of the old cluster.
    fn discontinuity(&mut self) {
        self.flush_order();
        self.buffer.clear();
        (self.start, self.skip) = (0, 0);
        // The positions are no longer those of the old file.
        self.segment_end = None;
        self.start_search();
        self.lose_all();
    }

    fn boundary(&mut self) {
        // The previous one ended too early.
        if !self.data().is_empty() || self.skip > 0 {
            self.losses += 1;
            self.discontinuity();
        }
        // The length of the previous file says nothing about the next segment.
        self.segment_end = None;
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.out.pop_front()
    }

    fn tracks(&self) -> &[Track] {
        &self.tracks
    }

    /// If the length is unknown, as in a live stream, there is no way to know.
    fn breaks_off(&self, last: u64) -> Option<(u64, Option<u64>)> {
        let end = self.position + self.data().len() as u64;
        self.segment_end.is_some_and(|s| end < s).then_some((last, self.duration))
    }

    fn chapters(&self) -> &[Chapter] {
        &self.chapters
    }

    fn tags(&self) -> Option<&Arc<Tags>> {
        self.tags.as_ref()
    }

    fn duration(&self) -> Option<u64> {
        self.duration
    }

    fn can_seek(&self) -> bool {
        true
    }

    fn seek(&mut self, time: u64, length: Option<u64>) {
        MkvDemuxer::seek(self, time, length);
    }

    fn jump(&mut self) -> Option<u64> {
        MkvDemuxer::jump(self)
    }

    /// The length is not written until the recording is finished.
    fn may_grow(&self) -> bool {
        self.segment.is_some() && self.segment_end.is_none()
    }

    fn rests(&mut self) -> bool {
        self.may_grow() && !self.tracks.is_empty() && self.seeking.jump.is_none() && self.seeking.is_idle()
    }

    /// How long it is in time is not stated anywhere.
    fn grown(&mut self, _length: u64, _tail: &[u8]) -> bool {
        true
    }
}
