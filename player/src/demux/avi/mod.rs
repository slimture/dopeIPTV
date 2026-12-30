//! AVI, with the OpenDML extension for files over one gigabyte.
//!
//! The file is a row of chunks with name and length, and they are played in the order they are
//! stored. None of them states its time: it is computed from how many have come before in the same
//! stream. The index is therefore only needed to jump forward, and is not fetched until then. If it
//! is missing, or points wrong, the file is read up to the target.
use super::order::Order;
use super::windows::{u16_at, u32_at};
use super::{Codec, Demuxer, Packet, Track};
use index::Index;
use std::collections::VecDeque;

mod apart;
mod header;
mod index;
mod seek;
mod text;

/// Larger than this is not a picture but a broken length.
const MOST: usize = 64 << 20;
const MOST_HEADER: usize = 16 << 20;

type Name = [u8; 4];

struct Stream {
    /// The time for one unit is `scale / rate` seconds.
    scale: u32,
    rate: u32,
    /// Units before the first one.
    first: u64,
    length: u64,
    /// Bytes per unit, when the audio is counted that way. Otherwise each chunk is at least one.
    size: u32,
    /// A chunk with uneven audio counts as as many frames as fit.
    block: u32,
    /// Units that have passed.
    count: u64,
    /// Hand out nothing before this unit.
    gate: u64,
    lost: bool,
    video: bool,
    /// The description that was in the first picture. It is needed again after a seek.
    head: Option<Vec<u8>>,
    order: Order,
    index: Index,
    /// The stream is a text file.
    texts: Option<text::Texts>,
}

impl Stream {
    /// In 90 kHz.
    fn time(&self, count: u64) -> u64 {
        let units = u128::from(self.first.saturating_add(count));
        (units * 90_000 * u128::from(self.scale) / u128::from(self.rate)) as u64
    }

    /// The unit heard or seen at that time.
    fn at(&self, time: u64) -> u64 {
        let units = (u128::from(time) + 1) * u128::from(self.rate) / (90_000 * u128::from(self.scale));
        (units as u64).saturating_sub(self.first)
    }

