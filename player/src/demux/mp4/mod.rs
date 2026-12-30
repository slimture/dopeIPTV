//! MP4 and QuickTime (ISO 14496-12 and Apple's QuickTime File Format).
//!
//! An ordinary file has a header, `moov`, with where each sample is. It can be last, and the samples
//! can be in any order. A fragmented file has a small header before each fragment, `moof`, and is
//! read straight ahead.
//!
//! The times are converted to 90 kHz once per sample: at most 5.6 microseconds of error, which never
//! grows.
use super::keys::{self, Keys};
use super::{Chapter, Codec, Demuxer, Lock, Packet, Tags, Track};
use boxes::{Bad, Boxes, Head, find};
use codec::Medium;
use crypt::{Guard, Secret};
use fragment::{Defaults, Run};
use header::Edit;
use seek::Seeking;
use std::collections::VecDeque;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::Arc;
use table::{Place, Sample, Table};

pub(super) mod boxes;
mod chapters;
mod codec;
pub(crate) mod crypt;
mod fragment;
mod header;
mod length;
mod seek;
mod table;

pub(crate) use codec::shorten;

const TICKS: i64 = 90_000;
/// If this many samples in a row cannot be decrypted, the key has changed to one we do not have.
const CLOSED: u32 = 50;
/// Larger than this is not a sample, but a broken length.
const MAX_SAMPLE: u32 = 64 << 20;
const MAX_MOVIE: usize = 128 << 20;
const MAX_FRAGMENT: u64 = 16 << 20;
/// Closer than this we would rather read straight ahead than jump.
const NEAR: u64 = 1 << 20;
/// If picture and audio are further apart than this in the file they are fetched separately.
const SPREAD: i64 = 2 * TICKS;
/// A jump between picture and audio must gain this much for more of them to be made.
const HOP: u64 = 256 << 10;
const FREE_HOPS: u64 = 64;

/// Does this start like an MP4? Sixteen bytes are enough.
pub fn looks_like(data: &[u8]) -> bool {
    let Ok(Some(head)) = boxes::head(data) else { return false };
    let known = [
        b"ftyp", b"styp", b"moov", b"moof", b"sidx", b"mdat", b"free", b"skip", b"wide", b"pnot", b"prft", b"emsg", b"uuid",
    ];
    head.is_plausible() && known.contains(&&head.kind)
}

/// A sample with its time, ready to be fetched.
struct Ready {
    sample: Sample,
    /// When it is decoded, to keep the tracks even.
    order: i64,
    pts: i64,
    duration: u64,
    trim_start: u64,
    trim_end: u64,
    /// Not continuous with the previous one.
    fresh: bool,
    secret: Option<Secret>,
}

struct Stream {
    id: u32,
    medium: Medium,
    readable: bool,
    /// We know what it is.
    known: bool,
    webvtt: bool,
    /// The times in the sample are counted from the start of the track, so the decoder must know where it
    /// is.
    ttml: bool,
    /// Eight bits, signed. The decoder wants them unsigned.
    signed: bool,
    /// The track according to each description, and which one applies. Empty when only the first can be
    /// followed.
    setups: Vec<Option<Track>>,
    setup: u32,
    /// All frames are equally long: if the last one is shorter the rest is padding.
    whole: bool,
    timescale: u32,
    movie_scale: u32,
    table: Table,
    guard: Option<Guard>,
    /// The key has been missing for this many samples in a row.
    closed: u32,
    /// The key to the latest sample that could be decrypted.
    opened: Option<[u8; 16]>,
    /// Where the file with the table starts.
    base: u64,
    edits: Vec<Edit>,
    /// Where in the edit list and in the table we are.
    edit: usize,
    place: Place,
    runs: VecDeque<Run>,
    defaults: Defaults,
    group: u32,
    /// When the next fragment starts, if it does not say so itself.
    clock: i64,
    next: Option<Ready>,
    fresh: bool,
    lost: bool,
    /// After a seek: wait for a key frame from this time.
    gate: Option<i64>,
    /// The content of the samples is names of chapters. True when they are to be fetched first.
    titles: Option<bool>,
}

#[derive(Clone, Copy, PartialEq, Eq, Default)]
enum Mode {
    /// Box by box.
    #[default]
    Walk,
    /// The samples in `moov` are fetched where they are.
    Free,
    Done,
}

