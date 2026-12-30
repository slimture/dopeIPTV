//! Puts the packets from the reader on one single timeline: starts at a
//! key frame, interleaves the tracks by time and joins what was interrupted.
use super::Unit;
use super::container::{Container, Format};
use super::disk::Patch;
use super::fail::Fail;
use super::frames::{cut, length};
use super::media::is_bare;
use super::options::Options;
use super::order::Order;
use super::recode::{Recoder, Target};
use super::remake::{self, Remake, Want};
use super::shape::Shape;
use super::timeline::{HOLE, Kind, ROUNDING, SECOND, Timeline, WRAP};
use crate::audio::decoder;
use crate::demux::auto::lane_of;
use crate::demux::bare::frame;
use crate::demux::mkv::NAMELESS;
use crate::demux::{Codec, Packet, Track};
use crate::net::Cause;
use crate::player::join::{Memory, Seen};
use crate::player::tracks::same_language;
use crate::player::unplayable::lost_picture;
use std::collections::VecDeque;
use std::sync::Arc;
use std::time::Instant;

/// A track waits this long for another before it is written anyway, in the same stream
/// and when the sound is fetched separately in long segments.
const TOGETHER: i64 = 3 * SECOND;
const APART: i64 = 15 * SECOND;
/// And at most this much may wait, in bytes.
const MOST: usize = 48 << 20;
/// This many texts wait for the timeline to start.
const MOST_UNPLACED: usize = 1000;
/// The sound waits this long for a picture that never comes, and for a key frame.
const NO_PICTURE: i64 = 5 * SECOND;
const NO_KEY: i64 = 20 * SECOND;

/// The message about sound that the track cannot describe starts like this.
const ODD: &str = "the AAC sound changed rate or number of channels";

struct Slot {
    /// The number at the reader. Nothing when the track is gone.
    track: Option<u32>,
    shape: Shape,
    private: Vec<u8>,
    /// The number in the file, and whether it is in the table or on its way out of it.
    stream: usize,
    listed: bool,
    leaving: bool,
    video: bool,
    text: bool,
    memory: Memory,
    broken: bool,
    /// The stream itself states when the pictures are to be decoded.
    timed: bool,
    order: Order,
    /// The last picture is shown then, and the next may count from when they are decoded instead.
    shown: i64,
    recount: bool,
    /// The pictures cannot be decoded until the next key frame.
    needs_key: bool,
    /// Pictures before this time build on what is missing.
    from: Option<i64>,
    begun: bool,
    last: i64,
    queue: VecDeque<Unit>,
    /// The others wait for this track.
    awaited: bool,
    /// The sound is converted on its way to the file: always, or only while the source has something that
    /// cannot continue in the track as it is.
    recoder: Option<Recoder>,
    always: bool,
    /// The format in the file now and at first, and how AAC was described there at first.
    kept: Codec,
    first: Codec,
    setting: Option<Setting>,
    /// The file cannot describe what is being written right now as it is.
    odd: bool,
    /// The picture is transcoded, or may need it.
    want: Want,
    /// The text is burned into the picture, and is not in the file.
    burnt: bool,
    /// The track the way it comes from the reader now, and the way the file was last told of it.
    /// In between is what is waiting to be written.
    source: Arc<Track>,
    told: Arc<Track>,
}

/// How a sound can continue in a track that already exists in the file.
enum Onward {
    AsIs,
    Again(Target),
    Never,
}

pub struct Mux {
    tracks: Vec<Track>,
    slots: Vec<Slot>,
    format: Format,
    options: Options,
    pub file: Box<dyn Container>,
    timeline: Timeline,
    remember: bool,
    /// The time of the first picture. Nothing is written before it has come.
    start: Option<i64>,
    first: Option<i64>,
    /// Sound and text that came before it.
    early: VecDeque<(usize, Unit)>,
    /// Text that came before anything showed where in time we are.
    unplaced: Vec<Packet>,
    seen_picture: bool,
    front: i64,
    end: i64,
    waiting: usize,
    /// Ready to be written.
    pub out: Vec<u8>,
    /// Tracks that cannot be in the file, and why.
    pub omitted: Vec<String>,
    /// What turned out differently on the way, for whoever wants to know.
    pub notes: Vec<String>,
    /// Why the picture is not included, when we cannot even read what it is.
    unread: Option<String>,
    /// Sounds that someone asked for but that do not exist.
    pub lacks: Vec<String>,
    /// The numbers of the sounds in the source, and those that have come.
    sounds: Vec<u32>,
    heard: Vec<usize>,
    /// Pictures that could not be decoded and are therefore not included.
    pub skipped: u64,
    pub remake: Remake,
    /// The subtitle to be burned in, as track and page.
    burn: Option<(u32, usize)>,
    arrived: Option<Instant>,
    /// The time of the next packet in the source, and which time in the packets was which there.
    landed: Option<i64>,
    away: Option<(i64, i64)>,
    /// The time of the packet in the source, and the one where the recording started.
    shown: Option<i64>,
    started: Option<i64>,
}

