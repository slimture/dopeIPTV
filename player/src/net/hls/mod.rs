//! HLS (RFC 8216): a list of small files, which are fetched one after another on
//! the same connection. The segments are MPEG-TS or fMP4. If the audio is in a list of its
//! own, segments are fetched from both alternately, never at the same time. Separate subtitles
//! are fetched the same way, but may never hold up video and audio. DASH is fetched
//! in the same way, from lists that `dash` makes.
mod haste;
mod height;
pub mod playlist;

use super::aes::{Cbc, padding};
use crate::demux::keys::Secret;
use super::dash::{self, Dash};
use super::backoff::{Backoff, denied};
use super::error::{Cause, Error, Kind};
use super::http::{Client, Head, Note};
use super::patience::Supply;
use super::url::Url;
use super::{Chunk, Quiet};
use crate::demux::{Codec, bare, mp4, ttml};
use crate::player::tracks::same_language;
use crate::video::Decoder;
use playlist::{Caption, Lock, Map, Master, Media, Playlist, Rendition, Segment, Variant};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// How many target durations from the end a live stream starts (RFC 8216, 6.3.3).
const FROM_END: f64 = 3.0;
/// How many times the same segment is tried, then a live stream goes on without it.
const TRIES: usize = 3;
/// How many times in a row the list may fail to arrive before we start over from the address we were
/// given.
const LIST_TRIES: usize = 3;
/// If a segment is missing in a live stream although there are more after it, it gets this much time,
/// counted in target durations and at most in seconds. If it is denied for some other reason it is
/// usually the whole server, and then it gets more time.
const LATE: f64 = 0.5;
const LATEST: f64 = 3.0;
const REFUSED_FOR: f64 = 5.0;
/// But when the player has less left than this, in seconds, it is time to take what there is.
const NEED: f64 = 1.0;
/// We do not ask for a segment that does not exist more often than this.
const SOON: Duration = Duration::from_millis(500);
/// And this often is how we ask, for this many seconds, when the picture is waiting for it.
const EAGER: f64 = 20.0;
/// How many segments ahead are tried before those that were missing count as gone.
const FORWARD: u64 = 8;
/// A film, and a live stream that never started, gives up after this many
/// failures in a row.
const GIVE_UP: usize = 6;
/// How many segments in a row may be missing in a finished list. After that it is more than a gap.
const GONE: usize = 100;
/// If the server answers with an error other than that the segment does not exist, it may pass: then
/// the first one is tried this many times, and every segment after it this many.
const TRIES_REFUSED: usize = GIVE_UP - 1;
const TRIES_NEXT: usize = 2;
/// If this many segments in a row are denied it is the server that is gone, and not the segments.
const REFUSED: usize = 3;
/// And after this many fetches of a list where nothing new arrives.
const STALE: usize = 4;
const PART: usize = 32 << 10;
/// How large the header before the segments may be.
const MOST_MAP: usize = 4 << 20;
const MOST_KEYS: usize = 4;
const MOST_ENTRIES: usize = 300;
/// How many target durations video and audio may differ, when one has to wait.
const APART: f64 = 2.0;
/// It is possible to seek in a live stream when the list reaches this far back, in seconds.
const WINDOW: f64 = 30.0;
/// This many segments in a row must arrive this much faster than the next quality
/// needs, before we go up to it.
const QUICK: usize = 4;
const MARGIN: f64 = 2.0;
/// The minimum time after a change of quality until we go up.
/// Twice as long for each time it did not last, and in the end never.
const CALM: Duration = Duration::from_secs(20);
const FALLS: u32 = 3;
/// How little before the place where we are an audio track that is chosen along the way begins.
const BEFORE: f64 = 0.5;
/// The longest we sleep before the reader is told that nothing has arrived.
const NAP: Duration = Duration::from_millis(30);

enum Next {
    Go,
    /// Nothing has arrived yet.
    Wait,
    End,
}

/// The segment being read right now.
struct Open {
    segment: Segment,
    cbc: Option<Cbc>,
    /// Read from the network but not handed on: encrypted, and decrypted from `at`.
    locked: Vec<u8>,
    plain: Vec<u8>,
    at: usize,
    ended: bool,
    checked: bool,
    /// How much is to be skipped, because it has already been handed over.
    skip: u64,
    bytes: u64,
    /// The size of all of it, if the server said it, and how fast it is arriving.
    size: Option<u64>,
    flow: haste::Flow,
    busy: Duration,
    /// From the request until everything has arrived, and whether the reader paused in the meantime.
    begun: Instant,
    last: Instant,
    paused: bool,
    /// How much must be read before the height of the picture is searched for in it.
    look: Option<usize>,
    secret: Option<Secret>,
}

/// Something to choose from, with the address in each group.
struct Entry {
    info: Rendition,
    places: Vec<(String, Option<String>)>,
}

/// An audio track or a subtitle that the player can choose.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Listed {
    /// The number in `Chunk::Lane`. Zero is the video's own segments.
    pub lane: usize,
    pub codec: Codec,
    pub info: Rendition,
    /// Closed captions that are in the picture, and which: CC1 to CC4, or the number of the service.
    pub caption: Option<u8>,
}

/// What the latest data read belongs to.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Place {
    pub role: Role,
    /// The number in `Chunk::Lane`, and the segment's number in its list.
    pub lane: usize,
    pub number: u64,
    /// Where the segment begins and how long it is, in seconds.
    pub start: f64,
    pub length: f64,
    /// How many parts behind the video, as in `Chunk::Behind`.
    pub behind: usize,
    /// Was it the header before the segments, and is there one?
    pub head: bool,
    pub headed: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Role {
    Picture,
    Sound,
    Text,
}

/// A list of segments, and where in it we are.
#[derive(Clone)]
struct Lane {
    role: Role,
    /// What is said in `Chunk::Lane`.
    number: usize,
    /// The address in the master playlist.
    uri: Option<String>,
    url: Url,
    list: Media,
    loaded: Instant,
    changed: bool,
    /// Fetch the list immediately next time.
    hurry: bool,
    /// The number of the next segment.
    next: u64,
    /// Where it begins, in seconds. Counted from the same place for video and audio.
    position: f64,
    /// And where the first segment of the list begins.
    begins: f64,
    /// What has been handed over of the segment `next`, if it has to be fetched again.
    given: u64,
    tries: usize,
    /// The discontinuity before the segment `next` has already been announced.
    crossed: bool,
    /// The part it is in, when the video has come further, and whether the reader knows where it is.
    part: Option<usize>,
    told: bool,
    failures: usize,
    behind: u32,
    /// The header that applies, and what has not been handed on of it.
    map: Option<Arc<Map>>,
    init: Vec<u8>,
    /// What is to be added to the times, if it has been announced.
    shift: Option<i64>,
    /// The key to the content, if it has been announced.
    secret: Option<Secret>,
    /// This segment is not on the server: from and to, in seconds.
    hole: Option<(f64, f64)>,
    /// The first of the segments that could not be fetched, while those after it are tried.
    missed: Option<u64>,
    /// When it began to give trouble, and when it is to be tried again.
    troubled: Option<Instant>,
    again: Option<Instant>,
    /// The list is to be fetched before then, to see if the server answers at all, and whether it did.
    prove: bool,
    proven: bool,
    /// How many in a row have been missing, and has any arrived at all?
    gone: usize,
    worked: bool,
}

/// Changes of quality.
struct Quality {
    /// Bits per second lately.
    speed: Option<f64>,
    /// Slow fetches in a row, and the speed of the latest fast ones.
    slow: u32,
    /// Fetches in a row that were only a little too slow.
    tight: u32,
    rates: Vec<f64>,
    changed: Instant,
    /// How many times we have had to go down from each variant.
    falls: Vec<u32>,
    /// The variant we came from, until the new one has given a list.
    before: Option<usize>,
    /// The next segment of the video is from another variant.
    renew: bool,
    /// The player already has the beginning of the segment in turn, from another variant.
    partly: bool,
    /// How much it had been given, until the new variant has given a list.
    undone: u64,
    /// The computer cannot keep up with pictures of this many rows.
    heavy: Option<usize>,
}

pub struct Hls {
    /// The address we were given from the start.
    origin: Url,
    dash: Option<Dash>,
    variants: Vec<Variant>,
    entries: Vec<Entry>,
    /// The captions that are in the picture.
    captions: Vec<Caption>,
    master: Url,
    variant: usize,
    /// The video, and then the audio and the text if they are separate.
    lanes: Vec<Lane>,
    /// Where each new part has begun since we started here, and whether the list said so.
    parts: Vec<(f64, bool)>,
    /// Audio and text to change to, and where the player was then.
    wanted: [Option<(Option<usize>, Option<i64>)>; 2],
    /// The one we are working on, and the one we have said that what arrives belongs to.
    at: usize,
    told: usize,
    open: Option<Open>,
    /// To be announced before the next data.
    say: Vec<Chunk>,
    /// The latest was the header before the segments.
    heading: bool,
    begun: bool,
    /// Nothing has been handed over since we started here.
    fresh: bool,
    /// How many segments have been missing on the server.
    missing: u64,
    lack: Option<Error>,
    /// The latest error, and how many times the list has been unchanged, before anything has arrived.
    refused: Option<Error>,
    stale: usize,
    /// The latest keys: video and audio can have one each.
    keys: Vec<(Url, [u8; 16])>,
    quality: Quality,
    /// Variants where the height has already been searched for in the segments.
    seen: Vec<String>,
    backoff: Backoff,
    quiet: Quiet,
    /// The error has been reported, and is to be taken back when something arrives.
    failing: bool,
    /// How much the player has left, when someone is playing.
    pub supply: Supply,
    /// Can the reader handle a segment beginning once more, in another quality (`Chunk::Again`)?
    pub may_redo: bool,
}

fn sound_of(codecs: &str) -> Codec {
    match codecs {
        c if c.contains("ec-3") => Codec::Eac3,
        c if c.contains("ac-4") => Codec::Unknown(0),
        c if c.contains("ac-3") => Codec::Ac3,
        c if c.contains("mp4a.40.34") || c.contains("mp4a.6") => Codec::MpegAudio,
        c if c.contains("opus") => Codec::Opus,
        c if c.contains("flac") => Codec::Flac,
        c if c.contains("alac") => Codec::Alac,
        _ => Codec::Aac,
    }
}

