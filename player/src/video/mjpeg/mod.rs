//! Motion JPEG: every picture is an ordinary JPEG (ITU-T T.81), as in old cameras and capture
//! cards. Eight-bit sequential (baseline and extended), in all chroma subsamplings, and two
//! fields in the same packet.
mod idct;
mod tables;

use super::mpeg2::bits::Bits;
use super::mpeg2::tables::zigzag;
use super::vpx::Pace;
use super::{budget, Colour, Kind, Matrix, Picture, Plain, Plane, Sampling, VideoFormat};
use crate::demux::{ColourInfo, Packet};
use std::collections::VecDeque;
use std::sync::Arc;
use idct::idct;
use tables::Huffman;

struct Part {
    id: u8,
    /// How many blocks in each direction are in a group.
    across: usize,
    down: usize,
    quant: usize,
    plane: Plane,
}

struct Frame {
    width: usize,
    height: usize,
    parts: Vec<Part>,
    /// The largest subsampling, in each direction.
    most: (usize, usize),
    /// All parts of the picture arrived whole.
    whole: bool,
    /// Red, green and blue instead of luma and chroma.
    rgb: bool,
}

pub struct Decoder {
    described: Option<ColourInfo>,
    quants: [[i32; 64]; 4],
    /// DC and the rest, four of each.
    huffman: [[Huffman; 4]; 2],
    zigzag: [u8; 64],
    restart: usize,
    /// Which field comes first, when the picture is split: one is the top one.
    split: u8,
    adobe: Option<u8>,
    last: Option<Arc<[Plane; 3]>>,
    pace: Pace,
    out: VecDeque<Arc<Picture>>,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

impl Decoder {
    pub fn new() -> Self {
        let four = |rest| std::array::from_fn(|n| Huffman::usual(n % 2 == 1, rest));
        Self {
            described: None, quants: [[16; 64]; 4], huffman: [four(false), four(true)], zigzag: zigzag(), restart: 0, split: 0, adobe: None, last: None,
            pace: Pace::default(), out: VecDeque::new(),
        }
    }

    /// A picture, and where it ends.
    fn image(&mut self, data: &[u8]) -> (Option<Frame>, usize) {
        let mut frame: Option<Frame> = None;
        let mut at = 0;
        self.restart = 0;
        while let Some(found) = data[at..].windows(2).position(|w| w[0] == 0xff && !matches!(w[1], 0 | 0xff | 0xd0..=0xd7)) {
            let marker = data[at + found + 1];
            at += found + 2;
            match marker {
                0xd8 | 1 => continue,
                0xd9 => break,
                _ => {}
            }
            let size = data.get(at..at + 2).map_or(0, |s| usize::from(s[0]) << 8 | usize::from(s[1]));
            let body = data.get(at + 2..(at + size.max(2)).min(data.len())).unwrap_or(&[]);
            if size < 2 {
                continue;
            }
            match marker {
                0xc0 | 0xc1 if frame.is_none() => frame = self.start(body),
                // Progressive and lossless pictures have not been seen in film.
                0xc2 | 0xc3 | 0xc5..=0xc7 | 0xc9..=0xcb | 0xcd..=0xcf => return (None, data.len()),
                0xc4 => self.codes(body),
                0xdb => self.quantisers(body),
                0xdd => self.restart = body.first_chunk().map_or(0, |b| u16::from_be_bytes(*b).into()),
                // FFmpeg puts the first field at the bottom, whichever order the marker says.
                0xe0 if body.starts_with(b"AVI1") => self.split = if body.get(4).is_some_and(|&b| b != 0) { 2 } else { 0 },
                0xe1 if body.get(4..8) == Some(b"mjpg") => self.split = 1,
                0xee if body.starts_with(b"Adobe") => self.adobe = body.get(11).copied(),
                0xda => {
                    let from = (at + size).min(data.len());
                    let end = scan_end(&data[from..]) + from;
                    if let Some(f) = &mut frame {
                        f.whole &= self.scan(body, &data[from..end], f).is_some();
                    }
                    at = end;
                    continue;
                }
                _ => {}
            }
            at = (at + size).min(data.len());
        }
        (frame, at)
    }