impl Mux {
    /// `remember`: recognize what comes again after an interruption.
    pub fn new(format: Format, options: Options, name: String, remember: bool) -> Self {
        Self {
            tracks: Vec::new(), slots: Vec::new(), format, file: format.container(&options, &name), remake: Remake::new(format, &options), burn: None, arrived: None, options, timeline: Timeline::default(), remember,
            start: None, first: None, early: VecDeque::new(), unplaced: Vec::new(), seen_picture: false, front: i64::MIN, end: 0, waiting: 0,
            out: Vec::new(), omitted: Vec::new(), lacks: Vec::new(), notes: Vec::new(), unread: None, sounds: Vec::new(), heard: Vec::new(), skipped: 0, landed: None, away: None, shown: None, started: None,
        }
    }

    pub fn has_begun(&self) -> bool {
        self.start.is_some()
    }

    /// This many seconds are written.
    pub fn seconds(&self) -> f64 {
        self.start.map_or(0.0, |start| (self.end - start).max(0) as f64 / SECOND as f64)
    }

    /// It started this many seconds into the source.
    pub fn started(&self) -> Option<f64> {
        self.started.map(|t| t.max(0) as f64 / SECOND as f64)
    }

    pub fn landed(&mut self, time: Option<i64>) {
        (self.landed, self.away) = (time, if time.is_none() { Some((0, 0)) } else { None });
    }

    /// Why a picture we do not recognize is left out, once the content has had time to show what it is.
    pub fn unread(&self, end: bool) -> Option<&str> {
        self.unread.as_deref().filter(|_| end || self.seconds() > 1.0)
    }

    pub fn joined(&self) -> u64 {
        self.timeline.joined
    }

    /// Everything in the stream now. If the picture cannot be saved it is an error.
    pub fn tracks(&mut self, mut tracks: Vec<Track>) -> Result<(), Fail> {
        self.sounds = sounds(&tracks);
        self.unread = if matches!(self.format, Format::Wav | Format::Vtt) {
            None
        } else if let Some(format) = lost_picture(&tracks, Codec::is_video) {
            Some(format!("the picture is not included: {format} is not supported"))
        } else {
            let nameless = tracks.iter().any(|t| t.codec_id == NAMELESS) && !tracks.iter().any(|t| t.codec.is_video());
            nameless.then(|| "one track is not included: the file is damaged, and it can't be seen what it is".into())
        };
        chosen(&mut tracks, &self.options);
        let mut pictures = tracks.iter().filter(|t| t.codec.is_video() && shape(t, self.format, &self.options).is_ok());
        let first = pictures.clone().next();
        let picture = pictures.find(|t| t.default).or(first).map(|t| t.id);
        if self.format != Format::Wav && picture.is_none() && let Some(track) = tracks.iter().find(|t| t.codec.is_video()) {
            return shape(track, self.format, &self.options).map(|_| ()).map_err(|why| Fail::new(Cause::Container, why));
        }
        // The number may mean something else when there are more tracks, so the one that is chosen stays.
        if self.burn.is_none_or(|b| tracks.iter().all(|t| t.id != b.0)) {
            self.burn = remake::burnt(&tracks, self.format, &self.options);
        }
        self.tracks = tracks;
        self.tracks.retain(|t| !t.codec.is_video() || Some(t.id) == picture);
        if self.format == Format::Wav {
            self.one_sound();
        }
        if self.format == Format::Vtt {
            self.tracks.retain(|t| !decoder::can_play(t.codec));
        }
        self.tracks.retain(|t| {
            let known = !matches!(t.codec, Codec::Unknown(_));
            if known && self.burn.is_none_or(|b| b.0 != t.id) && let Err(why) = shape(t, self.format, &self.options) && !self.omitted.contains(&why) {
                self.omitted.push(why);
            }
            known
        });
        // What is gone is taken over by something alike, otherwise it ends.
        // Rather back to a track with the same format than convert the sound in this one.
        let back: Vec<u32> = self.tracks.iter().filter(|t| self.vacant(t, true).is_some()).map(|t| t.id).collect();
        for slot in &mut self.slots {
            let burn = self.burn.map(|b| b.0);
            let better = |t: &Track| back.contains(&t.id) && !slot.always && slot.kept != t.codec;
            match self.tracks.iter().find(|t| Some(t.id) == slot.track && !better(t) && slot.burnt == (Some(t.id) == burn) && slot.fits(t, self.format, &self.options)) {
                Some(track) => slot.follow(track, self.format, &self.options),
                None => slot.track = None,
            }
        }
        // The one that fits exactly goes before the one that will merely do.
        for track in &self.tracks {
            if self.slots.iter().all(|s| s.track != Some(track.id)) && let Some(at) = self.vacant(track, true) {
                self.slots[at].take_over(track, self.format, &self.options);
            }
        }
        for track in self.tracks.clone() {
            // What lies separately may never be fetched, so it has to wait until it comes.
            // But a sound that someone has chosen is on its way.
            let coming = self.sounds.contains(&track.id) && first_apart(&self.sounds, &self.options) == Some(track.id);
            if lane_of(track.id).is_none() || coming {
                self.slot(track.id);
            }
        }
        self.retire();
        Ok(())
    }

