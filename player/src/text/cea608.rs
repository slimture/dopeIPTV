//! The captions on line 21 (CEA-608), which American and Canadian TV still sends
//! along in the digital picture. Written from 47 CFR 79.101 and its tables.
use super::{Line, Lines, Place, Rgba, Style, Text};

const ROWS: usize = 15;
const COLUMNS: usize = 32;

/// A pair of bytes that belongs to one of the field's two channels.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Pair {
    /// The channel number in the first one is removed: 0x10 to 0x17.
    Control(u8, u8),
    /// Characters. Zero is nothing.
    Letters(u8, u8),
}

/// One of the picture's two fields: which channel is talking right now.
#[derive(Debug, Default)]
pub struct Field {
    channel: Option<usize>,
    /// The previous one, if it was a control code. They are sent twice, and count as one.
    last: Option<(u8, u8)>,
    /// Data about the program (XDS), which exists only in the second field.
    aside: bool,
}

impl Field {
    /// Gives which of the field's channels it applies to, 0 or 1, and what.
    pub fn take(&mut self, second: bool, a: u8, b: u8) -> Option<(usize, Pair)> {
        let odd = |v: u8| v.count_ones() % 2 == 1;
        let (whole, sound) = (odd(a), odd(b));
        let (a, b) = (a & 0x7f, b & 0x7f);
        if !whole && !sound {
            return None;
        }
        let last = self.last.take();
        if !whole {
            // The repeat of a code that has already done its job.
            if last.is_some_and(|l| l.1 == b) {
                return None;
            }
            return self.letters(0x7f, b);
        }
        match a {
            0x10..=0x1f => {
                if !sound || b < 0x20 {
                    return None;
                }
                self.aside = false;
                let channel = usize::from(a >> 3 & 1);
                self.channel = Some(channel);
                if last == Some((a, b)) {
                    return None;
                }
                self.last = Some((a, b));
                Some((channel, Pair::Control(a & 0x17, b)))
            }
            // 0x0f ends, the rest begin or continue.
            1..=0x0f if second => {
                self.aside = a != 0x0f;
                None
            }
            1..=0x0f => self.letters(0, if sound { b } else { 0x7f }),
            _ => self.letters(a, if sound { b } else { 0x7f }),
        }
    }

    fn letters(&self, a: u8, b: u8) -> Option<(usize, Pair)> {
        let seen = |v: u8| if v < 0x20 { 0 } else { v };
        let (a, b) = (seen(a), seen(b));
        let channel = self.channel.filter(|_| !self.aside && (a, b) != (0, 0))?;
        Some((channel, Pair::Letters(a, b)))
    }

    /// Something was lost.
    pub fn lost(&mut self) {
        self.last = None;
    }
}

