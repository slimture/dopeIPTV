//! Looks at what a file or stream contains, and takes a picture from it, without a
//! window, audio device or player.
use crate::audio::decoder::{Decoder as Sound, can_play};
use crate::audio::mix::Settings;
use crate::demux::{AudioInfo, Codec, ColourInfo, Packet, Track, VideoInfo, keys::Keys};
use crate::draw::still::Still;
use crate::draw::view::View;
use crate::player::{Source, can_show};
use crate::net::Cause;
use crate::record::{Fail, Listener, Peek, read};
use crate::video::{Decoder, Picture};
use std::sync::Arc;

const SECOND: f64 = 90_000.0;
/// This many pictures are enough to know how close together they come.
const PICTURES: usize = 24;
/// The most that is read: to get to know the tracks, to find out the duration, and
/// in search of a picture.
const KNOWN: usize = 6 << 20;
const MEASURED: usize = 64 << 20;
const FOUND: usize = 256 << 20;

/// A track, as the decoder needs to know it.
#[derive(Debug, Clone)]
pub struct Line {
    pub track: Track,
    /// Zero and nothing are unknown.
    pub video: Option<VideoInfo>,
    pub colour: Option<ColourInfo>,
    pub audio: Option<AudioInfo>,
    /// Pictures per second.
    pub rate: f64,
    /// The format as web browsers and TV sets want it, for example "avc1.64001f".
    pub format: Option<String>,
    /// 1, 2 or 3 in MPEG audio, otherwise 0.
    pub layer: u8,
    /// Audio with objects (Atmos).
    pub atmos: bool,
}

#[derive(Debug, Clone, Default)]
pub struct Contents {
    pub container: Option<&'static str>,
    /// In seconds. Zero when it is not known, as in a live stream.
    pub seconds: f64,
    pub lines: Vec<Line>,
}

struct Known {
    line: Line,
    peek: Option<Peek>,
    /// For audio whose description cannot be read without decoding.
    sound: Option<Sound>,
    times: Vec<u64>,
}

impl Known {
    fn new(track: &Track) -> Self {
        let line = Line { track: track.clone(), video: track.video, colour: track.colour, audio: track.audio, rate: 0.0, format: None, layer: 0, atmos: track.atmos };
        let sound = if can_play(track.codec) { Sound::new(track.codec, &track.private).ok() } else { None };
        let sound = sound.map(|mut s| {
            s.set(Settings { channels: 8, ..Settings::default() });
            s
        });
        Self { line, peek: Peek::new(track), sound, times: Vec::new() }
    }

    fn is_done(&self) -> bool {
        let codec = self.line.track.codec;
        if codec.is_video() {
            self.line.video.is_some() && self.times.len() >= PICTURES
        } else {
            self.line.audio.is_some() && self.peek.as_ref().is_none_or(|p| p.format.is_some()) || !can_play(codec)
        }
    }

    /// Text says nothing about how long it is.
    fn lasts(&self) -> bool {
        let codec = self.line.track.codec;
        codec.is_video() || can_play(codec)
    }

    fn take(&mut self, packet: Packet) {
        if self.is_done() {
            return;
        }
        self.line.atmos |= crate::audio::atmos::seen(self.line.track.codec, &packet.data) == Some(true);
        self.times.extend(packet.pts.filter(|_| self.times.len() < 4 * PICTURES));
        if self.line.audio.is_none() && let Some(sound) = &mut self.sound {
            sound.push(&packet.data);
            while let Some(result) = sound.next_frame(false) {
                if let Ok(s) = result {
                    self.line.audio = Some(AudioInfo { rate: s.format.rate, channels: s.format.channels as u32, bits: 0 });
                }
            }
        }
        if let Some(peek) = &mut self.peek {
            peek.take(packet);
            // What the audio itself says takes precedence: the file does not always know.
            self.line.audio = peek.audio.or(self.line.audio);
            self.line.video = peek.video.or(self.line.video);
            self.line.colour = self.line.colour.or(peek.colour);
            self.line.format = peek.format.clone();
            self.line.layer = peek.layer;
        }
    }