/// Reads a stream or a file. Seeking works as in `MkvDemuxer`, but jumps can also be needed without
/// anyone having seeked: ask `jump` before each read.
#[derive(Default)]
pub struct Mp4Demuxer {
    buffer: Vec<u8>,
    /// This much of `buffer` has already been read.
    start: usize,
    /// Where in the file `buffer[start]` is.
    position: u64,
    /// Where the file this belongs to starts. HLS splices many small ones.
    origin: u64,
    skip: u64,
    /// Can only be read forward.
    forward: bool,
    searching: bool,
    mode: Mode,
    /// Inside `mdat`, which ends here.
    data_end: Option<u64>,
    /// Where to go when the samples in `moov` have ended.
    resume: Option<u64>,
    /// The file ends here, we noticed.
    limit: Option<u64>,
    /// The time of the first picture or audio that was beyond the end.
    cut_at: Option<i64>,
    /// This is how long a fragmented file is according to the header or the index at its start.
    /// `duration` can be estimated, when the file grows or the end has been read.
    stated: Option<u64>,
    /// Some sample has been this far ahead.
    furthest: u64,
    hops: u64,
    delivered: u64,
    /// The checksum of `moov`: in a live stream it often comes again.
    movie: Option<u64>,
    movie_end: u64,
    fragmented: bool,
    tracks: Vec<Track>,
    streams: Vec<Stream>,
    keys: Keys,
    out: VecDeque<Packet>,
    seeking: Seeking,
    length: length::Length,
    duration: Option<u64>,
    chapters: Vec<Chapter>,
    tags: Option<Arc<Tags>>,
    error: Option<String>,
    /// Some track is encrypted with a key we do not have.
    shut: bool,
    /// The next header is waiting for a key from the license server.
    held: bool,
    /// Nothing more is coming, so a change of description cannot wait.
    last: bool,
    /// Places where something was broken.
    pub losses: u64,
}

impl Stream {
    fn new(
        track: &Track, medium: Medium, (timescale, movie_scale): (u32, u32), table: Table, edits: Vec<Edit>,
        readable: bool, group: Option<u32>,
    ) -> Self {
        let place = table.find(edits.first().map_or(0, |e| e.first));
        Self {
            id: track.id,
            medium,
            readable,
            known: !matches!(track.codec, Codec::Unknown(_)),
            webvtt: track.codec == Codec::WebVtt,
            ttml: track.codec == Codec::Ttml,
            signed: false,
            setups: Vec::new(),
            setup: 0,
            whole: track.codec == Codec::Aac,
            timescale,
            movie_scale,
            table,
            guard: None,
            closed: 0,
            opened: None,
            base: 0,
            edits,
            edit: 0,
            place,
            runs: VecDeque::new(),
            defaults: Defaults::default(),
            group: group.unwrap_or(1),
            clock: 0,
            next: None,
            fresh: false,
            lost: false,
            gate: None,
            titles: None,
        }
    }

    /// A time in the track, counted from the start of an edit, in 90 kHz.
    fn ticks(&self, time: i64, edit: &Edit) -> i64 {
        let (own, movie) = (i128::from(self.timescale), i128::from(self.movie_scale));
        let sum = i128::from(time - edit.media) * movie + i128::from(edit.out) * own;
        let (whole, half) = (own * movie, own * movie / 2);
        (sum * i128::from(TICKS) + half).div_euclid(whole).clamp(-(1 << 62), 1 << 62) as i64
    }

    /// Where the sample is in the track itself, in 90 kHz.
    fn place_of(&self, sample: &Sample) -> i64 {
        (i128::from(sample.show) * i128::from(TICKS)).div_euclid(i128::from(self.timescale.max(1))).clamp(0, 1 << 62) as i64
    }

    /// The reverse: where in the track a time is.
    fn media(&self, ticks: i64, edit: &Edit) -> i64 {
        let out = i128::from(edit.out) * i128::from(self.timescale) / i128::from(self.movie_scale);
        let time = i128::from(ticks) * i128::from(self.timescale) / i128::from(TICKS) - out + i128::from(edit.media);
        time.clamp(-(1 << 60), 1 << 60) as i64
    }

    fn nanos(&self, steps: i64) -> u64 {
        (i128::from(steps.max(0)) * 1_000_000_000 / i128::from(self.timescale)) as u64
    }