/// Is this a code that begins captions, or one that switches to text mode?
pub fn begins(pair: Pair) -> Option<bool> {
    match pair {
        Pair::Control(0x14 | 0x15, 0x20 | 0x25..=0x27 | 0x29 | 0x2f) => Some(true),
        Pair::Control(0x14 | 0x15, 0x2a | 0x2b) => Some(false),
        _ => None,
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
struct Look {
    /// White, green, blue, cyan, red, yellow, magenta and black.
    color: u8,
    italic: bool,
    underline: bool,
    flash: bool,
    /// The color behind, and whether it is semi-transparent.
    back: Option<(u8, bool)>,
}

type Cell = Option<(char, Look)>;
type Screen = [[Cell; COLUMNS]; ROWS];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Mode {
    /// Written in hidden memory and shown all at once.
    Pop,
    /// Rolls up, with this many rows.
    Roll(usize),
    /// Written directly on the screen.
    Paint,
}

#[derive(Debug, Clone, Copy)]
struct Cursor {
    row: usize,
    /// `COLUMNS` when the row is full.
    column: usize,
    look: Look,
}

impl Default for Cursor {
    fn default() -> Self {
        Self { row: ROWS - 1, column: 0, look: Look::default() }
    }
}

/// One of CC1 to CC4.
pub struct Channel {
    mode: Option<Mode>,
    shown: Box<Screen>,
    hidden: Box<Screen>,
    /// What is shown has rolled into view.
    rolled: bool,
    /// The position in hidden memory, and on the screen.
    cursors: [Cursor; 2],
}

impl Default for Channel {
    fn default() -> Self {
        let empty = || Box::new([[None; COLUMNS]; ROWS]);
        Self { mode: None, shown: empty(), hidden: empty(), rolled: false, cursors: Default::default() }
    }
}

fn wipe(screen: &mut Screen) {
    screen.fill([None; COLUMNS]);
}

impl Channel {
    fn place(&mut self) -> &mut Cursor {
        &mut self.cursors[usize::from(self.mode != Some(Mode::Pop))]
    }

    fn row(&mut self) -> &mut [Cell; COLUMNS] {
        let row = self.place().row;
        if self.mode == Some(Mode::Pop) { &mut self.hidden[row] } else { &mut self.shown[row] }
    }

    fn put(&mut self, c: Option<char>, look: Look) {
        let at = self.place().column.min(COLUMNS - 1);
        self.row()[at] = c.map(|c| (c, look));
        self.place().column = at + 1;
        self.rolled &= self.mode != Some(Mode::Paint);
    }

    fn back(&mut self) {
        if let Some(at) = self.place().column.checked_sub(1) {
            self.row()[at] = None;
            self.place().column = at;
        }
    }

    /// True when what is shown may have changed.
    pub fn take(&mut self, pair: Pair) -> bool {
        match pair {
            Pair::Control(a, b) => self.control(a, b),
            Pair::Letters(a, b) => {
                if self.mode.is_none() {
                    return false;
                }
                let look = self.place().look;
                [a, b].into_iter().filter(|&v| v != 0).for_each(|v| self.put(Some(usual(v)), look));
                self.mode != Some(Mode::Pop)
            }
        }
    }

    fn control(&mut self, a: u8, b: u8) -> bool {
        if let (0x14 | 0x15, 0x20..=0x2f) = (a, b) {
            return self.command(b);
        }
        let Some(mode) = self.mode else { return false };
        let mut look = self.place().look;
        match (a, b) {
            (_, 0x40..) => self.address(mode, a, b),
            (0x11, 0x20..=0x2f) => {
                let kind = b >> 1 & 7;
                if kind == 7 {
                    look.italic = true;
                } else {
                    (look.color, look.italic) = (kind, false);
                }
                (look.underline, look.flash) = (b & 1 != 0, false);
                self.space(look);
            }
            (0x11, 0x39) => self.put(None, look),
            (0x11, 0x30..=0x3f) => self.put(Some(SPECIAL[usize::from(b - 0x30)]), look),
            (0x12 | 0x13, 0x20..=0x3f) => {
                // Before it is an ordinary character, for receivers that do not know these.
                self.back();
                self.put(Some(EXTENDED[usize::from(a - 0x12)][usize::from(b - 0x20)]), look);
            }
            (0x17, 0x21..=0x23) => {
                let place = self.place();
                place.column = (place.column + usize::from(b - 0x20)).min(COLUMNS - 1);
                return false;
            }
            (0x10, 0x20..=0x2f) => {
                look.back = Some((b >> 1 & 7, b & 1 != 0));
                self.replace(look);
            }
            (0x17, 0x2d) => {
                look.back = None;
                self.replace(look);
            }
            (0x17, 0x2e | 0x2f) => {
                (look.color, look.italic, look.underline) = (7, false, b & 1 != 0);
                self.replace(look);
            }
            _ => return false,
        }
        mode != Mode::Pop
    }

    /// Style codes take one position, like a space.
    fn space(&mut self, look: Look) {
        self.place().look = look;
        self.put(Some(' '), Look { underline: false, flash: false, ..look });
    }

    /// The ones added later have an ordinary space before them, which they replace.
    fn replace(&mut self, look: Look) {
        let before = self.place().column.checked_sub(1);
        if before.is_some_and(|at| matches!(self.row()[at], Some((' ', _)))) {
            self.back();
        }
        self.space(look);
    }

    /// Row, indent and style.
    fn address(&mut self, mode: Mode, a: u8, b: u8) {
        const FIRST: [usize; 8] = [10, 0, 2, 11, 13, 4, 6, 8];
        let row = FIRST[usize::from(a & 7)] + usize::from(b >> 5 & 1 != 0 && a & 7 != 0);
        let kind = b >> 1 & 0xf;
        let mut look = Look { underline: b & 1 != 0, ..Look::default() };
        match kind {
            7 => look.italic = true,
            0..=6 => look.color = kind,
            _ => {}
        }
        let mut row = row;
        if let Mode::Roll(count) = mode {
            row = row.max(count - 1);
            let old = self.place().row;
            if row != old {
                // The whole box moves along.
                let kept: Vec<_> = (0..count).map(|n| std::mem::replace(&mut self.shown[old - n], [None; COLUMNS])).collect();
                kept.into_iter().enumerate().for_each(|(n, line)| self.shown[row - n] = line);
            }
        }
        *self.place() = Cursor { row, column: if kind > 7 { usize::from(kind - 8) * 4 } else { 0 }, look };
    }

    fn command(&mut self, b: u8) -> bool {
        match b {
            0x20 => self.mode = Some(Mode::Pop),
            0x25..=0x27 => {
                let count = usize::from(b - 0x23);
                wipe(&mut self.hidden);
                let keep = self.rolled;
                self.mode = Some(Mode::Roll(count));
                if !keep {
                    wipe(&mut self.shown);
                    self.cursors[1] = Cursor::default();
                    self.rolled = true;
                }
                let base = self.cursors[1].row.max(count - 1);
                self.cursors[1].row = base;
                self.shown[..base + 1 - count].fill([None; COLUMNS]);
                return true;
            }
            0x29 => self.mode = Some(Mode::Paint),
            // Text mode is something other than captions, for example a program guide.
            0x2a | 0x2b => self.mode = None,
            0x2c => {
                wipe(&mut self.shown);
                return true;
            }
            0x2e => wipe(&mut self.hidden),
            0x2f => {
                self.mode = Some(Mode::Pop);
                std::mem::swap(&mut self.shown, &mut self.hidden);
                self.rolled = false;
                return true;
            }
            _ => {
                let Some(mode) = self.mode else { return false };
                match b {
                    0x21 => self.back(),
                    0x24 => {
                        let at = self.place().column.min(COLUMNS - 1);
                        self.row()[at..].fill(None);
                    }
                    0x28 => {
                        let look = Look { flash: true, ..self.place().look };
                        self.space(look);
                    }
                    0x2d => {
                        let Mode::Roll(count) = mode else { return false };
                        let base = self.place().row;
                        self.shown[base + 1 - count..=base].rotate_left(1);
                        self.shown[base] = [None; COLUMNS];
                        *self.place() = Cursor { row: base, ..Cursor::default() };
                    }
                    _ => return false,
                }
                return mode != Mode::Pop;
            }
        }
        false
    }

    /// What is shown now.
    pub fn text(&self) -> Option<Text> {
        let line = |(row, cells): (usize, &[Cell; COLUMNS])| {
            let seen = |c: &Cell| c.is_some_and(|(c, look)| c != ' ' || shade(look.back).is_some());
            let (first, last) = (cells.iter().position(seen)?, cells.iter().rposition(seen)?);
            let mut spans = Lines::default();
            for cell in &cells[first..=last] {
                let (c, look) = cell.unwrap_or((' ', Look::default()));
                spans.push(c, &style(look));
            }
            // The teletext grid has 25 rows and 40 columns over almost the whole picture, and
            // these 15 and 32 lie in the part that was always visible on an old TV.
            let cell = ((2 + (row * 20 + 7) / 14) as u8, first as u8 + 4);
            Some(Line { spans: spans.finish().pop()?.spans, cell: Some(cell) })
        };
        let lines: Vec<Line> = self.shown.iter().enumerate().filter_map(line).collect();
        (!lines.is_empty()).then(|| Text { lines, place: Place::default(), ..Text::default() })
    }
}

fn rgb(color: u8) -> [u8; 3] {
    [[255; 3], [0, 255, 0], [0, 0, 255], [0, 255, 255], [255, 0, 0], [255, 255, 0], [255, 0, 255], [0; 3]][usize::from(color & 7)]
}

/// Black is the usual color, and then the viewer decides how it looks.
fn shade(back: Option<(u8, bool)>) -> Option<Rgba> {
    let (color, half) = back.filter(|b| b.0 != 7)?;
    let [r, g, b] = rgb(color);
    Some([r, g, b, if half { 128 } else { 255 }])
}

fn style(look: Look) -> Style {
    let [r, g, b] = rgb(look.color);
    Style {
        color: (look.color != 0).then_some([r, g, b, 255]),
        background: shade(look.back),
        italic: look.italic,
        underline: look.underline,
        flash: look.flash,
        ..Style::default()
    }
}

/// Almost like ASCII.
fn usual(byte: u8) -> char {
    match byte {
        0x2a => 'á',
        0x5c => 'é',
        0x5e => 'í',
        0x5f => 'ó',
        0x60 => 'ú',
        0x7b => 'ç',
        0x7c => '÷',
        0x7d => 'Ñ',
        0x7e => 'ñ',
        0x7f => '█',
        _ => byte.into(),
    }
}

const SPECIAL: [char; 16] = ['®', '°', '½', '¿', '™', '¢', '£', '♪', 'à', ' ', 'è', 'â', 'ê', 'î', 'ô', 'û'];
const EXTENDED: [[char; 32]; 2] = [
    [
        'Á', 'É', 'Ó', 'Ú', 'Ü', 'ü', '‘', '¡', '*', '\'', '—', '©', '℠', '•', '“', '”', 'À', 'Â', 'Ç', 'È', 'Ê', 'Ë', 'ë', 'Î',
        'Ï', 'ï', 'Ô', 'Ù', 'ù', 'Û', '«', '»',
    ],
    [
        'Ã', 'ã', 'Í', 'Ì', 'ì', 'Ò', 'ò', 'Õ', 'õ', '{', '}', '\\', '^', '_', '|', '~', 'Ä', 'ä', 'Ö', 'ö', 'ß', '¥', '¤', '│',
        'Å', 'å', 'Ø', 'ø', '┌', '┐', '└', '┘',
    ],
];
