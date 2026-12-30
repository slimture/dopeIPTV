//! Subtitles in MP4 (3GPP TS 26.245): the text first, and then boxes with
//! which characters have another style.
use super::{Align, Lines, Place, Rgba, Style, Text, to_text};

/// How many styles a text may have.
const MOST_STYLES: usize = 1000;

/// What applies when the text itself says nothing.
pub struct Header {
    style: Style,
    place: Place,
    /// Old QuickTime texts have the styles in another form, which is not read.
    styled: bool,
}

/// Characters, style and size in twelve bytes.
fn style(record: &[u8]) -> Option<Style> {
    let (&flags, color) = (record.get(6)?, record.get(8..12)?);
    let color: Rgba = color.try_into().ok()?;
    Some(Style {
        // White is what the player picks by itself.
        color: Some(color).filter(|&c| c != [255; 4]),
        bold: flags & 1 != 0,
        italic: flags & 2 != 0,
        underline: flags & 4 != 0,
        ..Style::default()
    })
}

impl Header {
    /// `private` is the description in `stsd`, without the first eight bytes.
    pub fn new(private: &[u8]) -> Self {
        let align = |byte: Option<&u8>, other| match byte {
            Some(0) => Align::Start,
            Some(1) => Align::Center,
            Some(255) => Align::End,
            _ => other,
        };
        let horizontal = align(private.get(4), Align::Center);
        let vertical = align(private.get(5), Align::End);
        Self {
            style: private.get(18..).and_then(style).unwrap_or_default(),
            place: Place { horizontal, vertical, justify: horizontal, ..Place::default() },
            styled: !private.is_empty(),
        }
    }

    pub fn packet(&self, data: &[u8]) -> Option<Text> {
        let (length, rest) = data.split_first_chunk()?;
        let length = usize::from(u16::from_be_bytes(*length)).min(rest.len());
        let (text, mut boxes) = rest.split_at(length);
        // From which character, to which, and how it looks.
        let mut styles: Vec<(usize, usize, Style)> = Vec::new();
        while self.styled && let Some((head, _)) = boxes.split_first_chunk::<8>() {
            let size = u32::from_be_bytes([head[0], head[1], head[2], head[3]]) as usize;
            if size < 8 || size > boxes.len() {
                break;
            }
            if &head[4..] == b"styl" {
                let records = boxes[8..size].get(2..).unwrap_or(&[]).chunks_exact(12).take(MOST_STYLES);
                let number = |a, b| usize::from(u16::from_be_bytes([a, b]));
                styles.extend(records.filter_map(|r| Some((number(r[0], r[1]), number(r[2], r[3]), style(r)?))));
            }
            boxes = &boxes[size..];
        }
        styles.sort_by_key(|s| s.0);
        let mut lines = Lines::default();
        let mut next = 0;
        for (at, c) in to_text(text).chars().enumerate() {
            while styles.get(next).is_some_and(|s| s.1 <= at) {
                next += 1;
            }
            let style = styles.get(next).filter(|s| s.0 <= at).map_or(&self.style, |s| &s.2);
            if c == '\n' { lines.new_line() } else { lines.push(c, style) }
        }
        let text = Text { lines: lines.finish(), place: self.place, ..Text::default() };
        (!text.is_empty()).then_some(text)
    }
}
