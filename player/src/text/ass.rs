//! ASS and SSA. The format has no standard: the fields and codes are as in
//! Aegisub's description. Movements, clips and drawn shapes are skipped.
use super::{Align, Content, Cue, Height, Line, Lines, Place, Rgba, Style, Text};
use std::collections::HashMap;

/// The area that measurements are counted in when the file says nothing.
const DEFAULT_SIZE: (f32, f32) = (384.0, 288.0);
const STYLE_FIELDS: &str = "Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, \
    Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, \
    MarginR, MarginV, Encoding";
const OLD_STYLE_FIELDS: &str = "Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, TertiaryColour, BackColour, \
    Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, AlphaLevel, Encoding";
const EVENT_FIELDS: &str = "Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text";
const PACKET_FIELDS: &str = "ReadOrder, Layer, Style, Name, MarginL, MarginR, MarginV, Effect, Text";

/// What applies to all texts in the file.
pub struct Header {
    size: (f32, f32),
    styles: HashMap<String, Named>,
}

#[derive(Clone)]
struct Named {
    style: Style,
    /// As on a numeric keypad: 1 is bottom left, 9 top right.
    align: u8,
    margins: (f32, f32, f32),
}

impl Default for Named {
    fn default() -> Self {
        Self { style: Style::default(), align: 2, margins: (0.0, 0.0, 0.0) }
    }
}

impl Default for Header {
    fn default() -> Self {
        Self { size: DEFAULT_SIZE, styles: HashMap::new() }
    }
}

impl Header {
    pub fn parse(text: &str) -> Self {
        let mut header = Self::default();
        let (mut width, mut height) = (None, None);
        for (section, key, value) in entries(text) {
            if section.eq_ignore_ascii_case("[Script Info]") {
                let size = number(value).filter(|&n| n >= 1.0);
                match key {
                    "PlayResX" => width = size,
                    "PlayResY" => height = size,
                    _ => {}
                }
            }
        }
        header.size = match (width, height) {
            (Some(w), Some(h)) => (w, h),
            (Some(w), None) => (w, w * 3.0 / 4.0),
            (None, Some(h)) => (h * 4.0 / 3.0, h),
            (None, None) => DEFAULT_SIZE,
        };
        let mut fields = None;
        for (section, key, value) in entries(text) {
            let old = section.eq_ignore_ascii_case("[V4 Styles]");
            if !old && !section.eq_ignore_ascii_case("[V4+ Styles]") {
                continue;
            }
            match key {
                "Format" => fields = Some(names(value)),
                "Style" => {
                    let fields = fields.get_or_insert_with(|| names(if old { OLD_STYLE_FIELDS } else { STYLE_FIELDS }));
                    let row = Row { fields, values: value.splitn(fields.len(), ',').map(str::trim).collect() };
                    let name = row.get("Name").trim_start_matches('*').to_string();
                    header.styles.insert(name, header.style(&row, old));
                }
                _ => {}
            }
        }
        header
    }

    fn style(&self, row: &Row, old: bool) -> Named {
        let yes = |key| number(row.get(key)).is_some_and(|n| n != 0.0);
        let scale = number(row.get("ScaleY")).filter(|&s| s > 0.0).unwrap_or(100.0) / 100.0;
        let edge = color(row.get(if old { "TertiaryColour" } else { "OutlineColour" }));
        let boxed = number(row.get("BorderStyle")) == Some(3.0);
        let align = number(row.get("Alignment")).unwrap_or(2.0) as u8;
        Named {
            style: Style {
                color: color(row.get("PrimaryColour")),
                outline: edge.filter(|_| !boxed),
                background: edge.filter(|_| boxed),
                bold: yes("Bold"),
                italic: yes("Italic"),
                underline: yes("Underline"),
                strike: yes("StrikeOut"),
                font: Some(row.get("Fontname").trim_start_matches('@').to_string()).filter(|f| !f.is_empty()),
                size: number(row.get("Fontsize")).filter(|&s| s > 0.0).map(|s| s * scale / self.size.1),
                ..Style::default()
            },
            align: if old { old_align(align) } else { align }.clamp(1, 9),
            margins: self.margins(row),
        }
    }

