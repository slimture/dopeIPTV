//! Subtitles as WebVTT (W3C): a whole file, or what is shown in a segment of HLS.
use super::Unit;
use super::container::Container;
use super::disk::Patch;
use super::timeline::SECOND;
use crate::demux::{Codec, Packet, PageKind, Track};
use crate::text::{Align, Content, Cue, Decoder, Event, Height, Span, Text};
use std::fmt::Write;

/// The last text is shown this long, when nothing says when it is to go.
const LAST: i64 = 4 * SECOND;
/// Teletext has 25 rows. What lies further down than this may be at the very bottom.
const ROWS: u32 = 25;
const LOW: u8 = 17;

struct Line {
    start: i64,
    end: Option<i64>,
    /// Disappears when the next page comes.
    paged: bool,
    /// May continue in the next segment.
    split: bool,
    text: Text,
}

/// The texts from a track, or from a page in a track.
pub struct Cues {
    decoder: Decoder,
    lines: Vec<Line>,
    front: i64,
}

/// The pages in a track that are subtitles. The start page of teletext is not.
pub fn pages(track: &Track) -> Vec<usize> {
    if track.pages.is_empty() {
        return if track.codec == Codec::Teletext { Vec::new() } else { vec![0] };
    }
    let shown = |n: &usize| !matches!(track.pages[*n].kind, PageKind::Teletext { subtitle: false, .. });
    (0..track.pages.len()).filter(shown).collect()
}

impl Cues {
    pub fn new(track: &Track, page: usize) -> Option<Self> {
        Some(Self { decoder: Decoder::new(track, page)?, lines: Vec::new(), front: i64::MIN })
    }

    pub fn take(&mut self, unit: &Unit) {
        let packet = Packet {
            data: unit.data.clone(), duration: unit.duration.map(|d| d.max(0) as u64), settings: unit.settings.clone(), discontinuity: unit.fresh,
            ..Packet::default()
        };
        self.front = self.front.max(unit.order);
        let events = self.decoder.decode(&packet, Some(unit.pts.unwrap_or(unit.order)));
        events.into_iter().for_each(|e| self.event(e));
    }

    fn event(&mut self, event: Event) {
        let (cue, paged) = match event {
            Event::Cue(cue) => (cue, false),
            Event::Again(cue) => return self.again(cue),
            Event::Page(cue) => (cue, true),
            Event::Clear(time) => return self.clear(time),
        };
        let Content::Text(text) = cue.content else { return };
        if paged {
            // Teletext sends the same page over and over again.
            let same = self.lines.iter_mut().rfind(|l| l.paged).filter(|l| l.end.is_none_or(|e| e >= cue.start) && l.text == text);
            if let Some(line) = same {
                line.end = cue.end;
                return;
            }
            self.clear(cue.start);
        }
        if cue.end.is_none_or(|e| e > cue.start) {
            self.lines.push(Line { start: cue.start, end: cue.end, paged, split: false, text });
        }
    }

    /// A text that is split between two segments becomes one.
    fn again(&mut self, cue: Cue) {
        let Content::Text(text) = cue.content else { return };
        let same = self.lines.iter_mut().rfind(|l| !l.paged && l.text == text && l.start <= cue.start && l.end.is_none_or(|e| e >= cue.start));
        match same {
            Some(line) => line.end = line.end.zip(cue.end).map(|(a, b)| a.max(b)),
            None => self.lines.push(Line { start: cue.start, end: cue.end, paged: false, split: true, text }),
        }
    }

    fn clear(&mut self, time: i64) {
        self.lines.iter_mut().filter(|l| l.paged && l.end.is_none_or(|e| e > time)).for_each(|l| l.end = Some(time));
        self.lines.retain(|l| l.end.is_none_or(|e| e > l.start));
    }

    pub fn finish(&mut self) {
        let events = self.decoder.finish();
        events.into_iter().for_each(|e| self.event(e));
    }

    /// What is shown between two times. What has no certain end yet
    /// continues in the next segment.
    pub fn between(&mut self, from: i64, to: i64) -> String {
        let mut out = String::new();
        self.lines.sort_by_key(|l| l.start);
        for line in self.lines.iter_mut().filter(|l| l.start < to && l.end.is_none_or(|e| e > from)) {
            let open = line.end.is_none_or(|e| line.paged && e > to);
            write_cue(line.start, line.end.filter(|_| !open).unwrap_or(to), &line.text, &mut out);
            if open {
                line.start = to;
            }
        }
        self.lines.retain(|l| l.end.is_none_or(|e| e > to));
        out
    }

    /// What can no longer change. With `all` nothing more comes.
    fn settled(&mut self, all: bool) -> String {
        let mut out = String::new();
        let ready = |l: &Line| all || l.end.is_some_and(|e| if l.split { e < self.front } else { !l.paged || e <= self.front });
        self.lines.sort_by_key(|l| l.start);
        let count = self.lines.iter().take_while(|l| ready(l)).count();
        for line in self.lines.drain(..count) {
            write_cue(line.start, line.end.unwrap_or(line.start + LAST), &line.text, &mut out);
        }
        out
    }
}

fn clock(time: i64) -> String {
    let ms = (time.max(0) + 45) / 90;
    format!("{:02}:{:02}:{:02}.{:03}", ms / 3_600_000, ms / 60_000 % 60, ms / 1000 % 60, ms % 1000)
}

fn write_cue(start: i64, end: i64, text: &Text, out: &mut String) {
    let lines: Vec<String> = text.lines.iter().map(|l| l.spans.iter().map(span).collect::<String>()).collect();
    // An empty line would end the text.
    let lines: Vec<&str> = lines.iter().map(|l| l.trim()).filter(|l| !l.is_empty()).collect();
    if end <= 0 || lines.is_empty() {
        return;
    }
    let _ = write!(out, "{} --> {}{}\n{}\n\n", clock(start), clock(end), place(text), lines.join("\n"));
}

