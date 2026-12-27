//! HLS (RFC 8216) med bitar i fMP4 och undertexter i WebVTT. Alla listor har samma
//! bitar, med samma nummer och samma längd:
//!
//! ```text
//! film.m3u8              huvudlistan
//! film-main.m3u8         bilden, och ljudet när det bara finns ett
//! film-main-init.mp4     det avkodaren behöver veta
//! film-main-00000.m4s    en bit
//! film-audio1.m3u8 ...   ljuden för sig, när de är flera
//! film-text1.m3u8 ...    undertexterna
//! ```
//!
//! Huvudlistan kommer sist, så att allt den pekar på redan finns.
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

/// Tiden noll ligger så här långt in, så att bilder som avkodas före den ryms.
const AHEAD: i64 = SECOND;
/// Så mycket kortare än önskat får en bit vara, när nyckelbilden kommer då.
const EARLY: i64 = SECOND / 5;
/// Så länge väntar en bild på ljudet bredvid.
const PATIENCE: i64 = SECOND;
/// Så länge får den första biten vänta på en nyckelbild, i sekunder.
const FIRST: f64 = 20.0;
/// Ingen bit får bli mer än så längre än det listan lovar.
const ROUNDING: i64 = SECOND * 2 / 5;

struct Media {
    line: Line,
    waiting: VecDeque<Piece>,
    gone: bool,
    /// Beskrivningen för det senaste som kom.
    setup: Option<usize>,
}

enum Stream {
    Media(Box<Media>),
    Text(Vec<Cues>),
}

/// En spellista: bild och ljud, ett ljud, eller en undertext.
struct List {
    name: String,
    lines: Vec<usize>,
    /// Undertexten, och vilken av sidorna i spåret.
    page: Option<(usize, usize)>,
    /// Så många beskrivningar är skrivna.
    inits: u32,
    /// Bitar i sekunden: högst, och allt som är skrivet.
    peak: f64,
    bytes: u64,
}

/// En bit, i alla listor.
struct Part {
    number: u64,
    seconds: f64,
    /// Något i den har en ny beskrivning.
    broken: bool,
    /// Beskrivningen som gäller, i varje lista.
    inits: Vec<u32>,
}

/// Här ska biten sluta: tiden, och så många av de bilder som väntar.
struct Cut {
    at: i64,
    pictures: usize,
}

pub struct Hls {
    master: String,
    prefix: String,
    wish: i64,
    /// Längre får ingen bit bli, var nyckelbilderna än ligger.
    most: Option<i64>,
    /// Där den förra bilden började, och det längsta av de två senaste stegen: är tiderna
    /// avrundade är vartannat lite för kort.
    before: Option<i64>,
    steps: [i64; 2],
    window: usize,
    streams: Vec<Stream>,
    tracks: Vec<Track>,
    lists: Vec<List>,
    video: Option<usize>,
    /// Var biten börjar, och skillnaden mellan när bilder visas och avkodas.
    from: Option<i64>,
    delay: i64,
    cut: Option<Cut>,
    /// En beskrivning har bytts, så biten ska sluta så fort det går.
    hurry: bool,
    /// Det listorna lovar att ingen bit är längre än, i sekunder.
    target: Option<i64>,
    parts: VecDeque<Part>,
    count: u64,
    breaks: u64,
    seconds: f64,
    leaves: Vec<Leaf>,
}

/// Namnet så som det får stå i en lista.
fn uri(name: &str) -> String {
    let plain = |b: u8| b.is_ascii_alphanumeric() || b"-_.~".contains(&b);
    name.bytes().map(|b| if plain(b) { char::from(b).to_string() } else { format!("%{b:02X}") }).collect()
}

/// En text inom citattecken.
fn quoted(text: &str) -> String {
    text.chars().filter(|c| *c != '"' && !c.is_control()).collect()
}

