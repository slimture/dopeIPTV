//! The digital captions in American and Canadian TV (CEA-708). The rules for
//! receivers are in 47 CFR 79.102.
use super::{Align, Line, Lines, Place, Rgba, Style, Text};
use std::collections::VecDeque;

/// How much may wait while a service has asked for a pause.
const MOST_WAITING: usize = 128;
/// How many rows and columns a window may have.
const ROWS: usize = 16;
const COLUMNS: usize = 64;

/// Assembles the packets, which are spread over several pictures.
#[derive(Debug, Default)]
pub struct Packets {
    data: Vec<u8>,
    open: bool,
    number: Option<u8>,
    lost: bool,
}

/// A block for a service. `lost`: something before it is missing.
pub struct Block<'a> {
    pub service: u8,
    pub data: &'a [u8],
    pub lost: bool,
}

impl Packets {
    /// Two more bytes, and whether they begin a new packet.
    pub fn take(&mut self, start: bool, bytes: [u8; 2], mut each: impl FnMut(Block)) {
        if start {
            // A packet can be shorter than it says. The blocks that are complete still apply.
            self.finish(&mut each);
            self.open = true;
        }
        if self.open {
            self.data.extend(bytes);
            if self.data.len() >= self.size() {
                self.finish(&mut each);
            }
        }
    }

    /// Something was lost in the stream.
    pub fn lost(&mut self) {
        self.data.clear();
        (self.open, self.lost, self.number) = (false, true, None);
    }

    fn size(&self) -> usize {
        match self.data.first().map_or(0, |b| b & 0x3f) {
            0 => 128,
            half => usize::from(half) * 2,
        }
    }

    fn finish(&mut self, each: &mut impl FnMut(Block)) {
        if !std::mem::take(&mut self.open) {
            return;
        }
        let whole = self.data.len().min(self.size());
        let number = self.data[0] >> 6;
        let lost = std::mem::take(&mut self.lost) || self.number.is_some_and(|n| (n + 1) & 3 != number);
        self.number = Some(number);
        let mut rest = &self.data[1..whole];
        while let [head, after @ ..] = rest {
            let (mut service, size) = (head >> 5, usize::from(head & 0x1f));
            rest = after;
            if service == 7 && size > 0 {
                let [more, after @ ..] = rest else { break };
                (service, rest) = (more & 0x3f, after);
            }
            // The rest is padding.
            if service == 0 || size == 0 {
                break;
            }
            let Some((data, after)) = rest.split_at_checked(size) else {
                self.lost = true;
                break;
            };
            each(Block { service, data, lost });
            rest = after;
        }
        self.data.clear();
    }
}

