//! What the player reads from. What the address leads to is not seen until the response.
use super::backoff::Backoff;
use super::cancel::Cancel;
use super::error::{Cause, Error, Kind};
use super::hls::{Hls, Listed, playlist};
use super::http::{Client, Head, Note, Notes, Options, Trouble};
use super::license;
use super::line::Direct;
use super::pair::Pair;
use super::patience::{Patience, Supply, WORTH};
use super::shift::{Follower, Kept, Shift, Tail, list};
use super::url::Url;
use super::{pointer, rtmp, rtsp, srt, udp};
use super::{Chunk, Quiet};
use crate::demux::{auto::PAIR, music};
use crate::protect::Vault;
use std::time::{Duration, Instant};

/// How many attempts an address that has never worked gets.
const FIRST_TRIES: usize = 5;
/// And how many when the account may be busy with the channel we just left.
const FULL_TRIES: usize = 4;
/// How many times in a row the same position in a file is tried.
const FILE_TRIES: usize = 10;
/// How much we search through for the beginning of a stream.
const LOOK: usize = 16 << 10;
/// Closer than this, what lies between is read instead of asking again.
const NEAR: u64 = 256 << 10;
/// How much of the beginning is compared to see if it is the same file again, and how much must
/// have arrived to be able to decide. The beginning of a channel may hold only tables.
const ALIKE: usize = 64 << 10;
const TELLS: u64 = 32 << 10;
/// A channel can give the same seconds once more from its memory. If no more than this has
/// arrived, it is read again, to see if it continues, but only for this long.
const REPLAYED: u64 = 16 << 20;
const REPLAY_TIME: Duration = Duration::from_secs(3);
/// How much of what was last read is kept, to recognize a file that has a new tag.
const KNOWN: usize = 4 << 10;
/// How long a request may take in each step, when it is possible to do without the answer.
const MORE_TIME: Duration = Duration::from_secs(2);
/// How much must have arrived before a connection counts as one that works.
const PROGRESS: u64 = 64 << 10;
/// How long at a time we wait for a key that someone else is fetching.
const NAP: Duration = Duration::from_millis(30);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Format {
    Ts,
    Mkv,
    Mp4,
    /// Only audio, as in web radio.
    Sound,
    Flv,
    /// Something else that the demuxers know, only from the beginning.
    Other,
    /// Ogg always starts over with its headers, so it can be fetched again but
    /// not read starting anywhere.
    Ogg,
    /// Music files, which can only be read from the beginning.
    Music,
    List,
    /// Only addresses to something else.
    Pointer,
}

struct File {
    url: Url,
    total: u64,
    etag: Option<String>,
    /// How long ago it was changed, when it was opened.
    age: Option<Duration>,
    offset: u64,
    /// Read and thrown away.
    skip: u64,
    open: bool,
    since: u64,
    known: Known,
    /// The server gives the file a new tag when it grows.
    renames: bool,
    /// The address we are redirected to is only valid once, so the first one is asked directly.
    once: bool,
    /// The last time the whole file came, although we asked for a part. Then every new request starts over
    /// from the beginning.
    whole: bool,
}

/// What was last read, and where in the file it ends.
#[derive(Default)]
struct Known {
    end: u64,
    data: Vec<u8>,
}

impl Known {
    fn add(&mut self, at: u64, data: &[u8]) {
        if at != self.end {
            if data.len() < KNOWN {
                return; // The previous one says more.
            }
            self.data.clear();
        }
        self.end = at + data.len() as u64;
        self.data.extend_from_slice(&data[data.len().saturating_sub(KNOWN)..]);
        self.data.drain(..self.data.len().saturating_sub(KNOWN));
    }

    fn start(&self) -> u64 {
        self.end - self.data.len() as u64
    }
}

enum Source {
    Unknown,
    /// `finite`: the server said how long it is, but cannot give parts.
    Live { open: bool, finite: bool, format: Format, given: Given },
    File(File),
    Hls(Box<Hls>),
    /// RTSP and others with a protocol of their own.
    Direct(Box<dyn Direct>),
    Udp(Box<udp::Channel>),
    /// A thread of its own reads, and it is possible to pause and seek.
    Shifted(Shift),
    /// The same, in segments from a list.
    ShiftedList(Box<list::Shift>),
    /// Video and audio from separate addresses.
    Pair(Box<Pair>),
    /// A recording reads from the same ring.
    Follow(Follower),
}

/// What has arrived on the connection, to recognize a file that starts over.
#[derive(Default)]
struct Given {
    begins: Vec<u8>,
    count: u64,
    /// How many times in a row the same position in the file could not be passed.
    stuck: usize,
}

impl Given {
    fn add(&mut self, data: &[u8]) {
        self.count += data.len() as u64;
        self.begins.extend_from_slice(&data[..data.len().min(ALIKE - self.begins.len().min(ALIKE))]);
    }
}

/// What a new connection turned out to give.
enum Again {
    /// Something new: a channel.
    New,
    /// The same file once more, which is now at the point where it was interrupted, or at the end.
    Onward,
    End,
}

pub struct Feed {
    /// What is being read, and the list that led there.
    url: Url,
    origin: Option<Url>,
    client: Client,
    source: Source,
    /// The beginning, which was read to see what it is, and the title that came in it.
    head: Vec<u8>,
    title: Option<String>,
    quiet: Quiet,
    backoff: Backoff,
    cause: Option<Cause>,
    patience: Patience,
}

/// Something with tags that is not a web page.
fn is_xml(data: &[u8]) -> bool {
    let text = data.trim_ascii_start();
    text.starts_with(b"<") && !text.get(1..5).is_some_and(|t| t.eq_ignore_ascii_case(b"html") || t.eq_ignore_ascii_case(b"!doc"))
}

fn format(data: &[u8]) -> Option<Format> {
    let text = data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(data);
    if text.starts_with(b"#EXTM3U") || is_xml(text) && super::dash::looks_like(text) {
        return Some(Format::List);
    }
    if data.starts_with(&[0x1a, 0x45, 0xdf, 0xa3]) {
        return Some(Format::Mkv);
    }
    if crate::demux::mp4::looks_like(data) {
        return Some(Format::Mp4);
    }
    if music::ogg::looks_like(data) {
        return Some(Format::Ogg);
    }
    if music::flac::looks_like(data) || music::pcm::looks_like(data) {
        return Some(Format::Music);
    }
    if crate::demux::bare::looks_like(data) && crate::demux::bare::is_sure(data) {
        return Some(Format::Sound);
    }
    let sync = |at: usize| data.get(at) == Some(&0x47);
    if (0..data.len().saturating_sub(376)).any(|at| sync(at) && sync(at + 188) && sync(at + 376)) {
        return Some(Format::Ts);
    }
    if crate::demux::flv::looks_like(data) {
        return Some(Format::Flv);
    }
    crate::demux::auto::knows(data).then_some(Format::Other)
}

