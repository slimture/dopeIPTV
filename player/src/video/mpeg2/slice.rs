//! En rad makroblock: koefficienter, rörelse och färdiga bildpunkter.
use super::bits::Bits;
use super::frame::Canvas;
use super::idct::{Block, lay};
use super::tables::{Coefficient, MbType, NON_LINEAR, Tables};
use super::{Kind, PictureHeader, Plane, Structure};
use crate::video::lanes::{Bytes, Lanes, Path, Work};

pub struct SliceContext<'a> {
    pub tables: &'a Tables,
    pub matrices: &'a [[u8; 64]; 2],
    pub header: &'a PictureHeader,
    pub top_first: bool,
    pub second_field: bool,
    /// Framåt och bakåt.
    pub references: [Option<&'a [Plane; 3]>; 2],
    pub mb_width: usize,
    /// Rader av makroblock i bilden eller halvbilden.
    pub rows: usize,
    pub path: Path,
}

type Vector = [i32; 2];

#[derive(Clone, Copy, PartialEq, Eq)]
enum Motion {
    Frame,
    Field,
    /// Övre och undre halvan för sig, bara i halvbilder.
    Split,
    DualPrime,
}

struct State {
    quant: i32,
    dc: [i32; 3],
    /// Förra vektorerna: [första, andra][framåt, bakåt].
    predicted: [[Vector; 2]; 2],
}

/// Ett makroblocks rörelse.
struct Moves {
    motion: Motion,
    used: [bool; 2],
    vectors: [[Vector; 2]; 2],
    /// Vilken halvbild som pekas ut: undre är sant.
    bottom: [[bool; 2]; 2],
    dual: Vector,
}

/// Förutsagda bildpunkter för ett makroblock. Används om och om igen.
struct Prediction {
    luma: [u8; 256],
    chroma: [[u8; 64]; 2],
}

/// Var en förutsägelse hämtas och läggs. Lodrätt i den valda bildens rader.
struct Area {
    /// None för hela bilden, annars undre halvbilden om sant.
    field: Option<bool>,
    /// Första raden, i makroblockets bildpunkter.
    top: usize,
    height: usize,
    /// Rad och steg i `Prediction`.
    into: (usize, usize),
}

