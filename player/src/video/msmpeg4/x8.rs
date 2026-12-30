//! The other kind of pictures without motion in WMV8: each block is predicted from its
//! neighbors in twelve directions, and the edges between the blocks are smoothed. From
//! Microsoft's patent (US 7 263 232). The lengths of the code words are from MultimediaWiki
//! ("XINTRA8"). What the patent leaves open, or what is different in real files, is measured
//! against FFmpeg and is in `docs/ide.md`.
use super::eight::whole;
use crate::video::Plane;
use crate::video::mpeg2::bits::Bits;
use crate::video::vc1::tables::{SCAN_8X8, SCAN_INTRA};
use crate::video::vc1::vlc::Vlc;
use std::sync::LazyLock;

/// There are this many code words for the DC with and without more values after it.
const MEANS: usize = 17;
/// Quantizations above this have tables of their own.
const FINE: i32 = 12;
/// The neighbors' pixels: the corner, eight to the left, and eight more beside them.
type Left = [i32; 17];
/// Sixteen pixels above, and the row above them.
type Above = [i32; 32];

/// The directions that a neighbor can hint at.
const FROM_ABOVE: usize = 4;
const FROM_LEFT: usize = 8;

/// The direction the code word stands for, when the neighbors give no hint, hint at the row
/// above or at the column to the left.
const WAYS: [[u8; 12]; 3] = [
    [0, 8, 4, 10, 11, 2, 6, 9, 1, 3, 5, 7],
    [4, 0, 8, 11, 10, 3, 5, 2, 6, 9, 1, 7],
    [8, 0, 4, 10, 11, 1, 7, 2, 6, 9, 3, 5],
];

/// The vertical and the horizontal order for the directions that have them.
const SCANS: [&[u8; 64]; 3] = [&SCAN_8X8[0], &SCAN_INTRA[1], &SCAN_INTRA[2]];
const SCAN_OF: [u8; 12] = [0, 2, 0, 1, 1, 1, 0, 2, 2, 0, 1, 2];

/// The prediction follows the edges, so the DC slopes away from them.
#[derive(Clone, Copy)]
enum Slope {
    None,
    Across,
    Down,
    Both,
}

const SLOPES: [Slope; 12] = {
    use Slope::{Across, Both, Down, None};
    [Both, None, None, Down, Down, Both, Both, Both, Across, Across, Across, Down]
};
const ONE_WAY: [(usize, i32); 4] = [(1, 6269), (3, 708), (5, 172), (7, 73)];

