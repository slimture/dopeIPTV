//! A picture: the packets, the macroblocks and their motion (ISO 14496-2, 6.2.6 and 7.6).
use super::block::{Blocks, Intra, Neighbour, dc};
use super::header::{Kind, Layer, Vop};
use super::motion::{Vector, View, chroma, chroma_of_four};
use super::sprite::Warp;
use super::tables::{FOUR, INTER_QUANT, INTRA, INTRA_QUANT, STUFFING, TABLES};
use crate::video::Plane;
use crate::video::mpeg2::bits::Bits;
use crate::video::mpeg2::idct;

/// Separates the parts when the picture is partitioned by content: bits and value.
const DC_MARKER: (u32, u32) = (19, 0x6b001);
const MOTION_MARKER: (u32, u32) = (17, 0x1f001);

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Sort {
    /// Never came.
    #[default]
    Missing,
    /// The same pixels as in the previous picture.
    Skipped,
    Intra,
    Inter,
    /// Every other row on its own.
    Field,
}

/// The motion of a macroblock, as neighbors and later pictures need it.
#[derive(Debug, Clone, Copy, Default)]
pub struct Moved {
    pub sort: Sort,
    /// The packet it was in. Only neighbors in the same packet count.
    packet: u32,
    vectors: [[i16; 2]; 4],
    fields: [[i16; 2]; 2],
    bottom: [bool; 2],
}

impl Moved {
    pub const STILL: Self = Self { sort: Sort::Skipped, packet: 0, vectors: [[0; 2]; 4], fields: [[0; 2]; 2], bottom: [false; 2] };
}

/// How far it is from the previous picture, to the next one and to this one. Also counted in
/// fields.
#[derive(Debug, Clone, Copy)]
pub struct Distance {
    pub whole: (i64, i64),
    pub fields: (i64, i64),
}

#[derive(Clone, Copy)]
enum Shape {
    Whole(Vector),
    Four([Vector; 4]),
    /// The top and bottom rows, and which field they are fetched from.
    Field([Vector; 2], [bool; 2]),
}

struct Prediction {
    light: [u8; 256],
    colour: [[u8; 64]; 2],
}

impl Prediction {
    const EMPTY: Self = Self { light: [0; 256], colour: [[0; 64]; 2] };

    fn average(&mut self, other: &Self) {
        let mean = |a: &mut [u8], b: &[u8]| {
            a.iter_mut().zip(b).for_each(|(a, &b)| *a = ((u16::from(*a) + u16::from(b) + 1) >> 1) as u8);
        };
        mean(&mut self.light, &other.light);
        mean(&mut self.colour[0], &other.colour[0]);
        mean(&mut self.colour[1], &other.colour[1]);
    }
}

/// What is said about a macroblock before the coefficients.
#[derive(Clone, Copy, Default)]
struct Head {
    intra: bool,
    /// Blocks with coefficients, the first one highest.
    pattern: u8,
    predict: bool,
    field_dct: bool,
    /// The DC has its own table, and may already have been read.
    own_dc: bool,
    dc: Option<[i32; 6]>,
    quant: i32,
}

pub struct Work<'a> {
    pub layer: &'a Layer,
    pub vop: &'a Vop,
    /// Starts as the previous picture, so that what is missing shows what was there.
    pub planes: &'a mut [Plane; 3],
    /// The one backward in time, and the one forward.
    pub references: [Option<&'a [Plane; 3]>; 2],
    /// The motion in the forward picture.
    pub colocated: &'a [Moved],
    pub distance: Distance,
    pub warp: Option<Warp>,
    pub moved: Vec<Moved>,
    pub intra: Vec<Intra>,
    packet: u32,
    quant: i32,
    /// The previous vectors in a B picture: [forward, backward][top, bottom].
    predicted: [[Vector; 2]; 2],
    /// Something could not be read.
    broken: bool,
}

fn short(v: Vector) -> [i16; 2] {
    v.map(|c| c as i16)
}

