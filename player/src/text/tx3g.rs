//! Undertexter i MP4 (3GPP TS 26.245): texten först, och sedan lådor med
//! vilka tecken som har en annan stil.
use super::{Align, Lines, Place, Rgba, Style, Text, to_text};

/// Så många stilar får en text ha.
const MOST_STYLES: usize = 1000;

/// Det som gäller när texten själv inget säger.
pub struct Header {
    style: Style,
    place: Place,
    /// Gamla QuickTime-texter har stilarna i en annan form, som inte läses.
    styled: bool,
}

/// Tecken, stil och storlek i tolv bytes.
fn style(record: &[u8]) -> Option<Style> {
    let (&flags, color) = (record.get(6)?, record.get(8..12)?);
    let color: Rgba = color.try_into().ok()?;
    Some(Style {
        // Vitt är det som spelaren väljer själv.
        color: Some(color).filter(|&c| c != [255; 4]),
        bold: flags & 1 != 0,
        italic: flags & 2 != 0,
        underline: flags & 4 != 0,
        ..Style::default()
    })
}

impl Header {
    /// `private` är beskrivningen i `stsd`, utan de första åtta bytes.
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
        // Från vilket tecken, till vilket, och hur det ser ut.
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