/// The source for addresses that are not HTTP.
fn other(address: &str, options: &Options) -> Result<Option<Source>, Error> {
    Ok(Some(if rtsp::is_rtsp(address) {
        Source::Direct(Box::new(rtsp::new(address, options.waits)?))
    } else if rtmp::is_rtmp(address) {
        Source::Direct(Box::new(rtmp::new(address, options.waits)?))
    } else if (udp::is_channel(address) || srt::is_srt(address)) && options.proxy.is_some() {
        return Err(Kind::Unsupported("UDP does not go through a proxy").into());
    } else if srt::is_srt(address) {
        Source::Direct(Box::new(srt::new(address, options.waits)?))
    } else if udp::is_channel(address) {
        Source::Udp(Box::new(udp::Channel::new(address)?))
    } else {
        return Ok(None);
    }))
}

impl Drop for Feed {
    fn drop(&mut self) {
        if !matches!(self.source, Source::Unknown | Source::Follow(_)) {
            self.client.close();
            self.client.options.servers.leave(&self.url.host, self.url.port);
        }
    }
}

impl Feed {
    /// Only parses the address. The connection is made at the first read.
    pub fn new(address: &str, options: Options) -> Result<Self, Error> {
        let (url, source) = match other(address, &options)? {
            Some(source) => (udp::no_url(), source),
            None => (Url::parse(address)?, Source::Unknown),
        };
        Ok(Self::with(url, source, options, Cancel::new().map_err(|e| Kind::Io(e.kind()))?))
    }

    fn with(url: Url, source: Source, options: Options, cancel: Cancel) -> Self {
        let quiet = Quiet::new(&options);
        let shown = options.servers.quiet(&url.host, url.port);
        Self {
            url,
            origin: None,
            source,
            head: Vec::new(),
            title: None,
            cause: None,
            patience: Patience { supply: Supply::default(), usual: options.silence.as_secs_f64(), opening: 0.0, wait: 0.0, hasty: None, shown, relay: options.relay },
            quiet,
            backoff: Backoff::new(options.waits),
            client: Client::new(options, cancel),
        }
    }

    /// The video from one address and the audio from another, with the same times. They get a
    /// connection each. Such a live stream is not kept for seeking.
    pub fn pair(mut picture: Self, mut sound: Self) -> Self {
        let client = picture.client.split();
        picture.client.options.timeshift = 0;
        sound.client.options.timeshift = 0;
        sound.client.join_notes(&client);
        sound.client.vault = client.vault.clone();
        Self {
            url: picture.url.clone(), origin: None, client, head: Vec::new(), quiet: Quiet::new(&picture.client.options), backoff: Backoff::new(1.0), cause: None, title: None,
            patience: Patience { supply: picture.supply(), ..picture.patience }, source: Source::Pair(Box::new(Pair::new(picture, sound))),
        }
    }

    /// The stream that is behind, for video and audio from separate addresses. With `only`
    /// just that one is read.
    pub fn turn(&mut self, lane: usize, only: bool) {
        if let Source::Pair(pair) = &mut self.source {
            pair.turn(lane, only);
        }
    }

    /// The length of the file that the last read data came from.
    pub fn length_here(&self) -> Option<u64> {
        if let Source::Pair(pair) = &self.source { pair.length_here() } else { self.length() }
    }

    /// To a position in the file of the video, or of the audio.
    pub fn seek_in(&mut self, lane: usize, offset: u64) -> Result<(), Error> {
        if let Source::Pair(pair) = &mut self.source { pair.seek(lane, offset) } else { self.seek(offset) }
    }

    /// Makes everything that waits let go at once.
    pub fn cancel(&self) -> Cancel {
        self.client.cancel().clone()
    }

    /// May a segment that has been started begin again in a lighter quality, as `Chunk::Again`?
    pub fn redo(&mut self, may: bool) {
        match &mut self.source {
            Source::Hls(hls) => hls.may_redo = may,
            Source::ShiftedList(shift) => shift.redo(may),
            _ => {}
        }
    }

    /// This is where the player says how much it has left.
    pub fn supply(&self) -> Supply {
        self.patience.supply.clone()
    }

    /// How long the server has been silent and then continued.
    pub fn quiet(&self) -> f64 {
        self.client.options.servers.quiet(&self.url.host, self.url.port).max(self.patience.shown)
    }

    /// What an earlier time said about the same thing.
    pub fn expect_quiet(&mut self, seconds: f64) {
        self.patience.shown = self.patience.shown.max(seconds);
    }

    /// Why the latest read did not work at all.
    pub fn cause(&self) -> Option<Cause> {
        self.cause
    }

    /// How many bits per second the network has managed, when that can be known.
    pub fn speed(&self) -> Option<u64> {
        match &self.source {
            Source::Hls(hls) => hls.speed(),
            Source::Pair(pair) => pair.picture.speed(),
            Source::ShiftedList(shift) => shift.speed(),
            _ => None,
        }
    }

    /// How many bits per second the network managed last time.
    pub fn expect(&mut self, speed: Option<u64>) {
        self.client.options.expected = speed;
        if let Source::Pair(pair) = &mut self.source {
            pair.picture.expect(speed);
        }
    }

    /// How the stream is encrypted, as far as it has been read. Whoever reads from here can wait for
    /// keys: they are fetched between the reads.
    pub fn vault(&self) -> Vault {
        self.client.vault.serve();
        self.client.vault.clone()
    }

    pub fn trouble(&self) -> Trouble {
        self.client.trouble().clone()
    }

    /// How long we have waited for the server so far, in total.
    pub fn waited(&self) -> Duration {
        self.client.waited()
    }

    pub fn notes(&self) -> Notes {
        self.client.notes().clone()
    }

