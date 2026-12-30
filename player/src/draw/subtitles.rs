//! Draws subtitles in the resolution of the screen, to be laid over the picture.
use super::canvas::{Canvas, Rect};
use super::bidi;
use super::font::{Face, Fonts};
use super::fonts::{Cluster, Part, Piece};
use super::script::Flow;
use crate::text::{Align, Bitmap, Content, Cue, Height, Line, Rgba, Style, Text, Writing};

/// The size of the letters and the height of the line, when the text says nothing. Fractions of
/// the height of the picture, and of the size of the letters.
const SIZE: f32 = 0.048;
const ROW: f32 = 1.25;
/// ASS counts the size from the highest to the lowest point.
const FROM_ASS: f32 = 0.86;
/// Where in the line the letters stand.
const BASE: f32 = 0.775;
const OUTLINE: f32 = 0.065;
/// Closest to the edge, in fractions of the picture.
const SIDE: f32 = 0.03;
const BOTTOM: f32 = 0.045;
/// A text may not be taller than this. Then it is shrunk.
const TALLEST: f32 = 0.94;
/// This many lines of teletext are a full page, and not a subtitle.
const WHOLE_PAGE: usize = 8;
const MAX_LETTERS: usize = 5000;

pub struct Subtitles {
    pub canvas: Canvas,
    /// Makes the text larger or smaller than usual. Does not apply to pictures.
    pub scale: f32,
    /// The glyphs in what is being drawn right now.
    pieces: Vec<Piece>,
}

/// One or more characters that are drawn together, like a letter with its marks.
#[derive(Clone, Copy)]
struct Letter<'a> {
    first: char,
    last: char,
    size: f32,
    advance: f32,
    style: &'a Style,
    /// Start and end in the list of glyphs.
    pieces: (usize, usize),
    level: u8,
}

/// A line that fits the width.
struct Row<'a> {
    letters: Vec<Letter<'a>>,
    width: f32,
    size: f32,
}

impl<'a> Row<'a> {
    fn new(letters: &[Letter<'a>], size: f32) -> Self {
        let end = letters.iter().rposition(|l| l.first != ' ').map_or(0, |n| n + 1);
        let start = letters.iter().position(|l| l.first != ' ').unwrap_or(0).min(end);
        // Here, once it is clear what is on the line, everything gets its position from the left.
        let levels: Vec<u8> = letters[start..end].iter().map(|l| l.level).collect();
        let letters: Vec<Letter> = bidi::order(&levels).into_iter().map(|n| letters[start + n]).collect();
        let width = letters.iter().map(|l| l.advance).sum();
        let size = letters.iter().map(|l| l.size).reduce(f32::max).unwrap_or(size);
        Self { letters, width, size }
    }

    fn height(&self) -> f32 {
        (self.size * ROW).round()
    }
}

fn face(style: &Style) -> Face {
    Face { bold: style.bold, italic: style.italic }
}

fn part(align: Align) -> f32 {
    match align {
        Align::Start => 0.0,
        Align::Center => 0.5,
        Align::End => 1.0,
    }
}

impl Subtitles {
    pub fn new(fonts: Fonts) -> Self {
        Self { canvas: Canvas::new(fonts), scale: 1.0, pieces: Vec::new() }
    }

    /// Draws what is visible, on a transparent surface as large as the picture is on
    /// the screen. `Canvas::painted` then says where there is something.
    pub fn draw(&mut self, cues: &[&Cue], width: usize, height: usize) {
        self.canvas.clear(width, height);
        self.pieces.clear();
        if width == 0 || height == 0 {
            return;
        }
        // Texts in the same place should not cover each other, unless the layers differ.
        let mut taken: Vec<(i32, Rect)> = Vec::new();
        for cue in cues {
            match &cue.content {
                Content::Bitmap(b) => self.bitmap(b),
                Content::Text(t) => {
                    let usual = self.scale;
                    self.scale *= t.scale.filter(|s| s.is_finite()).unwrap_or(1.0);
                    self.canvas.fonts.language(t.language.as_deref());
                    if t.lines.iter().any(|l| l.cell.is_some()) {
                        self.teletext(&t.lines);
                    } else {
                        self.text(t, &mut taken);
                    }
                    self.scale = usual;
                }
            }
        }
    }