fn span(span: &Span) -> String {
    let mut text = span.text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;");
    if text.trim().is_empty() {
        return text;
    }
    let style = &span.style;
    for (on, tag) in [(style.bold, "b"), (style.italic, "i"), (style.underline, "u")] {
        if on {
            text = format!("<{tag}>{text}</{tag}>");
        }
    }
    // The colors that exist in the format, and in teletext. White is the usual one.
    let name = style.color.and_then(|[r, g, b, _]| match [r, g, b].map(|c| c > 127) {
        _ if [r, g, b].iter().any(|c| (32..224).contains(c)) => None,
        [true, true, false] => Some("yellow"),
        [false, true, true] => Some("cyan"),
        [false, true, false] => Some("lime"),
        [true, false, true] => Some("magenta"),
        [true, false, false] => Some("red"),
        [false, false, true] => Some("blue"),
        _ => None,
    });
    name.map_or(text.clone(), |name| format!("<c.{name}>{text}</c>"))
}

fn place(text: &Text) -> String {
    let mut out = String::new();
    let part = |v: f32| (v.clamp(0.0, 1.0) * 100.0).round();
    if let Some((row, _)) = text.lines.iter().find(|l| !l.plain().trim().is_empty()).and_then(|l| l.cell) {
        if row < LOW {
            let _ = write!(out, " line:{}%", u32::from(row) * 100 / ROWS);
        }
        return out;
    }
    let place = &text.place;
    let _ = match (place.y, place.vertical) {
        (Some(Height::Row(row)), _) => write!(out, " line:{row}"),
        (Some(Height::Part(y)), Align::Start) => write!(out, " line:{}%", part(y)),
        (Some(Height::Part(y)), Align::Center) => write!(out, " line:{}%,center", part(y)),
        (Some(Height::Part(y)), Align::End) => write!(out, " line:{}%,end", part(y)),
        (None, Align::Start) => write!(out, " line:0"),
        (None, Align::Center) => write!(out, " line:50%,center"),
        (None, Align::End) => Ok(()),
    };
    if let Some(x) = place.x {
        let _ = write!(out, " position:{}%", part(x));
    }
    match place.horizontal {
        Align::Start => out.push_str(" align:start"),
        Align::End => out.push_str(" align:end"),
        Align::Center => {}
    }
    out
}

/// One single track, as a whole file.
pub struct VttFile {
    /// Which of all pages with subtitles is to be included.
    wanted: usize,
    seen: usize,
    streams: usize,
    cues: Option<(usize, Cues)>,
    begun: bool,
}

impl VttFile {
    pub fn new(wanted: usize) -> Self {
        Self { wanted, seen: 0, streams: 0, cues: None, begun: false }
    }

    fn drain(&mut self, all: bool, out: &mut Vec<u8>) {
        if !std::mem::replace(&mut self.begun, true) {
            out.extend(b"WEBVTT\n\n");
        }
        if let Some((_, cues)) = &mut self.cues {
            out.extend(cues.settled(all).into_bytes());
        }
    }
}

impl Container for VttFile {
    fn add(&mut self, track: &Track) -> usize {
        self.streams += 1;
        if !track.codec.is_video() {
            let pages = pages(track);
            if let Some(&page) = self.wanted.checked_sub(self.seen).and_then(|n| pages.get(n)) {
                self.cues = Cues::new(track, page).map(|c| (self.streams - 1, c));
            }
            self.seen += pages.len();
        }
        self.streams - 1
    }

    fn write(&mut self, stream: usize, unit: Unit, out: &mut Vec<u8>) {
        if let Some((_, cues)) = self.cues.as_mut().filter(|c| c.0 == stream) {
            cues.take(&unit);
        }
        self.drain(false, out);
    }

    fn omitted(&self) -> Vec<String> {
        if self.cues.is_none() { vec!["the text track does not exist".into()] } else { Vec::new() }
    }

    fn finish(&mut self, out: &mut Vec<u8>) -> Vec<Patch> {
        self.cues.iter_mut().for_each(|c| c.1.finish());
        self.drain(true, out);
        Vec::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Each segment is a whole file with what is shown in it, so the same text comes several times.
    #[test]
    fn en_delad_text_blir_en() {
        let mut file = VttFile::new(0);
        file.add(&Track::new(1, Codec::Ttml));
        let mut out = Vec::new();
        for n in 0..6i64 {
            let words = [(1.0, 1.6, "ett"), (1.6, 4.2, "lång"), (4.2, 5.0, "sist")];
            let rows: String = words.iter().filter(|w| w.0 < n as f64 + 1.0 && w.1 > n as f64).map(|(a, b, t)| format!("<p begin=\"{a}s\" end=\"{b}s\">{t}</p>")).collect();
            let at = n * SECOND;
            // The player's clock shows ten seconds more than that of the file.
            let unit = Unit {
                pts: Some(at + 10 * SECOND), order: at + 10 * SECOND, duration: Some(SECOND), settings: at.to_string().into_bytes(),
                data: format!("<tt><body><div>{rows}</div></body></tt>").into_bytes(), ..Unit::default()
            };
            file.write(0, unit, &mut out);
        }
        file.finish(&mut out);
        assert_eq!(String::from_utf8(out).unwrap(), "WEBVTT\n\n00:00:11.000 --> 00:00:11.600\nett\n\n00:00:11.600 --> 00:00:14.200\nlång\n\n00:00:14.200 --> 00:00:15.000\nsist\n\n");
    }
}