    /// There is room for only one sound: the first in the most wanted language.
    fn one_sound(&mut self) {
        let sounds = || self.tracks.iter().filter(|t| decoder::can_play(t.codec));
        let speaks = |t: &&Track, wanted: &str| t.language.as_deref().is_some_and(|l| same_language(l, wanted));
        let mut wished = self.options.languages.iter().filter_map(|l| sounds().filter(|t| speaks(t, l)).min_by_key(|t| (t.described, !t.default)));
        let one = wished.next().or(sounds().min_by_key(|t| (t.described, !t.default))).map(|t| t.id);
        self.tracks.retain(|t| Some(t.id) == one);
    }

    pub fn is_worth(&self, tracks: &[Track]) -> bool {
        worth(tracks, self.format, &self.options)
    }

    /// Tracks without a reader are removed from the table when the last of them is written.
    fn retire(&mut self) {
        for slot in self.slots.iter_mut().filter(|s| s.track.is_none() && s.listed) {
            (slot.awaited, slot.listed, slot.leaving) = (false, false, true);
            let queue = &mut slot.queue;
            slot.order.flush(&mut |unit| queue.push_back(unit));
        }
        self.leave();
    }

    fn leave(&mut self) {
        for slot in self.slots.iter_mut().filter(|s| s.leaving && s.queue.is_empty()) {
            slot.leaving = false;
            self.file.remove(slot.stream);
        }
    }

    /// A track in the file that nobody fills any longer, and that this one can continue in. With
    /// `exact` it has to be alike, and otherwise it is enough that it works.
    fn vacant(&self, track: &Track, exact: bool) -> Option<usize> {
        let (format, options) = (self.format, &self.options);
        if self.burn.is_some_and(|b| b.0 == track.id) {
            return None;
        }
        let sound = decoder::can_play(track.codec);
        // If other sounds remain, this is not the continuation of one that ended long ago.
        let alone = !self.slots.iter().any(|s| s.track.is_some() && !s.video && !s.text);
        let free = self.slots.iter().enumerate().filter(|(_, s)| {
            // In HLS a track that has ended is gone forever.
            s.track.is_none() && !s.burnt && (s.listed || (sound || s.video) && format != Format::Hls) && s.fits(track, format, options)
        });
        let alike = |s: &Slot| (&s.source.language, s.source.described) == (&track.language, track.described);
        free.filter(|(_, s)| if exact { s.kept == track.codec && alike(s) } else { !sound || alike(s) || alone || s.listed })
            .min_by_key(|(at, s)| (!alike(s), s.kept != track.codec, !s.listed, *at))
            .map(|(at, _)| at)
    }