impl Hls {
    /// `name` är huvudlistans namn. De andra börjar likadant.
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
            // Hellre en bit som inte börjar på en nyckelbild än en som är för lång.
            let late = match self.most {
                // Med nästa bild också blir den för lång.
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
                // Den nya bilden tar över där den gamla slutar.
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

    /// Skriver biten om den ska sluta och allt är framme. Med `now` väntar vi inte.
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

    /// Vilka listor det blir. Bestäms när den första biten är klar.
    fn arrange(&mut self) {
        let list = |name: String, lines: Vec<usize>, page| List { name, lines, page, inits: 0, peak: 0.0, bytes: 0 };
        // Numret i namnet räknar också de tysta, så att det går att veta vilket det är.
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

    /// Spår som har bytts mot andra av samma sort. Svarar om något ändrades i listan.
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
        // Ljudet kom i gång först nu.
        let sounds = self.lists.iter().flat_map(|l| &l.lines).any(|&n| self.media(n).is_some_and(|m| !m.line.video));
        if list == 0 && self.video.is_some() && !sounds && let Some(new) = (0..self.streams.len()).find(|&n| free(self, n)) {
            self.lists[0].lines.push(new);
            changed = true;
        }
        changed
    }

    /// Skriver biten som slutar här, i alla listor. Med `all` är det den sista.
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
            // Spår utan något i sig än har ingen beskrivning.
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
            // Löftet räknas i hela sekunder, avrundat som i standarden.
            Some(most) => (seconds.max(most as f64 / SECOND as f64).round() as i64).max(1),
            None => (seconds.max(self.wish as f64 / SECOND as f64) - 0.001).ceil() as i64,
        });
        self.slide();
        for n in 0..self.lists.len() {
            let text = self.playlist(n, all);
            self.leaves.push((format!("{}{}.m3u8", self.prefix, self.lists[n].name), Some(text.into_bytes())));
        }
        // Den sista gången är takten känd.
        if first || all {
            let text = self.master();
            self.leaves.push((self.master.clone(), Some(text.into_bytes())));
        }
    }

    fn texts(&mut self, from: i64, to: i64) {
        for n in 0..self.lists.len() {
            let Some((stream, page)) = self.lists[n].page else { continue };
            let Some(Stream::Text(all)) = self.streams.get_mut(stream) else { continue };
            // Tiden i texten räknas från filmens början, och den ligger så här långt in.
            let text = format!("WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:{AHEAD},LOCAL:00:00:00.000\n\n{}", all[page].between(from, to));
            self.leaves.push((format!("{}{}-{:05}.vtt", self.prefix, self.lists[n].name, self.count), Some(text.into_bytes())));
        }
    }

    /// Det som inte är med i någon lista sparas inte.
    fn drop_unlisted(&mut self, before: i64) {
        let listed: Vec<usize> = self.lists.iter().flat_map(|l| l.lines.iter().copied()).collect();
        for (n, stream) in self.streams.iter_mut().enumerate() {
            if let Stream::Media(m) = stream && !listed.contains(&n) {
                while m.waiting.pop_front_if(|p| p.pts.is_none_or(|t| t < before)).is_some() {}
            }
        }
    }

    /// Tar bort det gamla ur listorna, och filerna en stund senare: någon kan läsa dem.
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
            // Två i samma grupp får inte heta lika.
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
        // En grupp för varje format, för den som bara kan ett av dem. Det föreslagna först.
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
            // Listan själv, och det tyngsta av ljuden i gruppen.
            let own = |l: &&&List| apart && l.name != main.name && self.kind(l.lines[0]) == *kind;
            let extra = |of: fn(&List) -> f64| sounds.iter().filter(own).map(|l| of(l)).fold(0.0, f64::max);
            let (peak, bytes) = (main.peak + extra(|l| l.peak), main.bytes as f64 + extra(|l| l.bytes as f64));
            let mut kinds: Vec<String> = main.lines.iter().filter_map(|&n| self.kind(n)).collect();
            kinds.extend(kind.clone().filter(|k| !kinds.contains(k)));
            let _ = write!(out, "#EXT-X-STREAM-INF:BANDWIDTH={},AVERAGE-BANDWIDTH={},CODECS=\"{}\"{shape}", (peak as u64).max(1), (bytes * 8.0 / seconds) as u64, kinds.join(","));
            if apart {
                let _ = write!(out, ",AUDIO=\"{group}\"");
            }
            // Utan bild är varje ljud sin egen variant.
            let list = if self.video.is_some() { main } else { sounds.iter().copied().find(|l| self.kind(l.lines[0]) == *kind).unwrap_or(main) };
            let _ = write!(out, "\n{}{}.m3u8\n", uri(&self.prefix), list.name);
        }
        out
    }

    /// Formatet just nu, så som det står i CODECS.
    fn kind(&self, stream: usize) -> Option<String> {
        let line = &self.media(stream)?.line;
        line.setups().get(line.now)?.format(line.media.track.codec)
    }
}

fn init_name(name: &str, number: u32) -> String {
    if number <= 1 { format!("{name}-init.mp4") } else { format!("{name}-init{number}.mp4") }
}

impl Media {
    /// Lägger de första som väntar i nästa bit. Svarar om beskrivningen är ny.
    fn fill(&mut self, count: usize) -> bool {
        let line = &mut self.line;
        let pieces: Vec<Piece> = self.waiting.drain(..count).collect();
        let Some(first) = pieces.first() else { return false };
        // Första gången finns det ingen tidigare, och då gäller spårets egen beskrivning.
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
    /// Så långt räcker det som är taget, på inspelningens tidslinje.
    fn until(&self) -> i64 {
        // Det sista visas så här långt efter att det avkodas.
        let shift = self.base.map_or(0, |b| if self.video { b.1 } else { b.0 });
        self.end * SECOND / self.scale.max(1) + shift
    }

    /// Det som är skrivet behövs inte mer. Bara den vanligaste längden sparas.
    fn forget(&mut self) {
        if self.video && self.rate.is_none() {
            // Längderna är ofta avrundade var för sig, men inte sammanlagt.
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
            .map(|n| format!("{:?} kom inte i gång i tid för att vara med i HLS", self.tracks[n].codec))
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
        // Ljudet kan räcka mycket längre än bilden. Är det bara lite får det vara med i den sista.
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