    /// The sample's place in the film, and how much of it is only to be decoded.
    fn ready(&self, sample: Sample, edit: &Edit) -> Option<Ready> {
        let padding = if self.whole { self.table.padding(&sample) } else { 0 };
        let (first, last) = (sample.show - edit.media, sample.show - edit.media + sample.duration);
        let (mut start, mut end) = (0, 0);
        if first < 0 {
            if self.medium == Medium::Audio || last <= 0 {
                start = (-first).min(sample.duration).max(1);
            }
        }
        if let Some(length) = edit.length.filter(|&l| last > l) {
            if first >= length {
                end = sample.duration.max(1);
            } else if self.medium == Medium::Audio {
                end = last - length;
            }
        }
        end = end.max(0) + padding;
        // A text that is never shown is not needed.
        if self.medium == Medium::Text && (start > 0 || end > 0) {
            return None;
        }
        // What is seen or heard, when only a part is.
        let shown = match self.medium {
            Medium::Audio => sample.duration + padding,
            _ => last.min(edit.length.unwrap_or(i64::MAX)).max(first) - if start > 0 { first } else { first.max(0) },
        };
        let duration = i128::from(shown) * i128::from(TICKS) + i128::from(self.timescale / 2);
        Some(Ready {
            sample,
            order: self.ticks(sample.decode, edit),
            pts: self.ticks(edit.media + first.max(0), edit).max(0),
            duration: (duration / i128::from(self.timescale)) as u64,
            trim_start: self.nanos(start),
            trim_end: self.nanos(end),
            fresh: false,
            secret: None,
        })
    }

    /// Finds the next sample, first from `moov` and then from the fragments.
    fn prepare(&mut self) {
        while self.next.is_none() {
            let (sample, edit, secret) = if let Some(&edit) = self.edits.get(self.edit) {
                let found = if self.place.sample < edit.last { self.table.read(&self.place) } else { None };
                let Some((mut sample, after)) = found else {
                    self.edit += 1;
                    if let Some(next) = self.edits.get(self.edit) {
                        self.place = self.table.find(next.first);
                        self.fresh = true;
                    }
                    continue;
                };
                let secret = self.guard.as_ref().and_then(|g| g.table.get(self.place.sample)).cloned();
                self.place = after;
                sample.offset = sample.offset.saturating_add(self.base);
                (sample, edit, secret)
            } else {
                let Some(run) = self.runs.front_mut() else { return };
                let Some(mut sample) = run.next() else {
                    self.runs.pop_front();
                    continue;
                };
                let secret = run.secret().cloned();
                run.pass(&sample);
                // The marking is often careless for audio and text.
                sample.key |= self.medium != Medium::Video;
                (sample, self.edits[0], secret)
            };
            if !self.readable || sample.size == 0 {
                continue;
            }
            if sample.size > MAX_SAMPLE {
                self.lost = true;
                continue;
            }
            self.next = self.ready(sample, &edit);
            if let Some(next) = &mut self.next {
                next.fresh = std::mem::take(&mut self.fresh);
                next.secret = secret;
            }
        }
    }

    /// The next sample cannot be read, and perhaps not many after it either: what exists is between
    /// `from` and `to`.
    fn drop_next(&mut self, from: u64, to: u64) {
        (self.next, self.lost) = (None, true);
        if self.edit < self.edits.len() {
            self.place = self.table.pass(self.place, from.saturating_sub(self.base), to.saturating_sub(self.base));
        }
    }

    /// Discards what is beyond the end of the file.
    fn cut(&mut self, limit: u64) -> bool {
        let mut any = false;
        loop {
            self.prepare();
            match &self.next {
                Some(n) if n.sample.offset.saturating_add(n.sample.size.into()) > limit => {
                    self.drop_next(0, limit);
                    any = true;
                }
                _ => return any,
            }
        }
    }

    /// May the sample be handed out, or is the track waiting for a key frame?
    fn open(&mut self, time: i64, key: bool) -> bool {
        const GIVE_UP: i64 = 10 * TICKS;
        if let Some(gate) = self.gate {
            if !(key && time >= gate) && time < gate.saturating_add(GIVE_UP) {
                return false;
            }
            self.gate = None;
        }
        true
    }

