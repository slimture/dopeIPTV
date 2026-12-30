//! The sound thread. It sets the clock, so the picture follows the sound.
use super::feed::{Feed, Gap, Stop};
use super::locked::Ear;
use super::pulse::{Event, SETTLE};
use super::sealed::{Halt, Voice};
use super::trim::Trim;
use super::{OpenSink, SECOND, Shared, Timed, ticks};
use crate::audio::decoder::{Decoder, Sound};
use crate::audio::effects::ramp;
use crate::audio::mix::Joint;
use crate::audio::mp2::Format;
use crate::audio::passthrough::{Burst, Kind, Kinds, Line, Packer, Unsuited};
use crate::audio::stretch::Stretch;
use crate::demux::{AudioInfo, Codec, Packet};
use crate::net::Cause;
use crate::protect::widevine::Seal;
use std::collections::VecDeque;
use std::sync::Arc;
use std::time::{Duration, Instant};

/// Gaps smaller than this are not noticed and are left alone.
const SLACK: i64 = SECOND / 50;
/// Larger than this is a jump in the stream, not a gap.
const LEAP: i64 = SECOND;
/// This much silence at a time, so that a change of sound is noticed.
const PIECE: i64 = SECOND / 4;
/// This much at a time while waiting to learn whether the picture is missing at the same place.
const STEP: i64 = SECOND / 20;
/// It is silent this long while waiting to learn whether the picture continues.
const UNSURE: i64 = 3 * SECOND / 2;
/// The sound waits this long for the first picture.
const PICTURE_PATIENCE: Duration = Duration::from_millis(1500);
/// And this long for a picture that is fetched after the sound.
const COMING_PATIENCE: Duration = Duration::from_secs(10);
/// Refilling after a stall may take this much longer, counted from when data arrives.
const REFILL_PATIENCE: Duration = Duration::from_secs(1);
/// The sound can come this long after the picture in the same burst.
const ALONE_PATIENCE: Duration = Duration::from_millis(300);
/// If sound and picture differ by more than this after a break, the sound has to wait for
/// the picture, unless it is so much that the times belong to different things.
const APART: i64 = SECOND / 10;
const MOST_APART: i64 = 6 * SECOND;

/// At most this much is caught up during a stall when the sound is passed through untouched.
const UNTOUCHED_REFILL: f64 = 2.0;

struct Out<'a> {
    shared: &'a Shared,
    feed: &'a Feed,
    /// Gaps not yet reported, and when something was last reported.
    gaps: Vec<Gap>,
    told: Option<Instant>,
    format: Option<Format>,
    /// The time of the next sample.
    next: Option<i64>,
    paused: bool,
    epoch: u64,
    /// Nothing is played yet: sound before the start is discarded, however much it is.
    catching_up: bool,
    stretch: Stretch,
    speed: f64,
    joint: Joint,
    heard: Heard,
    /// The sound is to start this much later than the picture.
    late: i64,
    /// Everything just stood still this long without data, and it applies up to here in the stream.
    waited: Option<(i64, i64)>,
    /// The next frame is the first in a song, and starts exactly where the previous one ended.
    joining: bool,
    /// The latest was made this many times louder, so that songs sound equally loud.
    even: Option<f32>,
    /// What the audio device is open for, when the sound is passed through untouched.
    line: Option<Line>,
    /// What was last said about it, and for which channel.
    way: Option<(u64, Kind, Option<String>)>,
    ear: Ear,
    /// The sound is in a format that does not work.
    refused: bool,
}

/// The way from the stream to the audio device.
enum Way {
    Decode(Box<Decoder>),
    Pass(Packer),
}

/// The stream being played, from when it starts until it is drained.
struct Stream {
    codec: Codec,
    private: Arc<[u8]>,
    way: Way,
    /// The system's decoder, when only that can decrypt the sound. Then `way` is what it delivers.
    voice: Option<Voice>,
    /// The latest that was passed through untouched.
    kind: Kind,
    /// What the stream cannot be sent as.
    unsuited: Kinds,
    fed: u64,
    /// This many frames came out whole and broken from the latest packet.
    good: usize,
    bad: usize,
    /// Times waiting for a frame, and from which byte they apply.
    times: VecDeque<(u64, i64)>,
    expected: Option<i64>,
    trim: Trim,
}

impl Stream {
    fn new(codec: Codec, private: Arc<[u8]>) -> Result<Self, String> {
        let way = Way::Decode(Box::new(Decoder::new(codec, &private)?));
        Ok(Self { codec, private, way, voice: None, kind: Kind::Ac3, unsuited: Kinds::default(), fed: 0, good: 0, bad: 0, times: VecDeque::new(), expected: None, trim: Trim::default() })
    }

