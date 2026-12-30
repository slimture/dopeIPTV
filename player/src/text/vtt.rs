//! WebVTT (W3C). Style sheets and regions in the file are skipped.
use super::srt::time;
use super::{Align, Content, Cue, Height, Lines, Place, Rgba, Style, Text, Writing};

pub fn file(text: &str) -> Vec<Cue> {
    let cue = |raw: Raw| {
        let text = body(&raw.body, raw.settings)?;
        Some(Cue { start: raw.start, end: Some(raw.end), content: Content::Text(text) })
    };
    let mut cues: Vec<Cue> = raw(text).into_iter().filter_map(cue).collect();
    cues.sort_by_key(|c| c.start);
    cues
}

/// A text as it is in the file, with times in 90 kHz.
pub struct Raw<'a> {
    pub start: i64,
    pub end: i64,
    pub settings: &'a str,
    pub body: String,
}

pub fn raw(text: &str) -> Vec<Raw<'_>> {
    let mut cues = Vec::new();
    // Empty lines separate the parts.
    let mut lines = text.lines().peekable();
    while let Some(line) = lines.next() {
        let Some((start, end, settings)) = timing(line) else {
            // The name of a text is the line before the times. Comments and
            // style sheets apply until the next empty line.
            if starts_block(line) {
                while lines.next_if(|l| !l.trim().is_empty()).is_some() {}
            }
            continue;
        };
        let mut content = Vec::new();
        while let Some(line) = lines.next_if(|l| !l.is_empty() && !l.contains("-->")) {
            content.push(line);
        }
        if end > start {
            cues.push(Raw { start, end, settings, body: content.join("\n") });
        }
    }
    cues
}

fn starts_block(line: &str) -> bool {
    let word = line.split_whitespace().next().unwrap_or("");
    matches!(word, "NOTE" | "STYLE" | "REGION") || word.starts_with("WEBVTT")
}

fn timing(line: &str) -> Option<(i64, i64, &str)> {
    let (start, rest) = line.split_once("-->")?;
    let rest = rest.trim_start();
    let end = rest.find(char::is_whitespace).unwrap_or(rest.len());
    Some((time(start.trim())?, time(&rest[..end])?, &rest[end..]))
}

/// The text in a cue, with what is after the times.
pub fn body(text: &str, settings: &str) -> Option<Text> {
    let mut lines = Lines::default();
    let mut open: Vec<(&str, Style)> = Vec::new();
    let mut style = Style::default();
    let mut rest = text;
    while let Some(c) = rest.chars().next() {
        let mut length = c.len_utf8();
        match c {
            '<' => {
                // A tag without an end takes the rest with it.
                let end = rest.find('>').unwrap_or(rest.len());
                length = (end + 1).min(rest.len());
                let inside = &rest[1..end];
                if let Some(name) = inside.strip_prefix('/') {
                    if let Some(at) = open.iter().rposition(|t| t.0 == name.trim() || name.is_empty()) {
                        style = open.swap_remove(at).1;
                        open.truncate(at);
                    }
                } else if open.len() < 100 {
                    let word = inside.split_whitespace().next().unwrap_or("");
                    let mut parts = word.split('.');
                    let name = parts.next().unwrap_or("");
                    if matches!(name, "b" | "i" | "u" | "c" | "v" | "lang" | "ruby" | "rt") {
                        open.push((name, style.clone()));
                        match name {
                            "b" => style.bold = true,
                            "i" => style.italic = true,
                            "u" => style.underline = true,
                            _ => {}
                        }
                        parts.for_each(|class| paint(class, &mut style));
                    }
                }
            }
            '&' => {
                let (c, used) = entity(rest).unwrap_or(('&', 1));
                lines.push(c, &style);
                length = used;
            }
            '\n' => lines.new_line(),
            c => lines.push(c, &style),
        }
        rest = &rest[length..];
    }
    let text = Text { lines: lines.finish(), place: place(settings), ..Text::default() };
    (!text.is_empty()).then_some(text)
}

/// The colors that exist from the start: `yellow` for the text and `bg_blue` behind it.
fn paint(class: &str, style: &mut Style) {
    let (name, back) = class.strip_prefix("bg_").map_or((class, false), |n| (n, true));
    let color: Rgba = match name {
        "white" => [255, 255, 255, 255],
        "lime" => [0, 255, 0, 255],
        "cyan" => [0, 255, 255, 255],
        "red" => [255, 0, 0, 255],
        "yellow" => [255, 255, 0, 255],
        "magenta" => [255, 0, 255, 255],
        "blue" => [0, 0, 255, 255],
        "black" => [0, 0, 0, 255],
        _ => return,
    };
    *if back { &mut style.background } else { &mut style.color } = Some(color);
}

fn entity(text: &str) -> Option<(char, usize)> {
    let end = text.bytes().take(12).position(|b| b == b';')?;
    let name = &text[1..end];
    let c = match name {
        "amp" => '&',
        "lt" => '<',
        "gt" => '>',
        "quot" => '"',
        "apos" => '\'',
        "nbsp" => '\u{a0}',
        "lrm" => '\u{200e}',
        "rlm" => '\u{200f}',
        _ => {
            let number = name.strip_prefix('#')?;
            let value = match number.strip_prefix(['x', 'X']) {
                Some(hex) => u32::from_str_radix(hex, 16).ok()?,
                None => number.parse().ok()?,
            };
            char::from_u32(value).filter(|c| !c.is_control())?
        }
    };
    Some((c, end + 1))
}

/// What is after the times, like `line:10% align:start`.
fn place(settings: &str) -> Place {
    let mut place = Place::default();
    let (mut position, mut anchor) = (None, None);
    for setting in settings.split_whitespace() {
        let Some((name, value)) = setting.split_once(':') else { continue };
        let (value, extra) = value.split_once(',').unwrap_or((value, ""));
        match name {
            "vertical" => match value {
                "rl" => place.writing = Writing::VerticalLeft,
                "lr" => place.writing = Writing::VerticalRight,
                _ => {}
            },
            "line" => {
                let height = match percent(value) {
                    Some(part) => Some(Height::Part(part)),
                    None => value.parse().ok().map(Height::Row),
                };
                if let Some(height) = height {
                    place.y = Some(height);
                    place.vertical = match (extra, height) {
                        ("center", _) => Align::Center,
                        ("end", _) => Align::End,
                        // Lines counted from the bottom: the text grows upward.
                        ("", Height::Row(n)) if n < 0 => Align::End,
                        _ => Align::Start,
                    };
                }
            }
            "position" => {
                position = percent(value).or(position);
                anchor = match extra {
                    "line-left" => Some(Align::Start),
                    "center" => Some(Align::Center),
                    "line-right" => Some(Align::End),
                    _ => anchor,
                };
            }
            "size" => place.width = percent(value).or(place.width),
            "align" => {
                place.justify = match value {
                    "start" | "left" => Align::Start,
                    "end" | "right" => Align::End,
                    _ => Align::Center,
                };
            }
            _ => {}
        }
    }
    place.horizontal = anchor.unwrap_or(place.justify);
    place.x = position;
    place
}

fn percent(text: &str) -> Option<f32> {
    let value: f32 = text.strip_suffix('%')?.parse().ok()?;
    (0.0..=100.0).contains(&value).then_some(value / 100.0)
}
