//! HLS (RFC 8216) with segments in fMP4 and subtitles in WebVTT. All playlists have the same
//! segments, with the same number and the same length:
//!
//! ```text
//! film.m3u8              the master playlist
//! film-main.m3u8         the picture, and the sound when there is only one
//! film-main-init.mp4     what the decoder needs to know
//! film-main-00000.m4s    a segment
//! film-audio1.m3u8 ...   the sounds separately, when there are several
//! film-text1.m3u8 ...    the subtitles
//! ```
//!
//! The master playlist comes last, so that everything it points to already exists.
use super::boxes::{boxed, moof, moov};
use super::{Line, Runs};
use crate::demux::Track;
use crate::record::Unit;
use crate::record::container::{Container, Leaf};
use crate::record::disk::Patch;
use crate::record::media::Piece;
use crate::record::options::Options;
use crate::record::remake;
use crate::record::timeline::SECOND;
use crate::record::vtt::{Cues, pages};
use std::collections::VecDeque;
use std::fmt::Write;

/// Time zero lies this far in, so that pictures decoded before it fit.
const AHEAD: i64 = SECOND;
/// A segment may be this much shorter than wanted, when the key frame comes then.
const EARLY: i64 = SECOND / 5;
/// A picture waits this long for the sound beside it.
const PATIENCE: i64 = SECOND;
/// The first segment may wait this long for a key frame, in seconds.
const FIRST: f64 = 20.0;
/// No segment may be longer than this beyond what the playlist promises.
const ROUNDING: i64 = SECOND * 2 / 5;

struct Media {
    line: Line,
    waiting: VecDeque<Piece>,
    gone: bool,
    /// The description for the latest that came.
    setup: Option<usize>,
}

enum Stream {
    Media(Box<Media>),
    Text(Vec<Cues>),
}

/// A playlist: picture and sound, one sound, or one subtitle.
struct List {
    name: String,
    lines: Vec<usize>,
    /// The subtitle, and which of the pages in the track.
    page: Option<(usize, usize)>,
    /// This many descriptions are written.
    inits: u32,
    /// Bits per second: the highest, and everything that is written.
    peak: f64,
    bytes: u64,
}

/// A segment, in all playlists.
struct Part {
    number: u64,
    seconds: f64,
    /// Something in it has a new description.
    broken: bool,
    /// The description that applies, in each playlist.
    inits: Vec<u32>,
}

/// The segment is to end here: the time, and this many of the pictures that are waiting.
struct Cut {
    at: i64,
    pictures: usize,
}

pub struct Hls {
    master: String,
    prefix: String,
    wish: i64,
    /// No segment may be longer, wherever the key frames are.
    most: Option<i64>,
    /// Where the previous picture started, and the longest of the last two steps: if the times
    /// are rounded every other one is a little too short.
    before: Option<i64>,
    steps: [i64; 2],
    window: usize,
    streams: Vec<Stream>,
    tracks: Vec<Track>,
    lists: Vec<List>,
    video: Option<usize>,
    /// Where the segment starts, and the difference between when pictures are shown and decoded.
    from: Option<i64>,
    delay: i64,
    cut: Option<Cut>,
    /// A description has changed, so the segment is to end as soon as possible.
    hurry: bool,
    /// What the playlists promise that no segment is longer than, in seconds.
    target: Option<i64>,
    parts: VecDeque<Part>,
    count: u64,
    breaks: u64,
    seconds: f64,
    leaves: Vec<Leaf>,
}

/// The name the way it may appear in a playlist.
fn uri(name: &str) -> String {
    let plain = |b: u8| b.is_ascii_alphanumeric() || b"-_.~".contains(&b);
    name.bytes().map(|b| if plain(b) { char::from(b).to_string() } else { format!("%{b:02X}") }).collect()
}

/// A text within quotation marks.
fn quoted(text: &str) -> String {
    text.chars().filter(|c| *c != '"' && !c.is_control()).collect()
}

