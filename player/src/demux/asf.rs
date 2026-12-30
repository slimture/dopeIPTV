//! ASF, which .wmv and .wma are stored in, following Microsoft's public description ("Advanced
//! Systems Format Specification", 1.20.3).
//!
//! After the header come packets that are all equally long, so reading can start at any of them. Each
//! packet says when it is sent, and when its contents are to be played. `ts_file` seeks using the
//! times, so the index at the end of the file is not needed.
use super::order::Order;
use super::ts_file::Unindexed;
use super::windows::{Bitmap, Wave, u16_at, u32_at};
use super::{Chapter, Codec, Demuxer, Packet, Track, VideoInfo};
use std::collections::VecDeque;
use std::sync::Arc;

type Guid = [u8; 16];
const HEADER: Guid = guid(0x75b2_2630, 0x668e, 0x11cf, 0xa6d9_00aa_0062_ce6c);
const DATA: Guid = guid(0x75b2_2636, 0x668e, 0x11cf, 0xa6d9_00aa_0062_ce6c);
const FILE: Guid = guid(0x8cab_dca1, 0xa947, 0x11cf, 0x8ee4_00c0_0c20_5365);
const STREAM: Guid = guid(0xb7dc_0791, 0xa9b7, 0x11cf, 0x8ee6_00c0_0c20_5365);
const EXTENSION: Guid = guid(0x5fbf_03b5, 0xa92e, 0x11cf, 0x8ee3_00c0_0c20_5365);
const MORE_STREAM: Guid = guid(0x14e6_a5cb, 0xc672, 0x4332, 0x8399_a969_5206_5b5a);
const LANGUAGES: Guid = guid(0x7c43_46a9, 0xefe0, 0x4bfc, 0xb229_393e_de41_5c85);
const METADATA: Guid = guid(0xc5f8_cbea, 0x5baf, 0x4877, 0x8467_aa8c_44fa_4cca);
const RATES: Guid = guid(0x7bf8_75ce, 0x468d, 0x11d1, 0x8d82_0060_97c9_a2b2);
const MARKERS: Guid = guid(0xf487_cd01, 0xa951, 0x11cf, 0x8ee6_00c0_0c20_5365);
const LOCKED: [Guid; 2] = [guid(0x2211_b3fb, 0xbd23, 0x11d2, 0xb4b7_00a0_c955_fc6e), guid(0x298a_e614, 0x2622, 0x4c17, 0xb935_dae0_7ee9_289c)];
const SOUND: Guid = guid(0xf869_9e40, 0x5b4d, 0x11cf, 0xa8fd_0080_5f5c_442b);
const PICTURE: Guid = guid(0xbc19_efc0, 0x5b4d, 0x11cf, 0xa8fd_0080_5f5c_442b);
const SPREAD: Guid = guid(0xbfc3_cd50, 0x618f, 0x11cf, 0x8bb2_00aa_00b4_e220);

/// Larger than this is a broken length.
const MOST_HEADER: u64 = 16 << 20;
const MOST_OBJECT: usize = 32 << 20;
/// Unfinished pieces in all streams together.
const MOST_HALF: usize = 64 << 20;
/// The header of each object in the file, and of the object with the packets.
const HEAD: usize = 24;
const DATA_HEAD: usize = 50;

/// From the way they are written in the description to the way they are stored in the file.
const fn guid(a: u32, b: u16, c: u16, d: u64) -> Guid {
    let (a, b, c, d) = (a.to_le_bytes(), b.to_le_bytes(), c.to_le_bytes(), d.to_be_bytes());
    [a[0], a[1], a[2], a[3], b[0], b[1], c[0], c[1], d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7]]
}

fn u64_at(d: &[u8], at: usize) -> Option<u64> {
    Some(u64::from_le_bytes(*d.get(at..)?.first_chunk()?))
}

pub fn looks_like(data: &[u8]) -> bool {
    data.starts_with(&HEADER)
}

/// The objects in a list: name and content.
struct Objects<'a>(&'a [u8]);

