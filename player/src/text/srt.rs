//! SRT, or SubRip. The format has no standard: times with an arrow, and a
//! few tags borrowed from HTML.
use super::ass::Borrowed;
use super::{Content, Cue, Lines, Place, Rgba, Style, Text};

/// A whole file. A new text begins at every line with times, even if the number or
/// the empty line before it is missing.
pub fn file(text: &str) -> Vec<Cue> {
    let cue = |(start, end, text): (i64, i64, String)| Some(Cue { start, end: Some(end), content: Content::Text(body(&text)?) });
    let mut cues: Vec<Cue> = parts(text).into_iter().filter_map(cue).collect();
    cues.sort_by_key(|c| c.start);
    cues
}

/// Start, end and content of each text, in the order they appear.
pub(super) fn parts(text: &str) -> Vec<(i64, i64, String)> {
    let lines: Vec<&str> = text.lines().collect();
    let times: Vec<(usize, i64, i64)> =
        lines.iter().enumerate().filter_map(|(n, l)| timing(l).map(|(a, b)| (n, a, b))).collect();
    let mut parts = Vec::new();
    for (n, &(at, start, end)) in times.iter().enumerate() {
        let mut to = lines.len();
        if let Some(next) = times.get(n + 1) {
            to = next.0;
            // The number belongs to the next text, if it stands by itself or is ours plus one.
            let number = |at: usize| lines[at].trim().parse::<u32>().ok();
            let ours = at.checked_sub(1).and_then(number);
            let last = number(to - 1).filter(|_| to > at + 1);
            let alone = to == at + 2 || lines[to - 2].trim().is_empty();
            if last.is_some_and(|n| alone || ours.is_some_and(|o| o.checked_add(1) == Some(n))) {
                to -= 1;
            }
        }
        if end > start {
            parts.push((start, end, lines[at + 1..to].join("\n")));
        }
    }
    parts
}

fn timing(line: &str) -> Option<(i64, i64)> {
    let (start, end) = line.split_once("-->")?;
    // There can be coordinates after the time.
    Some((time(start.trim())?, time(end.split_whitespace().next()?)?))
}

/// `HH:MM:SS,mmm`. A point works too, and the hours can be missing.
pub(crate) fn time(text: &str) -> Option<i64> {
    let (clock, part) = text.split_once([',', '.']).unwrap_or((text, "0"));
    let mut seconds = 0u64;
    let fields: Vec<&str> = clock.split(':').collect();
    if !(2..=3).contains(&fields.len()) {
        return None;
    }
    for field in fields {
        seconds = seconds * 60 + field.trim().parse::<u32>().ok().map(u64::from)?;
    }
    let part = part.trim();
    if part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let milli = part.bytes().chain(*b"00").take(3).fold(0, |v, b| v * 10 + u64::from(b - b'0'));
    Some(((seconds * 1000 + milli) * 90) as i64)
}

/// The text in a cue. Gives nothing when it is empty.
pub fn body(text: &str) -> Option<Text> {
    let borrowed = Borrowed::new();
    let (mut lines, mut place) = (Lines::default(), Place::default());
    let mut style = Style::default();
    // The style before each open tag, so that it can be restored.
    let mut open: Vec<(String, Style)> = Vec::new();
    let mut rest = text;
    let mut closes = true;
    while let Some(c) = rest.chars().next() {
        if c == '<'
            && let Some((name, attributes, length)) = tag(rest)
        {
            if let Some(name) = name.strip_prefix('/') {
                if let Some(at) = open.iter().rposition(|t| t.0 == name) {
                    style = open[at].1.clone();
                    // Tags opened after it still apply.
                    let later: Vec<_> = open.drain(at..).skip(1).collect();
                    for (n, (name, _)) in later.into_iter().enumerate() {
                        let before = style.clone();
                        set(&name, "", &mut style);
                        open.insert(at + n, (name, before));
                    }
                }
            } else if open.len() < 100 {
                open.push((name.clone(), style.clone()));
                set(&name, attributes, &mut style);
            }
            rest = &rest[length..];
            continue;
        }
        if closes && rest.starts_with("{\\") {
            if let Some(end) = rest.find('}') {
                borrowed.apply(&rest[1..end], &mut style, &mut place);
                rest = &rest[end + 1..];
                continue;
            }
            closes = false;
        }
        if rest.starts_with("\\N") {
            lines.new_line();
            rest = &rest[2..];
            continue;
        }
        match c {
            '\n' => lines.new_line(),
            c => lines.push(c, &style),
        }
        rest = &rest[c.len_utf8()..];
    }
    let text = Text { lines: lines.finish(), place, ..Text::default() };
    (!text.is_empty()).then_some(text)
}

/// The name, the rest of the tag and how long it is. Anything else with `<` is ordinary text.
fn tag(text: &str) -> Option<(String, &str, usize)> {
    let end = text.bytes().take(300).position(|b| b == b'>')?;
    let inside = text[1..end].trim();
    let split = inside.find(char::is_whitespace).unwrap_or(inside.len());
    let name = inside[..split].to_ascii_lowercase();
    let known = matches!(name.trim_start_matches('/'), "b" | "i" | "u" | "s" | "font");
    known.then(|| (name, &inside[split..], end + 1))
}

fn set(name: &str, attributes: &str, style: &mut Style) {
    match name {
        "b" => style.bold = true,
        "i" => style.italic = true,
        "u" => style.underline = true,
        "s" => style.strike = true,
        "font" => {
            if let Some(color) = attribute(attributes, "color").and_then(html_color) {
                style.color = Some(color);
            }
            if let Some(face) = attribute(attributes, "face") {
                style.font = Some(face.to_string());
            }
        }
        _ => {}
    }
}

fn attribute<'a>(text: &'a str, name: &str) -> Option<&'a str> {
    let at = text.to_ascii_lowercase().find(name)?;
    let value = text[at + name.len()..].trim_start().strip_prefix('=')?.trim_start();
    match value.chars().next()? {
        quote @ ('"' | '\'') => value[1..].split(quote).next(),
        _ => value.split_whitespace().next(),
    }
}

/// `#rrggbb`, `#rgb` or one of the names in HTML.
pub(super) fn html_color(text: &str) -> Option<Rgba> {
    let text = text.trim().to_ascii_lowercase();
    let hex = text.trim_start_matches('#');
    if let Ok(value) = u32::from_str_radix(hex, 16) {
        let [_, r, g, b] = value.to_be_bytes();
        match hex.len() {
            6 => return Some([r, g, b, 255]),
            3 => return Some([(value >> 8) as u8 * 17, (value >> 4 & 15) as u8 * 17, (value & 15) as u8 * 17, 255]),
            _ => {}
        }
    }
    let value: u32 = match text.as_str() {
        "black" => 0x000000,
        "silver" => 0xc0c0c0,
        "gray" | "grey" => 0x808080,
        "white" => 0xffffff,
        "maroon" => 0x800000,
        "red" => 0xff0000,
        "purple" => 0x800080,
        "fuchsia" | "magenta" => 0xff00ff,
        "green" => 0x008000,
        "lime" => 0x00ff00,
        "olive" => 0x808000,
        "yellow" => 0xffff00,
        "navy" => 0x000080,
        "blue" => 0x0000ff,
        "teal" => 0x008080,
        "aqua" | "cyan" => 0x00ffff,
        "orange" => 0xffa500,
        "pink" => 0xffc0cb,
        _ => return None,
    };
    let [_, r, g, b] = value.to_be_bytes();
    Some([r, g, b, 255])
}
