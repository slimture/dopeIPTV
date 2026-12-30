//! From a transmitted page to styled lines (EN 300 706, chapter 12).
use super::charset::{Charset, compose, mosaic};
use super::{BAD, Stored};
use crate::text::{Align, Content, Line, Place, Rgba, Span, Style, Text};

const COLORS: [Rgba; 8] = [
    [0, 0, 0, 255],
    [255, 0, 0, 255],
    [0, 255, 0, 255],
    [255, 255, 0, 255],
    [0, 0, 255, 255],
    [255, 0, 255, 255],
    [0, 255, 255, 255],
    [255, 255, 255, 255],
];

#[derive(Clone, Copy)]
struct Cell {
    c: char,
    mark: Option<char>,
    look: Look,
    boxed: bool,
    concealed: bool,
    /// Covered by a wide character to the left.
    covered: bool,
}

#[derive(Clone, Copy, PartialEq)]
struct Look {
    color: u8,
    background: u8,
    flash: bool,
    tall: bool,
    wide: bool,
    bold: bool,
    italic: bool,
    underline: bool,
}

const PLAIN: Look = Look {
    color: 7,
    background: 0,
    flash: false,
    tall: false,
    wide: false,
    bold: false,
    italic: false,
    underline: false,
};

type Row = [Cell; 40];

pub(super) fn render(page: &Stored, designated: Option<(u8, u8)>, group: u8) -> Option<Content> {
    if page.hide_all {
        return None;
    }
    let group = designated.map_or(group, |d| d.0 >> 3);
    let first = Charset::new(group, page.option).or(Charset::new(0, page.option)).or(Charset::new(0, 0))?;
    let second = designated.and_then(|d| Charset::new(d.1 >> 3, d.1 & 7));
    let mut rows: Vec<Option<Row>> = Vec::new();
    let mut under_tall = false;
    for row in &page.rows {
        // The row below one with tall characters is not drawn separately.
        let row = row.filter(|_| !under_tall);
        under_tall = row.is_some_and(|r| r.iter().any(|c| matches!(c, 0x0d | 0x0f)));
        rows.push(row.map(|r| level_one(&r, first, second)));
    }
    enhance(&page.extra, first, &mut rows);
    let from = usize::from(page.hide_header);
    let mut lines = Vec::new();
    for (n, row) in rows.iter().enumerate().skip(from) {
        if let Some(row) = row {
            split(row, n as u8, page.boxed, &mut lines);
        }
    }
    let place = Place { justify: Align::Start, ..Place::default() };
    (!lines.is_empty()).then_some(Content::Text(Text { lines, place, ..Text::default() }))
}

fn level_one(row: &[u8; 40], first: Charset, second: Option<Charset>) -> Row {
    let mut look = PLAIN;
    let (mut boxed, mut concealed, mut graphics, mut hold) = (false, false, false, false);
    let mut held = ' ';
    let mut set = first;
    let mut covered = false;
    std::array::from_fn(|n| {
        let code = row[n];
        // This applies already in its own cell.
        match code {
            0x09 => look.flash = false,
            0x0c => {
                if look.tall || look.wide {
                    held = ' ';
                }
                (look.tall, look.wide) = (false, false);
            }
            0x18 => concealed = true,
            0x1c => look.background = 0,
            0x1d => look.background = look.color,
            0x1e => hold = true,
            _ => {}
        }
        let c = match code {
            BAD => ' ',
            0..0x20 if hold && graphics => held,
            0..0x20 => ' ',
            _ if graphics && code & 0x20 != 0 => {
                held = mosaic(code);
                held
            }
            _ => set.g0(code, true),
        };
        // The space where a control code is also becomes wide.
        let wide = look.wide && !covered;
        let cell = Cell { c, mark: None, look: Look { wide, ..look }, boxed, concealed, covered };
        covered = wide;
        // And this from the next cell.
        match code {
            0x00..=0x07 | 0x10..=0x17 => {
                look.color = code & 7;
                concealed = false;
                if graphics != (code >= 0x10) {
                    graphics = !graphics;
                    held = ' ';
                }
            }
            0x08 => look.flash = true,
            0x0a => boxed = false,
            // Two in a row are needed, so that a transmission error does not open a box.
            0x0b => boxed |= matches!(row.get(n + 1), Some(&(0x0b | BAD))) || n > 0 && row[n - 1] == BAD,
            0x0d..=0x0f => {
                let size = (code != 0x0e, code != 0x0d);
                if size != (look.tall, look.wide) {
                    held = ' ';
                }
                (look.tall, look.wide) = size;
            }
            0x1b => {
                if let Some(second) = second {
                    set = if set == first { second } else { first };
                }
            }
            0x1f => hold = false,
            _ => {}
        }
        cell
    })
}