    fn deliver(&mut self, next: Ready, data: &[u8], keys: &Keys, out: &mut VecDeque<Packet>) {
        let key = next.sample.key;
        if !self.open(next.pts, key) {
            return;
        }
        let mut data = data.to_vec();
        let mut lock = Lock::Same;
        let mut seal = None;
        if let Some(guard) = &self.guard {
            let id = next.secret.as_ref().and_then(Secret::key);
            if matches!(self.medium, Medium::Video | Medium::Audio) && (id.is_some() || guard.is_sealed(keys)) {
                seal = next.secret.as_ref().and_then(|s| s.seal(keys, data.len(), guard.key())).map(Arc::new);
            }
            if seal.is_some() || next.secret.is_some_and(|s| s.open(keys, &mut data)) {
                self.closed = 0;
                if id.is_some() && self.opened.replace(id.unwrap_or_default()).is_some_and(|old| Some(old) != id) {
                    lock = Lock::New;
                }
            } else {
                // The time goes on, so that the other tracks can be played as usual.
                (self.lost, lock) = (true, Lock::Shut);
                self.closed = self.closed.saturating_add(1);
                if !matches!(self.medium, Medium::Video | Medium::Audio) {
                    return;
                }
                data.clear();
            }
        }
        if self.signed && seal.is_none() {
            data.iter_mut().for_each(|b| *b ^= 0x80);
        }
        let packet = Packet {
            track: self.id,
            pts: Some(next.pts as u64),
            ahead: None,
            placed: false,
            duration: Some(next.duration),
            keyframe: key,
            trim_start: next.trim_start,
            trim_end: next.trim_end,
            discontinuity: lock != Lock::Shut && std::mem::take(&mut self.lost) || next.fresh,
            torn: false,
            lock,
            data: Vec::new(),
            settings: if self.ttml { self.place_of(&next.sample).to_string().into_bytes() } else { Vec::new() },
            seal,
        };
        if !self.webvtt {
            return out.push_back(Packet { data, ..packet });
        }
        // ISO 14496-30: each text in a box of its own, or an empty one when nothing is shown.
        for (_, cue) in Boxes(&data).filter(|b| &b.0 == b"vttc") {
            let get = |kind| find(cue, kind).unwrap_or(&[]).to_vec();
            out.push_back(Packet { data: get(b"payl"), settings: get(b"sttg"), ..packet.clone() });
        }
    }
}

impl Mp4Demuxer {
    pub fn new() -> Self {
        Self::default()
    }

    /// For what is not seekable: pipes, live streams and HLS.
    pub fn forward_only() -> Self {
        Self { forward: true, ..Self::default() }
    }

    /// Is the film in fragments, with a header before each?
    pub fn fragments(&self) -> bool {
        self.fragmented
    }

    fn data(&self) -> &[u8] {
        &self.buffer[self.start..]
    }

    fn consume(&mut self, count: usize) {
        self.start += count;
        self.position += count as u64;
    }

    /// Continues somewhere else in the file.
    fn go(&mut self, offset: u64) {
        self.buffer.clear();
        self.start = 0;
        self.position = offset;
        (self.skip, self.data_end, self.searching) = (0, None, false);
        self.seeking.jump = Some(offset);
    }

    /// To a place further on. False when more data is needed.
    fn pass_to(&mut self, offset: u64) -> bool {
        let gap = offset.saturating_sub(self.position);
        if !self.forward && gap > NEAR.max(self.data().len() as u64) {
            self.go(offset);
        } else {
            self.skip = gap;
        }
        true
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
        match self.mode {
            Mode::Done => {
                self.consume(self.data().len());
                false
            }
            Mode::Free => self.free(),
            Mode::Walk if self.searching => self.search(),
            Mode::Walk => match self.data_end {
                Some(end) => self.inside(end),
                None => self.next_box(),
            },
        }
    }