    fn sealed(format: &super::Format, info: Option<AudioInfo>, seal: &Seal) -> Result<Self, String> {
        Ok(Self {
            codec: format.0, private: format.1.clone(), way: Way::Decode(Box::new(Decoder::finished())), voice: Some(Voice::new(format, info, &seal.vault)?), kind: Kind::Ac3,
            unsuited: Kinds::default(), fed: 0, good: 0, bad: 0, times: VecDeque::new(), expected: None, trim: Trim::default(),
        })
    }

    fn push(&mut self, time: Option<i64>, packet: &Packet) {
        if packet.discontinuity {
            match &mut self.way {
                Way::Decode(decoder) => decoder.reset(),
                Way::Pass(packer) => packer.reset(),
            }
            self.voice.iter().for_each(Voice::flush);
            self.times.clear();
            self.expected = None;
        }
        self.times.extend(time.map(|time| (self.fed, time)));
        self.trim.push(self.fed, packet.trim_start, packet.trim_end);
        if let (Some(voice), Some(seal)) = (&mut self.voice, &packet.seal) {
            voice.push(packet, seal, time, self.fed);
            self.fed += packet.data.len() as u64;
            return;
        }
        self.fed += packet.data.len() as u64;
        match &mut self.way {
            Way::Decode(decoder) => decoder.push(&packet.data),
            Way::Pass(packer) => packer.push(&packet.data),
        }
    }

    /// The time of the frame that started at a byte, and is this long.
    fn time(&mut self, position: u64, length: i64) -> Option<i64> {
        while self.times.front().is_some_and(|t| t.0 <= position) {
            self.expected = self.times.pop_front().map(|t| t.1);
        }
        let time = self.expected?;
        self.expected = Some(time + length);
        Some(time)
    }

    /// Changes way at a byte. `rest` is what has been fed in from there on.
    fn turn(&mut self, allowed: Kinds, position: u64, rest: &[u8]) {
        let packer = if allowed.suits(self.codec) { Packer::new(self.codec, allowed) } else { None };
        self.way = match (packer, Decoder::new(self.codec, &self.private)) {
            (Some(packer), _) => Way::Pass(packer),
            (None, Ok(decoder)) => Way::Decode(Box::new(decoder)),
            (None, Err(_)) => return, // It worked when the stream started.
        };
        self.fed = rest.len() as u64;
        self.times.iter_mut().for_each(|t| t.0 = t.0.saturating_sub(position).min(self.fed));
        self.trim.turn(position, self.fed);
        match &mut self.way {
            Way::Decode(decoder) => decoder.push(rest),
            Way::Pass(packer) => packer.push(rest),
        }
    }
}

/// Which time in the stream is heard, when the audio device has some left to play.
#[derive(Default)]
struct Heard {
    /// Seconds handed to the audio device, how far they reach in the stream, and the speed up
    /// to then.
    marks: VecDeque<(f64, f64, f64)>,
    written: f64,
}

impl Heard {
    /// Sound from one time to another has been handed over, and takes this many seconds.
    fn wrote(&mut self, from: f64, to: f64, seconds: f64, speed: f64) {
        if self.marks.back().is_none_or(|last| (last.1 - from).abs() > 1.0) {
            self.marks.push_back((self.written, from, speed));
        }
        self.written += seconds;
        self.marks.push_back((self.written, to, speed));
    }

    /// And how fast it goes right there: a new speed is not heard at once.
    fn at(&mut self, delay: f64) -> Option<(f64, f64)> {
        let now = self.written - delay;
        while self.marks.get(1).is_some_and(|next| next.0 <= now) {
            self.marks.pop_front();
        }
        let first = *self.marks.front()?;
        let rate = match self.marks.get(1) {
            Some(next) if now > first.0 => (next.1 - first.1) / (next.0 - first.0),
            _ => ticks(1.0),
        };
        Some((first.1 + (now - first.0) * rate, self.marks.get(1).unwrap_or(&first).2))
    }
}

/// The player is closing, or someone seeked.
struct Interrupted;

/// That the audio device ran dry is reported at most this often.
const REPEAT: Duration = Duration::from_secs(5);

pub fn play(shared: &Shared, open: OpenSink) {
    let feed = Feed::new();
    std::thread::scope(|scope| {
        scope.spawn(|| feed.run(open, || shared.wanted(), &shared.scope));
        let _stop = Stop(&feed);
        decode(shared, &feed);
    });
}