impl Hls {
    /// `name` is the name of the master playlist. The others start the same way.
    pub fn new(options: &Options, name: &str) -> Self {
        let time = |seconds: f64| (seconds.clamp(0.5, 60.0) * SECOND as f64) as i64;
        let most = options.most.map(time);
        let stem = name.rsplit_once('.').map_or(name, |n| n.0);
        Self {
            master: if name.is_empty() { "master.m3u8".into() } else { name.into() },
            prefix: if stem.is_empty() { String::new() } else { format!("{stem}-") },
            wish: time(options.segment).min(most.unwrap_or(i64::MAX)), most, before: None, steps: [0; 2], window: options.window,
            streams: Vec::new(), tracks: Vec::new(), lists: Vec::new(), video: None, from: None, delay: 0, cut: None, hurry: false, target: None,
            parts: VecDeque::new(), count: 0, breaks: 0, seconds: 0.0, leaves: Vec::new(),
        }
    }

    fn media(&self, stream: usize) -> Option<&Media> {
        if let Some(Stream::Media(m)) = self.streams.get(stream) { Some(m) } else { None }
    }

    fn media_mut(&mut self, stream: usize) -> Option<&mut Media> {
        if let Some(Stream::Media(m)) = self.streams.get_mut(stream) { Some(m) } else { None }
    }

    fn piece(&mut self, stream: usize, piece: Piece) {
        let Some(pts) = piece.pts else { return };
        let Some(media) = self.media_mut(stream) else { return };
        let (video, changed) = (media.line.video, media.setup.replace(piece.setup).is_some_and(|s| s != piece.setup));
        self.hurry |= changed;
        if video && self.video != Some(stream) {
            if !piece.key {
                return;
            }
            self.hurry |= self.video.is_some();
            self.end_part(true);
        }
        let leads = video || self.video.is_none();
        let from = *self.from.get_or_insert(pts);
        if leads && self.cut.is_none() && pts > from {
            let limit = self.target.map_or(self.wish.max((FIRST * SECOND as f64) as i64), |t| t * SECOND + ROUNDING);
            let next = piece.order + self.delay;
            let good = piece.key && (self.hurry || pts - from >= self.wish - EARLY.min(self.wish / 10));
            // Rather a segment that does not start at a key frame than one that is too long.
            let late = match self.most {
                // With the next picture too it becomes too long.
                Some(most) => {
                    let step = self.before.map_or(0, |before| next - before);
                    next + step.max(self.steps[0]).max(self.steps[1]) - from > most
                }
                None => next - from > limit - SECOND / 10,
            };
            if good || late {
                let pictures = self.video.and_then(|v| self.media(v)).map_or(0, |m| m.waiting.len());
                self.cut = Some(Cut { at: if good || !video { pts } else { next }, pictures });
            }
        }
        if leads {
            let next = piece.order + self.delay;
            self.steps = [self.steps[1], self.before.replace(next).map_or(0, |before| (next - before).clamp(0, SECOND))];
        }
        if video {
            self.delay = if piece.key { pts - piece.order } else { self.delay };
            if self.video != Some(stream) {
                // The new picture takes over where the old one ends.
                let old = self.video.replace(stream).and_then(|v| self.media(v)).map_or(0, |m| m.waiting.len());
                if old > 0 {
                    self.cut = Some(Cut { at: pts, pictures: old });
                    self.end_part(true);
                }
            }
        }
        if let Some(media) = self.media_mut(stream) {
            media.waiting.push_back(piece);
        }
        self.end_part(false);
    }

    /// Writes the segment if it is to end and everything has arrived. With `now` we do not wait.
    fn end_part(&mut self, now: bool) {
        let Some(at) = self.cut.as_ref().map(|c| c.at) else { return };
        let last = |m: &Media| m.waiting.back().and_then(|p| p.pts).unwrap_or(i64::MIN);
        let front = self.video.and_then(|v| self.media(v)).map_or(at, last);
        let listed = |n: usize| self.lists.is_empty() || self.lists.iter().any(|l| l.lines.contains(&n));
        let missing = (0..self.streams.len()).filter(|&n| listed(n)).filter_map(|n| self.media(n)).any(|m| !m.line.video && !m.gone && last(m) < at);
        if (now || !missing || front - at > PATIENCE) && let Some(cut) = self.cut.take() {
            self.part(cut, false);
        }
    }