    fn next_box(&mut self) -> bool {
        let head = match boxes::head(self.data()) {
            Ok(None) => return false,
            Ok(Some(head)) if head.is_plausible() => head,
            // Where we jumped blindly there can be anything.
            Ok(_) | Err(Bad) if self.wrong_landing(b"") => return true,
            Ok(_) | Err(Bad) => return self.lose(),
        };
        let Head { kind, header, size } = head;
        if self.wrong_landing(&kind) || self.turn_to_end(&head) {
            return true;
        }
        let end = size.map_or(u64::MAX, |s| self.position.saturating_add(s));
        let wanted = match &kind {
            b"moov" if !self.looks_at_end() => MAX_MOVIE as u64,
            b"moof" | b"sidx" | b"mfra" | b"mfro" => MAX_FRAGMENT,
            b"mdat" if !self.tracks.is_empty() && !self.seeking.active() => {
                self.consume(header);
                self.data_end = Some(end);
                return true;
            }
            _ => return self.pass_to(end),
        };
        let Some(size) = size.filter(|&s| s <= wanted) else { return self.lose() };
        let size = size as usize;
        if self.data().len() < size {
            return false;
        }
        if matches!(&kind, b"moov" | b"moof") && self.must_wait(&kind, header, size) {
            self.held = true;
            return false;
        }
        // Lent out while the content is read, without being copied.
        let buffer = std::mem::take(&mut self.buffer);
        let data = &buffer[self.start + header..self.start + size];
        let at = self.position;
        self.consume(size);
        match &kind {
            b"moov" => self.movie(data),
            b"moof" => self.fragment(data, at),
            b"sidx" => self.segments(data),
            b"mfra" => self.random_access(data),
            _ => self.tail(data),
        }
        // A jump has already emptied the buffer.
        if self.seeking.jump.is_none() {
            self.buffer = buffer;
        }
        true
    }

    /// Does a license server have the keys to what follows?
    fn must_wait(&self, kind: &boxes::Kind, header: usize, size: usize) -> bool {
        let data = &self.data()[header..size];
        let ids = if kind == b"moov" {
            crypt::needs(data)
        } else if self.streams.iter().any(|s| s.guard.is_some()) {
            crypt::needs_here(data, self.streams.iter().filter_map(|s| s.guard.as_ref()))
        } else {
            return false;
        };
        let ids: Vec<_> = ids.into_iter().filter(|id| self.keys.get(id).is_none() && self.keys.session(id).is_none()).collect();
        if ids.is_empty() {
            return false;
        }
        self.keys.vault().note(crypt::protections(data));
        self.keys.vault().want(&ids)
    }

    /// Goes on when the answer has come, whatever it was.
    fn resume_held(&mut self) {
        if self.held && !self.keys.vault().is_waiting() {
            self.held = false;
            if self.seeking.jump.is_none() {
                self.process();
            }
        }
    }

    fn lose(&mut self) -> bool {
        self.consume(1);
        (self.searching, self.data_end) = (true, None);
        if self.looks_at_end() {
            return true; // What is being played is whole.
        }
        self.losses += 1;
        self.streams.iter_mut().for_each(|s| s.lost = true);
        true
    }

    /// Searches for the next header, after an error or a jump.
    fn search(&mut self) -> bool {
        const LOOK: usize = 16;
        let only_fragments = self.seeking.active();
        let found = self.data().windows(LOOK).position(|w| match &w[4..8] {
            b"moof" => &w[12..] == b"mfhd" && w[..2] == [0, 0],
            b"moov" => &w[12..] == b"mvhd" && !only_fragments,
            b"mfra" => &w[12..] == b"tfra" && self.looks_at_end(),
            _ => false,
        });
        match found {
            Some(at) => {
                self.consume(at);
                self.searching = false;
                true
            }
            None => {
                self.consume(self.data().len().saturating_sub(LOOK - 1));
                self.far_from_probe()
            }
        }
    }