/// How much the row above weighs in each pixel when the whole edge is smoothed out (table 2).
#[rustfmt::skip]
const ABOVE: [i32; 64] = [
    640, 669, 708, 748, 792, 760, 808, 772,
    480, 537, 598, 661, 719, 707, 768, 745,
    354, 416, 488, 564, 634, 642, 716, 706,
    257, 316, 388, 469, 543, 571, 655, 660,
    198, 250, 317, 395, 469, 507, 597, 616,
    161, 206, 266, 340, 411, 455, 548, 576,
    122, 159, 211, 276, 341, 389, 483, 520,
    110, 144, 193, 254, 317, 366, 458, 499,
];
/// And the column to the left (table 3).
#[rustfmt::skip]
const LEFT: [i32; 64] = [
    640, 480, 354, 257, 198, 143, 101, 72,
    669, 537, 416, 316, 250, 185, 134, 97,
    708, 598, 488, 388, 317, 241, 179, 132,
    748, 661, 564, 469, 395, 311, 238, 180,
    792, 719, 634, 543, 469, 380, 299, 231,
    855, 788, 710, 623, 548, 455, 366, 288,
    972, 914, 842, 758, 682, 584, 483, 390,
    1172, 1107, 1028, 932, 846, 731, 611, 499,
];
/// How much of the average's step each frequency takes back when both edges are used.
#[rustfmt::skip]
const SLOPE: [i32; 64] = [
    0, 3811, 487, 506, 135, 173, 61, 42,
    3811, -1084, -135, -135, -42, -61, 0, 0,
    487, -135, 0, 0, 0, 0, 0, 0,
    506, -135, 0, 0, 0, 0, 0, 0,
    135, -42, 0, 0, -42, 0, 0, 0,
    173, -61, 0, 0, 0, 0, 0, 0,
    61, 0, 0, 0, 0, 0, 0, 0,
    42, 0, 0, 0, 0, 0, 0, 0,
];
/// How much coarser the coefficients are at each position, in 256ths.
#[rustfmt::skip]
const LEVELS: [i32; 64] = [
    256, 256, 256, 256, 256, 256, 259, 262,
    265, 269, 272, 275, 278, 282, 285, 288,
    292, 295, 299, 303, 306, 310, 314, 317,
    321, 325, 329, 333, 337, 341, 345, 349,
    353, 358, 362, 366, 371, 375, 379, 384,
    389, 393, 398, 403, 408, 413, 417, 422,
    428, 433, 438, 443, 448, 454, 459, 465,
    470, 476, 482, 488, 493, 499, 505, 511,
];
/// The lengths of the code words for the direction, one digit each. First for fine
/// quantization, then for coarse.
const ORIENT: [&[&str]; 2] = [
    &["133446566666", "555224534455", "223336656666", "344225545555"],
    &["223336566666", "123557677777"],
];
/// The lengths of the code words for the DC, one digit each. First for fine quantization, then
/// for coarse.
const MEAN: [&[&str]; 2] = [
    &[
        "5455556688ddddddd22345689ddddddddd",
        "43344343445699ddd66679789dddcc9ccc",
        "433444446677ccccc43456678cccccccbb",
        "423333446678eeeed9788ddddddddddddd",
        "7777777777777777712777777777777777",
        "5456667676878dddd313789ddddddddddc",
        "42334456778eea9ee435688eeeeeeeeeed",
        "666776667889aeeee1245678eeeeeeeedd",
    ],
    &[
        "5445545577ccccccc32345578ccccccccc",
        "33344344677bbbbbb64556577b7bbbbbaa",
        "77676788ddddddddc123568ccccccccccc",
        "43344333557bbbbbb57667777bbb7bbbaa",
        "8777989eeeeeeeedd2134679dddddddddd",
        "7766666666666666666666666661666666",
        "5455656688ddddddd22345589ddddddddd",
        "7777777777777777712777777777777777",
    ],
];
/// The lengths of the code words for the luma coefficients, one digit each. First for fine
/// quantization, then for coarse.
const REST: [&[&str]; 2] = [
    &[
        "3445676889a999fb4567575345555667888889a67888babf7eee6aeee7e89babe8aeeeeee69be",
        "234566788899bbbb356746489a9aacaaaabcaccffffeeebb8ace4678a68baebceeeeeeeee6bba",
        "34567888a9aagaag3568354799999aaaaaa9abgababagbff79ff3466857ffffbfbbbfffff5b88",
        "234455666677888946796876666677777777889bafffff788c9f79fff8b678879bbfffeee8eee",
        "245667788899aaec356746556667787888889aa7899ab99a78cc46889689aabab99bbeebe699a",
        "23455667778889a935785765677788788888899bccfdff898a9d5799f7b88898bcdffffff7ebb",
        "34455667888999bc3567465456677777788898a789b9ac9f67ff579bf6989aabf89fffeee5a9e",
        "24567788999affff3567464889a9a9aafabbfaf9bffbbfbf7aff35779579bfeee99eeeeee5b8a",
    ],
    &[
        "34555567678778894667586445666677777777777999b96857997aeee7a78987e77aaeeae698e",
        "2455677789999fab35674546778878989999abb99bfaffff68ff478bf58baffff9feeeeee5eee",
        "34456767998f9fff357746544566667878a89aa67998a9ff79ff58eee699aaeee8eeaee9e689e",
        "3455667766779978569767733556667788887677689eee7978ee8eddd8d67967d77dddddd8d9d",
        "245566777899aaaf3567466456667777888888a7899aacac68ff69fff7caafcbf89fcfffe6cbe",
        "34455678b9babfff4567576345555667888789b57887a99f7fff7bfee7e9aa9ee8beeee9e79ee",
        "34455556757d7d7d4677575667677d77ddc77cc7cccccc5645c75cccc6c6ccccc6ccccccc5c7c",
        "34566888bfffffff467958823555668898789bf5789899ff8aff8ffff9f89ffff9fffffae79ee",
    ],
];
/// The lengths of the code words for the coefficients in chroma and the diagonal blocks, one
/// digit each. First for fine quantization, then for coarse.
const STEEP: [&[&str]; 2] = [
    &[
        "234567779888aaaa479a677445556666777777789aeeeeae9eee8eeeeae7889eeeeeeeeeddddd",
        "35766888ee7eeeee68e8eee235444677778766668e888eee8eeeddddddd6ddddd7ddddddddddd",
        "233455667778889a46896985666777777777778ggfcfff8a9cff8ffff9f788bcfffffffff9fff",
        "23455667788999aa3577475677788888898889babfafff9b7cff578ab7a88aacfbfffffff7ecc",
        "34456667678889984566465566666667777778b778999a9a68ff479ff6a788a9f9aaafeee59ee",
        "24556678889b8abf3567465678787878899999b9abfabbab68ff45779688abfafaaffeeee5ab9",
        "2456689aa9ffafaf45885983345667778898af9669a88aff9fff8ffff9f9fffffaaffffff8eee",
        "4bbbbbbbbbbbbbbbbaaaaaa12a44aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    ],
    &[
        "346676f8f9f9fffe569977923445687678e7779569899eee8eeeeeeeeee9eeeeee9e9eeee9eee",
        "3445666678888eaa4567565455666667887777877888ea9e59ee58eee687898ee89eeee9e589e",
        "45ccccccccccbbbbbbbbbbb12555bbbbbbbbbbb5bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        "88888888888888888888888187777777777777777777777777777777777777777777777777777",
        "99999999999999999999998218888888888888888888888888888888888888888888888888888",
        "aaaaaaaaaaaaaaaaaaaa999139929999999999999999999999999999999999999999999999999",
        "245566788899a9af35664755777877888888898889faaafa69ff46afe68eaeeee8aaeeeee5aee",
        "345568767d88ddd845766763554666586666887577d78ddd77dd8dddd8d78dddd8ddddd8c6ccc",
    ],
];

static CODES: LazyLock<[[Vec<Vlc>; 2]; 4]> =
    LazyLock::new(|| [&ORIENT, &MEAN, &REST, &STEEP].map(|sorts| sorts.each_ref().map(|tables| tables.iter().map(|t| packed(t)).collect())));

/// Each code word is the first free one of its length.
fn packed(lengths: &str) -> Vlc {
    const LONGEST: u32 = 16;
    let mut free = vec![(0u32, 1u32 << LONGEST)];
    let codes: Vec<_> = lengths
        .bytes()
        .map(|digit| {
            let length = char::from(digit).to_digit(17).unwrap();
            let size = 1 << (LONGEST - length);
            let fits = |&(from, to): &(u32, u32)| from.next_multiple_of(size) + size <= to;
            let at = free.iter().position(fits).unwrap();
            let (from, to) = free.remove(at);
            let start = from.next_multiple_of(size);
            free.splice(at..at, [(from, start), (start + size, to)].into_iter().filter(|(a, b)| a < b));
            (start >> (LONGEST - length), length as u8)
        })
        .collect();
    Vlc::new(&codes)
}

/// What a code word is used for. Each kind chooses its table the first time.
#[derive(Clone, Copy)]
enum Use {
    Way,
    /// The DC when a neighbor is empty, when none is, and in chroma.
    Alone,
    Crowded,
    Colour,
    /// The coefficients: the first, the rest, those in diagonal blocks and those in chroma.
    First,
    Rest,
    Steep,
    ColourRest,
}

struct Work<'a> {
    planes: &'a mut [Plane; 3],
    /// The width in blocks.
    wide: usize,
    quant: i32,
    /// The edges between the blocks are smoothed.
    smooth: bool,
    /// The coefficients get coarser the further back they are.
    uneven: bool,
    tables: [Option<&'static Vlc>; 8],
    /// The direction the block hints to its neighbors, and how many values it had.
    seen: Vec<(u8, u8)>,
}

/// Reads everything after the picture header. Gives false when something is missing.
pub fn decode(bits: &mut Bits, quant: i32, smooth: bool, (wide, high): (usize, usize), planes: &mut [Plane; 3]) -> bool {
    let uneven = bits.flag();
    let mut work = Work { planes, wide: 2 * wide, quant, smooth, uneven, tables: [None; 8], seen: vec![(0, 0); 4 * wide * high] };
    (0..2 * high).all(|y| {
        (0..2 * wide).all(|x| {
            let whole = work.light(bits, x, y).is_some() && (x & y & 1 == 0 || (1..3).all(|plane| work.colour(bits, plane, x / 2, y / 2).is_some()));
            whole && !bits.overrun()
        })
    })
}

/// A block before it is read: the neighbors' pixels and how much they differ.
struct Near {
    left: Left,
    above: Above,
    range: i32,
}

impl Work<'_> {
    fn read(&mut self, bits: &mut Bits, what: Use) -> Option<usize> {
        let coarse = usize::from(self.quant > FINE);
        let (sort, choice) = match what {
            Use::Way => (0, 2 - coarse as u32),
            Use::Alone | Use::Crowded | Use::Colour => (1, 3),
            Use::First | Use::Rest => (2, 3),
            Use::Steep | Use::ColourRest => (3, 3),
        };
        self.tables[what as usize].get_or_insert_with(|| &CODES[sort][coarse][bits.take(choice) as usize]).read(bits)
    }

    fn near(&self, plane: usize, x: usize, y: usize) -> Near {
        let Plane { data, stride } = &self.planes[plane];
        let start = 8 * y * stride + 8 * x;
        let pixel = |at: usize| i32::from(data[at]);
        let (mut left, mut above): (Left, Above) = ([128; 17], [128; 32]);
        if x > 0 {
            (0..16).for_each(|n| left[n + 1] = pixel(start + n % 8 * stride - 1 - n / 8));
        }
        if y > 0 {
            (0..32).for_each(|n| above[n] = pixel((8 * y - 1 - n / 16) * stride + (8 * x + n % 16).min(stride - 1)));
        }
        // The edge that does not exist is the average of the other one.
        match (x, y) {
            (0, 0) => {}
            (0, _) => left = [(above[..8].iter().sum::<i32>() + 4) >> 3; 17],
            (_, 0) => {
                left[0] = (left[1..9].iter().sum::<i32>() + 4) >> 3;
                above = [left[0]; 32];
            }
            _ => left[0] = pixel(start - stride - 1),
        }
        let edge = || left[1..9].iter().chain(&above[..8]);
        let range = edge().max().unwrap() - edge().min().unwrap();
        Near { left, above, range }
    }

    /// The direction the neighbors hint at.
    fn hint(&self, x: usize, y: usize) -> usize {
        let at = y * self.wide + x;
        match (x, y) {
            (0, 0) => return 0,
            (_, 0) => return FROM_LEFT,
            (0, _) => return FROM_ABOVE,
            _ => {}
        }
        let [left, above, corner] = [at - 1, at - self.wide, at - self.wide - 1].map(|n| usize::from(self.seen[n].0));
        match (left, above) {
            _ if left == above => left,
            (FROM_LEFT, _) => FROM_LEFT,
            (0, FROM_ABOVE) => FROM_ABOVE,
            (FROM_ABOVE, FROM_LEFT) if corner == FROM_ABOVE || self.quant > FINE => FROM_LEFT,
            (FROM_ABOVE, FROM_LEFT) if corner == FROM_LEFT => FROM_ABOVE,
            _ => 0,
        }
    }

    /// How many values the block is expected to have.
    fn expected(&self, x: usize, y: usize) -> u8 {
        let at = y * self.wide + x;
        let count = |back: usize| self.seen[at - back].1;
        match (x, y) {
            (0, 0) => 16,
            (_, 0) => count(1),
            (0, _) => count(self.wide),
            // The patent always counts the corner, but in the files it is only like this.
            _ if x & y != 0 => count(1).min(count(self.wide)).min(count(self.wide + 1)),
            _ => count(1).min(count(self.wide)),
        }
    }

    fn light(&mut self, bits: &mut Bits, x: usize, y: usize) -> Option<()> {
        let near = self.near(0, x, y);
        let (range, quant) = (near.range, self.quant);
        let inside = x > 0 && y > 0;
        let hint = self.hint(x, y);
        let calm = range < 3 || range < 2 * quant;
        let mut code = 0;
        let way = if !calm {
            code = self.read(bits, Use::Way)?;
            usize::from(WAYS[hint / 4][code])
        } else if range < quant.max(3) || !inside {
            0
        } else {
            [0, 11, 10][hint / 4]
        };
        let expected = self.expected(x, y);
        let mean = self.read(bits, if expected == 0 { Use::Alone } else { Use::Crowded })?;
        let uneven = self.uneven && !calm && !matches!(way, 0 | FROM_ABOVE | FROM_LEFT);
        let steep = code > 4;
        let which = |count: u8| if steep { Use::Steep } else if count < expected { Use::First } else { Use::Rest };
        let count = self.block(bits, 0, (x, y), &near, way, mean, uneven, which)?;
        self.seen[y * self.wide + x] = (if matches!(way, FROM_ABOVE | FROM_LEFT) { way as u8 } else { 0 }, count);
        Some(())
    }

    fn colour(&mut self, bits: &mut Bits, plane: usize, x: usize, y: usize) -> Option<()> {
        let near = self.near(plane, x, y);
        let way = match (x, y) {
            _ if near.range < self.step(plane).max(3) => 0,
            (0, _) => FROM_ABOVE,
            (_, 0) => FROM_LEFT,
            _ => self.seen[2 * y * self.wide + 2 * x].0.into(),
        };
        let mean = self.read(bits, Use::Colour)?;
        self.block(bits, plane, (x, y), &near, way, mean, self.uneven, |_| Use::ColourRest).map(|_| ())
    }

    /// What one step in the DC is worth.
    fn step(&self, plane: usize) -> i32 {
        if plane == 0 { self.quant } else { (9 * self.quant + 3) >> 3 }
    }

    /// What is the same for luma and chroma. Gives the number of values.
    #[allow(clippy::too_many_arguments)]
    fn block(
        &mut self, bits: &mut Bits, plane: usize, (x, y): (usize, usize), near: &Near, way: usize, mean: usize, uneven: bool, which: impl Fn(u8) -> Use,
    ) -> Option<u8> {
        let mut level = signed(bits, &SMALL[mean % MEANS]);
        let mut values = [0i32; 64];
        let mut count = 0;
        if mean < MEANS {
            let scan = SCANS[usize::from(SCAN_OF[way])];
            let mut place = 0;
            loop {
                let c = Coefficient::read(self.read(bits, which(count + 1))?, bits);
                place += c.run + 1;
                let size = (2 * c.level.abs() + 1) * self.quant - (self.quant & 1 ^ 1);
                let value = size * c.level.signum();
                let at = usize::from(*scan.get(place)?);
                values[at] = if uneven { (value * LEVELS[place]) >> 8 } else { value };
                count += 1;
                if c.last {
                    break;
                }
            }
        }
        let step = self.step(plane);
        let mut flat = false;
        let mut out = if near.range < 3 {
            let mut value = match (x, y) {
                (_, 0) => near.left[0],
                _ => (near.above[..10].iter().chain(&near.left[..9]).sum::<i32>() + 9) / 19,
            };
            // In a flat area the step is counted from zero, so that it does not drift.
            flat = count == 0 && level.abs() <= 1;
            if flat {
                level += (value * 8 * ((65536 + step / 2) / step) + 32768) >> 16;
                value = ((level * step + 4) >> 3).clamp(0, 255);
            }
            [value; 64]
        } else if way == 0 {
            smooth(near)
        } else {
            toward(way, near)
        };
        if !flat && (count > 0 || level != 0) {
            let all = level * step;
            if count == 0 && level.abs() == 1 {
                out.iter_mut().for_each(|v| *v = (*v + ((all + 4) >> 3)).clamp(0, 255));
            } else {
                values[0] = all;
                if level.abs() > 1 && (x, y) != (0, 0) {
                    lean(&mut values, all, SLOPES[way]);
                }
                out.iter_mut().zip(whole(&values)).for_each(|(v, more)| *v = (*v + more).clamp(0, 255));
            }
        }
        let Plane { data, stride } = &mut self.planes[plane];
        let start = 8 * y * *stride + 8 * x;
        for (line, row) in data[start..].chunks_mut(*stride).zip(out.chunks_exact(8)) {
            line.iter_mut().zip(row).for_each(|(pixel, &v)| *pixel = v as u8);
        }
        if !self.smooth {
            return Some(count);
        }
        let changed = flat || count > 0 || level != 0;
        if y > 0 && (changed || !matches!(way, 0 | FROM_ABOVE)) {
            soften(data, start, *stride, 1, self.quant);
        }
        if x > 0 && (changed || !matches!(way, 0 | FROM_LEFT)) {
            soften(data, start, 1, *stride, self.quant);
        }
        Some(count)
    }
}