/// Can we decode the video? What we do not recognize may be tried.
fn playable(codecs: &str) -> bool {
    codecs.split(',').all(|c| {
        let mut parts = c.trim().split('.');
        let (name, profile) = (parts.next().unwrap_or(""), parts.next().unwrap_or(""));
        match name {
            // Main, Main 10, Main Still and those with more bits or denser chroma.
            // The rest have several layers or are for screen content.
            "hvc1" | "hev1" => {
                let profile = profile.trim_start_matches(['a', 'b', 'c']);
                Decoder::can_play(Codec::Hevc) && matches!(profile, "" | "1" | "2" | "3" | "4" | "5")
            }
            // The sound is one we cannot play. A variant with other sound comes first.
            "ac-4" => false,
            "dvh1" | "dvhe" => Decoder::can_play(Codec::Hevc),
            "av01" => Decoder::can_play(Codec::Av1),
            // In AV1 it is called this only when the colors are Dolby's own, and those we do not support there.
            "dav1" => false,
            "vp09" | "vp9" => Decoder::can_play(Codec::Vp9),
            _ => true,
        }
    })
}

/// How good the picture probably is: the bit rate, counted as if everything were H.264. How
/// much better the newer ones are depends on the encoder, so the numbers are a cautious guess.
fn rank(variant: &Variant) -> u64 {
    let has = |names: &[&str]| names.iter().any(|n| variant.codecs.contains(n));
    let halves = if has(&["av01", "dav1"]) { 4 } else if has(&["hvc1", "hev1", "dvh", "vp09", "vp9"]) { 3 } else { 2 };
    variant.bandwidth.saturating_mul(halves) / 2
}

/// What is to be fetched when the video is not needed: preferably the audio's own list, in the language
/// that is wanted. Otherwise, or if there is none, the lightest one that has audio in it.
fn without_picture(master: Master, languages: &[String]) -> Vec<Variant> {
    let Master { mut variants, renditions, .. } = master;
    let elsewhere = |v: &Variant| renditions.iter().any(|r| !r.text && r.uri.is_some() && Some(&r.group) == v.audio.as_ref());
    // The best video may lack an audio list of its own although the others have one.
    let best = variants.iter().max_by_key(|v| (worth(v), elsewhere(v), rank(v))).cloned();
    let group = best.as_ref().and_then(|v| v.audio.as_ref());
    let sounds = || renditions.iter().filter(|r| !r.text && Some(&r.group) == group);
    let speaks = |r: &Rendition, l: &str| r.language.as_deref().is_some_and(|own| same_language(own, l));
    let wished = languages.iter().find_map(|l| sounds().filter(|r| speaks(r, l)).min_by_key(|r| (r.described, !r.default)));
    let usual = || sounds().min_by_key(|r| (r.uri.is_some(), !r.default, !r.auto));
    let apart = wished.or_else(usual).zip(best.as_ref()).and_then(|(r, v)| {
        let codecs = if r.codecs.is_empty() { v.codecs.clone() } else { r.codecs.clone() };
        Some(Variant { uri: r.uri.clone()?, bandwidth: 0, codecs, height: 0, audio: None, text: None, captions: None })
    });
    variants.sort_by_key(|v| (elsewhere(v), worth(v) >= 2, v.bandwidth));
    apart.into_iter().chain(variants).collect()
}

/// Can it be played? Higher is better.
fn worth(variant: &Variant) -> u32 {
    let codecs = &variant.codecs;
    // Only audio, for those who have a very bad network.
    let sound = |c: &str| ["mp4a", "ac-3", "ec-3", "ac-4", "opus", "flac", "alac"].iter().any(|s| c.trim().starts_with(s));
    let silent = !codecs.is_empty() && variant.height == 0 && codecs.split(',').all(sound);
    u32::from(!silent) * 2 + u32::from(playable(codecs))
}

impl Lane {
    fn new(role: Role, number: usize, uri: Option<String>, url: Url) -> Self {
        Self {
            role,
            number,
            uri,
            url,
            list: Media::default(),
            loaded: Instant::now(),
            changed: true,
            hurry: false,
            next: 0,
            position: 0.0,
            begins: 0.0,
            given: 0,
            tries: 0,
            crossed: false,
            part: None,
            told: false,
            failures: 0,
            behind: 0,
            map: None,
            init: Vec::new(),
            shift: None,
            secret: None,
            hole: None,
            missed: None,
            troubled: None,
            again: None,
            prove: false,
            proven: false,
            gone: 0,
            worked: false,
        }
    }

    fn end(&self) -> u64 {
        self.list.first + self.list.segments.len() as u64
    }

    fn done(&self) -> bool {
        self.list.ended && self.next >= self.end()
    }

    fn segment(&self) -> Option<&Segment> {
        self.list.segments.get(usize::try_from(self.next.checked_sub(self.list.first)?).ok()?)
    }

    fn target(&self) -> f64 {
        // A faulty zero must not become one request per millisecond.
        self.list.target.clamp(1.0, 60.0)
    }

    /// How long we should wait before the list can have something new.
    fn wait(&self) -> f64 {
        let wait = if self.changed { self.target() } else { self.target() / 2.0 };
        if self.hurry { 0.0 } else { (wait - self.loaded.elapsed().as_secs_f64()).max(0.0) }
    }

    /// Where each segment begins, in seconds from the beginning of the list.
    fn starts(&self) -> impl Iterator<Item = (u64, f64)> {
        let mut at = 0.0;
        let begins = self.list.segments.first().and_then(|s| s.date).filter(|_| self.list.placed);
        (self.list.first..).zip(&self.list.segments).map(move |(number, segment)| {
            if let (Some(begins), Some(date)) = (begins, segment.date) {
                return (number, date - begins);
            }
            at += segment.duration;
            (number, at - segment.duration)
        })
    }

    fn length(&self) -> f64 {
        if self.list.placed && let (Some(a), Some(b)) = (self.list.segments.first(), self.list.segments.last()) {
            return b.date.unwrap_or(0.0) + b.duration - a.date.unwrap_or(0.0);
        }
        self.list.segments.iter().map(|s| s.duration).sum()
    }

    fn start_of(&self, number: u64) -> f64 {
        self.starts().find(|s| s.0 >= number).map_or(self.length(), |s| s.1)
    }

    /// Receives a new list, with the same counting of time as the old one.
    fn take(&mut self, mut list: Media, url: Url, loaded: Instant) {
        if list.placed {
            self.renumber(&mut list);
        }
        self.changed = list != self.list;
        let old = std::mem::replace(&mut self.list, list);
        (self.url, self.loaded) = (url, loaded);
        if self.list.placed {
            if !self.changed {
                self.loaded = Instant::now(); // Otherwise we ask again immediately, over and over.
            }
            self.begins = self.list.segments.first().and_then(|s| s.date).unwrap_or(self.begins);
            self.settle();
        } else if old.segments.is_empty() {
            self.begins = self.position;
        } else if (self.list.first..=self.end()).contains(&self.next) {
            self.begins = self.position - self.start_of(self.next);
        } else if self.list.first > old.first {
            // Segments we never saw count as being as long as the others.
            let gone = usize::try_from(self.list.first - old.first).unwrap_or(usize::MAX);
            let unseen = gone.saturating_sub(old.segments.len()).min(100_000) as f64;
            self.begins += old.segments.iter().take(gone).map(|s| s.duration).sum::<f64>() + unseen * self.target();
        }
    }

    /// In DASH the segments have no numbers that hold across periods and changes. They are therefore
    /// counted by time, so that the same segment gets the same number as in the previous list.
    fn renumber(&self, list: &mut Media) {
        const FIRST: u64 = 1 << 40;
        let Some(first) = list.segments.first() else { return list.first = self.list.first };
        let date = |s: &Segment| s.date.unwrap_or(0.0);
        let same = |a: &Segment, b: &Segment| (date(a) - date(b)).abs() < 0.5 * a.duration.min(b.duration).max(0.01);
        let old = &self.list.segments;
        let Some(last) = old.last() else { return list.first = FIRST };
        let at = old.partition_point(|s| date(s) + s.duration / 2.0 < date(first));
        list.first = match old.get(at) {
            Some(s) if same(s, first) => self.list.first + at as u64,
            // The old list begins later than the new one.
            Some(s) => (self.list.first + at as u64).saturating_sub(list.segments.partition_point(|n| date(n) + n.duration / 2.0 < date(s)) as u64),
            None => self.end() + ((date(first) - date(last) - last.duration) / self.target()).clamp(0.0, 1e6).round() as u64,
        };
    }

    /// If the list says exactly where the segment in turn is, that applies.
    fn settle(&mut self) {
        if self.list.placed && let Some(date) = self.segment().and_then(|s| s.date) {
            self.position = date;
        }
    }

    /// Closer to `time`, but backward only across the discontinuities that are known.
    fn back_to(&mut self, time: f64, known: &[f64]) {
        let stops = |l: &Self| l.segment().is_some_and(|s| s.discontinuity && !l.is_at(known, s));
        while self.position > time && self.next > self.list.first && !stops(self) {
            let Some(before) = self.list.segments.get((self.next - 1 - self.list.first) as usize) else { return };
            self.go(self.next - 1, self.position - before.duration);
        }
    }

    /// Does the segment in turn begin at any of the places? The times of the lists are approximate.
    fn is_at(&self, places: &[f64], segment: &Segment) -> bool {
        places.iter().any(|p| (p - self.position).abs() <= segment.duration / 2.0)
    }

    /// Moves on to the part that the segment in turn is in. True when the reader is to be told.
    fn catch_up(&mut self, parts: &[(f64, bool)]) -> bool {
        let (length, mut breaks) = self.segment().map_or((0.0, false), |s| (s.duration, s.discontinuity && !self.crossed));
        let before = self.part;
        while let Some(part) = self.part {
            let Some(&(begins, listed)) = parts.get(part) else {
                self.part = None;
                break;
            };
            // Without a mark in its own list the time has to decide, for a discontinuity only when it is certain.
            let late = if listed { length } else { -length / 2.0 };
            if !(listed && std::mem::take(&mut breaks)) && self.position < begins + late {
                break;
            }
            self.part = Some(part + 1);
            self.crossed = true;
        }
        let first = !std::mem::replace(&mut self.told, true);
        self.part != before || first && !parts.is_empty()
    }