    /// Which playlists there will be. Decided when the first segment is finished.
    fn arrange(&mut self) {
        let list = |name: String, lines: Vec<usize>, page| List { name, lines, page, inits: 0, peak: 0.0, bytes: 0 };
        // The number in the name also counts the silent ones, so that it can be known which one it is.
        let all = (0..self.streams.len()).filter(|&n| self.media(n).is_some_and(|m| !m.line.video));
        let known: Vec<(usize, usize)> = (1..).zip(all).filter(|s| self.media(s.1).is_some_and(|m| !m.waiting.is_empty())).collect();
        let sounds: Vec<usize> = known.iter().map(|s| s.1).collect();
        if let Some(video) = self.video {
            let one = if sounds.len() == 1 { &sounds[..] } else { &[] };
            self.lists.push(list("main".into(), [&[video], one].concat(), None));
        }
        if self.video.is_none() || sounds.len() > 1 {
            self.lists.extend(known.iter().map(|&(n, s)| list(format!("audio{n}"), vec![s], None)));
        }
        let mut texts = 0;
        for (at, stream) in self.streams.iter().enumerate() {
            let Stream::Text(all) = stream else { continue };
            for page in 0..all.len() {
                texts += 1;
                self.lists.push(list(format!("text{texts}"), Vec::new(), Some((at, page))));
            }
        }
    }

    /// Tracks that have been replaced by others of the same kind. Returns whether something changed in the
    /// playlist.
    fn replace(&mut self, list: usize) -> bool {
        let mut changed = false;
        let taken: Vec<usize> = self.lists.iter().flat_map(|l| l.lines.iter().copied()).collect();
        let free = |s: &Self, n: usize| !taken.contains(&n) && s.media(n).is_some_and(|m| !m.line.video && !m.waiting.is_empty());
        for at in 0..self.lists[list].lines.len() {
            let line = self.lists[list].lines[at];
            let Some(media) = self.media(line) else { continue };
            let new = if media.line.video {
                self.video.filter(|&v| v != line && media.waiting.is_empty())
            } else if media.gone && media.waiting.is_empty() {
                (0..self.streams.len()).find(|&n| free(self, n))
            } else {
                None
            };
            if let Some(new) = new {
                self.lists[list].lines[at] = new;
                changed = true;
            }
        }
        // The sound got going only now.
        let sounds = self.lists.iter().flat_map(|l| &l.lines).any(|&n| self.media(n).is_some_and(|m| !m.line.video));
        if list == 0 && self.video.is_some() && !sounds && let Some(new) = (0..self.streams.len()).find(|&n| free(self, n)) {
            self.lists[0].lines.push(new);
            changed = true;
        }
        changed
    }

