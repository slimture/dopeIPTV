//! How the viewer wants the subtitles, applied on top of what the file says.
use super::{Align, Content, Cue, Place, Rgba, Style, Text, Writing};
use crate::draw::unicode::{Bidi, bidi};
use crate::player::tracks::same_language;
use std::sync::Arc;

/// How close to the edge the text is when nothing else is stated, as a fraction of the picture.
const EDGE: f32 = 0.045;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Look {
    /// Times the usual size. Applies to all text, but not to pictures.
    pub scale: f32,
    /// Only for text that has no colors of its own.
    pub color: Option<Rgba>,
    pub background: Option<Rgba>,
    /// 1 is at the very bottom and 0 at the very top. What the file has placed at the top is not moved.
    pub position: f32,
}

impl Default for Look {
    fn default() -> Self {
        Self { scale: 1.0, color: None, background: None, position: 1.0 }
    }
}

impl Look {
    /// As it is to be drawn. The second of two subtitles is at the top.
    pub fn apply(&self, cue: &Cue, language: Option<&Arc<str>>, second: bool) -> Cue {
        let mut cue = cue.clone();
        match &mut cue.content {
            Content::Text(text) => {
                text.language = language.cloned();
                straighten(text, language.map(|l| &**l));
                text.scale = (self.scale != 1.0).then_some(self.scale);
                if second {
                    on_top(text);
                } else {
                    self.raise(text);
                }
                for style in text.lines.iter_mut().flat_map(|l| &mut l.spans).map(|s| &mut s.style) {
                    // With an outline of its own it is a worked-out style, as in ASS.
                    let free = style.background.is_none() && style.outline.is_none();
                    style.color = style.color.or(self.color);
                    style.background = style.background.or(self.background.filter(|_| free));
                }
            }
            Content::Bitmap(bitmap) => {
                let high = bitmap.canvas.1 as f32;
                let top = bitmap.parts.iter().map(|p| p.y).min().unwrap_or(0);
                let up = if second {
                    top - (high * EDGE) as i32
                } else if top as f32 >= high / 2.0 {
                    ((high * self.up()) as i32).min(top)
                } else {
                    0
                };
                bitmap.parts.iter_mut().for_each(|p| p.y -= up);
            }
        }
        cue
    }

    fn up(&self) -> f32 {
        1.0 - self.position.clamp(0.0, 1.0)
    }

    fn raise(&self, text: &mut Text) {
        let (up, place) = (self.up(), &mut text.place);
        if up == 0.0 {
            return;
        }
        let first = text.lines.iter().filter_map(|l| l.cell).map(|c| c.0).min();
        if let Some(first) = first {
            // A full page and what is at the top in teletext stay in place.
            let up = if first >= 12 { ((up * 25.0).round() as u8).min(first) } else { 0 };
            text.lines.iter_mut().filter_map(|l| l.cell.as_mut()).for_each(|c| c.0 -= up.min(c.0));
        } else if place.vertical == Align::End && place.y.is_none() && place.writing == Writing::Horizontal {
            place.margins.2 = place.margins.2.max(EDGE) + up;
        }
    }
}

/// The languages written from right to left.
const LEFTWARDS: [&str; 10] = ["ar", "he", "fa", "ur", "yi", "ps", "sd", "ug", "dv", "ckb"];

/// Invisible characters that only say which direction the text runs. In ordinary text they
/// rearrange the punctuation, and they are always a mistake by whoever made the file.
fn turns(c: char) -> bool {
    matches!(c, '\u{61c}' | '\u{200e}' | '\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
}

/// Removes them when neither the language nor any letter runs to the left.
fn straighten(text: &mut Text, language: Option<&str>) {
    let mut spans = text.lines.iter().flat_map(|l| &l.spans);
    if !spans.clone().any(|s| s.text.contains(turns))
        || language.is_some_and(|l| LEFTWARDS.iter().any(|left| same_language(l, left)))
        || spans.any(|s| s.text.chars().any(|c| !turns(c) && matches!(bidi(c), Bidi::R | Bidi::AL)))
    {
        return;
    }
    text.lines.iter_mut().flat_map(|l| &mut l.spans).for_each(|s| s.text.retain(|c| !turns(c)));
}

/// Only the words, the colors and the italics, centered at the top edge.
fn on_top(text: &mut Text) {
    text.place = Place { vertical: Align::Start, ..Place::default() };
    text.layer = 0;
    for line in &mut text.lines {
        line.cell = None;
        for style in line.spans.iter_mut().map(|s| &mut s.style) {
            *style = Style { size: None, font: None, double_height: false, double_width: false, ..std::mem::take(style) };
        }
    }
}
