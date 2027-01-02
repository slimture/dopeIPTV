//! Holds readers, decoders and sound together. One thread reads, one decodes pictures and one decodes
//! and plays sound. The owner of the window asks `poll` what should be shown.
mod behind;
mod captions;
mod hurry;
mod clock;
mod control;
mod distance;
mod ease;
mod effects;
pub mod fault;
mod feed;
pub(crate) mod fields;
mod gapless;
mod glimpse;
mod growth;
pub(crate) mod join;
mod leap;
mod load;
mod locked;
pub mod memory;
mod measure;
mod pace;
pub mod pulse;
mod record;
pub mod sealed;
mod reel;
mod refused;
mod songs;
mod sound;
mod subtitles;
mod tape;
mod tidy;
pub mod tracks;
mod trial;
mod trim;
pub mod unplayable;

use crate::audio::{Sink, decoder, effects::Wanted, scope::Scope};
use crate::demux::{chapters::{self, Chapter}, keys::Keys, Codec, ColourInfo, Demuxer, Lock, Packet, PageKind, TextPage, Track, auto::Auto};
use crate::net::patience::{Supply, WORTH};
use crate::net::{Cause, Chunk, Feed, Listed, cancel::Cancel, http::{Note, Notes, Trouble}, shift::Tail};
use crate::protect::widevine::Stage;
use crate::protect::{Protection, Vault};
use crate::record::{Fail, Recording, Tap, source};
use crate::text::{self, Cue, Look};
use crate::video::spare::{Spare, Use};
use crate::video::card::{self, Route};
use crate::video::{Decoder, Picture, Pixels, budget, effort};
use behind::Behind;
use captions::Captions;
use hurry::Hurry;
use distance::Distance;
pub use effects::{Even, MOST_BAND, MOST_VOLUME};
pub use distance::MOST as MOST_BEHIND;
use clock::{Clock, Factor, SECOND, ticks};
pub use control::{MOST_DELAY, MOST_SOUND_DELAY};
pub use fields::Deinterlace;
use fields::{Fields, Shot};
use gapless::Item;
use growth::Turn;
pub use gapless::Opener;
use join::{Join, Which};
use memory::Memory;
pub use load::{Load, Strain};
pub use measure::Info;
pub use pace::{FASTEST as FASTEST_DISPLAY, SLOWEST as SLOWEST_DISPLAY};
pub use subtitles::TextFrom;
pub use trial::Trial;
use pulse::{Event, Journal, Pulse};
use unplayable::Unplayable;
use tracks::{Choice, Id, Pick, Texts, Wishes};
use std::collections::VecDeque;
use std::io::{Read, Seek, SeekFrom};
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

/// This much is always read ahead. In 4K it is less than a second, so from the network the seconds
/// below also apply: a film waits for us, a live stream does not.
const AHEAD: usize = 8 << 20;
const AHEAD_FILM: f64 = 10.0;
/// More than we ever fall behind, otherwise we stop reading from the server.
const AHEAD_LIVE: f64 = 40.0;
/// Never more than this, not even when sound is missing while the picture piles up.
const MOST: usize = 64 << 20;
/// How many finished pictures there always are ahead, and at most.
const PICTURES: usize = 4;
const MOST_PICTURES: usize = 12;
/// How much memory the finished pictures may take when they are more than PICTURES. A picture in 4K
/// with ten bits is 25 MB. Phones and TV boxes have less to spare.
const PICTURE_MEMORY: usize = if cfg!(any(target_os = "android", target_os = "ios", target_os = "tvos")) { 64 << 20 } else { 256 << 20 };
/// Better to show a picture this little too early than one picture too late.
const EARLY: f64 = 0.004 * SECOND as f64;
/// Further away than this the time is a different one: the stream has jumped.
const FOREIGN: f64 = 10.0 * SECOND as f64;
/// How long the picture waits for the sound to jump too.
const JUMP_PATIENCE: Duration = Duration::from_millis(500);

/// How long pictures can be missing in a stream without sound before the clock stops.
const HUNGRY: Duration = Duration::from_millis(200);

/// How much must be there before the sound starts: without it there is a stall at once in a channel
/// that is sent in exactly real time. The first picture is shown at once anyway.
const FIRST_LEAST: f64 = 0.25;
const FIRST_MOST: f64 = 1.0;
/// How often the speed is reviewed.
const TEND: Duration = Duration::from_millis(100);

/// How long the first picture waits for the sound.
const SOUND_PATIENCE: Duration = Duration::from_millis(1500);

/// How much is read at most to learn whether it is possible to start somewhere else.
const MOST_HELD: usize = 8 << 20;

/// Instead of a time: the picture should only be decoded, because others build on it.
const HIDDEN: u64 = u64::MAX;

/// The format and description of a track, and what the file says about the colors.
type Format = (Codec, Arc<[u8]>, Option<ColourInfo>);

/// The sound is created in its own thread.
pub type OpenSink = Box<dyn FnOnce() -> Box<dyn Sink> + Send>;

pub trait ReadSeek: Read + Seek + Send {
    /// How long ago someone wrote to it, when it is a file on disk.
    fn age(&self) -> Option<Duration> {
        None
    }
}
impl<T: Read + Seek + Send + 'static> ReadSeek for T {
    fn age(&self) -> Option<Duration> {
        let written = (self as &dyn std::any::Any).downcast_ref::<std::fs::File>()?.metadata().ok()?.modified().ok()?;
        Some(written.elapsed().unwrap_or_default())
    }
}

/// If nobody has written to the file for this long it is finished.
pub(crate) const SETTLED: Duration = Duration::from_secs(60);

pub enum Source {
    /// Comes at its own pace, like a live stream. A read that has got stuck cannot be cancelled, so use
    /// `pipe` when possible.
    Stream(Box<dyn Read + Send>),
    Pipe(Box<dyn Read + Send>, Cancel),
    File(Box<dyn ReadSeek>),
    Net(Box<Feed>),
}

/// Why it could not be read.
pub(crate) enum Broken {
    Net(crate::net::Error),
    Disk(std::io::Error),
}

impl Broken {
    /// For whoever saves: without an address.
    pub fn fail(&self) -> crate::record::Fail {
        match self {
            Self::Net(error) => error.into(),
            Self::Disk(error) => crate::record::explain(error).into(),
        }
    }
}

impl std::fmt::Display for Broken {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            Self::Net(error) => error.fmt(f),
            Self::Disk(error) => error.fmt(f),
        }
    }
}

impl Source {
    /// A pipe, for example from another program.
    #[cfg(unix)]
    pub fn pipe(input: impl Read + std::os::fd::AsFd + Send + 'static) -> std::io::Result<Self> {
        let pipe = crate::net::cancel::Pipe::new(input)?;
        let cancel = pipe.cancel();
        Ok(Self::Pipe(Box::new(pipe), cancel))
    }

    /// Where what is known about how the stream is encrypted is collected.
    pub(crate) fn vault(&self) -> Vault {
        if let Self::Net(feed) = self { feed.vault() } else { Vault::default() }
    }

    pub(crate) fn next(&mut self, out: &mut [u8]) -> Result<Chunk, Broken> {
        loop {
            let result = match self {
                Self::Stream(input) | Self::Pipe(input, _) => input.read(out),
                Self::File(input) => input.read(out),
                Self::Net(feed) => return feed.read(out).map_err(Broken::Net),
            };
            match result {
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                Ok(0) => return Ok(Chunk::End),
                Ok(count) => return Ok(Chunk::Data(count)),
                Err(error) => return Err(Broken::Disk(error)),
            }
        }
    }

    pub(crate) fn go(&mut self, (lane, offset): (usize, u64)) -> Result<(), String> {
        match self {
            Self::Stream(_) | Self::Pipe(..) => Err("it is not possible to seek here".into()),
            Self::File(input) => input.seek(SeekFrom::Start(offset)).map(|_| ()).map_err(|e| e.to_string()),
            Self::Net(feed) => feed.seek_in(lane, offset).map_err(|e| e.to_string()),
        }
    }

    pub(crate) fn length(&mut self) -> Option<u64> {
        let Self::File(input) = self else { return None };
        let length = input.seek(SeekFrom::End(0)).ok();
        input.rewind().ok()?;
        length
    }

    /// Is it a file that someone may be writing to right now? If the server says nothing about it the
    /// answer is yes.
    pub(crate) fn is_fresh(&self) -> bool {
        match self {
            // The box is also a ReadSeek, and it knows nothing.
            Self::File(input) => (**input).age().is_some_and(|age| age < SETTLED),
            Self::Net(feed) => feed.age().is_none_or(|age| age < SETTLED),
            _ => false,
        }
    }