    fn movie(&mut self, data: &[u8]) {
        let mut hasher = DefaultHasher::new();
        data.hash(&mut hasher);
        let sum = Some(hasher.finish());
        if self.movie == sum {
            return;
        }
        // In the middle of a live stream the key can be missing for a while, and then fit again.
        let going = self.movie.is_some() && !self.shut;
        let Some(movie) = header::movie(data, &self.keys, going) else {
            self.losses += 1;
            self.error.get_or_insert("MP4: the file's header is broken".into());
            return;
        };
        self.keys.vault().note(crypt::protections(data));
        let again = self.movie.is_some();
        self.movie = sum;
        let why = |what, locked| Some(self.keys.vault().why(what, locked, !self.keys.is_empty()));
        self.error = match movie.encrypted[..] {
            [] => None,
            [Medium::Video, ..] => why("the picture", "encrypted"),
            [Medium::Audio, ..] => why("the sound", "encrypted"),
            _ => why("a track", "encrypted"),
        };
        self.shut = self.error.is_some();
        let opened: Vec<_> = self.streams.iter().map(|s| (s.id, s.opened)).collect();
        (self.tracks, self.streams) = (movie.tracks, movie.streams);
        self.streams.iter_mut().for_each(|s| s.opened = opened.iter().find(|o| o.0 == s.id).and_then(|o| o.1));
        (self.duration, self.fragmented, self.stated) = (movie.duration, movie.fragmented, movie.duration);
        self.length.open = movie.fragmented && movie.duration.is_none();
        self.chapters = movie.chapters;
        self.tags = Some(Arc::new(movie.tags)).filter(|t| !t.is_empty());
        self.streams.iter_mut().for_each(|s| (s.lost, s.base) = (again, self.origin));
        self.forget_index();
        self.mode = Mode::Walk;
        (self.movie_end, self.resume) = (self.position, None);
        self.streams.iter_mut().for_each(Stream::prepare);
        for at in 0..self.streams.len() {
            // The file can start with a description other than the first.
            if let Some(setup) = self.streams[at].next.as_ref().map(|n| n.sample.setup) && setup != self.streams[at].setup {
                self.turn(at, setup);
            }
        }
        let first = self.streams.iter().filter_map(|s| s.next.as_ref()).map(|n| n.sample.offset).min();
        let Some(first) = first else {
            if !self.fragmented && !self.forward {
                self.mode = Mode::Done;
            }
            return;
        };
        if self.forward && !self.fragmented && first < self.position {
            self.error.get_or_insert("MP4: the file's header is at the end, so it only plays where seeking is possible".into());
        }
        if !self.fragmented || first < self.position && !self.forward {
            self.mode = Mode::Free;
            self.resume = self.fragmented.then_some(self.position);
            if first < self.position && !self.forward {
                self.go(first);
            }
        }
        self.movie_found();
    }

    /// Hands out the sample from a track, when all of it is here.
    fn fetch(&mut self, at: usize) -> bool {
        let Some(next) = &self.streams[at].next else { return true };
        let (offset, size) = (next.sample.offset, next.sample.size as usize);
        if offset > self.position {
            return self.pass_to(offset);
        }
        if self.data().len() < size {
            return false;
        }
        let setup = next.sample.setup;
        if setup != self.streams[at].setup && !self.turn(at, setup) {
            // What has already been read is fetched while the old description applies.
            if !self.forward {
                self.go(offset);
            }
            return false;
        }
        let stream = &mut self.streams[at];
        if stream.titles.is_some() {
            let start = stream.next.take().map(|n| n.pts as u64);
            if let Some(chapter) = self.chapters.iter_mut().find(|c| Some(c.start) == start) {
                chapter.title = chapters::sample(&self.buffer[self.start..self.start + size]);
            }
        } else if let Some(next) = stream.next.take() {
            stream.deliver(next, &self.buffer[self.start..self.start + size], &self.keys, &mut self.out);
        }
        self.consume(size);
        self.delivered += size as u64;
        self.furthest = self.furthest.max(self.position);
        true
    }

    /// The sample has another description than the previous one in the track. False when it has to wait.
    fn turn(&mut self, at: usize, setup: u32) -> bool {
        let stream = &mut self.streams[at];
        let new = stream.setups.get(setup as usize).cloned().flatten();
        if let Some(new) = new && let Some(track) = self.tracks.iter_mut().find(|t| t.id == stream.id) {
            if !self.out.is_empty() && !self.last {
                return false;
            }
            stream.whole = new.codec == Codec::Aac;
            *track = new;
        }
        stream.setup = setup;
        true
    }

    /// The samples in `mdat`, in the order they are stored.
    fn inside(&mut self, end: u64) -> bool {
        let mut first: Option<(u64, usize)> = None;
        for (at, stream) in self.streams.iter_mut().enumerate() {
            loop {
                stream.prepare();
                let Some(next) = &stream.next else { break };
                let (from, to) = (next.sample.offset, next.sample.offset.saturating_add(next.sample.size.into()));
                if from >= self.position && (from >= end || to <= end) {
                    if from < end && first.is_none_or(|f| from < f.0) {
                        first = Some((from, at));
                    }
                    break;
                }
                // Is behind us, or sticks out of the box.
                stream.drop_next(self.position, u64::MAX);
                self.losses += 1;
            }
        }
        match first {
            Some((_, at)) => self.fetch(at),
            None => {
                self.data_end = None;
                self.pass_to(end)
            }
        }
    }