    /// The segment where the time is, or the nearest one. Better a little early than late.
    fn number_at(&self, time: f64) -> u64 {
        self.starts().take_while(|s| s.1 <= time).last().map_or(self.list.first, |s| s.0)
    }

    /// How many discontinuities there have been when the next segment begins.
    fn breaks(&self) -> u64 {
        let upto = (self.next + 1).saturating_sub(self.list.first) as usize;
        let seen = self.list.segments.iter().take(upto).filter(|s| s.discontinuity).count();
        self.list.breaks.saturating_add(seen as u64)
    }

    /// The wall clock time of each segment, if the list says it.
    fn dates(&self) -> impl Iterator<Item = (u64, f64)> {
        let mut clock = None;
        (self.list.first..).zip(&self.list.segments).filter_map(move |(number, segment)| {
            let start: Option<f64> = segment.date.or(clock);
            clock = start.map(|s| s + segment.duration);
            Some((number, start?))
        })
    }

    /// To another segment, from its beginning.
    fn go(&mut self, number: u64, position: f64) {
        (self.next, self.position) = (number, position);
        (self.given, self.tries, self.crossed) = (0, 0, false);
        self.settle();
    }

    /// Nothing is wrong with the segment in turn.
    fn calm(&mut self) {
        (self.missed, self.troubled, self.again, self.prove, self.proven) = (None, None, None, false, false);
    }

    /// Is it waiting to try the same segment again?
    fn rests(&self) -> bool {
        self.again.is_some_and(|again| again > Instant::now())
    }

    /// To the segment after.
    fn step(&mut self) {
        let length = self.segment().map_or(0.0, |s| s.duration);
        self.go(self.next + 1, self.position + length);
    }

    /// Follows another list that has `main.next` in turn.
    fn follow(&mut self, main: &Lane) {
        self.find(main, 0.0);
        self.begins = self.position - self.start_of(self.next);
    }

    /// Continues where `old`, the same stream in another quality, was. Its list may be old, when a slow segment was
    /// fetched in the meantime. In a live stream the end has then moved on by as much as the time that has passed.
    fn replace(&mut self, old: &Lane) {
        let gone = self.loaded.saturating_duration_since(old.loaded).as_secs_f64();
        let whole = (gone / old.target()).floor() * old.target();
        self.find(old, if old.list.ended { 0.0 } else { whole });
        self.begins = self.position - self.start_of(self.next);
    }

    /// `gone`: how much older the other list is, in seconds.
    fn find(&mut self, main: &Lane, gone: f64) {
        if self.list.placed {
            let number = self.dates().take_while(|d| d.1 <= main.position + 0.01).last().map_or(self.list.first, |d| d.0);
            return self.go(number, main.position);
        }
        let start = main.start_of(main.next);
        if main.list.ended && self.list.ended {
            let number = self.number_at(start + 0.01);
            return self.go(number, self.start_of(number) + (main.position - start));
        }
        // The wall clock times apply to both. Otherwise the same number is the same time in two identical
        // lists, and in other cases it is the end that is roughly the same: better
        // audio that no one has time to hear than that it begins too late.
        let date = main.dates().find(|d| d.0 == main.next).map(|d| d.1);
        if let Some(date) = date && let Some(own) = self.dates().take_while(|d| d.1 <= date + 0.01).last() {
            return self.go(own.0, main.position + own.1 - date);
        }
        let most = main.end() + (gone / main.target()).ceil() as u64 + 2;
        let moved = gone > 0.0 && self.list.first + 2 >= main.list.first && (main.end().saturating_sub(2)..=most).contains(&self.end());
        let alike = moved || self.list.first.abs_diff(main.list.first) <= 2 && (self.length() - main.length()).abs() < 1.5 * main.target();
        if alike && (self.list.first..self.end()).contains(&main.next) {
            return self.go(main.next, main.position);
        }
        if moved && main.next < self.list.first {
            // The server no longer has it: the oldest that is left, so that as little as possible is lost.
            return self.go(self.list.first, main.position + (self.list.first - main.next) as f64 * self.target());
        }
        let wanted = self.length() - (main.length() - start) - self.target() - gone;
        let number = self.number_at(wanted);
        self.go(number, main.position + self.start_of(number) - wanted - self.target());
    }

    /// Where the playback begins: at the beginning of a film, near the end of a live stream.
    fn beginning(&self) -> u64 {
        let total = self.length();
        let from = match self.list.start {
            Some(start) if start < 0.0 => total + start,
            Some(start) => start,
            None if self.list.ended => return self.list.first,
            None => total - FROM_END * self.target(),
        };
        self.number_at(from)
    }
}

impl Hls {
    /// `text` is the list that was at `url`.
    pub fn new(client: &mut Client, origin: Url, url: Url, text: &[u8]) -> Result<Self, Error> {
        let mut this = Self {
            origin,
            dash: None,
            variants: Vec::new(),
            entries: Vec::new(),
            captions: Vec::new(),
            master: url.clone(),
            variant: 0,
            lanes: vec![Lane::new(Role::Picture, 0, None, url.clone())],
            parts: Vec::new(),
            wanted: [None, None],
            at: 0,
            told: 0,
            open: None,
            say: Vec::new(),
            heading: false,
            begun: false,
            fresh: true,
            missing: 0,
            lack: None,
            refused: None,
            stale: 0,
            keys: Vec::new(),
            quality: Quality { speed: None, slow: 0, tight: 0, rates: Vec::new(), changed: Instant::now(), falls: Vec::new(), before: None, renew: false, partly: false, undone: 0, heavy: None },
            seen: Vec::new(),
            backoff: Backoff::new(client.options.waits),
            quiet: Quiet::new(&client.options),
            failing: false,
            supply: Supply::default(),
            may_redo: false,
        };
        this.enter(client, url, text)?;
        let first = this.lanes[0].beginning();
        this.start_from(first);
        Ok(this)
    }

    fn lane(&mut self) -> &mut Lane {
        &mut self.lanes[self.at]
    }

    fn of(&self, role: Role) -> Option<usize> {
        self.lanes.iter().position(|l| l.role == role)
    }

    /// Receives the list at the address we were given, which can be a list of lists.
    fn enter(&mut self, client: &mut Client, url: Url, text: &[u8]) -> Result<(), Error> {
        let loaded = Instant::now();
        if dash::looks_like(text) {
            match &mut self.dash {
                Some(dash) => dash.again(client, url.clone(), text)?,
                None => self.dash = Some(Dash::new(client, url.clone(), text)?),
            }
            let master = self.dash.as_mut().map(Dash::master).unwrap_or_default();
            self.master = url;
            self.choices(client, master);
            return self.load_all(client);
        }
        client.vault.note(playlist::protections(text));
        match playlist::parse(text).map_err(|e| e.at(&url))? {
            Playlist::Media(list) => {
                self.lanes[0].take(list, url, loaded);
                self.variants.clear();
                self.entries.clear();
                self.lanes.truncate(1);
                Ok(())
            }
            Playlist::Master(master) => {
                self.master = url;
                self.choices(client, master);
                loop {
                    match self.load_all(client) {
                        Ok(()) => return Ok(()),
                        Err(e) if e.is_cancelled() || self.variant + 1 >= self.variants.len() => return Err(e),
                        // The list may exist for another variant.
                        Err(error) => {
                            client.note(Note::Again(error));
                            self.variant += 1;
                        }
                    }
                }
            }
        }
    }

    /// The variants, best first, and what audio and text there is.
    fn choices(&mut self, client: &Client, master: Master) {
        if client.options.only_sound {
            // Only the order: there is nothing to choose between afterwards.
            let variants = without_picture(master, &client.options.languages);
            if self.variants != variants {
                (self.quality.falls, self.variant) = (vec![0; variants.len()], 0);
            }
            (self.variants, self.entries) = (variants, Vec::new());
            return;
        }
        self.captions = master.captions;
        let mut variants = master.variants;
        // What we have seen ourselves also applies when the list is fetched again.
        for v in variants.iter_mut().filter(|v| v.height == 0) {
            v.height = self.variants.iter().find(|old| old.uri == v.uri).map_or(0, |old| old.height);
        }
        // All above the limit end up last, lowest first.
        variants.sort_by_key(|v| {
            let over = is_over(&client.options, v);
            let order = if over { v.bandwidth } else { u64::MAX - rank(v) };
            (std::cmp::Reverse(worth(v)), over, order, std::cmp::Reverse(v.height))
        });
        // The same list once more, with the audio in another format, is nothing to change to.
        let mut known = std::collections::HashSet::new();
        variants.retain(|v| known.insert(v.uri.clone()));
        let alike = |a: &[Variant], b: &[Variant]| a.iter().map(|v| v.bandwidth).eq(b.iter().map(|v| v.bandwidth));
        if !alike(&variants, &self.variants) {
            self.quality.falls = vec![0; variants.len()];
            self.variant = client.options.expected.map_or(0, |speed| {
                let fits = |v: &Variant| v.bandwidth as f64 <= 0.8 * speed as f64;
                let alike = variants.iter().take_while(|v| worth(v) == worth(&variants[0]) && !is_over(&client.options, v));
                let last = alike.clone().count().saturating_sub(1);
                alike.enumerate().find(|(_, v)| fits(v)).map_or(last, |v| v.0)
            });
            if let Some(most) = client.options.max_height {
                let allowed: Vec<_> = variants.iter().take_while(|v| worth(v) == worth(&variants[0]) && !is_over(&client.options, v)).collect();
                self.variant = self.variant.max(height::guess(&allowed, most));
            }
        }
        self.variants = variants;
        self.entries.clear();
        for r in master.renditions {
            let same = |e: &&mut Entry| {
                (e.info.text, e.info.described, &e.info.name, &e.info.language) == (r.text, r.described, &r.name, &r.language)
            };
            let room = self.entries.len() < MOST_ENTRIES;
            match self.entries.iter_mut().filter(|e| e.places.iter().all(|p| p.0 != r.group)).find(same) {
                Some(entry) => entry.places.push((r.group, r.uri)),
                None if room => {
                    let places = vec![(r.group.clone(), r.uri.clone())];
                    self.entries.push(Entry { info: r, places });
                }
                None => {}
            }
        }
    }