    fn finish(mut self) -> Line {
        // These have the same name however they are made.
        self.line.format = self.line.format.or(match self.line.track.codec {
            Codec::Opus => Some("opus".into()),
            Codec::Flac => Some("flac".into()),
            Codec::Vorbis => Some("vorbis".into()),
            Codec::Vp8 => Some("vp8".into()),
            _ => None,
        });
        // The most common distance between two pictures shown one after the other.
        self.times.sort_unstable();
        self.times.dedup();
        let mut steps: Vec<u64> = self.times.windows(2).map(|w| w[1] - w[0]).collect();
        steps.sort_unstable();
        if self.line.track.codec.is_video() && let Some(&step) = steps.get(steps.len() / 2) {
            // The times are rounded, at most to a millisecond. All of them together are more reliable.
            let near: Vec<u64> = steps.iter().copied().filter(|s| s.abs_diff(step) <= 180).collect();
            let mean = near.iter().sum::<u64>() as f64 / near.len() as f64;
            self.line.rate = usual_rate(SECOND / mean);
        }
        self.line
    }
}

/// The rate that someone actually uses, when it is so close that it is only rounding.
fn usual_rate(rate: f64) -> f64 {
    const RATES: [f64; 11] = [24_000.0 / 1001.0, 24.0, 25.0, 30_000.0 / 1001.0, 30.0, 48.0, 50.0, 60_000.0 / 1001.0, 60.0, 100.0, 120.0];
    let nearest = RATES.into_iter().min_by(|a, b| (a - rate).abs().total_cmp(&(b - rate).abs()));
    nearest.filter(|n| (n - rate).abs() < rate * 0.0008).unwrap_or(rate)
}

#[derive(Default)]
struct Looker {
    all: Vec<Known>,
    container: Option<&'static str>,
    seconds: Option<f64>,
    /// There will never be a duration.
    endless: bool,
    bytes: usize,
    /// The first and the last time, for what does not say how long it is.
    span: Option<(i64, i64)>,
}

impl Listener for Looker {
    fn tracks(&mut self, tracks: &[Track]) -> bool {
        for track in tracks {
            match self.all.iter_mut().find(|k| k.line.track.id == track.id && k.line.track.codec == track.codec) {
                Some(known) => known.line.track = track.clone(),
                None => self.all.push(Known::new(track)),
            }
        }
        self.all.retain(|k| tracks.iter().any(|t| t.id == k.line.track.id));
        self.all.sort_by_key(|k| tracks.iter().position(|t| t.id == k.line.track.id));
        true
    }

    fn packet(&mut self, packet: Packet) -> bool {
        self.bytes += packet.data.len();
        if let Some(known) = self.all.iter_mut().find(|k| k.line.track.id == packet.track) {
            if let Some(pts) = packet.pts.map(|t| t as i64).filter(|_| known.lasts()) {
                let end = pts + packet.duration.unwrap_or(0) as i64;
                self.span = Some(self.span.map_or((pts, end), |(a, b)| (a.min(pts), b.max(end))));
            }
            known.take(packet);
        }
        !self.is_over()
    }

    fn is_over(&self) -> bool {
        let known = !self.all.is_empty() && self.all.iter().all(Known::is_done) || self.bytes > KNOWN;
        known && (self.seconds.is_some() || self.endless || self.bytes > MEASURED)
    }

    fn is_worth(&self, tracks: &[Track]) -> bool {
        !tracks.is_empty()
    }

    fn expect(&mut self, seconds: f64) {
        self.seconds = Some(seconds);
    }

    fn origin(&mut self, container: Option<&'static str>, endless: bool) {
        (self.container, self.endless) = (container.or(self.container), endless);
    }

    fn measures(&self) -> bool {
        true
    }
}

/// Reads as little as possible: the beginning, and the end of a TS file.
pub fn contents(input: Source, keys: &Keys) -> Result<Contents, Fail> {
    let mut looker = Looker::default();
    let result = read(vec![input], &mut looker, keys);
    if looker.all.is_empty() {
        return Err(result.err().unwrap_or_else(|| Fail::new(Cause::Format, "there is nothing to play here")));
    }
    // If everything was read, the last packet is the end.
    let whole = result.is_ok() && !looker.endless && !looker.is_over();
    let read = looker.span.filter(|_| whole).map(|(a, b)| (b - a) as f64 / SECOND);
    Ok(Contents {
        container: looker.container,
        seconds: looker.seconds.or(read).unwrap_or(0.0),
        lines: looker.all.into_iter().map(Known::finish).collect(),
    })
}