    /// Writes the segment that ends here, in all playlists. With `all` it is the last.
    fn part(&mut self, cut: Cut, all: bool) {
        let Some(from) = self.from.replace(cut.at) else { return };
        if self.lists.is_empty() {
            self.arrange();
        }
        self.hurry = false;
        let mut end = cut.at;
        let mut broken = false;
        let mut made = Vec::new();
        for list in 0..self.lists.len() {
            if self.lists[list].page.is_some() {
                continue;
            }
            let mut fresh = self.replace(list) || self.lists[list].inits == 0;
            for line in self.lists[list].lines.clone() {
                let current = self.video;
                let Some(media) = self.media_mut(line) else { continue };
                let count = match media.line.video {
                    _ if all => media.waiting.len(),
                    true if current == Some(line) || !media.waiting.is_empty() => cut.pictures.min(media.waiting.len()),
                    _ => media.waiting.iter().position(|p| p.pts.is_some_and(|t| t >= cut.at)).unwrap_or(media.waiting.len()),
                };
                fresh |= media.fill(count);
                end = if all { end.max(media.line.until()) } else { end };
            }
            made.push((list, fresh));
        }
        let seconds = ((end - from) as f64 / SECOND as f64).max(0.001);
        for (list, fresh) in made {
            // Tracks with nothing in them yet have no description.
            let lines: Vec<usize> = self.lists[list].lines.iter().copied().filter(|&n| self.media(n).is_some_and(|m| !m.line.setups().is_empty())).collect();
            for &line in &lines {
                self.media_mut(line).into_iter().for_each(|m| m.line.listed = true);
            }
            let of = |n: &usize| if let Stream::Media(m) = &self.streams[*n] { Some(&m.line) } else { None };
            let refs: Vec<&Line> = lines.iter().filter_map(of).collect();
            let name = format!("{}{}", self.prefix, self.lists[list].name);
            if fresh {
                let mut init = Vec::new();
                boxed(&mut init, b"ftyp", |out| out.extend(b"iso6\0\0\0\0iso6mp41"));
                moov(&refs, true, &mut init);
                broken |= self.count > 0;
                let number = self.lists[list].inits + 1;
                self.leaves.push((init_name(&name, number), Some(init)));
                self.lists[list].inits = number;
            }
            let mut data = Vec::new();
            boxed(&mut data, b"styp", |out| out.extend(b"msdh\0\0\0\0msdhiso6"));
            let sizes: usize = refs.iter().map(|l| l.data.len()).sum();
            if sizes > 0 {
                moof(self.count as u32 + 1, &refs, &mut data);
                data.extend((sizes as u32 + 8).to_be_bytes());
                data.extend(b"mdat");
                refs.iter().for_each(|l| data.extend_from_slice(&l.data));
            }
            for line in lines {
                self.media_mut(line).into_iter().for_each(|m| m.line.forget());
            }
            let list = &mut self.lists[list];
            list.bytes += data.len() as u64;
            list.peak = list.peak.max(data.len() as f64 * 8.0 / seconds);
            self.leaves.push((format!("{name}-{:05}.m4s", self.count), Some(data)));
        }
        self.texts(from, if all { i64::MAX } else { end });
        self.drop_unlisted(cut.at);
        let inits = self.lists.iter().map(|l| l.inits).collect();
        self.parts.push_back(Part { number: self.count, seconds, broken, inits });
        self.seconds += seconds;
        self.count += 1;
        let first = self.target.is_none();
        self.target.get_or_insert(match self.most {
            // The promise is counted in whole seconds, rounded as in the standard.
            Some(most) => (seconds.max(most as f64 / SECOND as f64).round() as i64).max(1),
            None => (seconds.max(self.wish as f64 / SECOND as f64) - 0.001).ceil() as i64,
        });
        self.slide();
        for n in 0..self.lists.len() {
            let text = self.playlist(n, all);
            self.leaves.push((format!("{}{}.m3u8", self.prefix, self.lists[n].name), Some(text.into_bytes())));
        }
        // The last time, the frame rate is known.
        if first || all {
            let text = self.master();
            self.leaves.push((self.master.clone(), Some(text.into_bytes())));
        }
    }

    fn texts(&mut self, from: i64, to: i64) {
        for n in 0..self.lists.len() {
            let Some((stream, page)) = self.lists[n].page else { continue };
            let Some(Stream::Text(all)) = self.streams.get_mut(stream) else { continue };
            // The time in the text is counted from the start of the film, and that lies this far in.
            let text = format!("WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:{AHEAD},LOCAL:00:00:00.000\n\n{}", all[page].between(from, to));
            self.leaves.push((format!("{}{}-{:05}.vtt", self.prefix, self.lists[n].name, self.count), Some(text.into_bytes())));
        }
    }

    /// What is not in any playlist is not kept.
    fn drop_unlisted(&mut self, before: i64) {
        let listed: Vec<usize> = self.lists.iter().flat_map(|l| l.lines.iter().copied()).collect();
        for (n, stream) in self.streams.iter_mut().enumerate() {
            if let Stream::Media(m) = stream && !listed.contains(&n) {
                while m.waiting.pop_front_if(|p| p.pts.is_none_or(|t| t < before)).is_some() {}
            }
        }
    }

    /// Removes the old from the playlists, and the files a while later: someone may be reading them.
    fn slide(&mut self) {
        if self.window == 0 {
            return;
        }
        while self.parts.len() > self.window {
            if let Some(part) = self.parts.pop_front() {
                self.breaks += u64::from(part.broken);
            }
        }
        if let Some(old) = self.count.checked_sub(2 * self.window as u64 + 2) {
            for list in &self.lists {
                let end = if list.page.is_some() { "vtt" } else { "m4s" };
                self.leaves.push((format!("{}{}-{old:05}.{end}", self.prefix, list.name), None));
            }
        }
    }