impl SliceContext<'_> {
    fn quant(&self, code: u32) -> i32 {
        if self.header.non_linear { NON_LINEAR[code as usize] } else { code as i32 * 2 }
    }

    fn reset_dc(&self) -> [i32; 3] {
        [1 << (7 + self.header.dc_precision); 3]
    }

    /// Antalet makroblock, eller None om något inte gick att läsa.
    pub fn decode(&self, bits: &mut Bits, mut row: usize, canvas: &mut Canvas) -> Option<usize> {
        let field_picture = self.header.structure != Structure::Frame;
        let mut state =
            State { quant: self.quant(bits.take(5)), dc: self.reset_dc(), predicted: [[[0; 2]; 2]; 2] };
        while bits.flag() {
            bits.skip(8);
        }
        // I MPEG-1 kan en del fortsätta på nästa rad.
        let rows = if self.header.first { self.rows } else { row + 1 };
        let Canvas { planes, arrived, .. } = canvas;
        // Den undre halvbildens makroblock räknas efter den övres.
        let arrived = &mut arrived[if self.header.structure == Structure::Bottom { self.rows * self.mb_width } else { 0 }..];
        let mut out = Prediction { luma: [0; 256], chroma: [[0; 64]; 2] };
        let mut values = Block::new();
        let mut x = 0;
        let mut started = false;
        let mut count = 0;
        let mut last = MbType::default();
        loop {
            let mut increment = 0;
            loop {
                // Utfyllnad, bara i MPEG-1.
                while self.header.first && bits.peek(11) == 15 {
                    bits.skip(11);
                }
                match self.tables.increment.read(bits)? {
                    0 => increment += 33,
                    n => break increment += usize::from(n),
                }
                if increment > self.mb_width * rows {
                    return None;
                }
            }
            if !std::mem::replace(&mut started, true) {
                x = increment - 1;
            } else {
                // Överhoppade makroblock är bara rörelse.
                for _ in 1..increment {
                    if x == self.mb_width && row + 1 < rows {
                        (x, row) = (0, row + 1);
                    }
                    if x >= self.mb_width || self.header.kind == Kind::I || last.intra && self.header.kind == Kind::B {
                        return None;
                    }
                    state.dc = self.reset_dc();
                    let used = if self.header.kind == Kind::P {
                        state.predicted = [[[0; 2]; 2]; 2];
                        [true, false]
                    } else {
                        [last.forward, last.backward]
                    };
                    self.predict(planes, x, row, &self.plain(used, &state), &mut out)?;
                    self.store(planes, x, row, &out);
                    arrived[row * self.mb_width + x] = true;
                    (x, count) = (x + 1, count + 1);
                }
            }
            if x == self.mb_width && row + 1 < rows {
                (x, row) = (0, row + 1);
            }
            if x >= self.mb_width {
                return None;
            }

            let kind = self.tables.types[self.header.kind as usize].read(bits)?;
            let moving = kind.forward || kind.backward;
            let mut motion = if field_picture { Motion::Field } else { Motion::Frame };
            if moving && (field_picture || !self.header.frame_only) {
                motion = match (bits.take(2), field_picture) {
                    (1, _) => Motion::Field,
                    (2, false) => Motion::Frame,
                    (2, true) => Motion::Split,
                    (3, _) => Motion::DualPrime,
                    _ => return None,
                };
            }
            let field_dct =
                !field_picture && !self.header.frame_only && (kind.intra || kind.pattern) && bits.flag();
            if kind.quant {
                state.quant = self.quant(bits.take(5));
            }
            let hidden = kind.intra && self.header.concealment;
            let mut moves = self.plain([kind.forward, kind.backward], &state);
            moves.motion = motion;
            for direction in 0..2 {
                if [kind.forward || hidden, kind.backward][direction] {
                    self.vectors(bits, &mut state, &mut moves, direction)?;
                }
            }
            if hidden {
                bits.skip(1);
            }
            let pattern = match (kind.intra, kind.pattern) {
                (true, _) => 63,
                (_, true) => self.tables.pattern.read(bits)?,
                _ => 0,
            };

            if kind.intra {
                if !hidden {
                    state.predicted = [[[0; 2]; 2]; 2];
                }
            } else {
                state.dc = self.reset_dc();
                if !moving {
                    // En P-bild utan vektor: samma plats i förra bilden.
                    state.predicted = [[[0; 2]; 2]; 2];
                    moves = self.plain([true, false], &state);
                }
                self.predict(planes, x, row, &moves, &mut out)?;
                self.store(planes, x, row, &out);
            }
            for block in 0..6 {
                if pattern & 32 >> block != 0 {
                    self.block(bits, &mut state, block, kind.intra, &mut values)?;
                    self.add(planes, x, row, block, field_dct, kind.intra, &values);
                }
            }
            if bits.overrun() {
                return None;
            }
            arrived[row * self.mb_width + x] = true;
            last = kind;
            (x, count) = (x + 1, count + 1);
            // 23 nollor är början på nästa startkod, eller slutet.
            if bits.peek(23) == 0 {
                return Some(count);
            }
        }
    }

    /// Rörelsen när inget sägs: förra vektorn, och den egna halvbilden.
    fn plain(&self, used: [bool; 2], state: &State) -> Moves {
        let field = self.header.structure != Structure::Frame;
        Moves {
            motion: if field { Motion::Field } else { Motion::Frame },
            used,
            vectors: state.predicted.map(|both| [0, 1].map(|way| both[way].map(|c| c << u32::from(self.header.whole[way])))),
            bottom: [[self.header.structure == Structure::Bottom; 2]; 2],
            dual: [0; 2],
        }
    }

    fn vectors(&self, bits: &mut Bits, state: &mut State, moves: &mut Moves, direction: usize) -> Option<()> {
        let frame_picture = self.header.structure == Structure::Frame;
        let two = moves.motion == Motion::Split || moves.motion == Motion::Field && frame_picture;
        let selects = moves.motion == Motion::Field || moves.motion == Motion::Split;
        // Halvbildsvektorer i en hel bild räknas i halva rader.
        let halved = frame_picture && moves.motion != Motion::Frame;
        for r in 0..if two { 2 } else { 1 } {
            if selects {
                moves.bottom[r][direction] = bits.flag();
            }
            for t in 0..2 {
                let code = self.header.f_code[direction][t];
                if !(1..=9).contains(&code) {
                    return None;
                }
                let size = code - 1;
                let magnitude = i32::from(self.tables.motion.read(bits)?);
                let mut delta = 0;
                if magnitude != 0 {
                    let negative = bits.flag();
                    delta = ((magnitude - 1) << size) + bits.take(size) as i32 + 1;
                    if negative {
                        delta = -delta;
                    }
                }
                if moves.motion == Motion::DualPrime {
                    moves.dual[t] = if bits.flag() { 1 - 2 * bits.take(1) as i32 } else { 0 };
                }
                let shift = u32::from(halved && t == 1);
                let half_range = 16 << size;
                let mut value = (state.predicted[r][direction][t] >> shift) + delta;
                if value < -half_range {
                    value += 2 * half_range;
                } else if value >= half_range {
                    value -= 2 * half_range;
                }
                state.predicted[r][direction][t] = value << shift;
                moves.vectors[r][direction][t] = value << u32::from(self.header.whole[direction]);
            }
        }
        if !two {
            state.predicted[1][direction] = state.predicted[0][direction];
        }
        Some(())
    }

    fn predict(&self, planes: &[Plane; 3], x: usize, row: usize, moves: &Moves, out: &mut Prediction) -> Option<()> {
        let own = self.header.structure;
        let mut average = false;
        for direction in 0..2 {
            if !moves.used[direction] {
                continue;
            }
            let reference = self.references[direction]?;
            // Andra halvbilden i en P-bild bygger på den första.
            let source = |bottom: bool| {
                let first = self.second_field
                    && self.header.kind != Kind::B
                    && bottom != (own == Structure::Bottom);
                if first { planes } else { reference }
            };
            let vector = |r: usize| moves.vectors[r][direction];
            let selected = |r: usize| moves.bottom[r][direction];
            match (moves.motion, own) {
                (Motion::Frame, _) => {
                    let block = Area { field: None, top: row * 16, height: 16, into: (0, 1) };
                    fetch(self.path, reference, x, &block, vector(0), average, out);
                }
                (Motion::Field, Structure::Frame) => {
                    for r in 0..2 {
                        let block = Area { field: Some(selected(r)), top: row * 8, height: 8, into: (r, 2) };
                        fetch(self.path, reference, x, &block, vector(r), average, out);
                    }
                }
                (Motion::Field, _) => {
                    let block = Area { field: Some(selected(0)), top: row * 16, height: 16, into: (0, 1) };
                    fetch(self.path, source(selected(0)), x, &block, vector(0), average, out);
                }
                (Motion::Split, _) => {
                    for r in 0..2 {
                        let block = Area {
                            field: Some(selected(r)), top: row * 16 + r * 8, height: 8, into: (r * 8, 1),
                        };
                        fetch(self.path, source(selected(r)), x, &block, vector(r), average, out);
                    }
                }
                (Motion::DualPrime, Structure::Frame) => {
                    for r in 0..2 {
                        let into = (r, 2);
                        let same = Area { field: Some(r == 1), top: row * 8, height: 8, into };
                        fetch(self.path, reference, x, &same, vector(0), false, out);
                        let distance = if (r == 0) == self.top_first { 1 } else { 3 };
                        let other = Area { field: Some(r == 0), top: row * 8, height: 8, into };
                        let v = dual(vector(0), distance, moves.dual, r == 1);
                        fetch(self.path, reference, x, &other, v, true, out);
                    }
                }
                (Motion::DualPrime, _) => {
                    let bottom = own == Structure::Bottom;
                    let same = Area { field: Some(bottom), top: row * 16, height: 16, into: (0, 1) };
                    fetch(self.path, source(bottom), x, &same, vector(0), false, out);
                    let other = Area { field: Some(!bottom), ..same };
                    let v = dual(vector(0), 1, moves.dual, bottom);
                    fetch(self.path, source(!bottom), x, &other, v, true, out);
                }
            }
            average = true;
        }
        average.then_some(())
    }

    /// Första raden och steget mellan rader för den bild som avkodas.
    fn lines(&self, plane: &Plane) -> (usize, usize) {
        match self.header.structure {
            Structure::Frame => (0, plane.stride),
            Structure::Top => (0, plane.stride * 2),
            Structure::Bottom => (plane.stride, plane.stride * 2),
        }
    }

    fn store(&self, planes: &mut [Plane; 3], x: usize, row: usize, prediction: &Prediction) {
        let sources = [&prediction.luma[..], &prediction.chroma[0], &prediction.chroma[1]];
        for ((plane, source), size) in planes.iter_mut().zip(sources).zip([16, 8, 8]) {
            let (start, step) = self.lines(plane);
            let to = &mut plane.data[start + row * size * step + x * size..];
            if size == 16 { copy::<16>(source, to, step) } else { copy::<8>(source, to, step) }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn add(
        &self, planes: &mut [Plane; 3], x: usize, row: usize, block: usize, field_dct: bool, intra: bool,
        values: &Block,
    ) {
        let plane = &mut planes[block.saturating_sub(3)];
        let (start, step) = self.lines(plane);
        let (at, step) = if block < 4 {
            let top = start + row * 16 * step + x * 16 + (block & 1) * 8;
            if field_dct {
                (top + (block >> 1) * step, step * 2)
            } else {
                (top + (block >> 1) * 8 * step, step)
            }
        } else {
            (start + row * 8 * step + x * 8, step)
        };
        lay(self.path, values, &mut plane.data, at, step, !intra);
    }

    fn block(&self, bits: &mut Bits, state: &mut State, block: usize, intra: bool, out: &mut Block) -> Option<()> {
        let scan = &self.tables.scans[usize::from(self.header.alternate_scan)];
        let matrix = &self.matrices[usize::from(!intra)];
        let table = &self.tables.coefficients[usize::from(intra && self.header.intra_vlc)];
        let (first, quant) = (self.header.first, state.quant);
        // Udda värden i MPEG-1, för att alla avkodare ska avrunda lika.
        let odd = |v: i32| if first && v & 1 == 0 { v - v.signum() } else { v };
        out.clear();
        // Summan av alla värden, och det sista i blocket.
        let (mut sum, mut end) = (0, 0);
        let mut at = 0;
        if intra {
            let component = block.saturating_sub(3);
            let size = u32::from(self.tables.dc_size[usize::from(component > 0)].read(bits)?);
            if size > 0 {
                let value = bits.take(size) as i32;
                state.dc[component] += if value >> (size - 1) != 0 { value } else { value + 1 - (1 << size) };
            }
            sum = (state.dc[component] * (8 >> self.header.dc_precision)).clamp(-2048, 2047);
            out.push(0, sum);
            at = 1;
        } else if bits.peek(1) == 1 {
            // Först i ett block finns inget slut, så ettan är ett kort värde.
            let level = if bits.take(2) & 1 != 0 { -1 } else { 1 };
            sum = odd(dequantize(level, matrix[0], quant, false));
            out.push(0, sum);
            at = 1;
        }
        loop {
            // Allt som ett värde behöver finns i de här bitarna.
            let next = bits.peek(32);
            let (length, code) = table.look((next >> 16) as u16);
            if length == 0 {
                return None;
            }
            let (run, level) = match code {
                Coefficient::Value(run, level) => {
                    bits.skip(length + 1);
                    // Tecknet: noll eller minus ett.
                    let sign = ((next << length) as i32) >> 31;
                    (run.into(), (i32::from(level) ^ sign) - sign)
                }
                Coefficient::End => {
                    bits.skip(length);
                    break;
                }
                Coefficient::Escape => {
                    bits.skip(length + 6);
                    let run = (next << length >> 26) as usize;
                    (run, if first { short_level(bits) } else { (bits.take(12) as i32) << 20 >> 20 })
                }
            };
            at += run;
            let place = usize::from(*scan.get(at)?);
            let value = odd(dequantize(level, matrix[place], quant, intra));
            at += 1;
            if place == 63 {
                end = value;
            } else {
                sum += value;
                out.push(place, value);
            }
        }
        // I MPEG-2 ska summan i stället vara udda.
        if !first && (sum + end) & 1 == 0 {
            end ^= 1;
        }
        if end != 0 {
            out.push(63, end);
        }
        Some(())
    }
}

/// MPEG-1: åtta bitar, och åtta till när det inte räcker.
fn short_level(bits: &mut Bits) -> i32 {
    match bits.take(8) as i32 {
        0 => bits.take(8) as i32,
        0x80 => bits.take(8) as i32 - 256,
        level => level << 24 >> 24,
    }
}

fn dequantize(level: i32, weight: u8, quant: i32, intra: bool) -> i32 {
    let twice = 2 * level + if intra { 0 } else { level.signum() };
    (twice * i32::from(weight) * quant / 32).clamp(-2048, 2047)
}

/// Vektorn till den andra halvbilden, räknad ur den till den egna.
fn dual(v: Vector, distance: i32, delta: Vector, bottom: bool) -> Vector {
    let scale = |c: i32| (c * distance + i32::from(c > 0)) >> 1;
    [scale(v[0]) + delta[0], scale(v[1]) + delta[1] + if bottom { 1 } else { -1 }]
}

fn fetch(path: Path, planes: &[Plane; 3], x: usize, b: &Area, v: Vector, average: bool, out: &mut Prediction) {
    let (row, step) = b.into;
    interpolate(path, &planes[0], b.field, (x * 16, b.top), v, (16, b.height), average, &mut out.luma[row * 16..], step * 16);
    // Färgen har halva upplösningen, och vektorn avrundas mot noll.
    let v = [v[0] / 2, v[1] / 2];
    let row = if step == 2 { row } else { row / 2 };
    for (plane, chroma) in planes[1..].iter().zip(&mut out.chroma) {
        interpolate(path, plane, b.field, (x * 8, b.top / 2), v, (8, b.height / 2), average, &mut chroma[row * 8..], step * 8);
    }
}

#[allow(clippy::too_many_arguments)]
#[inline]
fn interpolate(
    path: Path, plane: &Plane, field: Option<bool>, at: (usize, usize), v: Vector, size: (usize, usize), average: bool,
    out: &mut [u8], out_step: usize,
) {
    let rows = (plane.data.len() as u32 / plane.stride as u32) as usize;
    let (start, step, height) = match field {
        None => (0, plane.stride, rows),
        Some(bottom) => (if bottom { plane.stride } else { 0 }, plane.stride * 2, rows / 2),
    };
    let (left, top) = (at.0 as i32 + (v[0] >> 1), at.1 as i32 + (v[1] >> 1));
    let half = [v[0] & 1 != 0, v[1] & 1 != 0];
    // En rad och en kolumn extra för halva steg.
    let (need_w, need_h) = (size.0 + usize::from(half[0]), size.1 + usize::from(half[1]));
    let inside = left >= 0 && top >= 0 && left as usize + need_w <= plane.stride && top as usize + need_h <= height;
    let mut area = [0u8; 17 * 17];
    let (from, from_step) = if inside {
        (&plane.data[start + top as usize * step + left as usize..], step)
    } else {
        // Utanför bilden upprepas kanten.
        let last = [plane.stride as i32 - 1, height as i32 - 1];
        for (y, line) in area.chunks_exact_mut(17).enumerate().take(need_h) {
            let source = &plane.data[start + (top + y as i32).clamp(0, last[1]) as usize * step..][..plane.stride];
            for (i, pixel) in line[..need_w].iter_mut().enumerate() {
                *pixel = source[(left + i as i32).clamp(0, last[0]) as usize];
            }
        }
        (&area[..], 17)
    };
    between(path, from, from_step, half, size, average, out, out_step);
}

/// Bildpunkter mitt emellan andra, åt sidan och neråt var för sig.
struct Between {
    from: *const u8,
    step: usize,
    half: [bool; 2],
    /// Åtta eller sexton punkter.
    size: (usize, usize),
    average: bool,
    to: *mut u8,
    to_step: usize,
}

#[allow(clippy::too_many_arguments)]
#[inline(always)]
fn between(
    path: Path, from: &[u8], step: usize, half: [bool; 2], size: (usize, usize), average: bool, to: &mut [u8], to_step: usize,
) {
    let end = |step: usize, down: usize, across: usize| (size.1 - 1 + down) * step + size.0 + across;
    assert!(matches!(size.0, 8 | 16) && (1..=16).contains(&size.1) && step <= from.len() && to_step <= to.len());
    assert!(end(step, half[1].into(), half[0].into()) <= from.len() && end(to_step, 0, 0) <= to.len());
    path.run(Between { from: from.as_ptr(), step, half, size, average, to: to.as_mut_ptr(), to_step });
}

impl Between {
    /// # Safety
    /// `size` ska vara 8 punkter bred om `HALF`, annars 16.
    #[inline(always)]
    unsafe fn all<B: Bytes, const HALF: bool>(self) {
        // SAFETY i hela metoden: `between` har kontrollerat att alla rader
        // ryms, med en rad och en kolumn extra där `half` säger det.
        let read = |at: usize| unsafe { B::read::<HALF>(self.from.add(at)) };
        for y in 0..self.size.1 {
            let (a, b) = (y * self.step, (y + 1) * self.step);
            let new = match self.half {
                [false, false] => read(a),
                [true, false] => read(a).mean(read(a + 1)),
                [false, true] => read(a).mean(read(b)),
                [true, true] => {
                    // Medelvärden av två avrundar uppåt, och ger ett för mycket
                    // när det första steget avrundade och det andra också.
                    let (a, b, c, d) = (read(a), read(a + 1), read(b), read(b + 1));
                    let (x, y) = (a.mean(b), c.mean(d));
                    x.mean(y).minus(a.differ(b).or(c.differ(d)).and(x.differ(y)).and(B::all(1)))
                }
            };
            // SAFETY: som ovan.
            unsafe {
                let to = self.to.add(y * self.to_step);
                (if self.average { B::read::<HALF>(to).mean(new) } else { new }).write::<HALF>(to);
            }
        }
    }
}

impl Work for Between {
    type Out = ();
    fn plain(self) {
        let (right, down) = (usize::from(self.half[0]), if self.half[1] { self.step } else { 0 });
        for y in 0..self.size.1 {
            for x in 0..self.size.0 {
                // SAFETY: `between` har kontrollerat att alla punkter ryms.
                unsafe {
                    let from = self.from.add(y * self.step + x);
                    let [a, b, c, d] = [0, right, down, right + down].map(|at| u16::from(*from.add(at)));
                    // Med bara ett halvt steg finns varje punkt två gånger.
                    let new = (a + b + c + d + 2) >> 2;
                    let to = self.to.add(y * self.to_step + x);
                    *to = if self.average { (u16::from(*to) + new + 1) >> 1 } else { new } as u8;
                }
            }
        }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: bredden är 8 eller 16.
        unsafe { if self.size.0 == 8 { self.all::<V::Bytes, true>() } else { self.all::<V::Bytes, false>() } }
    }
}

/// Rader som ligger tätt till ett plan.
#[inline(always)]
fn copy<const W: usize>(from: &[u8], to: &mut [u8], step: usize) {
    for (y, line) in from.as_chunks::<W>().0.iter().enumerate() {
        to[y * step..y * step + W].copy_from_slice(line);
    }
}

#[cfg(test)]
mod prov {
    use super::*;

    #[test]
    fn alla_vägar_ger_samma_mellanpunkter() {
        let mut state = 0x1234_5678_9abc_def1u64;
        let mut dot = || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            // Mest låga tal och ytterlägen, där avrundningen syns.
            [state as u8, state as u8 & 3, 255 - (state as u8 & 3), 0][state as usize >> 20 & 3]
        };
        for round in 0..400 {
            // Precis så mycket minne som behövs.
            for half in [[false, false], [true, false], [false, true], [true, true]] {
                for (size, average) in [((16, 16), false), ((16, 8), true), ((8, 8), false), ((8, 4), true)] {
                    let step = 17 + round % 5;
                    let need = (size.1 - 1 + usize::from(half[1])) * step + size.0 + usize::from(half[0]);
                    let from: Vec<u8> = (0..need).map(|_| dot()).collect();
                    let before: Vec<u8> = (0..(size.1 - 1) * 20 + size.0).map(|_| dot()).collect();
                    let results: Vec<_> = Path::all().into_iter().map(|path| {
                        let mut to = before.clone();
                        between(path, &from, step, half, size, average, &mut to, 20);
                        to
                    }).collect();
                    assert!(results.iter().all(|r| *r == results[0]), "{half:?} {size:?} {average}");
                    if !average {
                        let at = |x: usize, y: usize| u32::from(from[y * step + x]);
                        let (r, d) = (usize::from(half[0]), usize::from(half[1]));
                        let wanted = (at(3, 2) + at(3 + r, 2) + at(3, 2 + d) + at(3 + r, 2 + d) + 2) / 4;
                        assert_eq!(u32::from(results[0][43]), wanted);
                    }
                }
            }
        }
    }
}