/// The DC: the smallest value and how many more bits it has.
const SMALL: [(u8, u8); MEANS] = [
    (0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (5, 1), (7, 1), (9, 2), (13, 2), (17, 3), (25, 3), (33, 4), (49, 4), (65, 5), (97, 5), (129, 6), (193, 6),
];

fn signed(bits: &mut Bits, &(from, more): &(u8, u8)) -> i32 {
    let value = i32::from(from) + bits.take(more.into()) as i32;
    if value != 0 && bits.flag() { -value } else { value }
}

struct Coefficient {
    run: usize,
    level: i32,
    last: bool,
}

impl Coefficient {
    /// The code word and what follows it.
    fn read(code: usize, bits: &mut Bits) -> Self {
        /// Zeros, value and bits: to the zeros in the first ones and to the value in the rest.
        const RUNS: [(u8, u8, u8); 6] = [(16, 1, 3), (24, 1, 3), (4, 2, 2), (8, 2, 3), (32, 1, 5), (16, 2, 4)];
        const LEVELS: [(u8, u8, u8); 7] = [(0, 5, 2), (0, 9, 2), (0, 13, 2), (0, 17, 3), (0, 25, 3), (1, 4, 2), (1, 8, 3)];
        const LAST_RUNS: [(u8, u8, u8); 9] = [(16, 1, 2), (20, 1, 2), (24, 1, 2), (28, 1, 2), (32, 1, 4), (48, 1, 4), (4, 2, 2), (8, 2, 3), (16, 2, 4)];
        const LAST_LEVELS: [(u8, u8, u8); 5] = [(0, 5, 2), (0, 9, 3), (0, 17, 4), (1, 4, 2), (1, 8, 3)];
        let runs = |bits: &mut Bits, (run, level, more): (u8, u8, u8)| (usize::from(run) + bits.take(more.into()) as usize, i32::from(level));
        let levels = |bits: &mut Bits, (run, level, more): (u8, u8, u8)| (usize::from(run), i32::from(level) + bits.take(more.into()) as i32);
        let mut last = matches!(code, 23..46 | 59..=72 | 74);
        let (run, level) = match code {
            0..46 => match code % 23 {
                n @ 0..16 => (n, 1),
                n @ 16..20 => (n - 16, 2),
                n @ 20..22 => (n - 20, 3),
                _ => (0, 4),
            },
            46..52 => runs(bits, RUNS[code - 46]),
            52..59 => levels(bits, LEVELS[code - 52]),
            59..68 => runs(bits, LAST_RUNS[code - 59]),
            68..73 => levels(bits, LAST_LEVELS[code - 68]),
            73 | 74 => {
                let n = bits.take(5) as usize;
                let (sort, n) = (n & 3, n >> 2);
                match sort {
                    0 => (2, 3 + n as i32),
                    1 => (3 + n, 3),
                    2 => (3 + (n & 1), 4 + (n >> 1) as i32),
                    _ => (5 + (n & 3), 4 + (n >> 2) as i32),
                }
            }
            _ => {
                let level = 1 + bits.take(if code == 75 { 4 } else { 7 }) as i32;
                let run = bits.take(6) as usize;
                last = bits.flag();
                (run, level)
            }
        };
        Self { run, level: if bits.flag() { -level } else { level }, last }
    }
}

/// Takes back what the prediction already has of a step in the DC.
fn lean(values: &mut [i32; 64], mean: i32, slope: Slope) {
    let part = |share: i32| (share * mean + (1 << 15)) >> 16;
    match slope {
        Slope::None => {}
        Slope::Across => ONE_WAY.iter().for_each(|&(n, share)| values[n] -= part(share)),
        Slope::Down => ONE_WAY.iter().for_each(|&(n, share)| values[8 * n] -= part(share)),
        Slope::Both => values.iter_mut().zip(&SLOPE).for_each(|(v, &share)| *v -= share.signum() * part(share.abs())),
    }
}

/// Both edges, where the nearest pixels weigh the most.
fn smooth(near: &Near) -> [i32; 64] {
    let sum = |edge: &[i32], n: usize, most: usize| {
        let mut sums = [0; 2];
        for (k, v) in edge.iter().enumerate().take(most) {
            let apart = k.abs_diff(n);
            sums[apart & 1] += v << (4 - (apart >> 1));
        }
        sums[0] + ((sums[1] * 181 + 128) >> 8)
    };
    let above: [i32; 8] = std::array::from_fn(|n| sum(&near.above, n, if n < 4 { 8 } else { (4 + n).next_multiple_of(2) }));
    let left: [i32; 8] = std::array::from_fn(|n| sum(&near.left[1..], n, 8));
    std::array::from_fn(|n| (above[n % 8] * ABOVE[n] + left[n / 8] * LEFT[n] + (1 << 15)) >> 16)
}

/// Straight in one direction. Numbers ten and eleven go from one edge to the other.
fn toward(way: usize, Near { left, above, .. }: &Near) -> [i32; 64] {
    std::array::from_fn(|n| {
        let (y, x) = (n / 8, n % 8);
        match way {
            1 => above[(2 * y + x + 2).min(15)],
            2 => above[y + x + 1],
            3 => above[y.div_ceil(2) + x],
            FROM_ABOVE => (above[x] + above[x + 16] + 1) >> 1,
            5 if 2 * x >= y => above[x - y.div_ceil(2)],
            5 => left[y - 1 - 2 * x],
            6 if x > y => above[x - y - 1],
            6 => left[y - x],
            7 if x > 2 * y + 1 => (above[x - 2 * y - 2] + above[x - 2 * y - 1] + 1) >> 1,
            7 if x == 2 * y + 1 => (left[0] + above[0] + 1) >> 1,
            7 => left[y - x / 2],
            FROM_LEFT => (left[y + 1] + left[y + 9] + 1) >> 1,
            9 => left[(y + x + 2).min(8)],
            10 => (left[y + 1] * (8 - x as i32) + above[x] * x as i32 + 4) >> 3,
            _ => (left[y + 1] * y as i32 + above[x] * (8 - y as i32) + 4) >> 3,
        }
    })
}

/// Smooths an edge of eight pixels. `start` is the first one after the edge, `across` the step
/// over it and `along` the step along it.
fn soften(data: &mut [u8], start: usize, across: usize, along: usize, quant: i32) {
    for n in 0..8 {
        let first = start + n * along - 5 * across;
        let v: [i32; 10] = std::array::from_fn(|k| data[first + k * across].into());
        let even = v.windows(2).filter(|w| (w[0] - w[1]).abs() <= (quant + 10) >> 3).count() >= 6;
        let inner = &v[1..9];
        if even && inner.iter().max().unwrap() - inner.iter().min().unwrap() < 2 * quant {
            let [a, b, c, d, e, f] = [v[2], v[3], v[4], v[5], v[6], v[7]];
            let new = [4 * a + 3 * b + f, 3 * a + 3 * c + 2 * f, 3 * f + 3 * d + 2 * a, 4 * f + 3 * e + a];
            new.iter().enumerate().for_each(|(k, sum)| data[first + (3 + k) * across] = ((sum + 4) >> 3) as u8);
            continue;
        }
        let bend = |k: usize| (2 * v[k] - 5 * v[k + 1] + 5 * v[k + 2] - 2 * v[k + 3] + 4) >> 3;
        let (here, before, after) = (bend(3), bend(1).abs(), bend(5).abs());
        if here.abs() < quant {
            let much = 5 * (here.abs() - here.abs().min(before).min(after)) / 8;
            let half = (v[4] - v[5]) / 2;
            let move_by = (if here > 0 { -much } else { much }).clamp(half.min(0), half.max(0));
            data[first + 4 * across] = (v[4] - move_by) as u8;
            data[first + 5 * across] = (v[5] + move_by) as u8;
        }
    }
}