    fn margins(&self, row: &Row) -> (f32, f32, f32) {
        let get = |key, size| number(row.get(key)).unwrap_or(0.0).max(0.0) / size;
        (get("MarginL", self.size.0), get("MarginR", self.size.0), get("MarginV", self.size.1))
    }

    /// As they are stored in Matroska: without times, and with a serial number first.
    pub fn packet(&self, data: &str) -> Option<Text> {
        let fields = names(PACKET_FIELDS);
        let values: Vec<&str> = data.splitn(fields.len(), ',').collect();
        if values.len() < fields.len() {
            return None;
        }
        self.event(&Row { fields: &fields, values })
    }

    fn event(&self, row: &Row) -> Option<Text> {
        let name = row.get("Style").trim().trim_start_matches('*');
        let named = self.styles.get(name).or_else(|| self.styles.get("Default")).cloned().unwrap_or_default();
        let own = self.margins(row);
        let pick = |own: f32, style: f32| if own > 0.0 { own } else { style };
        let margins =
            (pick(own.0, named.margins.0), pick(own.1, named.margins.1), pick(own.2, named.margins.2));
        let mut run = Run::new(self, named);
        run.text(row.get("Text"));
        let mut text = run.finish()?;
        text.place.margins = margins;
        text.layer = number(row.get("Layer")).unwrap_or(0.0) as i32;
        Some(text)
    }
}

pub fn file(text: &str) -> Vec<Cue> {
    let header = Header::parse(text);
    let mut fields = names(EVENT_FIELDS);
    let mut cues = Vec::new();
    for (section, key, value) in entries(text) {
        if !section.eq_ignore_ascii_case("[Events]") {
            continue;
        }
        match key {
            "Format" => fields = names(value),
            "Dialogue" => {
                let row = Row { fields: &fields, values: value.splitn(fields.len(), ',').collect() };
                if let (Some(start), Some(end)) = (time(row.get("Start")), time(row.get("End")))
                    && end > start
                    && let Some(text) = header.event(&row)
                {
                    cues.push(Cue { start, end: Some(end), content: Content::Text(text) });
                }
            }
            _ => {}
        }
    }
    cues.sort_by_key(|c| c.start);
    cues
}

/// The file divided as in Matroska: everything except the texts, and then start, end and
/// content for each one, in the form that `Header::packet` reads.
pub(super) fn parts(text: &str) -> (String, Vec<(i64, i64, String)>) {
    let is_event = |l: &&str| l.trim_start().starts_with("Dialogue:") || l.trim_start().starts_with("Comment:");
    let header = text.lines().filter(|l| !is_event(l)).flat_map(|l| [l, "\n"]).collect();
    let mut fields = names(EVENT_FIELDS);
    let mut parts = Vec::new();
    for (_, key, value) in entries(text).filter(|e| e.0.eq_ignore_ascii_case("[Events]")) {
        match key {
            "Format" => fields = names(value),
            "Dialogue" => {
                let row = Row { fields: &fields, values: value.splitn(fields.len(), ',').collect() };
                if let (Some(start), Some(end)) = (time(row.get("Start")), time(row.get("End")))
                    && end > start
                {
                    let values: Vec<_> = names(PACKET_FIELDS)[1..].iter().map(|n| row.get(n)).collect();
                    parts.push((start, end, format!("{},{}", parts.len(), values.join(","))));
                }
            }
            _ => {}
        }
    }
    (header, parts)
}

/// Lines of the form `Key: value`, with the section they are in.
fn entries(text: &str) -> impl Iterator<Item = (&str, &str, &str)> {
    let mut section = "";
    text.lines().filter_map(move |line| {
        let line = line.trim_start();
        if line.starts_with('[') {
            section = line.trim_end();
            return None;
        }
        let (key, value) = line.split_once(':')?;
        Some((section, key.trim(), value.trim_start()))
    })
}

fn names(list: &str) -> Vec<String> {
    list.split(',').map(|n| n.trim().to_string()).collect()
}

struct Row<'a> {
    fields: &'a [String],
    values: Vec<&'a str>,
}

impl<'a> Row<'a> {
    fn get(&self, name: &str) -> &'a str {
        let at = self.fields.iter().position(|f| f.eq_ignore_ascii_case(name));
        at.and_then(|n| self.values.get(n)).copied().unwrap_or("")
    }
}

