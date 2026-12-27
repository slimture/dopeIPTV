//! En rad makroblock: koefficienter, rörelse och färdiga bildpunkter.
use super::bits::{Bits, Window};
use super::idct::{Block, Lay, LayFlat};
use super::motion::{Area, Fetch, Source, Target};
use super::tables::{END, ESCAPE, Levels, MbType, NON_LINEAR, Tables};
use super::{Kind, PictureHeader, Structure};
use crate::video::lanes::{Lanes, Path, Simple, Way, Wide, Work};

/// Bilden som en rad avkodas i, som pekare: raderna i en bild kan avkodas
/// samtidigt, och den andra halvbilden bygger på den första.
#[derive(Clone, Copy)]
pub struct Surface {
    pub planes: [*mut u8; 3],
    /// Ljusplanets bredd och höjd. Färgplanen har hälften av båda.
    pub size: (usize, usize),
    /// Vilka makroblock som har kommit, rad för rad i bilden eller halvbilden.
    pub arrived: *mut bool,
}

pub struct SliceContext<'a> {
    pub tables: &'a Tables,
    pub matrices: &'a [[u8; 64]; 2],
    pub header: &'a PictureHeader,
    pub top_first: bool,
    pub second_field: bool,
    pub surface: Surface,
    /// Framåt och bakåt, med samma storlek som `surface`.
    pub references: [Option<[*const u8; 3]>; 2],
    pub mb_width: usize,
    /// Rader av makroblock i bilden eller halvbilden.
    pub rows: usize,
    pub path: Path,
}

// SAFETY: pekarna i `surface` och `references` läses och skrivs bara i `decode`,
// som säger vad flera trådar får göra samtidigt.
unsafe impl Sync for SliceContext<'_> {}

pub type Vector = [i32; 2];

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

/// En del av en bild, som väljer processorns väg en gång för alla kärnor.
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
        // SAFETY: vägen är den som `Path::run` har valt, och resten är lovat
        // i `SliceContext::decode`.
        unsafe {
            if self.context.header.first { self.context.all::<W, true>(self.bits, self.row) } else { self.context.all::<W, false>(self.bits, self.row) }
        }
    }
}

