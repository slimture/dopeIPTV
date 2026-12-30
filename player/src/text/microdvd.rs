//! MicroDVD, in files that end in `.sub`. The times are frame numbers in the film,
//! so the frame rate must be known: `{0}{25}Text|and the next line`.
use super::{Align, Content, Cue, DEFAULT_LENGTH, Lines, Place, Rgba, SECOND, Style, Text};

/// How many frames per second when neither the file nor the film says anything.
pub const USUAL: f64 = 24_000.0 / 1001.0;

/// The first and last frame, and the rest of the line.
fn frames(line: &str) -> Option<(i64, Option<i64>, &str)> {
    let (start, rest) = line.trim_start().strip_prefix('{')?.split_once('}')?;
    let (end, rest) = rest.strip_prefix('{')?.split_once('}')?;
    let number = |text: &str| text.trim().parse::<u32>().ok().map(i64::from);
    let end = if end.trim().is_empty() { None } else { Some(number(end)?) };
    Some((number(start)?, end, rest))
}

fn lines(text: &str) -> impl Iterator<Item = &str> {
    text.lines().map(str::trim).filter(|l| !l.is_empty())
}

pub fn is(text: &str) -> bool {
    lines(text).take(5).any(|l| frames(l).is_some())
}

/// The frame rate, when it is on a line of its own first.
pub fn rate(text: &str) -> Option<f64> {
    let (start, end, rate) = lines(text).find_map(frames)?;
    let rate = rate.trim().replace(',', ".").parse().ok().filter(|r| (5.0..=300.0).contains(r));
    rate.filter(|_| start <= 1 && end.is_none_or(|e| e <= 1))
}

/// `given` is the film's frame rate. The one in the file takes precedence.
pub fn file(text: &str, given: Option<f64>) -> Vec<Cue> {
    let own = rate(text);
    let rate = own.or(given.filter(|r| *r > 0.0)).unwrap_or(USUAL);
    let time = |frame: i64| (frame as f64 * SECOND as f64 / rate).round() as i64;
    let mut usual = Look::default();
    if let Some(rest) = lines(text).find_map(|l| l.strip_prefix("{DEFAULT}{}")) {
        usual.codes(rest);
    }
    let mut cues: Vec<_> = lines(text)
        .filter_map(frames)
        .skip(own.is_some().into())
        .filter(|(start, end, _)| end.is_none_or(|end| end > *start))
        .filter_map(|(start, end, rest)| Some(Cue { start: time(start), end: end.map(time), content: Content::Text(body(rest, &usual)?) }))
        .collect();
    cues.sort_by_key(|c| c.start);
    // Without an end it applies until the next one, but not indefinitely.
    for n in 0..cues.len() {
        if cues[n].end.is_none() {
            let start = cues[n].start;
            let next = cues[n + 1..].iter().map(|c| c.start).find(|s| *s > start);
            cues[n].end = Some(next.unwrap_or(i64::MAX).min(start + DEFAULT_LENGTH));
        }
    }
    cues
}

#[derive(Debug, Clone, Default)]
struct Look {
    style: Style,
    top: bool,
}

/// `$BBGGRR`.
fn color(value: &str) -> Option<Rgba> {
    let digits = value.trim().strip_prefix('$')?;
    let [_, b, g, r] = u32::from_str_radix(digits, 16).ok().filter(|_| digits.len() == 6)?.to_be_bytes();
    Some([r, g, b, 255])
}

impl Look {
    /// Reads the codes first on the line, like `{y:i}`. Gives the rest, and whether they applied to all lines.
    /// The size is in pixels on an unknown screen and is left alone, as is the character set.
    fn codes<'a>(&mut self, mut line: &'a str) -> (&'a str, Vec<(char, &'a str)>) {
        let mut all = Vec::new();
        while let Some((code, rest)) = line.strip_prefix('{').and_then(|l| l.split_once('}'))
            && let Some((name, value)) = code.split_once(':')
            && let (Some(name), true) = (name.trim().chars().next(), name.trim().chars().count() == 1)
        {
            line = rest;
            self.set(name, value);
            if name.is_uppercase() {
                all.push((name, value));
            }
        }
        (line, all)
    }

    fn set(&mut self, name: char, value: &str) {
        match name.to_ascii_lowercase() {
            'y' => {
                for part in value.split(',') {
                    match part.trim().to_ascii_lowercase().as_str() {
                        "i" => self.style.italic = true,
                        "b" => self.style.bold = true,
                        "u" => self.style.underline = true,
                        "s" => self.style.strike = true,
                        _ => {}
                    }
                }
            }
            'c' => self.style.color = color(value).or(self.style.color),
            'f' if !value.trim().is_empty() => self.style.font = Some(value.trim().into()),
            'p' => self.top = value.trim() == "0",
            _ => {}
        }
    }
}

fn body(text: &str, usual: &Look) -> Option<Text> {
    let (mut lines, mut whole) = (Lines::default(), usual.clone());
    let mut top = whole.top;
    for (n, line) in text.split('|').enumerate() {
        if n > 0 {
            lines.new_line();
        }
        // An uppercase letter applies to the rest of the cue, and a lowercase one only to the line.
        let mut look = whole.clone();
        let (mut line, all) = look.codes(line);
        all.into_iter().for_each(|(name, value)| whole.set(name, value));
        if let Some(rest) = line.strip_prefix('/') {
            (line, look.style.italic) = (rest, true);
        }
        top |= look.top;
        line.trim().chars().for_each(|c| lines.push(c, &look.style));
    }
    let place = Place { vertical: if top { Align::Start } else { Align::End }, ..Place::default() };
    let text = Text { lines: lines.finish(), place, ..Text::default() };
    (!text.is_empty()).then_some(text)
}