fn number(text: &str) -> Option<f32> {
    text.trim().parse().ok().filter(|n: &f32| n.is_finite())
}

/// `H:MM:SS.cc`
fn time(text: &str) -> Option<i64> {
    let mut parts = text.trim().splitn(3, ':');
    let mut next = || parts.next()?.trim().parse::<f64>().ok().filter(|n| (0.0..1e9).contains(n));
    let (h, m, s) = (next()?, next()?, next()?);
    Some(((h * 3600.0 + m * 60.0 + s) * 90_000.0).round() as i64)
}

/// `&HAABBGGRR`, or a plain number in old files. The opacity is inverted.
fn color(text: &str) -> Option<Rgba> {
    let text = text.trim().trim_matches('&');
    let value = match text.strip_prefix(['H', 'h']) {
        Some(hex) => u32::from_str_radix(hex.trim_end_matches('&'), 16).ok()?,
        None => text.parse::<i64>().ok()? as u32,
    };
    let [a, b, g, r] = value.to_be_bytes();
    Some([r, g, b, 255 - a])
}

/// SSA counts 1 to 3 at the bottom, 5 to 7 at the top and 9 to 11 in the middle.
fn old_align(align: u8) -> u8 {
    match align {
        5..=7 => align + 2,
        9..=11 => align - 5,
        _ => align,
    }
}

/// Reads the text and the codes inside it.
pub(super) struct Run<'a> {
    header: &'a Header,
    named: Named,
    style: Style,
    align: u8,
    at: Option<(f32, f32)>,
    drawing: bool,
    keep_soft: bool,
    lines: Lines,
}

impl<'a> Run<'a> {
    fn new(header: &'a Header, named: Named) -> Self {
        let (style, align) = (named.style.clone(), named.align);
        Self { header, named, style, align, at: None, drawing: false, keep_soft: false, lines: Lines::default() }
    }

    fn text(&mut self, mut rest: &str) {
        let mut closes = true;
        while let Some(c) = rest.chars().next() {
            if c == '{' && closes {
                if let Some(end) = rest.find('}') {
                    self.tags(&rest[1..end]);
                    rest = &rest[end + 1..];
                    continue;
                }
                closes = false;
            }
            let (c, length) = match rest.as_bytes() {
                [b'\\', b'N', ..] => ('\n', 2),
                [b'\\', b'n', ..] => (if self.keep_soft { '\n' } else { ' ' }, 2),
                [b'\\', b'h', ..] => ('\u{a0}', 2),
                _ => (c, c.len_utf8()),
            };
            rest = &rest[length..];
            if self.drawing {
                continue;
            }
            match c {
                '\n' => self.lines.new_line(),
                c => self.lines.push(c, &self.style),
            }
        }
    }

    fn tags(&mut self, mut rest: &str) {
        while let Some(at) = rest.find('\\') {
            rest = rest[at + 1..].trim_start();
            let end = rest.find(['\\', '(']).unwrap_or(rest.len());
            if rest[end..].starts_with('(') {
                // Codes inside parentheses belong to a movement.
                let close = closing(&rest[end..]).map_or(rest.len(), |n| end + n);
                let inside = &rest[end + 1..close.max(end + 1).min(rest.len())];
                self.function(rest[..end].trim(), inside);
                rest = &rest[close..];
            } else {
                self.tag(rest[..end].trim());
                rest = &rest[end..];
            }
        }
    }

    fn function(&mut self, name: &str, inside: &str) {
        let mut values = inside.split(',').map(number);
        // Only the starting position of a movement is kept.
        if matches!(name, "pos" | "move")
            && self.at.is_none()
            && let (Some(Some(x)), Some(Some(y))) = (values.next(), values.next())
        {
            self.at = Some((x / self.header.size.0, y / self.header.size.1));
        }
    }