    /// The audio tracks that belong to the variant, with their addresses.
    fn sounds(&self) -> impl Iterator<Item = (usize, &Entry, Option<&String>)> {
        let group = self.variants.get(self.variant).and_then(|v| v.audio.as_ref());
        self.entries.iter().enumerate().filter(|e| !e.1.info.text).filter_map(move |(at, e)| {
            let place = e.places.iter().find(|p| Some(&p.0) == group)?;
            Some((at, e, place.1.as_ref()))
        })
    }

    /// The audio track that the list proposes. Nothing means the one in the video's own segments.
    fn proposed(&self) -> Option<usize> {
        if self.sounds().any(|s| s.2.is_none()) {
            return None;
        }
        let own = self.sounds().min_by_key(|(_, e, _)| (!e.info.default, !e.info.auto));
        // The proposed one can be in another group, because it is in another format.
        let other = || self.entries.iter().position(|e| !e.info.text && e.info.default && e.places.iter().any(|p| p.1.is_some()));
        own.map(|(at, e, _)| if e.info.default { at } else { other().unwrap_or(at) })
    }

    /// The audio track in the first language that is wanted and exists, otherwise the proposed one.
    fn wished(&self, languages: &[String]) -> Option<usize> {
        let speaks = |e: &Entry, l: &str| e.info.language.as_deref().is_some_and(|own| same_language(own, l));
        // Nothing inside: the audio is in the video's own segments.
        let own = |l: &str| {
            let all = self.sounds().filter(|s| speaks(s.1, l));
            all.min_by_key(|(_, e, _)| (e.info.described, !e.info.default)).map(|(at, e, uri)| (uri.map(|_| at), e.info.default))
        };
        // The language, or the proposed one in that language, can be in another group in another format.
        let other = |l: &str, any: bool| {
            let apart = |e: &Entry| !e.info.text && e.places.iter().any(|p| p.1.is_some());
            self.sounds().next()?;
            self.entries.iter().position(|e| apart(e) && speaks(e, l) && (any || e.info.default)).map(Some)
        };
        languages.iter().find_map(|l| match own(l) {
            Some((at, true)) => Some(at),
            Some((at, false)) => other(l, false).or(Some(at)),
            None => other(l, true),
        }).unwrap_or_else(|| self.proposed())
    }

    /// Everything that can be chosen and is separate, and what the audio in the video's segments is called.
    pub fn listed(&self) -> Vec<Listed> {
        let codecs = self.variants.get(self.variant).map_or("", |v| &v.codecs);
        let sound = sound_of(codecs);
        let proposed = self.proposed();
        let entry = |(at, e): (usize, &Entry)| {
            let apart = e.places.iter().any(|p| p.1.is_some());
            Listed {
                lane: if apart { at + 1 } else { 0 },
                codec: match &e.info.codecs[..] {
                    own if e.info.text => {
                        // In HLS only the variant says it. The right one is seen when the text arrives.
                        let own = if own.is_empty() { codecs } else { own };
                        if own.contains("stpp") && !own.contains("wvtt") { Codec::Ttml } else { Codec::WebVtt }
                    }
                    "" => sound,
                    own => sound_of(own),
                },
                info: Rendition { default: if e.info.text { e.info.default } else { proposed == Some(at) }, ..e.info.clone() },
                caption: None,
            }
        };
        let apart = self.entries.iter().enumerate().filter(|(_, e)| !e.info.text || e.places.iter().any(|p| p.1.is_some())).map(entry);
        apart.chain(self.in_picture()).collect()
    }

    /// The captions that the list says are in the variant. If the variant says nothing, all apply.
    fn in_picture(&self) -> impl Iterator<Item = Listed> {
        let group = self.variants.get(self.variant).and_then(|v| v.captions.as_ref());
        self.captions.iter().filter(move |c| group.is_none_or(|g| *g == c.group)).map(|c| Listed {
            lane: 0,
            codec: if c.digital { Codec::Cea708 } else { Codec::Cea608 },
            info: Rendition {
                text: true, group: c.group.clone(), uri: None, name: c.name.clone(), language: c.language.clone(), default: false,
                auto: false, forced: false, described: false, hearing_impaired: true, codecs: String::new(), atmos: false,
            },
            caption: Some(c.number),
        })
    }

    fn new_lane(&self, entry: usize) -> Option<Lane> {
        let e = self.entries.get(entry)?;
        let group = self.variants.get(self.variant).and_then(|v| if e.info.text { v.text.as_ref() } else { v.audio.as_ref() });
        let here = e.places.iter().filter(|p| p.1.is_some());
        let uri = here.clone().find(|p| Some(&p.0) == group).or(here.clone().next())?.1.clone();
        let role = if e.info.text { Role::Text } else { Role::Sound };
        Some(Lane::new(role, entry + 1, uri, self.master.clone()))
    }

    /// Audio or text from a list of its own, or nothing. `now` is where the player is.
    /// The change is made when the segment being fetched has finished, so as not to fetch it twice.
    pub fn choose(&mut self, text: bool, lane: Option<usize>, now: Option<i64>) {
        let wanted = &mut self.wanted[usize::from(text)];
        if wanted.as_ref().is_none_or(|w| w.0 != lane) {
            *wanted = Some((lane, now));
        }
    }

    fn switch(&mut self, client: &mut Client, role: Role, number: Option<usize>, now: Option<i64>) -> Result<(), Error> {
        let old = self.of(role);
        if old.map(|at| self.lanes[at].number) == number {
            return Ok(());
        }
        let mut new = None;
        if let Some(number) = number {
            let Some(mut lane) = number.checked_sub(1).and_then(|entry| self.new_lane(entry)) else { return Ok(()) };
            // If it failed, the old one stays.
            let (list, url, loaded) = match self.fetch(client, &lane) {
                Err(error) if !error.is_cancelled() => {
                    client.close();
                    return Ok(());
                }
                result => result?,
            };
            lane.take(list, url, loaded);
            lane.follow(&self.lanes[0]);
            // The video may be at a discontinuity that has not been announced yet. Then they meet there later.
            let main = &self.lanes[0];
            let ahead = main.segment().is_some_and(|s| s.discontinuity) && !main.crossed;
            let sound = role == Role::Sound;
            let known: Vec<f64> = self.parts.iter().filter(|p| p.1).map(|p| p.0).chain(ahead.then_some(main.position)).filter(|_| sound).collect();
            if let Some(now) = now {
                lane.back_to(now as f64 / 90_000.0 - BEFORE, &known);
            }
            let breaks = lane.segment().filter(|s| s.discontinuity);
            lane.crossed = breaks.is_some_and(|s| !(sound && ahead && lane.is_at(&[main.position], s)));
            if sound {
                let half = lane.segment().map_or(0.0, |s| s.duration / 2.0);
                let part = self.parts.partition_point(|p| p.0 <= lane.position + half);
                lane.part = Some(part).filter(|p| *p < self.parts.len());
            }
            new = Some(lane);
        }
        if let Some(old) = old {
            self.lanes.remove(old);
        }
        self.lanes.extend(new);
        self.lanes.sort_by_key(|l| l.role as u8);
        self.at = 0;
        Ok(())
    }

    fn load_all(&mut self, client: &mut Client) -> Result<(), Error> {
        self.load(client, 0)?;
        // The addresses may be new.
        let uris: Vec<_> = self.lanes.iter().map(|l| self.new_lane(l.number.wrapping_sub(1)).and_then(|l| l.uri)).collect();
        self.lanes.iter_mut().zip(uris).skip(1).for_each(|(l, uri)| l.uri = uri.or(l.uri.take()));
        if self.of(Role::Sound).is_some() {
            return self.load(client, 1);
        }
        let languages = client.options.languages.clone();
        let Some(lane) = self.wished(&languages).and_then(|entry| self.new_lane(entry)) else { return Ok(()) };
        self.lanes.insert(1, lane);
        if let Err(error) = self.load(client, 1) {
            self.lanes.remove(1);
            return Err(error);
        }
        if let [main, sound, ..] = &mut self.lanes[..] {
            sound.follow(main);
        }
        Ok(())
    }

    /// Fetches one of the lists of segments.
    fn load(&mut self, client: &mut Client, at: usize) -> Result<(), Error> {
        let lane = self.lanes[at].clone();
        let (list, url, started) = self.fetch(client, &lane)?;
        if at == 0 && self.quality.before.take().is_some() {
            self.quality.undone = 0;
            // The numbers do not have to be the same in all variants.
            let lane = &mut self.lanes[0];
            let old = lane.clone();
            lane.take(list, url, started);
            let (crossed, tries) = (lane.crossed, lane.tries);
            lane.replace(&old);
            (lane.crossed, lane.tries, lane.changed) = (crossed, tries, true);
            // If the server no longer has the one that was given up, it is not the same that comes again.
            self.quality.partly &= lane.position < old.position + old.target() / 2.0;
            if lane.url != old.url {
                lane.map = None; // The header can have the same name in all variants.
            }
            return Ok(());
        }
        self.lanes[at].take(list, url, started);
        Ok(())
    }

    /// The list, where it was and when it was fetched.
    fn fetch(&mut self, client: &mut Client, lane: &Lane) -> Result<(Media, Url, Instant), Error> {
        let uri = if lane.role == Role::Picture { self.variants.get(self.variant).map(|v| &v.uri) } else { lane.uri.as_ref() };
        if let (Some(dash), Some(uri)) = (&mut self.dash, uri) {
            return dash.list(client, uri, lane.target());
        }
        let started = Instant::now();
        let url = match uri {
            Some(uri) => self.master.join(uri)?,
            None => lane.url.clone(),
        };
        let (text, url) = client.small(&url, playlist::MAX, "the playlist")?;
        client.vault.note(playlist::protections(&text));
        let Playlist::Media(list) = playlist::parse(&text).map_err(|e| e.at(&url))? else {
            return Err(Error::from(Kind::Malformed("a playlist of playlists inside another")).at(&url));
        };
        Ok((list, url, started))
    }