    fn playlist(&self, list: usize, done: bool) -> String {
        let own = &self.lists[list];
        let name = format!("{}{}", self.prefix, own.name);
        let mut out = format!("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:{}\n", self.target.unwrap_or(1));
        let _ = writeln!(out, "#EXT-X-MEDIA-SEQUENCE:{}", self.parts.front().map_or(0, |p| p.number));
        if self.breaks > 0 {
            let _ = writeln!(out, "#EXT-X-DISCONTINUITY-SEQUENCE:{}", self.breaks);
        }
        if self.window == 0 {
            let _ = writeln!(out, "#EXT-X-PLAYLIST-TYPE:{}", if done { "VOD" } else { "EVENT" });
        }
        let mut init = 0;
        for part in &self.parts {
            if part.broken {
                out += "#EXT-X-DISCONTINUITY\n";
            }
            let now = part.inits.get(list).copied().unwrap_or(0);
            if now != init {
                let _ = writeln!(out, "#EXT-X-MAP:URI=\"{}\"", uri(&init_name(&name, now)));
                init = now;
            }
            let end = if own.page.is_some() { "vtt" } else { "m4s" };
            let _ = write!(out, "#EXTINF:{:.5},\n{}-{:05}.{end}\n", part.seconds, uri(&name), part.number);
        }
        if done {
            out += "#EXT-X-ENDLIST\n";
        }
        out
    }

    fn master(&self) -> String {
        let mut out = String::from("#EXTM3U\n#EXT-X-VERSION:7\n");
        let is_audio = |l: &&List| l.name.starts_with("audio");
        let sounds: Vec<&List> = self.lists.iter().filter(is_audio).collect();
        let texts: Vec<&List> = self.lists.iter().filter(|l| l.page.is_some()).collect();
        let apart = sounds.len() > 1;
        let mut names: Vec<(String, String)> = Vec::new();
        let mut entry = |kind: &str, group: &str, list: &List, track: &Track, language: Option<&str>, hearing: bool, main: bool| {
            let mut name = quoted(track.name.as_deref().or(language).unwrap_or(&list.name));
            // Two in the same group must not have the same name.
            if names.iter().any(|n| n.0 == kind && n.1 == name) {
                name = format!("{name} ({})", list.name);
            }
            names.push((kind.into(), name.clone()));
            let _ = write!(out, "#EXT-X-MEDIA:TYPE={kind},GROUP-ID=\"{group}\",NAME=\"{name}\"");
            if let Some(language) = language {
                let _ = write!(out, ",LANGUAGE=\"{}\"", quoted(language));
            }
            let forced = kind == "SUBTITLES" && track.forced;
            let _ = write!(out, ",DEFAULT={},AUTOSELECT=YES", if main { "YES" } else { "NO" });
            if forced {
                out += ",FORCED=YES";
            }
            let what = match kind {
                "AUDIO" if track.described => "public.accessibility.describes-video",
                "SUBTITLES" if hearing => "public.accessibility.transcribes-spoken-dialog,public.accessibility.describes-music-and-sound",
                _ => "",
            };
            if !what.is_empty() {
                let _ = write!(out, ",CHARACTERISTICS=\"{what}\"");
            }
            if kind == "AUDIO" && let Some(channels) = list.lines.first().and_then(|&n| self.media(n)).and_then(|m| m.line.setups().first()?.audio).map(|a| a.channels) {
                let _ = write!(out, ",CHANNELS=\"{channels}\"");
            }
            let _ = writeln!(out, ",URI=\"{}{}.m3u8\"", uri(&self.prefix), list.name);
        };
        // A group for each format, for whoever handles only one of them. The suggested one first.
        let main = sounds.iter().position(|l| self.tracks[l.lines[0]].default).unwrap_or(0);
        let mut groups: Vec<(Option<String>, String)> = Vec::new();
        if apart {
            for list in sounds.get(main).into_iter().chain(&sounds) {
                let kind = self.kind(list.lines[0]);
                if !groups.iter().any(|g| g.0 == kind) {
                    groups.push((kind, if groups.is_empty() { "audio".into() } else { format!("audio-{}", groups.len() + 1) }));
                }
            }
            for (n, list) in sounds.iter().enumerate() {
                let track = &self.tracks[list.lines[0]];
                let kind = self.kind(list.lines[0]);
                let group = groups.iter().find(|g| g.0 == kind).map_or("audio", |g| &g.1);
                entry("AUDIO", group, list, track, track.language.as_deref(), false, n == main);
            }
        }
        for list in &texts {
            let Some((stream, page)) = list.page else { continue };
            let track = &self.tracks[stream];
            let own = pages(track).get(page).and_then(|&p| track.pages.get(p));
            let language = own.and_then(|p| p.language.as_deref()).or(track.language.as_deref());
            entry("SUBTITLES", "text", list, track, language, own.is_some_and(|p| p.hearing_impaired), false);
        }
        let main = &self.lists[0];
        let mut shape = String::new();
        if let Some(media) = self.video.and_then(|v| self.media(v)) && let Some(setup) = media.line.setups().get(media.line.now) {
            if let Some(video) = setup.video {
                let _ = write!(shape, ",RESOLUTION={}x{}", video.width, video.height);
            }
            if let Some((count, per)) = media.line.rate {
                let _ = write!(shape, ",FRAME-RATE={:.3}", f64::from(count) / f64::from(per.max(1)));
            }
            let range = match setup.colour.map_or(2, |c| c.transfer) {
                16 => "PQ",
                18 => "HLG",
                _ => "SDR",
            };
            let _ = write!(shape, ",VIDEO-RANGE={range}");
        }
        if !texts.is_empty() {
            shape += ",SUBTITLES=\"text\"";
        }
        if groups.is_empty() {
            groups.push((None, String::new()));
        }
        let seconds = self.seconds.max(0.001);
        for (kind, group) in &groups {
            // The playlist itself, and the heaviest of the sounds in the group.
            let own = |l: &&&List| apart && l.name != main.name && self.kind(l.lines[0]) == *kind;
            let extra = |of: fn(&List) -> f64| sounds.iter().filter(own).map(|l| of(l)).fold(0.0, f64::max);
            let (peak, bytes) = (main.peak + extra(|l| l.peak), main.bytes as f64 + extra(|l| l.bytes as f64));
            let mut kinds: Vec<String> = main.lines.iter().filter_map(|&n| self.kind(n)).collect();
            kinds.extend(kind.clone().filter(|k| !kinds.contains(k)));
            let _ = write!(out, "#EXT-X-STREAM-INF:BANDWIDTH={},AVERAGE-BANDWIDTH={},CODECS=\"{}\"{shape}", (peak as u64).max(1), (bytes * 8.0 / seconds) as u64, kinds.join(","));
            if apart {
                let _ = write!(out, ",AUDIO=\"{group}\"");
            }
            // Without picture each sound is a variant of its own.
            let list = if self.video.is_some() { main } else { sounds.iter().copied().find(|l| self.kind(l.lines[0]) == *kind).unwrap_or(main) };
            let _ = write!(out, "\n{}{}.m3u8\n", uri(&self.prefix), list.name);
        }
        out
    }