    /// The length of the file in bytes, when it is possible to read anywhere in it.
    pub fn length(&self) -> Option<u64> {
        match &self.source {
            Source::File(file) => Some(file.total),
            Source::Pair(pair) => pair.picture.length(),
            _ => None,
        }
    }

    /// The playlist or the protocol that the stream comes through.
    pub fn list(&self) -> Option<&'static str> {
        match &self.source {
            Source::Hls(hls) => Some(if hls.is_dash() { "DASH" } else { "HLS" }),
            Source::Direct(direct) => Some(direct.name()),
            Source::Pair(pair) => pair.picture.list(),
            Source::Shifted(shift) => shift.list,
            Source::ShiftedList(shift) => Some(shift.name),
            _ => None,
        }
    }

    /// The whole duration in 90 kHz, when it is not in the stream itself.
    pub fn duration(&self) -> Option<i64> {
        match &self.source {
            Source::Hls(hls) => hls.duration(),
            Source::Pair(pair) => pair.picture.duration(),
            _ => None,
        }
    }

    /// Is it possible to seek to a time without knowing where in the file it is?
    pub fn can_seek_time(&self) -> bool {
        match &self.source {
            Source::Hls(hls) => hls.can_seek(),
            Source::Pair(pair) => pair.can_seek_time(),
            Source::Shifted(shift) => shift.window().is_some(),
            Source::ShiftedList(shift) => shift.window().is_some(),
            _ => false,
        }
    }

    /// From and to which time it is possible to seek in a live stream, in 90 kHz.
    pub fn window(&self) -> Option<(i64, i64)> {
        match &self.source {
            Source::Hls(hls) => hls.window(),
            Source::Pair(pair) => pair.picture.window(),
            Source::Shifted(shift) => shift.window(),
            Source::ShiftedList(shift) => shift.window(),
            _ => None,
        }
    }

    /// From and to which time something is saved, in 90 kHz.
    pub fn range(&self) -> Option<(i64, i64)> {
        match &self.source {
            Source::Shifted(shift) => shift.range(),
            Source::ShiftedList(shift) => shift.range(),
            _ => None,
        }
    }

    /// Is it a live stream, which does not wait for us?
    pub fn is_live(&self) -> bool {
        match &self.source {
            Source::Unknown | Source::File(_) => false,
            Source::Live { finite, .. } => !finite,
            Source::Hls(hls) => hls.duration().is_none(),
            Source::Pair(pair) => pair.picture.is_live(),
            Source::Direct(_) | Source::Udp(_) | Source::Shifted(_) | Source::ShiftedList(_) | Source::Follow(_) => true,
        }
    }

    /// Does it come in segments, from a list?
    pub fn is_list(&self) -> bool {
        match &self.source {
            Source::Pair(pair) => pair.picture.is_list(),
            Source::Hls(_) | Source::ShiftedList(_) | Source::Follow(Follower::List(_)) => true,
            _ => false,
        }
    }

    /// The video is not to be shown. Applies before the first read.
    pub fn only_sound(&mut self, only: bool) {
        self.client.options.only_sound = only;
    }

    /// The languages of the audio, in the order they are wanted. Applies before the first read.
    pub fn prefer(&mut self, languages: &[String]) {
        self.client.options.languages = languages.to_vec();
        if let Source::Pair(pair) = &mut self.source {
            pair.picture.prefer(languages);
        }
    }

    /// Audio and subtitles that are separate. Only what is chosen is fetched.
    pub fn listed(&self) -> Vec<Listed> {
        match &self.source {
            Source::Hls(hls) => hls.listed(),
            Source::Pair(pair) => pair.picture.listed(),
            Source::ShiftedList(shift) => shift.listed(),
            Source::Follow(Follower::List(follow)) => follow.listed(),
            _ => Vec::new(),
        }
    }

    /// Fetches one of them, from about `now`, or none. The number is `Listed::lane`.
    pub fn choose(&mut self, text: bool, lane: Option<usize>, now: Option<i64>) {
        match &mut self.source {
            Source::Hls(hls) => hls.choose(text, lane, now),
            Source::Pair(pair) => pair.picture.choose(text, lane.filter(|l| *l != PAIR), now),
            Source::ShiftedList(shift) => shift.choose(text, lane, now),
            _ => {}
        }
    }

    /// The computer cannot keep up with pictures of this many rows. If there is a lighter
    /// variant, it is used from the next segment.
    pub fn lighten(&mut self, height: usize) {
        match &mut self.source {
            Source::Hls(hls) => hls.lighten(height),
            Source::Pair(pair) => pair.picture.lighten(height),
            Source::ShiftedList(shift) => shift.lighten(height),
            _ => {}
        }
    }

    /// The next read starts with `Chunk::At`, at or before `time`.
    pub fn seek_time(&mut self, time: i64) {
        match &mut self.source {
            Source::Hls(hls) => hls.seek(&mut self.client, time),
            Source::Pair(pair) => pair.seek_time(time),
            Source::Shifted(shift) => shift.seek(time),
            Source::ShiftedList(shift) => shift.seek(time),
            _ => {}
        }
    }

    /// Does `Chunk::At` mean anything to someone who is not playing? Not in a live stream, unless it is
    /// saved.
    pub(crate) fn has_place(&self) -> bool {
        !self.is_live() || matches!(self.source, Source::Follow(_))
    }

    /// How many segments were not on the server, and were skipped.
    pub(crate) fn missing(&self) -> u64 {
        match &self.source {
            Source::Hls(hls) => hls.missing(),
            Source::Pair(pair) => pair.missing(),
            _ => 0,
        }
    }

    /// Where in the film the next segment from the list begins, in 90 kHz.
    pub(crate) fn place_in_list(&self) -> Option<i64> {
        if let Source::Hls(hls) = &self.source { Some((hls.first() * 90_000.0) as i64) } else { None }
    }

    /// A live stream straight from the network, which can be saved.
    fn is_whole(&self) -> bool {
        match &self.source {
            Source::Hls(hls) => hls.duration().is_none(),
            Source::Live { finite, format, .. } => !finite && matches!(format, Format::Ts | Format::Sound),
            Source::Direct(_) | Source::Udp(_) => true,
            _ => false,
        }
    }

    /// The list and the connection, for whoever saves.
    pub(super) fn parts(&mut self) -> Option<(&mut Hls, &mut Client)> {
        if let Source::Hls(hls) = &mut self.source { Some((hls, &mut self.client)) } else { None }
    }

    pub(super) fn note(&self, note: Note) {
        self.client.note(note);
    }

    /// Should what arrives be saved, if it is a live stream?
    pub fn is_kept(&self) -> bool {
        self.client.options.timeshift > 0
    }

    /// From here the same thing can be read once more, when it is saved.
    pub fn tail(&self) -> Option<Tail> {
        let from = match &self.source {
            Source::Shifted(shift) => Kept::Whole(shift.tail()),
            Source::ShiftedList(shift) => Kept::List(shift.tail()),
            _ => return None,
        };
        Some(Tail { from, options: self.client.options.clone(), trouble: self.trouble(), vault: self.vault() })
    }

    pub(super) fn follow(follow: Follower, options: Options, cancel: Cancel, vault: Vault) -> Self {
        let mut this = Self::with(udp::no_url(), Source::Follow(follow), options, cancel);
        this.client.vault = vault;
        this
    }

    /// The packet with the time `raw` in the stream is shown at `time`.
    pub fn placed(&mut self, raw: u64, time: i64) {
        match &mut self.source {
            Source::Shifted(shift) => shift.placed(raw, time),
            Source::ShiftedList(shift) => shift.placed(time),
            _ => {}
        }
    }

    /// After `seek_time`: which time in the stream is which in the player.
    pub fn landing(&mut self) -> Option<(u64, i64)> {
        match &mut self.source {
            Source::Shifted(shift) => shift.landing(),
            Source::Follow(Follower::Whole(follow)) => follow.landing.take(),
            _ => None,
        }
    }

    /// Has there been a pause or a seek backward? Then there is nothing to catch up on.
    pub fn is_behind(&self) -> bool {
        match &self.source {
            Source::Shifted(shift) => shift.is_behind(),
            Source::ShiftedList(shift) => shift.is_behind(),
            _ => false,
        }
    }

    pub fn seek(&mut self, offset: u64) -> Result<(), Error> {
        let Source::File(file) = &mut self.source else { return Err(Kind::Unsupported("seeking here").into()) };
        self.head.clear();
        // What is already to be thrown away lies between the server and `offset`.
        let server = file.offset - file.skip;
        if file.open && offset >= server && (file.whole || offset - server <= NEAR) {
            file.skip = offset - server;
        } else {
            self.client.close();
            (file.open, file.skip, file.since) = (false, 0, 0);
        }
        file.offset = offset;
        Ok(())
    }

    pub fn read(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        let result = self.next(out);
        self.cause = result.as_ref().err().map(Error::cause);
        if result.is_err() || result == Ok(Chunk::End) {
            self.client.close(); // The account should be free when we are not reading.
            match &mut self.source {
                Source::Direct(direct) => direct.close(),
                Source::Udp(channel) => channel.close(),
                _ => {}
            }
        }
        result
    }

    fn next(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        if matches!(self.source, Source::Unknown) {
            self.start()?;
        }
        if self.client.options.timeshift > 0 && self.is_whole() {
            let inner = Self {
                url: self.url.clone(),
                origin: self.origin.clone(),
                source: std::mem::replace(&mut self.source, Source::Unknown),
                head: std::mem::take(&mut self.head),
                title: self.title.take(),
                quiet: Quiet::new(&self.client.options),
                backoff: std::mem::replace(&mut self.backoff, Backoff::new(1.0)),
                cause: None,
                patience: Patience { supply: self.patience.supply.clone(), ..self.patience },
                client: self.client.split(),
            };
            let options = &self.client.options;
            self.source = match inner.source {
                Source::Hls(_) => Source::ShiftedList(Box::new(list::Shift::new(inner, options))),
                _ => Source::Shifted(Shift::new(inner, options)),
            };
        }
        if self.client.vault.has_work() && let Some(chunk) = self.unlock()? {
            return Ok(chunk);
        }
        if !self.head.is_empty() {
            let count = out.len().min(self.head.len());
            out[..count].copy_from_slice(&self.head[..count]);
            self.head.drain(..count);
            if let Source::File(file) = &mut self.source {
                file.known.add(file.offset, &out[..count]);
                file.offset += count as u64;
            }
            return Ok(Chunk::Data(count));
        }
        if let Some(title) = self.title.take() {
            let count = title.floor_char_boundary(out.len());
            out[..count].copy_from_slice(&title.as_bytes()[..count]);
            return Ok(Chunk::Title(count));
        }
        match &mut self.source {
            Source::Unknown => Ok(Chunk::End),
            Source::Hls(hls) => hls.read(&mut self.client, out),
            Source::Direct(direct) => direct.read(&mut self.client, out),
            Source::Udp(channel) => channel.read(&mut self.client, out),
            Source::Shifted(shift) => shift.read(out),
            Source::ShiftedList(shift) => shift.read(out),
            Source::Pair(pair) => pair.read(out),
            Source::Follow(Follower::Whole(follow)) => follow.read(out),
            Source::Follow(Follower::List(follow)) => follow.read(out),
            Source::File(_) => self.file(out),
            Source::Live { .. } => self.live(out),
        }
    }

    /// Does the system decrypt this? Then it may not be saved to a file.
    pub(super) fn is_sealed(&self) -> bool {
        self.client.vault.is_sealed()
    }

    /// Fetches what is waiting at the license server when everything has already been read.
    pub fn license(&mut self) {
        if !matches!(self.source, Source::Shifted(_) | Source::ShiftedList(_) | Source::Follow(_)) {
            let _ = license::fetch(&mut self.client);
        }
    }

    /// The demuxer is waiting for a key. It is fetched on the stream's own connection, which is always the
    /// only one, and then things continue where they were. Nothing when it is someone else's business.
    fn unlock(&mut self) -> Result<Option<Chunk>, Error> {
        match &mut self.source {
            Source::Hls(hls) => {
                hls.let_go(&mut self.client);
                license::fetch(&mut self.client)?;
            }
            Source::File(file) => {
                self.client.close();
                (file.open, file.skip, file.since) = (false, 0, 0);
                license::fetch(&mut self.client)?;
            }
            Source::Live { open, finite, format: Format::Mp4, given } if *open => {
                // It can only be read from the beginning, so it starts over.
                let (finite, read) = (*finite, given.count - self.head.len() as u64);
                self.client.close();
                license::fetch(&mut self.client)?;
                self.start()?;
                if !finite {
                    return Ok(Some(Chunk::Lost));
                }
                self.pass(read)?;
            }
            // Another thread has the connection.
            Source::Shifted(_) | Source::ShiftedList(_) | Source::Follow(_) if self.client.vault.is_waiting() => {}
            _ => return Ok(None),
        }
        self.client.cancel().check()?;
        self.client.vault.rest(NAP);
        Ok(Some(Chunk::Nothing))
    }

    /// Up to where we had come in a file that has just been opened from the beginning.
    fn pass(&mut self, count: u64) -> Result<(), Error> {
        if matches!(self.source, Source::File(_)) {
            return self.seek(count);
        }
        let mut left = count;
        let mut part = vec![0; LOOK];
        loop {
            let old = left.min(self.head.len() as u64);
            self.head.drain(..old as usize);
            left -= old;
            if left == 0 {
                return Ok(());
            }
            let read = self.quiet.read(&mut self.client, &mut part)?;
            if read == 0 {
                return Err(Error::from(Kind::Closed).at(&self.url));
            }
            self.head.extend_from_slice(&part[..read]);
            if let Source::Live { given, .. } = &mut self.source {
                given.add(&part[..read]);
            }
        }
    }

    /// The first connection. An account that was just used on another
    /// channel can say no for a little while, hence several attempts.
    fn start(&mut self) -> Result<(), Error> {
        // After a channel change, 403 can be our own old connection that is still counted.
        let just_left = self.client.options.servers.just_left(&self.url.host, self.url.port);
        loop {
            match self.open() {
                Ok(source) => {
                    self.source = source;
                    self.backoff.working(Instant::now());
                    self.client.tell(None);
                    return Ok(());
                }
                Err(error) => {
                    self.client.close();
                    let maybe_full = just_left && error.cause() == Cause::Blocked && matches!(error.kind, Kind::Status { code: 403, .. });
                    if maybe_full && !self.client.gives_up(&error) && self.backoff.failures() + 1 < FULL_TRIES {
                        self.client.tell(Some(error));
                        let wait = self.backoff.again();
                        self.client.rest_for(wait)?;
                        continue;
                    }
                    // If the server drops the new one while it still counts the old one, it is because of what we closed.
                    let ours = just_left && self.backoff.failures() == 0 && error.is_broken();
                    let wait = self.backoff.refused(&error);
                    if error.is_final() || self.client.gives_up(&error) || self.backoff.is_enough(&error, FIRST_TRIES) {
                        return Err(error);
                    }
                    if !ours {
                        self.client.tell(Some(error));
                    }
                    self.client.rest_for(wait)?;
                }
            }
        }
    }

    /// Asks and reads enough to see what it is.
    fn ask(&mut self) -> Result<(Head, Url, Format), Error> {
        let begun = Instant::now();
        // Other players ask this way too, and the response shows whether it is possible to seek.
        let url = self.url.clone();
        let (head, url) = match self.client.get_titled(&url, Some((0, None))) {
            Err(Error { kind: Kind::Status { code: 416, .. }, .. }) => self.client.get_titled(&url, None)?,
            result => result?,
        };
        self.quiet = Quiet::new(&self.client.options);
        self.head.clear();
        let mut part = vec![0; LOOK];
        loop {
            let count = self.quiet.read(&mut self.client, &mut part).map_err(|e| e.at(&url))?;
            self.head.extend_from_slice(&part[..count]);
            self.title = self.client.title().or(self.title.take());
            if let Some(format) = format(&self.head) {
                self.patience.opening = begun.elapsed().as_secs_f64();
                return Ok((head, url, format));
            }
            // In XML there can be other things before what says what it is.
            let words = matches!(self.head.first(), Some(b'<' | b'{')) && !(is_xml(&self.head) && self.head.len() < LOOK / 2);
            if count == 0 || self.head.len() >= LOOK || words {
                let listed = head.content_type.ends_with("mpegurl") || head.content_type.ends_with("scpls");
                let found = if pointer::is_bare_hls(&self.head) {
                    self.head.splice(..0, *b"#EXTM3U\n");
                    Some(Format::List)
                } else {
                    pointer::entries(&self.head, listed, count == 0).map(|_| Format::Pointer)
                };
                if let Some(format) = found {
                    return Ok((head, url, format));
                }
                let kind = if self.head.is_empty() { Kind::Closed } else { Kind::NotMedia };
                return Err(Error::from(kind).because(Cause::from_page(&self.head)).at(&url));
            }
        }
    }

    fn open(&mut self) -> Result<Source, Error> {
        self.url = self.origin.take().unwrap_or_else(|| self.url.clone());
        self.look(0, &mut 0)
    }

    /// Tries what the list points to, one after another, until something can be opened and gives data.
    fn point(&mut self, from: &Url, entries: Vec<String>, depth: usize, asked: &mut usize) -> Result<Source, Error> {
        let origin = self.url.clone();
        let mut first = None;
        for entry in entries {
            self.client.close(); // The previous connection has ended before the next one begins.
            self.head.clear();
            if depth >= pointer::DEPTH || *asked >= pointer::MOST {
                break;
            }
            let result = pointer::allowed(&entry, &self.client.options.follow).and_then(|()| {
                let source = other(&entry, &self.client.options)?;
                *asked += 1;
                match source {
                    Some(mut source) => {
                        self.url = origin.clone();
                        self.head = match &mut source {
                            Source::Direct(direct) => direct.begin(&mut self.client)?,
                            Source::Udp(channel) => channel.begin(&mut self.client)?,
                            _ => Vec::new(),
                        };
                        Ok(source)
                    }
                    None => {
                        self.url = from.join(&entry)?;
                        self.look(depth + 1, asked)
                    }
                }
            });
            match result {
                Ok(source) => {
                    self.origin = Some(origin);
                    return Ok(source);
                }
                Err(error) if error.is_cancelled() => return Err(error),
                // Something that may pass is worth a new attempt, whatever the others said.
                Err(error) => {
                    let passing = matches!(error.cause(), Cause::Full | Cause::Down | Cause::Silent | Cause::Unreachable);
                    if first.is_none() || passing { first = Some(error) }
                }
            }
        }
        self.url = origin;
        Err(first.unwrap_or(Kind::Pointless.into()).at(from))
    }

    fn look(&mut self, depth: usize, asked: &mut usize) -> Result<Source, Error> {
        let (head, url, format) = self.ask()?;
        if format == Format::Pointer {
            let entries = pointer::entries(&self.head, true, self.head.len() < LOOK).unwrap_or_default();
            return self.point(&url, entries, depth, asked);
        }
        if format == Format::List {
            let begun = std::mem::take(&mut self.head);
            let text = self.client.rest(&head, begun, playlist::MAX, "the playlist").map_err(|e| e.at(&url))?;
            if let Some(entries) = pointer::entries(&text, false, true) {
                return self.point(&url, entries, depth, asked);
            }
            let mut hls = Hls::new(&mut self.client, self.url.clone(), url, &text)?;
            hls.supply = self.patience.supply.clone();
            return Ok(Source::Hls(Box::new(hls)));
        }
        let total = match head.range {
            // The titles are in the middle of the data, so the positions do not match.
            _ if self.client.is_titled() => None,
            Some((0, total)) if head.status == 206 => total,
            _ => head.length.filter(|_| head.ranges),
        };
        if let Some(total) = total {
            let file = File { url, total, age: head.age(), etag: head.etag, offset: 0, skip: 0, open: true, since: 0, known: Known::default(), renames: false, once: false, whole: false };
            // The whole file came although we asked for a part of it, so the promise of parts is untested.
            if head.status == 206 || total <= NEAR {
                return Ok(Source::File(file));
            }
            return self.prove(file, format);
        }
        let mut given = Given::default();
        given.add(&self.head);
        Ok(Source::Live { open: true, finite: head.length.is_some(), format, given })
    }

    /// Does the server give parts of the file? That is found out by asking for the rest of it, before there
    /// has been any seek. If everything comes from the beginning again, it can only be played straight
    /// through.
    fn prove(&mut self, mut file: File, format: Format) -> Result<Source, Error> {
        let usual = hurry(&mut self.client.options);
        self.client.close();
        let from = self.head.len() as u64;
        let mut result = part(&mut self.client, &file, &file.url, from);
        if result.as_ref().is_err_and(is_gone) && file.url != self.url {
            self.client.close();
            result = part(&mut self.client, &file, &self.url, from);
            file.once = result.is_ok();
        }
        let mut begins = Vec::new();
        if result.as_ref().is_ok_and(|part| part.whole) {
            let (mut quiet, mut data) = (Quiet::new(&self.client.options), vec![0; LOOK]);
            while begins.len() < self.head.len() && let Ok(count @ 1..) = quiet.read(&mut self.client, &mut data) {
                begins.extend_from_slice(&data[..count]);
            }
        }
        rest(&mut self.client.options, usual);
        self.quiet = Quiet::new(&self.client.options);
        if self.client.cancel().is_cancelled() {
            return Err(Kind::Cancelled.into());
        }
        match result {
            Ok(part) if part.whole && self::format(&begins) == Some(format) => {
                let mut given = Given::default();
                given.add(&begins);
                self.head = begins;
                return Ok(Source::Live { open: true, finite: true, format, given });
            }
            Ok(part) if !part.whole && part.total == file.total && !part.etag.as_ref().zip(file.etag.as_ref()).is_some_and(|(a, b)| a != b) => file.url = part.url,
            // It was not possible to find out, or the file has changed. That is sorted out when it is read.
            _ => {
                self.client.close();
                file.open = false;
            }
        }
        Ok(Source::File(file))
    }

    /// A live stream in one piece. If it is interrupted it is fetched again, however long
    /// it takes: the viewer has already seen that the channel exists.
    fn live(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        let Source::Live { open, finite, format, given } = &mut self.source else { return Ok(Chunk::End) };
        if !*open {
            return Ok(Chunk::End);
        }
        // These can be read starting anywhere.
        let again = matches!(format, Format::Ts | Format::Sound | Format::Flv | Format::Ogg);
        let format = *format;
        self.patience.wait = self.backoff.coming(Instant::now()).as_secs_f64();
        let result = self.quiet.read_with(&mut self.client, out, Some(&self.patience));
        if let Some(silent) = self.quiet.healed.take().map(|s| s.as_secs_f64()).filter(|s| *s >= WORTH && *s > self.patience.shown) {
            self.patience.shown = silent;
            self.client.options.servers.heard(&self.url.host, self.url.port, silent);
        }
        // A file may simply have ended, and that is nothing to report yet.
        let ended = matches!(result, Ok(0));
        let error = match result {
            Ok(0) if *finite || !again => {
                *open = false;
                return Ok(Chunk::End);
            }
            Ok(0) => Kind::Closed.into(),
            Ok(count) => {
                given.add(&out[..count]);
                self.title = self.client.title();
                return Ok(Chunk::Data(count));
            }
            Err(error) if error.is_cancelled() || !again => return Err(error),
            Err(error) => error,
        };
        if error.kind == Kind::Timeout {
            self.patience.gave_up(self.quiet.waited.as_secs_f64(), Instant::now());
            self.client.note(Note::Quiet { silent: self.quiet.waited.as_secs_f64(), left: self.patience.supply.left(Instant::now()) });
        }
        self.client.close();
        if self.client.gives_up(&error) {
            *open = false;
            return Err(error.at(&self.url));
        }
        let error = error.at(&self.url);
        let mut wait = self.backoff.lost(Instant::now());
        if !ended || !wait.is_zero() {
            self.client.tell(Some(error.clone()));
        }
        loop {
            self.client.cancel().sleep(self.patience.before_end(wait, Instant::now()))?;
            let error = match self.ask_again() {
                Ok(new) if new == format => match self.compare(ended) {
                    Ok(Again::New) => break,
                    Ok(Again::Onward) => {
                        self.backoff.working(Instant::now());
                        self.client.tell(None);
                        return Ok(Chunk::Nothing);
                    }
                    Ok(Again::End) => {
                        self.head.clear();
                        if let Source::Live { open, .. } = &mut self.source {
                            *open = false;
                        }
                        self.client.tell(None);
                        return Ok(Chunk::End);
                    }
                    Err(error) if error.is_cancelled() => return Err(error),
                    Err(error) => error,
                },
                Ok(_) => Kind::NotMedia.into(),
                Err(error) if error.is_cancelled() => return Err(error),
                // The channel worked just now, so it is probably our own old connection that is still counted.
                Err(error) if matches!(error.kind, Kind::Status { code: 401 | 403 | 407, .. }) => error.because(Some(Cause::Full)),
                Err(error) => error,
            };
            self.client.close();
            self.head.clear();
            if matches!(&self.source, Source::Live { given, .. } if given.stuck >= FILE_TRIES) {
                return Err(error.at(&self.url));
            }
            wait = self.backoff.refused(&error);
            self.client.tell(Some(error));
        }
        if ended {
            self.client.tell(Some(error));
        }
        self.backoff.working(Instant::now());
        self.client.tell(None);
        if let Source::Live { given, .. } = &mut self.source {
            *given = Given::default();
            given.add(&self.head);
        }
        Ok(Chunk::Lost)
    }

    /// Like `ask`. Every third time the list that led here is read again, because the address in it
    /// may have expired.
    fn ask_again(&mut self) -> Result<Format, Error> {
        if self.origin.is_none() || self.backoff.failures() % 3 != 2 {
            return self.ask().map(|a| a.2);
        }
        let (url, origin) = (self.url.clone(), self.origin.clone());
        let found = self.open();
        if found.is_err() {
            (self.url, self.origin) = (url, origin);
        }
        match found? {
            Source::Live { format, .. } => Ok(format),
            _ => Err(Kind::NotMedia.into()),
        }
    }

    /// Is it the same file from the beginning once more? Servers that neither say how long it is
    /// nor can give parts do so, while a channel has new data. `ended`: the connection
    /// was closed without an error, so the file may have ended.
    fn compare(&mut self, ended: bool) -> Result<Again, Error> {
        let Source::Live { given, .. } = &mut self.source else { return Ok(Again::New) };
        if given.count < TELLS {
            return Ok(Again::New);
        }
        let mut part = vec![0; LOOK];
        let mut over = false;
        let alike = |head: &[u8], begins: &[u8]| head.iter().zip(begins).all(|(a, b)| a == b);
        while !over && self.head.len() < given.begins.len() && alike(&self.head, &given.begins) {
            let count = self.quiet.read(&mut self.client, &mut part)?;
            self.head.extend_from_slice(&part[..count]);
            over = count == 0;
        }
        if !alike(&self.head, &given.begins) || (self.head.len() as u64) < TELLS {
            return Ok(Again::New);
        }
        if ended && given.count > REPLAYED {
            return Ok(Again::End);
        }
        // Up to where we had come. Then it ends, or it continues.
        let begun = Instant::now();
        if ended {
            while !over && self.head.len() as u64 <= given.count {
                if begun.elapsed() > REPLAY_TIME {
                    return Ok(Again::End);
                }
                match self.quiet.read(&mut self.client, &mut part) {
                    Ok(count) => {
                        self.head.extend_from_slice(&part[..count]);
                        over = count == 0;
                    }
                    Err(error) if error.is_cancelled() => return Err(error),
                    Err(_) => over = true,
                }
            }
            // Something that ended and is now longer is a channel, which gives an overlap.
            return Ok(if self.head.len() as u64 > given.count { Again::New } else { Again::End });
        }
        let mut read = self.head.len() as u64;
        let mut rest = self.head.split_off((given.count.min(read)) as usize);
        while !over && rest.is_empty() {
            let count = match self.quiet.read(&mut self.client, &mut part) {
                Ok(count) => count,
                Err(error) => {
                    given.stuck += 1;
                    return Err(error);
                }
            };
            over = count == 0;
            let old = given.count.saturating_sub(read).min(count as u64) as usize;
            rest.extend_from_slice(&part[old..count]);
            read += count as u64;
        }
        if rest.is_empty() {
            return Ok(Again::End);
        }
        given.add(&rest);
        given.stuck = 0;
        self.head = rest;
        Ok(Again::Onward)
    }

    /// How long ago the file was changed when it was opened, if the server said so.
    pub fn age(&self) -> Option<Duration> {
        if let Source::File(file) = &self.source { file.age } else { None }
    }

    /// Everything has been read. Has the file grown since then? A single request, and if it does not go
    /// well the answer is no.
    pub fn more(&mut self) -> bool {
        let Source::File(file) = &mut self.source else { return false };
        if file.offset < file.total {
            return true;
        }
        let before = file.total;
        let usual = hurry(&mut self.client.options);
        let mut quiet = Quiet::new(&self.client.options);
        let url = file.url.clone();
        let mut result = reopen(&mut self.client, &mut quiet, file, &url);
        // The address we were redirected to may have expired during the film.
        if result.as_ref().is_err_and(is_gone) && url != self.url {
            self.client.close();
            result = reopen(&mut self.client, &mut quiet, file, &self.url);
        }
        rest(&mut self.client.options, usual);
        self.quiet = Quiet::new(&self.client.options);
        let more = result.is_ok() && file.total > before;
        if !more {
            self.client.close();
            (file.open, file.skip) = (false, 0);
        }
        more
    }

    fn file(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        let Source::File(file) = &mut self.source else { return Ok(Chunk::End) };
        // The address we were redirected to said no, so now the first one applies.
        let mut turned = false;
        loop {
            if file.offset >= file.total {
                file.open = false;
                return Ok(Chunk::End);
            }
            let result = if file.open {
                self.quiet.read(&mut self.client, out)
            } else {
                self.quiet = Quiet::new(&self.client.options);
                // The address we were redirected to may have expired, but saves a request.
                let first = turned || (self.backoff.failures() % 2 == 0) == file.once;
                let url = if first { self.url.clone() } else { file.url.clone() };
                match reopen(&mut self.client, &mut self.quiet, file, &url) {
                    Ok(()) => {
                        file.once |= std::mem::take(&mut turned);
                        continue;
                    }
                    Err(error) if is_gone(&error) && url != self.url && self.backoff.failures() == 0 => {
                        self.client.close();
                        turned = true;
                        continue;
                    }
                    Err(error) => Err(error),
                }
            };
            let error = match result {
                Ok(0) => Error::from(Kind::Closed),
                Ok(count) => {
                    file.since += count as u64;
                    let skip = file.skip.min(count as u64) as usize;
                    file.skip -= skip as u64;
                    if skip == count {
                        // If the whole file comes there may be a long way left, and someone may seek again in the meantime.
                        if file.skip > NEAR {
                            return Ok(Chunk::Nothing);
                        }
                        continue;
                    }
                    // Only now has it come further. Otherwise one that is interrupted on the way there could start over
                    // forever.
                    if file.since >= PROGRESS || file.offset + (count - skip) as u64 >= file.total {
                        self.backoff.working(Instant::now());
                    }
                    out.copy_within(skip..count, 0);
                    let count = (count - skip).min((file.total - file.offset) as usize);
                    file.known.add(file.offset, &out[..count]);
                    file.offset += count as u64;
                    return Ok(Chunk::Data(count));
                }
                Err(error) => error,
            };
            // After a seek the server may drop the new one while it still counts the one we closed.
            let ours = self.client.just_left() && file.since == 0 && self.backoff.failures() == 0 && error.is_broken();
            self.client.close();
            (file.open, file.skip, file.since) = (false, 0, 0);
            if std::mem::take(&mut turned) {
                self.backoff.again(); // Both said no, and that is two attempts.
            }
            let wait = self.backoff.refused(&error);
            let hopeless = error.is_final() && !matches!(error.kind, Kind::Status { .. });
            if hopeless || self.client.gives_up(&error) || self.backoff.failures() >= FILE_TRIES {
                return Err(error.at(&self.url));
            }
            if !ours {
                self.client.tell(Some(error.at(&self.url)));
            }
            self.client.rest_for(wait)?;
        }
    }
}