    pub(crate) fn cancel(&self) -> Option<Cancel> {
        match self {
            Self::Net(feed) => Some(feed.cancel()),
            Self::Pipe(_, cancel) => Some(cancel.clone()),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Stats {
    pub shown: u64,
    /// Pictures that came too late to be shown.
    pub dropped: u64,
    pub damaged: u64,
    /// Times data ran out and the player had to wait.
    pub stalls: u64,
    /// From start or channel change to the first picture.
    pub first_picture: Option<Duration>,
    /// Times the connection broke and a new one was opened.
    pub reconnects: u64,
    /// Packets that came once more after that, and were discarded.
    pub repeated: u64,
}

pub enum Poll {
    /// Show this one now.
    Show(Arc<Picture>),
    /// Ask again after this long at the latest.
    Wait(Duration),
    Ended,
}

struct Timed<T> {
    time: Option<i64>,
    item: T,
    /// The decoder should start over here.
    fresh: bool,
    /// The first in the next song.
    begins: bool,
    /// What the packet is: it can change in the middle of a broadcast.
    format: Option<Format>,
}

/// How long an interruption has to wait before it is written to the log. An app that changes channel
/// may close its own server just before `change`, and that is not an interruption.
const HOLD: Duration = Duration::from_millis(300);

/// What happens to an interruption that is younger than `HOLD`.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Young {
    Wait,
    Write,
    Forget,
}

/// A seek that someone asked for.
#[derive(Clone, Copy)]
struct Hop {
    to: i64,
    since: Instant,
    /// How long we had waited for the server by then.
    waited: Duration,
    /// How many seeks before this one did not have time to show anything.
    unseen: usize,
    /// Since when the picture has stood still, and whether one on the way has been shown.
    still: Instant,
    glimpsed: bool,
    haul: Haul,
}

/// What was read for a seek until its first packet with picture came.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Haul {
    pub bytes: u64,
    pub jumps: u32,
    /// The longest that one read took. It may have started before the seek.
    pub slowest: Duration,
    /// How long after the seek the packet came.
    pub landed: Option<Duration>,
}

impl Haul {
    fn read(&mut self, bytes: u64, jumps: u32, took: Duration) {
        if self.landed.is_none() {
            self.bytes += bytes;
            self.jumps += jumps;
            self.slowest = self.slowest.max(took);
        }
    }
}

#[derive(Default)]
struct State {
    video: VecDeque<Timed<Packet>>,
    audio: VecDeque<Timed<Packet>>,
    video_bytes: usize,
    audio_bytes: usize,
    has_video: bool,
    has_audio: bool,
    /// The format and description of the picture, shared between all its packets.
    picture: Option<Format>,
    /// Everything in the stream, including what is not played.
    tracks: Vec<Track>,
    audio_track: Option<u32>,
    /// The sound track that should take over when it has been fetched. Until then the previous one is
    /// heard.
    coming: Option<u32>,
    /// It was already there up to this point, when it is fetched again.
    have: Option<i64>,
    audio_pick: Pick,
    text_pick: Pick,
    /// The second subtitle, which is shown at the same time at the top.
    second_pick: Option<Id>,
    /// How each sound track should be decoded.
    sounds: Vec<(u32, Format)>,
    /// The layer in those that are from MPEG, from the packets.
    layers: Vec<(u32, u8)>,
    /// Whether the sound in a track itself says that it has objects (Atmos).
    objects: Vec<(u32, bool)>,
    /// The sound tracks that are not playing, from now onwards, for a quick change.
    spare: VecDeque<(u32, Timed<Packet>)>,
    /// Tracks that were not in the previous table, while a new choice is made.
    arrived: Vec<u32>,
    /// The next audio packet is from another track than the previous one.
    audio_begins: bool,
    texts: Texts,
    /// Closed captions in the picture.
    captions: Captions,
    /// The sound comes separately, and the picture is on its way.
    awaits_picture: bool,
    sound_begun: bool,
    /// The sound stopped short, and the picture runs by itself meanwhile.
    alone: bool,
    /// Everything has been read.
    read: bool,
    video_done: bool,
    audio_done: bool,
    pictures: VecDeque<(i64, Arc<Picture>)>,
    /// Pictures per second that the decoder states, as a fraction.
    said_rate: Option<(u32, u32)>,
    /// The time of the first whole picture after the latest break.
    begins: Option<i64>,
    /// Packets that the decoder has skipped since the latest picture was shown.
    skipped: u32,
    /// The time of the first picture, where the sound should start.
    origin: Option<i64>,
    clock: Clock,
    paused: bool,
    /// The picture is from a different time than the clock, since when.
    foreign: Option<Instant>,
    /// When the first picture was shown, until the sound has started.
    silent_since: Option<Instant>,
    /// The sound has just jumped forward.
    leap: Option<leap::Leap>,
    quit: bool,
    /// Incremented at every seek. What is on its way from before the seek is discarded.
    epoch: u64,
    /// Like `epoch`, but for the sound. It also jumps when someone has stepped.
    sound_epoch: u64,
    set: control::Settings,
    repeat: Option<control::Repeat>,
    /// This many pictures forward should be shown in spite of the pause.
    steps: u32,
    stepped: bool,
    /// The time of the picture that is visible.
    shown: Option<i64>,
    /// How far after the previous one.
    apart: i64,
    /// The next picture is taken from this time, before the one we seeked to.
    earlier: Option<i64>,
    /// Where the reader should seek.
    seek: Option<i64>,
    /// Where it should start, as soon as it is possible to know whether it can seek there.
    start: Option<i64>,
    /// Pictures before this time are decoded but not shown.
    from: Option<i64>,
    can_seek: bool,
    duration: Option<i64>,
    chapters: Vec<Chapter>,
    songs: songs::Songs,
    queue: gapless::Queue,
    /// From and to what time a live stream can be seeked.
    window: Option<(i64, i64)>,
    /// And what is saved.
    range: Option<(i64, i64)>,
    error: Option<String>,
    /// The reading could not be completed.
    gave_up: bool,
    /// Why, if it was the network or the content.
    cause: Option<Cause>,
    /// How much is left, for whoever waits for the network.
    supply: Option<Supply>,
    /// How long the server has been silent without anything being wrong.
    quiet: f64,
    /// Should what comes be saved in memory? Then it is possible to record from there.
    kept: bool,
    tail: Option<Tail>,
    /// What the network can handle, in bits per second.
    bandwidth: Option<u64>,
    stats: Stats,
    /// Which source in order. A reader that belongs to an old one stops.
    input: u64,
    started: Option<Instant>,
    trouble: Option<Trouble>,
    notes: Option<Notes>,
    /// How long the reader has waited for the server, in total.
    waited: Duration,
    /// Someone has seeked, and the picture from there has not been shown yet.
    hop: Option<Hop>,
    /// The latest picture on the way there.
    glimpse: Option<Arc<Picture>>,
    /// There have been no pictures to show since then.
    hungry: Option<Instant>,
    /// How far the decoder has taken pictures from the queue.
    taken: Option<i64>,
    /// How many bytes have arrived since data ran out, and bits per second before that.
    received: u64,
    rate_before: Option<f64>,
    /// How many bytes have arrived in all, and where the stream started.
    total: u64,
    first: Option<i64>,
    /// What is wrong with the service behind a server in the app, when the app knows it.
    behind_it: Option<Cause>,
    /// The picture and the sound respectively are encrypted in the file, and are opened with a key.
    locks: (Option<[u8; 16]>, Option<[u8; 16]>),
    /// How the stream is encrypted.
    vault: Vault,
    /// The picture and the sound respectively never come, although they exist.
    blind: bool,
    deaf: bool,
    /// The reader's latest error.
    unread: Option<String>,
    /// The key does not fit, and nothing more should be read.
    locked_out: bool,
    /// From this picture on the format can be shown again, and this error is gone.
    mended: Option<(i64, String)>,
    /// Most of the picture is broken, although it moves.
    useless: bool,
    /// The sound goes untouched to an amplifier, so the speed cannot be changed.
    untouched: bool,
    /// Data ran out then, and nothing has been played since.
    stalled: Option<Instant>,
    pulse: Pulse,
    distance: Distance,
    measured: measure::Measured,
    load: load::Meter,
    /// The test of the GPU, on what is playing now.
    trial: Option<Arc<trial::Attempt>>,
    journal: Journal,
    unplayable: Unplayable,
    /// The speed that is chosen. Applies until someone changes it, also after a channel change.
    speed: Factor,
    /// The small change that looks after the reserve, and when it was reviewed.
    ease: Factor,
    tended: Option<Instant>,
    /// Does it come from the network, and is it a live stream?
    net: bool,
    live: bool,
    /// How far picture and sound have come.
    fronts: [Option<i64>; 2],
    /// Where there is picture.
    reel: reel::Reel,
    /// Since when the picture waits for a stream without sound to get its reserve.
    filling: Option<Instant>,
    behind: Behind,
    /// When the screen changes picture, and at which change each picture should be visible.
    pace: pace::Pace,
    /// Pictures with this many rows are too heavy. The reader tells the network.
    heavy: Option<usize>,
    /// Everything that is read also goes here, while someone is recording.
    tap: Option<Tap>,
    /// The recording goes on although the player is full. What comes now is not played.
    passing: bool,
}

/// Everything that is read and decoded but not played. It can be hundreds of megabytes, and giving
/// back that much memory takes tens of milliseconds.
#[derive(Default)]
struct Heavy {
    _packets: [VecDeque<Timed<Packet>>; 2],
    _spare: VecDeque<(u32, Timed<Packet>)>,
    pictures: VecDeque<(i64, Arc<Picture>)>,
    bytes: usize,
}

impl Heavy {
    /// This little can be released at once.
    const LITTLE: usize = 1 << 20;

    /// Releases the memory in a thread of its own, so that whoever draws and answers does not wait.
    fn discard(self) {
        if self.bytes > Self::LITTLE || !self.pictures.is_empty() {
            // If a thread cannot be started it is released here.
            let _ = std::thread::Builder::new().spawn(move || drop(self));
        }
    }
}

impl State {
    /// Empties the queues. What was in them should be released when the lock has been.
    #[must_use]
    fn empty(&mut self) -> Heavy {
        Heavy {
            bytes: std::mem::take(&mut self.video_bytes) + std::mem::take(&mut self.audio_bytes),
            _packets: [std::mem::take(&mut self.video), std::mem::take(&mut self.audio)],
            _spare: std::mem::take(&mut self.spare), pictures: std::mem::take(&mut self.pictures),
        }
    }

    /// How fast it should go, everything included.
    fn rate(&self) -> f64 {
        self.speed.0 * self.ease.0 * self.pace.fit()
    }

    /// How far there is both picture and sound, and how many of them count.
    fn front(&self) -> (Option<i64>, usize) {
        match self.fronts {
            // If one of them comes separately, or never, it says nothing about the network. If the sound is
            // offset the picture before or after it is needed.
            [Some(a), Some(b)] if (a - b).abs() < 5 * SECOND => (Some((a - self.apart_by()).min(b)), 2),
            [a, b] => (a.max(b), 1),
        }
    }

    /// How many seconds there are to play.
    fn here(&self, now: Instant) -> Option<f64> {
        let (clock, front) = self.clock.now(now).zip(self.front().0)?;
        Some(((front as f64 - clock) / SECOND as f64).max(0.0))
    }

    /// How much memory the queues take. The packets themselves are included: otherwise a stream of empty
    /// ones never ends.
    fn queued(&self) -> usize {
        self.video_bytes + self.audio_bytes + (self.video.len() + self.audio.len()) * size_of::<Timed<Packet>>()
    }

    /// Has enough been read for now?
    fn full(&self) -> bool {
        let bytes = self.queued();
        let starving = self.coming.is_some() || self.has_audio && self.audio.is_empty() || self.has_video && self.video.is_empty();
        if bytes <= AHEAD || starving || !self.net {
            return bytes > MOST || bytes > AHEAD && !starving;
        }
        let enough = if self.live { AHEAD_LIVE } else { AHEAD_FILM };
        bytes > MOST || self.here(Instant::now()).is_none_or(|here| here >= enough)
    }

    /// How many seconds there must be before it starts moving.
    fn first_reserve(&self) -> f64 {
        if self.net && !self.read { self.pulse.reserve().clamp(FIRST_LEAST, FIRST_MOST) } else { 0.0 }
    }

    /// Reviews the speed: is the reserve right?
    fn tend(&mut self, now: Instant) {
        if !self.net || self.tended.is_some_and(|t| now.saturating_duration_since(t) < TEND) {
            return;
        }
        self.tended = Some(now);
        self.learn(now);
        if let Some(supply) = &self.supply {
            supply.set(self.here(now).map(|here| here / self.rate()), !self.clock.is_stopped(), now);
        }
        let (clock, front) = (self.clock.now(now), self.front().0);
        self.ease = Factor(match clock.zip(front) {
            _ if self.read || self.paused || self.untouched => 1.0,
            _ if self.clock.is_stopped() => self.ease.0,
            Some((clock, front)) if (front as f64 - clock).abs() < 60.0 * SECOND as f64 => {
                let at = clock / SECOND as f64;
                let most = self.set.most_behind.unwrap_or(MOST_BEHIND);
                // If the memory is almost full we may not fall further behind.
                let here = front as f64 / SECOND as f64 - at;
                let room = if self.video_bytes + self.audio_bytes > MOST / 4 * 3 { here } else { MOST_BEHIND };
                let wanted = self.pulse.reserve().max(self.distance.value().min(room)).min(most);
                match self.pulse.lead(at, now) {
                    Some(lead) => {
                        let given = self.pulse.given().min(most);
                        ease::speed(self.ease.0, ease::Reserve { lead, here, wanted, given, losing: self.pulse.losing(), live: self.live })
                    }
                    None => 1.0,
                }
            }
            _ => 1.0,
        });
        if self.ease.0 < 1.0 {
            self.pulse.broken();
        }
    }