    /// The samples in `moov`, wherever they are. Preferably in the order of the file, but so that picture
    /// and audio keep together.
    fn free(&mut self) -> bool {
        let (mut ahead, mut behind, mut late) = (None::<(u64, usize)>, None::<(u64, usize)>, None::<(i64, u64, usize)>);
        for (at, stream) in self.streams.iter_mut().enumerate() {
            if let Some(limit) = self.limit {
                stream.prepare();
                let next = stream.next.as_ref().filter(|n| stream.known && n.sample.offset.saturating_add(n.sample.size.into()) > limit);
                if let Some(next) = next.filter(|_| matches!(stream.medium, Medium::Video | Medium::Audio)) {
                    self.cut_at = Some(self.cut_at.map_or(next.pts, |c| c.min(next.pts)));
                }
                self.losses += u64::from(stream.cut(limit));
            }
            stream.prepare();
            let Some(next) = &stream.next else { continue };
            let offset = next.sample.offset;
            let side = if offset >= self.position { &mut ahead } else { &mut behind };
            if side.is_none_or(|s| offset < s.0) {
                *side = Some((offset, at));
            }
            let order = if stream.titles == Some(true) { i64::MIN / 2 } else { next.order };
            if (stream.known || stream.titles == Some(true)) && late.is_none_or(|l| (order, offset) < (l.0, l.1)) {
                late = Some((order, offset, at));
            }
        }
        let order = |at: usize| self.streams[at].next.as_ref().map_or(0, |n| n.order);
        let may_hop = !self.forward && self.hops * HOP <= self.delivered + FREE_HOPS * HOP;
        let hop = late.filter(|l| may_hop && ahead.is_none_or(|a| order(a.1) > l.0.saturating_add(SPREAD)));
        if let Some((_, offset, at)) = hop {
            self.hops += u64::from(offset != self.position);
            return self.reach(offset, at);
        }
        if let Some((_, at)) = ahead {
            return self.fetch(at);
        }
        match behind {
            Some((offset, at)) if may_hop => {
                self.hops += 1;
                self.reach(offset, at)
            }
            Some((_, at)) => {
                // Cannot be reached: skip everything that is behind us.
                self.streams[at].drop_next(self.position, u64::MAX);
                self.losses += 1;
                true
            }
            None => self.all_read(),
        }
    }

    fn reach(&mut self, offset: u64, at: usize) -> bool {
        if offset >= self.position {
            return self.fetch(at);
        }
        self.go(offset);
        true
    }

    fn all_read(&mut self) -> bool {
        self.mode = Mode::Done;
        if let Some(resume) = self.resume.take() {
            self.mode = Mode::Walk;
            if resume >= self.position {
                return self.pass_to(resume);
            }
            self.go(resume);
        } else if !self.forward && self.furthest > self.position + NEAR {
            self.go(self.furthest); // The rest has already been read.
        }
        true
    }

    /// A fragment of the film: save where the samples are.
    fn fragment(&mut self, data: &[u8], at: u64) {
        if self.streams.iter().any(|s| s.guard.is_some() || !s.readable) {
            self.keys.vault().note(crypt::protections(data)); // A new key can be stated just before the fragment that needs it.
        }
        let parts = fragment::read(data, at, self.origin, |id| {
            let stream = self.streams.iter().find(|s| s.id == id)?;
            Some((stream.defaults, stream.clock, stream.group, stream.guard.as_ref()))
        });
        if self.fragment_seen(at, &parts) {
            return;
        }
        self.count_ends(&parts);
        // In HLS positions are counted from a file whose beginning we do not see. Then the samples start
        // directly after the header.
        let first = parts.iter().flat_map(|p| &p.runs).map(|r| r.offset).min();
        let moved = match first {
            Some(first) if self.forward && first < self.position => self.position + 8 - first,
            _ => 0,
        };
        for part in parts {
            let Some(stream) = self.streams.iter_mut().find(|s| s.id == part.track) else { continue };
            stream.clock = part.end;
            stream.runs.extend(part.runs.into_iter().map(|mut run| {
                run.offset += moved;
                run
            }));
        }
    }