impl<'a> Iterator for Objects<'a> {
    type Item = (Guid, &'a [u8]);

    fn next(&mut self) -> Option<Self::Item> {
        let name = *self.0.first_chunk()?;
        let size = usize::try_from(u64_at(self.0, 16)?).ok().filter(|&s| s >= HEAD)?;
        let end = size.min(self.0.len());
        let content = &self.0[HEAD..end];
        self.0 = &self.0[end..];
        Some((name, content))
    }
}

fn text(d: &[u8]) -> String {
    let wide: Vec<u16> = d.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).take_while(|&c| c != 0).collect();
    String::from_utf16_lossy(&wide)
}

/// Reads small numbers in sequence.
struct Fields<'a>(&'a [u8]);

impl<'a> Fields<'a> {
    fn take(&mut self, count: usize) -> Option<&'a [u8]> {
        let (now, rest) = self.0.split_at_checked(count)?;
        self.0 = rest;
        Some(now)
    }

    /// A number with as many bytes as two bits say: none, one, two or four.
    fn sized(&mut self, kind: u8) -> Option<u32> {
        let bytes = self.take([0, 1, 2, 4][usize::from(kind & 3)])?;
        Some(bytes.iter().rev().fold(0, |v, &b| v << 8 | u32::from(b)))
    }
}

/// What the header says about a stream.
#[derive(Clone)]
struct Stream {
    id: u32,
    rate: u32,
    language: Option<usize>,
    /// The shape of the picture, as two numbers.
    shape: (u32, u32),
    /// How many packets the audio is spread over, their length and that of the pieces.
    spread: (usize, usize, usize),
    frame: u64,
}

/// What has arrived of the stream, and belongs to the position in the file.
struct Lane {
    id: u32,
    /// The number, time and length of what is on its way, and what has arrived.
    object: Option<(u32, u64, usize)>,
    data: Vec<u8>,
    key: bool,
    lost: bool,
    order: Order,
}

/// Everything stated in the header. Shared by those reading different positions.
#[derive(Default)]
struct Head {
    tracks: Vec<Track>,
    streams: Vec<Stream>,
    chapters: Vec<Chapter>,
    /// The length of the packets, and in milliseconds how much has been added to all times. It is not
    /// subtracted, because a little audio may be before zero.
    size: usize,
    early: u64,
    /// Where in the file the packets start, and end if that is known.
    from: u64,
    to: Option<u64>,
    error: Option<String>,
}

#[derive(Default)]
pub struct AsfDemuxer {
    buffer: Vec<u8>,
    /// Where in the file the buffer starts, when that is known.
    offset: Option<u64>,
    head: Option<Arc<Head>>,
    lanes: Vec<Lane>,
    /// Searching for the next packet, because nobody knows where in the file we are.
    searching: bool,
    broken: Option<String>,
    out: VecDeque<Packet>,
    pub losses: u64,
}

impl Unindexed for AsfDemuxer {
    fn fork(&self) -> Self {
        let mut new = Self { head: self.head.clone(), searching: true, ..Self::default() };
        new.begin();
        new
    }

    fn at(&mut self, offset: u64) {
        (self.offset, self.searching) = (Some(offset), false);
    }
}

impl AsfDemuxer {
    pub fn new() -> Self {
        Self { offset: Some(0), ..Self::default() }
    }

    fn begin(&mut self) {
        let Some(head) = &self.head else { return };
        let lane = |t: &Track| Lane { id: t.id, object: None, data: Vec::new(), key: false, lost: false, order: Order::new(t.codec, &t.private) };
        self.lanes = head.tracks.iter().map(lane).collect();
    }

    /// False when more data is needed.
    fn header(&mut self) -> bool {
        let data = &self.buffer;
        let Some(size) = u64_at(data, 16) else { return false };
        if !looks_like(data) || !(30..=MOST_HEADER).contains(&size) {
            self.broken = Some("The file is broken: the header can't be read".into());
            self.buffer.clear();
            return false;
        }
        let size = size as usize;
        if data.len() < size + DATA_HEAD {
            return false;
        }
        let mut head = parse(&data[30..size]);
        // The packets are in the next object. The length is zero in a live stream.
        let long = u64_at(data, size + 16).filter(|_| data[size..].starts_with(&DATA)).unwrap_or(0);
        head.from = (size + DATA_HEAD) as u64;
        head.to = (long > DATA_HEAD as u64).then(|| (size as u64).saturating_add(long));
        if head.size == 0 {
            self.broken = Some("The file is broken: the packets have no length".into());
        }
        self.buffer.drain(..size + DATA_HEAD);
        self.offset = self.offset.map(|o| o + (size + DATA_HEAD) as u64);
        self.head = Some(Arc::new(head));
        self.begin();
        true
    }