    /// Watches how close to a stall the channel is, and how far behind it needs to be.
    fn learn(&mut self, now: Instant) {
        if !self.live || self.read || self.paused {
            return self.distance.rest();
        }
        if let Some(value) = self.here(now).and_then(|here| self.distance.stock(here, now)) {
            self.journal.add(Event::Distance(value), now);
        }
    }

    /// Is there enough for a picture at `time` and onwards, in a stream without sound?
    fn filled(&mut self, time: i64, now: Instant) -> bool {
        let reserve = if self.stalled.is_some() { self.pulse.refill(now) } else { self.first_reserve() };
        let since = *self.filling.get_or_insert(now);
        let enough = !self.net || self.read || self.fronts[0].is_none_or(|front| (front - time) as f64 >= ticks(reserve));
        if enough || (now - since).as_secs_f64() > reserve + 0.5 {
            self.filling = None;
            return true;
        }
        false
    }

    /// Writes what the network has done to the log, with the time it happened.
    fn note(&mut self, young: Young) {
        let Some(notes) = &self.notes else { return };
        let mut notes = notes.lock().unwrap_or_else(|e| e.into_inner());
        let is_young = |(at, note): &(Instant, Note)| matches!(note, Note::Again(error) if error.is_broken()) && at.elapsed() < HOLD;
        if young == Young::Forget {
            notes.retain(|note| !is_young(note));
        }
        let ready = notes.iter().position(is_young).filter(|_| young == Young::Wait).unwrap_or(notes.len());
        for (at, note) in notes.drain(..ready) {
            let event = match note {
                Note::Station(name) => {
                    self.songs.station(name);
                    continue;
                }
                Note::Again(error) => Event::Again(format!("{error} ({})", error.cause())),
                Note::Missing(error) => Event::Missing(error.to_string()),
                Note::Quiet { silent, left } => Event::Quiet { silent, left },
                Note::Quality { rate, height, better } => Event::Quality { rate, height, better },
                Note::Apart(error) => Event::Apart(format!("{error} ({})", error.cause())),
                Note::Disk(why) => Event::Disk(why),
            };
            self.journal.add(event, at);
        }
    }

    /// Takes in the tracks and tags that the reader has, if they are new.
    fn meet(&mut self, shared: &Shared, demuxer: &Auto, time: Option<i64>) {
        self.songs.read(demuxer.tags(), time);
        if self.tracks != demuxer.tracks() {
            let old = std::mem::replace(&mut self.tracks, demuxer.tracks().to_vec());
            self.arrived = self.tracks.iter().map(|t| t.id).filter(|id| old.iter().all(|t| t.id != *id)).collect();
            self.tapped(|tap| tap.tracks(demuxer.tracks()));
            self.describe();
            self.unplayable.changed();
            let picture = choose_track(&self.tracks, can_show).map_or(&[][..], |t| &t.pages);
            self.captions.describe(picture);
            self.reselect(shared);
            self.arrived.clear();
        }
    }

    fn reselect(&mut self, shared: &Shared) {
        let wishes = shared.wishes.lock().unwrap_or_else(|e| e.into_inner()).clone();
        self.select(&wishes);
    }

    /// The captions from the picture, and whether they were new.
    fn captioned(&mut self, shared: &Shared, (packets, new): (Vec<(i64, Packet)>, bool)) {
        for (time, packet) in packets {
            self.texts.push(tracks::CAPTIONS, time, packet);
        }
        // Only here, so that one that is chosen also gets what it has just said.
        if new {
            self.reselect(shared);
        }
    }

    /// Is there more sound to play, or on its way?
    fn more_sound(&self) -> bool {
        !self.read || !self.audio.is_empty()
    }

    fn stall(&mut self, now: Instant) {
        self.clock.stop(now);
        self.stats.stalls += 1;
        let played = self.first.zip(self.front().0).map(|(a, b)| (b - a) as f64 / SECOND as f64);
        (self.received, self.rate_before) = (0, played.filter(|p| *p > 1.0).map(|p| self.total as f64 / p));
        self.stalled = Some(now);
        self.pulse.stalled(now);
        self.distance.stalled(now);
        self.journal.add(Event::Stalled, now);
    }

    /// It goes on with this many seconds in reserve.
    fn resume(&mut self, reserve: f64, now: Instant) {
        if let Some(since) = self.stalled.take() {
            self.journal.add(Event::Resumed { after: now - since, reserve }, now);
        }
    }

    /// Discards sound that the picture has already passed, except the last of it that the decoder needs
    /// to get going.
    fn drop_heard(&mut self, now: Instant) {
        let Some(from) = self.clock.now(now).map(|t| t as i64 - SECOND / 10) else { return };
        while self.audio.front().is_some_and(|p| p.time.is_none_or(|t| t < from)) {
            self.audio_bytes -= self.audio.pop_front().map_or(0, |p| p.item.data.len());
        }
    }

    /// The picture piles up, so it is the sound that is missing and not the network.
    fn sound_missing(&self) -> bool {
        let time = |packet: Option<&Timed<Packet>>| packet.and_then(|p| p.time);
        let span = time(self.video.back()).zip(time(self.video.front())).map_or(0, |(b, a)| b - a);
        // If the sound is to be before the picture, more picture than this must lie waiting.
        let early = -self.apart_by().min(0);
        span >= SECOND + early || self.video_bytes >= if early > 0 { MOST / 2 } else { AHEAD }
    }
}

struct Shared {
    state: Mutex<State>,
    changed: Condvar,
    /// What the listener has chosen for the sound. Applies also after a channel change.
    effects: Mutex<Wanted>,
    scope: Scope,
    wishes: Mutex<Wishes>,
    keys: Mutex<Keys>,
    /// What the next channel taught us last time.
    memory: Mutex<Option<Memory>>,
    /// Where the next source should start, in seconds.
    start: Mutex<Option<f64>>,
    /// Should the picture be included? Otherwise only the sound is fetched and decoded.
    video: AtomicBool,
    /// Are interlaced pictures turned into whole ones?
    deinterlace: AtomicU8,
    /// Should the GPU decode?
    card: Mutex<card::Choice>,
    /// How many bytes the decoder may take for pictures in the computer's memory.
    memory_limit: AtomicUsize,
    /// The window that copy protected pictures are drawn in.
    stage: Mutex<Stage>,
    /// What is heard, for whoever draws the music.
    tape: Mutex<tape::Tape>,
    /// Wakes whoever asks for pictures, when it sleeps because `Player::rests` said yes.
    waker: Mutex<Option<Waker>>,
}

pub type Waker = Arc<dyn Fn() + Send + Sync>;

impl Shared {
    /// Something that can change what is visible has happened by itself.
    fn wake(&self) {
        if let Some(wake) = &*self.waker.lock().unwrap_or_else(|e| e.into_inner()) {
            wake();
        }
    }

    fn tape(&self) -> MutexGuard<'_, tape::Tape> {
        self.tape.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn wait<'a>(&self, state: MutexGuard<'a, State>) -> MutexGuard<'a, State> {
        self.changed.wait(state).unwrap_or_else(|e| e.into_inner())
    }

    fn wait_for<'a>(&self, state: MutexGuard<'a, State>, time: Duration) -> MutexGuard<'a, State> {
        self.changed.wait_timeout(state, time).unwrap_or_else(|e| e.into_inner()).0
    }
}

/// The thread that reads, and what cancels it.
struct Reader(JoinHandle<()>, Option<Cancel>);

impl Reader {
    fn stop(self) {
        if let Some(cancel) = self.1 {
            cancel.cancel();
            let _ = self.0.join();
        }
    }
}

pub struct Player {
    shared: Arc<Shared>,
    reader: Mutex<Option<Reader>>,
    recording: Mutex<Option<Recording>>,
    /// Subtitles that are being fetched or have been fetched.
    fetches: Mutex<Vec<Reader>>,
}

impl Player {
    pub fn open(input: Source, sink: OpenSink) -> Self {
        let player = Self::new(sink);
        player.change(input);
        player
    }

    /// With nothing to play yet, so that everything can be set before `change`.
    pub fn new(sink: OpenSink) -> Self {
        let shared = Arc::new(Shared { state: Mutex::default(), changed: Condvar::new(), effects: Mutex::default(), scope: Scope::default(), wishes: Mutex::default(), keys: Mutex::default(), memory: Mutex::default(), start: Mutex::default(), video: AtomicBool::new(true), deinterlace: AtomicU8::new(Deinterlace::default() as u8), card: Mutex::default(), memory_limit: AtomicUsize::new(budget::USUAL), stage: Mutex::default(), tape: Mutex::default(), waker: Mutex::default() });
        tidy::begin();
        let s = shared.clone();
        std::thread::spawn(move || decode_pictures(&s));
        let s = shared.clone();
        std::thread::spawn(move || sound::play(&s, sink));
        Self { shared, reader: Mutex::default(), recording: Mutex::default(), fetches: Mutex::default() }
    }

    /// The keys to encrypted films and channels. Applies from the next `change`.
    pub fn set_keys(&self, keys: Keys) {
        *self.shared.keys.lock().unwrap_or_else(|e| e.into_inner()) = keys;
    }

    /// Who has the window that copy protected pictures are drawn in. Applies from the next such one.
    pub fn set_stage(&self, stage: Stage) {
        *self.shared.stage.lock().unwrap_or_else(|e| e.into_inner()) = stage;
    }

    /// True when the system decrypts what is playing. Then it is possible neither to save nor to change
    /// it.
    pub fn is_sealed(&self) -> bool {
        self.shared.lock().vault.is_sealed()
    }

    /// What `memory` said last time about the channel in the next `change`. False if the text cannot be
    /// understood.
    pub fn recall(&self, text: &str) -> bool {
        let memory = text.parse::<Memory>().ok();
        *self.shared.memory.lock().unwrap_or_else(|e| e.into_inner()) = memory;
        memory.is_some() || text.is_empty()
    }

    /// The next `change` starts here, in seconds, instead of from the start. The first picture is the one
    /// that is visible then. Applies once, and not when it is not possible to seek.
    pub fn start_at(&self, seconds: Option<f64>) {
        *self.shared.start.lock().unwrap_or_else(|e| e.into_inner()) = seconds.filter(|s| s.is_finite() && *s > 0.0);
    }

    /// We do not go further behind live than this many seconds, however jerky the channel is. How far it
    /// becomes takes care of itself, for each channel.
    pub fn stay_within(&self, seconds: Option<f64>) {
        self.shared.lock().set.most_behind = seconds;
    }

    /// What the channel has taught us so far, to save for the next time. None until it has shown
    /// something, and none for files.
    pub fn memory(&self) -> Option<String> {
        let s = self.shared.lock();
        let known = s.net && (s.stats.shown > 0 || s.sound_begun);
        known.then(|| Memory {
            reserve: s.pulse.reserve(),
            speed: s.bandwidth,
            quiet: if s.quiet >= WORTH { s.quiet } else { 0.0 },
            behind: s.distance.value(),
            calm: s.distance.calm(),
        }.to_string())
    }

    /// Why it stands still or has given up, when it is possible to say.
    pub fn cause(&self) -> Option<Cause> {
        let s = self.shared.lock();
        let trouble = || s.trouble.as_ref()?.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(|e| e.cause());
        s.cause.or(s.behind_it).or_else(trouble)
    }

    /// What is playing comes from a server in the app, and this is wrong with the service behind it.
    /// Forgotten at the next `change`.
    pub fn blame(&self, cause: Option<Cause>) {
        self.shared.lock().behind_it = cause;
    }