    fn high(&self) -> f32 {
        self.canvas.height as f32
    }

    fn wide(&self) -> f32 {
        self.canvas.width as f32
    }

    /// The letters in reading order. With `order` they are already as they should appear.
    fn letters<'a>(&mut self, line: &'a Line, scale: f32, order: Option<Flow>) -> Vec<Letter<'a>> {
        let high = self.high();
        let (mut text, mut parts, mut styles) = (Vec::new(), Vec::new(), Vec::new());
        for span in &line.spans {
            let size = span.style.size.map_or(SIZE, |s| s * FROM_ASS) * self.scale * scale * high;
            let size = if size.is_finite() { size.clamp(4.0, high / 2.0 + 4.0) } else { SIZE * high };
            text.extend(span.text.chars().filter(|c| !c.is_control()).take(MAX_LETTERS));
            parts.push(Part { end: text.len(), size, face: face(&span.style) });
            styles.push(&span.style);
        }
        let (_, clusters) = self.canvas.fonts.line(&text, &parts, order, &mut self.pieces);
        let letter = |c: Cluster| {
            let part = parts.partition_point(|p| p.end <= c.text.start);
            let (first, last) = (text[c.text.start], text[c.text.end - 1]);
            Letter { first, last, size: parts[part].size, advance: c.advance, style: styles[part], pieces: c.pieces, level: c.level }
        };
        clusters.into_iter().map(letter).collect()
    }

    fn rows<'a>(&mut self, text: &'a Text, scale: f32, most: f32) -> Vec<Row<'a>> {
        let size = SIZE * self.scale * scale * self.high();
        text.lines.iter().flat_map(|line| wrap(&self.letters(line, scale, None), most, size)).collect()
    }

    fn text(&mut self, text: &Text, taken: &mut Vec<(i32, Rect)>) {
        let (wide, high, place) = (self.wide(), self.high(), &text.place);
        if place.writing != Writing::Horizontal {
            return self.standing(text);
        }
        let sane = |v: f32| if v.is_finite() { v.clamp(0.0, 0.9) } else { 0.0 };
        let (left, right) = (sane(place.margins.0).max(SIDE), sane(place.margins.1).max(SIDE));
        let most = (place.width.filter(|w| w.is_finite()).unwrap_or(1.0).min(1.0 - left - right) * wide).max(wide * 0.1);
        let mut rows = self.rows(text, 1.0, most);
        let tall = |rows: &[Row]| rows.iter().map(Row::height).sum::<f32>();
        if tall(&rows) > high * TALLEST {
            // Smaller letters also give fewer lines, hence the square root.
            let shrink = (high * TALLEST / tall(&rows)).sqrt();
            rows = self.rows(text, shrink, most);
            if tall(&rows) > high * TALLEST {
                rows = self.rows(text, shrink * high * TALLEST / tall(&rows), most);
            }
        }
        let (w, h) = (rows.iter().map(|r| r.width).fold(0.0, f32::max), tall(&rows));
        let (px, py) = (part(place.horizontal), part(place.vertical));
        let x = match place.x.filter(|x| x.is_finite()) {
            Some(x) => x * wide - px * w,
            None => left * wide + px * ((1.0 - left - right) * wide - w),
        };
        let edge = if place.margins.2 > 0.0 { sane(place.margins.2) } else { BOTTOM } * high;
        let one = rows.first().map_or(0.0, Row::height);
        let mut y = match place.y {
            Some(Height::Part(y)) if y.is_finite() => y * high - py * h,
            Some(Height::Row(n)) if n >= 0 => n as f32 * one,
            Some(Height::Row(n)) => high + (n + 1) as f32 * one - h,
            _ => edge + py * (high - 2.0 * edge - h),
        };
        if place.y.is_none() {
            let up = place.vertical != Align::Start;
            while let Some((_, r)) = taken.iter().find(|(l, r)| *l == text.layer && y < r.y + r.h && y + h > r.y) {
                y = if up { r.y - h } else { r.y + r.h };
            }
        }
        let x = x.clamp(0.0, (wide - w).max(0.0)).round();
        let y = y.clamp(0.0, (high - h).max(0.0)).round();
        taken.push((text.layer, Rect::new(x, y, w, h)));
        self.block(&rows, x, y, w, part(place.justify));
    }

    /// The lines below each other, in a box of width `w`.
    fn block(&mut self, rows: &[Row], x: f32, y: f32, w: f32, justify: f32) {
        let mut y = y;
        let places: Vec<(f32, f32)> = rows
            .iter()
            .map(|row| {
                let place = ((x + (w - row.width) * justify).round(), y);
                y += row.height();
                place
            })
            .collect();
        // Everything behind first, so that one line does not cover the letters of another.
        for step in 0..3 {
            for (row, &(x, y)) in rows.iter().zip(&places) {
                self.row(row, x, y, step);
            }
        }
    }

    /// Background, outline or letters.
    fn row(&mut self, row: &Row, x: f32, y: f32, step: u32) {
        let base = (y + row.height() * BASE).round();
        let count = row.letters.len();
        let mut at = x;
        let mut n = 0;
        while n < count {
            let first = row.letters[n];
            let style = first.style;
            let same = row.letters[n..].iter().take_while(|l| std::ptr::eq(l.style, style)).count();
            let run = &row.letters[n..n + same];
            let width: f32 = run.iter().map(|l| l.advance).sum();
            let color = style.color.unwrap_or([255; 4]);
            let size = first.size;
            match (step, style.background.filter(|b| b[3] > 0)) {
                (0, Some(back)) => {
                    let space = (size * 0.25).round();
                    let start = if n == 0 { x - space } else { at.round() };
                    let end = if n + same == count { (at + width).round() + space } else { (at + width).round() };
                    self.canvas.fill(Rect::new(start, y, end - start, row.height()), 0.0, back);
                }
                (1, None) => self.run(run, at, base, style.outline.unwrap_or([0, 0, 0, color[3]]), size * OUTLINE),
                (2, _) => self.run(run, at, base, color, 0.0),
                _ => {}
            }
            if step == 2 {
                let thick = (size / 16.0).max(1.0).round();
                for down in [style.underline.then_some(0.1), style.strike.then_some(-0.27)].into_iter().flatten() {
                    self.canvas.fill(Rect::new(at, (base + size * down).round(), width, thick), 0.0, color);
                }
            }
            at += width;
            n += same;
        }
    }

    fn run(&mut self, letters: &[Letter], x: f32, base: f32, color: Rgba, grow: f32) {
        let mut x = x;
        for l in letters {
            if l.first != ' ' {
                self.canvas.pieces(&self.pieces[l.pieces.0..l.pieces.1], x, base, l.size, face(l.style), grow, color);
            }
            x += l.advance;
        }
    }

    /// Vertical lines with upright characters, as in Japanese.
    fn standing(&mut self, text: &Text) {
        let (wide, high, place) = (self.wide(), self.high(), &text.place);
        let mut columns: Vec<Vec<Letter>> = Vec::new();
        for line in &text.lines {
            let letters = self.letters(line, 1.0, Some(Flow::Down));
            let step = letters.iter().map(|l| l.size).fold(1.0, f32::max) * 1.05;
            let fits = ((high * TALLEST / step) as usize).max(1);
            columns.extend(letters.chunks(fits).map(<[Letter]>::to_vec));
        }
        let size = columns.iter().flatten().map(|l| l.size).fold(0.0, f32::max);
        let (step, column) = (size * 1.05, size * 1.4);
        let w = column * columns.len() as f32;
        let h = step * columns.iter().map(Vec::len).max().unwrap_or(0) as f32;
        let left = place.writing == Writing::VerticalLeft;
        // The position is counted along the line, and the lines from the side where they start.
        let x = match place.y {
            Some(Height::Part(x)) if x.is_finite() => x * wide - part(place.vertical) * w,
            Some(Height::Row(n)) => {
                let from = if n >= 0 { n as f32 * column } else { wide + (n + 1) as f32 * column - w };
                if left { wide - from - w } else { from }
            }
            _ if left => SIDE * wide,
            _ => (1.0 - SIDE) * wide - w,
        };
        let y = place.x.filter(|y| y.is_finite()).unwrap_or(0.5) * high - part(place.horizontal) * h;
        let (x, y) = (x.clamp(0.0, (wide - w).max(0.0)), y.clamp(0.0, (high - h).max(0.0)));
        for grow in [size * OUTLINE, 0.0] {
            for (n, letters) in columns.iter().enumerate() {
                let n = if left { columns.len() - 1 - n } else { n };
                let top = y + (h - step * letters.len() as f32) * part(place.justify);
                for (m, l) in letters.iter().enumerate() {
                    let x = x + column * n as f32 + (column - l.advance) / 2.0;
                    let color = l.style.color.unwrap_or([255; 4]);
                    let color = if grow > 0.0 { l.style.outline.unwrap_or([0, 0, 0, color[3]]) } else { color };
                    self.run(&[*l], x, (top + step * (m as f32 + 0.86)).round(), color, grow);
                }
            }
        }
    }

    /// Teletext: 25 rows and 40 columns in the middle of the picture.
    fn teletext(&mut self, lines: &[Line]) {
        let (wide, high) = (self.wide(), self.high());
        let area = (high * 4.0 / 3.0).min(wide) * 0.94;
        let area = Rect::new((wide - area) / 2.0, high * 0.03, area, high * TALLEST);
        if lines.len() > WHOLE_PAGE {
            return self.page(lines, area);
        }
        // Subtitles get ordinary letters in ordinary size, but the lines stay
        // at the top or bottom, and toward the same side.
        let mut rest = lines;
        while !rest.is_empty() {
            let row = |l: &Line| l.cell.map_or(0, |c| c.0);
            let near = rest.windows(2).take_while(|w| row(&w[1]).abs_diff(row(&w[0])) <= 3).count() + 1;
            let (group, after) = rest.split_at(near);
            rest = after;
            let span = |l: &Line| {
                let start = f32::from(l.cell.map_or(0, |c| c.1));
                let wide = |s: &crate::text::Span| s.text.chars().count() as f32 * if s.style.double_width { 2.0 } else { 1.0 };
                (start, start + l.spans.iter().map(wide).sum::<f32>())
            };
            let spans: Vec<(f32, f32)> = group.iter().map(span).collect();
            let spread = |of: &dyn Fn(&(f32, f32)) -> f32| {
                let (low, top) = spans.iter().map(of).fold((f32::MAX, f32::MIN), |(a, b), v| (a.min(v), b.max(v)));
                top - low
            };
            let (start, end) = spans.iter().fold((40.0f32, 0.0f32), |(a, b), s| (a.min(s.0), b.max(s.1)));
            let middle = (start + end) / 2.0;
            // A single line is centered if it is almost in the center.
            let justify = match () {
                () if group.len() == 1 && (middle - 20.0).abs() <= 2.0 => 0.5,
                () if group.len() == 1 && middle > 20.0 => 1.0,
                () if group.len() > 1 && spread(&|s| s.0) > 0.0 && spread(&|s| s.0 + s.1) <= 3.0 => 0.5,
                () if group.len() > 1 && spread(&|s| s.0) > 0.0 && spread(&|s| s.1) == 0.0 => 1.0,
                () => 0.0,
            };
            let size = SIZE * self.scale * high;
            // Teletext is sent cell by cell from the left, even in Hebrew.
            let rows: Vec<Row> = group.iter().map(|l| Row::new(&self.letters(l, 1.0, Some(Flow::Right)), size)).collect();
            let w = rows.iter().map(|r| r.width).fold(0.0, f32::max);
            let h: f32 = rows.iter().map(Row::height).sum();
            let place = if justify == 0.5 && (middle - 20.0).abs() <= 2.0 { 20.0 } else { start + (end - start) * justify };
            let x = (area.x + place / 40.0 * area.w - justify * w).clamp(0.0, (wide - w).max(0.0)).round();
            // A double-height row fills two, and the bottom row is number 23 or 24.
            let (first, last) = (row(&group[0]), &group[near - 1]);
            let tall = last.spans.iter().any(|s| s.style.double_height);
            let bottom = f32::from(row(last)) + if tall { 2.0 } else { 1.0 };
            let y = match f32::from(first) + bottom {
                sum if sum > 25.0 => area.y + bottom / 25.0 * area.h - h,
                _ => area.y + f32::from(first) / 25.0 * area.h,
            };
            let y = y.clamp(0.0, (high - h).max(0.0)).round();
            self.block(&rows, x, y, w, justify);
        }
    }

    /// A full page, with each character in its cell.
    fn page(&mut self, lines: &[Line], area: Rect) {
        let (cw, ch) = (area.w / 40.0, area.h / 25.0);
        for line in lines {
            let Some((row, column)) = line.cell else { continue };
            let mut column = f32::from(column);
            for span in &line.spans {
                let s = &span.style;
                let (across, down) = (if s.double_width { 2.0 } else { 1.0 }, if s.double_height { 2.0 } else { 1.0 });
                let (color, back) = (s.color.unwrap_or([255; 4]), s.background.unwrap_or([0, 0, 0, 255]));
                let (top, bottom) = ((area.y + f32::from(row) * ch).round(), (area.y + (f32::from(row) + down) * ch).round());
                let size = ch * 0.8 * if down > 1.0 { 1.4 } else { 1.0 };
                for c in span.text.chars().filter(|c| !c.is_control()) {
                    // A loose mark is put on the character before.
                    let mark = matches!(c, '\u{300}'..='\u{36f}');
                    if mark {
                        column -= across;
                    }
                    let (left, right) = ((area.x + column * cw).round(), (area.x + (column + across) * cw).round());
                    let cell = Rect::new(left, top, right - left, bottom - top);
                    column += across;
                    if !mark {
                        self.canvas.fill(cell, 0.0, back);
                    }
                    if let Some(bits) = blocks(c) {
                        self.blocks(bits, cell, color);
                    } else if c != ' ' {
                        let glyph = self.canvas.fonts.styled(c, size, face(s), 0.0);
                        let x = left + (cell.w - glyph.advance) / 2.0;
                        let base = top + (cell.h - size * ROW) / 2.0 + size * ROW * BASE;
                        self.canvas.glyph(&glyph, x.round() as i32, base.round() as i32, color);
                    }
                    if s.underline {
                        self.canvas.fill(Rect::new(left, bottom - 2.0, cell.w, 1.0), 0.0, color);
                    }
                }
            }
        }
    }

    /// Six small squares, two across and three down.
    fn blocks(&mut self, bits: u8, cell: Rect, color: Rgba) {
        for n in (0..6).filter(|n| bits >> n & 1 != 0) {
            let (x, y) = ((n & 1) as f32, (n >> 1) as f32);
            let edge = |from: f32, size: f32, part: f32| (from + size * part).round();
            let (x0, x1) = (edge(cell.x, cell.w, x / 2.0), edge(cell.x, cell.w, (x + 1.0) / 2.0));
            let (y0, y1) = (edge(cell.y, cell.h, y / 3.0), edge(cell.y, cell.h, (y + 1.0) / 3.0));
            self.canvas.fill(Rect::new(x0, y0, x1 - x0, y1 - y0), 0.0, color);
        }
    }

    fn bitmap(&mut self, bitmap: &Bitmap) {
        let (cw, ch) = (bitmap.canvas.0.max(1) as f32, bitmap.canvas.1.max(1) as f32);
        let (wide, high) = (self.wide(), self.high());
        // A DVD and ordinary TV have non-square pixels and always fill the picture. In HD
        // they are square: if the film has been cropped, the surface extends outside the picture.
        let across = wide / cw;
        let down = if cw < 1280.0 { high / ch } else { across };
        let above = (high - ch * down) / 2.0;
        for p in &bitmap.parts {
            let (w, h) = (p.width as f32 * across, p.height as f32 * down);
            let (w, h) = ((w.round() as usize).max(1), (h.round() as usize).max(1));
            if p.pixels.len() != p.width as usize * p.height as usize || p.pixels.is_empty() || w > 4 * self.canvas.width || h > 4 * self.canvas.height {
                continue;
            }
            let pixels = resize(&p.pixels, &p.palette, p.width as usize, w, h);
            let fit = |v: f32, size: usize, most: f32| v.clamp(0.0, (most - size as f32).max(0.0)).round() as i32;
            let (x, y) = (fit(p.x as f32 * across, w, wide), fit(above + p.y as f32 * down, h, high));
            self.canvas.picture(x, y, w, &pixels);
        }
    }
}