    /// The slot for a track, made when it is needed.
    fn slot(&mut self, id: u32) -> Option<usize> {
        if let Some(at) = self.slots.iter().position(|s| s.track == Some(id)) {
            return Some(at);
        }
        let track = self.tracks.iter().find(|t| t.id == id)?;
        let burnt = self.burn.is_some_and(|b| b.0 == id);
        let shape = if burnt { Shape::untouched(track) } else { shape(track, self.format, &self.options).ok()? };
        if let Some(at) = self.vacant(track, false) {
            self.slots[at].take_over(track, self.format, &self.options);
            return Some(at);
        }
        let video = track.codec.is_video();
        let text = !video && !decoder::can_play(track.codec);
        let target = self.format.target(track, &self.options);
        let recoder = target.map(|t| Recoder::new(track, t));
        let want = remake::want(track, self.format, &self.options);
        let source = Arc::new(track.clone());
        let kept = target.map_or(track.codec, |t| t.track(track).codec);
        // Something that could not continue in what ended.
        let ended = |s: &Slot| s.track.is_none() && s.video == video && !s.text;
        if self.format == Format::Mkv && !text && self.has_begun() && self.slots.iter().any(ended) {
            let what = if video { "the picture" } else { "the sound" };
            self.omitted.push(format!("{what} changed to {:?}, which is in a track of its own in MKV", track.codec));
        }
        let stream = match () {
            () if burnt => 0,
            () if target.is_some() => self.file.add(&target.map_or_else(|| track.clone(), |t| t.track(track))),
            () if want == Want::Make => self.file.add(&remake::made(track)),
            () => self.file.add(track),
        };
        self.slots.push(Slot {
            want, burnt, told: source.clone(), source, always: recoder.is_some(), recoder, kept, first: kept, setting: None, odd: false, leaving: false, track: Some(id), private: track.private.clone(), listed: !burnt, stream, shape, video, text,
            memory: Memory::default(), broken: false, timed: false, order: Order::default(), shown: i64::MIN, recount: false, needs_key: video && self.start.is_some(),
            from: None, begun: false, last: i64::MIN, queue: VecDeque::new(), awaited: true,
        });
        Some(self.slots.len() - 1)
    }

    /// The stream has been fetched anew, and may start a little before where it ended.
    pub fn lost(&mut self) {
        self.hole();
        self.slots.iter_mut().for_each(|s| s.memory.lost());
    }

    /// Something is missing here.
    pub fn hole(&mut self) {
        self.timeline.broken(HOLE);
        self.slots.iter_mut().for_each(|s| s.broken = true);
    }

    /// Something else starts, with times of its own.
    pub fn new_part(&mut self) {
        self.hole();
        self.timeline.broken(ROUNDING);
        self.slots.iter_mut().for_each(Slot::reorder);
    }

    pub fn packet(&mut self, mut packet: Packet, arrived: Instant) {
        self.arrived = Some(arrived);
        // A track that is not to be included also shows where in the source we are.
        if self.start.is_none() && let Some(raw) = packet.pts && let Some(time) = self.landed.take() {
            self.away = Some((raw.wrapping_sub(packet.trim_start / 100_000 * 9) as i64, time));
        }
        let Some(at) = self.slot(packet.track) else { return };
        if !self.options.sounds.is_empty() && let Some(n) = self.sounds.iter().position(|id| *id == packet.track) && !self.heard.contains(&n) {
            self.heard.push(n);
        }
        let slot = &mut self.slots[at];
        if slot.text && !self.timeline.has_begun() {
            if self.unplaced.len() < MOST_UNPLACED {
                self.unplaced.push(packet);
            }
            return;
        }
        if self.remember {
            match slot.memory.look(&packet) {
                Seen::New => {}
                Seen::Onward => {
                    slot.broken = false;
                    self.timeline.intact(at as u32);
                }
                Seen::Again | Seen::Unsure => return,
            }
        }
        let broken = std::mem::take(&mut slot.broken);
        slot.needs_key |= broken && slot.video;
        let fresh = broken || packet.discontinuity;
        let key = slot.shape.convert(&mut packet);
        slot.timed |= packet.ahead.is_some();
        // What is to be discarded at the start lies before the time of the packet.
        let trim = if slot.video { 0 } else { packet.trim_start / 100_000 * 9 };
        packet.pts = packet.pts.map(|pts| pts.wrapping_sub(trim));
        if self.start.is_none() && let Some(raw) = packet.pts.map(|pts| pts as i64) {
            // The counter in TS wraps around.
            let since = |from: i64| if raw - from < -WRAP / 2 { raw - from + WRAP } else { raw - from };
            self.shown = self.away.map(|(from, time)| time + since(from));
        }
        let ahead = packet.ahead.unwrap_or(0) as i64;
        let kind = match () {
            () if slot.text => Kind::Sparse,
            () if slot.video && !slot.timed => Kind::Shuffled,
            () => Kind::Steady,
        };
        let long = if slot.video || slot.text { 0 } else { length(&packet.data) };
        if packet.pts.is_some() && std::mem::take(&mut slot.recount) && slot.video && slot.shown > i64::MIN {
            self.timeline.recount(at as u32, slot.shown - ahead);
        }
        let time = match packet.pts.map(|pts| self.timeline.place(at as u32, pts.wrapping_sub(ahead as u64), long, kind)) {
            Some(Some((time, over))) => match cut(&mut packet.data, over) {
                Some(gone) => Some(time + gone),
                None => return,
            },
            Some(None) => return,
            None => None,
        };
        let unit = Unit { fresh, pts: time.map(|t| t + ahead), order: time.unwrap_or(slot.last), key: key && slot.video, data: packet.data, duration: packet.duration.map(|d| d as i64), settings: packet.settings, track: Some(slot.source.clone()), arrived: self.arrived, torn: packet.torn };
        slot.last = unit.order;
        slot.shown = slot.shown.max(unit.pts.unwrap_or(i64::MIN));
        self.seen_picture |= slot.video;
        self.gate(at, unit);
        for text in std::mem::take(&mut self.unplaced) {
            self.packet(text, arrived);
        }
    }