    /// Changes to something else to play. The old connection is closed before the new one is opened, and
    /// the picture that is shown may remain meanwhile.
    pub fn change(&self, mut input: Source) {
        let memory = self.shared.memory.lock().unwrap_or_else(|e| e.into_inner()).take();
        let start = self.shared.start.lock().unwrap_or_else(|e| e.into_inner()).take().map(|s| ticks(s).round() as i64);
        let mut reader = self.reader.lock().unwrap_or_else(|e| e.into_inner());
        let old = reader.take();
        if let Some(cancel) = old.as_ref().and_then(|o| o.1.as_ref()) {
            cancel.cancel();
        }
        let fetches = self.stop_fetching();
        let mut state = self.shared.lock();
        let (epoch, number) = (state.epoch + 1, state.input + 1);
        let (sound_epoch, set) = (state.sound_epoch + 1, state.set);
        let (trouble, notes) = if let Source::Net(feed) = &input { (Some(feed.trouble()), Some(feed.notes())) } else { (None, None) };
        state.note(Young::Forget);
        let mut journal = std::mem::take(&mut state.journal);
        journal.open(Instant::now());
        let net = matches!(input, Source::Net(_));
        let look = state.texts.look();
        state.queue.cancel();
        let (supply, kept) = if let Source::Net(feed) = &input { (Some(feed.supply()), feed.is_kept()) } else { (None, false) };
        state.forget_trial();
        let mut old_state = std::mem::take(&mut *state);
        let heavy = old_state.empty();
        *state = State { start, net, supply, kept, epoch, sound_epoch, set, input: number, started: Some(Instant::now()), trouble, notes, journal, speed: old_state.speed, pace: old_state.pace.carried(), ..State::default() };
        state.texts.set_look(look);
        if let (Some(memory), Source::Net(feed)) = (memory, &mut input) {
            let now = Instant::now();
            feed.expect(memory.speed);
            feed.expect_quiet(memory.quiet);
            state.pulse.remember(memory.reserve, now);
            state.distance.remember(memory.behind, memory.calm);
            state.bandwidth = memory.speed;
            state.journal.add(Event::Recalled(memory), now);
        }
        drop(state);
        self.shared.changed.notify_all();
        drop(old_state);
        heavy.discard();
        let cancel = input.cancel();
        let shared = self.shared.clone();
        let thread = std::thread::spawn(move || {
            // One that cannot be cancelled has to let go when it can.
            old.into_iter().chain(fetches).for_each(Reader::stop);
            read(&shared, input, number);
        });
        *reader = Some(Reader(thread, cancel));
    }

    /// Why it stands still, while we try to get the stream going again.
    pub fn trouble(&self) -> Option<String> {
        let state = self.shared.lock();
        if let Some(cause) = state.behind_it {
            return Some(cause.to_string());
        }
        let trouble = state.trouble.clone()?;
        drop(state);
        trouble.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(ToString::to_string)
    }

    /// The next event after number `after`: its number, time since opening and what happened. The text
    /// never contains the address.
    pub fn event(&self, after: u64) -> Option<(u64, Duration, Event)> {
        let mut state = self.shared.lock();
        state.note(Young::Wait);
        state.journal.next(after).cloned()
    }

    /// How what is playing is encrypted, as far as it has been read: all systems it can be opened with,
    /// with the names of the keys and what is needed to ask for them.
    pub fn protections(&self) -> Vec<Protection> {
        let vault = self.shared.lock().vault.clone();
        vault.protections()
    }

    /// The link that Apple's player needs, when the stream is encrypted with FairPlay. Can be secret.
    pub fn fairplay_link(&self) -> Option<String> {
        let vault = self.shared.lock().vault.clone();
        vault.fairplay_link()
    }

    pub fn stats(&self) -> Stats {
        self.shared.lock().stats
    }

    pub fn error(&self) -> Option<String> {
        self.shared.lock().error.clone()
    }

    /// Will there be nothing more? What has already been read is played to the end first. Errors in the
    /// audio device do not count, because then the picture goes on without sound.
    pub fn has_failed(&self) -> bool {
        let s = self.shared.lock();
        s.gave_up && (!s.has_video && !s.has_audio || s.video_done && s.audio_done)
    }

    /// False gives only the sound: the picture is not decoded, and not fetched when it is separate.
    /// Applies from the next `change` and the next song in the queue.
    pub fn show_video(&self, wanted: bool) {
        self.shared.video.store(wanted, Ordering::Relaxed);
    }

    /// Applies from the next picture that is decoded, and after a channel change.
    pub fn deinterlace(&self, wanted: Deinterlace) {
        self.shared.deinterlace.store(wanted as u8, Ordering::Relaxed);
    }

    /// How many bytes the pictures in the decoder may take. If they do not fit it is reported as an
    /// error, and the sound goes on. Applies from the next channel, and not to the GPU's own memory.
    pub fn limit_memory(&self, most: Option<usize>) {
        self.shared.memory_limit.store(most.unwrap_or(budget::USUAL), Ordering::Relaxed);
    }

    /// Should the GPU decode? Applies from the next channel.
    pub fn use_card(&self, choice: card::Choice) {
        *self.shared.card.lock().unwrap_or_else(|e| e.into_inner()) = choice;
    }

    pub fn tracks(&self) -> Vec<Track> {
        self.shared.lock().tracks.clone()
    }

    /// Does it stand still because data is missing? Not when someone has paused.
    pub fn is_waiting(&self) -> bool {
        let s = self.shared.lock();
        let ended = s.read && s.video_done && s.audio_done;
        !s.paused && !ended && (s.clock.is_stopped() || s.clock.now(Instant::now()).is_none())
    }

    /// How many seconds have been read but not played.
    pub fn buffered(&self) -> f64 {
        let s = self.shared.lock();
        let last = |queue: &VecDeque<Timed<Packet>>| queue.iter().rev().find_map(|p| p.time);
        let end = match (last(&s.video), last(&s.audio)) {
            (Some(a), Some(b)) => Some((a - s.apart_by()).min(b)),
            (a, b) => a.or(b),
        };
        end.zip(s.clock.now(Instant::now())).map_or(0.0, |(end, now)| (end as f64 - now).max(0.0) / SECOND as f64)
    }

    /// Sound tracks and subtitles that can be chosen.
    pub fn choices(&self) -> Vec<Choice> {
        self.shared.lock().choices()
    }

    /// The languages that are chosen when nothing else is said. Applies also to the next channel.
    pub fn wish(&self, wishes: Wishes) {
        let mut state = self.shared.lock();
        state.select(&wishes);
        *self.shared.wishes.lock().unwrap_or_else(|e| e.into_inner()) = wishes;
        drop(state);
        self.shared.changed.notify_all();
    }

    /// Changes sound track where we are. False if it does not exist.
    pub fn choose_audio(&self, id: Option<Id>) -> bool {
        self.choose(tracks::Kind::Audio, id.map_or(Pick::Auto, Pick::This))
    }

    pub fn choose_text(&self, pick: Pick) -> bool {
        self.choose(tracks::Kind::Text, pick)
    }

    fn choose(&self, kind: tracks::Kind, pick: Pick) -> bool {
        let mut state = self.shared.lock();
        if let Pick::This(id) = pick && !state.choices().iter().any(|c| c.kind == kind && c.id == id) {
            return false;
        }
        match kind {
            tracks::Kind::Audio => state.audio_pick = pick,
            tracks::Kind::Text => state.text_pick = pick,
        }
        let wishes = self.shared.wishes.lock().unwrap_or_else(|e| e.into_inner()).clone();
        state.select(&wishes);
        drop(state);
        self.shared.changed.notify_all();
        true
    }

    /// The subtitles that are visible now. The same `Arc` as long as nothing changes.
    pub fn text(&self) -> Option<Arc<Vec<Cue>>> {
        let mut state = self.shared.lock();
        let time = state.time(Instant::now())? as i64 - state.set.text_delay;
        state.texts.visible(time)
    }

    /// The chapters in the film, in order. The names may come a little after the times.
    pub fn chapters(&self) -> Vec<Chapter> {
        let s = self.shared.lock();
        let (chapters, duration) = (s.heard_chapters().to_vec(), s.heard_duration());
        drop(s);
        chapters::complete(chapters, duration.map(|d| d as u64))
    }

    /// The picture that is next in turn. It is not certain that it will be shown.
    pub fn upcoming(&self) -> Option<Arc<Picture>> {
        self.shared.lock().pictures.front().map(|(_, picture)| picture.clone())
    }

    /// How many quarter turns clockwise the file says that the picture should be rotated.
    pub fn turn(&self) -> u8 {
        let s = self.shared.lock();
        choose_track(&s.tracks, can_show).map_or(0, |t| t.turn)
    }

    pub fn can_seek(&self) -> bool {
        self.shared.lock().heard_can_seek()
    }

    /// From and to what time a live stream can be seeked, in seconds.
    pub fn window(&self) -> Option<(f64, f64)> {
        self.shared.lock().window.map(|(from, to)| (from as f64 / SECOND as f64, to as f64 / SECOND as f64))
    }

    /// From and to what time something has already been fetched, so that it can be played without the
    /// network. If the live stream is saved it is everything that is saved, otherwise what the player has
    /// ahead.
    pub fn range(&self) -> Option<(f64, f64)> {
        let ahead = self.buffered();
        let state = self.shared.lock();
        let now = state.time(Instant::now())? / SECOND as f64;
        let kept = state.range.map(|(from, to)| (from as f64 / SECOND as f64, to as f64 / SECOND as f64));
        Some(kept.map_or((now, now + ahead), |(from, to)| (from.min(now), to.max(now + ahead))))
    }

    pub fn is_paused(&self) -> bool {
        self.shared.lock().paused
    }

    pub fn pause(&self, paused: bool) {
        let mut state = self.shared.lock();
        if state.paused == paused {
            return;
        }
        state.paused = paused;
        state.tended = None; // Whoever watches the buffer should be told at once.
        state.measured.silence();
        if paused {
            state.clock.stop(Instant::now());
        } else {
            state.go_on(Instant::now());
        }
        drop(state);
        self.shared.changed.notify_all();
    }

    /// Called when something has changed by itself, from any thread and sometimes with the player's lock
    /// held. Needed only by whoever sleeps when `rests` says yes.
    pub fn set_waker(&self, waker: Waker) {
        *self.shared.waker.lock().unwrap_or_else(|e| e.into_inner()) = Some(waker);
    }

    /// Will `poll` give nothing new until someone does something, or the waker is called? That is how it
    /// is during a pause, when the picture where we are has already been shown.
    pub fn rests(&self) -> bool {
        let s = self.shared.lock();
        let there = s.origin.is_some() || s.sound_begun && !s.has_video && !s.awaits_picture;
        s.paused && s.steps == 0 && s.seek.is_none() && there && (s.tended.is_some() || !s.net)
    }

    /// Where in the file we are, in seconds.
    pub fn position(&self) -> Option<f64> {
        let state = self.shared.lock();
        state.time(Instant::now()).map(|t| (t - state.local() as f64) / SECOND as f64)
    }

    pub fn duration(&self) -> Option<f64> {
        self.shared.lock().heard_duration().map(|d| d as f64 / SECOND as f64)
    }