    /// The format right now, the way it is written in CODECS.
    fn kind(&self, stream: usize) -> Option<String> {
        let line = &self.media(stream)?.line;
        line.setups().get(line.now)?.format(line.media.track.codec)
    }
}

fn init_name(name: &str, number: u32) -> String {
    if number <= 1 { format!("{name}-init.mp4") } else { format!("{name}-init{number}.mp4") }
}

impl Media {
    /// Puts the first ones waiting in the next segment. Returns whether the description is new.
    fn fill(&mut self, count: usize) -> bool {
        let line = &mut self.line;
        let pieces: Vec<Piece> = self.waiting.drain(..count).collect();
        let Some(first) = pieces.first() else { return false };
        // The first time there is no earlier one, and then the track's own description applies.
        let fresh = std::mem::replace(&mut line.now, first.setup) != first.setup;
        let (end, known) = (line.end, line.base.is_some());
        for piece in pieces {
            let begins = line.held.is_none() && line.ready.is_empty();
            line.take(piece);
            if begins && let Some(held) = &mut line.held {
                if known && !line.video && (held.at - end).abs() <= line.scale / 500 {
                    held.at = end;
                }
                line.begins = held.at;
            }
        }
        line.ahead = line.base.map(|b| AHEAD + b.0);
        if let Some(held) = line.held.take() {
            let usual = held.at + line.length(&held.piece);
            let next = self.waiting.front().and_then(|p| line.place(p));
            let next = next.filter(|n| line.video || (n - usual).abs() <= line.scale / 500);
            line.enter(held, next.unwrap_or(usual));
        }
        line.end = line.begins + line.ready.iter().map(|e| i64::from(e.length)).sum::<i64>();
        fresh
    }
}