fn wide(v: [i16; 2]) -> Vector {
    v.map(i32::from)
}

fn component(bits: &mut Bits, predicted: i32, f_code: u32) -> Option<i32> {
    let size = i32::from(TABLES.motion.read(bits)?);
    if size == 0 {
        return Some(predicted);
    }
    let negative = bits.flag();
    let more = ((size - 1) << (f_code - 1)) + bits.take(f_code - 1) as i32 + 1;
    let value = predicted + if negative { -more } else { more };
    // If it goes outside the range it comes in from the other side.
    let range = 16 << f_code;
    Some((value + range).rem_euclid(2 * range) - range)
}

fn vector(bits: &mut Bits, predicted: Vector, f_code: u32) -> Option<Vector> {
    Some([component(bits, predicted[0], f_code)?, component(bits, predicted[1], f_code)?])
}

impl<'a> Work<'a> {
    pub fn new(
        layer: &'a Layer, vop: &'a Vop, planes: &'a mut [Plane; 3], references: [Option<&'a [Plane; 3]>; 2], colocated: &'a [Moved],
        distance: Distance,
    ) -> Self {
        let count = layer.mbs().0 * layer.mbs().1;
        let warp = layer.sprite.filter(|_| vop.kind == Kind::S).map(|s| Warp::new(&vop.trajectory, s, (layer.width, layer.height)));
        Self {
            layer, vop, planes, references, colocated, distance, warp, moved: vec![Moved::default(); count],
            intra: vec![Intra::default(); if vop.kind == Kind::B { 0 } else { count }], packet: 0, quant: vop.quant, predicted: [[[0; 2]; 2]; 2],
            broken: false,
        }
    }

    pub fn decode(&mut self, bits: &mut Bits) {
        let mut at = 0;
        loop {
            self.packet += 1;
            self.predicted = Default::default();
            let whole = if self.layer.partitioned && self.vop.kind != Kind::B { self.parts(bits, at) } else { self.whole(bits, at) };
            self.broken |= whole.is_none();
            if !self.layer.packets {
                return;
            }
            let Some(next) = self.next_packet(bits) else { return };
            at = next;
        }
    }

    /// Is some of the picture missing?
    pub fn incomplete(&self) -> bool {
        self.broken || self.moved.iter().any(|m| m.sort == Sort::Missing)
    }

    /// The number of zeros before the one that starts a new packet.
    fn zeros(&self) -> u32 {
        let [f, b] = self.vop.f_code;
        match self.vop.kind {
            Kind::I => 16,
            Kind::P | Kind::S => 15 + f,
            Kind::B => (15 + f.max(b)).max(17),
        }
    }

    /// Is this followed by stuffing and the start of a new packet?
    fn ends(&self, bits: &Bits) -> bool {
        let zeros = self.zeros();
        let fill = 8 - (bits.position() % 8) as u32;
        self.layer.packets && bits.peek(fill + zeros + 1) == ((1 << (fill - 1)) - 1) << (zeros + 1) | 1
    }

    /// Finds the next packet, and gives the position of its first macroblock.
    fn next_packet(&mut self, bits: &mut Bits) -> Option<usize> {
        let count = self.moved.len();
        let number = (usize::BITS - (count - 1).leading_zeros()).max(1);
        let zeros = self.zeros();
        bits.skip((8 - bits.position() as u32 % 8) % 8);
        while !bits.overrun() {
            if bits.peek(zeros + 1) != 1 {
                bits.skip(8);
                continue;
            }
            bits.skip(zeros + 1);
            let (at, quant) = (bits.take(number) as usize, bits.take(5) as i32);
            if at < count && quant > 0 && (!bits.flag() || self.layer.repeated(bits, self.vop).is_some()) {
                self.quant = quant;
                return Some(at);
            }
            bits.skip((8 - bits.position() as u32 % 8) % 8);
        }
        None
    }

    /// A packet where each macroblock is on its own.
    fn whole(&mut self, bits: &mut Bits, mut at: usize) -> Option<()> {
        while at < self.moved.len() {
            if self.vop.kind == Kind::B {
                self.both_ways(bits, at)?;
            } else {
                self.one_way(bits, at)?;
            }
            if bits.overrun() {
                return None;
            }
            at += 1;
            // Untouched macroblocks in a B picture take no space, and can be last in the packet.
            let free = self.vop.kind == Kind::B && self.colocated.get(at).is_some_and(|m| m.sort == Sort::Skipped);
            if !free && self.ends(bits) {
                break;
            }
        }
        Some(())
    }

    /// Type and chroma blocks, without stuffing. None when the macroblock is as before.
    fn sort(&self, bits: &mut Bits) -> Option<Option<(u8, u8)>> {
        let still = self.vop.kind != Kind::I;
        loop {
            if still && bits.flag() {
                return Some(None);
            }
            let found = TABLES.colour[usize::from(still)].read(bits)?;
            if found.0 != STUFFING {
                return Some(Some(found));
            }
        }
    }

    fn change_quant(&mut self, bits: &mut Bits) {
        self.quant = (self.quant + [-1, -2, 1, 2][bits.take(2) as usize]).clamp(1, 31);
    }

    fn begin(&mut self, at: usize, sort: Sort) -> &mut Moved {
        self.moved[at] = Moved { sort, packet: self.packet, ..Moved::default() };
        &mut self.moved[at]
    }

    fn one_way(&mut self, bits: &mut Bits, at: usize) -> Option<()> {
        let Some((sort, colour)) = self.sort(bits)? else { return self.unchanged(at) };
        let intra = sort >= INTRA;
        let whole_picture = self.vop.kind == Kind::S && !intra && sort != FOUR && bits.flag();
        let mut head = Head { intra, predict: intra && bits.flag(), own_dc: self.quant < self.vop.dc_limit, ..Head::default() };
        head.pattern = (TABLES.light.read(bits)? ^ if intra { 0 } else { 15 }) << 2 | colour;
        if matches!(sort, INTER_QUANT | INTRA_QUANT) {
            self.change_quant(bits);
        }
        head.quant = self.quant;
        head.field_dct = self.layer.interlaced && (intra || head.pattern != 0) && bits.flag();
        if intra {
            self.begin(at, Sort::Intra);
        } else if whole_picture {
            self.follow(at)?;
        } else {
            let field = self.layer.interlaced && sort != FOUR && bits.flag();
            let shape = self.vectors(bits, at, sort == FOUR, field)?;
            self.store(at, &self.fetch(0, at, shape)?);
        }
        self.texture(bits, at, &head)
    }

    /// As in the previous picture, or with the motion of the whole picture.
    fn unchanged(&mut self, at: usize) -> Option<()> {
        if self.vop.kind == Kind::S {
            return self.follow(at);
        }
        // The pixels are already there.
        self.begin(at, Sort::Skipped);
        Some(())
    }

    /// The motion of the whole picture.
    fn follow(&mut self, at: usize) -> Option<()> {
        let (x, y) = self.place(at);
        let (warp, reference) = (self.warp.as_ref()?, self.references[0]?);
        let mut out = Prediction::EMPTY;
        let rounding = self.vop.rounding;
        warp.fetch(0, &View::new(&reference[0], None), (x * 16, y * 16), 16, rounding, &mut out.light);
        for (plane, colour) in reference[1..].iter().zip(&mut out.colour) {
            warp.fetch(1, &View::new(plane, None), (x * 8, y * 8), 8, rounding, colour);
        }
        let average = warp.average((x * 16, y * 16), self.layer.quarter, self.vop.f_code[0]);
        self.store(at, &out);
        self.begin(at, Sort::Inter).vectors = [average; 4];
        Some(())
    }

    fn place(&self, at: usize) -> (usize, usize) {
        let columns = self.layer.mbs().0;
        (at % columns, at / columns)
    }

    /// The macroblock this far away, if it belongs to the same packet.
    fn near(&self, at: usize, dx: isize, dy: isize) -> Option<usize> {
        let (columns, (x, y)) = (self.layer.mbs().0, self.place(at));
        let (x, y) = (x.checked_add_signed(dx).filter(|&x| x < columns)?, y.checked_add_signed(dy)?);
        Some(y * columns + x).filter(|&n| self.moved[n].packet == self.packet)
    }

    /// 7.6.5: the median of the vectors of three neighbors.
    fn predictor(&self, at: usize, block: usize) -> Vector {
        let other = |dx, dy, block: usize| self.near(at, dx, dy).map(|n| wide(self.moved[n].vectors[block]));
        let own = |block: usize| Some(wide(self.moved[at].vectors[block]));
        let near = match block {
            0 => [other(-1, 0, 1), other(0, -1, 2), other(1, -1, 2)],
            1 => [own(0), other(0, -1, 3), other(1, -1, 2)],
            2 => [other(-1, 0, 3), own(0), own(1)],
            _ => [own(2), own(0), own(1)],
        };
        let mut known = near.iter().flatten();
        if let (Some(&only), None) = (known.next(), known.next()) {
            return only;
        }
        let [a, b, c] = near.map(Option::unwrap_or_default);
        [0, 1].map(|n| a[n].max(b[n]).min(a[n].min(b[n]).max(c[n])))
    }

    fn vectors(&mut self, bits: &mut Bits, at: usize, four: bool, field: bool) -> Option<Shape> {
        let f_code = self.vop.f_code[0];
        self.begin(at, if field { Sort::Field } else { Sort::Inter });
        if field {
            let bottom = [bits.flag(), bits.flag()];
            let [x, y] = self.predictor(at, 0);
            let v = [vector(bits, [x, y / 2], f_code)?, vector(bits, [x, y / 2], f_code)?];
            // For the neighbors the average applies, in the rows of the whole frame.
            let sum = [v[0][0] + v[1][0], v[0][1] + v[1][1]];
            let moved = &mut self.moved[at];
            (moved.fields, moved.bottom) = (v.map(short), bottom);
            moved.vectors = [short([sum[0] >> 1 | sum[0] & 1, sum[1]]); 4];
            return Some(Shape::Field(v, bottom));
        }
        if !four {
            let v = vector(bits, self.predictor(at, 0), f_code)?;
            self.moved[at].vectors = [short(v); 4];
            return Some(Shape::Whole(v));
        }
        let mut all = [[0; 2]; 4];
        for block in 0..4 {
            all[block] = vector(bits, self.predictor(at, block), f_code)?;
            self.moved[at].vectors[block] = short(all[block]);
        }
        Some(Shape::Four(all))
    }

    /// A macroblock in a B picture (6.2.6 and 7.6.9).
    fn both_ways(&mut self, bits: &mut Bits, at: usize) -> Option<()> {
        self.begin(at, Sort::Inter);
        if at % self.layer.mbs().0 == 0 {
            self.predicted = Default::default();
        }
        if self.colocated.get(at)?.sort == Sort::Skipped {
            let still = self.fetch(0, at, Shape::Whole([0; 2]))?;
            self.store(at, &still);
            return Some(());
        }
        let mut head = Head::default();
        let mut kind = 0;
        let plain = bits.flag();
        if !plain {
            let empty = bits.flag();
            while !bits.flag() {
                kind += 1;
                if kind > 3 {
                    return None;
                }
            }
            if !empty {
                head.pattern = bits.take(6) as u8;
            }
        }
        // 0 is direct, 1 both ways, 2 backward in the stream and 3 forward.
        let used = [kind != 2, kind != 3];
        if kind > 0 && head.pattern != 0 && bits.flag() {
            self.quant = (self.quant + if bits.flag() { 2 } else { -2 }).clamp(1, 31);
        }
        head.quant = self.quant;
        head.field_dct = self.layer.interlaced && head.pattern != 0 && bits.flag();
        let shapes = if kind == 0 {
            let more = if plain { [0; 2] } else { vector(bits, [0; 2], 1)? };
            self.direct(at, more)
        } else {
            let field = self.layer.interlaced && bits.flag();
            let mut bottom = [[false; 2]; 2];
            for way in 0..2 {
                if field && used[way] {
                    bottom[way] = [bits.flag(), bits.flag()];
                }
            }
            let mut shapes = [Shape::Whole([0; 2]); 2];
            for way in (0..2).filter(|&w| used[w]) {
                let (f_code, last) = (self.vop.f_code[way], &mut self.predicted[way]);
                if field {
                    let mut v = [[0; 2]; 2];
                    for (v, last) in v.iter_mut().zip(last) {
                        *v = vector(bits, [last[0], last[1] / 2], f_code)?;
                        *last = [v[0], v[1] * 2];
                    }
                    shapes[way] = Shape::Field(v, bottom[way]);
                } else {
                    let v = vector(bits, last[0], f_code)?;
                    *last = [v; 2];
                    shapes[way] = Shape::Whole(v);
                }
            }
            shapes
        };
        let mut out = self.fetch(usize::from(!used[0]), at, shapes[usize::from(!used[0])])?;
        if used == [true; 2] {
            out.average(&self.fetch(1, at, shapes[1])?);
        }
        self.store(at, &out);
        self.texture(bits, at, &head)
    }

    /// 7.6.9.5: the motion in the forward picture, divided by time, and a small correction.
    fn direct(&self, at: usize, more: Vector) -> [Shape; 2] {
        let split = |v: [i16; 2], (whole, part): (i64, i64)| {
            let whole = whole.max(1);
            let mut both = [[0; 2]; 2];
            for n in 0..2 {
                let v = i64::from(v[n]);
                let ahead = (v * part / whole) as i32 + more[n];
                both[0][n] = ahead;
                both[1][n] = if more[n] == 0 { (v * (part - whole) / whole) as i32 } else { ahead - v as i32 };
            }
            both
        };
        let moved = &self.colocated[at];
        if moved.sort == Sort::Field {
            let mut out = [[[0; 2]; 2]; 2];
            for n in 0..2 {
                // The distance depends on which fields it is between.
                let extra = i64::from(moved.bottom[n]) - n as i64;
                let extra = if self.vop.top_first { -extra } else { extra };
                let (whole, part) = self.distance.fields;
                let both = split(moved.fields[n], (whole + extra, part + extra));
                (out[0][n], out[1][n]) = (both[0], both[1]);
            }
            return [Shape::Field(out[0], moved.bottom), Shape::Field(out[1], [false, true])];
        }
        let all = moved.vectors.map(|v| split(v, self.distance.whole));
        // Four equal ones are the same as a whole one, except when the filter is mirrored at the block
        // edge.
        if !self.layer.quarter && all.iter().all(|v| *v == all[0]) {
            return [Shape::Whole(all[0][0]), Shape::Whole(all[0][1])];
        }
        [Shape::Four(all.map(|v| v[0])), Shape::Four(all.map(|v| v[1]))]
    }

    fn fetch(&self, way: usize, at: usize, shape: Shape) -> Option<Prediction> {
        let [light, colours @ ..] = self.references[way]?;
        let (x, y) = self.place(at);
        let (x, y) = (x as i32, y as i32);
        let (quarter, rounding) = (self.layer.quarter, self.vop.rounding);
        // Chroma always counts in half pixels.
        let halved = |v: Vector| if quarter { v.map(|c| c / 2) } else { v };
        let mut out = Prediction::EMPTY;
        let to_light = &mut out.light;
        let colour = match shape {
            Shape::Whole(v) => {
                let (view, at) = (View::new(light, None), [x * 16, y * 16]);
                if quarter { view.quarter::<16, 16>(at, v, rounding, to_light, 16) } else { view.half::<16>(at, v, 16, rounding, to_light, 16) }
                chroma(halved(v))
            }
            Shape::Four(all) => {
                let view = View::new(light, None);
                let mut sum = [0; 2];
                for (n, v) in all.into_iter().enumerate() {
                    let (dx, dy) = (n % 2 * 8, n / 2 * 8);
                    let (at, to) = ([x * 16 + dx as i32, y * 16 + dy as i32], &mut to_light[dy * 16 + dx..]);
                    if quarter { view.quarter::<8, 8>(at, v, rounding, to, 16) } else { view.half::<8>(at, v, 8, rounding, to, 16) }
                    let v = halved(v);
                    sum = [sum[0] + v[0], sum[1] + v[1]];
                }
                chroma_of_four(sum)
            }
            Shape::Field(all, bottom) => {
                for (n, (v, bottom)) in all.into_iter().zip(bottom).enumerate() {
                    let (view, at) = (View::new(light, Some(bottom)), [x * 16, y * 8]);
                    if quarter {
                        for half in 0..2 {
                            view.quarter::<8, 8>([at[0] + half * 8, at[1]], v, rounding, &mut to_light[n * 16 + half as usize * 8..], 32);
                        }
                    } else {
                        view.half::<16>(at, v, 8, rounding, &mut to_light[n * 16..], 32);
                    }
                    // The rows in a field are rounded down, not towards zero.
                    let v = chroma(if quarter { [v[0] / 2, v[1] >> 1] } else { v });
                    for (plane, to) in colours.iter().zip(&mut out.colour) {
                        View::new(plane, Some(bottom)).half::<8>([x * 8, y * 4], v, 4, rounding, &mut to[n * 8..], 16);
                    }
                }
                return Some(out);
            }
        };
        for (plane, to) in colours.iter().zip(&mut out.colour) {
            View::new(plane, None).half::<8>([x * 8, y * 8], colour, 8, rounding, to, 8);
        }
        Some(out)
    }

    fn store(&mut self, at: usize, from: &Prediction) {
        let (x, y) = self.place(at);
        let parts = [&from.light[..], &from.colour[0], &from.colour[1]];
        for ((plane, part), size) in self.planes.iter_mut().zip(parts).zip([16, 8, 8]) {
            for (row, line) in part.chunks_exact(size).enumerate() {
                let to = (y * size + row) * plane.stride + x * size;
                plane.data[to..to + size].copy_from_slice(line);
            }
        }
    }

    fn neighbour(&self, at: usize, block: usize, dx: isize, dy: isize) -> Neighbour<'_> {
        // The luma blocks are two by two, the chroma ones on their own.
        let (mb, block) = if block < 4 {
            let (x, y) = ((block % 2) as isize + dx, (block / 2) as isize + dy);
            let mb = if x >= 0 && y >= 0 { at } else { self.near(at, x.div_euclid(2), y.div_euclid(2))? };
            (mb, (y.rem_euclid(2) * 2 + x.rem_euclid(2)) as usize)
        } else {
            (self.near(at, dx, dy)?, block)
        };
        (self.moved[mb].sort == Sort::Intra).then(|| (self.intra[mb].quant, &self.intra[mb].blocks[block]))
    }

    /// The coefficients, and the finished pixels.
    fn texture(&mut self, bits: &mut Bits, at: usize, head: &Head) -> Option<()> {
        let blocks = Blocks { layer: self.layer, vop: self.vop };
        if head.intra {
            self.intra[at].quant = head.quant;
        }
        for block in 0..6 {
            let coded = head.pattern & 32 >> block != 0;
            let light = block < 4;
            if head.intra {
                let first = match head.dc {
                    _ if !head.own_dc => None,
                    Some(all) => Some(all[block]),
                    None => Some(dc(bits, light)?),
                };
                let near = [(-1, 0), (-1, -1), (0, -1)].map(|(dx, dy)| self.neighbour(at, block, dx, dy));
                let (values, edges) = blocks.intra(bits, head.quant, light, first, coded, head.predict, near)?;
                self.intra[at].blocks[block] = edges;
                self.add(at, block, head.field_dct, true, &idct(&values));
            } else if coded {
                let values = blocks.inter(bits, head.quant)?;
                self.add(at, block, head.field_dct, false, &idct(&values));
            }
        }
        Some(())
    }

    fn add(&mut self, at: usize, block: usize, field_dct: bool, intra: bool, samples: &[i32; 64]) {
        let (x, y) = self.place(at);
        let plane = &mut self.planes[block.saturating_sub(3)];
        let stride = plane.stride;
        let (start, step) = match block {
            0..4 if field_dct => (y * 16 * stride + x * 16 + block % 2 * 8 + block / 2 * stride, stride * 2),
            0..4 => ((y * 16 + block / 2 * 8) * stride + x * 16 + block % 2 * 8, stride),
            _ => (y * 8 * stride + x * 8, stride),
        };
        for (row, line) in samples.chunks_exact(8).enumerate() {
            let to = start + row * step;
            for (pixel, &value) in plane.data[to..to + 8].iter_mut().zip(line) {
                let base = if intra { 0 } else { i32::from(*pixel) };
                *pixel = (base + value).clamp(0, 255) as u8;
            }
        }
    }

    /// A packet partitioned by content: first the motion and the types, then the patterns, and last
    /// the coefficients (6.2.5.3 and 6.2.5.4).
    fn parts(&mut self, bits: &mut Bits, from: usize) -> Option<()> {
        let still = self.vop.kind != Kind::I;
        let (size, marker) = if still { MOTION_MARKER } else { DC_MARKER };
        let mut heads: Vec<(Option<u8>, Head)> = Vec::new();
        while bits.peek(size) != marker {
            let at = from + heads.len();
            if at >= self.moved.len() || bits.overrun() {
                return None;
            }
            let Some((sort, colour)) = self.sort(bits)? else {
                self.unchanged(at)?;
                heads.push((None, Head::default()));
                continue;
            };
            let intra = sort >= INTRA;
            let mut head = Head { intra, pattern: colour, own_dc: self.quant < self.vop.dc_limit, ..Head::default() };
            if intra {
                self.begin(at, Sort::Intra);
                if !still {
                    self.first_part(bits, sort, &mut head)?;
                }
            } else if self.vop.kind == Kind::S && sort != FOUR && bits.flag() {
                self.follow(at)?;
            } else {
                let shape = self.vectors(bits, at, sort == FOUR, false)?;
                self.store(at, &self.fetch(0, at, shape)?);
            }
            heads.push((Some(sort), head));
        }
        bits.skip(size);
        for (sort, head) in heads.iter_mut() {
            let Some(sort) = *sort else { continue };
            head.predict = head.intra && bits.flag();
            head.pattern |= (TABLES.light.read(bits)? ^ if head.intra { 0 } else { 15 }) << 2;
            if still {
                head.own_dc = self.quant < self.vop.dc_limit;
                self.first_part(bits, sort, head)?;
            }
        }
        for (n, (sort, head)) in heads.iter().enumerate() {
            if sort.is_some() {
                self.texture(bits, from + n, head)?;
            }
            if bits.overrun() {
                return None;
            }
        }
        Some(())
    }

    /// The quantization and the DC, which are together.
    fn first_part(&mut self, bits: &mut Bits, sort: u8, head: &mut Head) -> Option<()> {
        if matches!(sort, INTER_QUANT | INTRA_QUANT) {
            self.change_quant(bits);
        }
        head.quant = self.quant;
        if head.intra && head.own_dc {
            let mut all = [0; 6];
            for (block, value) in all.iter_mut().enumerate() {
                *value = dc(bits, block < 4)?;
            }
            head.dc = Some(all);
        }
        Some(())
    }
}