fn decode(shared: &Shared, feed: &Feed) {
    let usual = Format { rate: 48_000, channels: 2 };
    let mut out = Out {
        shared, feed, gaps: Vec::new(), told: None, format: None, next: None, paused: false, epoch: 0, catching_up: true,
        stretch: Stretch::new(usual), speed: 1.0, joint: Joint::default(), heard: Heard::default(), late: 0, joining: false, even: None, line: None, way: None, ear: Ear::default(), refused: false, waited: None,
    };
    loop {
        let finished = out.play().is_ok();
        let mut state = shared.lock();
        if finished && state.sound_epoch == out.epoch {
            state.audio_done = !state.more_sound();
            if state.audio_done && state.paused {
                shared.wake();
            }
            out.feed.excuse();
            shared.changed.notify_all();
        }
        while !state.quit && state.sound_epoch == out.epoch && !state.more_sound() {
            state = shared.wait(state);
        }
        if state.quit {
            return;
        }
        if state.sound_epoch == out.epoch {
            state.audio_done = false;
            continue; // The next song, which is spliced onto what has been played.
        }
        out.epoch = state.sound_epoch;
        drop(state);
        out.next = None;
        out.catching_up = true;
        out.waited = None;
        out.stretch.clear();
        out.joint.clear();
        out.heard = Heard::default();
        (out.even, out.joining) = (None, false);
        out.feed.flush();
        shared.tape().clear();
    }
}

fn length(samples: usize, format: Format) -> i64 {
    (samples / format.channels) as i64 * SECOND / i64::from(format.rate)
}

/// After a break the sound often starts long before the first whole picture. Then what is
/// in between is discarded, because otherwise the picture stands still for another while.
/// False when the picture has not arrived yet.
fn meet(state: &mut super::State) -> bool {
    let apart = state.apart_by();
    let super::State { audio, audio_bytes, begins, video, .. } = state;
    let Some(from) = audio.front().and_then(|p| p.time) else { return true };
    if !audio.iter().any(|p| p.fresh) {
        return true;
    }
    if video.iter().any(|p| p.fresh) {
        return false;
    }
    let Some(picture) = begins.map(|time| time - apart).filter(|time| time + SECOND >= from) else { return false };
    if picture - from <= APART || picture - from > MOST_APART {
        return true;
    }
    while audio.get(1).and_then(|p| p.time).is_some_and(|time| time <= picture) {
        let Some(gone) = audio.pop_front() else { break };
        *audio_bytes -= gone.item.data.len();
        if let Some(first) = audio.front_mut() {
            first.fresh |= gone.fresh;
            first.item.discontinuity = true;
        }
    }
    true
}

/// The next piece, None when everything is read, and an error when the player is closing.
fn next_packet(out: &mut Out) -> Result<Option<Timed<Packet>>, Interrupted> {
    let shared = out.shared;
    let mut state = shared.lock();
    // It ran out, and when something then came again.
    let mut empty = false;
    let mut coming: Option<Instant> = None;
    // The picture has been piling up without sound since then.
    let mut alone: Option<Instant> = None;
    // The picture runs by itself, and the sound has to join in where it is.
    let mut left_behind = false;
    loop {
        if state.quit || state.sound_epoch != out.epoch {
            return Err(Interrupted);
        }
        state.alone = left_behind;
        if left_behind {
            state.drop_heard(Instant::now());
        }
        let mut reserve = state.pulse.refill(Instant::now());
        if state.untouched {
            // The speed cannot be changed, so what is otherwise added slowly is taken during the stall.
            reserve = reserve.max(state.distance.value().min(UNTOUCHED_REFILL));
        }
        let met = !empty || !state.has_video || state.video_done || meet(&mut state);
        let refill = ticks(reserve) as i64;
        let span = match (state.audio.front(), state.audio.back()) {
            (Some(a), Some(b)) => b.time.zip(a.time).map_or(refill, |(b, a)| b - a),
            _ => -1,
        };
        if empty && span >= 0 {
            coming.get_or_insert_with(Instant::now);
        }
        let waited = |since: Instant| since.elapsed() > REFILL_PATIENCE + Duration::from_secs_f64(reserve * if reserve > 4.0 { 1.5 } else { 1.0 });
        let settled = coming.is_some_and(|since| since.elapsed() >= SETTLE);
        // If the picture runs by itself and the sound belongs to later, the reserve is already there: it is
        // silent until then.
        let later = left_behind && state.audio.front().and_then(|p| p.time).zip(state.clock.now(Instant::now())).is_some_and(|(time, now)| time as f64 - now > LEAP as f64);
        let ready = if empty { settled && met && span >= refill || later || coming.is_some_and(waited) } else { span >= 0 };
        if ready || state.read {
            state.alone = false;
            let mut packet = state.audio.pop_front();
            if let Some(packet) = &mut packet {
                state.audio_bytes -= packet.item.data.len();
                if left_behind && let Some(now) = state.clock.now(Instant::now()) {
                    packet.item.discontinuity = true;
                    (out.next, out.catching_up) = (Some(now as i64), true);
                }
            }
            if let Some(packet) = &packet {
                if empty && !left_behind && let Some((since, time)) = state.stalled.zip(packet.time) {
                    out.waited = Some((ticks(since.elapsed().as_secs_f64()) as i64, time + SECOND));
                }
                state.resume(span.max(0) as f64 / SECOND as f64, Instant::now());
            }
            drop(state);
            shared.changed.notify_all();
            return Ok(packet);
        }
        // Nothing left to play and nothing to fetch: stand still until more
        // comes, unless the picture is piling up, in which case it runs by itself.
        if out.next.is_some() && !empty && !state.paused {
            drop(state);
            let left = out.feed.delay();
            state = shared.lock();
            if left > 0.0 && state.audio.is_empty() {
                state = shared.wait_for(state, Duration::from_secs_f64(left.min(0.02)));
                continue;
            }
            if state.audio.is_empty() && !state.read {
                left_behind = state.sound_missing();
                if !left_behind {
                    state.stall(Instant::now());
                }
                empty = true;
                out.feed.excuse();
            }
            continue;
        }
        // If the sound has come it is only waiting for its reserve, and the picture with it.
        if !empty || state.paused || !state.audio.is_empty() || !state.sound_missing() {
            alone = None;
        } else if alone.get_or_insert_with(Instant::now).elapsed() > ALONE_PATIENCE {
            let now = Instant::now();
            state.clock.go(now);
            let reserve = state.fronts[0].zip(state.clock.now(now)).map_or(0.0, |(front, now)| (front as f64 - now).max(0.0) / SECOND as f64);
            state.resume(reserve, now);
            left_behind = true;
        }
        state = shared.wait_for(state, Duration::from_millis(20));
    }
}