/// Which of the six squares are filled, for Unicode's block characters.
fn blocks(c: char) -> Option<u8> {
    Some(match c {
        '\u{1fb00}'..='\u{1fb3b}' => {
            // Those that already existed in Unicode are skipped: 21, 42 and 63.
            let n = (c as u32 - 0x1fb00) as u8 + 1;
            n + u8::from(n >= 21) + u8::from(n >= 41)
        }
        '▌' => 0b010101,
        '▐' => 0b101010,
        '█' => 0b111111,
        _ => return None,
    })
}

/// Splits a line that is too long into as few and as even lines as possible.
fn wrap<'a>(letters: &[Letter<'a>], most: f32, size: f32) -> Vec<Row<'a>> {
    let width: f32 = letters.iter().map(|l| l.advance).sum();
    if width <= most {
        return vec![Row::new(letters, size)];
    }
    let cuts = cut(letters, most);
    let (mut low, mut high) = (width / (cuts.len() + 1) as f32, most);
    for _ in 0..10 {
        let middle = (low + high) / 2.0;
        if cut(letters, middle).len() <= cuts.len() { high = middle } else { low = middle }
    }
    let cuts = cut(letters, high);
    let starts = std::iter::once(0).chain(cuts.iter().copied());
    let ends = cuts.iter().copied().chain([letters.len()]);
    starts.zip(ends).map(|(a, b)| Row::new(&letters[a..b], size)).collect()
}