    /// Lets through what can be played.
    fn gate(&mut self, at: usize, mut unit: Unit) {
        let Some(start) = self.start else { return self.begin(at, unit) };
        let slot = &mut self.slots[at];
        if slot.needs_key {
            if !unit.key {
                self.skipped += 1;
                return;
            }
            (slot.needs_key, slot.from) = (false, unit.pts);
        }
        if let Some(pts) = unit.pts.filter(|&pts| pts < start && !slot.video && !slot.text) {
            let Some(gone) = cut(&mut unit.data, start - pts) else { return };
            (unit.pts, unit.order) = (Some(pts + gone), unit.order + gone);
        }
        // A text that is already shown when it starts is shown from there, for as long as it had left.
        if let (Some(pts), Some(long)) = (unit.pts.filter(|&pts| pts < start && slot.text && !slot.burnt), unit.duration)
            && pts + long > start
        {
            (unit.pts, unit.order, unit.duration) = (Some(start), start, Some(pts + long - start));
        }
        match (unit.pts, slot.from) {
            // A text that is already shown when it starts is to be in the picture.
            (Some(pts), _) if pts < start - SECOND / 1000 && !slot.burnt => return,
            (Some(pts), Some(from)) if pts < from => {
                self.skipped += 1;
                return;
            }
            (Some(pts), Some(from)) if pts > from => slot.from = None,
            (None, _) if !slot.begun => return, // The continuation of something that is not included.
            _ => {}
        }
        slot.begun = true;
        self.waiting += unit.data.len();
        let mut add = |unit: Unit| {
            self.front = self.front.max(unit.order);
            slot.queue.push_back(unit);
        };
        if slot.video && !slot.timed {
            slot.order.push(unit, &mut add);
        } else {
            slot.order.flush(&mut add);
            add(unit);
        }
        slot.awaited |= slot.track.is_some();
    }

    fn begin(&mut self, at: usize, unit: Unit) {
        let Some(pts) = unit.pts else { return };
        let slot = &self.slots[at];
        let first = *self.first.get_or_insert(pts);
        // If the sound lies separately the picture may be on its way.
        let picture = slot.track.and_then(lane_of).is_some() || self.tracks.iter().any(|t| t.codec.is_video());
        let patience = if self.seen_picture { NO_KEY } else { NO_PICTURE };
        let ready = if slot.video { unit.key } else { !picture && !slot.text } || pts - first > patience;
        if !ready {
            if !slot.video {
                self.early.push_back((at, unit));
                while self.early.front().is_some_and(|e| e.1.order < pts - APART) {
                    self.early.pop_front();
                }
            }
            return;
        }
        (self.start, self.started) = (Some(pts), self.shown);
        self.end = pts;
        let early = std::mem::take(&mut self.early);
        self.gate(at, unit);
        early.into_iter().for_each(|(at, unit)| self.gate(at, unit));
    }

    /// Puts what is finished in `out`. With `all` nothing more comes.
    pub fn drain(&mut self, all: bool) {
        if self.start.is_none() {
            return;
        }
        if all {
            for slot in &mut self.slots {
                let queue = &mut slot.queue;
                slot.order.flush(&mut |unit| queue.push_back(unit));
            }
        }
        let patience = if self.slots.iter().any(|s| s.track.and_then(lane_of).is_some()) { APART } else { TOGETHER };
        loop {
            let next = self.slots.iter().enumerate().filter_map(|(at, s)| Some((s.queue.front()?.order, at))).min();
            let Some((order, at)) = next else { break };
            let empty = |s: &Slot| s.awaited && s.queue.is_empty() && !s.text;
            if !all && self.slots.iter().any(empty) {
                if self.front - order < patience && self.waiting < MOST {
                    break;
                }
                // They may join again when they have something.
                self.slots.iter_mut().filter(|s| empty(s)).for_each(|s| s.awaited = false);
            }
            if let Some(unit) = self.slots[at].queue.pop_front() {
                self.waiting -= unit.data.len();
                self.write(at, unit);
            }
            self.pour(false);
        }
        self.pour(false);
        self.leave();
    }