    fn units(&self, size: u32) -> u64 {
        match (self.size, self.video) {
            (_, true) => 1,
            // A block of just a few bytes is a sample, not a frame.
            (0, _) if self.block <= 4 => 1,
            (0, _) => u64::from(size.div_ceil(self.block)),
            (one, _) => u64::from(size / one),
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Mode {
    /// From here on the packets are handed out.
    Play,
    /// Fetches the index.
    Index { goal: u64 },
    /// Reads up to the target, because there is no index that far.
    Scan { goal: u64 },
    /// The next chunk should be the one the index promised.
    Land { goal: u64 },
    /// Fetches a text file located before the target.
    Text { goal: u64, stream: usize },
    /// Reads only this stream, up to the position. `fresh` until its first chunk is found.
    Run { stream: usize, end: u64, fresh: bool },
}

/// The jumps work as in `MkvDemuxer`.
pub struct AviDemuxer {
    buffer: Vec<u8>,
    /// This much of `buffer` has already been read.
    start: usize,
    /// Where in the file `buffer[start]` is.
    position: u64,
    skip: u64,
    /// Searching for the next chunk, after an error.
    searching: bool,
    streams: Vec<Stream>,
    tracks: Vec<Track>,
    /// Where the name "movi" is, and where the chunks in the first part end.
    movi: Option<u64>,
    movi_end: u64,
    mode: Mode,
    /// A seek waiting for the header to be read.
    wish: Option<u64>,
    jump: Option<u64>,
    /// The source is seekable.
    can_jump: bool,
    /// This is where to return when the index has been fetched.
    back: Option<apart::Back>,
    /// Check whether something is stored far away.
    drifting: bool,
    /// Parts of the index that have not been fetched: stream and position.
    places: Vec<(usize, u64)>,
    /// The index has been fetched, or cannot be trusted.
    indexed: bool,
    /// All chunks before this position are in `Stream::index`.
    covered: u64,
    out: VecDeque<Packet>,
    duration: Option<u64>,
    /// Places where something was broken.
    pub losses: u64,
    /// This many times a jump has landed wrong since the last one that succeeded.
    wrong: u32,
}

impl Default for AviDemuxer {
    fn default() -> Self {
        Self::new()
    }
}

pub fn looks_like(data: &[u8]) -> bool {
    data.starts_with(b"RIFF") && matches!(data.get(8..12), Some(b"AVI " | b"AVIX" | b"AVI\x19"))
}

/// The number of the stream, in chunks named for example "01wb".
fn number(name: Name) -> Option<usize> {
    let [a @ b'0'..=b'9', b @ b'0'..=b'9', ..] = name else { return None };
    Some(usize::from(a - b'0') * 10 + usize::from(b - b'0'))
}

/// Could a chunk have a name like this?
fn known(name: Name) -> bool {
    match name {
        [b'0'..=b'9', b'0'..=b'9', a, b] => a.is_ascii_alphanumeric() && b.is_ascii_alphanumeric(),
        [b'i', b'x', b'0'..=b'9', b'0'..=b'9'] => true,
        _ => matches!(&name, b"RIFF" | b"LIST" | b"JUNK" | b"idx1"),
    }
}

impl AviDemuxer {
    pub fn new() -> Self {
        Self {
            buffer: Vec::new(), start: 0, position: 0, skip: 0, searching: false, streams: Vec::new(), tracks: Vec::new(), movi: None,
            movi_end: 0, mode: Mode::Play, wish: None, jump: None, can_jump: true, back: None, drifting: false, places: Vec::new(), indexed: false, covered: 0, out: VecDeque::new(),
            duration: None, losses: 0, wrong: 0,
        }
    }

    /// For a source that can only be read straight ahead.
    pub fn forward_only() -> Self {
        Self { can_jump: false, ..Self::new() }
    }

    fn data(&self) -> &[u8] {
        &self.buffer[self.start..]
    }

    fn consume(&mut self, count: usize) {
        self.start += count;
        self.position += count as u64;
    }

    fn process(&mut self, end: bool) {
        while self.jump.is_none() && self.step(end) {}
        if self.start * 2 >= self.buffer.len() {
            self.buffer.drain(..self.start);
            self.start = 0;
        }
    }

    /// False when more data is needed.
    fn step(&mut self, end: bool) -> bool {
        if self.skip > 0 {
            let count = self.skip.min(self.data().len() as u64);
            self.consume(count as usize);
            self.skip -= count;
            return self.skip == 0;
        }
        if std::mem::take(&mut self.drifting) && self.mode == Mode::Play {
            self.catch_up();
            return true;
        }
        if let Mode::Run { stream, end, .. } = self.mode && self.position >= end {
            self.run_over(stream, end);
            return true;
        }
        if self.searching {
            return self.search();
        }
        let Some(&[a, b, c, d, e, f, g, h]) = self.data().first_chunk() else { return false };
        let (name, size) = ([a, b, c, d], u32::from_le_bytes([e, f, g, h]));
        match &name {
            b"RIFF" | b"LIST" if !matches!(self.mode, Mode::Index { .. }) => return self.list(size),
            b"JUNK" | b"PAD " => {
                self.pass(size);
                return true;
            }
            _ => {}
        }
        if self.movi.is_none() {
            self.pass(size);
            return true;
        }
        let stream = number(name).filter(|&n| n < self.streams.len());
        let index = matches!(self.mode, Mode::Index { .. });
        match self.mode {
            Mode::Text { goal, stream: n } if stream != Some(n) => {
                self.land(goal);
                return true;
            }
            Mode::Run { stream: n, fresh: true, .. } if stream != Some(n) => return self.lose(),
            _ => {}
        }
        if index && &name != b"idx1" && name[..2] != *b"ix" {
            // The index should be here.
            self.end_reached();
            return true;
        }
        if stream.is_none() && (number(name).is_some() || !known(name) || matches!(self.mode, Mode::Land { .. })) || size as usize > MOST {
            return self.lose();
        }
        if stream.is_none() && !index {
            self.pass(size);
            return true;
        }
        let size = size as usize;
        // The file may be cut off in the middle of the last chunk.
        let whole = self.data().len() >= 8 + size;
        if !whole && !end {
            return false;
        }
        let last = self.data().len().min(8 + size);
        let content = self.data()[8..last].to_vec();
        let at = self.position;
        if let Some(n) = stream {
            if whole && &name[2..] != b"pc" {
                self.chunk(n, content, at);
            }
        } else {
            self.index_chunk(name, &content, at);
        }
        if self.jump.is_none() && self.position == at {
            self.consume(last);
            self.pad(size);
        }
        true
    }

    /// The chunks start at even positions, except in files that have forgotten it.
    fn pad(&mut self, size: usize) {
        if size % 2 == 1 {
            let next = |at: usize| self.data().get(at..).and_then(|d| d.first_chunk()).is_some_and(|n| known(*n));
            if !next(0) || next(1) {
                self.skip = 1;
            }
        }
    }

    fn pass(&mut self, size: u32) {
        self.consume(8);
        self.skip = u64::from(size) + u64::from(size % 2);
    }

    /// A list is opened, and what is in it is read as if the list was not there.
    fn list(&mut self, size: u32) -> bool {
        let Some(kind) = self.data().get(8..12).map(|k| [k[0], k[1], k[2], k[3]]) else { return false };
        match &kind {
            b"hdrl" if self.movi.is_none() && size as usize <= MOST_HEADER => {
                let end = 8 + size as usize;
                if self.data().len() < end {
                    return false;
                }
                let content = self.data()[12..end.max(12)].to_vec();
                self.header(&content);
                self.consume(end);
                self.pad(size as usize);
            }
            b"movi" => {
                if self.movi.is_none() {
                    (self.movi, self.covered) = (Some(self.position + 8), self.position + 12);
                    self.movi_end = self.position + 8 + u64::from(size) + u64::from(size % 2);
                }
                self.consume(12);
                if let Some(goal) = self.wish.take() {
                    self.go_to(goal);
                }
            }
            b"AVI " | b"AVIX" | b"AVI\x19" | b"rec " => self.consume(12),
            _ => self.pass(size),
        }
        true
    }

    fn lose(&mut self) -> bool {
        if let Mode::Land { goal } = self.mode {
            self.distrust(goal);
            return true;
        }
        if let Mode::Run { stream, fresh: true, .. } = self.mode {
            // The index points wrong. Resume from where something is missing.
            let goal = self.streams[stream].time(self.streams[stream].count);
            self.distrust(goal);
            return true;
        }
        self.losses += 1;
        self.searching = true;
        let only = self.only();
        self.streams.iter_mut().enumerate().filter(|s| only.is_none_or(|n| n == s.0)).for_each(|s| s.1.lost = true);
        self.consume(1);
        true
    }

    /// The stream being read separately.
    fn only(&self) -> Option<usize> {
        if let Mode::Run { stream, .. } = self.mode { Some(stream) } else { None }
    }

    fn search(&mut self) -> bool {
        // A name can appear by chance: the length must also be reasonable.
        let good = |w: &[u8]| known([w[0], w[1], w[2], w[3]]) && (w[7] == 0 || &w[..4] == b"RIFF" || &w[..4] == b"LIST");
        let found = self.data().windows(8).position(good);
        self.searching = found.is_none();
        self.consume(found.unwrap_or(self.data().len().saturating_sub(7)));
        if found.is_some() && self.position < self.covered {
            // The index knows how much was lost.
            let at = self.position;
            let only = self.only();
            let streams = self.streams.iter_mut().enumerate().filter(|s| only.is_none_or(|n| n == s.0));
            streams.for_each(|s| s.1.count = s.1.index.count_at(at));
        }
        found.is_some()
    }

    /// A chunk of a stream, which starts at the position `at`. If it is empty the previous picture is
    /// shown once more.
    fn chunk(&mut self, n: usize, data: Vec<u8>, at: u64) {
        let main = self.main();
        let (stream, track) = (&mut self.streams[n], &mut self.tracks[n]);
        if let Some(texts) = stream.texts.as_mut().filter(|t| !t.read) {
            texts.read(track, &data);
        }
        match &mut self.mode {
            Mode::Land { .. } => (self.mode, self.wrong) = (Mode::Play, 0),
            Mode::Text { goal, .. } => {
                let goal = *goal;
                return self.land(goal);
            }
            // Picture subtitles are stored among the pictures.
            Mode::Run { stream: only, .. } if *only != n && !(Some(*only) == main && track.codec == Codec::Xsub) => return,
            Mode::Run { stream: only, fresh, .. } if *only == n => (*fresh, self.wrong) = (false, 0),
            _ => {}
        }
        let (count, units) = (stream.count, stream.units(data.len() as u32));
        let (pts, step) = (stream.time(count), stream.time(count + units) - stream.time(count));
        let mut packet = Packet { track: track.id, pts: Some(pts), duration: Some(step), data, ..Packet::default() };
        packet.keyframe = !packet.data.is_empty() && (!stream.video || header::is_key(track, &packet));
        if at >= self.covered {
            stream.index.add(at, count, units, packet.keyframe);
            self.covered = at + 1;
        }
        stream.count += units;
        if let Mode::Scan { goal } = self.mode {
            if pts > goal && Some(n) == main {
                self.land(goal);
            }
            return;
        }
        if count < stream.gate || stream.texts.is_some() {
            return;
        }
        if track.codec == Codec::Xsub {
            text::timed(&mut packet);
            return self.out.extend(Some(packet).filter(|p| p.pts.is_some()));
        }
        if !packet.data.is_empty() {
            packet.discontinuity = std::mem::take(&mut stream.lost);
        }
        if !stream.video {
            self.out.extend(Some(packet).filter(|p| !p.data.is_empty()));
            return self.after(n, pts);
        }
        if !packet.data.is_empty() {
            let head = header::front(track.codec, &packet.data);
            match &stream.head {
                None => stream.head = Some(head.to_vec()),
                Some(first) if packet.discontinuity && head.is_empty() => packet.data.splice(0..0, first.iter().copied()).for_each(drop),
                _ => {}
            }
        }
        stream.order.push(packet, step);
        self.out.extend(std::iter::from_fn(|| stream.order.next()));
        self.after(n, pts);
    }

    /// A packet has been handed out.
    fn after(&mut self, n: usize, time: u64) {
        if Some(n) == self.main() {
            self.say(time);
        }
        self.drifting = self.mode == Mode::Play && self.drifts();
    }
}

impl Demuxer for AviDemuxer {
    fn push(&mut self, data: &[u8]) {
        if self.jump.is_none() {
            self.buffer.extend_from_slice(data);
            self.process(false);
        }
    }

    fn finish(&mut self) {
        if self.jump.is_some() {
            return;
        }
        self.process(true);
        if self.jump.is_none() {
            self.end_reached();
        }
        if self.jump.is_none() && self.mode == Mode::Play {
            for stream in &mut self.streams {
                stream.order.finish();
                self.out.extend(std::iter::from_fn(|| stream.order.next()));
            }
            self.say(u64::MAX);
        }
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.out.pop_front()
    }

    fn tracks(&self) -> &[Track] {
        &self.tracks
    }

    fn discontinuity(&mut self) {
        self.buffer.clear();
        (self.start, self.skip) = (0, 0);
        if self.movi.is_some() {
            self.lose();
        }
    }

    fn duration(&self) -> Option<u64> {
        self.duration
    }

    fn can_seek(&self) -> bool {
        self.movi.is_some() && self.main().is_some()
    }

    fn seek(&mut self, time: u64, _length: Option<u64>) {
        self.out.clear();
        self.forget();
        self.drifting = false;
        self.streams.iter_mut().for_each(|s| s.order.reset());
        if self.movi.is_none() {
            self.wish = Some(time);
        } else {
            self.go_to(time);
        }
    }

    fn jump(&mut self) -> Option<u64> {
        self.jump.take()
    }
}