/// Packet 26: characters that replace those on the page (12.3).
fn enhance(extra: &[Option<[Option<u32>; 13]>], first: Charset, rows: &mut [Option<Row>]) {
    // If an address is missing we do not know which row it is about, until the next one comes.
    let mut row = None;
    let mut set = first;
    for packet in extra {
        let Some(packet) = packet else {
            row = None;
            continue;
        };
        for triplet in packet {
            let Some(value) = triplet else {
                row = None;
                continue;
            };
            let (address, mode, data) = ((value & 0x3f) as usize, value >> 6 & 0x1f, (value >> 11) as u8);
            if address >= 40 {
                match mode {
                    0x01 | 0x04 => row = Some(if address == 40 { 24 } else { address - 40 }),
                    0x07 if address == 63 => row = Some(0),
                    0x1f => return,
                    _ => continue,
                }
                set = first;
                continue;
            }
            let Some(cells) = row.and_then(|r: usize| rows[r].as_mut()) else { continue };
            let cell = &mut cells[address];
            let shown = data >= 0x20;
            match mode {
                0x01 if data & 0x20 != 0 => (cell.c, cell.mark) = (mosaic(data), None),
                0x01 | 0x09 if shown => (cell.c, cell.mark) = (set.g0(data, false), None),
                0x08 => set = Charset::new(data >> 3, data & 7).unwrap_or(set),
                0x0e => {
                    let (bold, italic) = (data & 2 != 0, data & 4 != 0);
                    cells[address..].iter_mut().for_each(|c| (c.look.bold, c.look.italic) = (bold, italic));
                }
                0x0f if shown => (cell.c, cell.mark) = (set.g2(data), None),
                0x10 if data == b'*' => (cell.c, cell.mark) = ('@', None),
                0x10..=0x1f if shown => (cell.c, cell.mark) = compose(set.g0(data, false), (mode & 15) as u8),
                _ => {}
            }
        }
    }
}

/// A row becomes one or more pieces: each box by itself, without space at the edges.
fn split(row: &Row, number: u8, only_boxed: bool, lines: &mut Vec<Line>) {
    let hidden = |c: &Cell| only_boxed && !c.boxed;
    let blank = |c: &Cell| c.concealed || c.covered || c.c == ' ' && c.mark.is_none();
    let mut at = 0;
    while at < 40 {
        if hidden(&row[at]) {
            at += 1;
            continue;
        }
        let end = (at..40).find(|&n| hidden(&row[n])).unwrap_or(40);
        let cells = &row[at..end];
        if let Some(first) = cells.iter().position(|c| !blank(c)) {
            let last = cells.iter().rposition(|c| !blank(c)).unwrap_or(first);
            let mut line = Line { spans: Vec::new(), cell: Some((number, (at + first) as u8)) };
            let mut look = None;
            for cell in cells[first..=last].iter().filter(|c| !c.covered) {
                if look != Some(cell.look) {
                    look = Some(cell.look);
                    line.spans.push(Span { text: String::new(), style: style(cell.look) });
                }
                let text = &mut line.spans.last_mut().unwrap().text;
                text.push(if cell.concealed { ' ' } else { cell.c });
                text.extend(cell.mark.filter(|_| !cell.concealed));
            }
            lines.push(line);
        }
        at = end;
    }
}

fn style(look: Look) -> Style {
    Style {
        color: Some(COLORS[usize::from(look.color)]),
        background: Some(COLORS[usize::from(look.background)]),
        bold: look.bold,
        italic: look.italic,
        underline: look.underline,
        flash: look.flash,
        double_height: look.tall,
        double_width: look.wide,
        ..Style::default()
    }
}
