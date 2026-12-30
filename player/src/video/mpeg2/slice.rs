//! A row of macroblocks: coefficients, motion and finished pixels.
use super::bits::{Bits, Window};
use super::idct::{Block, Lay, LayFlat};
use super::motion::{Area, Fetch, Source, Target};
use super::tables::{END, ESCAPE, Levels, MbType, NON_LINEAR, Tables};
use super::{Kind, PictureHeader, Structure};
use crate::video::lanes::{Lanes, Path, Simple, Way, Wide, Work};

/// The picture that a row is decoded in, as pointers: the rows in a picture can be decoded at
/// the same time, and the second field builds on the first.
#[derive(Clone, Copy)]
pub struct Surface {
    pub planes: [*mut u8; 3],
    /// The width and height of the luma plane. The chroma planes have half of both.
    pub size: (usize, usize),
    /// Which macroblocks have come, row by row in the picture or field.
    pub arrived: *mut bool,
}

pub struct SliceContext<'a> {
    pub tables: &'a Tables,
    pub matrices: &'a [[u8; 64]; 2],
    pub header: &'a PictureHeader,
    pub top_first: bool,
    pub second_field: bool,
    pub surface: Surface,
    /// Forward and backward, with the same size as `surface`.
    pub references: [Option<[*const u8; 3]>; 2],
    pub mb_width: usize,
    /// Rows of macroblocks in the picture or field.
    pub rows: usize,
    pub path: Path,
}

// SAFETY: the pointers in `surface` and `references` are only read and written in `decode`,
// which says what several threads may do at the same time.
unsafe impl Sync for SliceContext<'_> {}

pub type Vector = [i32; 2];

#[derive(Clone, Copy, PartialEq, Eq)]
enum Motion {
    Frame,
    Field,
    /// The top and bottom halves separately, only in fields.
    Split,
    DualPrime,
}

struct State {
    quant: i32,
    dc: [i32; 3],
    /// The previous vectors: [first, second][forward, backward].
    predicted: [[Vector; 2]; 2],
}

/// The motion of a macroblock.
struct Moves {
    motion: Motion,
    used: [bool; 2],
    vectors: [[Vector; 2]; 2],
    /// Which field is pointed to: bottom is true.
    bottom: [[bool; 2]; 2],
    dual: Vector,
}

/// A part of a picture, which chooses the processor's path once for all kernels.
struct Decode<'a, 'b> {
    context: &'a SliceContext<'a>,
    bits: Bits<'b>,
    row: usize,
}

impl Work for Decode<'_, '_> {
    type Out = Option<usize>;
    fn plain(self) -> Self::Out {
        self.go::<Simple>()
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) -> Self::Out {
        self.go::<Wide<V, H>>()
    }
}

impl Decode<'_, '_> {
    #[inline(always)]
    fn go<W: Way>(self) -> Option<usize> {
        // SAFETY: the path is the one `Path::run` has chosen, and the rest is guaranteed in
        // `SliceContext::decode`.
        unsafe {
            if self.context.header.first { self.context.all::<W, true>(self.bits, self.row) } else { self.context.all::<W, false>(self.bits, self.row) }
        }
    }
}

/// The motion of a macroblock, from `SliceContext::predict`.
struct Predict<'a> {
    context: &'a SliceContext<'a>,
    to: Target,
    x: usize,
    row: usize,
    moves: &'a Moves,
}

impl Work for Predict<'_> {
    type Out = Option<()>;
    fn plain(self) -> Self::Out {
        // SAFETY: guaranteed by whoever makes the work.
        unsafe { self.context.predict::<Simple>(&self.to, self.x, self.row, self.moves) }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) -> Self::Out {
        // SAFETY: as above.
        unsafe { self.context.predict::<Wide<V, H>>(&self.to, self.x, self.row, self.moves) }
    }
}

