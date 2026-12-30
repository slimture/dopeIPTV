//! The picture subtitles on DVD. The standard is not open. The layout is the publicly
//! known fields: a picture with four colors packed in runs, and a list of
//! commands for color, position and time. In Matroska the DVD's 16 colors are
//! text in the track's private data.
use super::{Bitmap, Content, Cue, Event, Part, Rgba};
use super::bits::Bits;

pub struct VobSub {
    size: (u32, u32),
    colors: [[u8; 3]; 16],
    /// Only what is marked as forced is shown.
    pub only_forced: bool,
}

/// What the commands have set so far.
#[derive(Default)]
struct Setup {
    colors: [u8; 4],
    alpha: [u8; 4],
    area: Option<[usize; 4]>,
    fields: Option<(usize, usize)>,
    start: Option<i64>,
    stop: Option<i64>,
    forced: bool,
}

impl VobSub {
    pub fn new(private: &[u8]) -> Self {
        // Without a list: grayscale, so that the text can at least be read.
        let mut this = Self { size: (720, 576), colors: std::array::from_fn(|n| [n as u8 * 17; 3]), only_forced: false };
        for line in String::from_utf8_lossy(private).lines() {
            let Some((key, value)) = line.split_once(':') else { continue };
            match key.trim() {
                "size" => {
                    let size = value.trim().split_once('x').and_then(|(w, h)| Some((w.parse().ok()?, h.parse().ok()?)));
                    this.size = size.filter(|&(w, h)| (1..=4096).contains(&w) && (1..=4096).contains(&h)).unwrap_or(this.size);
                }
                "palette" => {
                    for (to, from) in this.colors.iter_mut().zip(value.split(',')) {
                        if let Ok(value) = u32::from_str_radix(from.trim(), 16) {
                            let [_, r, g, b] = value.to_be_bytes();
                            *to = [r, g, b];
                        }
                    }
                }
                _ => {}
            }
        }
        this
    }

    /// `end` is the file's own length. It is used when the picture does not say itself when it ends.
    pub fn decode(&self, data: &[u8], start: i64, end: Option<i64>) -> Option<Event> {
        let setup = commands(data)?;
        let begin = start.saturating_add(setup.start?);
        let end = setup.stop.map(|s| start.saturating_add(s)).or(end).filter(|&e| e > begin);
        if self.only_forced && !setup.forced {
            return Some(Event::Clear(begin));
        }
        let [x1, x2, y1, y2] = setup.area?;
        let (first, second) = setup.fields?;
        let (width, height) = ((x2 + 1).checked_sub(x1)?, (y2 + 1).checked_sub(y1)?);
        if width == 0 || height == 0 {
            return None;
        }
        let mut pixels = vec![0; width * height];
        for (n, at) in [first, second].into_iter().enumerate() {
            field(data.get(at..)?, width, pixels.chunks_exact_mut(width).skip(n).step_by(2));
        }
        let palette: Vec<Rgba> = (0..4)
            .map(|n| {
                let [r, g, b] = self.colors[usize::from(setup.colors[n])];
                [r, g, b, setup.alpha[n] * 17]
            })
            .collect();
        if pixels.iter().all(|&p| palette[usize::from(p)][3] == 0) {
            return Some(Event::Clear(begin));
        }
        let part = Part { x: x1 as i32, y: y1 as i32, width: width as u32, height: height as u32, pixels, palette };
        let content = Content::Bitmap(Bitmap { canvas: self.size, parts: vec![part], forced: setup.forced });
        Some(Event::Page(Cue { start: begin, end, content }))
    }
}

fn commands(data: &[u8]) -> Option<Setup> {
    let word = |at: usize| Some(usize::from(u16::from_be_bytes([*data.get(at)?, *data.get(at + 1)?])));
    let mut setup = Setup::default();
    let mut block = word(2)?;
    loop {
        // The time is counted in units of 1024 of 90 kHz.
        let time = word(block)? as i64 * 1024;
        let next = word(block + 2)?;
        let mut at = block + 4;
        loop {
            let nibbles = |from: usize| {
                let (a, b) = (*data.get(from)?, *data.get(from + 1)?);
                Some([b & 15, b >> 4, a & 15, a >> 4])
            };
            let command = *data.get(at)?;
            at += 1;
            match command {
                0 => {
                    setup.forced = true;
                    setup.start = setup.start.or(Some(time));
                }
                1 => setup.start = setup.start.or(Some(time)),
                2 => setup.stop = setup.stop.or(Some(time)),
                3 => {
                    setup.colors = nibbles(at)?;
                    at += 2;
                }
                4 => {
                    // Later changes are a fade: the first visible opacity applies.
                    let alpha = nibbles(at)?;
                    if setup.alpha == [0; 4] {
                        setup.alpha = alpha;
                    }
                    at += 2;
                }
                5 => {
                    let d = data.get(at..at + 6)?;
                    let pair = |a: u8, b: u8, c: u8| {
                        let (a, b, c) = (usize::from(a), usize::from(b), usize::from(c));
                        (a << 4 | b >> 4, (b & 15) << 8 | c)
                    };
                    let ((x1, x2), (y1, y2)) = (pair(d[0], d[1], d[2]), pair(d[3], d[4], d[5]));
                    setup.area = Some([x1, x2, y1, y2]);
                    at += 6;
                }
                6 => {
                    setup.fields = Some((word(at)?, word(at + 2)?));
                    at += 4;
                }
                7 => at += word(at)?.max(2),
                0xff => break,
                _ => break,
            }
        }
        // The last one points to itself.
        if next <= block {
            return Some(setup);
        }
        block = next;
    }
}

/// Every other row of the picture. The length is 2, 4, 6 or 8 bits, depending on how many
/// zeros the code begins with. Zero means the rest of the row.
pub(super) fn field<'a>(data: &[u8], width: usize, lines: impl Iterator<Item = &'a mut [u8]>) {
    let mut bits = Bits::new(data);
    for line in lines {
        let mut x = 0;
        while x < width {
            let mut code = bits.take(4);
            for limit in [4, 0x10, 0x40] {
                if code < limit {
                    code = code << 4 | bits.take(4);
                } else {
                    break;
                }
            }
            if bits.overrun() {
                return;
            }
            let count = match code as usize >> 2 {
                0 => width - x,
                n => n.min(width - x),
            };
            line[x..x + count].fill((code & 3) as u8);
            x += count;
        }
        bits.align();
    }
}