/// Where new lines start, if none may be wider than `most`.
fn cut(letters: &[Letter], most: f32) -> Vec<usize> {
    // Chinese and Japanese are written without spaces and may be split anywhere.
    let dense = |c: char| matches!(c, '\u{2e80}'..='\u{9fff}' | '\u{f900}'..='\u{faff}' | '\u{20000}'..='\u{3ffff}');
    let closing = |c: char| "、。，．！？）」』】〕ー".contains(c);
    let (mut cuts, mut start, mut used, mut chance, mut weak) = (Vec::new(), 0, 0.0, None, None);
    for (n, l) in letters.iter().enumerate() {
        if n > start {
            let before = letters[n - 1].last;
            let after_word = l.first != ' ' && (before == ' ' || before == '-' && n > start + 1);
            if after_word || before == '\u{200b}' || (dense(before) || dense(l.first)) && !closing(l.first) && l.first != ' ' {
                chance = Some(n);
            } else if syllable(before, l.first) {
                weak = Some(n);
            }
        }
        if used + l.advance > most && l.first != ' ' && n > start {
            // A word that is wider than the picture is split in the middle.
            let fits = |at: &usize| *at > start;
            let at = chance.take().filter(fits).or(weak.take().filter(fits)).unwrap_or(n);
            cuts.push(at);
            start = at;
            used = letters[at..n].iter().map(|l| l.advance).sum();
        }
        used += l.advance;
    }
    cuts
}