    /// The video from a certain segment, and the audio from the same time.
    fn start_from(&mut self, number: u64) {
        self.say.clear();
        self.parts.clear();
        self.lanes.iter_mut().for_each(|l| l.part = None);
        let Some((main, others)) = self.lanes.split_first_mut() else { return };
        main.go(number, main.begins + main.start_of(number));
        others.iter_mut().for_each(|l| l.follow(main));
        // Here everything starts over, so a discontinuity right now has already been announced. If it is
        // between the video and the audio, the one that is behind gets to catch up first.
        let seen = |l: &&Lane| l.role != Role::Text;
        let together = self.lanes.iter().filter(seen).all(|l| l.breaks() == self.lanes[0].breaks());
        self.lanes.iter_mut().for_each(|l| l.crossed = together);
        self.lanes.iter_mut().for_each(|l| {
            l.calm();
            (l.hole, l.gone) = (None, 0);
        });
        self.fresh = true;
        self.quality.partly = false;
        self.say_place();
    }

    fn say_place(&mut self) {
        if self.dash.is_none() {
            self.say.retain(|c| !matches!(c, Chunk::At(_)));
            self.say.push(Chunk::At((self.first() * 90_000.0).round() as i64));
        } else if !self.begun {
            // Before anything is fetched it should be possible to start somewhere else, as `Chunk::At` allows.
            self.say.push(Chunk::Nothing);
        }
    }

    /// How many segments have not been on the server.
    pub fn missing(&self) -> u64 {
        self.missing
    }

    /// Where the next segment of video and audio begins, in seconds.
    pub fn first(&self) -> f64 {
        self.lanes.iter().filter(|l| l.role != Role::Text).map(|l| l.position).fold(f64::MAX, f64::min)
    }

    /// How many bits per second the network has managed lately.
    pub fn speed(&self) -> Option<u64> {
        self.quality.speed.map(|s| s as u64)
    }

    pub fn is_dash(&self) -> bool {
        self.dash.is_some()
    }

    pub fn can_seek(&self) -> bool {
        self.lanes[0].list.ended || self.window().is_some()
    }

    /// The duration in 90 kHz, for a film.
    pub fn duration(&self) -> Option<i64> {
        let main = &self.lanes[0];
        main.list.ended.then(|| ((main.begins + main.length()) * 90_000.0) as i64)
    }

    /// From and to which time it is possible to seek in a live stream, in 90 kHz.
    pub fn window(&self) -> Option<(i64, i64)> {
        let main = &self.lanes[0];
        // The first segment may disappear while we are asking for it.
        let (from, to) = (main.target(), main.length() - FROM_END * main.target());
        let ticks = |time: f64| ((main.begins + time) * 90_000.0) as i64;
        (!main.list.ended && to - from >= WINDOW).then(|| (ticks(from), ticks(to)))
    }

    /// What the latest data read belongs to.
    pub fn place(&self) -> Place {
        let lane = &self.lanes[self.at];
        let length = lane.segment().map_or(0.0, |s| s.duration);
        let behind = lane.part.map_or(0, |part| self.parts.len() - part);
        Place { role: lane.role, lane: lane.number, number: lane.next, start: lane.position, length, behind, head: self.heading, headed: lane.map.is_some() }
    }

    /// Has the reader got the beginning of a segment that was given up, and no answer yet to what comes instead?
    pub fn is_torn(&self) -> bool {
        self.quality.partly && self.quality.renew
    }

    /// The length of the segments, roughly.
    pub fn target(&self) -> f64 {
        self.lanes[0].target()
    }

    /// How many seconds the next segment remains in the server's list. Zero when that cannot be known.
    pub fn spare(&self) -> f64 {
        let seen = self.lanes.iter().filter(|l| l.role != Role::Text);
        let spare = |l: &Lane| l.segment().map_or(0.0, |_| l.position - l.begins - l.loaded.elapsed().as_secs_f64());
        seen.map(spare).fold(f64::MAX, f64::min).max(0.0)
    }

    /// How long ago the list was fetched.
    pub fn age(&self) -> f64 {
        self.lanes[0].loaded.elapsed().as_secs_f64()
    }

    /// Goes to the segment where `time` is, in 90 kHz.
    pub fn seek(&mut self, client: &mut Client, time: i64) {
        if self.open.take().is_some() {
            client.close(); // We do not want the rest of the old segment.
        }
        let mut time = time;
        if let Some((from, to)) = self.window() {
            // After a long pause the list is old. If a new one cannot be fetched,
            // the segments have to show whether they still exist.
            for at in 0..self.lanes.len() {
                if self.lanes[at].loaded.elapsed().as_secs_f64() > self.lanes[at].target() {
                    let _ = self.load(client, at);
                }
            }
            let (from, to) = self.window().unwrap_or((from, to));
            time = time.clamp(from, to);
        }
        let main = &self.lanes[0];
        let number = main.number_at(time as f64 / 90_000.0 - main.begins);
        self.start_from(number);
    }

    pub fn read(&mut self, client: &mut Client, out: &mut [u8]) -> Result<Chunk, Error> {
        loop {
            let ready = !self.say.is_empty() || self.open.is_some();
            let number = self.lanes[self.at].number;
            if ready && self.told != number {
                self.told = number;
                return Ok(Chunk::Lane(number));
            }
            if !self.say.is_empty() {
                return Ok(self.say.remove(0));
            }
            if self.open.is_none() {
                match self.advance(client)? {
                    Next::End => return Ok(Chunk::End),
                    Next::Wait => return Ok(Chunk::Nothing),
                    Next::Go => continue,
                }
            }
            let init = &mut self.lane().init;
            if !init.is_empty() {
                let count = out.len().min(init.len());
                out[..count].copy_from_slice(&init[..count]);
                init.drain(..count);
                self.heading = true;
                return Ok(Chunk::Data(count));
            }
            match self.data(client, out) {
                Ok(None) => {}
                Ok(Some(0)) => {
                    self.measure(client);
                    self.open = None;
                    self.quality.partly &= self.at != 0;
                    self.lane().step();
                    self.say.push(Chunk::Segment);
                }
                Ok(Some(count)) => {
                    self.heading = false;
                    let lane = self.lane();
                    lane.given += count as u64;
                    (lane.worked, lane.gone) = (true, 0);
                    lane.calm();
                    (self.begun, self.fresh) = (true, false);
                    if std::mem::take(&mut self.failing) || self.backoff.failures() > 0 {
                        client.tell(None);
                        // The text may have given up because the network was gone.
                        self.lanes.iter_mut().filter(|l| l.role == Role::Text).for_each(|l| l.failures = 0);
                    }
                    self.backoff.working(Instant::now());
                    return Ok(Chunk::Data(count));
                }
                Err(error) => self.failed(client, error)?,
            }
        }
    }

    /// The connection is needed for something else. The segment is fetched again, from the same byte.
    pub(super) fn let_go(&mut self, client: &mut Client) {
        if self.open.take().is_some() {
            client.close();
        }
    }

    /// The one furthest behind is in turn, and the audio first when they are equal.
    fn choose_lane(&self) -> Option<usize> {
        // A segment that has been started should be finished.
        if let Some(at) = self.lanes.iter().position(|l| l.given > 0) {
            return Some(at);
        }
        let main = &self.lanes[0];
        let sound = self.of(Role::Sound);
        let seen = || [Some(0), sound].into_iter().flatten();
        if let Some(at) = self.of(Role::Text) {
            let text = &self.lanes[at];
            let far = seen().map(|n| &self.lanes[n]).filter(|l| !l.done()).map(|l| l.position).fold(f64::MAX, f64::min);
            // The text never waits for its list, it is fetched when it is time.
            let ready = text.segment().is_some() || text.next < text.list.first || text.wait() == 0.0 && far < f64::MAX;
            let passed = main.breaks() - u64::from(main.segment().is_some_and(|s| s.discontinuity) && !main.crossed).min(main.breaks());
            if !text.done() && text.failures < LIST_TRIES && text.position <= far && ready && text.breaks() <= passed {
                return Some(at);
            }
        }
        let Some(at) = sound else { return (!main.done()).then_some(0) };
        let sound = &self.lanes[at];
        let may = |this: usize, other: usize| !self.lanes[this].done() && self.may_cross(this, other);
        match (may(0, at), may(at, 0)) {
            (false, false) => None,
            (true, false) => Some(0),
            (false, true) => Some(at),
            (true, true) => {
                let (late, early) = if sound.position <= main.position { (at, 0) } else { (0, at) };
                let (this, other) = (&self.lanes[late], &self.lanes[early]);
                // Better something from the other one than waiting for a list, or for a segment that is missing.
                let empty = this.next >= this.end() && this.wait() > 0.0 || this.rests() && !other.rests();
                let near = other.position < this.position + APART * this.target();
                Some(if empty && near && other.next < other.end() { early } else { late })
            }
        }
    }

    /// A discontinuity applies to video and audio, but they get there separately. The one that
    /// is first waits for the other, unless it seems to lack the discontinuity.
    fn may_cross(&self, at: usize, other: usize) -> bool {
        let this = &self.lanes[at];
        let breaks = |l: &Lane| l.segment().is_some_and(|s| s.discontinuity) && !l.crossed;
        if !breaks(this) || this.part.is_some() {
            return true;
        }
        let other = &self.lanes[other];
        other.done() || breaks(other) && other.part.is_none() || other.position > this.position + APART * this.target()
    }

    /// Opens the next segment.
    fn advance(&mut self, client: &mut Client) -> Result<Next, Error> {
        for role in [Role::Sound, Role::Text] {
            if let Some((number, now)) = self.wanted[usize::from(role == Role::Text)].take() {
                self.switch(client, role, number, now)?;
            }
        }
        let Some(at) = self.choose_lane() else {
            client.close();
            // A list without a single picture that exists is gone, not just broken.
            if let Some(error) = self.lack.take().filter(|_| !self.lanes[0].worked) {
                return Err(error);
            }
            client.tell(None);
            return Ok(Next::End);
        };
        self.at = at;
        let lane = &self.lanes[at];
        if lane.next < lane.list.first {
            // We stood still for so long that the segments disappeared.
            self.start_over();
        }
        let segment = self.lane().segment().cloned().filter(|_| at != 0 || self.quality.before.is_none());
        let Some(segment) = segment else {
            // In the meantime someone may want to seek or change audio.
            let wait = self.lane().wait();
            if wait > 0.0 {
                client.cancel().sleep(NAP.min(Duration::from_secs_f64(wait)))?;
                return Ok(Next::Wait);
            }
            self.reload(client)?;
            return Ok(Next::Go);
        };
        if segment.gap {
            self.skip();
            return Ok(Next::Go);
        }
        if self.lane().rests() {
            if self.lane().wait() > 0.0 {
                client.cancel().sleep(NAP)?;
                return Ok(Next::Wait);
            }
            self.reload(client)?;
            let lane = self.lane();
            if lane.changed && lane.next + 1 < lane.end() {
                lane.again = None; // Now there is something after it, so now it is decided.
            }
            return Ok(Next::Go);
        }
        if std::mem::take(&mut self.lane().prove) {
            self.reload(client)?;
            return Ok(Next::Go);
        }
        if let Err(error) = self.begin(client, segment) {
            self.failed(client, error)?;
        }
        Ok(Next::Go)
    }