/// Ett makroblocks rörelse, från `SliceContext::predict`.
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
        // SAFETY: lovat av den som gör arbetet.
        unsafe { self.context.predict::<Simple>(&self.to, self.x, self.row, self.moves) }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) -> Self::Out {
        // SAFETY: som ovan.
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

    /// Antalet makroblock, eller None om något inte gick att läsa.
    ///
    /// # Safety
    /// `surface` ska vara `mb_width` makroblock bred, ha plats för `rows`
    /// rader av bilden eller halvbilden, och för lika många makroblock i
    /// `arrived` för varje halvbild. Ingen annan får röra raden `row` under
    /// tiden, eller någon rad efter den i MPEG-1. Andra rader får skrivas av
    /// andra trådar, för det som läses i den egna bilden är den andra
    /// halvbilden, som är färdig. Referenserna ska ha samma
    /// storlek och inte ändras.
    pub unsafe fn decode(&self, bits: Bits, row: usize) -> Option<usize> {
        self.path.run(Decode { context: self, bits, row })
    }

    /// # Safety
    /// Som `decode`, och processorn ska klara `W`. `FIRST` är MPEG-1.
    #[inline(always)]
    unsafe fn all<W: Way, const FIRST: bool>(&self, mut bits: Bits, mut row: usize) -> Option<usize> {
        let field_picture = self.header.structure != Structure::Frame;
        let mut state =
            State { quant: self.quant(bits.take(5)), dc: self.reset_dc(), predicted: [[[0; 2]; 2]; 2] };
        while bits.flag() {
            bits.skip(8);
        }
        let bits = &mut Window::new(&bits);
        // I MPEG-1 kan en del fortsätta på nästa rad.
        let rows = if FIRST { self.rows } else { row + 1 };
        // Den undre halvbildens makroblock räknas efter den övres.
        let before = if self.header.structure == Structure::Bottom { self.rows * self.mb_width } else { 0 };
        // SAFETY: `x` är under `mb_width` och `row` under `rows`.
        let arrive = |x: usize, row: usize| unsafe { *self.surface.arrived.add(before + row * self.mb_width + x) = true };
        let mut values = Block::new();
        let mut x = 0;
        let mut started = false;
        let mut count = 0;
        let mut last = MbType::default();
        // I hela slingan finns minst 56 bitar efter varje `fill`.
        loop {
            let mut increment = 0;
            loop {
                // Utfyllnad, bara i MPEG-1.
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
                    // SAFETY: `x` och `row` är kontrollerade.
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
            // SAFETY: `x` och `row` är kontrollerade.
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
                    // SAFETY: vägen är lovad.
                    let flat = unsafe { self.intra::<W, FIRST>(bits, &mut state, block, &mut values)? };
                    // SAFETY: blocket ligger i makroblocket.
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
                    // En P-bild utan vektor: samma plats i förra bilden.
                    state.predicted = [[[0; 2]; 2]; 2];
                    self.still([true, false], &state)
                };
                bits.fill();
                let mut pattern = if kind.pattern { u32::from(self.tables.pattern.next(bits)?) } else { 0 };
                state.dc = self.reset_dc();
                // SAFETY: `x` och `row` är kontrollerade.
                unsafe { W::call(Predict { context: self, to: target, x, row, moves: &moves })? };
                while pattern != 0 {
                    // Det första blocket är den högsta av sex bitar.
                    let block = pattern.leading_zeros() as usize - 26;
                    pattern &= !(32 >> block);
                    // SAFETY: som ovan.
                    let flat = unsafe { self.inter::<W, FIRST>(bits, &state, &mut values)? };
                    // SAFETY: som ovan.
                    unsafe { self.lay::<W>(&target, block, field_dct, true, &values, flat) };
                }
            }
            if bits.overrun() {
                return None;
            }
            arrive(x, row);
            last = kind;
            (x, count) = (x + 1, count + 1);
            // 23 nollor är början på nästa startkod, eller slutet.
            bits.fill();
            if bits.bits() >> 41 == 0 {
                return Some(count);
            }
        }
    }

    /// Rörelsen när inget sägs: förra vektorn, och den egna halvbilden.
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
        // Halvbildsvektorer i en hel bild räknas i halva rader.
        let halved = frame_picture && moves.motion != Motion::Frame;
        for r in 0..if two { 2 } else { 1 } {
            // Två vektorer tar högst 1 + 2 * (11 + 1 + 8 + 2) bitar.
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

    /// Hämtar makroblocket ur de andra bilderna, eller None om någon saknas.
    ///
    /// # Safety
    /// Som `decode`, med `to` från `target` för samma makroblock.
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
            // Andra halvbilden i en P-bild bygger på den första.
            let source = |bottom: bool| {
                let first = self.second_field
                    && self.header.kind != Kind::B
                    && bottom != (own == Structure::Bottom);
                if first { Source { planes: self.surface.planes.map(|p| p.cast_const()), ..reference } } else { reference }
            };
            let vector = |r: usize| moves.vectors[r][direction];
            let selected = |r: usize| moves.bottom[r][direction];
            let field = |bottom: bool, top: usize, height: usize| Area { field: Some(bottom), at: (x * 16, top), height };
            // Varannan rad, från rad `r`, och raderna från rad `y`.
            // SAFETY: raderna finns i makroblocket.
            let every_other = |r: usize| unsafe {
                Target { planes: [to.planes[0].add(r * to.step), to.planes[1].add(r * to.step / 2), to.planes[2].add(r * to.step / 2)], step: to.step * 2 }
            };
            // SAFETY: som ovan.
            let below = |y: usize| unsafe {
                Target { planes: [to.planes[0].add(y * to.step), to.planes[1].add(y / 2 * to.step / 2), to.planes[2].add(y / 2 * to.step / 2)], ..*to }
            };
            // SAFETY: planen är lovade, och det som läses ur den egna bilden
            // är den andra halvbildens rader.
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

    /// Makroblockets plats i bilden, med steget mellan den egna bildens eller
    /// halvbildens rader.
    ///
    /// # Safety
    /// `x` ska vara under `mb_width` och `row` under `rows`.
    #[inline(always)]
    unsafe fn target(&self, x: usize, row: usize) -> Target {
        let (stride, planes) = (self.surface.size.0, self.surface.planes);
        let (start, step) = match self.header.structure {
            Structure::Frame => (0, stride),
            Structure::Top => (0, stride * 2),
            Structure::Bottom => (stride, stride * 2),
        };
        // SAFETY: makroblocket ligger i planen.
        unsafe {
            let luma = planes[0].add(start + row * 16 * step + x * 16);
            let chroma = (start + row * 8 * step) / 2 + x * 8;
            Target { planes: [luma, planes[1].add(chroma), planes[2].add(chroma)], step }
        }
    }

    /// Räknar fram ett block och lägger det i bilden, ovanpå rörelsen om
    /// `add` säger det.
    ///
    /// # Safety
    /// `to` ska vara ett makroblock i bilden, och processorn klara `W`.
    #[inline(always)]
    unsafe fn lay<W: Way>(&self, to: &Target, block: usize, field_dct: bool, add: bool, values: &Block, flat: Option<i32>) {
        // SAFETY: blocken ligger i makroblocket.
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
    /// Processorn ska klara `W`.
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
        // SAFETY: lovat av den som anropar.
        unsafe {
            out.clear::<W>();
            out.push::<W>(0, first);
            self.rest::<W, FIRST, true>(bits, levels, state.quant, Some(first), out)
        }
    }

    /// # Safety
    /// Processorn ska klara `W`.
    #[inline(always)]
    unsafe fn inter<W: Way, const FIRST: bool>(&self, bits: &mut Window, state: &State, out: &mut Block) -> Option<Option<i32>> {
        bits.fill();
        // SAFETY: lovat av den som anropar.
        unsafe { out.clear::<W>() };
        // Först i ett block finns inget slut, så ettan är ett kort värde.
        let first = (bits.bits() >> 63 != 0).then(|| {
            let level = if bits.take(2) & 1 != 0 { -3 } else { 3 };
            dequantize::<FIRST>(level, self.matrices[1][0], state.quant)
        });
        // SAFETY: lovat av den som anropar.
        unsafe {
            if let Some(first) = first {
                out.push::<W>(0, first);
            }
            self.rest::<W, FIRST, false>(bits, &self.tables.inter, state.quant, first, out)
        }
    }

    /// Värdena efter det första, som redan ligger i `out` om det finns. Ger
    /// likströmmen när allt annat är noll, eller bara har biten som gör
    /// summan udda.
    ///
    /// # Safety
    /// Processorn ska klara `W`.
    #[inline(always)]
    unsafe fn rest<W: Way, const FIRST: bool, const INTRA: bool>(
        &self, bits: &mut Window, levels: &Levels, quant: i32, first: Option<i32>, out: &mut Block,
    ) -> Option<Option<i32>> {
        let scan = &self.tables.scans[usize::from(self.header.alternate_scan)];
        let matrix = &self.matrices[usize::from(!INTRA)];
        let mut at = usize::from(first.is_some());
        let mut sum = first.unwrap_or(0);
        // Det sista värdet i blocket kan ändras när allt är läst.
        let mut last = 0;
        'all: loop {
            bits.fill();
            // Två värden är högst 56 bitar.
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
                    // SAFETY: lovat av den som anropar.
                    unsafe { out.push::<W>(place, value) };
                }
            }
        }
        // I slutet är `at` 64 mer än antalet platser som är förbi. Är det en
        // är summan likströmmen.
        if !FIRST && at == END + 1 {
            return Some(Some(sum));
        }
        // I MPEG-2 ska summan vara udda.
        last ^= i32::from(!FIRST && sum & 1 == 0);
        // SAFETY: lovat av den som anropar.
        unsafe { out.push::<W>(63, last) };
        Some(None)
    }
}

/// MPEG-1: åtta bitar, och åtta till när det inte räcker.
fn short_level(bits: &mut Window) -> i32 {
    match bits.take(8) as i32 {
        0 => bits.take(8) as i32,
        0x80 => bits.take(8) as i32 - 256,
        level => level << 24 >> 24,
    }
}

/// `twice` är två gånger styrkan, med ett halvt steg till utanför intra.
#[inline(always)]
fn dequantize<const FIRST: bool>(twice: i32, weight: u8, quant: i32) -> i32 {
    let value = (twice * (i32::from(weight) * quant) / 32).clamp(-2048, 2047);
    // Udda värden i MPEG-1, för att alla avkodare ska avrunda lika.
    if FIRST && value & 1 == 0 { value - value.signum() } else { value }
}

/// Vektorn till den andra halvbilden, räknad ur den till den egna.
fn dual(v: Vector, distance: i32, delta: Vector, bottom: bool) -> Vector {
    let scale = |c: i32| (c * distance + i32::from(c > 0)) >> 1;
    [scale(v[0]) + delta[0], scale(v[1]) + delta[1] + if bottom { 1 } else { -1 }]
}