    fn quantisers(&mut self, mut data: &[u8]) {
        while let Some((&head, rest)) = data.split_first() {
            let wide = head >> 4 != 0;
            let size = if wide { 128 } else { 64 };
            let Some(values) = rest.get(..size) else { return };
            let table = &mut self.quants[usize::from(head & 3)];
            for (n, &to) in self.zigzag.iter().enumerate() {
                table[usize::from(to)] = if wide { i32::from(values[2 * n]) << 8 | i32::from(values[2 * n + 1]) } else { values[n].into() };
            }
            data = &rest[size..];
        }
    }

    fn codes(&mut self, mut data: &[u8]) {
        while let Some((&head, rest)) = data.split_first() {
            let Some((table, rest)) = Huffman::parse(rest) else { return };
            self.huffman[usize::from(head >> 4 & 1)][usize::from(head & 3)] = table;
            data = rest;
        }
    }

    fn start(&self, data: &[u8]) -> Option<Frame> {
        let size = |at: usize| Some(usize::from(*data.get(at)?) << 8 | usize::from(*data.get(at + 1)?));
        let (height, width, count) = (size(1)?, size(3)?, usize::from(*data.get(5)?));
        if data[0] != 8 || width == 0 || height == 0 || !matches!(count, 1 | 3) {
            return None;
        }
        let told: Vec<&[u8]> = data.get(6..)?.chunks_exact(3).take(count).collect();
        let split = |b: u8| (usize::from(b >> 4), usize::from(b & 15));
        let fits = |t: &&[u8]| (1..=4).contains(&split(t[1]).0) && (1..=4).contains(&split(t[1]).1);
        if told.len() < count || !told.iter().all(fits) {
            return None;
        }
        // A lone component is always one block at a time.
        let shape = |t: &[u8]| if count == 1 { (1, 1) } else { split(t[1]) };
        let most = told.iter().fold((1, 1), |m, t| (m.0.max(shape(t).0), m.1.max(shape(t).1)));
        let groups = (width.div_ceil(8 * most.0), height.div_ceil(8 * most.1));
        if !budget::is_size(groups.0 * most.0 * 8, groups.1 * most.1 * 8) {
            return None;
        }
        let parts: Vec<Part> = told.iter().enumerate().map(|(n, t)| {
            let (across, down) = shape(t);
            let stride = groups.0 * across * 8;
            let length = stride * groups.1 * down * 8;
            // Starts as the previous picture, so that what is missing shows what was there.
            let old = self.last.as_ref().map(|l| &l[n]).filter(|p| p.stride == stride && p.data.len() == length && self.split == 0);
            let plane = old.cloned().unwrap_or_else(|| Plane { data: vec![128; length], stride });
            Part { id: t[0], across, down, quant: usize::from(t[2] & 3), plane }
        }).collect();
        let ids = parts.iter().map(|p| p.id);
        let rgb = count == 3 && self.adobe.map_or(ids.eq(*b"RGB"), |a| a == 0);
        Some(Frame { width, height, parts, most, whole: true, rgb })
    }