/// Where it is possible to split in scripts without spaces between the words. Word boundaries
/// require a dictionary, so these are only boundaries between syllables.
fn syllable(before: char, c: char) -> bool {
    match (before, c) {
        // Thai and Lao: before a vowel that comes first, or after one that comes last.
        ('\u{e01}'..='\u{eff}', '\u{e40}'..='\u{e44}' | '\u{ec0}'..='\u{ec4}') => true,
        ('\u{e30}' | '\u{e33}' | '\u{e46}' | '\u{eb0}' | '\u{eb3}' | '\u{ec6}', '\u{e01}'..='\u{e2e}' | '\u{e81}'..='\u{eae}') => true,
        // The Tibetan dot, and before a consonant in Burmese and Khmer.
        ('\u{f0b}', _) => true,
        ('\u{1000}'..='\u{109f}', '\u{1000}'..='\u{102a}') | ('\u{1780}'..='\u{17d3}', '\u{1780}'..='\u{17b3}') => true,
        _ => false,
    }
}

/// How much each old pixel shows in a new one, in one direction. Spans several
/// pixels when shrinking, so that thin strokes do not disappear.
fn weights(old: usize, new: usize) -> Vec<(usize, Vec<f32>)> {
    let step = old as f32 / new as f32;
    let reach = step.max(1.0);
    (0..new)
        .map(|n| {
            let middle = (n as f32 + 0.5) * step - 0.5;
            let first = (middle - reach).ceil().max(0.0) as usize;
            let last = ((middle + reach).floor() as usize).min(old - 1);
            let mut parts: Vec<f32> = (first..=last).map(|o| (1.0 - (o as f32 - middle).abs() / reach).max(0.0)).collect();
            let sum: f32 = parts.iter().sum();
            parts.iter_mut().for_each(|p| *p /= sum.max(1e-6));
            (first, parts)
        })
        .collect()
}

