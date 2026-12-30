//! The picture subtitles in DivX files. First the times as text, then position, four colors
//! and a picture packed in runs the same way as on DVD.
use super::vobsub::field;
use super::{Bitmap, Content, Cue, Event, Part, Rgba};

/// How many bytes the times take.
const TIMES: usize = 27;

pub struct Xsub {
    /// The colors also have opacity.
    clear: bool,
    size: (u32, u32),
}

impl Xsub {
    /// `private` is one byte that is 1 when the colors have opacity, and then the picture's
    /// width and height in two bytes each.
    pub fn new(private: &[u8]) -> Self {
        let word = |at: usize| private.get(at..at + 2).map_or(0, |w| u32::from(u16::from_be_bytes([w[0], w[1]])));
        Self { clear: private.first() == Some(&1), size: (word(1), word(3)) }
    }

    pub fn decode(&self, data: &[u8], start: i64, end: Option<i64>) -> Option<Event> {
        let word = |n: usize| data.get(TIMES + n * 2..TIMES + n * 2 + 2).map(|w| u16::from_le_bytes([w[0], w[1]]));
        let (width, height) = (usize::from(word(0)?), usize::from(word(1)?));
        let (x, y, second) = (word(2)?, word(3)?, usize::from(word(6)?));
        if width == 0 || height == 0 || width > 4096 || height > 4096 {
            return None;
        }
        let colors = data.get(TIMES + 14..)?;
        let alpha = |n: usize| match self.clear {
            true => colors.get(12 + n).copied(),
            // The first one is the background.
            false => Some(if n == 0 { 0 } else { 255 }),
        };
        let palette: Vec<Rgba> =
            (0..4).map(|n| colors.get(n * 3..n * 3 + 3).zip(alpha(n)).map(|(c, a)| [c[0], c[1], c[2], a])).collect::<Option<_>>()?;
        let lines = colors.get(if self.clear { 16 } else { 12 }..)?;
        let mut pixels = vec![0; width * height];
        for (n, at) in [0, second].into_iter().enumerate() {
            field(lines.get(at..)?, width, pixels.chunks_exact_mut(width).skip(n).step_by(2));
        }
        let (x, y) = (i32::from(x), i32::from(y));
        let part = Part { x, y, width: width as u32, height: height as u32, pixels, palette };
        let canvas = if self.size.0 > 0 && self.size.1 > 0 { self.size } else { ((x + width as i32) as u32, (y + height as i32) as u32) };
        let content = Content::Bitmap(Bitmap { canvas, parts: vec![part], forced: false });
        Some(Event::Page(Cue { start, end, content }))
    }
}