    /// Puts it in the file, or lets it wait for the picture being transcoded.
    fn put(&mut self, stream: usize, unit: Unit) {
        if self.remake.is_on() { self.remake.other(stream, unit) } else { self.file.write(stream, unit, &mut self.out) }
    }

    /// What has become finished since it was transcoded.
    fn pour(&mut self, all: bool) {
        while let Some((stream, unit, picture)) = if all { self.remake.rest() } else { self.remake.next() } {
            if picture {
                self.end = self.end.max(self.start.unwrap_or(0) + unit.pts.unwrap_or(unit.order));
            }
            self.file.write(stream, unit, &mut self.out);
        }
    }

    fn write(&mut self, at: usize, unit: Unit) {
        let (slot, start) = (&mut self.slots[at], self.start.unwrap_or(0));
        if slot.want == Want::Look && unit.key && remake::is_over(&unit.data, &self.options.pictures) {
            slot.want = Want::Make;
        }
        let again = slot.want == Want::Make;
        if !slot.text && !again {
            let long = if slot.video { 0 } else { length(&unit.data) };
            self.end = self.end.max(unit.pts.unwrap_or(unit.order) + long);
        }
        let unit = Unit { pts: unit.pts.map(|pts| pts - start), order: unit.order - start, ..unit };
        let stream = slot.stream;
        if slot.burnt {
            return self.remake.text(unit, self.burn.map_or(0, |b| b.1));
        }
        if again {
            return self.remake.picture(stream, unit);
        }
        let mut odd = slot.odd;
        if !slot.text && !slot.video && !slot.always && let Some(now) = setting(&unit.data) {
            // Only continuous MP4 and MKV have one single description of the whole track.
            odd = *slot.setting.get_or_insert(now) != now && matches!(self.format, Format::Pieces | Format::Mkv);
        }
        let mut made = Vec::new();
        self.turn(at, &unit, odd, &mut made);
        made.drain(..).for_each(|unit| self.put(stream, unit));
        let Some(recoder) = &mut self.slots[at].recoder else { return self.put(stream, unit) };
        if unit.fresh {
            recoder.broken(&mut made);
        }
        recoder.push(unit, &mut made);
        made.into_iter().for_each(|unit| self.put(stream, unit));
    }

    /// Is anything different from this unit on? Then the file is told now, and
    /// what cannot be in the track as it is gets converted.
    fn turn(&mut self, at: usize, unit: &Unit, odd: bool, made: &mut Vec<Unit>) {
        let slot = &mut self.slots[at];
        let Some(track) = unit.track.clone() else { return };
        let new = !Arc::ptr_eq(&track, &slot.told);
        if slot.text || slot.video {
            if new && slot.want != Want::Make {
                if self.format == Format::Mp4 && track.codec != slot.told.codec {
                    self.notes.push(format!("the picture changed from {:?} to {:?}, and not all players can handle that in MP4", slot.told.codec, track.codec));
                }
                self.file.describe(slot.stream, &track);
            }
            slot.told = track;
            return;
        }
        if !new && odd == slot.odd {
            return;
        }
        let way = slot.onward(&track, self.format, &self.options, odd);
        (slot.told, slot.odd) = (track.clone(), odd);
        // The frames were given their headers when they were meant to be stored as they are.
        let headed = self.format.target(&track, &self.options).is_none() && !is_bare(&track);
        let read = if headed { Track { private: Vec::new(), ..(*track).clone() } } else { (*track).clone() };
        let same = slot.recoder.is_some();
        match way {
            Onward::Again(target) if same => {
                slot.recoder.iter_mut().for_each(|r| r.follow(&read, made));
                self.file.describe(slot.stream, &target.track(&track));
            }
            Onward::Again(target) => {
                let wish = slot.setting.and_then(wish);
                slot.recoder = Some(Recoder::joining(&read, target, wish, unit.pts));
                slot.kept = target.track(&track).codec;
                let what = if odd { "rate or number of channels".into() } else { format!("to {:?}", track.codec) };
                self.notes.push(format!("the sound changed {what}, and is converted to {:?} so that it is heard in the same track", slot.kept));
                self.file.describe(slot.stream, &target.track(&track));
            }
            Onward::AsIs | Onward::Never => {
                if odd && !self.omitted.iter().any(|o| o.starts_with(ODD)) {
                    self.omitted.push(format!("{ODD}, and that can't be described in {}", self.format.name()));
                }
                if let Some(mut recoder) = slot.recoder.take() {
                    recoder.finish(made);
                    // What remains in the encoder reaches a little into what comes.
                    let from = unit.pts.unwrap_or(unit.order);
                    made.retain(|u| u.order + length(&u.data) / 2 <= from);
                }
                if self.format == Format::Mp4 && track.codec != slot.kept {
                    self.notes.push(format!("the sound changed from {:?} to {:?}, and not all players can handle that in MP4", slot.kept, track.codec));
                }
                slot.kept = track.codec;
                self.file.describe(slot.stream, &track);
            }
        }
    }