    /// None when nothing of the picture could be read.
    fn scan(&self, head: &[u8], data: &[u8], frame: &mut Frame) -> Option<()> {
        let count = usize::from(*head.first()?);
        let mut chosen = Vec::new();
        for told in head.get(1..1 + 2 * count)?.chunks_exact(2) {
            let at = frame.parts.iter().position(|p| p.id == told[0])?;
            if chosen.iter().any(|c: &(usize, _, _)| c.0 == at) {
                return None;
            }
            chosen.push((at, &self.huffman[0][usize::from(told[1] >> 4 & 3)], &self.huffman[1][usize::from(told[1] & 3)]));
        }
        let alone = match &chosen[..] {
            [] => return None,
            &[(only, ..)] => Some(only),
            _ => None,
        };
        let groups = match alone {
            // Only the blocks that are visible.
            Some(n) => {
                let p = &frame.parts[n];
                let blocks = |size: usize, own: usize, most: usize| (size * own).div_ceil(most).div_ceil(8);
                (blocks(frame.width, p.across, frame.most.0), blocks(frame.height, p.down, frame.most.1))
            }
            None => (frame.width.div_ceil(8 * frame.most.0), frame.height.div_ceil(8 * frame.most.1)),
        };
        let total = groups.0 * groups.1;
        let step = if self.restart == 0 { total } else { self.restart };
        let mut whole = true;
        let mut from = 0;
        let (mut clean, mut rest) = (Vec::new(), data);
        while from < total {
            let next;
            (rest, next) = unstuff(rest, &mut clean);
            let mut bits = Bits::new(&clean);
            let mut dc = [0i32; 3];
            'part: for group in from..(from + step).min(total) {
                let place = (group % groups.0, group / groups.0);
                for &(n, first, others) in &chosen {
                    let part = &mut frame.parts[n];
                    let (across, down) = if alone.is_some() { (1, 1) } else { (part.across, part.down) };
                    for b in 0..across * down {
                        let at = (place.0 * across + b % across, place.1 * down + b / across);
                        if self.block(&mut bits, first, others, &mut dc[n], part, at).is_none() || bits.overrun() {
                            whole = false;
                            break 'part;
                        }
                    }
                }
            }
            // The marker says which part comes now, in rounds of eight. If a part is missing it is
            // skipped.
            let done = from / step;
            from += step;
            match next {
                Some(mark) => {
                    let lost = usize::from(mark).wrapping_sub(done) % 8;
                    if lost > 0 && lost < 4 {
                        (whole, from) = (false, from + lost * step);
                    }
                }
                None => {
                    whole &= from >= total;
                    break;
                }
            }
        }
        whole.then_some(())
    }

    #[inline]
    fn block(&self, bits: &mut Bits, first: &Huffman, others: &Huffman, dc: &mut i32, part: &mut Part, at: (usize, usize)) -> Option<()> {
        let quant = &self.quants[part.quant];
        let size = first.read(bits)?;
        if size > 11 {
            return None;
        }
        *dc += value(bits, size.into());
        let mut out = [0i32; 64];
        out[0] = (*dc * quant[0]).clamp(-1 << 15, 1 << 15);
        let (mut n, mut only) = (1, true);
        while n < 64 {
            let code = others.read(bits)?;
            let (run, size) = (usize::from(code >> 4), u32::from(code & 15));
            if size == 0 {
                if run < 15 {
                    break;
                }
                n += 16;
                continue;
            }
            n += run;
            let to = usize::from(*self.zigzag.get(n)?);
            out[to] = (value(bits, size) * quant[to]).clamp(-1 << 15, 1 << 15);
            only = false;
            n += 1;
        }
        let from = at.1 * 8 * part.plane.stride + at.0 * 8;
        let rows = part.plane.data[from..].chunks_mut(part.plane.stride).take(8);
        if only {
            let flat = (((out[0] + 4) >> 3) + 128).clamp(0, 255) as u8;
            rows.for_each(|row| row[..8].fill(flat));
        } else {
            rows.zip(idct(&out)).for_each(|(row, values)| row[..8].copy_from_slice(&values));
        }
        Some(())
    }

    fn picture(&mut self, frame: Frame, second: Option<Frame>, pts: Option<u64>) {
        let Frame { width, height, most, mut whole, rgb, parts } = frame;
        let sampling = match &parts[..] {
            [_] => Sampling::Mono,
            [y, u, v] if (y.across, y.down) == most && (u.across, u.down) == (v.across, v.down) => match (most.0 / u.across, most.1 / u.down) {
                (2, 2) => Sampling::C420,
                (2, 1) => Sampling::C422,
                _ => Sampling::C444,
            },
            _ => Sampling::C444,
        };
        let tall = if second.is_some() { 2 * height } else { height };
        let mut format = VideoFormat { width, height: tall, sampling, rate: self.pace.of(pts), progressive: second.is_none(), ..VideoFormat::default() };
        // JPEG uses the full range, unless the file says otherwise.
        let told = self.described.map(|d| Colour::new(d, 0)).unwrap_or(Colour { full_range: true, ..Colour::default() });
        let matrix = if told.matrix == Matrix::Unspecified { Matrix::Bt601 } else { told.matrix };
        format.colour = Colour { matrix: if rgb { Matrix::Rgb } else { matrix }, place: 1, ..told };
        let mut planes = fit(parts, most, sampling);
        if let Some(other) = second {
            whole &= other.whole;
            let other = fit(other.parts, most, sampling);
            // Two is: the bottom one first.
            let (a, b) = if self.split == 2 { (&other, &planes) } else { (&planes, &other) };
            planes = std::array::from_fn(|n| {
                let stride = a[n].stride.max(1);
                let rows = a[n].data.chunks_exact(stride).zip(b[n].data.chunks_exact(stride));
                Plane { data: rows.flat_map(|(a, b)| [a, b]).flatten().copied().collect(), stride: a[n].stride }
            });
        }
        if rgb {
            planes.rotate_left(1);
        }
        let planes = Arc::new(planes);
        self.last = Some(planes.clone());
        self.out.push_back(Arc::new(Picture {
            format, kind: Kind::I, pixels: super::Pixels::Memory { owner: planes, at: (0, 0) }, pts, progressive: format.progressive,
            top_first: self.split != 2, repeat_first: false, damaged: !whole,
            dolby: None,
        }));
    }
}