    /// End of data.
    fn ended(&mut self) {
        match self.mode {
            Mode::Free => {
                let end = self.position + self.data().len() as u64;
                self.limit = Some(self.limit.map_or(end, |l| l.min(end)));
                (self.skip, self.start) = (0, self.buffer.len());
                self.position = end;
                self.process();
            }
            Mode::Walk if self.tracks.is_empty() => {
                self.error.get_or_insert("MP4: the file's header is missing, the file is probably incomplete".into());
            }
            Mode::Walk => {
                let missing = |s: &Stream| s.next.is_some() || s.runs.iter().any(|r| r.next().is_some());
                self.losses += self.streams.iter().filter(|s| missing(s)).count() as u64;
                self.end_came();
                self.forget_data();
            }
            Mode::Done => {}
        }
    }

    /// What was on its way never comes.
    fn forget_data(&mut self) {
        self.buffer.clear();
        self.start = 0;
        (self.skip, self.data_end, self.searching) = (0, None, false);
        if self.forward {
            self.origin = self.position;
        }
        for stream in &mut self.streams {
            if stream.next.take().is_some() || !stream.runs.is_empty() {
                stream.lost = true;
            }
            stream.runs.clear();
        }
    }
}

impl Demuxer for Mp4Demuxer {
    fn push(&mut self, data: &[u8]) {
        if self.seeking.jump.is_some() {
            return; // This is from the wrong place.
        }
        self.buffer.extend_from_slice(data);
        self.process();
    }

    fn finish(&mut self) {
        self.last = self.forward;
        self.resume_held();
        if self.seeking.jump.is_none() {
            self.process();
        }
        if self.seeking.jump.is_none() && !self.end_reached() {
            self.ended();
        }
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.resume_held();
        self.out.pop_front()
    }

    fn tracks(&self) -> &[Track] {
        &self.tracks
    }

    fn discontinuity(&mut self) {
        self.resume_held();
        self.forget_data();
        self.mode = Mode::Walk;
        self.streams.iter_mut().for_each(|s| s.lost = true);
    }

    fn boundary(&mut self) {
        self.resume_held();
        if self.mode == Mode::Walk {
            if !self.data().is_empty() || self.streams.iter().any(|s| s.next.is_some()) {
                self.losses += 1;
            }
            self.forget_data();
        }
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

    /// In fragments it is not stated where everything should be, but often how long the whole is.
    fn breaks_off(&self, last: u64) -> Option<(u64, Option<u64>)> {
        if self.fragmented {
            return self.stated.map(|whole| (last, Some(whole)));
        }
        self.cut_at.map(|at| (at.max(0) as u64, self.duration))
    }

    fn keys(&mut self, given: &Keys, listed: Option<keys::Secret>) {
        self.keys = listed.map_or_else(|| given.clone(), |s| given.listed(s.key));
    }

    fn error(&self) -> Option<&str> {
        self.error.as_deref()
    }

    fn shut_out(&self) -> Option<&str> {
        self.streams.iter().find(|s| s.closed >= CLOSED).map(|s| match s.medium {
            Medium::Video => "the picture is encrypted and the new key is missing",
            _ => "the sound is encrypted and the new key is missing",
        })
    }

    fn lacks_key(&self) -> bool {
        if self.error.is_some() { self.shut } else { self.streams.iter().any(|s| s.closed >= CLOSED) }
    }

    fn key(&self, video: bool) -> Option<[u8; 16]> {
        self.streams.iter().filter(|s| s.medium == if video { Medium::Video } else { Medium::Audio }).find_map(|s| s.guard.as_ref()).map(Guard::key)
    }

    fn can_seek(&self) -> bool {
        !self.forward
    }

    fn seek(&mut self, time: u64, length: Option<u64>) {
        self.resume_held();
        self.start_seek(time, length, false);
    }

    fn seek_whole(&mut self, time: u64, length: Option<u64>) {
        self.resume_held();
        self.start_seek(time, length, true);
    }

    fn jump(&mut self) -> Option<u64> {
        self.seeking.jump.take()
    }

    fn may_grow(&self) -> bool {
        self.length.open && self.fragmented && self.mode == Mode::Walk
    }

    fn rests(&mut self) -> bool {
        let rests = self.may_grow() && !self.tracks.is_empty() && self.seeking.jump.is_none() && !self.seeking.active();
        if rests {
            self.end_waits();
        }
        rests
    }

    fn grown(&mut self, length: u64, _tail: &[u8]) -> bool {
        self.lengthen(length);
        true
    }
}