    fn process(&mut self) {
        if self.broken.is_some() {
            return self.buffer.clear();
        }
        if self.head.is_none() && !self.header() {
            return;
        }
        let Some(head) = self.head.clone().filter(|h| h.size > 0) else { return };
        let buffer = std::mem::take(&mut self.buffer);
        let mut at = 0usize;
        loop {
            if let Some(offset) = self.offset.map(|o| o + at as u64) {
                // We know where we are: on to the next whole packet.
                let wrong = if offset < head.from { head.from - offset } else { (head.size as u64 - (offset - head.from) % head.size as u64) % head.size as u64 };
                at = at.saturating_add(wrong as usize);
                if head.to.is_some_and(|to| offset + wrong + head.size as u64 > to) {
                    at = buffer.len(); // The index at the end of the file.
                }
            } else if self.searching {
                let starts = |n: usize| matches!(buffer.get(n..n + 3), Some([0x82, 0, 0]));
                match (at..buffer.len()).find(|&n| starts(n) && starts(n + head.size)) {
                    Some(n) => (at, self.searching) = (n, false),
                    None => {
                        at = buffer.len().saturating_sub(head.size + 3).max(at);
                        break;
                    }
                }
            }
            let Some(packet) = buffer.get(at..at + head.size) else { break };
            if self.packet(&head, packet).is_none() {
                self.losses += 1;
                self.lanes.iter_mut().for_each(|l| l.lost = true);
                self.searching = self.offset.is_none();
            }
            at += head.size;
        }
        let used = at.min(buffer.len());
        self.offset = self.offset.map(|o| o + used as u64);
        self.buffer = buffer[used..].to_vec();
    }

    /// One packet, with one or more pieces from one or more streams.
    fn packet(&mut self, head: &Head, d: &[u8]) -> Option<()> {
        let mut f = Fields(d);
        let mut flags = f.take(1)?[0];
        if flags & 0x80 != 0 {
            f.take(usize::from(flags & 15))?;
            flags = f.take(1)?[0];
        }
        let sizes = f.take(1)?[0];
        let length = f.sized(flags >> 5)? as usize;
        f.sized(flags >> 1)?;
        let padding = f.sized(flags >> 3)? as usize;
        let _sent = f.sized(3)?;
        f.take(2)?;
        // A short packet is padded to the full length.
        let used = d.len() - f.0.len();
        let end = if (used..d.len()).contains(&length) { length } else { d.len() };
        f.0 = d.get(used..end.checked_sub(padding)?)?;
        if flags & 1 == 0 {
            return self.payload(head, &mut f, sizes, None);
        }
        let many = f.take(1)?[0];
        for _ in 0..many & 63 {
            self.payload(head, &mut f, sizes, Some(many >> 6))?;
        }
        Some(())
    }