impl SliceContext<'_> {
    #[inline(always)]
    fn quant(&self, code: u32) -> i32 {
        if self.header.non_linear { NON_LINEAR[code as usize & 31] } else { code as i32 * 2 }
    }

    #[inline(always)]
    fn reset_dc(&self) -> [i32; 3] {
        [1 << (7 + self.header.dc_precision); 3]
    }

    /// The number of macroblocks, or None if something could not be read.
    ///
    /// # Safety
    /// `surface` must be `mb_width` macroblocks wide, have room for `rows` rows of the picture or
    /// field, and for as many macroblocks in `arrived` for each field. Nobody else may touch the
    /// row `row` meanwhile, or any row after it in MPEG-1. Other rows may be written by other
    /// threads, because what is read in this picture is the other field, which is finished. The
    /// references must have the same size and not change.
    pub unsafe fn decode(&self, bits: Bits, row: usize) -> Option<usize> {
        self.path.run(Decode { context: self, bits, row })
    }

    /// # Safety
    /// As `decode`, and the processor must support `W`. `FIRST` is MPEG-1.
    #[inline(always)]
    unsafe fn all<W: Way, const FIRST: bool>(&self, mut bits: Bits, mut row: usize) -> Option<usize> {
        let field_picture = self.header.structure != Structure::Frame;
        let mut state =
            State { quant: self.quant(bits.take(5)), dc: self.reset_dc(), predicted: [[[0; 2]; 2]; 2] };
        while bits.flag() {
            bits.skip(8);
        }
        let bits = &mut Window::new(&bits);
        // In MPEG-1 a slice can continue on the next row.
        let rows = if FIRST { self.rows } else { row + 1 };
        // The macroblocks of the bottom field are counted after those of the top one.
        let before = if self.header.structure == Structure::Bottom { self.rows * self.mb_width } else { 0 };
        // SAFETY: `x` is below `mb_width` and `row` below `rows`.
        let arrive = |x: usize, row: usize| unsafe { *self.surface.arrived.add(before + row * self.mb_width + x) = true };
        let mut values = Block::new();
        let mut x = 0;
        let mut started = false;
        let mut count = 0;
        let mut last = MbType::default();
        // In the whole loop there are at least 56 bits after each `fill`.
        loop {
            let mut increment = 0;
            loop {
                // Stuffing, only in MPEG-1.
                while FIRST && bits.bits() >> 53 == 15 {
                    bits.skip(11);
                    bits.fill();
                }
                match self.tables.increment.next(bits)? {
                    0 => increment += 33,
                    n => break increment += usize::from(n),
                }
                if increment > self.mb_width * rows {
                    return None;
                }
                bits.fill();
            }
            if !std::mem::replace(&mut started, true) {
                x = increment - 1;
            } else {
                // Skipped macroblocks are only motion.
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
                    // SAFETY: `x` and `row` are checked.
                    unsafe { W::call(Predict { context: self, to: self.target(x, row), x, row, moves: &self.still(used, &state) })? };
                    arrive(x, row);
                    (x, count) = (x + 1, count + 1);
                }
            }
            if x == self.mb_width && row + 1 < rows {
                (x, row) = (0, row + 1);
            }
            if x >= self.mb_width {
                return None;
            }
            // SAFETY: `x` and `row` are checked.
            let target = unsafe { self.target(x, row) };

            let kind = self.tables.types[self.header.kind as usize].next(bits)?;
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
            if kind.intra {
                if self.header.concealment {
                    let mut moves = self.still([false; 2], &state);
                    self.vectors(bits, &mut state, &mut moves, 0)?;
                    bits.fill();
                    bits.skip(1);
                } else {
                    state.predicted = [[[0; 2]; 2]; 2];
                }
                for block in 0..6 {
                    // SAFETY: the path is guaranteed.
                    let flat = unsafe { self.intra::<W, FIRST>(bits, &mut state, block, &mut values)? };
                    // SAFETY: the block is in the macroblock.
                    unsafe { self.lay::<W>(&target, block, field_dct, false, &values, flat) };
                }
            } else {
                let moves = if moving {
                    let mut moves = Moves { motion, used: [kind.forward, kind.backward], vectors: Default::default(), bottom: Default::default(), dual: [0; 2] };
                    if kind.forward {
                        self.vectors(bits, &mut state, &mut moves, 0)?;
                    }
                    if kind.backward {
                        self.vectors(bits, &mut state, &mut moves, 1)?;
                    }
                    moves
                } else {
                    // A P picture without a vector: the same place in the previous picture.
                    state.predicted = [[[0; 2]; 2]; 2];
                    self.still([true, false], &state)
                };
                bits.fill();
                let mut pattern = if kind.pattern { u32::from(self.tables.pattern.next(bits)?) } else { 0 };
                state.dc = self.reset_dc();
                // SAFETY: `x` and `row` are checked.
                unsafe { W::call(Predict { context: self, to: target, x, row, moves: &moves })? };
                while pattern != 0 {
                    // The first block is the highest of six bits.
                    let block = pattern.leading_zeros() as usize - 26;
                    pattern &= !(32 >> block);
                    // SAFETY: as above.
                    let flat = unsafe { self.inter::<W, FIRST>(bits, &state, &mut values)? };
                    // SAFETY: as above.
                    unsafe { self.lay::<W>(&target, block, field_dct, true, &values, flat) };
                }
            }
            if bits.overrun() {
                return None;
            }
            arrive(x, row);
            last = kind;
            (x, count) = (x + 1, count + 1);
            // 23 zeros are the beginning of the next start code, or the end.
            bits.fill();
            if bits.bits() >> 41 == 0 {
                return Some(count);
            }
        }
    }

    /// The motion when nothing is said: the previous vector, and the same field.
    #[inline(always)]
    fn still(&self, used: [bool; 2], state: &State) -> Moves {
        let field = self.header.structure != Structure::Frame;
        let mut vectors = state.predicted;
        for way in 0..2 {
            if self.header.whole[way] {
                vectors.iter_mut().for_each(|both| both[way] = both[way].map(|c| c << 1));
            }
        }
        Moves {
            motion: if field { Motion::Field } else { Motion::Frame },
            used,
            vectors,
            bottom: [[self.header.structure == Structure::Bottom; 2]; 2],
            dual: [0; 2],
        }
    }

    #[inline(always)]
    fn vectors(&self, bits: &mut Window, state: &mut State, moves: &mut Moves, direction: usize) -> Option<()> {
        let frame_picture = self.header.structure == Structure::Frame;
        let two = moves.motion == Motion::Split || moves.motion == Motion::Field && frame_picture;
        let selects = moves.motion == Motion::Field || moves.motion == Motion::Split;
        // Field vectors in a frame picture are counted in half rows.
        let halved = frame_picture && moves.motion != Motion::Frame;
        for r in 0..if two { 2 } else { 1 } {
            // Two vectors take at most 1 + 2 * (11 + 1 + 8 + 2) bits.
            bits.fill();
            if selects {
                moves.bottom[r][direction] = bits.flag();
            }
            for t in 0..2 {
                let code = self.header.f_code[direction][t];
                if !(1..=9).contains(&code) {
                    return None;
                }
                let size = code - 1;
                let magnitude = i32::from(self.tables.motion.next(bits)?);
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

    /// Fetches the macroblock from the other pictures, or None if one is missing.
    ///
    /// # Safety
    /// As `decode`, with `to` from `target` for the same macroblock.
    #[inline(always)]
    unsafe fn predict<W: Way>(&self, to: &Target, x: usize, row: usize, moves: &Moves) -> Option<()> {
        if moves.used == [false; 2] || (0..2).any(|way| moves.used[way] && self.references[way].is_none()) {
            return None;
        }
        let own = self.header.structure;
        let mut average = false;
        for direction in 0..2 {
            if !moves.used[direction] {
                continue;
            }
            let reference = Source { planes: self.references[direction]?, size: self.surface.size };
            // The second field in a P picture builds on the first.
            let source = |bottom: bool| {
                let first = self.second_field
                    && self.header.kind != Kind::B
                    && bottom != (own == Structure::Bottom);
                if first { Source { planes: self.surface.planes.map(|p| p.cast_const()), ..reference } } else { reference }
            };
            let vector = |r: usize| moves.vectors[r][direction];
            let selected = |r: usize| moves.bottom[r][direction];
            let field = |bottom: bool, top: usize, height: usize| Area { field: Some(bottom), at: (x * 16, top), height };
            // Every other row, from row `r`, and the rows from row `y`.
            // SAFETY: the rows exist in the macroblock.
            let every_other = |r: usize| unsafe {
                Target { planes: [to.planes[0].add(r * to.step), to.planes[1].add(r * to.step / 2), to.planes[2].add(r * to.step / 2)], step: to.step * 2 }
            };
            // SAFETY: as above.
            let below = |y: usize| unsafe {
                Target { planes: [to.planes[0].add(y * to.step), to.planes[1].add(y / 2 * to.step / 2), to.planes[2].add(y / 2 * to.step / 2)], ..*to }
            };
            // SAFETY: the planes are guaranteed, and what is read from this picture is the rows of the
            // other field.
            let get = |from: &Source, area: &Area, vector: Vector, average: bool, to: &Target| unsafe { W::call(Fetch { from, area, vector, average, to }) };
            match (moves.motion, own) {
                (Motion::Frame, _) => {
                    get(&reference, &Area { field: None, at: (x * 16, row * 16), height: 16 }, vector(0), average, to);
                }
                (Motion::Field, Structure::Frame) => {
                    for r in 0..2 {
                        get(&reference, &field(selected(r), row * 8, 8), vector(r), average, &every_other(r));
                    }
                }
                (Motion::Field, _) => {
                    get(&source(selected(0)), &field(selected(0), row * 16, 16), vector(0), average, to);
                }
                (Motion::Split, _) => {
                    for r in 0..2 {
                        get(&source(selected(r)), &field(selected(r), row * 16 + r * 8, 8), vector(r), average, &below(r * 8));
                    }
                }
                (Motion::DualPrime, Structure::Frame) => {
                    for r in 0..2 {
                        get(&reference, &field(r == 1, row * 8, 8), vector(0), false, &every_other(r));
                        let distance = if (r == 0) == self.top_first { 1 } else { 3 };
                        let v = dual(vector(0), distance, moves.dual, r == 1);
                        get(&reference, &field(r == 0, row * 8, 8), v, true, &every_other(r));
                    }
                }
                (Motion::DualPrime, _) => {
                    let bottom = own == Structure::Bottom;
                    get(&source(bottom), &field(bottom, row * 16, 16), vector(0), false, to);
                    let v = dual(vector(0), 1, moves.dual, bottom);
                    get(&source(!bottom), &field(!bottom, row * 16, 16), v, true, to);
                }
            }
            average = true;
        }
        Some(())
    }

    /// The macroblock's place in the picture, with the step between the rows of this picture or
    /// field.
    ///
    /// # Safety
    /// `x` must be below `mb_width` and `row` below `rows`.
    #[inline(always)]
    unsafe fn target(&self, x: usize, row: usize) -> Target {
        let (stride, planes) = (self.surface.size.0, self.surface.planes);
        let (start, step) = match self.header.structure {
            Structure::Frame => (0, stride),
            Structure::Top => (0, stride * 2),
            Structure::Bottom => (stride, stride * 2),
        };
        // SAFETY: the macroblock is in the planes.
        unsafe {
            let luma = planes[0].add(start + row * 16 * step + x * 16);
            let chroma = (start + row * 8 * step) / 2 + x * 8;
            Target { planes: [luma, planes[1].add(chroma), planes[2].add(chroma)], step }
        }
    }

    /// Computes a block and puts it in the picture, on top of the motion if `add` says so.
    ///
    /// # Safety
    /// `to` must be a macroblock in the picture, and the processor must support `W`.
    #[inline(always)]
    unsafe fn lay<W: Way>(&self, to: &Target, block: usize, field_dct: bool, add: bool, values: &Block, flat: Option<i32>) {
        // SAFETY: the blocks are in the macroblock.
        unsafe {
            let (at, step) = if block < 4 {
                let (down, step) = if field_dct { (to.step, to.step * 2) } else { (8 * to.step, to.step) };
                (to.planes[0].add((block >> 1) * down + (block & 1) * 8), step)
            } else {
                (to.planes[block - 3], to.step / 2)
            };
            match flat {
                Some(level) => W::call(LayFlat { level, to: at, step, add }),
                None => W::call(Lay { block: values, to: at, step, add }),
            }
        }
    }

    /// # Safety
    /// The processor must support `W`.
    #[inline(always)]
    unsafe fn intra<W: Way, const FIRST: bool>(&self, bits: &mut Window, state: &mut State, block: usize, out: &mut Block) -> Option<Option<i32>> {
        bits.fill();
        let component = block.saturating_sub(3);
        let size = u32::from(self.tables.dc_size[usize::from(component > 0)].next(bits)?);
        if size > 0 {
            let value = bits.take(size) as i32;
            state.dc[component] += if value >> (size - 1) != 0 { value } else { value + 1 - (1 << size) };
        }
        let first = (state.dc[component] * (8 >> self.header.dc_precision)).clamp(-2048, 2047);
        let levels = &self.tables.intra[usize::from(self.header.intra_vlc)];
        // SAFETY: guaranteed by the caller.
        unsafe {
            out.clear::<W>();
            out.push::<W>(0, first);
            self.rest::<W, FIRST, true>(bits, levels, state.quant, Some(first), out)
        }
    }

    /// # Safety
    /// The processor must support `W`.
    #[inline(always)]
    unsafe fn inter<W: Way, const FIRST: bool>(&self, bits: &mut Window, state: &State, out: &mut Block) -> Option<Option<i32>> {
        bits.fill();
        // SAFETY: guaranteed by the caller.
        unsafe { out.clear::<W>() };
        // First in a block there is no end code, so the one is a short value.
        let first = (bits.bits() >> 63 != 0).then(|| {
            let level = if bits.take(2) & 1 != 0 { -3 } else { 3 };
            dequantize::<FIRST>(level, self.matrices[1][0], state.quant)
        });
        // SAFETY: guaranteed by the caller.
        unsafe {
            if let Some(first) = first {
                out.push::<W>(0, first);
            }
            self.rest::<W, FIRST, false>(bits, &self.tables.inter, state.quant, first, out)
        }
    }

    /// The values after the first, which is already in `out` if it exists. Gives the DC when
    /// everything else is zero, or only has the bit that makes the sum odd.
    ///
    /// # Safety
    /// The processor must support `W`.
    #[inline(always)]
    unsafe fn rest<W: Way, const FIRST: bool, const INTRA: bool>(
        &self, bits: &mut Window, levels: &Levels, quant: i32, first: Option<i32>, out: &mut Block,
    ) -> Option<Option<i32>> {
        let scan = &self.tables.scans[usize::from(self.header.alternate_scan)];
        let matrix = &self.matrices[usize::from(!INTRA)];
        let mut at = usize::from(first.is_some());
        let mut sum = first.unwrap_or(0);
        // The last value in the block can change when everything has been read.
        let mut last = 0;
        'all: loop {
            bits.fill();
            // Two values are at most 56 bits.
            for _ in 0..2 {
                let (length, run, mut level) = levels.look(bits.bits());
                bits.skip(length);
                at += run;
                if at >= 64 {
                    match run {
                        END => break 'all,
                        ESCAPE => {
                            at = at - ESCAPE + bits.take(6) as usize;
                            level = 2 * if FIRST { short_level(bits) } else { (bits.take(12) as i32) << 20 >> 20 };
                            if !INTRA {
                                level += level.signum();
                            }
                            if at >= 64 {
                                return None;
                            }
                        }
                        _ => return None,
                    }
                }
                let place = usize::from(scan[at]);
                let value = dequantize::<FIRST>(level, matrix[place & 63], quant);
                at += 1;
                sum += value;
                if place == 63 {
                    last = value;
                } else {
                    // SAFETY: guaranteed by the caller.
                    unsafe { out.push::<W>(place, value) };
                }
            }
        }
        // At the end `at` is 64 more than the number of positions passed. If that is one, the sum is
        // the DC.
        if !FIRST && at == END + 1 {
            return Some(Some(sum));
        }
        // In MPEG-2 the sum must be odd.
        last ^= i32::from(!FIRST && sum & 1 == 0);
        // SAFETY: guaranteed by the caller.
        unsafe { out.push::<W>(63, last) };
        Some(None)
    }
}

/// MPEG-1: eight bits, and eight more when that is not enough.
fn short_level(bits: &mut Window) -> i32 {
    match bits.take(8) as i32 {
        0 => bits.take(8) as i32,
        0x80 => bits.take(8) as i32 - 256,
        level => level << 24 >> 24,
    }
}

/// `twice` is two times the level, with another half step outside intra.
#[inline(always)]
fn dequantize<const FIRST: bool>(twice: i32, weight: u8, quant: i32) -> i32 {
    let value = (twice * (i32::from(weight) * quant) / 32).clamp(-2048, 2047);
    // Odd values in MPEG-1, so that all decoders round the same way.
    if FIRST && value & 1 == 0 { value - value.signum() } else { value }
}

/// The vector to the other field, computed from the one to the same field.
fn dual(v: Vector, distance: i32, delta: Vector, bottom: bool) -> Vector {
    let scale = |c: i32| (c * distance + i32::from(c > 0)) >> 1;
    [scale(v[0]) + delta[0], scale(v[1]) + delta[1] + if bottom { 1 } else { -1 }]
}
