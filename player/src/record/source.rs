//! Recording with a connection of its own, or from a file.
use super::timeline::{SECOND, WRAP};
use super::{Done, Fail, Goal, Options, Recording, Tap};
use super::mux::{first_apart, sounds};
use crate::demux::{Codec, Demuxer, Lock, Packet, Track, auto::{Auto, PAIR, lane_of}, keys::Keys, scrambled, ts::TsDemuxer};
use crate::net::{Cause, Chunk, http::Trouble};
use crate::player::{Source, listed};
use std::collections::VecDeque;
use std::io::{Read, Seek, SeekFrom};
use std::time::{Duration, Instant};

/// This much is read at each end of a file to see how long it is.
const LOOK: u64 = 4 << 20;
/// And this much is kept while it is not clear whether seeking works.
const HELD: usize = 64 << 20;

/// We wait this long for a file to grow, if it has not done so before.
const FIRST: Duration = Duration::from_secs(4);
/// And when it has. Many write pieces of six to ten seconds at a time.
const PATIENCE: Duration = Duration::from_secs(15);
/// The server is asked this often, and this many times if the file has never grown.
const ASK: Duration = Duration::from_secs(2);
const REFUSALS: usize = 2;
const NAP: Duration = Duration::from_millis(200);

/// Waits for a program that is still being written.
#[derive(Default)]
struct Growing {
    grew: bool,
    /// Everything there is has been read, since then.
    rests: Option<Instant>,
    asked: Option<Instant>,
    refused: usize,
}

impl Growing {
    /// Everything is read. True when more may come, and then we have waited a while.
    fn waits(&mut self, input: &mut Source) -> bool {
        let rested = self.rests.get_or_insert_with(Instant::now).elapsed();
        if !self.grew && !input.is_fresh() || rested > if self.grew { PATIENCE } else { FIRST } {
            return false;
        }
        match input {
            Source::Net(feed) => {
                if feed.length().is_none() {
                    return false;
                }
                if self.asked.is_none_or(|asked| asked.elapsed() >= ASK) {
                    if feed.more() {
                        return true;
                    }
                    (self.asked, self.refused) = (Some(Instant::now()), self.refused + 1);
                    if !self.grew && self.refused >= REFUSALS {
                        return false;
                    }
                }
                feed.cancel().sleep(NAP).is_ok()
            }
            Source::File(_) => {
                std::thread::sleep(NAP);
                true
            }
            _ => false,
        }
    }

    /// Data came. If it had just ended the file has grown.
    fn came(&mut self) {
        self.grew |= self.rests.is_some();
        (self.rests, self.refused) = (None, 0);
    }
}