    pub fn expect(&mut self, seconds: f64) {
        self.file.expect(seconds);
    }

    /// The end of the file. The corrections are made one after another afterwards.
    pub fn finish(&mut self) -> Vec<Patch> {
        self.drain(true);
        for n in self.options.sounds.iter().filter(|n| !self.heard.contains(n)) {
            self.lacks.push(match self.sounds.get(*n).map(|id| lane_of(*id)) {
                None => format!("audio track {n} does not exist"),
                Some(Some(_)) => format!("audio track {n} did not come: only one of those that are separate in a playlist is fetched"),
                Some(None) => format!("audio track {n} has no sound"),
            });
        }
        if !self.has_begun() {
            return Vec::new();
        }
        for at in 0..self.slots.len() {
            let (slot, mut made) = (&mut self.slots[at], Vec::new());
            if !slot.begun {
                continue;
            }
            slot.recoder.iter_mut().for_each(|r| r.finish(&mut made));
            let stream = slot.stream;
            made.into_iter().for_each(|unit| self.put(stream, unit));
        }
        self.remake.end();
        self.pour(true);
        let patches = self.file.finish(&mut self.out);
        if self.burn.is_none() && self.options.pictures.burn.is_some() && self.remake.is_wanted() {
            self.lacks.push("the subtitle to burn in does not exist".into());
        }
        self.omitted.extend(self.file.omitted());
        patches
    }
}

impl Slot {
    /// The same track or one that continues it, but the decoder may need to know something new.
    fn follow(&mut self, track: &Track, format: Format, options: &Options) {
        let changed = (self.shape.codec, &self.private) != (track.codec, &track.private);
        let Ok(shape) = shape(track, format, options) else { return };
        // The language in the broadcast's table.
        let renamed = !self.video && !self.burnt && shape.stream != self.shape.stream;
        if !changed && !renamed {
            return;
        }
        // Another kind of picture cannot be decoded from the middle.
        self.needs_key |= self.video && self.shape.codec != track.codec;
        if changed {
            (self.shape, self.private) = (shape, track.private.clone());
        } else {
            self.shape.stream = shape.stream;
        }
        self.source = Arc::new(track.clone());
        self.reorder();
    }

    /// What comes now may say something else about when the pictures are to be decoded.
    fn reorder(&mut self) {
        let queue = &mut self.queue;
        std::mem::take(&mut self.order).flush(&mut |unit| queue.push_back(unit));
        (self.timed, self.recount) = (false, true);
    }

    /// Another track at the reader continues here.
    fn take_over(&mut self, track: &Track, format: Format, options: &Options) {
        self.track = Some(track.id);
        self.follow(track, format, options);
        if !self.listed {
            // The file has to be told that it exists again.
            (self.listed, self.leaving, self.source) = (true, false, Arc::new(track.clone()));
        }
    }

    /// Can the track continue in the same stream in the file?
    fn fits(&self, track: &Track, format: Format, options: &Options) -> bool {
        if self.burnt {
            return self.shape.codec == track.codec && self.private == track.private;
        }
        if self.want == Want::Make {
            return track.codec.is_video() && shape(track, format, options).is_ok();
        }
        if self.video {
            // Only TS and MP4 can have several formats in one track.
            let plain = matches!(format, Format::Ts | Format::Mp4) && remake::want(track, format, options) == Want::Copy && self.want == Want::Copy;
            return self.shape.codec == track.codec || plain && track.codec.is_video() && shape(track, format, options).is_ok();
        }
        if self.text {
            return self.shape.codec == track.codec && shape(track, format, options).is_ok_and(|s| s.stream == self.shape.stream);
        }
        decoder::can_play(track.codec) && shape(track, format, options).is_ok() && !matches!(self.onward(track, format, options, false), Onward::Never)
    }