    pub fn poll(&self, now: Instant) -> Poll {
        let mut state = self.shared.lock();
        let s = &mut *state;
        if let Some(picture) = s.glimpses(now) {
            drop(state);
            if let Pixels::Card { owner, .. } = &picture.pixels {
                owner.present();
            }
            return Poll::Show(picture);
        }
        // The picture at B does not belong to the lap, so this is checked first.
        let mut again = s.again(now, false);
        let mut result = if again { Poll::Wait(Duration::ZERO) } else { choose(s, now) };
        if matches!(result, Poll::Ended) && s.again(now, true) {
            (again, result) = (true, Poll::Wait(Duration::ZERO));
        }
        if let Poll::Show(picture) = &result {
            s.compare(now);
            s.stats.shown += 1;
            s.stats.damaged += u64::from(picture.damaged);
            if let (None, Some(started)) = (s.stats.first_picture, s.started) {
                s.stats.first_picture = Some(now - started);
                s.journal.add(Event::FirstPicture(now - started), now);
            }
            s.glimpse = None;
            if let Some(hop) = s.hop.take() {
                let took = now.saturating_duration_since(hop.since);
                let server = s.waited.saturating_sub(hop.waited).min(took);
                s.journal.add(Event::Jumped { to: hop.to as f64 / SECOND as f64, took, server, unseen: hop.unseen, haul: hop.haul }, now);
            }
        }
        s.cross(now);
        if matches!(result, Poll::Ended) && s.is_joining() {
            result = Poll::Wait(gapless::NAP); // The next one is on its way.
        }
        let over = matches!(result, Poll::Ended) && s.has_next();
        drop(state);
        if let Poll::Show(picture) = &result
            && let Pixels::Card { owner, .. } = &picture.pixels
        {
            owner.present();
        }
        if over && let Some(next) = self.go_on() {
            return next;
        }
        if again || matches!(result, Poll::Show(_)) {
            self.shared.changed.notify_all();
        }
        result
    }
}

impl Drop for Player {
    fn drop(&mut self) {
        self.stop_recording();
        let mut state = self.shared.lock();
        state.quit = true;
        state.queue.cancel();
        if let Some(trial) = &state.trial {
            trial.give_up("the player is closing");
        }
        let heavy = state.empty();
        drop(state);
        self.shared.changed.notify_all();
        heavy.discard();
        // When we are done here the connection is closed.
        if let Some(reader) = self.reader.get_mut().unwrap_or_else(|e| e.into_inner()).take() {
            reader.stop();
        }
        self.stop_fetching().into_iter().for_each(Reader::stop);
        self.end_trial();
        tidy::end(&self.shared);
    }
}

fn choose(s: &mut State, now: Instant) -> Poll {
    const IDLE: Duration = Duration::from_millis(10);
    s.tend(now);
    let rate = s.rate();
    if !s.has_audio || s.audio_done {
        s.clock.set_rate(rate, now); // Otherwise the sound does it, when it is heard.
    }
    let Some(&(time, _)) = s.pictures.front() else {
        let ended = s.read && s.video_done && s.audio_done;
        // Without sound it is the picture that notices that data ran out.
        let alone = !s.has_audio || s.alone;
        let hungry = now - *s.hungry.get_or_insert(now) > HUNGRY && s.video.is_empty();
        if hungry && s.origin.is_some() && alone && !s.read && !s.paused && !s.clock.is_stopped() {
            s.stall(now);
        }
        return if ended { Poll::Ended } else { Poll::Wait(IDLE) };
    };
    s.hungry = None;
    // If the sound is over it does not start the clock again, and then the last pictures may remain.
    if s.origin.is_some() && (!s.has_audio || s.audio_done) && !s.paused && s.clock.is_stopped() {
        if !s.filled(time, now) {
            return Poll::Wait(IDLE);
        }
        let reserve = s.fronts[0].map_or(0, |front| front - time).max(0) as f64 / SECOND as f64;
        // The clock had time to run a little before it stopped.
        if s.time(now).is_some_and(|clock| clock > time as f64) {
            s.set_time(time, now);
        }
        s.clock.go(now);
        s.resume(reserve, now);
    }
    // The first picture is shown at once, even before the sound has got going.
    if s.origin.is_none() {
        s.origin = Some(time - s.apart_by()); // Where the sound should start.
        // The sound may already have started the clock.
        if s.clock.is_stopped() || s.clock.now(now).is_none() {
            s.set_time(time, now);
            if s.has_audio || s.paused {
                s.clock.stop(now); // The sound starts it.
                s.silent_since = Some(now);
            } else if s.net {
                s.clock.stop(now); // Runs when the reserve is there.
            } else {
                s.clock.go(now);
            }
        }
        return s.show_next();
    }
    if s.paused {
        return s.step(now).unwrap_or(Poll::Wait(IDLE));
    }
    // The sound that was promised never came.
    if s.silent_since.is_some_and(|since| s.audio_done || now - since > SOUND_PATIENCE) {
        s.silent_since = None;
        s.clock.go(now);
    }
    let Some(clock) = s.time(now) else { return Poll::Wait(IDLE) };
    let ahead = time as f64 - clock;
    if ahead.abs() > if s.set.moved { 3.0 * FOREIGN } else { FOREIGN } {
        let since = *s.foreign.get_or_insert(now);
        if s.has_audio && !s.audio_done && now - since < JUMP_PATIENCE {
            return Poll::Wait(IDLE);
        }
        s.set_time(time, now);
        s.foreign = None;
        return s.show_next();
    }
    s.foreign = None;
    let paced = s.paced(now);
    if let Some(wait) = paced.filter(|wait| !wait.is_zero()) {
        return Poll::Wait(wait.min(IDLE));
    }
    if paced.is_none() && ahead > EARLY {
        let wait = Duration::from_secs_f64((ahead - EARLY) / SECOND as f64 / s.clock.rate());
        return Poll::Wait(wait.min(IDLE));
    }
    if s.awaits_leap(now) {
        return Poll::Wait(IDLE);
    }
    // If the queue is full it is whoever shows them that is late.
    let starved = s.speed.0 <= 1.0 && s.pictures.front().is_some_and(|p| s.pictures.len() < reserve(&p.1));
    if let Some(room) = s.pictures.front().map(|p| reserve(&p.1)) {
        s.load.ready(s.pictures.len(), room, !s.video.is_empty(), now);
    }
    let mut late = 0;
    // If the next one is already due too, this one does not have time to be visible.
    while s.pictures.get(1).is_some_and(|next| {
        let ahead = next.0 as f64 - clock;
        ahead <= 0.0 && ahead > -FOREIGN
    }) {
        s.pictures.pop_front();
        late += 1;
    }
    let skipped = std::mem::take(&mut s.skipped);
    s.stats.dropped += late + u64::from(skipped);
    // Only the one to be shown now is ready, and the decoder has more to do.
    s.load.missed(late as u32 + skipped, if starved { late as u32 } else { 0 }, now);
    let behind = s.pictures.front().map_or(0.0, |p| clock - p.0 as f64);
    s.disturbed(late + u64::from(skipped), behind, now);
    let waiting = s.pictures.len() == 1 && !s.video.is_empty() && s.speed.0 <= 1.0;
    if let Some(height) = s.pictures.front().map(|p| p.1.format.height)
        && (s.behind.shown(-ahead, waiting, height, now) | s.behind.counted(skipped + if starved { late as u32 } else { 0 }, height, now))
    {
        s.heavy = Some(height);
    }
    s.show_next()
}

/// Can the picture be decoded?
pub fn can_show(codec: Codec) -> bool {
    Decoder::can_play(codec)
}

/// The track that the file suggests, among those we can play.
fn choose_track(tracks: &[Track], can: impl Fn(Codec) -> bool) -> Option<&Track> {
    let mut playable = tracks.iter().filter(|t| can(t.codec));
    let first = playable.clone().next()?;
    Some(playable.find(|t| t.default).unwrap_or(first))
}

/// A sound track or a subtitle that is separate.
pub(crate) fn listed(l: Listed) -> (usize, Track) {
    let page = TextPage { language: l.info.language.clone(), hearing_impaired: true, kind: PageKind::Dvb { composition: 0, ancillary: 0 } };
    let track = Track {
        language: l.info.language,
        name: Some(l.info.name).filter(|n| !n.is_empty()),
        default: l.info.default,
        forced: l.info.forced,
        described: l.info.described,
        atmos: l.info.atmos,
        pages: if l.info.text && l.info.hearing_impaired { vec![page] } else { Vec::new() },
        ..Track::new(0, l.codec)
    };
    (l.lane, track)
}