struct Shot {
    seconds: f64,
    /// Where the demuxer jumped to, and how much the stream's own times differ from those of the film.
    landed: Option<i64>,
    shift: f64,
    track: Option<Track>,
    decoder: Option<Decoder>,
    best: Option<Arc<Picture>>,
    /// The picture after the one we want has arrived.
    done: bool,
    bytes: usize,
}

impl Shot {
    fn look(&mut self, end: bool) {
        while !self.done && let Some(picture) = self.decoder.as_mut().and_then(|d| d.next_picture(end)) {
            // A little margin, for times that are rounded.
            let after = picture.pts.is_some_and(|t| t as f64 + self.shift > self.seconds * SECOND + 90.0);
            self.done = after || self.seconds <= 0.0 && !picture.damaged;
            // Better an intact picture slightly too late than a damaged one.
            if !after || self.best.as_ref().is_none_or(|b| b.damaged) {
                self.best = Some(picture);
            }
        }
    }
}

impl Listener for Shot {
    fn tracks(&mut self, tracks: &[Track]) -> bool {
        let mut all = tracks.iter().filter(|t| can_show(t.codec));
        let first = all.clone().next();
        let track = all.find(|t| t.default).or(first);
        if let Some(track) = track && self.track.as_ref().is_none_or(|t| (t.id, t.codec, &t.private) != (track.id, track.codec, &track.private)) {
            self.decoder = Decoder::new(track.codec, &track.private);
            self.decoder.iter_mut().for_each(|d| d.describe(track.colour));
            self.track = Some(track.clone());
        }
        true
    }

    fn packet(&mut self, packet: Packet) -> bool {
        self.bytes += packet.data.len();
        if self.track.as_ref().is_some_and(|t| t.id == packet.track) && let Some(decoder) = &mut self.decoder {
            if let Some((time, pts)) = self.landed.zip(packet.pts) {
                (self.shift, self.landed) = (time as f64 - pts as f64, None);
            }
            decoder.push(&packet);
            self.look(false);
        }
        !self.is_over()
    }

    fn is_over(&self) -> bool {
        self.done || self.bytes > FOUND
    }

    fn is_worth(&self, tracks: &[Track]) -> bool {
        tracks.iter().any(|t| can_show(t.codec))
    }

    fn origin(&mut self, _container: Option<&'static str>, endless: bool) {
        if endless {
            self.seconds = 0.0;
        }
    }

    fn landed(&mut self, time: i64) {
        self.landed = Some(time);
    }

    fn start(&self) -> f64 {
        self.seconds
    }

    fn measures(&self) -> bool {
        true
    }
}

/// The picture that is visible this many seconds in, this wide. Zero is as wide as it is, and it
/// is never made wider. In a live stream it is the first one that arrives.
pub fn picture(input: Source, keys: &Keys, seconds: f64, width: usize) -> Result<Still, String> {
    let mut shot = Shot { seconds, landed: None, shift: 0.0, track: None, decoder: None, best: None, done: false, bytes: 0 };
    let result = read(vec![input], &mut shot, keys);
    if !shot.done {
        shot.decoder.iter_mut().for_each(Decoder::finish);
        shot.look(true);
    }
    let turn = shot.track.as_ref().map_or(0, |t| t.turn);
    let still = shot.best.and_then(|p| Still::new(&p, &View::default(), turn, None));
    let still = still.ok_or_else(|| result.err().map_or_else(|| "there is no picture there".into(), |e| e.text))?;
    Ok(still.at_most(width))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn takter_som_ar_avrundade() {
        for (seen, right) in [(23.98, 24_000.0 / 1001.0), (25.0, 25.0), (29.97, 30_000.0 / 1001.0), (50.01, 50.0), (12.5, 12.5), (15.0, 15.0)] {
            assert_eq!(usual_rate(seen), right);
        }
    }
}