    /// From the beginning of the list, or near the end, with the same place in time.
    fn start_over(&mut self) {
        if self.lane().role == Role::Text {
            let main = self.lanes[0].clone();
            return self.lane().follow(&main);
        }
        let position = self.lanes.iter().map(|l| l.position).fold(f64::MIN, f64::max);
        let lane = self.lane();
        lane.calm();
        let number = lane.beginning();
        lane.go(number, position);
        lane.begins = position - lane.start_of(number);
        self.say_skipped();
    }

    /// The segment is skipped.
    fn skip(&mut self) {
        let lane = self.lane();
        let from = lane.position;
        lane.step();
        lane.hole = Some((from, lane.position));
        let (role, ended) = (lane.role, lane.list.ended);
        self.quality.partly &= role != Role::Picture;
        if role == Role::Text {
            return;
        }
        if ended && self.fresh {
            return self.say_place(); // Then it starts here instead.
        }
        // If the other one of video and audio is still there, the time stays as it is, because otherwise
        // they differ afterwards.
        let alone = self.lanes.iter().filter(|l| l.role != Role::Text).count() < 2;
        if !ended || alone || self.is_known(from, self.lanes[self.at].position) {
            self.say_skipped();
        } else {
            self.say.push(Chunk::Segment);
        }
    }

    /// Is the same part also missing in the other one of video and audio?
    fn is_known(&self, from: f64, to: f64) -> bool {
        let others = self.lanes.iter().enumerate().filter(|(at, l)| *at != self.at && l.role != Role::Text);
        others.filter_map(|(_, l)| l.hole).any(|(a, b)| a < (from + to) / 2.0 && b > from)
    }

    /// The segment does not exist in a film, or is denied: after a few attempts things go on without it.
    fn lack(&mut self, client: &mut Client, error: Error) -> Result<(), Error> {
        let lane = &self.lanes[self.at];
        let known = self.is_known(lane.position, lane.position + lane.segment().map_or(0.0, |s| s.duration));
        let absent = matches!(error.kind, Kind::Status { code: 404 | 410, .. });
        let (tries, most) = match self.lanes[self.at].gone {
            0 if absent => (TRIES, GONE),
            _ if absent => (0, GONE),
            _ if denied(&error) => (TRIES_NEXT, REFUSED),
            0 => (TRIES_REFUSED, REFUSED),
            _ => (TRIES_NEXT, REFUSED),
        };
        let lane = self.lane();
        if lane.tries < tries && !known {
            let wait = self.backoff.refused(&error);
            client.tell(Some(error));
            return client.cancel().sleep(wait);
        }
        lane.gone += 1;
        if lane.gone >= most {
            return Err(error);
        }
        if lane.gone == 1 {
            client.note(Note::Missing(error.clone()));
        }
        self.missing += 1;
        self.lack = Some(error);
        self.skip();
        Ok(())
    }

    /// What arrives does not connect to what came before.
    fn say_skipped(&mut self) {
        if self.begun && !self.say.contains(&Chunk::Skipped) {
            self.say.push(Chunk::Skipped);
        }
    }

    fn unlock(&mut self, client: &mut Client, lock: &Lock) -> Result<Secret, Error> {
        let url = self.lane().url.join(&lock.uri)?;
        let key = match self.keys.iter().find(|k| k.0 == url) {
            Some(known) => known.1,
            None => {
                // If the server denies just the key, it is the key that is missing, not the channel.
                let key = client.small(&url, 1 << 10, "the key").map(|k| k.0);
                let key = key.map_err(|e| if matches!(e.kind, Kind::Status { code: 400..=410, .. }) { e.because(Some(Cause::Key)) } else { e })?;
                let key = key.try_into().map_err(|_| Error::from(Kind::Malformed("the key")).because(Some(Cause::Key)).at(&url))?;
                self.keys.truncate(MOST_KEYS - 1);
                self.keys.insert(0, (url, key));
                key
            }
        };
        let iv = lock.iv.unwrap_or(u128::from(self.lane().next).to_be_bytes());
        Ok(Secret { key, iv })
    }

    /// The header that the segments need, all of it at once.
    fn fetch_map(&mut self, client: &mut Client, map: &Map) -> Result<Vec<u8>, Error> {
        let cbc = map.lock.as_ref().filter(|l| !l.samples).map(|lock| self.unlock(client, lock)).transpose()?;
        let url = map.base.as_deref().unwrap_or(&self.lane().url).join(&map.uri)?;
        let (head, _) = ask(client, &url, map.range)?;
        let mut data = client.rest(&head, Vec::new(), MOST_MAP, "the file header").map_err(|e| e.at(&url))?;
        if let Some(mut cbc) = cbc.map(|s| Cbc::new(&s.key, s.iv)) {
            if !data.len().is_multiple_of(16) {
                return Err(Error::from(Kind::Closed).at(&url));
            }
            cbc.decrypt(&mut data);
            data.truncate(data.len() - padding(&data).unwrap_or(0));
        }
        Ok(data)
    }

    fn begin(&mut self, client: &mut Client, segment: Segment) -> Result<(), Error> {
        if self.lane().map != segment.map {
            let init = segment.map.as_ref().map(|map| self.fetch_map(client, map)).transpose()?;
            // In fMP4 the height is already in the header.
            if let Some(init) = init.as_ref().filter(|_| self.must_look(client)) && self.is_turned_down(client, height::of(init, None)) {
                return Ok(());
            }
            // The key is fetched before the segment begins, so that it does not have to be interrupted.
            if let Some(init) = init.as_ref().filter(|_| segment.lock.is_none()) {
                let (found, needs) = crate::demux::mp4::crypt::of_head(init);
                client.vault.note(found);
                if client.vault.want(&needs) {
                    super::license::fetch(client)?;
                }
            }
            let lane = self.lane();
            (lane.init, lane.map) = (init.unwrap_or_default(), segment.map.clone());
        }
        let secret = segment.lock.as_ref().map(|lock| self.unlock(client, lock)).transpose()?;
        let samples = segment.lock.as_ref().is_some_and(|l| l.samples);
        let cbc = secret.filter(|_| !samples).map(|s| Cbc::new(&s.key, s.iv));
        let url = segment.base.as_deref().unwrap_or(&self.lane().url).join(&segment.uri)?;
        let started = Instant::now();
        let size = ask(client, &url, segment.range)?.0.length;
        self.pass_missed(client);
        let look = self.must_look(client).then_some(height::LOOK);
        let lane = &self.lanes[self.at];
        let (first, text) = (self.begun && lane.given == 0, lane.role == Role::Text);
        let renew = self.at == 0 && first && std::mem::take(&mut self.quality.renew);
        // The one that is behind the video has its discontinuities by itself.
        let behind = self.lanes[self.at].part.is_some();
        if self.lanes[self.at].role == Role::Sound && self.lanes[self.at].given == 0 && self.lanes[self.at].catch_up(&self.parts) {
            self.say.push(Chunk::Behind(self.place().behind));
        }
        let lane = &self.lanes[self.at];
        if first && !text && !behind && (segment.discontinuity && !lane.crossed || renew) {
            self.say.push(if renew && self.quality.partly { Chunk::Again } else { Chunk::New });
            self.parts.push((lane.position, segment.discontinuity));
            // The other one is at the same discontinuity, or has already passed it.
            for lane in self.lanes.iter_mut().filter(|l| l.role != Role::Text && l.part.is_none()) {
                lane.crossed = lane.segment().is_some_and(|s| s.discontinuity);
            }
        }
        let lane = &mut self.lanes[self.at];
        if segment.shift.is_some() && lane.shift != segment.shift {
            lane.shift = segment.shift;
            self.say.extend(segment.shift.map(Chunk::Shift));
        }
        let secret = secret.filter(|_| samples);
        if lane.secret != secret {
            lane.secret = secret;
            self.say.push(Chunk::Key(secret));
        }
        self.quiet = Quiet::new(&client.options);
        self.open = Some(Open {
            segment,
            cbc,
            locked: Vec::new(),
            plain: Vec::new(),
            at: 0,
            ended: false,
            checked: false,
            skip: self.lanes[self.at].given,
            bytes: 0,
            size,
            flow: haste::Flow::default(),
            busy: started.elapsed(),
            begun: started,
            last: Instant::now(),
            paused: false,
            look,
            secret,
        });
        Ok(())
    }