/// Reads until the player is closed or changes source from `number`.
fn read(shared: &Shared, input: Source, number: u64) {
    let mut item = Item::new(shared, input);
    // The previous song, which is heard while the next one is read. Someone can seek in it.
    let mut old: Option<Item> = None;
    let mut chunk = vec![0; 64 * 1024];
    let mut held = 0;
    loop {
        let mut state = shared.lock();
        if std::mem::take(&mut state.queue.undo) && let Some(old) = old.take() {
            item = old;
        }
        if !item.entering && state.queue.leaving.is_none() {
            old = None;
        }
        while item.end && state.seek.is_none() && state.apart() == item.asked && !state.quit && state.input == number && !state.queue.undo {
            // Everything has been read, but someone can seek, or there is another song coming.
            if let Some(open) = state.due(item.ends()) {
                drop(state);
                let next = open();
                state = shared.lock();
                if state.quit || state.input != number || state.seek.is_some() || state.due(item.ends()).is_none_or(|now| !Arc::ptr_eq(&now, &open)) {
                    continue;
                }
                if let Ok(input) = next {
                    state.joins(input.cancel());
                    old = Some(std::mem::replace(&mut item, Item::new(shared, input)));
                    item.entering = true;
                } else {
                    state.waits(); // The error is reported when it is its turn.
                }
            } else if state.has_next() {
                state = shared.wait_for(state, gapless::NAP);
            } else if item.keys.vault().is_sealed() {
                // The license may need to be renewed while the rest plays.
                if item.keys.vault().has_work() && let Source::Net(feed) = &mut item.input {
                    drop(state);
                    feed.license();
                    state = shared.lock();
                    shared.changed.notify_all();
                }
                state = shared.wait_for(state, Duration::from_millis(500));
            } else {
                state = shared.wait(state);
            }
        }
        if state.quit || state.input != number {
            return;
        }
        if state.locked_out {
            let error = state.error.clone().unwrap_or_default();
            return state.untap(Some(crate::record::Fail::new(Cause::Key, error)));
        }
        if state.queue.undo {
            continue;
        }
        let epoch = state.epoch;
        // The picture has piled up, so then only the sound is fetched.
        let packed = state.video_bytes + state.video.len() * size_of::<Timed<Packet>>() > MOST;
        let wanted = state.seek.take();
        if let Some(height) = state.heavy.take() && let Source::Net(feed) = &mut item.input {
            feed.lighten(height);
        }
        if wanted.is_some() {
            item.seam = Default::default(); // The times in the queue are the song's own again.
            item.growth.restart();
        }
        let apart = if item.entering { item.asked } else { state.apart() };
        let over = item.growth.is_over(&state, Instant::now());
        let turn = item.growth.turn(&state, Instant::now());
        let Item { input, length, demuxer, waiting, latest, join, asked, keys, end, growth, .. } = &mut item;
        if apart != *asked && let Source::Net(feed) = input {
            let now = state.clock.now(Instant::now()).map(|t| t as i64);
            if apart.0 != asked.0 {
                // What we already have of the new sound is not needed again.
                state.have = state.audio.iter().rev().filter(|_| state.coming.is_none()).find_map(|p| p.time);
                feed.choose(false, apart.0, state.have.or(now));
            }
            if apart.1 != asked.1 {
                feed.choose(true, apart.1, now);
            }
            (*asked, state.read) = (apart, false);
        }
        drop(state);
        if wanted.is_some() && matches!(&*input, Source::Net(feed) if feed.can_seek_time()) {
            demuxer.get_or_insert_with(|| Auto::new(None, keys.clone())); // The list is enough to seek.
        }
        if let (Some(time), Some(demuxer)) = (wanted, &mut *demuxer) {
            join.restart();
            shared.lock().tapped(Tap::new_part);
            waiting.clear();
            *latest = None;
            match &mut *input {
                Source::Net(feed) if feed.can_seek_time() => {
                    feed.seek_time(time);
                    demuxer.restart();
                    while demuxer.next_packet().is_some() {}
                    if let Some((raw, time)) = feed.landing() {
                        join.place(raw, time);
                    }
                }
                _ => demuxer.seek(time as u64, *length),
            }
        }

        if growth.is_due() && let Some(demuxer) = demuxer.as_mut() {
            growth.look(input, demuxer, length);
        }

        let mut plain = None;
        let mut rests = false;
        let (begun, mut jumps) = (Instant::now(), 0);
        let mut read = |demuxer: &mut Option<Auto>| -> Result<Chunk, String> {
            while let Some(jump) = demuxer.as_mut().and_then(Auto::next_jump) {
                jumps += 1;
                input.go(jump)?;
            }
            if let (Source::Net(feed), Some(demuxer)) = (&mut *input, &*demuxer) {
                feed.turn(demuxer.turn(), packed);
            }
            let kind = input.next(&mut chunk).map_err(|broken| {
                plain = Some(broken.fail());
                broken.to_string()
            })?;
            if let Chunk::Data(size) = kind {
                let length = if let Source::Net(feed) = &*input { feed.length() } else { *length };
                let demuxer = demuxer.get_or_insert_with(|| Auto::new(length, keys.clone()));
                if let Source::Net(feed) = &*input {
                    demuxer.sized(feed.length_here());
                    if let Some(length) = length {
                        demuxer.grown(length, &[]);
                    }
                }
                demuxer.push(&chunk[..size]);
                return Ok(kind);
            }
            if let Chunk::At(time) = kind {
                join.at(time);
            }
            if let Chunk::Lane(_) | Chunk::Shift(_) | Chunk::Key(_) | Chunk::Behind(_) = kind {
                demuxer.get_or_insert_with(|| Auto::new(None, keys.clone()));
            }
            let Some(demuxer) = demuxer else { return Ok(kind) };
            match kind {
                Chunk::Lost => {
                    demuxer.discontinuity();
                    join.lost();
                }
                Chunk::Skipped => {
                    demuxer.discontinuity();
                    join.hole();
                }
                Chunk::Segment => {
                    demuxer.boundary();
                    if demuxer.at_lane() == 0 {
                        join.segment();
                    }
                }
                Chunk::New => demuxer.finish(),
                Chunk::Again => {
                    demuxer.discontinuity(); // What was cut off comes again.
                    demuxer.finish();
                }
                Chunk::Done | Chunk::Behind(_) => demuxer.finish_lane(),
                Chunk::End => {
                    if matches!(input, Source::File(_)) && !over && demuxer.rests() {
                        rests = true;
                        return Ok(Chunk::Nothing);
                    }
                    if let Source::Net(feed) = &mut *input && feed.length().is_some() && turn != Turn::Over && demuxer.rests() {
                        rests = true;
                        let Turn::Ask { last } = turn else { return Ok(Chunk::Nothing) };
                        let more = feed.more();
                        growth.answered(more);
                        if more || !last {
                            return Ok(Chunk::Nothing);
                        }
                        rests = false;
                    }
                    demuxer.finish();
                    // The end can be an answer on the way to the right place.
                    if let Some(jump) = demuxer.next_jump() {
                        jumps += 1;
                        input.go(jump)?;
                        return Ok(Chunk::Data(0));
                    }
                }
                Chunk::Lane(lane) => demuxer.lane(lane),
                Chunk::Shift(by) => demuxer.shift(by),
                Chunk::Key(secret) => demuxer.unlock(secret),
                // The license has answered. What was waiting for it should be read now, so that the tracks are known
                // when the first packet comes.
                Chunk::Nothing if keys.vault().outcome().is_some() => demuxer.push(&[]),
                Chunk::Data(_) | Chunk::At(_) | Chunk::Title(_) | Chunk::Nothing => {}
            }
            Ok(kind)
        };
        let result = read(demuxer);
        *end = matches!(result, Ok(Chunk::End) | Err(_));
        match result {
            _ if rests => growth.rest(),
            Ok(Chunk::Data(1..)) => growth.came(),
            _ => {}
        }

        let took = begun.elapsed();
        let mut state = shared.lock();
        if let Some(hop) = &mut state.hop {
            hop.haul.read(if let Ok(Chunk::Data(size)) = result { size as u64 } else { 0 }, jumps, took);
        }
        if state.epoch != epoch || state.queue.undo {
            continue; // Someone seeked or changed while we were reading.
        }
        if item.entering {
            let Some(fits) = item.fits() else { continue };
            let from = if fits { state.enter(&item.input, old.as_ref().and_then(Item::ends)) } else { None };
            let Some(from) = from else {
                state.waits();
                if let Some(old) = old.take() {
                    item = old;
                }
                continue;
            };
            item.enter(from);
        }
        let end = item.end;
        let Item { input, length, demuxer, waiting, latest, counted, join, video, told, seam, only_sound, scrambled, growth, keys, .. } = &mut item;
        state.vault = keys.vault().clone();
        let whole = input.is_fresh();
        if let Source::Net(feed) = &mut *input {
            *length = feed.length();
            growth.sized(*length, whole);
            state.waited = feed.waited();
            state.duration = feed.duration();
            state.can_seek = feed.can_seek_time();
            feed.redo(state.tap.is_none() && state.start.is_none());
            (state.window, state.range) = (feed.window(), feed.range());
            state.quiet = feed.quiet();
            state.live = feed.is_live() && !feed.is_behind();
            join.smooth = feed.is_live();
            join.placed = feed.list() == Some("DASH");
            if state.tail.is_none() {
                state.tail = feed.tail();
            }
            state.bandwidth = feed.speed().or(state.bandwidth);
            if let Ok(Chunk::Data(size)) = result {
                state.measured.received(size, Instant::now());
                state.received += size as u64;
                state.total += size as u64;
            }
            if let Some(demuxer) = demuxer.as_mut().filter(|_| !*told) {
                let (inside, apart): (Vec<_>, Vec<_>) = feed.listed().into_iter().partition(|l| l.caption.is_some());
                if state.captions.list(&inside) {
                    state.reselect(shared);
                }
                demuxer.list(apart.into_iter().map(listed).collect());
                *told = true;
            }
        }
        let broken = matches!(result, Ok(Chunk::Lost) | Err(_));
        state.note(if broken { Young::Write } else { Young::Wait });
        // Is there perhaps a new text to show?
        let mut texted = false;
        if let Ok(Chunk::Title(size)) = result {
            state.songs.title(&String::from_utf8_lossy(&chunk[..size]), *latest);
        }
        let before = state.here(Instant::now());
        match result {
            Ok(Chunk::Lost) => state.tapped(Tap::lost),
            Ok(Chunk::Skipped) => state.tapped(Tap::hole),
            _ => {}
        }
        if result == Ok(Chunk::Lost) {
            state.pulse.broken();
            state.stats.reconnects += 1;
            state.pulse.restart();
            state.journal.add(Event::Reconnected, Instant::now());
        }
        if result == Ok(Chunk::Skipped) {
            state.pulse.restart(); // What does not exist is not delayed, so it says nothing about the network.
        }
        if state.start.is_some() {
            // Everything that has been read waits in the reader until it is clear where it should start.
            let known = demuxer.as_ref().is_some_and(|d| !d.tracks().is_empty() && !d.awaits_picture());
            let whole = known && length.is_some() && demuxer.as_ref().is_some_and(|d| d.can_seek());
            state.can_seek |= whole;
            held += if let Ok(Chunk::Data(size)) = result { size } else { 0 };
            if state.can_seek && !state.live {
                if let Some(demuxer) = &*demuxer {
                    state.duration = state.duration.or(demuxer.duration().map(|d| d as i64));
                }
                if let Some(start) = state.start.take() && state.jump(start) {
                    continue;
                }
            }
            let broken = demuxer.as_ref().is_some_and(|d| d.error().is_some());
            if end || broken || state.live || known && length.is_none() || held > MOST_HELD {
                state.start = None;
            } else {
                continue;
            }
        }
        if let Err(error) = &result {
            state.error = Some(error.clone());
            state.cause = if let Source::Net(feed) = &*input { feed.cause() } else { None };
            state.gave_up = true;
            let why = state.cause.map_or(error.clone(), |cause| format!("{error} ({cause})"));
            state.journal.add(Event::Failed(why), Instant::now());
        }
        if let Some(demuxer) = &mut *demuxer {
            if let Some(track) = choose_track(demuxer.tracks(), can_show).filter(|_| !*only_sound) {
                *video = Some(track.id);
                if state.picture.as_ref().is_none_or(|p| (p.0, &p.1[..], p.2) != (track.codec, &track.private[..], track.colour)) {
                    state.picture = Some((track.codec, track.private.as_slice().into(), track.colour));
                }
            }
            state.meet(shared, demuxer, *latest);
            state.has_video |= video.is_some();
            state.awaits_picture = demuxer.awaits_picture() && !*only_sound;
            // In HLS the list knows better than the segments.
            let listed = matches!(&*input, Source::Net(feed) if feed.can_seek_time());
            state.duration = demuxer.duration().map(|d| d as i64).filter(|_| !listed).or(state.duration);
            state.header(demuxer.error());
            if let Some(error) = demuxer.error() {
                state.error = Some(error.into());
                state.cause = state.cause.or(demuxer.lacks_key().then(|| keys.vault().cause()));
            }
            state.locks = (demuxer.key(true), demuxer.key(false));
            let list = if let Source::Net(feed) = &*input { feed.list() } else { None };
            state.measured.container = list.or(demuxer.container());
            if state.chapters != demuxer.chapters() {
                state.chapters = demuxer.chapters().to_vec();
            }
            state.can_seek |= length.is_some() && demuxer.can_seek();
            while let Some(mut packet) = demuxer.next_packet() {
                // In web radio the next song may have a description of its own.
                state.meet(shared, demuxer, *latest);
                let shut = packet.lock == Lock::Shut;
                if packet.seal.is_some() && state.tap.is_some() {
                    state.untap(Some(crate::record::Fail::new(Cause::Key, sealed::SEALED)));
                }
                if !shut && packet.seal.is_none() {
                    state.note_layer(&packet);
                    state.note_objects(&packet);
                }
                let late = join.place_late(&mut packet);
                // A recording has already passed it, with times that no longer apply.
                state.tapped(|tap| late || {
                    if !tap.is_placed() && let Some(time) = packet.pts.and_then(|pts| join.follow(pts)) {
                        tap.landed(Some(time));
                    }
                    shut || tap.packet(packet.clone())
                });
                if state.passes_by() {
                    join.hole();
                    continue;
                }
                let which = match Some(packet.track) {
                    track if track == *video => Which::Video,
                    track if track == state.audio_track => Which::Audio,
                    _ => {
                        let track = state.tracks.iter().find(|t| t.id == packet.track);
                        if track.is_some_and(|t| text::can_decode(t.codec) || decoder::can_play(t.codec)) && waiting.len() < 1000 {
                            waiting.push_back(packet);
                        }
                        continue;
                    }
                };
                let raw = packet.pts;
                if which == Which::Video && join.awaits_start() && let Some((codec, private, _)) = &state.picture {
                    packet.keyframe |= Spare::default().look(*codec, private, &packet.data) == Use::Start;
                }
                let (time, fresh, onward, packet, again) = if late {
                    (raw.map(|t| t as i64), packet.discontinuity, false, packet, false)
                } else {
                    let Some(joined) = join.take(which, packet) else { continue };
                    (joined.time, joined.fresh, joined.onward, joined.packet, joined.again)
                };
                let size = packet.data.len();
                if again {
                    // Shown already, in the other quality. Only the decoder needs it.
                    state.video_bytes += size;
                    let format = state.picture.clone();
                    state.video.push_back(Timed { time: Some(HIDDEN as i64), fresh, begins: false, item: packet, format });
                    state.begins = state.begins.filter(|_| !fresh);
                    continue;
                }
                if let (Source::Net(feed), Some(raw), Some(time)) = (&mut *input, raw, time)
                    && (which == Which::Video || !state.has_video && !late)
                {
                    feed.placed(raw & 0x1_ffff_ffff, time);
                }
                let time = seam.place(time);
                *latest = time.or(*latest);
                if which == Which::Audio
                    && let Some((from, to)) = state.fronts[1].zip(time)
                {
                    state.reel.sound(from, to);
                }
                let front = &mut state.fronts[which as usize];
                // Backwards is only the order of the pictures, unless it is far.
                *front = time.filter(|t| front.is_none_or(|f| *t > f || f - *t > SECOND)).or(*front);
                if which == Which::Video {
                    state.video_bytes += size;
                    if let Some(time) = *latest {
                        state.measured.video(time, size);
                    }
                    if let Some(time) = time {
                        state.reel.add(time);
                    }
                    let hidden = (packet.trim_start.max(packet.trim_end) as f64 * 0.000_09 + 1.0) as u64;
                    let hidden = hidden > 1 && packet.duration.is_some_and(|d| hidden >= d);
                    let shown = time;
                    let time = if hidden { Some(HIDDEN as i64) } else { time };
                    let format = state.picture.clone();
                    if let Some(format) = format.as_ref().filter(|_| packet.seal.is_none()) {
                        let found = state.captions.push(format, &packet, shown, fresh);
                        texted |= !found.0.is_empty();
                        state.captioned(shared, found);
                    }
                    if fresh {
                        state.begins = None;
                    } else if onward {
                        // No new start to wait for, if the sound wonders.
                        state.begins = time;
                    }
                    state.video.push_back(Timed { time, fresh, begins: false, item: packet, format });
                    if let Some(hop) = &mut state.hop {
                        hop.haul.landed.get_or_insert(hop.since.elapsed());
                    }
                } else {
                    state.sound_begun = true;
                    if let Some(base) = seam.known() {
                        state.based(base);
                    }
                    seam.sound(time, &packet);
                    let track = packet.track;
                    state.push_audio(track, time, fresh, packet);
                }
            }
            while let Some(packet) = waiting.pop_front() {
                let time = match packet.pts {
                    Some(pts) => {
                        let time = if packet.placed { Some(pts as i64) } else { join.follow(pts) }.map(|t| t + seam.base);
                        if time.is_none() {
                            waiting.push_front(packet);
                            break;
                        }
                        if time.is_some_and(|t| join.is_again(packet.track, t - seam.base)) {
                            continue;
                        }
                        time
                    }
                    None => *latest, // Teletext is sometimes sent without a time.
                };
                let Some(time) = time else { continue };
                let track = packet.track;
                if state.sounds.iter().any(|s| s.0 == track) {
                    state.push_audio(track, Some(time), false, packet);
                } else {
                    state.texts.push(track, time, packet);
                    texted = true;
                }
            }
            if end {
                let last = state.captions.finish();
                state.captioned(shared, last);
                state.texts.finish();
            }
            state.trim_spare();
            let (front, count) = state.front();
            if count != *counted {
                *counted = count; // The sound is often behind the picture, so it is a different meter.
                state.pulse.restart();
            }
            state.first = state.first.or(front);
            if let Some(time) = front {
                let now = Instant::now();
                let missing = state.missing(time);
                if missing > 0.0 {
                    state.pulse.missing(missing);
                    state.distance.rest();
                }
                let mut events = vec![state.pulse.arrived(time as f64 / SECOND as f64, before, now)];
                // What comes in segments always goes up and down.
                let whole = state.live && matches!(&*input, Source::Net(feed) if !feed.is_list());
                if let Some(here) = state.here(now).filter(|_| !state.clock.is_stopped()) {
                    if whole {
                        events.extend([before.and_then(|b| state.pulse.stock(b, now)), state.pulse.stock(here, now)]);
                    }
                    events.push(state.pulse.too_slow(here, now));
                }
                state.pulse.came(now);
                events.into_iter().flatten().for_each(|event| state.journal.add(event, now));
            }
            state.stats.repeated = join.repeated;
            if result == Ok(Chunk::New) {
                state.tapped(Tap::new_part);
                demuxer.restart();
                join.new_part();
            }
            if result == Ok(Chunk::Again) {
                state.tapped(Tap::new_part); // Only if the recording began just now.
                demuxer.restart();
                join.again();
            }
            if let Ok(Chunk::Behind(parts)) = result {
                demuxer.restart_lane();
                join.behind(demuxer.at_lane(), parts);
            }
        }
        if let Some(demuxer) = &*demuxer {
            let State { unplayable, journal, .. } = &mut *state;
            let picture = unplayable.tell(demuxer.tracks(), end || demuxer.error().is_some(), journal, Instant::now());
            // If nothing at all can be played it is reported separately below.
            if let Some(format) = picture.filter(|_| state.has_audio && !*only_sound && state.error.is_none()) {
                state.error = Some(format!("the picture can't be shown: {format} is not supported"));
                state.cause = Some(Cause::Format);
            }
            // The picture plays as usual, but the viewer should be told why it is silent.
            if state.has_video && !state.has_audio && state.error.is_none() && let Some(format) = unplayable::lost_sound(demuxer.tracks()) {
                state.error = Some(format!("the sound can't be played: {format} is not supported"));
                state.cause = Some(Cause::Format);
            }
        }
        // One that has already shown something waits for it to be open again.
        let begun = state.origin.is_some() || state.sound_begun || state.error.is_some();
        if scrambled.is_over(!begun && demuxer.as_ref().is_some_and(|d| d.is_scrambled()), end, Instant::now()) {
            state.shut_out();
        }
        // Nothing here can be played, and reading on does not make it better.
        let hopeless = !state.has_video && !state.has_audio && demuxer.as_ref().is_some_and(|d| d.error().is_some());
        if end || hopeless {
            // While the file finishes reading what waited for a key, it may have noticed what is wrong.
            if let Some(error) = demuxer.as_ref().and_then(|d| d.error()).filter(|_| hopeless && state.error.is_none()) {
                state.header(Some(error));
                state.error = Some(error.into());
            }
            if !state.has_video && !state.has_audio && state.error.is_none() {
                let tracks: Vec<Codec> = demuxer.iter().flat_map(|d| d.tracks()).map(|t| t.codec).collect();
                // What is encrypted may have been waiting for an answer that came only now, after the error was read
                // above.
                let known = demuxer.as_ref().and_then(|d| d.error()).map(str::to_owned);
                let error = known.unwrap_or_else(|| format!("Nothing to play. Tracks: {tracks:?}"));
                state.journal.add(Event::Failed(error.clone()), Instant::now());
                state.error = Some(error);
                state.cause = Some(Cause::Format);
                state.gave_up = true;
            }
            if hopeless {
                let locked = demuxer.as_ref().is_some_and(|d| d.lacks_key());
                (state.gave_up, state.cause) = (true, Some(if locked { keys.vault().cause() } else { Cause::Format }));
            }
            state.read = true;
        }
        if end || hopeless {
            // Whoever changes channel has done nothing wrong.
            let cut_off = input.cancel().is_some_and(|c| c.is_cancelled());
            let error = result.err().filter(|_| !cut_off).or(state.error.clone().filter(|_| hopeless));
            let short = || (end && !cut_off && source::is_cut_short(input, demuxer.as_ref())).then(|| Fail::new(Cause::Cut, source::CUT_SHORT));
            state.untap(error.map(|e| plain.unwrap_or(e.into())).or_else(short));
        }
        if state.paused {
            // Nobody else watches the buffer while whoever shows the pictures sleeps.
            state.tend(Instant::now());
            if texted || end || hopeless {
                shared.wake();
            }
        }
        shared.changed.notify_all();
        if hopeless {
            return;
        }
        if let Some(nap) = growth.nap(&state) {
            state.pulse.restart(); // It is not the network that is slow.
            let until = Instant::now() + nap;
            while !state.quit && state.epoch == epoch && !state.queue.undo && let left = until.saturating_duration_since(Instant::now()) && !left.is_zero() {
                state = shared.wait_for(state, left);
            }
        }
        while !end && !state.quit && state.epoch == epoch && state.full() && !state.must_record() {
            if demuxer.as_mut().is_some_and(|d| d.look_around()) {
                break; // Now that nobody is waiting it is possible to look for jumps in the clock.
            }
            if matches!(input, Source::File(_)) && growth.is_due() && let Some(demuxer) = demuxer.as_mut() {
                // The length follows along also when no more fits.
                drop(state);
                growth.look(input, demuxer, length);
                state = shared.lock();
                if state.epoch == epoch {
                    state.duration = demuxer.duration().map(|d| d as i64).or(state.duration);
                }
                continue;
            }
            state.pulse.restart(); // Now it is we who hold it back.
            state = shared.wait_for(state, Duration::from_millis(500));
            if let Source::Net(feed) = &*input {
                (state.window, state.range) = (feed.window(), feed.range()); // The live stream moves on while we wait.
                state.can_seek |= state.window.is_some();
            }
            if keys.vault().has_work() {
                break; // A license must be renewed, and it is our connection that is used.
            }
        }
    }
}