    fn tag(&mut self, tag: &str) {
        let base = &self.named.style;
        let after = |name: &str| tag.strip_prefix(name).map(str::trim);
        // Without a value the code means: back to the style.
        let switch = |value: &str, base: bool| match value {
            "" => Some(base),
            v => number(v).map(|n| n == 1.0 || n >= 600.0),
        };
        if let Some(name) = after("fn") {
            self.style.font = if name.is_empty() { base.font.clone() } else { Some(name.to_string()) };
        } else if let Some(name) = after("r") {
            self.style = self.header.styles.get(name).map_or_else(|| base.clone(), |n| n.style.clone());
        } else if let Some(value) = after("fs").filter(|v| v.is_empty() || number(v).is_some()) {
            self.style.size = number(value).filter(|&n| n > 0.0).map(|n| n / self.header.size.1).or(base.size);
        } else if let Some(value) = after("an") {
            if let Some(n) = number(value).filter(|n| (1.0..=9.0).contains(n)) {
                self.align = n as u8;
            }
        } else if let Some(value) = after("alpha").or(after("1a")) {
            let old = base.color.map_or(255, |c| c[3]);
            let alpha = if value.is_empty() { Some(old) } else { color(value).map(|c| 255 - c[0]) };
            if let Some(alpha) = alpha {
                let mut color = self.style.color.unwrap_or([255; 4]);
                color[3] = alpha;
                self.style.color = Some(color);
            }
        } else if let Some(value) = after("a").filter(|v| number(v).is_some()) {
            self.align = old_align(number(value).unwrap_or(2.0) as u8).clamp(1, 9);
        } else if let Some(value) = after("1c").or(after("c")).filter(|v| v.is_empty() || v.starts_with(['&', 'H'])) {
            self.style.color = tinted(value, self.style.color, base.color);
        } else if let Some(value) = after("3c") {
            self.style.outline = tinted(value, self.style.outline, base.outline);
        } else if let Some(on) = after("b").and_then(|v| switch(v, base.bold)) {
            self.style.bold = on;
        } else if let Some(on) = after("i").and_then(|v| switch(v, base.italic)) {
            self.style.italic = on;
        } else if let Some(on) = after("u").and_then(|v| switch(v, base.underline)) {
            self.style.underline = on;
        } else if let Some(on) = after("s").and_then(|v| switch(v, base.strike)) {
            self.style.strike = on;
        } else if let Some(scale) = after("p").and_then(number) {
            self.drawing = scale > 0.0;
        } else if let Some(mode) = after("q").and_then(number) {
            self.keep_soft = mode == 2.0;
        }
    }

    fn finish(self) -> Option<Text> {
        let column = [Align::Start, Align::Center, Align::End][usize::from((self.align - 1) % 3)];
        let place = Place {
            horizontal: column,
            vertical: [Align::End, Align::Center, Align::Start][usize::from((self.align - 1) / 3)],
            justify: column,
            x: self.at.map(|p| p.0),
            y: self.at.map(|p| Height::Part(p.1)),
            ..Place::default()
        };
        let text = Text { lines: self.lines.finish(), place, ..Text::default() };
        (!text.is_empty()).then_some(text)
    }
}

/// The color changes but the opacity stays.
fn tinted(value: &str, now: Option<Rgba>, base: Option<Rgba>) -> Option<Rgba> {
    let new = if value.is_empty() { base } else { color(value).or(now) };
    new.map(|[r, g, b, _]| [r, g, b, now.map_or(255, |c| c[3])])
}

fn closing(text: &str) -> Option<usize> {
    let mut depth = 0;
    for (at, c) in text.char_indices() {
        match c {
            '(' => depth += 1,
            ')' => depth -= 1,
            _ => {}
        }
        if depth == 0 {
            return Some(at);
        }
    }
    None
}

/// Codes in braces that an SRT file can borrow from ASS.
pub(super) struct Borrowed {
    header: Header,
}

impl Borrowed {
    pub fn new() -> Self {
        Self { header: Header::default() }
    }

    /// Passes the placement on and changes the style.
    pub fn apply(&self, tags: &str, style: &mut Style, place: &mut Place) {
        let mut run = Run::new(&self.header, Named::default());
        run.style = style.clone();
        let before = run.align;
        run.tags(tags);
        *style = run.style.clone();
        let (align, at) = (run.align, run.at);
        if align != before || at.is_some() {
            run.lines.0 = vec![Line { spans: vec![super::Span { text: "x".into(), style: Style::default() }], cell: None }];
            if let Some(text) = run.finish() {
                *place = text.place;
            }
        }
    }
}