/// The one who gets what is read.
pub(crate) trait Listener {
    /// These return false when it is enough.
    fn tracks(&mut self, tracks: &[Track]) -> bool;
    fn packet(&mut self, packet: Packet) -> bool;
    fn is_over(&self) -> bool;
    /// Is there anything here to receive?
    fn is_worth(&self, tracks: &[Track]) -> bool;
    /// Has any packet come?
    fn has_any(&self) -> bool {
        true
    }
    /// The connection broke and is back, something is missing, or something else starts.
    fn lost(&mut self) {}
    fn hole(&mut self) {}
    fn new_part(&mut self) {}
    /// It is roughly this long, in seconds.
    fn expect(&mut self, _seconds: f64) {}
    /// What it is that is being read, and whether it is without an end.
    fn origin(&mut self, _container: Option<&'static str>, _endless: bool) {}
    /// What comes now belongs to this time from the start, in 90 kHz.
    fn landed(&mut self, _time: i64) {}
    /// The times in the packets that come are the times in the source.
    fn own_times(&mut self) {}
    /// This many segments have not existed on the server.
    fn missing(&mut self, _count: u64) {}
    /// A sound to be fetched from a playlist of its own, or no such. Nothing: whatever it becomes.
    fn choice(&self, _tracks: &[Track]) -> Option<Option<usize>> {
        None
    }
    /// It is to be read from here, in seconds.
    fn start(&self) -> f64 {
        0.0
    }
    /// Is it an error when a file ends before what it says itself?
    fn wants_all(&self) -> bool {
        false
    }
    /// Needs to know how long also a file in TS is, whatever it costs in reading.
    fn measures(&self) -> bool {
        self.start() > 0.0
    }
}

impl Listener for Tap {
    fn tracks(&mut self, tracks: &[Track]) -> bool {
        Tap::tracks(self, tracks)
    }
    fn packet(&mut self, packet: Packet) -> bool {
        Tap::packet(self, packet)
    }
    fn is_over(&self) -> bool {
        Tap::is_over(self)
    }
    fn is_worth(&self, tracks: &[Track]) -> bool {
        Tap::is_worth(self, tracks)
    }
    fn has_any(&self) -> bool {
        Tap::has_any(self)
    }
    fn lost(&mut self) {
        Tap::lost(self);
    }
    fn hole(&mut self) {
        Tap::hole(self);
    }
    fn new_part(&mut self) {
        Tap::new_part(self);
    }
    fn expect(&mut self, seconds: f64) {
        Tap::expect(self, seconds);
    }
    fn origin(&mut self, _container: Option<&'static str>, endless: bool) {
        self.endless(endless);
    }
    fn landed(&mut self, time: i64) {
        Tap::landed(self, Some(time));
    }
    fn own_times(&mut self) {
        Tap::landed(self, None);
    }
    fn missing(&mut self, count: u64) {
        Tap::missing(self, count);
    }
    fn wants_all(&self) -> bool {
        true
    }
    fn choice(&self, tracks: &[Track]) -> Option<Option<usize>> {
        let options = &self.options;
        (!options.sounds.is_empty()).then(|| first_apart(&sounds(tracks), options).and_then(lane_of))
    }
    fn start(&self) -> f64 {
        self.options.start
    }
}

/// Saves everything from `input` in a new file. The languages apply to sounds that lie separately,
/// where only one is fetched.
pub fn start(input: Source, path: &str, keys: Keys, languages: &[String]) -> Result<Recording, String> {
    let options = Options { languages: languages.to_vec(), ..Options::default() };
    start_as(vec![input], Goal::File(path.into()), keys, options)
}

/// Saves everything from `inputs`, one after another as one single film.
pub fn start_as(inputs: Vec<Source>, goal: Goal, keys: Keys, options: Options) -> Result<Recording, String> {
    start_with(inputs, goal, keys, options, None, None).map_err(|e| e.text)
}

/// `trouble` belongs to someone else, when that is who has the connection.
pub(crate) fn start_with(
    mut inputs: Vec<Source>, goal: Goal, keys: Keys, options: Options, trouble: Option<Trouble>, done: Option<Done>,
) -> Result<Recording, Fail> {
    let languages = options.languages.clone();
    let (mut recording, mut tap) = Recording::new(goal, options, true, matches!(inputs[..], [Source::Net(_), ..]), done)?;
    recording.cancels = inputs.iter().filter_map(Source::cancel).collect();
    for input in &mut inputs {
        if let Source::Net(feed) = input {
            feed.prefer(&languages);
            recording.trouble.get_or_insert_with(|| trouble.clone().unwrap_or_else(|| feed.trouble()));
        }
    }
    recording.threads.insert(0, std::thread::spawn(move || {
        if let Err(error) = read(inputs, &mut tap, &keys) {
            tap.fail(error);
        }
    }));
    Ok(recording)
}

pub(crate) fn read(inputs: Vec<Source>, tap: &mut dyn Listener, keys: &Keys) -> Result<(), Fail> {
    let mut inputs = VecDeque::from(inputs);
    let Some(mut input) = inputs.pop_front() else { return Err("there is nothing to read".into()) };
    let mut own = keys.within(&input.vault());
    let mut length = input.length();
    // The length of the first says nothing about all of them.
    let mut expected = if inputs.is_empty() && !tap.measures() { seconds(&mut input, length)? } else { None };
    let mut demuxer: Option<Auto> = None;
    let mut chunk = vec![0; 64 << 10];
    let mut tracks: Vec<Track> = Vec::new();
    let (mut told, mut told_length) = (false, !inputs.is_empty());
    let mut start = Some(tap.start()).filter(|&s| s > 0.0).map(|s| (s * SECOND as f64) as i64);
    let mut held: Vec<Packet> = Vec::new();
    // Whether it has been said what the times in the packets mean, and how many segments have been missing.
    let (mut timed, mut missing) = (false, 0);
    // The sound someone has chosen, and where it is to start.
    let (mut picked, mut begins) = (tap.choice(&[]).is_none(), None);
    // A separate stream that lies in a part that the picture has left. Its times do not apply here.
    let mut late = None;
    let mut shut = scrambled::Wait::default();
    let mut growing = Growing::default();
    loop {
        while let Some(jump) = demuxer.as_mut().and_then(Auto::next_jump) {
            input.go(jump)?;
        }
        if let (Source::Net(feed), Some(demuxer)) = (&mut input, &demuxer) {
            feed.turn(demuxer.turn(), false);
        }
        let kind = match input.next(&mut chunk) {
            // Only the last one can still be going on. Whoever aborts gets an answer in the next round.
            Ok(Chunk::End) if inputs.is_empty() && start.is_none() && demuxer.as_mut().is_some_and(Auto::goes_on) && growing.waits(&mut input) => Chunk::Nothing,
            Ok(kind) => {
                if let Chunk::Data(_) = kind {
                    growing.came();
                }
                kind
            }
            // We were aborted, and that is not an error.
            Err(_) if input.cancel().is_some_and(|c| c.is_cancelled()) => return Ok(()),
            // What has been read is included, but it is the error that is to be reported.
            Err(error) => {
                let _ = finish(demuxer, &own, tap, &mut tracks);
                return Err(error.fail());
            }
        };
        if let Source::Net(feed) = &input {
            length = feed.length();
            if let (Some(demuxer), Some(length)) = (&mut demuxer, length) {
                demuxer.grown(length, &[]);
            }
            begins = begins.or(feed.place_in_list());
            if std::mem::replace(&mut missing, feed.missing()) != feed.missing() {
                tap.missing(feed.missing());
            }
        }
        if let (Source::Net(feed), Chunk::At(time)) = (&input, kind) && feed.has_place() {
            timed = true;
            tap.landed(time);
        }
        let measures = tap.measures();
        match kind {
            // In TS there is nothing further ahead to look for.
            Chunk::Data(_) if demuxer.is_none() => {
                let new = Auto::new(length.filter(|_| measures || chunk[0] != 0x47), own.clone());
                demuxer = Some(if measures { new } else { new.straight() });
            }
            Chunk::Lane(_) | Chunk::Shift(_) | Chunk::Key(_) | Chunk::Behind(_) if demuxer.is_none() => demuxer = Some(Auto::new(None, own.clone())),
            _ => {}
        }
        if let Some(demuxer) = &mut demuxer {
            if !told && let Source::Net(feed) = &input {
                demuxer.list(feed.listed().into_iter().filter(|l| l.caption.is_none()).map(listed).collect());
                told = true;
            }
            match kind {
                Chunk::Data(size) => {
                    if let Source::Net(feed) = &input {
                        demuxer.sized(feed.length_here().filter(|_| measures || chunk[0] != 0x47));
                    }
                    demuxer.push(&chunk[..size]);
                }
                Chunk::Done | Chunk::Behind(_) => demuxer.finish_lane(),
                Chunk::Lost | Chunk::Skipped => {
                    // What is whole belongs to the previous one.
                    if start.is_none() && !hand_over(demuxer, &own, tap, &mut tracks, late)? {
                        return Ok(());
                    }
                    demuxer.discontinuity();
                    if kind == Chunk::Lost { tap.lost() } else { tap.hole() };
                }
                Chunk::Segment => demuxer.boundary(),
                Chunk::New | Chunk::Again => demuxer.finish(),
                Chunk::Lane(lane) => demuxer.lane(lane),
                Chunk::Shift(by) => demuxer.shift(by),
                Chunk::Key(secret) => demuxer.unlock(secret),
                Chunk::End => demuxer.finish(),
                Chunk::At(_) | Chunk::Title(_) | Chunk::Nothing => {}
            }
        }
        let mut end = kind == Chunk::End;
        if let Some(demuxer) = &mut demuxer {
            // The end may be an answer on the way to the right place.
            if end && let Some(jump) = demuxer.next_jump() {
                input.go(jump)?;
                end = false;
            }
            let told = if let Source::Net(feed) = &input { feed.duration() } else { None };
            let whole = demuxer.duration().map(|d| d as i64).or(told).filter(|_| !told_length);
            if let Some(seconds) = expected.take().or(whole.map(|d| d as f64 / SECOND as f64)) {
                told_length = true;
                tap.expect(seconds);
            }
            if !demuxer.tracks().is_empty() {
                let (list, live) = if let Source::Net(feed) = &input { (feed.list(), feed.is_live()) } else { (None, length.is_none()) };
                tap.origin(list.or(demuxer.container()), live);
                let given = matches!(input, Source::Stream(_) | Source::Pipe(..));
                if !std::mem::replace(&mut timed, true) && (!live || given) {
                    // A reader that cannot seek in such a file gives the time as it stands.
                    let raw = !demuxer.is_measured() && list.is_none() && matches!(demuxer.container(), Some("MPEG-TS" | "MPEG-PS" | "FLV"));
                    if raw || given { tap.landed(0) } else { tap.own_times() }
                }
            }
            if let Some(time) = start.filter(|_| !demuxer.tracks().is_empty()) {
                // If it is not time to jump yet it is kept meanwhile.
                let there = match &mut input {
                    Source::Net(feed) if feed.can_seek_time() => {
                        feed.seek_time(time);
                        begins = feed.place_in_list();
                        demuxer.restart();
                        held.clear();
                        while demuxer.next_packet().is_some() {}
                        true
                    }
                    _ if length.is_some() && demuxer.can_seek_whole() => {
                        demuxer.seek_whole(time as u64, length);
                        held.clear();
                        while demuxer.next_packet().is_some() {}
                        end = false;
                        true
                    }
                    // If seeking does not work everything read is taken.
                    _ => end || length.is_none() || held.iter().map(|p| p.data.len()).sum::<usize>() > HELD,
                };
                held.extend(std::iter::from_fn(|| demuxer.next_packet()));
                if there {
                    start = None;
                    if !held.is_empty() && !tap.tracks(demuxer.tracks()) {
                        return Ok(());
                    }
                    if !held.drain(..).all(|p| tap.packet(p)) {
                        return Ok(());
                    }
                }
            }
            // The numbers apply only once the picture's own tracks are known.
            if start.is_none() && !picked && !demuxer.tracks().is_empty() && !demuxer.awaits_picture() {
                picked = true;
                if let (Source::Net(feed), Some(lane)) = (&mut input, tap.choice(demuxer.tracks())) {
                    feed.choose(false, lane.filter(|l| *l != PAIR), begins);
                }
            }
            if start.is_none() && (picked || end) && !hand_over(demuxer, &own, tap, &mut tracks, late)? {
                return Ok(());
            }
            if shut.is_over(!tap.has_any() && demuxer.is_scrambled(), end, Instant::now()) {
                return Err(Fail::new(Cause::Key, scrambled::WHY));
            }
            if let Chunk::New | Chunk::Again = kind {
                demuxer.restart();
                tap.new_part();
            }
            if let Chunk::Behind(parts) = kind {
                demuxer.restart_lane();
                late = Some(demuxer.at_lane()).filter(|_| parts > 0);
            }
        }
        if end && tap.wants_all() && tap.has_any() && is_cut_short(&input, demuxer.as_ref()) {
            return Err(Fail::new(Cause::Cut, CUT_SHORT));
        }
        if end {
            let Some(next) = inputs.pop_front() else { return empty(tap, &tracks, demuxer.as_ref().and_then(|d| Some((unplayable(d, &own), d.error()?)))) };
            input = next;
            (length, demuxer, told, picked) = (input.length(), None, false, tap.choice(&[]).is_none());
            begins = None;
            own = keys.within(&input.vault());
            tap.new_part();
        }
    }
}

pub(crate) const CUT_SHORT: &str = "the file ended too early";

/// The server may close in the middle of a film without it showing on the connection, when it has not
/// said how long the film is. Then it is the file itself that has to answer.
pub(crate) fn is_cut_short(input: &Source, demuxer: Option<&Auto>) -> bool {
    let listed = matches!(input, Source::Net(feed) if feed.list().is_some());
    !listed && demuxer.is_some_and(Auto::is_cut_short)
}

/// Roughly how long a file in TS is, which does not say so itself: the rate at the start and
/// the time at the end. Rather guesses too long than too short.
fn seconds(input: &mut Source, length: Option<u64>) -> Result<Option<f64>, String> {
    let (Some(length), Source::File(file)) = (length, input) else { return Ok(None) };
    // The first and last time in a piece of the file, and how large the piece was.
    let mut look = |from: u64| -> std::io::Result<Option<(i64, i64, u64)>> {
        let mut data = Vec::new();
        file.seek(SeekFrom::Start(from))?;
        file.take(LOOK).read_to_end(&mut data)?;
        if from == 0 && data.first() != Some(&0x47) {
            return Ok(None);
        }
        let mut demuxer = TsDemuxer::new();
        demuxer.push(&data);
        demuxer.finish();
        let times: Vec<i64> = std::iter::from_fn(|| demuxer.next_packet()).filter_map(|p| p.pts).map(|t| t as i64).collect();
        Ok(times.iter().min().zip(times.iter().max()).map(|(a, b)| (*a, *b, data.len() as u64)))
    };
    let (start, end) = (look(0), look(length.saturating_sub(LOOK) / 188 * 188));
    file.rewind().map_err(|e| e.to_string())?;
    let Ok(Some((first, last, size))) = start else { return Ok(None) };
    let pace = (last - first).clamp(0, WRAP / 4) as f64 / SECOND as f64 * length as f64 / size.max(1) as f64 * 1.5;
    let whole = end.ok().flatten().map(|(_, last, _)| (last - first).rem_euclid(WRAP) as f64 / SECOND as f64 * 1.05);
    Ok(Some(whole.filter(|w| (pace / 6.0..pace * 4.0).contains(w)).unwrap_or(pace)))
}

/// What there is to save is passed on. False when nobody receives it.
fn hand_over(demuxer: &mut Auto, keys: &Keys, tap: &mut dyn Listener, tracks: &mut Vec<Track>, late: Option<usize>) -> Result<bool, Fail> {
    if tracks != demuxer.tracks() {
        *tracks = demuxer.tracks().to_vec();
        if !tap.tracks(tracks) {
            return Ok(false);
        }
    }
    while let Some(packet) = demuxer.next_packet() {
        let passed = late.is_some() && lane_of(packet.track) == late;
        if packet.lock != Lock::Shut && !passed && !tap.packet(packet) {
            return Ok(false);
        }
    }
    // For example an encrypted film without a key.
    match demuxer.error().or(demuxer.shut_out()) {
        Some(error) if !tap.is_worth(tracks) => Err(Fail::new(unplayable(demuxer, keys), error)),
        _ => Ok(!tap.is_over()),
    }
}

/// The cause of the reader's error.
fn unplayable(demuxer: &Auto, keys: &Keys) -> Cause {
    if demuxer.lacks_key() { keys.vault().cause() } else { Cause::Format }
}

fn finish(demuxer: Option<Auto>, keys: &Keys, tap: &mut dyn Listener, tracks: &mut Vec<Track>) -> Result<(), Fail> {
    if let Some(mut demuxer) = demuxer {
        demuxer.finish();
        hand_over(&mut demuxer, keys, tap, tracks, None)?;
    }
    empty(tap, tracks, None)
}

fn empty(tap: &dyn Listener, tracks: &[Track], error: Option<(Cause, &str)>) -> Result<(), Fail> {
    // For example a film with the header last, where it is not possible to jump back.
    if let Some((cause, error)) = error.filter(|_| !tap.has_any()) {
        return Err(Fail::new(cause, error));
    }
    if tap.is_worth(tracks) {
        return Ok(());
    }
    let codecs: Vec<_> = tracks.iter().map(|t| t.codec).collect();
    // If there is something known, it is the format of the file that is not enough.
    let known = codecs.iter().any(|c| !matches!(c, Codec::Unknown(_)));
    Err(Fail::new(if known { Cause::Container } else { Cause::Format }, format!("Nothing to save. Tracks: {codecs:?}")))
}