    fn payload(&mut self, head: &Head, f: &mut Fields, sizes: u8, length: Option<u8>) -> Option<()> {
        let id = f.take(1)?[0];
        let (key, id) = (id & 0x80 != 0, u32::from(id & 0x7f));
        let number = f.sized(sizes >> 4)?;
        let offset = f.sized(sizes >> 2)?;
        let more = f.sized(sizes)? as usize;
        let extra = f.take(more)?;
        let size = match length {
            Some(kind) => f.sized(kind)? as usize,
            None => f.0.len(),
        };
        let mut data = f.take(size)?;
        let Some(at) = self.lanes.iter().position(|l| l.id == id) else { return Some(()) };
        if more == 1 {
            // Several small ones in the same piece: the position is the time, and after it comes the step.
            let mut time = u64::from(offset);
            while let Some((&size, rest)) = data.split_first() {
                let (one, rest) = rest.split_at_checked(size.into())?;
                data = rest;
                self.lanes[at].object = None;
                self.give(head, at, time, key, one.to_vec());
                time += u64::from(extra[0]);
            }
            return Some(());
        }
        let (whole, time) = (u32_at(extra, 0)? as usize, u64::from(u32_at(extra, 4)?));
        if whole > MOST_OBJECT {
            return None;
        }
        let half: usize = self.lanes.iter().map(|l| l.data.len()).sum();
        let lane = &mut self.lanes[at];
        if half + data.len() > MOST_HALF {
            lane.lost = true;
            lane.object = None;
            lane.data = Vec::new();
            return Some(());
        }
        if offset == 0 {
            // If the previous one never ended it is lost.
            lane.lost |= lane.object.is_some();
            (lane.object, lane.key) = (Some((number, time, whole)), key);
            lane.data.clear();
        } else if lane.object != Some((number, time, whole)) || lane.data.len() != offset as usize {
            lane.lost |= lane.object.take().is_some() || !lane.data.is_empty();
            lane.data.clear();
            return Some(());
        }
        lane.data.extend_from_slice(data);
        if lane.data.len() >= whole {
            lane.object = None;
            let (data, key) = (std::mem::take(&mut lane.data), lane.key);
            self.give(head, at, time, key, data);
        }
        Some(())
    }

    fn give(&mut self, head: &Head, at: usize, time: u64, keyframe: bool, mut data: Vec<u8>) {
        let (stream, lane) = (&head.streams[at], &mut self.lanes[at]);
        if data.is_empty() {
            return;
        }
        let (span, long, chunk) = stream.spread;
        if span > 1 && data.len() == span * long {
            // The pieces of audio are stored crosswise, so that a lost packet only gives small gaps.
            let across = long / chunk;
            data = (0..data.len() / chunk).flat_map(|n| data[(n / span + n % span * across) * chunk..][..chunk].to_vec()).collect();
        }
        let video = head.tracks[at].codec.is_video() || head.tracks[at].video.is_some();
        let packet = Packet {
            track: lane.id, pts: Some(time * 90), keyframe: keyframe || !video,
            discontinuity: std::mem::take(&mut lane.lost), data, ..Packet::default()
        };
        if !video {
            return self.out.push_back(packet);
        }
        lane.order.push(packet, stream.frame);
        self.out.extend(std::iter::from_fn(|| lane.order.next()));
    }
}