/// What the decoder should do next.
enum Job {
    Packet(Timed<Packet>),
    /// A packet that there is no key for.
    Shut,
    /// One that only the system can open.
    Sealed,
    /// Pictures have been finished since last time.
    Collect,
    /// Hand out everything, because the next packet starts something new or is something else.
    Flush,
    /// Everything has been read.
    Finish,
    /// Someone seeked: start over.
    Restart(u64),
    Quit,
}

/// Where we are after a seek.
#[derive(Default)]
struct Arrival {
    /// The last picture before the position. It is still visible there if the next one is delayed.
    before: Option<Shot>,
    arrived: bool,
}

impl Arrival {
    /// Everything has been read without us getting there: then the last picture is visible.
    fn finish(&mut self, state: &mut State) {
        if let Some((from, shot)) = state.from.zip(self.before.take()).filter(|_| !self.arrived) {
            state.earlier = Some(shot.time);
            state.pictures.push_back((from, shot.picture));
            self.arrived = true;
        }
    }
}

/// This many finished pictures of this kind wait ahead. A heavy scene or someone else's busy
/// processor is noticed only when they have run out. The GPU's own pictures are in a pool that the
/// decoder needs too, so there it says how many.
fn reserve(picture: &Picture) -> usize {
    if let Pixels::Card { owner, .. } = &picture.pixels {
        return owner.spare().clamp(PICTURES, MOST_PICTURES);
    }
    let format = &picture.format;
    let bytes: usize = (0..3).map(|n| { let (w, h) = format.plane(n); w * h * if format.bits(n) > 8 { 2 } else { 1 } }).sum();
    (PICTURE_MEMORY / bytes.max(1)).clamp(PICTURES, MOST_PICTURES)
}