/// What begins in `data`, and how long it is. Nothing when it is not complete.
fn code(data: &[u8]) -> Option<(Code, usize)> {
    let first = *data.first()?;
    let (code, size) = match first {
        // The extended part: one more character, or something that may be skipped.
        0x10 => {
            let second = *data.get(1)?;
            match second {
                0x00..=0x1f => (Code::Nothing, 2 + usize::from(second >> 3)),
                0x80..=0x87 => (Code::Nothing, 6),
                0x88..=0x8f => (Code::Nothing, 7),
                0x90..=0x9f => (Code::Nothing, 3 + usize::from(data.get(2)? & 0x3f)),
                0x20..=0x7f => (Code::Letter(more(second)), 2),
                _ => (Code::Letter('_'), 2),
            }
        }
        0x18 => {
            let wide = u16::from_be_bytes([*data.get(1)?, *data.get(2)?]);
            let letter = char::from_u32(wide.into()).filter(|c| !c.is_control());
            (Code::Letter(letter.unwrap_or('_')), 3)
        }
        0x00..=0x0f => (Code::Control(first), 1),
        0x11..=0x17 => (Code::Nothing, 2),
        0x19..=0x1f => (Code::Nothing, 3),
        0x7f => (Code::Letter('♪'), 1),
        0x20..=0x7e | 0xa0..=0xff => (Code::Letter(first.into()), 1),
        0x80..=0x9f => {
            let more = match first {
                0x88..=0x8d => 1,
                0x90 | 0x92 => 2,
                0x91 => 3,
                0x97 => 4,
                0x98.. => 6,
                _ => 0,
            };
            (Code::Command(first), 1 + more)
        }
    };
    (data.len() >= size).then_some((code, size))
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum Code {
    Letter(char),
    Control(u8),
    Command(u8),
    Nothing,
}

/// The extra characters, G2. What is missing becomes an underscore.
fn more(byte: u8) -> char {
    match byte {
        0x20 => ' ',
        0x21 => '\u{a0}',
        0x25 => '…',
        0x2a => 'Š',
        0x2c => 'Œ',
        0x30 => '█',
        0x31 => '‘',
        0x32 => '’',
        0x33 => '“',
        0x34 => '”',
        0x35 => '•',
        0x39 => '™',
        0x3a => 'š',
        0x3c => 'œ',
        0x3d => '℠',
        0x3f => 'Ÿ',
        0x76 => '⅛',
        0x77 => '⅜',
        0x78 => '⅝',
        0x79 => '⅞',
        0x7a => '│',
        0x7b => '┐',
        0x7c => '└',
        0x7d => '─',
        0x7e => '┘',
        0x7f => '┌',
        _ => '_',
    }
}

/// Does the service have something to show? A window must have been described, and then
/// letters must come. `opened` remembers the window between the blocks.
pub fn speaks(mut data: &[u8], opened: &mut bool) -> bool {
    while let Some((code, size)) = code(data) {
        match code {
            Code::Command(0x98..) => *opened = true,
            Code::Letter(c) if *opened && !c.is_whitespace() => return true,
            _ => {}
        }
        data = &data[size..];
    }
    false
}

#[derive(Debug, Clone, Copy, PartialEq)]
struct Pen {
    size: u8,
    italic: bool,
    underline: bool,
    /// Color and opacity: solid, flashing, half or none.
    front: (u8, u8),
    back: (u8, u8),
}

/// White on black. The other predefined styles differ only in typeface and background.
const PEN: Pen = Pen { size: 1, italic: false, underline: false, front: (0b10_1010, 0), back: (0, 0) };

#[derive(Debug, Clone)]
struct Window {
    visible: bool,
    priority: u8,
    /// Which point of the window is at the position: 0 top left, 8 bottom right.
    corner: u8,
    /// From the top and from the left, as fractions of the safe area.
    at: (f32, f32),
    rows: usize,
    columns: usize,
    justify: u8,
    wrap: bool,
    row: usize,
    column: usize,
    pen: Pen,
    cells: Vec<Vec<Option<(char, Pen)>>>,
}

/// One of the services.
#[derive(Default)]
pub struct Service {
    windows: [Option<Window>; 8],
    current: usize,
    /// The beginning of a code that is not complete, or what is waiting for the pause to end.
    waiting: VecDeque<u8>,
    until: Option<i64>,
}

impl Service {
    /// When the pause ends, if there is one.
    pub fn until(&self) -> Option<i64> {
        self.until
    }

    /// The pause is over at `time`. True when what is shown may have changed.
    pub fn go_on(&mut self, time: i64) -> bool {
        self.until = None;
        self.run(time)
    }

    pub fn take(&mut self, block: &Block, time: i64) -> bool {
        if block.lost && self.until.is_none() {
            self.waiting.clear();
        }
        self.waiting.extend(block.data);
        // The pause can be undone, and it is over when nothing more fits.
        if self.until.is_some() && (self.waiting.len() > MOST_WAITING || self.is_undone()) {
            self.until = None;
        }
        if self.until.is_some() { false } else { self.run(time) }
    }

    fn is_undone(&mut self) -> bool {
        let mut data: &[u8] = self.waiting.make_contiguous();
        while let Some((code, size)) = code(data) {
            if matches!(code, Code::Command(0x8e | 0x8f)) {
                return true;
            }
            data = &data[size..];
        }
        false
    }

    fn run(&mut self, time: i64) -> bool {
        let mut data: Vec<u8> = std::mem::take(&mut self.waiting).into();
        let (mut at, mut changed) = (0, false);
        while let Some((code, size)) = code(&data[at..]) {
            let body = &data[at + 1..at + size];
            at += size;
            match code {
                Code::Command(0x8d) => {
                    // Tenths of a second. If a cancel comes later in the block it is not a pause.
                    let rest = data.split_off(at);
                    let length = i64::from(data[at - 1]) * super::SECOND / 10;
                    self.waiting = rest.into();
                    if length > 0 && !self.is_undone() {
                        self.until = Some(time.saturating_add(length));
                        return changed;
                    }
                    data = std::mem::take(&mut self.waiting).into();
                    at = 0;
                }
                Code::Command(command) => changed |= self.command(command, body),
                Code::Letter(c) => changed |= self.letter(c),
                Code::Control(c) => changed |= self.control(c),
                Code::Nothing => {}
            }
        }
        self.waiting = data.split_off(at).into();
        changed
    }

    fn window(&mut self) -> Option<&mut Window> {
        self.windows[self.current].as_mut()
    }

    fn letter(&mut self, c: char) -> bool {
        self.window().is_some_and(|w| {
            w.write(c);
            w.visible
        })
    }

    fn control(&mut self, c: u8) -> bool {
        let Some(w) = self.window() else { return false };
        match c {
            0x08 => {
                if let Some(at) = w.column.checked_sub(1) {
                    w.column = at;
                    w.cells[w.row][at] = None;
                }
            }
            0x0c => {
                w.clear();
                (w.row, w.column) = (0, 0);
            }
            0x0d => w.next_row(),
            0x0e => {
                w.cells[w.row].fill(None);
                w.column = 0;
            }
            _ => return false,
        }
        w.visible
    }

    fn command(&mut self, command: u8, body: &[u8]) -> bool {
        match command {
            0x80..=0x87 => self.current = usize::from(command & 7),
            0x88..=0x8c => {
                let mut changed = false;
                for (_, slot) in self.windows.iter_mut().enumerate().filter(|(n, _)| body[0] >> n & 1 != 0) {
                    let Some(w) = slot else { continue };
                    let before = w.visible;
                    match command {
                        0x88 => w.clear(),
                        0x89 => w.visible = true,
                        0x8a => w.visible = false,
                        0x8b => w.visible = !w.visible,
                        _ => *slot = None,
                    }
                    changed |= before || slot.as_ref().is_some_and(|w| w.visible);
                }
                return changed;
            }
            0x8f => {
                let seen = self.windows.iter().flatten().any(|w| w.visible);
                self.windows = Default::default();
                return seen;
            }
            0x90 => {
                if let Some(w) = self.window() {
                    (w.pen.size, w.pen.italic, w.pen.underline) = (body[0] & 3, body[1] & 0x80 != 0, body[1] & 0x40 != 0);
                }
            }
            0x91 => {
                if let Some(w) = self.window() {
                    let color = |b: u8| (b & 0x3f, b >> 6);
                    (w.pen.front, w.pen.back) = (color(body[0]), color(body[1]));
                }
            }
            0x92 => {
                if let Some(w) = self.window() {
                    w.row = usize::from(body[0] & 0xf).min(w.rows - 1);
                    w.column = usize::from(body[1] & 0x3f).min(w.columns - 1);
                }
            }
            0x97 => {
                if let Some(w) = self.window() {
                    let justify = body[2] & 3;
                    // A new justification empties the window.
                    if w.justify != justify {
                        w.clear();
                    }
                    (w.justify, w.wrap) = (justify, body[2] & 0x40 != 0);
                    return w.visible;
                }
            }
            0x98.. => return self.define(usize::from(command & 7), body),
            _ => {}
        }
        false
    }

    fn define(&mut self, n: usize, d: &[u8]) -> bool {
        self.current = n;
        let (rows, columns) = (usize::from(d[3] & 0xf) + 1, usize::from(d[4] & 0x3f) + 1);
        let (down, across) = (f32::from(d[1] & 0x7f), f32::from(d[2]));
        // Either in percent, or in a grid of 75 and 210.
        let at = if d[1] & 0x80 != 0 { (down / 99.0, across / 99.0) } else { (down / 74.0, across / 209.0) };
        let (window, pen) = (d[5] >> 3 & 7, d[5] & 7);
        let old = self.windows[n].take();
        let was = old.as_ref().is_some_and(|w| w.visible);
        let new = old.is_none();
        let mut w = old.unwrap_or(Window {
            visible: false, priority: 0, corner: 0, at, rows, columns, justify: 0, wrap: false, row: 0, column: 0, pen: PEN, cells: Vec::new(),
        });
        (w.visible, w.priority, w.corner) = (d[0] & 0x20 != 0, d[0] & 7, (d[3] >> 4).min(8));
        (w.at, w.rows, w.columns) = ((at.0.min(1.0), at.1.min(1.0)), rows, columns);
        w.cells.resize_with(rows, Vec::new);
        w.cells.iter_mut().for_each(|r| r.resize(columns, None));
        (w.row, w.column) = (w.row.min(rows - 1), w.column.min(columns));
        // The predefined styles. Zero is the first one for a new window, otherwise the same as before.
        if new || window > 0 {
            (w.justify, w.wrap) = (if matches!(window, 3 | 6) { 2 } else { 0 }, matches!(window, 4..=6));
        }
        if new || pen > 0 {
            w.pen = Pen { back: (0, if pen > 5 { 3 } else { 0 }), ..PEN };
        }
        let shown = w.visible;
        self.windows[n] = Some(w);
        was || shown
    }

    /// What is shown now, in the same grid as teletext.
    pub fn text(&self) -> Option<Text> {
        let mut windows: Vec<&Window> = self.windows.iter().flatten().filter(|w| w.visible).collect();
        windows.sort_by_key(|w| w.priority);
        let mut lines: Vec<Line> = windows.into_iter().flat_map(Window::lines).collect();
        lines.sort_by_key(|l| l.cell);
        (!lines.is_empty()).then(|| Text {
            lines, place: Place { justify: Align::Start, ..Place::default() }, ..Text::default()
        })
    }
}

impl Window {
    fn clear(&mut self) {
        self.cells.iter_mut().for_each(|r| r.fill(None));
    }

    fn next_row(&mut self) {
        self.column = 0;
        if self.row + 1 < self.rows {
            self.row += 1;
        } else {
            self.cells.rotate_left(1);
            self.cells[self.row].fill(None);
        }
    }

    fn write(&mut self, c: char) {
        if self.column >= self.columns {
            // The row is full. With word wrap the started word moves down too.
            let row = &self.cells[self.row];
            let blank = |cell: &Option<(char, Pen)>| cell.is_none_or(|(c, _)| c == ' ');
            let word = row.iter().rposition(|cell| blank(cell) || cell.is_some_and(|c| c.0 == '-')).map_or(0, |at| at + 1);
            let moved = if self.wrap && c != ' ' && word > 0 { self.cells[self.row].split_off(word) } else { Vec::new() };
            let (row, columns) = (self.row, self.columns);
            self.cells[row].resize(columns, None);
            self.next_row();
            if self.wrap && c == ' ' {
                return;
            }
            self.column = moved.len();
            self.cells[self.row][..moved.len()].copy_from_slice(&moved);
        }
        self.cells[self.row][self.column] = Some((c, self.pen));
        self.column += 1;
    }

    fn lines(&self) -> Vec<Line> {
        // The 25 rows and 40 columns of teletext are in the middle of the picture. The safe area is
        // four fifths of it, and here it is converted to the same cells.
        const HIGH: f32 = 25.0 / 0.94;
        const WIDE: f32 = 40.0 / 0.94 * 4.0 / 3.0;
        const ROW: f32 = 0.8 / 15.0 * HIGH;
        let part = |n: u8| f32::from(n) / 2.0;
        let top = (0.07 + 0.8 * self.at.0) * HIGH - part(self.corner / 3) * self.rows as f32 * ROW;
        let columns = self.columns as f32;
        let left = 20.0 + (0.8 * self.at.1 - 0.4) * WIDE - part(self.corner % 3) * columns;
        // Rather inward than outside the edge.
        let left = left.min(40.0 - columns).max(0.0);
        let line = |(row, cells): (usize, &Vec<Option<(char, Pen)>>)| {
            let seen = |c: &Option<(char, Pen)>| c.is_some_and(|(c, pen)| !matches!(c, ' ' | '\u{a0}') || shade(pen.back).is_some());
            let (first, last) = (cells.iter().position(seen)?, cells.iter().rposition(seen)?);
            let mut spans = Lines::default();
            for cell in &cells[first..=last] {
                let (c, pen) = cell.unwrap_or((' ', PEN));
                spans.push(c, &style(pen));
            }
            let free = self.columns - (last + 1 - first);
            let column = left + match self.justify {
                1 => free as f32,
                2 => free as f32 / 2.0,
                _ => first as f32,
            };
            let row = (top + row as f32 * ROW).round().clamp(0.0, 24.0);
            Some(Line { spans: spans.finish().pop()?.spans, cell: Some((row as u8, column.round().clamp(0.0, 39.0) as u8)) })
        };
        self.cells.iter().enumerate().filter_map(line).collect()
    }
}

/// Two bits for each color. The standard counts two as full strength, and three as even
/// stronger: if there is no three, the strongest becomes the highest.
fn rgb(color: u8) -> [u8; 3] {
    let parts = [color >> 4 & 3, color >> 2 & 3, color & 3];
    parts.map(|p| if parts.contains(&3) { p * 85 } else { [0, 128, 255, 255][usize::from(p)] })
}

/// Black is the usual color, and then the viewer decides how it looks.
fn shade((color, cover): (u8, u8)) -> Option<Rgba> {
    let [r, g, b] = rgb(color);
    (color != 0 && cover != 3).then_some([r, g, b, if cover == 2 { 128 } else { 255 }])
}

fn style(pen: Pen) -> Style {
    let ([r, g, b], cover) = (rgb(pen.front.0), pen.front.1);
    let full = [r, g, b, [255, 255, 128, 0][usize::from(cover & 3)]];
    Style {
        color: (full != [255; 4]).then_some(full),
        background: shade(pen.back),
        italic: pen.italic,
        underline: pen.underline,
        flash: cover == 1,
        // The usual size is the player's own.
        size: match pen.size {
            0 => Some(0.042),
            2 => Some(0.073),
            _ => None,
        },
        ..Style::default()
    }
}

const _: () = assert!(ROWS == 0xf + 1 && COLUMNS == 0x3f + 1);