    /// The next bytes from the segment. Zero when it has ended.
    /// Nothing when the variant turned out to be too high, and another one is to be fetched.
    fn data(&mut self, client: &mut Client, out: &mut [u8]) -> Result<Option<usize>, Error> {
        loop {
            let Some(open) = &mut self.open else { return Ok(Some(0)) };
            let ready = open.plain.len() - open.at;
            if ready > 0 && open.checked {
                let skip = open.skip.min(ready as u64) as usize;
                open.at += skip;
                open.skip -= skip as u64;
                let count = out.len().min(ready - skip);
                if count > 0 {
                    out[..count].copy_from_slice(&open.plain[open.at..open.at + count]);
                    open.at += count;
                    return Ok(Some(count));
                }
                continue;
            }
            // A few bytes are enough to see what it is.
            if !open.checked && (ready >= open.look.unwrap_or(8) || open.ended && (ready > 0 || open.look.is_some())) {
                if ready > 0 {
                    check(&open.plain, open.cbc.is_some(), open.segment.map.is_some(), self.lanes[self.at].role == Role::Text)?;
                }
                if open.look.is_some() {
                    let found = height::of(&open.plain, open.secret);
                    if found.is_none() && !open.ended && ready < height::MOST_LOOK {
                        open.look = Some(2 * ready);
                        continue;
                    }
                    open.look = None;
                    open.checked = true;
                    if self.is_turned_down(client, found) {
                        return Ok(None);
                    }
                    continue;
                }
                open.checked = true;
                continue;
            }
            if open.ended && open.look.is_none() {
                return Ok(Some(0));
            }
            if open.checked {
                open.plain.clear();
                open.at = 0;
            }
            let into = if open.cbc.is_some() { &mut open.locked } else { &mut open.plain };
            let old = into.len();
            into.resize(old + PART, 0);
            let started = Instant::now();
            open.paused |= started - open.last > Duration::from_millis(100);
            let result = self.quiet.read(client, &mut into[old..]);
            open.last = Instant::now();
            open.busy += open.last - started;
            into.truncate(old + *result.as_ref().unwrap_or(&0));
            let count = result?;
            open.bytes += count as u64;
            open.ended = count == 0;
            open.flow.came(open.busy.as_secs_f64(), open.bytes);
            if self.give_up(client) {
                return Ok(None);
            }
            let Some(open) = &mut self.open else { return Ok(None) };
            if let Some(cbc) = &mut open.cbc {
                if open.ended && !open.locked.len().is_multiple_of(16) {
                    return Err(Kind::Closed.into());
                }
                // The last block waits, because that is where the padding is.
                let whole = open.locked.len() / 16 * 16;
                let whole = if open.ended { whole } else { whole.min(open.locked.len().saturating_sub(1) / 16 * 16) };
                cbc.decrypt(&mut open.locked[..whole]);
                open.plain.extend(open.locked.drain(..whole));
                if open.ended {
                    let fill = padding(&open.plain[open.at..]).unwrap_or(0);
                    open.plain.truncate(open.plain.len() - fill);
                }
            }
        }
    }

    /// If the fetch was slower than the playback, twice in a row, we take
    /// a lighter variant, and at once if the player would otherwise soon have nothing. If the network
    /// has been more than enough for a long time, we try a heavier one.
    fn measure(&mut self, client: &Client) {
        // The audio by itself is so small that it says nothing.
        if self.at != 0 || self.open.is_none() {
            return;
        }
        if let Some(height) = self.quality.heavy.take() && self.relieve(client, height) {
            return;
        }
        let Some(open) = &self.open else { return };
        let (busy, length, bytes) = (open.busy.as_secs_f64(), open.segment.duration, open.bytes as f64);
        // If the reader paused, data arrived anyway. Then count the whole time, which is too low rather than
        // too high.
        let took = if open.paused { (open.last - open.begun).as_secs_f64() } else { busy };
        let short = haste::runs_out(self.supply.left(Instant::now()), length, busy);
        // Otherwise it may be that the server does not have more than this. One that says how big the segment
        // is has all of it. In a live stream the list is as old as the segment was slow, so it says nothing.
        let more = open.size.is_some() || self.lanes[0].next + 1 < self.lanes[0].end();
        let quality = &mut self.quality;
        quality.tight = if more && busy > haste::TIGHT * length { quality.tight + 1 } else { 0 };
        // A server that sends the segment while it is being made is close to 1.
        if length <= 0.0 || busy < 1.5 * length {
            quality.slow = 0;
            quality.rates.push(bytes * 8.0 / took.max(0.001));
            if quality.rates.len() > QUICK {
                quality.rates.remove(0);
            }
            // A small segment does not have time to get up to speed, so the best of the latest ones says the most.
            quality.speed = Some(quality.rates.iter().copied().fold(0.0, f64::max));
            if !short || quality.tight < 2 || length <= 0.0 {
                return self.climb(client);
            }
        }
        quality.rates.clear();
        quality.speed = Some(bytes * 8.0 / busy);
        quality.slow += 1;
        if quality.slow < 2 && !(short && more) {
            return;
        }
        if let Some(at) = self.lighter(bytes * 8.0 / busy) {
            self.quality.falls[self.variant] += 1;
            self.change(client, at);
        }
    }

    /// The best of the lighter variants that `rate` bits per second is enough for, or the lightest.
    fn lighter(&self, rate: f64) -> Option<usize> {
        let now = self.variants.get(self.variant).map_or(0, |v| v.bandwidth);
        let lighter = |(at, v): &(usize, &Variant)| v.bandwidth > 0 && v.bandwidth < now && playable(&v.codecs) && self.heard(*at);
        let all = || self.variants.iter().enumerate().filter(lighter);
        let best = all().filter(|(_, v)| (v.bandwidth as f64) < 0.8 * rate).max_by_key(|(_, v)| rank(v));
        best.or(all().min_by_key(|(_, v)| v.bandwidth)).map(|(at, _)| at)
    }

    /// Is the segment on its way too slow for what the player has left? Then the same one is fetched in a
    /// lighter variant instead. True when it was given up.
    fn give_up(&mut self, client: &mut Client) -> bool {
        let lane = &self.lanes[self.at];
        let given = lane.given > 0 || self.quality.partly;
        let Some(open) = self.open.as_ref().filter(|open| self.at == 0 && open.checked && !open.ended && !open.paused && open.skip == 0) else { return false };
        if client.options.only_sound || given && (!self.may_redo || client.vault.is_sealed()) {
            return false;
        }
        let (Some(rate), Some(left)) = (open.flow.rate(), self.supply.left(Instant::now())) else { return false };
        let Some(to) = self.lighter(rate * 8.0) else { return false };
        // If it does not say how big the segment is, and it is the last one, it may still be being made.
        if open.size.is_none() && lane.next + 1 >= lane.end() {
            return false;
        }
        let length = open.segment.duration;
        let heavy = self.variants.get(self.variant).map_or(0, |v| v.bandwidth) as f64 * length / 8.0;
        // What the list says is the most it can be, so then the lighter one is probably as much smaller.
        let size = open.size.map_or(heavy, |size| size as f64);
        let lighter = self.variants[to].bandwidth as f64 * length / 8.0 * if heavy > 0.0 { (size / heavy).min(1.0) } else { 1.0 };
        let coming = haste::Coming { left, rate, length, size, bytes: open.bytes as f64, lighter };
        if !coming.is_hopeless() {
            return false;
        }
        client.close();
        self.open = None;
        self.quality.speed = Some(rate * 8.0);
        self.quality.falls[self.variant] += 1;
        self.change(client, to);
        self.quality.partly = given;
        self.quality.undone = std::mem::take(&mut self.lanes[0].given);
        true
    }

    pub fn lighten(&mut self, height: usize) {
        self.quality.heavy = Some(height);
    }

    /// To something that the computer has time to decode. False when nothing is lighter. The number of
    /// pixels costs the most, so a smaller picture is the first choice.
    fn relieve(&mut self, client: &Client, height: usize) -> bool {
        let Some(now) = self.variants.get(self.variant) else { return false };
        // What is shown may have been fetched before the latest change.
        let same = height.abs_diff(now.height as usize) <= 16;
        if !same && self.quality.changed.elapsed() < CALM.mul_f32(client.options.waits) {
            return false;
        }
        let all = || {
            let lighter = |(at, v): &(usize, &Variant)| {
                v.bandwidth > 0 && v.bandwidth < now.bandwidth && worth(v) >= worth(now) && self.heard(*at)
            };
            self.variants.iter().enumerate().filter(lighter)
        };
        let smaller = all().filter(|(_, v)| v.height > 0 && v.height < now.height).max_by_key(|(_, v)| rank(v));
        let Some((at, _)) = smaller.or(all().max_by_key(|(_, v)| rank(v))) else { return false };
        // It may be tried once more, then never again.
        self.quality.falls[self.variant] += FALLS - 1;
        self.change(client, at);
        true
    }

    /// The audio is fetched from the same list as before. It has to be somewhere.
    fn heard(&self, variant: usize) -> bool {
        let v = &self.variants[variant];
        let apart = |e: &Entry| !e.info.text && e.places.iter().any(|p| Some(&p.0) == v.audio.as_ref() && p.1.is_some());
        let inside = |e: &Entry| !e.info.text && e.places.iter().any(|p| Some(&p.0) == v.audio.as_ref() && p.1.is_none());
        self.of(Role::Sound).is_some() || !self.entries.iter().any(apart) || self.entries.iter().any(inside)
    }

    /// One step up in quality, if the network has been enough with a good margin.
    fn climb(&mut self, client: &Client) {
        let Some(now) = self.variants.get(self.variant).filter(|_| !client.options.only_sound) else { return };
        let better = |(at, v): &(usize, &Variant)| {
            rank(v) > rank(now) && !is_over(&client.options, v) && worth(v) >= worth(now) && self.heard(*at)
        };
        let Some((at, next)) = self.variants.iter().enumerate().filter(better).min_by_key(|(_, v)| rank(v)) else { return };
        let quality = &self.quality;
        let falls = quality.falls[at];
        let calm = CALM.mul_f32(client.options.waits) * (1 << falls.min(FALLS));
        let enough = quality.rates.len() == QUICK && quality.rates.iter().all(|r| *r > MARGIN * next.bandwidth as f64);
        if enough && falls < FALLS && quality.changed.elapsed() >= calm {
            self.change(client, at);
        }
    }

    /// The next segment of the video is fetched from another variant.
    fn change(&mut self, client: &Client, to: usize) {
        let (old, new) = (&self.variants[self.variant], &self.variants[to]);
        client.note(Note::Quality { rate: new.bandwidth, height: new.height, better: rank(new) > rank(old) });
        self.quality.before = Some(self.variant);
        self.variant = to;
        (self.quality.slow, self.quality.tight, self.quality.renew, self.quality.changed) = (0, 0, true, Instant::now());
        self.quality.rates.clear();
        // The list is fetched again. We do not want the rest of the old one.
        self.lanes[0].hurry = true;
    }

    /// Fetches the list, which may have something new now.
    fn reload(&mut self, client: &mut Client) -> Result<(), Error> {
        let before = self.quality.before.filter(|_| self.at == 0);
        match self.load(client, self.at) {
            Ok(()) => {
                let lane = self.lane();
                (lane.failures, lane.hurry, lane.proven) = (0, false, true);
                self.stale += usize::from(!self.begun && !self.lanes[self.at].changed);
                if self.stale >= STALE && let Some(error) = self.refused.take() {
                    return Err(error); // The segments that exist could not be fetched, and no more are coming.
                }
                self.after_load();
                Ok(())
            }
            Err(error) if self.lane().role == Role::Text && !error.is_cancelled() => {
                client.close();
                let lane = self.lane();
                (lane.failures, lane.loaded) = (lane.failures + 1, Instant::now());
                Ok(())
            }
            Err(error) if before.is_some() && !error.is_cancelled() => {
                // The new variant does not exist: go back, and never try it again.
                client.close();
                self.quality.falls[self.variant] = FALLS;
                self.variant = before.unwrap_or(0);
                (self.quality.before, self.quality.renew, self.lanes[0].hurry) = (None, false, true);
                self.lanes[0].given = std::mem::take(&mut self.quality.undone);
                Ok(())
            }
            Err(error) => self.list_failed(client, error),
        }
    }