/// Shorter time limits than usual. Returns the usual ones, for `rest`.
fn hurry(options: &mut Options) -> [Duration; 3] {
    [&mut options.connect_timeout, &mut options.response_timeout, &mut options.silence].map(|time| std::mem::replace(time, MORE_TIME.min(*time)))
}

fn rest(options: &mut Options, usual: [Duration; 3]) {
    [options.connect_timeout, options.response_timeout, options.silence] = usual;
}

/// The response from an address that has expired.
fn is_gone(error: &Error) -> bool {
    matches!(error.kind, Kind::Status { code: 401 | 403 | 404 | 410, .. })
}

/// A response with the file from a position to the end. If the whole file came, the position is near
/// the beginning, and what comes before the one we wanted has to be read past.
struct Part {
    from: u64,
    total: u64,
    etag: Option<String>,
    url: Url,
    /// The whole file came, although we asked for a part.
    whole: bool,
}

fn part(client: &mut Client, file: &File, url: &Url, from: u64) -> Result<Part, Error> {
    let (head, url) = client.get(url, Some((from, None)))?;
    let (from, total, whole) = match head.range {
        Some((given, _)) if head.status == 206 && given != from => {
            return Err(Error::from(Kind::Malformed("wrong part of the file")).at(&url));
        }
        Some((_, total)) if head.status == 206 => (from, total, false),
        // A page saying that something is wrong, although the response says that everything is fine. It may
        // pass.
        _ if head.length != Some(file.total) && head.content_type.contains("html") => {
            return Err(Error::from(Kind::NotMedia).because(Cause::from_page(&client.page())).at(&url));
        }
        // An empty response says nothing about the file, and may pass as well.
        _ if head.length == Some(0) => return Err(Error::from(Kind::Closed).at(&url)),
        // The whole file instead of a part. What is read here lies far before `from`.
        _ if from > NEAR && head.length != Some(file.total) => {
            let page = client.page();
            if matches!(page.trim_ascii_start().first(), Some(b'<' | b'{')) {
                return Err(Error::from(Kind::NotMedia).because(Cause::from_page(&page)).at(&url));
            }
            if page.is_empty() {
                return Err(Error::from(Kind::Closed).at(&url));
            }
            (page.len() as u64, head.length, true)
        }
        _ => (0, head.length, true),
    };
    Ok(Part { from, total: total.unwrap_or(file.total), etag: head.etag, url, whole })
}