/// Everything in the header that is useful to us.
fn parse(data: &[u8]) -> Head {
    let mut head = Head::default();
    let mut languages = Vec::new();
    let mut more: Vec<Stream> = Vec::new();
    let mut rates = Vec::new();
    let mut queue: VecDeque<(Guid, &[u8])> = Objects(data).collect();
    while let Some((name, d)) = queue.pop_front() {
        let _ = match name {
            FILE => file(&mut head, d),
            STREAM => stream(&mut head, d),
            EXTENSION => d.get(22..).map(|d| queue.extend(Objects(d))),
            MORE_STREAM => properties(d).map(|(s, inside)| {
                more.push(s);
                queue.extend(Objects(inside));
            }),
            LANGUAGES => {
                let mut f = Fields(d.get(2..).unwrap_or(&[]));
                languages.extend(std::iter::from_fn(|| f.sized(1).and_then(|n| f.take(n as usize)).map(text)));
                Some(())
            }
            METADATA => {
                shapes(&mut more, d);
                Some(())
            }
            RATES => {
                rates.extend(d.get(2..).unwrap_or(&[]).chunks_exact(6).filter_map(|c| Some((u16_at(c, 0)? & 0x7f, u32_at(c, 2)?))));
                Some(())
            }
            MARKERS => markers(&mut head, d),
            _ if LOCKED.contains(&name) => {
                head.error = Some("The file is locked with Windows Media DRM".into());
                Some(())
            }
            _ => Some(()),
        };
    }
    for (track, stream) in head.tracks.iter_mut().zip(&mut head.streams) {
        for told in more.iter().filter(|m| m.id == stream.id) {
            stream.rate = stream.rate.max(told.rate);
            stream.language = stream.language.or(told.language);
            stream.frame = stream.frame.max(told.frame);
            stream.shape = if told.shape.0 > 0 { told.shape } else { stream.shape };
        }
        stream.rate = rates.iter().filter(|r| r.0 == stream.id).fold(stream.rate, |a, r| a.max(r.1));
        track.language = stream.language.and_then(|n| languages.get(n).cloned()).filter(|l| !l.is_empty());
        if let (Some(video), (w, h)) = (&mut track.video, stream.shape)
            && w > 0
            && h > 0
            && w != h
        {
            let wide = u64::from(video.width) * u64::from(w) / u64::from(h);
            video.display = (u32::try_from(wide).unwrap_or(video.width).max(1), video.height);
        }
        if stream.frame > 0 {
            track.frame_duration = Some(stream.frame * 100_000 / 9);
        }
    }
    // The same film can be stored in several qualities: the best one counts.
    for video in [true, false] {
        let of = |t: &Track| if video { t.video.is_some() } else { t.audio.is_some() };
        let best = head.tracks.iter().zip(&head.streams).filter(|(t, _)| of(t)).max_by_key(|(_, s)| (s.rate, std::cmp::Reverse(s.id))).map(|(t, _)| t.id);
        head.tracks.iter_mut().filter(|t| of(t)).for_each(|t| t.default = Some(t.id) == best);
    }
    let early = head.early * 90;
    head.chapters.iter_mut().for_each(|c| c.start = c.start.saturating_sub(early));
    head
}

fn file(head: &mut Head, d: &[u8]) -> Option<()> {
    head.early = u64_at(d, 56)?.min(1 << 32);
    let (least, most) = (u32_at(d, 68)?, u32_at(d, 72)?);
    head.size = least.max(most) as usize;
    if head.size > 1 << 20 {
        head.size = 0;
    }
    Some(())
}

fn stream(head: &mut Head, d: &[u8]) -> Option<()> {
    let (kind, repair): (Guid, Guid) = (*d.first_chunk()?, *d.get(16..)?.first_chunk()?);
    let (size, extra, flags) = (u32_at(d, 40)? as usize, u32_at(d, 44)? as usize, u16_at(d, 48)?);
    let own = d.get(54..)?;
    let (own, rest) = own.split_at(size.min(own.len()));
    let id = flags & 0x7f;
    if head.streams.iter().any(|s| s.id == id) {
        return None;
    }
    let mut track = Track::new(id, Codec::Unknown(0));
    let mut new = Stream { id, rate: 0, language: None, shape: (0, 0), spread: (1, 0, 0), frame: 0 };
    if kind == PICTURE {
        let b = Bitmap::parse(own.get(11..)?)?;
        track.video = (b.width > 0 && b.height > 0).then_some(VideoInfo { width: b.width, height: b.height, display: (b.width, b.height) });
        track.codec_id = b.name.escape_ascii().to_string();
        (track.codec, track.private) = (b.codec, b.private);
    } else if kind == SOUND {
        let w = Wave::parse(own)?;
        track.codec_id = format!("0x{:04x}", w.tag);
        (track.codec, track.private, track.audio) = (w.codec, w.private, Some(w.info));
        new.rate = u32_at(own, 8)?.saturating_mul(8);
        if repair == SPREAD && let Some(told) = rest.get(..extra.min(rest.len())).filter(|r| r.len() >= 5) {
            let (span, long, chunk) = (usize::from(told[0]), u16_at(told, 1)? as usize, u16_at(told, 3)? as usize);
            if span > 1 && chunk > 0 && long >= chunk && long.is_multiple_of(chunk) {
                new.spread = (span, long, chunk);
            }
        }
    }
    if flags & 0x8000 != 0 {
        track.codec = Codec::Unknown(0);
        track.codec_id += " (krypterat)";
    }
    let at = head.streams.partition_point(|s| s.id < id);
    head.streams.insert(at, new);
    head.tracks.insert(at, track);
    Some(())
}