    fn after_load(&mut self) {
        // Higher numbers than we have seen are new. Lower is a server that has
        // started over, or one that is just slightly behind.
        let lane = self.lane();
        if lane.end() >= lane.next {
            lane.behind = 0;
            return;
        }
        lane.behind += 1;
        if lane.next - lane.end() > 3 || lane.behind > 3 {
            lane.behind = 0;
            self.start_over();
        }
    }

    fn list_failed(&mut self, client: &mut Client, error: Error) -> Result<(), Error> {
        if client.gives_up(&error) || !self.begun && self.backoff.failures() + 1 >= GIVE_UP {
            return Err(error);
        }
        client.close();
        self.lane().failures += 1;
        let wait = self.backoff.refused(&error);
        if !self.begun && self.backoff.is_enough(&error, GIVE_UP) {
            return Err(error);
        }
        client.tell(Some(error));
        client.cancel().sleep(wait)?;
        if self.lane().failures.is_multiple_of(LIST_TRIES) {
            // The addresses inside may have expired. Start over from the one we were given.
            let again = client.small(&self.origin.clone(), playlist::MAX, "the playlist");
            match again.and_then(|(text, url)| self.enter(client, url, &text)) {
                Err(e) if e.is_cancelled() => return Err(e),
                Err(_) => {}
                Ok(()) => {
                    for at in 0..self.lanes.len() {
                        self.at = at;
                        self.lane().changed = true;
                        self.after_load();
                    }
                }
            }
            self.at = self.at.min(self.lanes.len() - 1);
        }
        Ok(())
    }

    /// A segment could not be fetched. It is tried again from the same byte.
    fn failed(&mut self, client: &mut Client, error: Error) -> Result<(), Error> {
        client.close();
        self.open = None;
        self.lane().tries += 1;
        if self.lane().role == Role::Text && !error.is_cancelled() {
            // Video and audio must not wait for a text that cannot be fetched.
            if self.lane().tries >= TRIES || error.is_final() {
                self.lane().failures += 1;
                self.lane().step();
            }
            return Ok(());
        }
        // A busy account and a key that is denied apply to all segments.
        let gone = matches!(error.kind, Kind::Status { .. }) && !matches!(error.cause(), Cause::Key | Cause::Full);
        if gone && self.lane().list.ended && !client.gives_up(&error) {
            return self.lack(client, error);
        }
        let hopeless = matches!(error.kind, Kind::Cancelled | Kind::Unsupported(_) | Kind::Locked(_) | Kind::Address(_) | Kind::Tls(_));
        let may_give_up = self.lane().list.ended || !self.begun;
        if hopeless || client.gives_up(&error) || may_give_up && self.backoff.failures() + 1 >= GIVE_UP {
            return Err(error);
        }
        self.refused = Some(error.clone()).filter(|_| !self.begun);
        if !self.lane().list.ended {
            self.lack_live(client, error);
            return Ok(());
        }
        let wait = self.backoff.refused(&error);
        client.tell(Some(error));
        client.cancel().sleep(wait)
    }

    /// A segment in a live stream could not be fetched. If there are segments after it, it may be gone, and
    /// then they are tried when it has had its time or when the player soon has no more. Only when one of
    /// them arrives are those before it skipped. If there are none, it costs nothing to wait: the segment
    /// may just be late, and if the server says no to everything it is the server that is at fault.
    fn lack_live(&mut self, client: &mut Client, error: Error) {
        let now = Instant::now();
        let left = if self.fresh { Some(0.0) } else { self.supply.left(now) };
        let answered = matches!(error.kind, Kind::Status { .. });
        let absent = matches!(error.kind, Kind::Status { code: 404 | 410, .. });
        let gone = matches!(error.kind, Kind::Status { code: 410, .. });
        let lane = &self.lanes[self.at];
        let known = self.is_known(lane.position, lane.position + lane.segment().map_or(0.0, |s| s.duration));
        let scale = f64::from(client.options.waits);
        let lane = self.lane();
        let took = now.duration_since(*lane.troubled.get_or_insert(now)).as_secs_f64();
        let most = scale * if absent { (LATE * lane.target()).min(LATEST) } else { REFUSED_FOR };
        let proven = std::mem::take(&mut lane.proven);
        // If the connection dies it says nothing about the segment, unless the list can be fetched.
        let sure = match lane.tries {
            _ if absent => true,
            tries if answered => tries >= 2 || lane.missed.is_some(),
            tries => tries >= TRIES && proven,
        };
        let over = known || gone || lane.missed.is_some() || took >= most || left.is_some_and(|left| left < NEED);
        client.tell(Some(error.clone()));
        if sure && over && lane.next + 1 < lane.end() {
            let first = *lane.missed.get_or_insert(lane.next);
            let started = lane.given > 0;
            lane.step();
            if started || lane.next - first >= FORWARD {
                self.pass_missed(client);
                self.lane().troubled = Some(now);
            }
            self.failing = true;
            return;
        }
        self.failing = true;
        let mut wait = self.backoff.refused(&error);
        if absent {
            wait = wait.max(SOON.mul_f64(scale));
        }
        let told = matches!(error.kind, Kind::Status { retry_after: Some(_), .. }) || error.cause() == Cause::Login;
        match left {
            Some(left) if left > NEED && !told => wait = wait.min(Duration::from_secs_f64(left - NEED)),
            // Now the picture is standing still, or is about to. Then it should be noticed quickly that the
            // segment exists again.
            Some(_) if !told && !denied(&error) && error.cause() != Cause::Full && took < EAGER * scale => wait = wait.min(SOON.mul_f64(scale)),
            _ => {}
        }
        let lane = self.lane();
        if let Some(first) = lane.missed.take() {
            // Nothing of what comes after it existed either.
            let first = first.max(lane.list.first);
            lane.go(first, lane.begins + lane.start_of(first));
        }
        (lane.again, lane.prove) = (Some(now + wait), !absent);
    }

    /// The segments before the one in turn were gone, because this one exists.
    fn pass_missed(&mut self, client: &Client) {
        let lane = self.lane();
        let Some(first) = lane.missed.take() else { return };
        lane.hole = Some((lane.begins + lane.start_of(first), lane.position));
        if let Some(error) = client.trouble().lock().ok().and_then(|t| t.clone()) {
            client.note(Note::Missing(error));
        }
        if self.fresh { self.say_place() } else { self.say_skipped() }
    }
}

/// More than the user wants.
fn is_over(options: &super::http::Options, v: &Variant) -> bool {
    options.max_bitrate.is_some_and(|most| v.bandwidth > most) || options.max_height.is_some_and(|most| v.height > most)
}

/// Asks for a file, or exactly a part of it.
pub(super) fn ask(client: &mut Client, url: &Url, range: Option<(u64, u64)>) -> Result<(Head, Url), Error> {
    let (head, found) = client.get(url, range.map(|(from, to)| (from, Some(to)))).map_err(Error::in_piece)?;
    if let Some((from, to)) = range {
        let right = head.status == 206 && head.range.is_some_and(|r| r.0 == from) && head.length.is_none_or(|l| l == to - from);
        if !right {
            client.close();
            return Err(Error::from(Kind::Unsupported("the server does not give parts of files")).at(url));
        }
    }
    Ok((head, found))
}

/// Is this TS or MP4? Anything else should be reported, instead of becoming silence.
fn check(data: &[u8], locked: bool, headed: bool, text: bool) -> Result<(), Error> {
    let kind = match data {
        [0x47, ..] => return Ok(()),
        [_, _, _, _, b'f', b't', b'y', b'p', ..] | [_, _, _, _, b'm', b'o', b'o', b'v', ..] => return Ok(()),
        _ if mp4::looks_like(data) && headed => return Ok(()),
        _ if mp4::looks_like(data) => Kind::Malformed("fMP4 without a file header"),
        _ if bare::looks_like(data) || data.starts_with(b"WEBVTT") || data.starts_with(b"\xef\xbb\xbfWEBVTT") => return Ok(()),
        _ if text && (ttml::looks_like(data) || ttml::is_unsure(data)) => return Ok(()),
        _ if locked => return Err(Error::from(Kind::Malformed("the key does not fit")).because(Some(Cause::Key))),
        [b'<' | b'{', ..] => Kind::NotMedia,
        // Garbage at the beginning can be skipped by the demuxer.
        _ => return Ok(()),
    };
    Err(kind.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Six seconds each, from `first`, fetched `at`.
    fn lane(first: u64, count: u64, at: Instant) -> Lane {
        let parts: String = (0..count).map(|n| format!("#EXTINF:6,\n{}.ts\n", first + n)).collect();
        let text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:{first}\n{parts}");
        let url = Url::parse("http://a/l").unwrap();
        let Ok(Playlist::Media(list)) = playlist::parse(text.as_bytes()) else { panic!("{text}") };
        let mut lane = Lane::new(Role::Picture, 0, None, url.clone());
        lane.take(list, url, at);
        lane
    }

    #[test]
    fn byte_med_en_gammal_lista_hoppar_inte_over_nagot() {
        let start = Instant::now();
        let later = |seconds| start + Duration::from_secs(seconds);
        // The old one had 4 to 8 and 7 is in turn. The new one came later: first segment, seconds, and where it continues.
        for (first, seconds, next, position) in [(4, 1, 7, 100.0), (5, 7, 7, 100.0), (7, 18, 7, 100.0), (8, 20, 8, 106.0), (10, 36, 10, 118.0)] {
            let mut old = lane(4, 5, start);
            old.go(7, 100.0);
            let mut new = lane(first, 5 + u64::from(first == 4), later(seconds));
            new.replace(&old);
            assert_eq!((new.next, new.position), (next, position), "{first} efter {seconds} s");
            assert_eq!(new.begins + new.start_of(next), position);
        }
    }
}