impl Out<'_> {
    /// Plays everything there is.
    fn play(&mut self) -> Result<(), Interrupted> {
        let mut stream: Option<Stream> = None;
        let mut playing: Option<super::Format> = None;
        self.ear.restart();
        self.refused = false;
        loop {
            let Some(packet) = next_packet(self)? else { break };
            if packet.begins || packet.format != playing && playing.is_some() {
                self.ear.restart();
            }
            let state = self.shared.lock();
            let next = state.audio.iter().map(|p| &p.item);
            if self.ear.is_shut(packet.format.as_ref().map(|f| f.0), &packet.item, next, state.locks.1.is_some() && packet.item.seal.is_none()) {
                drop(state);
                self.finish(&mut stream)?;
                playing = None;
                self.hush(&packet)?;
                continue;
            }
            drop(state);
            // The format can change in the middle of a broadcast.
            if packet.begins || packet.format != playing || stream.as_ref().is_some_and(|s| s.trim.ends() && packet.item.trim_end == 0 || s.voice.is_some() != packet.item.seal.is_some()) {
                self.finish(&mut stream)?;
                self.joining |= packet.begins;
                let info = self.shared.lock().tracks.iter().find(|t| t.id == packet.item.track).and_then(|t| t.audio);
                stream = match packet.format.as_ref().map(|format| match &packet.item.seal {
                    Some(seal) => Stream::sealed(format, info, seal),
                    None => Stream::new(format.0, format.1.clone()),
                }) {
                    Some(Ok(stream)) => {
                        self.refused = false;
                        // An error in the previous track does not apply to the new one.
                        let mut state = self.shared.lock();
                        if state.error.as_deref().is_some_and(|told| told.starts_with("Sound: ")) {
                            (state.error, state.cause) = (None, None);
                        }
                        drop(state);
                        Some(stream)
                    }
                    Some(Err(error)) => {
                        self.refused = true;
                        let mut state = self.shared.lock();
                        (state.error, state.cause) = (Some(format!("Sound: {error}")), Some(Cause::Format));
                        None
                    }
                    None => None,
                };
                playing = packet.format.clone();
            }
            if let (Some(sealed), Some(seal)) = (&mut stream, &packet.item.seal)
                && let Some(halt) = self.admit(sealed, seal)?
            {
                stream = None;
                self.refused = true;
                let mut state = self.shared.lock();
                // The same license often applies to the picture, and then that is the one to mention.
                if state.error.is_none() {
                    (state.error, state.cause) = (Some(format!("Sound: {}", halt.text)), Some(halt.cause));
                }
            }
            if let Some(stream) = &mut stream {
                self.steer(stream);
                stream.push(packet.time, &packet.item);
                (stream.good, stream.bad) = (0, 0);
                while self.next_sound(stream, false)? {}
                if stream.voice.is_none() {
                    self.ear.hears(self.shared, &packet.item, (stream.good, stream.bad));
                }
            }
        }
        self.finish(&mut stream)?;
        self.drain()?;
        // Neither picture nor sound: then this is no ordinary end.
        let mut state = self.shared.lock();
        state.gave_up |= self.refused && !state.has_video;
        drop(state);
        // The last part is to be heard before everything is over.
        while self.feed.delay() > 0.0 && !self.shared.lock().more_sound() {
            self.hold()?;
            std::thread::sleep(Duration::from_millis(5));
        }
        Ok(())
    }

    /// Waits until the system's decoder can take the next packet, and plays what gets ready
    /// meanwhile. Says why when it never works.
    fn admit(&mut self, stream: &mut Stream, seal: &Seal) -> Result<Option<Halt>, Interrupted> {
        loop {
            self.steer(stream);
            while self.next_sound(stream, false)? {}
            match stream.voice.as_mut().map(|voice| voice.ready(seal)) {
                None | Some(Ok(true)) => return Ok(None),
                Some(Err(halt)) => return Ok(Some(halt)),
                Some(Ok(false)) => {}
            }
            self.shared.changed.notify_all(); // A new license may need to be fetched.
            self.hold()?;
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    /// Silence for as long as the packet would have been heard, so that the picture moves on.
    fn hush(&mut self, packet: &Timed<Packet>) -> Result<(), Interrupted> {
        self.ear.hush(self.shared);
        let Some(time) = packet.time else { return Ok(()) };
        let format = self.format.unwrap_or(Format { rate: 48_000, channels: 2 });
        let length = packet.item.duration.unwrap_or(0).min(SECOND as u64) * u64::from(format.rate) / SECOND as u64;
        self.frame(format, time, vec![0.0; length as usize * format.channels])
    }

    /// The last out of the stream.
    fn finish(&mut self, stream: &mut Option<Stream>) -> Result<(), Interrupted> {
        let Some(mut stream) = stream.take() else { return Ok(()) };
        self.steer(&mut stream);
        while stream.voice.as_mut().is_some_and(|voice| !voice.finish()) {
            while self.next_sound(&mut stream, false)? {}
            self.hold()?;
            std::thread::sleep(Duration::from_millis(5));
        }
        while self.next_sound(&mut stream, true)? {}
        for (format, time, pcm) in stream.trim.finish() {
            self.frame(format, time, pcm)?;
        }
        Ok(())
    }

    /// Chooses whether the sound is decoded or passed through untouched, as it is set right now.
    fn steer(&mut self, stream: &mut Stream) {
        let settings = self.feed.settings();
        let normal = self.shared.lock().speed.0 == 1.0;
        // Untouched sound has only one speed.
        let allowed = if normal && stream.voice.is_none() { settings.passthrough.without(stream.unsuited) } else { Kinds::default() };
        let passes = allowed.suits(stream.codec);
        self.shared.lock().untouched = passes;
        let position = match &mut stream.way {
            Way::Decode(decoder) => {
                decoder.set(settings);
                if !passes {
                    return;
                }
                // What the decoder has half finished becomes a short silence.
                stream.fed
            }
            Way::Pass(packer) => {
                packer.allowed = allowed;
                if passes {
                    return;
                }
                if !normal {
                    self.tell(stream.kind, Some("the speed has been changed".into()));
                }
                stream.fed.saturating_sub(packer.rest().len() as u64)
            }
        };
        let rest = if let Way::Pass(packer) = &stream.way { packer.rest() } else { Vec::new() };
        stream.turn(allowed, position, &rest);
        if let Way::Decode(decoder) = &mut stream.way {
            decoder.set(settings);
        }
    }

    /// Plays the next frame. False when more data is needed.
    fn next_sound(&mut self, stream: &mut Stream, end: bool) -> Result<bool, Interrupted> {
        let packer = match &mut stream.way {
            Way::Pass(packer) => packer,
            Way::Decode(decoder) => {
                while let Some(sound) = stream.voice.as_ref().and_then(Voice::sound) {
                    decoder.ready(sound.tag.unwrap_or(stream.fed), Format { rate: sound.rate, channels: sound.channels }, sound.pcm);
                }
                let before = decoder.damaged();
                let Some(sound) = decoder.next_frame(end) else { return Ok(false) };
                if sound.is_ok() && decoder.damaged() == before { stream.good += 1 } else { stream.bad += 1 }
                match sound {
                    Ok(Sound { format, position, mut pcm }) => {
                        stream.trim.start(position, format, &mut pcm);
                        let time = stream.time(position, length(pcm.len(), format));
                        if let Some(time) = time.filter(|_| !pcm.is_empty()) {
                            for (format, time, pcm) in stream.trim.hold((format, time, pcm)) {
                                self.frame(format, time, pcm)?;
                            }
                        }
                    }
                    Err(error) => {
                        self.shared.lock().error = Some(format!("Sound: {error}"));
                        stream.expected = None;
                    }
                }
                return Ok(true);
            }
        };
        let Some(burst) = packer.next_burst(end) else { return Ok(false) };
        let (position, rest) = match burst {
            Ok(burst) => {
                stream.good += 1;
                stream.kind = burst.line.kind;
                match self.open(burst.line)? {
                    Ok(()) => {
                        self.tell(burst.line.kind, None);
                        let early = stream.trim.early(burst.position);
                        let length = ticks(burst.line.seconds(burst.data.len())) as i64;
                        if let Some(time) = stream.time(burst.position, length - early) {
                            self.burst(time - early, &burst)?;
                        }
                        return Ok(true);
                    }
                    Err(why) => self.tell(burst.line.kind, Some(why)),
                }
                (burst.position, [burst.raw, packer.rest()].concat())
            }
            Err(Unsuited) => {
                stream.unsuited = packer.allowed;
                self.tell(stream.kind, Some("the stream has something that does not fit on the wire".into()));
                (packer.from(), packer.rest())
            }
        };
        // The same sound once more, in the way that is left.
        let left = self.feed.settings().passthrough.without(stream.unsuited);
        stream.turn(left, position, &rest);
        self.steer(stream);
        Ok(true)
    }

    /// Makes sure the audio device is open for untouched sound, or says why it does not work.
    fn open(&mut self, line: Line) -> Result<Result<(), String>, Interrupted> {
        if self.line == Some(line) && self.feed.takes(line) {
            return Ok(Ok(()));
        }
        self.drain()?;
        (self.format, self.line) = (None, None);
        self.feed.ask(line);
        let answer = loop {
            if let Some(answer) = self.feed.answer(line) {
                break answer;
            }
            self.hold()?;
        };
        self.line = answer.is_ok().then_some(line);
        self.joint.clear();
        Ok(answer)
    }

    /// Writes to the log how the sound gets through, once for each channel.
    fn tell(&mut self, kind: Kind, why: Option<String>) {
        let mut state = self.shared.lock();
        let news = (state.input, kind, why);
        if self.way.as_ref() != Some(&news) {
            state.journal.add(Event::Passthrough { kind, why: news.2.clone() }, Instant::now());
            self.way = Some(news);
        }
    }

    /// Like `frame`, for a burst that is passed through untouched. It cannot be split, faded or stretched.
    fn burst(&mut self, time: i64, burst: &Burst) -> Result<(), Interrupted> {
        self.join(time);
        let line = burst.line;
        let Some(next) = self.reach(Some(line), time)? else { return Ok(()) };
        let gap = time - next;
        if gap > SLACK && (gap <= LEAP || self.catching_up && gap <= LEAP + self.late) {
            self.silence(Some(line), next, gap)?;
        } else if gap < -SLACK && (gap >= -LEAP || self.catching_up) {
            self.next.get_or_insert(next);
            return Ok(());
        }
        self.write_raw(line, time, &burst.data)
    }

    /// The sound has reached this far when what starts at `time` is to be played. If it is far there, it is
    /// silent as long as the picture moves on, and the rest is a jump for both. Nothing when
    /// the sound is no longer needed.
    fn reach(&mut self, line: Option<Line>, time: i64) -> Result<Option<i64>, Interrupted> {
        let mut next = match self.next {
            Some(next) => self.repay(line, next, time)?,
            None => self.start(time)?,
        };
        let mut unsure = 0;
        while time - next > LEAP {
            let state = self.shared.lock();
            if state.quit || state.sound_epoch != self.epoch {
                return Err(Interrupted);
            }
            // Someone has switched to a sound that is already here.
            if state.audio.front().and_then(|p| p.time).is_some_and(|t| t < time - LEAP) {
                return Ok(None);
            }
            let (to, over) = state.picture_reaches(next);
            drop(state);
            let length = if to > next || time - to <= LEAP {
                unsure = 0;
                if time - to <= LEAP { PIECE } else { PIECE.min(to - next) }
            } else if over || unsure >= UNSURE {
                break;
            } else {
                unsure += PIECE;
                PIECE
            };
            self.silence(line, next, length)?;
            next = self.next.unwrap_or(next + length);
        }
        Ok(Some(next))
    }

    /// If a piece of the broadcast is missing because it was lost on the way, we have already stood still
    /// that long. Then it is skipped, otherwise the picture stands still once more and the channel falls
    /// behind.
    fn repay(&mut self, line: Option<Line>, mut next: i64, time: i64) -> Result<i64, Interrupted> {
        let Some((waited, until)) = self.waited else { return Ok(next) };
        if time - next <= SLACK {
            self.waited = self.waited.filter(|_| time < until);
            return Ok(next);
        }
        self.waited = None;
        while next < until && time - next > SLACK {
            let hole = self.shared.lock().picture_hole(next, time);
            let from = hole.map_or(next + STEP, |hole| hole.0).clamp(next, time);
            // The picture that exists before the piece is to be shown. If it comes after the sound we do not yet
            // know where the piece was.
            if from > next {
                self.silence(line, next, from - next)?;
                next = from;
            }
            if let Some((_, to)) = hole {
                return Ok(next + (to.min(time) - next).clamp(0, waited));
            }
        }
        Ok(next)
    }

    /// This long a silence, to the audio device as it is opened.
    fn silence(&mut self, line: Option<Line>, from: i64, length: i64) -> Result<(), Interrupted> {
        if let Some(line) = line {
            let frames = (length * i64::from(line.format.rate) / SECOND).max(1) as usize;
            return self.write_raw(line, from, &vec![0; frames * line.frame()]);
        }
        let Some(format) = self.format else { return Ok(()) };
        let mut hush = vec![0.0; (length * i64::from(format.rate) / SECOND).max(1) as usize * format.channels];
        self.joint.run(format.channels, format.rate, true, &mut hush);
        self.write(format, from, &hush)
    }

    fn write_raw(&mut self, line: Line, time: i64, data: &[u8]) -> Result<(), Interrupted> {
        let mut at = time as f64;
        for part in data.chunks(line.frame() * line.format.rate as usize / 40) {
            self.hold()?;
            let seconds = line.seconds(part.len());
            self.feed.write_raw(line, part);
            (self.speed, self.even) = (1.0, None);
            self.sent(at, at + ticks(seconds), seconds);
            at += ticks(seconds);
        }
        self.next = Some(at as i64);
        self.catching_up = false;
        Ok(())
    }

    /// Splices a new song onto the previous one, if it is one that starts now.
    fn join(&mut self, time: i64) {
        if std::mem::take(&mut self.joining) && self.next.is_some() {
            self.next = Some(time);
        }
    }

    /// Plays a frame at the right place in time.
    fn frame(&mut self, format: Format, time: i64, mut pcm: Vec<f32>) -> Result<(), Interrupted> {
        if self.format != Some(format) {
            self.drain()?;
            self.format = Some(format);
            self.stretch = Stretch::new(format);
        }
        self.join(time);
        let before = self.next;
        let Some(next) = self.reach(None, time)? else { return Ok(()) };
        let gap = time - next;
        let samples = |time: i64| (time * i64::from(format.rate) / SECOND) as usize * format.channels;
        let mut skip = 0;
        // Silence and what is skipped are spliced smoothly.
        let mut cut = before != Some(next);
        if gap > SLACK && (gap <= LEAP || self.catching_up && gap <= LEAP + self.late) {
            self.silence(None, next, gap)?;
            cut = true;
        } else if gap < -SLACK && (gap >= -LEAP || self.catching_up) {
            skip = samples(-gap);
            if skip >= pcm.len() {
                self.next.get_or_insert(next);
                return Ok(());
            }
            cut = true;
        }
        self.joint.run(format.channels, format.rate, cut, &mut pcm[skip..]);
        self.write(format, time + length(skip, format), &pcm[skip..])
    }

    /// Where the sound starts: at the first picture, if it comes in time.
    fn start(&mut self, time: i64) -> Result<i64, Interrupted> {
        let since = Instant::now();
        let mut holding = None;
        let mut state = self.shared.lock();
        loop {
            if state.quit || state.sound_epoch != self.epoch {
                return Err(Interrupted);
            }
            // As long as there is picture to decode, the first may be on its way.
            let waiting = state.has_video
                && !state.video_done
                && (since.elapsed() < PICTURE_PATIENCE || state.from.is_some() && !state.video.is_empty());
            let coming = state.awaits_picture && !state.read && since.elapsed() < COMING_PATIENCE;
            if state.origin.is_some() || !waiting && !coming {
                let from = state.origin.or(state.from).unwrap_or(time);
                // The picture may have run a bit by itself, if the sound starts late.
                let now = state.clock.now(Instant::now()).map(|now| now as i64).filter(|now| state.has_video && *now < time);
                let from = now.map_or(from, |now| now.max(from));
                // First a small reserve. A fast server has already given it.
                let begun = *holding.get_or_insert_with(Instant::now);
                let reserve = state.first_reserve();
                let here = state.fronts[1].is_none_or(|front| (front - from) as f64 >= ticks(reserve));
                if here || begun.elapsed().as_secs_f64() > reserve + 0.3 || state.sound_missing() {
                    self.late = state.apart_by().max(0);
                    return Ok(from);
                }
                state.silent_since = state.silent_since.map(|_| Instant::now());
            }
            state = self.shared.wait_for(state, Duration::from_millis(20));
        }
    }

    fn write(&mut self, format: Format, time: i64, samples: &[f32]) -> Result<(), Interrupted> {
        // In small pieces, so that pause and clock keep up.
        let mut at = time;
        for part in samples.chunks(1024 * format.channels) {
            self.hold()?;
            let mut played = Vec::with_capacity(part.len());
            let from = at as f64 - ticks(self.stretch.held());
            let state = self.shared.lock();
            self.speed = state.rate();
            let even = state.evenness(at);
            drop(state);
            self.stretch.set_speed(self.speed);
            let before = self.even.replace(even).unwrap_or(even);
            if (before, even) == (1.0, 1.0) {
                self.stretch.push(part, &mut played);
            } else {
                let mut part = part.to_vec();
                ramp(&mut part, format.channels, before, even);
                self.stretch.push(&part, &mut played);
            }
            at += length(part.len(), format);
            self.emit(format, &played, from, at as f64 - ticks(self.stretch.held()));
        }
        self.next = Some(time + length(samples.len(), format));
        self.catching_up = false;
        Ok(())
    }

    /// What the time stretching has left.
    fn drain(&mut self) -> Result<(), Interrupted> {
        let (Some(format), Some(next)) = (self.format, self.next) else { return Ok(()) };
        let (mut played, from) = (Vec::new(), next as f64 - ticks(self.stretch.held()));
        self.stretch.finish(&mut played);
        if !played.is_empty() {
            self.hold()?;
            self.emit(format, &played, from, next as f64);
        }
        Ok(())
    }

    /// To the audio device. The sound is from one time to another.
    fn emit(&mut self, format: Format, samples: &[f32], from: f64, to: f64) {
        self.line = None;
        self.feed.write(format, samples);
        self.shared.tape().put(format.rate, format.channels, samples, from, to);
        self.sent(from, to, (samples.len() / format.channels) as f64 / f64::from(format.rate));
    }

    /// This many seconds have been handed over, from one time to another. Sets the clock.
    fn sent(&mut self, from: f64, to: f64, seconds: f64) {
        self.heard.wrote(from, to, seconds, self.speed);
        let heard = if self.feed.started() { self.heard.at(self.feed.delay()) } else { None };
        let (error, gaps) = self.feed.news();
        self.gaps.extend(gaps);
        let mut state = self.shared.lock();
        if let Some(error) = error {
            state.error = Some(format!("The sound can't be played: {error}"));
        }
        if let Some(last) = self.gaps.last().filter(|_| self.told.is_none_or(|told| told.elapsed() > REPEAT)) {
            let stored = match (state.audio.front().and_then(|p| p.time), state.audio.back().and_then(|p| p.time)) {
                (Some(a), Some(b)) => (b - a).max(0) as f64 / SECOND as f64,
                _ => 0.0,
            };
            let length = self.gaps.iter().map(|g| g.length).sum();
            let event = Event::Silent { times: self.gaps.len(), length, ready: last.ready, stored, margin: last.margin };
            state.journal.add(event, Instant::now());
            self.gaps.clear();
            self.told = Some(Instant::now());
        }
        if !state.paused && state.sound_epoch == self.epoch && let Some((heard, rate)) = heard {
            let now = Instant::now();
            let before = state.time(now).filter(|_| !state.clock.is_stopped());
            state.clock.correct(heard, now);
            if state.leapt(before, now) {
                self.shared.changed.notify_all(); // The decoder has room again.
            }
            state.measured.heard(heard, now);
            state.clock.set_rate(rate, now);
            state.silent_since = None;
            state.cross(now);
        }
    }

    /// Stands still as long as it is paused, or there is already enough finished sound.
    fn hold(&mut self) -> Result<(), Interrupted> {
        loop {
            let state = self.shared.lock();
            if state.quit || state.sound_epoch != self.epoch {
                return Err(Interrupted);
            }
            if state.paused != self.paused {
                self.paused = state.paused;
                self.feed.pause(self.paused);
            }
            if !self.paused {
                drop(state);
                if self.feed.has_room() {
                    return Ok(());
                }
                continue;
            }
            drop(self.shared.wait_for(state, Duration::from_millis(100)));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ljudet_moter_bilden_efter_ett_brott() {
        let state = |fresh: bool, begins: Option<i64>| {
            let audio = (0..100).map(|n| {
                let item = Packet { data: vec![0; 10], ..Packet::default() };
                Timed { time: Some(n * SECOND / 25), item, fresh: fresh && n == 0, begins: false, format: None }
            });
            super::super::State { audio: audio.collect(), audio_bytes: 1000, begins, ..Default::default() }
        };
        let left = |state: &super::super::State| (state.audio.len(), state.audio_bytes, state.audio.front().unwrap().time);
        // No break: everything is played, wherever the picture is.
        let mut s = state(false, Some(2 * SECOND));
        assert!(meet(&mut s) && left(&s) == (100, 1000, Some(0)));
        // The first whole picture comes two seconds in, and then the sound starts there.
        let mut s = state(true, None);
        assert!(!meet(&mut s), "bilden är inte framme");
        s.begins = Some(2 * SECOND);
        assert!(meet(&mut s) && left(&s) == (50, 500, Some(2 * SECOND)));
        assert!(s.audio[0].fresh && s.audio[0].item.discontinuity);
        // Times that do not belong together, and a picture that is there from the start.
        for begins in [SECOND / 25, 60 * SECOND] {
            let mut s = state(true, Some(begins));
            assert!(meet(&mut s) && left(&s) == (100, 1000, Some(0)));
        }
    }
}