/// Premultiplied colors in a new size.
fn resize(pixels: &[u8], palette: &[Rgba], width: usize, w: usize, h: usize) -> Vec<u8> {
    let colors: Vec<[f32; 4]> = (0..256)
        .map(|n| {
            let [r, g, b, a] = palette.get(n).copied().unwrap_or([0; 4]).map(f32::from);
            [r * a / 255.0, g * a / 255.0, b * a / 255.0, a]
        })
        .collect();
    let height = pixels.len() / width;
    let across = weights(width, w);
    let mut middle = vec![[0f32; 4]; w * height];
    for (row, out) in pixels.chunks_exact(width).zip(middle.chunks_exact_mut(w)) {
        for ((first, parts), out) in across.iter().zip(out) {
            for (&p, part) in row[*first..].iter().zip(parts) {
                let color = &colors[usize::from(p)];
                (0..4).for_each(|n| out[n] += color[n] * part);
            }
        }
    }
    let mut done = Vec::with_capacity(w * h * 4);
    let mut line = vec![[0f32; 4]; w];
    for (first, parts) in weights(height, h) {
        line.fill([0.0; 4]);
        for (row, part) in middle[first * w..].chunks_exact(w).zip(&parts) {
            for (o, i) in line.iter_mut().zip(row) {
                (0..4).for_each(|n| o[n] += i[n] * part);
            }
        }
        done.extend(line.iter().flatten().map(|v| (v + 0.5) as u8));
    }
    done
}