impl Line {
    /// What has been taken reaches this far, on the timeline of the recording.
    fn until(&self) -> i64 {
        // The last is shown this long after it is decoded.
        let shift = self.base.map_or(0, |b| if self.video { b.1 } else { b.0 });
        self.end * SECOND / self.scale.max(1) + shift
    }

    /// What is written is not needed any more. Only the most common length is kept.
    fn forget(&mut self) {
        if self.video && self.rate.is_none() {
            // The lengths are often rounded one by one, but not in total.
            let scale = self.scale.max(1);
            self.rate = remake::rate(self.ready.iter().scan(0, |at, e| {
                *at += i64::from(e.length);
                Some(*at * SECOND / scale)
            }));
        }
        let mut all: Vec<u32> = self.ready.drain(..).map(|e| e.length).collect();
        all.sort_unstable();
        if let Some(&usual) = all.get(all.len() / 2) {
            self.lengths = Runs::from([(1, usual)]);
        }
        self.sizes.clear();
        self.sizes.push(0);
        self.data.clear();
    }
}

impl Container for Hls {
    fn add(&mut self, track: &Track) -> usize {
        let text = !track.codec.is_video() && !crate::audio::decoder::can_play(track.codec);
        self.streams.push(if text {
            Stream::Text(pages(track).into_iter().filter_map(|p| Cues::new(track, p)).collect())
        } else {
            Stream::Media(Box::new(Media { line: Line::new(track, Some(AHEAD)), waiting: VecDeque::new(), gone: false, setup: None }))
        });
        self.tracks.push(track.clone());
        self.streams.len() - 1
    }

    fn describe(&mut self, stream: usize, track: &Track) {
        if let Some(media) = self.media_mut(stream) {
            media.line.media.describe(track);
        }
    }

    fn remove(&mut self, stream: usize) {
        if let Some(media) = self.media_mut(stream) {
            media.gone = true;
        }
    }

    fn write(&mut self, stream: usize, unit: Unit, _out: &mut Vec<u8>) {
        let mut pieces = Vec::new();
        match &mut self.streams[stream] {
            Stream::Text(all) => all.iter_mut().for_each(|c| c.take(&unit)),
            Stream::Media(m) => m.line.media.take(unit, &mut pieces),
        }
        pieces.into_iter().for_each(|p| self.piece(stream, p));
    }

    fn leaves(&mut self) -> Vec<Leaf> {
        std::mem::take(&mut self.leaves)
    }

    fn omitted(&self) -> Vec<String> {
        let listed = |n: usize| self.lists.iter().any(|l| l.lines.contains(&n)) || Some(n) == self.video;
        (0..self.streams.len())
            .filter(|&n| self.media(n).is_some_and(|m| !m.gone) && !listed(n))
            .map(|n| format!("{:?} did not start in time to be included in HLS", self.tracks[n].codec))
            .collect()
    }

    fn finish(&mut self, _out: &mut Vec<u8>) -> Vec<Patch> {
        for n in 0..self.streams.len() {
            let mut pieces = Vec::new();
            match &mut self.streams[n] {
                Stream::Text(all) => all.iter_mut().for_each(Cues::finish),
                Stream::Media(m) => m.line.media.finish(&mut pieces),
            }
            pieces.into_iter().for_each(|p| self.piece(n, p));
        }
        self.end_part(true);
        // The sound may reach much further than the picture. If it is only a little it may go in the last one.
        while let (Some(from), Some(most)) = (self.from, self.most) {
            let last = self.streams.iter().filter_map(|s| if let Stream::Media(m) = s { m.waiting.back()?.pts } else { None }).max();
            if last.is_none_or(|last| last - from <= most + SECOND / 10) {
                break;
            }
            let pictures = self.video.and_then(|v| self.media(v)).map_or(0, |m| m.waiting.len());
            self.part(Cut { at: from + most, pictures }, false);
        }
        if let Some(at) = self.from {
            self.part(Cut { at, pictures: 0 }, true);
        }
        Vec::new()
    }
}