/// More about a stream, and sometimes the whole description of it.
fn properties(d: &[u8]) -> Option<(Stream, &[u8])> {
    let id = u16_at(d, 48)?;
    let mut new = Stream { id, rate: u32_at(d, 16)?, language: Some(u16_at(d, 50)? as usize), shape: (0, 0), spread: (1, 0, 0), frame: 0 };
    // Only reasonable frame rates.
    new.frame = u64_at(d, 52).map(|t| t.saturating_mul(9) / 1000).filter(|t| (90_000 / 300..90_000 * 10).contains(t)).unwrap_or(0);
    let (names, systems) = (u16_at(d, 60)?, u16_at(d, 62)?);
    let mut f = Fields(&d[64..]);
    for _ in 0..names {
        f.take(2)?;
        let size = f.sized(2)?;
        f.take(size as usize)?;
    }
    for _ in 0..systems {
        f.take(18)?;
        let size = f.sized(3)?;
        f.take(size as usize)?;
    }
    Some((new, f.0))
}

/// The shape of the picture, which is stored among other named entries.
fn shapes(streams: &mut Vec<Stream>, d: &[u8]) -> Option<()> {
    let mut f = Fields(d.get(2..)?);
    loop {
        let start = f.take(12)?;
        let (id, name, value) = (u16_at(start, 2)?, u16_at(start, 4)? as usize, u32_at(start, 8)? as usize);
        let name = text(f.take(name)?);
        let value = f.take(value)?.iter().take(4).rev().fold(0u32, |v, &b| v << 8 | u32::from(b));
        let axis = match &name[..] {
            "AspectRatioX" => 0,
            "AspectRatioY" => 1,
            _ => continue,
        };
        let at = streams.iter().position(|s| s.id == id).unwrap_or_else(|| {
            streams.push(Stream { id, rate: 0, language: None, shape: (0, 0), spread: (1, 0, 0), frame: 0 });
            streams.len() - 1
        });
        if axis == 0 { streams[at].shape.0 = value } else { streams[at].shape.1 = value }
    }
}

fn markers(head: &mut Head, d: &[u8]) -> Option<()> {
    let count = u32_at(d, 16)? as usize;
    let mut f = Fields(d.get(22..)?);
    let name = f.sized(2)?;
    f.take(name as usize)?;
    for _ in 0..count.min(super::chapters::MOST) {
        let start = f.take(30)?;
        // The time is in 100 ns, and after it comes the text with two bytes per character.
        let time = u64_at(start, 8)? * 9 / 1000;
        let title = text(f.take((u32_at(start, 26)? as usize).checked_mul(2)?)?);
        head.chapters.push(Chapter { start: time, end: None, title: Some(title).filter(|t| !t.is_empty()) });
    }
    Some(())
}

impl Demuxer for AsfDemuxer {
    fn push(&mut self, data: &[u8]) {
        self.buffer.extend_from_slice(data);
        self.process();
    }

    fn finish(&mut self) {
        // The last packet can be cut off.
        if let Some(size) = self.head.as_ref().map(|h| h.size).filter(|&s| !self.buffer.is_empty() && self.buffer.len() < s) {
            let empty = vec![0; size - self.buffer.len()];
            self.push(&empty);
        }
        for lane in &mut self.lanes {
            lane.order.finish();
            self.out.extend(std::iter::from_fn(|| lane.order.next()));
        }
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.out.pop_front()
    }

    fn tracks(&self) -> &[Track] {
        self.head.as_ref().map_or(&[], |h| &h.tracks)
    }

    fn chapters(&self) -> &[Chapter] {
        self.head.as_ref().map_or(&[], |h| &h.chapters)
    }

    fn error(&self) -> Option<&str> {
        self.broken.as_deref().or(self.head.as_ref()?.error.as_deref())
    }

    fn discontinuity(&mut self) {
        self.buffer.clear();
        (self.offset, self.searching) = (None, true);
        for lane in &mut self.lanes {
            (lane.object, lane.lost) = (None, true);
            lane.data.clear();
            lane.order.reset();
        }
    }
}