/// Is what we have already read still in the same position? Afterwards the response is at the point
/// where it ends.
fn is_known(client: &mut Client, quiet: &mut Quiet, known: &Known, from: u64) -> Result<bool, Error> {
    let mut at = from;
    let mut buffer = vec![0; KNOWN];
    while at < known.end {
        let to = if at < known.start() { known.start() } else { known.end };
        let most = buffer.len().min((to - at) as usize);
        let count = quiet.read(client, &mut buffer[..most])?;
        if count == 0 {
            return Err(Kind::Closed.into());
        }
        if at >= known.start() && buffer[..count] != known.data[(at - known.start()) as usize..][..count] {
            return Ok(false);
        }
        at += count as u64;
    }
    Ok(true)
}

/// Continues in the file, if it is the same file.
fn reopen(client: &mut Client, quiet: &mut Quiet, file: &mut File, url: &Url) -> Result<(), Error> {
    let other = |url: &Url| Err(Error::from(Kind::Malformed("the file has been replaced")).at(url));
    let known = &file.known;
    let joins = !known.data.is_empty() && known.end == file.offset;
    let mut found = part(client, file, url, if file.renames && joins { known.start() } else { file.offset })?;
    let mut at = found.from;
    // A recording in progress, or an archive that ends now, is the same file even though it has grown.
    // Many servers make the tag from size and time, so then what we have already read decides.
    if found.total > file.total && found.etag != file.etag {
        if known.data.is_empty() {
            return other(&found.url);
        }
        // If we last read the end it may be a long way there, and then a separate request is faster.
        if found.from > known.start() || !found.whole && known.start() - found.from > NEAR {
            client.close();
            found = part(client, file, url, known.start())?;
            if found.total <= file.total {
                return other(&found.url);
            }
        }
        if !is_known(client, quiet, known, found.from)? {
            return other(&found.url);
        }
        at = known.end;
        if file.offset < at || file.offset - at > NEAR {
            // It may have grown again, and then the tag is another one again.
            client.close();
            let total = found.total;
            found = part(client, file, url, file.offset)?;
            if found.total < total {
                return other(&found.url);
            }
            at = found.from;
        }
        file.renames = true;
    } else {
        // Mirrors of the same file can have different tags.
        let tags = file.etag.as_ref().zip(found.etag.as_ref()).filter(|_| found.url.same_place(&file.url));
        if found.total < file.total || tags.is_some_and(|(a, b)| a != b) {
            return other(&found.url);
        }
    }
    (file.skip, file.whole) = (file.offset - at, found.whole);
    (file.open, file.url, file.total, file.etag) = (true, found.url, found.total, found.etag.or(file.etag.take()));
    client.tell(None);
    Ok(())
}