    /// How the sound can continue. `odd`: the file cannot describe it as it is.
    fn onward(&self, track: &Track, format: Format, options: &Options, odd: bool) -> Onward {
        let wanted = format.target(track, options);
        if self.always {
            // What is converted comes out the same, whatever it was.
            return match (&self.recoder, wanted) {
                (_, None) if format == Format::Hls => Onward::Never,
                (Some(recoder), _) => Onward::Again(recoder.target()),
                (None, _) => Onward::Never,
            };
        }
        let one = matches!(format, Format::Pieces | Format::Mkv);
        let kept = match self.kept {
            Codec::Aac => Some(Target::Aac(options.bitrate.unwrap_or(192_000).min(512_000))),
            Codec::Ac3 | Codec::Eac3 => Some(Target::Dolby { enhanced: self.kept == Codec::Eac3, bitrate: options.bitrate }),
            _ => None,
        };
        match wanted {
            None if track.codec == self.kept && one && (is_bare(track) || is_bare(&self.told)) => {
                if self.told.private == track.private { Onward::AsIs } else { Onward::Never }
            }
            None if track.codec == self.kept && !odd => Onward::AsIs,
            // That description is already in the track.
            None if track.codec == self.first && format == Format::Mp4 => Onward::AsIs,
            Some(target) if format == Format::Ts || target.track(track).codec == self.kept => Onward::Again(target),
            None if format == Format::Ts => Onward::AsIs,
            _ if format == Format::Hls => Onward::Never,
            _ if odd => if self.setting.and_then(wish).is_some() { kept.map_or(Onward::AsIs, Onward::Again) } else { Onward::AsIs },
            _ if let Some(target) = kept => Onward::Again(target),
            Some(target) if format == Format::Mp4 => Onward::Again(target),
            None if format == Format::Mp4 => Onward::AsIs,
            _ => Onward::Never,
        }
    }
}

fn shape(track: &Track, format: Format, options: &Options) -> Result<Shape, String> {
    if remake::want(track, format, options) == Want::Make {
        return remake::shape(track);
    }
    match format.target(track, options) {
        // What is to be converted is accepted by the decoder as it is.
        Some(target) => Ok(Shape::recoded(track, target)),
        None => Shape::new(track, format),
    }
}

/// Profile, sample rate and channels in AAC, the way they are stated before each frame.
type Setting = (u8, u32, u8);

/// What applies in the first whole frame.
fn setting(data: &[u8]) -> Option<Setting> {
    let one = frame(data).filter(|f| f.codec == Codec::Aac && f.size <= data.len() && data.get(f.size).is_none_or(|next| *next == 0xff))?;
    Some((data[2] >> 6, one.rate, (data[2] & 1) << 2 | data[3] >> 6))
}

/// The sample rate and the channels, if the encoder can do the same.
fn wish((profile, rate, channels): Setting) -> Option<(u32, usize)> {
    (profile == 1 && matches!(channels, 1 | 2)).then_some((rate, channels.into()))
}

/// The sounds in the source, in the order they are counted.
pub fn sounds(tracks: &[Track]) -> Vec<u32> {
    tracks.iter().filter(|t| decoder::can_play(t.codec)).map(|t| t.id).collect()
}

/// Only the sounds that someone has chosen.
fn chosen(tracks: &mut Vec<Track>, options: &Options) {
    let all = sounds(tracks);
    let wanted = |id: u32| options.sounds.is_empty() || options.sounds.iter().any(|n| all.get(*n) == Some(&id));
    tracks.retain(|t| !all.contains(&t.id) || wanted(t.id));
}

/// The first of the chosen ones that lies separately in a playlist. Only one such is fetched.
pub fn first_apart(sounds: &[u32], options: &Options) -> Option<u32> {
    options.sounds.iter().filter_map(|n| sounds.get(*n).copied()).find(|id| lane_of(*id).is_some())
}

/// Is there anything here that can be saved?
pub fn worth(tracks: &[Track], format: Format, options: &Options) -> bool {
    let wanted = |t: &Track| match format {
        Format::Vtt => !t.codec.is_video(),
        Format::Wav => decoder::can_play(t.codec),
        _ => t.codec.is_video() || decoder::can_play(t.codec),
    };
    let mut tracks = tracks.to_vec();
    chosen(&mut tracks, options);
    tracks.iter().any(|t| wanted(t) && shape(t, format, options).is_ok())
}