/// Queues the pictures. False when they are no longer wanted.
fn show(shared: &Shared, epoch: u64, arrival: &mut Arrival, shots: &mut Vec<Shot>) -> bool {
    // Two of each when an interlaced picture has become two.
    let most = shots.first().map_or(PICTURES, |s| reserve(&s.picture)) * shots.len().max(1);
    for shot in shots.drain(..) {
        let mut state = shared.lock();
        while state.pictures.len() >= most && !state.quit && state.epoch == epoch {
            state = shared.wait(state);
        }
        if state.quit || state.epoch != epoch {
            return false;
        }
        if let Some(from) = state.from.filter(|_| !arrival.arrived) {
            if shot.time + shot.length <= from {
                state.passes(shot.time, &shot.picture);
                arrival.before = Some(shot);
                continue;
            }
            if shot.time > from {
                arrival.finish(&mut state);
            }
        }
        // The one before is no longer needed. One that is in the chip otherwise keeps its decoder alive.
        arrival.before = None;
        let first = !std::mem::replace(&mut arrival.arrived, true);
        let leaps = state.leaps_over(shot.time + shot.length, Instant::now());
        if !leaps {
            state.said_rate = Some(shot.picture.format.rate);
            state.pictures.push_back((shot.time, shot.picture));
        }
        drop(state);
        if !leaps {
            shared.changed.notify_all();
        }
        if first {
            tidy::picture();
        }
    }
    true
}

/// Writes to the log who decodes.
fn report(shared: &Shared, epoch: u64, routes: impl IntoIterator<Item = Route>) {
    for route in routes {
        let mut state = shared.lock();
        if state.epoch == epoch {
            state.load.on_card = route.card.is_some();
            state.journal.add(Event::Decoder(route), Instant::now());
        }
    }
}

fn decode_pictures(shared: &Arc<Shared>) {
    // The decoder is made for the format that the packet has.
    let mut decoder: Option<Decoder> = None;
    let mut playing: Option<Format> = None;
    let mut next_time: Option<i64> = None;
    let mut useless = false;
    let (mut fields, mut shots, mut arrival) = (Fields::default(), Vec::new(), Arrival::default());
    let mut epoch = 0;
    let (mut finished, mut broken) = (false, false);
    let mut hurry = Hurry::default();
    let mut coarsened = 0;
    let mut tap = trial::Tap::default();
    let work = Arc::new(effort::Effort::default());
    effort::join(Some(work.clone()));
    let mut film = sealed::Film::default();
    let (mut before, mut refused, mut input) = (locked::Before::default(), refused::Refused::default(), 0);
    loop {
        let job = {
            let mut state = shared.lock();
            loop {
                if state.quit {
                    break Job::Quit;
                }
                if state.epoch != epoch {
                    break Job::Restart(state.epoch);
                }
                if decoder.as_ref().is_some_and(Decoder::ready) {
                    break Job::Collect;
                }
                if state.video.front().is_some_and(|p| p.item.seal.is_some()) {
                    break if decoder.is_some() { Job::Flush } else { Job::Sealed };
                }
                let changed = |p: &Timed<Packet>| decoder.is_some() && (p.format != playing || p.item.lock == Lock::Shut);
                if state.video.front_mut().is_some_and(|p| std::mem::take(&mut p.fresh) || changed(p)) {
                    break Job::Flush;
                }
                if let Some(packet) = state.video.pop_front() {
                    state.video_bytes -= packet.item.data.len();
                    state.taken = packet.time.filter(|t| *t != HIDDEN as i64).max(state.taken);
                    if packet.item.lock == Lock::Shut {
                        break Job::Shut;
                    }
                    if packet.time != Some(HIDDEN as i64) {
                        hurry.passed();
                    } else if let Some(format) = &packet.format && hurry.passes(&packet.item.data, format, &mut state) {
                        continue;
                    }
                    if let Some(format) = playing.as_ref().filter(|_| arrival.arrived)
                        && hurry.skips(&packet.item.data, format, &mut state, Instant::now())
                    {
                        continue;
                    }
                    tap.follow(state.trial.as_ref());
                    break Job::Packet(packet);
                }
                if state.read && !finished {
                    break Job::Finish;
                }
                state = shared.wait(state);
            }
        };
        shared.changed.notify_all();
        let flush = matches!(job, Job::Flush);
        let mut sure = false;
        match job {
            Job::Quit => return,
            Job::Flush => {
                tap.cut(false);
                if let Some(decoder) = &mut decoder {
                    decoder.finish();
                }
            }
            Job::Restart(new) => {
                tap.cut(false);
                decoder = None;
                (fields, shots, arrival) = Default::default();
                hurry = Hurry::default();
                (next_time, epoch, finished) = (None, new, false);
                let now = {
                    let mut state = shared.lock();
                    state.load.restart();
                    state.input
                };
                work.take();
                let same = std::mem::replace(&mut input, now) == now;
                before.restart(same);
                refused.restart(same);
                continue;
            }
            Job::Collect => {}
            Job::Shut => {
                before.shut(shared, epoch);
                continue;
            }
            Job::Sealed => {
                if film.play(shared, epoch, &mut arrival) == sealed::Over::Other {
                    continue;
                }
                finished = true;
            }
            Job::Packet(mut packet) => {
                if decoder.is_none() {
                    film.close();
                    playing = packet.format.take();
                    playing.iter().for_each(|format| refused.begins(format));
                    decoder = playing.as_ref().and_then(|(codec, private, _)| Decoder::new(*codec, private));
                    shared.lock().load.cores = playing.as_ref().map_or(0, |p| Decoder::threads(p.0));
                    if let Some(decoder) = &mut decoder {
                        let choice = shared.card.lock().unwrap_or_else(|e| e.into_inner()).clone();
                        decoder.set_memory(shared.memory_limit.load(Ordering::Relaxed));
                        report(shared, epoch, decoder.use_card(&choice));
                        decoder.describe(playing.as_ref().and_then(|p| p.2));
                        // Wakes this thread when a picture is finished in another. The lock makes sure that the wakeup is
                        // not lost.
                        let waiting = shared.clone();
                        decoder.set_waker(Arc::new(move || {
                            drop(waiting.lock());
                            waiting.changed.notify_all();
                        }));
                    }
                }
                // The decoder gets the time without wrapping, which the picture then carries.
                packet.item.pts = packet.time.map(|t| t as u64);
                sure = before.takes(&packet, playing.as_ref().map(|p| p.0));
                sure |= playing.as_ref().is_some_and(|format| refused.takes(&packet.item, format));
                if let Some(format) = &playing {
                    tap.packet(&packet.item, format);
                }
                if let Some(decoder) = &mut decoder {
                    // The GPU is compared with these pictures while it is being tested, so then they must be exact.
                    decoder.set_coarse(hurry.coarse() && !tap.is_on());
                    effort::skip();
                    decoder.push(&packet.item);
                    effort::tick();
                    let count = decoder.coarsened();
                    let more = count.saturating_sub(std::mem::replace(&mut coarsened, count));
                    if more > 0 {
                        hurry.helped();
                        shared.lock().load.coarse(more as u32, Instant::now());
                    }
                }
            }
            Job::Finish => {
                if let Some(decoder) = &mut decoder {
                    decoder.finish();
                }
                finished = true;
            }
        }
        // When everything has been fed in we wait for the pictures that are in progress.
        let next = |decoder: &mut Option<Decoder>| {
            effort::skip();
            let picture = decoder.as_mut()?.next_picture(finished || flush || sure);
            effort::tick();
            picture
        };
        while let Some(picture) = next(&mut decoder) {
            let (count, per) = picture.format.rate;
            let halves = if picture.repeat_first && !picture.format.progressive { 3 } else { 2 };
            let length = SECOND * i64::from(per) * halves / (2 * i64::from(count));
            if picture.pts == Some(HIDDEN) {
                continue;
            }
            tap.picture(&picture);
            let Some(time) = picture.pts.map(|t| t as i64).or(next_time) else { continue };
            next_time = Some(time + length);
            {
                let mut state = shared.lock();
                state.load.picture(time, work.take());
                refused.picture(time, &mut state);
                if !before.picture(time, &picture, playing.as_ref().map(|p| p.0), &mut state) {
                    continue;
                }
            }
            if !flush && std::mem::take(&mut broken) {
                shared.lock().begins = Some(time);
            }
            let room = (length * reserve(&picture) as i64) as f64;
            let (ahead, more) = {
                let state = shared.lock();
                let runs = !state.clock.is_stopped() && !state.paused && arrival.arrived;
                let ahead = state.time(Instant::now()).filter(|_| runs && state.leaping(Instant::now()).is_none()).map(|clock| time as f64 - clock).filter(|ahead| ahead.abs() < FOREIGN);
                (ahead, !state.video.is_empty())
            };
            hurry.done(ahead, room, more, Instant::now());
            let wanted = match shared.deinterlace.load(Ordering::Relaxed) {
                _ if hurry.on() => Deinterlace::No,
                0 => Deinterlace::No,
                1 => Deinterlace::Auto,
                _ => Deinterlace::Always,
            };
            fields.push(Shot { time, length, picture }, wanted, &mut shots);
            if !show(shared, epoch, &mut arrival, &mut shots) {
                break;
            }
        }
        refused.starved(decoder.as_mut().map_or(0, |d| d.refused()));
        if before.judge(shared, epoch, playing.as_ref().map(|p| p.0)) | refused.judge(shared, epoch, finished) {
            decoder = None;
        }
        let now = decoder.as_ref().is_some_and(|d| d.useless());
        if now != useless {
            useless = now;
            shared.lock().useless = now;
        }
        report(shared, epoch, decoder.iter_mut().flat_map(|d| std::iter::from_fn(|| d.news())));
        if finished {
            tap.cut(true);
        }
        if finished || flush {
            fields.finish(&mut shots);
            show(shared, epoch, &mut arrival, &mut shots);
        }
        if flush {
            // Pictures that build on what is missing are never shown.
            decoder = None;
            next_time = None;
            broken = true;
        }
        if finished {
            let mut state = shared.lock();
            if state.epoch == epoch {
                arrival.finish(&mut state);
                state.video_done = true;
                if state.paused {
                    shared.wake();
                }
            }
            drop(state);
            shared.changed.notify_all();
        }
    }
}