impl Plain for Decoder {
    fn describe(&mut self, colour: Option<ColourInfo>) {
        self.described = colour.filter(|c| c.full_range.is_some());
    }

    fn push(&mut self, packet: &Packet) {
        let (first, end) = self.image(&packet.data);
        let Some(first) = first else { return };
        // If the picture is split the other field comes right after.
        let second = if self.split != 0 { self.image(&packet.data[end..]).0 } else { None };
        let same = |s: &Frame| {
            let shape = |f: &Frame| f.parts.iter().map(|p| (p.plane.stride, p.plane.data.len())).collect::<Vec<_>>();
            s.height == first.height && s.most == first.most && shape(s) == shape(&first)
        };
        let second = second.filter(same);
        self.picture(first, second, packet.pts);
    }

    fn finish(&mut self) {}

    fn next_picture(&mut self) -> Option<Arc<Picture>> {
        self.out.pop_front()
    }
}

/// The value after a length (F.2.2.1).
#[inline]
fn value(bits: &mut Bits, size: u32) -> i32 {
    if size == 0 {
        return 0;
    }
    let value = bits.take(size) as i32;
    if value >> (size - 1) != 0 { value } else { value + 1 - (1 << size) }
}

/// Where the picture's data ends: at the next marker that does not just divide it.
fn scan_end(data: &[u8]) -> usize {
    data.windows(2).position(|w| w[0] == 0xff && !matches!(w[1], 0 | 0xff | 0xd0..=0xd7)).unwrap_or(data.len())
}

/// The bytes up to the next restart, without the zeros that protect 0xff. Gives what is left,
/// and the number in the marker that ended it.
fn unstuff<'a>(data: &'a [u8], out: &mut Vec<u8>) -> (&'a [u8], Option<u8>) {
    out.clear();
    let mut from = 0;
    while let Some(at) = data[from..].iter().position(|&b| b == 0xff).map(|n| n + from) {
        out.extend_from_slice(&data[from..at]);
        match data.get(at + 1) {
            Some(0) => {
                out.push(0xff);
                from = at + 2;
            }
            Some(&mark @ 0xd0..=0xd7) => return (&data[at + 2..], Some(mark - 0xd0)),
            Some(_) => from = at + 1,
            None => return (&[], None),
        }
    }
    out.extend_from_slice(&data[from..]);
    (&[], None)
}

/// The components in a form that can be shown. Unusual subsamplings become full chroma.
fn fit(parts: Vec<Part>, most: (usize, usize), sampling: Sampling) -> [Plane; 3] {
    let shift = sampling.shift();
    let mut out = parts.into_iter().enumerate().map(|(n, p)| {
        let shrunk = if n == 0 { (1, 1) } else { (1 << shift.0, 1 << shift.1) };
        let want = (most.0 / shrunk.0, most.1 / shrunk.1);
        if (p.across, p.down) == want {
            return p.plane;
        }
        let (width, height) = (p.plane.stride * want.0 / p.across, p.plane.data.len() / p.plane.stride * want.1 / p.down);
        let mut data = Vec::with_capacity(width * height);
        for y in 0..height {
            let row = &p.plane.data[y * p.down / want.1 * p.plane.stride..][..p.plane.stride];
            data.extend((0..width).map(|x| row[x * p.across / want.0]));
        }
        Plane { data, stride: width }
    });
    std::array::from_fn(|_| out.next().unwrap_or(Plane { data: Vec::new(), stride: 0 }))
}
