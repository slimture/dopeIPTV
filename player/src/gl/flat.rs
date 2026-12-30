//! The picture finished for the screen, computed by the CPU itself. Without a GPU it is the CPU that
//! draws anyway, and then this is much cheaper than letting OpenGL do it pixel by pixel.
//!
//! The values are computed with fourteen bits in sixteen, so that a row fits in few registers. The code
//! is written so that the compiler vectorizes it, and the results are the same on all CPUs.
use super::curves::Curves;
use crate::draw::view::{Place, Tone};
use crate::video::budget;
use crate::video::lanes::{Lanes, Path, Work};
use crate::video::light::{Placing, Recipe};
use crate::video::{Picture, Samples};

/// White: 255 times 64, so that the 64 steps of the dithering fit between two colors.
pub(super) const WHITE: f32 = 16320.0;
/// The sum of the weights.
const WHOLE: i32 = 1 << 14;

/// Which pixels in the plane a pixel on the screen covers, in one direction, and how much of each.
#[derive(Default)]
struct Axis {
    taps: usize,
    first: Vec<usize>,
    weights: Vec<i16>,
    /// Every pixel on the screen is exactly one in the plane.
    same: bool,
    /// More pixels on the screen than in the plane.
    larger: bool,
}

impl Axis {
    /// `count` pixels on the screen. The first ends up at `from` in the plane, which has `size`,
    /// and `apart` is the distance between them. The mean over at least one whole pixel is also linear
    /// blending, so the same calculation applies in both directions.
    fn new(count: usize, size: usize, from: f64, apart: f64) -> Self {
        if size == 0 {
            return Self::default();
        }
        let width = apart.max(1.0);
        let taps = (width.ceil() as usize + 1).min(size);
        let (mut first, mut weights) = (Vec::with_capacity(count), Vec::with_capacity(count * taps));
        for n in 0..count {
            let middle = from + n as f64 * apart;
            let (low, high) = (middle - width / 2.0, middle + width / 2.0);
            // Outside the edge the outermost pixel applies.
            let start = (low.floor().max(0.0) as usize).min(size - taps);
            let mut whole = vec![0.0; taps];
            let mut at = low.floor();
            while at < high {
                let share = (high.min(at + 1.0) - low.max(at)).max(0.0) / width;
                let place = (at.clamp(0.0, size as f64 - 1.0) as usize).clamp(start, start + taps - 1);
                whole[place - start] += share;
                at += 1.0;
            }
            let mut exact: Vec<i32> = whole.iter().map(|w| (w * f64::from(WHOLE)).round() as i32).collect();
            // The rounding is put on the heaviest one, so that the sum is always whole.
            let rest = WHOLE - exact.iter().sum::<i32>();
            if let Some(most) = exact.iter_mut().max() {
                *most += rest;
            }
            first.push(start);
            weights.extend(exact.into_iter().map(|w| w as i16));
        }
        let mut axis = Self { taps, first, weights, same: false, larger: apart < 1.0 };
        axis.same = count == size && (0..count).all(|n| axis.only(n) == Some(n));
        axis
    }

    fn of(&self, n: usize) -> (usize, &[i16]) {
        (self.first[n], &self.weights[n * self.taps..][..self.taps])
    }

    /// The only pixel that counts, if there is just one.
    fn only(&self, n: usize) -> Option<usize> {
        let (first, weights) = self.of(n);
        weights.iter().position(|&w| i32::from(w) == WHOLE).map(|at| first + at)
    }
}

/// `a` times `b` in parts of 32768, rounded. Like `Lanes::scale`.
#[inline(always)]
fn part(a: i16, b: i16) -> i16 {
    ((i32::from(a) * i32::from(b) + (1 << 14)) >> 15) as i16
}

/// A pixel in a plane, or in a row that has already been converted.
trait Sample: Copy {
    fn number(self) -> i16;
}

macro_rules! samples {
    ($($kind:ty)*) => {$(
        impl Sample for $kind {
            #[inline(always)]
            fn number(self) -> i16 {
                self as i16
            }
        }
    )*};
}
samples!(u8 u16 i16);

/// The operations needed: on a whole register, or on one number at a time where that is not possible.
/// As in `Lanes`, they may only be used where the CPU is known.
trait Row: Copy {
    const N: usize;
    unsafe fn read(from: *const i16) -> Self;
    unsafe fn dots<S: Sample>(from: *const S) -> Self;
    unsafe fn write(self, to: *mut i16);
    fn all(value: i16) -> Self;
    fn plus(self, o: Self) -> Self;
    fn plus_full(self, o: Self) -> Self;
    fn minus(self, o: Self) -> Self;
    fn times(self, o: Self) -> Self;
    fn scale(self, o: Self) -> Self;
    fn or(self, o: Self) -> Self;
    /// From zero to `most`.
    fn within(self, most: i16) -> Self;
    /// Without the six lowest bits, and within a byte.
    fn shown(self) -> Self;
}

impl Row for i16 {
    const N: usize = 1;
    #[inline(always)]
    unsafe fn read(from: *const i16) -> Self {
        // SAFETY: promised by the caller.
        unsafe { *from }
    }
    #[inline(always)]
    unsafe fn dots<S: Sample>(from: *const S) -> Self {
        // SAFETY: as above.
        unsafe { (*from).number() }
    }
    #[inline(always)]
    unsafe fn write(self, to: *mut i16) {
        // SAFETY: as above.
        unsafe { *to = self }
    }
    #[inline(always)]
    fn all(value: i16) -> Self {
        value
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        self.wrapping_add(o)
    }
    #[inline(always)]
    fn plus_full(self, o: Self) -> Self {
        self.saturating_add(o)
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        self.wrapping_sub(o)
    }
    #[inline(always)]
    fn times(self, o: Self) -> Self {
        self.wrapping_mul(o)
    }
    #[inline(always)]
    fn scale(self, o: Self) -> Self {
        part(self, o)
    }
    #[inline(always)]
    fn or(self, o: Self) -> Self {
        self | o
    }
    #[inline(always)]
    fn within(self, most: i16) -> Self {
        self.clamp(0, most)
    }
    #[inline(always)]
    fn shown(self) -> Self {
        (self >> 6).clamp(0, 255)
    }
}

#[derive(Clone, Copy)]
struct Fast<V>(V);

impl<V: Lanes> Row for Fast<V> {
    const N: usize = V::N;
    #[inline(always)]
    unsafe fn read(from: *const i16) -> Self {
        // SAFETY: promised by the caller.
        Self(unsafe { V::read(from) })
    }
    #[inline(always)]
    unsafe fn dots<S: Sample>(from: *const S) -> Self {
        // SAFETY: as above.
        Self(unsafe { V::read_dots(from) })
    }
    #[inline(always)]
    unsafe fn write(self, to: *mut i16) {
        // SAFETY: as above.
        unsafe { self.0.write(to) }
    }
    #[inline(always)]
    fn all(value: i16) -> Self {
        Self(V::all(value))
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        Self(self.0.plus(o.0))
    }
    #[inline(always)]
    fn plus_full(self, o: Self) -> Self {
        Self(self.0.plus_full(o.0))
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        Self(self.0.minus(o.0))
    }
    #[inline(always)]
    fn times(self, o: Self) -> Self {
        Self(self.0.times(o.0))
    }
    #[inline(always)]
    fn scale(self, o: Self) -> Self {
        Self(self.0.scale(o.0))
    }
    #[inline(always)]
    fn or(self, o: Self) -> Self {
        Self(self.0.or(o.0))
    }
    #[inline(always)]
    fn within(self, most: i16) -> Self {
        Self(self.0.within(V::all(0), V::all(most)))
    }
    #[inline(always)]
    fn shown(self) -> Self {
        Self(self.0.down::<6>().within(V::all(0), V::all(255)))
    }
}

/// `weight` parts of the row, `up` times as large. Added to `out`, or written there with `begin`.
#[inline(always)]
unsafe fn add<V: Row, S: Sample>(out: &mut [i16], row: &[S], weight: i16, up: i16, begin: bool) {
    let count = out.len().min(row.len());
    let whole = count / V::N * V::N;
    // SAFETY: whole registers fit in both, and the CPU supports `V`.
    unsafe {
        let (by, more) = (V::all(weight), V::all(up.wrapping_mul(2)));
        for n in (0..whole).step_by(V::N) {
            let to = out.as_mut_ptr().add(n);
            let one = V::dots(row.as_ptr().add(n)).times(more).scale(by);
            if begin { one.write(to) } else { V::read(to).plus(one).write(to) }
        }
    }
    for (o, s) in out[whole..count].iter_mut().zip(&row[whole..count]) {
        let one = part(s.number().wrapping_mul(up).wrapping_mul(2), weight);
        *o = if begin { one } else { o.wrapping_add(one) };
    }
}

/// The row in the width of the screen.
#[inline(always)]
unsafe fn across<V: Row>(out: &mut [i16], row: &[i16], axis: &Axis) {
    if axis.taps != 2 {
        for ((o, &first), weights) in out.iter_mut().zip(&axis.first).zip(axis.weights.chunks_exact(axis.taps)) {
            let all: i32 = row[first..first + axis.taps].iter().zip(weights).map(|(&v, &w)| i32::from(v) * i32::from(w)).sum();
            *o = ((all + (WHOLE >> 1)) >> 14) as i16;
        }
        return;
    }
    // Two neighbors: the one, and this much of the difference to the other.
    let last = row.len() - 2;
    let pair = |n: usize| -> [i16; 2] {
        let at = axis.first[n].min(last);
        [row[at], row[at + 1]]
    };
    let (runs, rest) = out.as_chunks_mut::<RUN>();
    let done = runs.len() * RUN;
    for (out, (first, weights)) in runs.iter_mut().zip(axis.first.as_chunks::<RUN>().0.iter().zip(axis.weights.as_chunks::<{ 2 * RUN }>().0)) {
        let (mut left, mut right, mut by) = ([0i16; RUN], [0i16; RUN], [0i16; RUN]);
        for n in 0..RUN {
            let at = first[n].min(last);
            // SAFETY: `at` is at most the second to last.
            (left[n], right[n]) = unsafe { (*row.get_unchecked(at), *row.get_unchecked(at + 1)) };
            by[n] = weights[2 * n + 1];
        }
        for n in (0..RUN).step_by(V::N) {
            // SAFETY: `N` is one, eight or sixteen, and the CPU supports `V`.
            unsafe {
                let [left, right, by] = [&left, &right, &by].map(|a| V::read(a.as_ptr().add(n)));
                left.plus(right.minus(left).times(V::all(2)).scale(by)).write(out.as_mut_ptr().add(n));
            }
        }
    }
    for (n, o) in rest.iter_mut().enumerate() {
        let [left, right] = pair(done + n);
        *o = left.wrapping_add(part(right.wrapping_sub(left).wrapping_mul(2), axis.weights[2 * (done + n) + 1]));
    }
}

/// From luma and two chroma components to red, green and blue, in integers.
#[derive(Clone, Copy, PartialEq, Debug)]
struct Colours {
    black: i16,
    light: i16,
    red: i16,
    green: [i16; 2],
    blue: i16,
}

impl Colours {
    /// `None` when the colors are not of the ordinary kind.
    fn new(recipe: &Recipe, bits: [u32; 3]) -> Option<Self> {
        let m = recipe.matrix.map(|row| row.map(|v| v as f32));
        let usual = m[0][..2] == [1.0, 0.0] && m[1][0] == 1.0 && m[2][0] == 1.0 && m[2][2] == 0.0;
        // What one step of fourteen bits gives.
        let unit = |n: usize| recipe.scale[n] / (1u32 << (14 - bits[n])) as f32 * WHITE;
        let zero = |n: usize| if recipe.scale[n] > 0.0 { recipe.black[n] / recipe.scale[n] * (1u32 << (14 - bits[n])) as f32 } else { 8192.0 };
        let fixed = |v: f32| (v.abs() < 32767.0).then_some(v.round() as i16);
        let chroma = |by: f64, n: usize| fixed(by as f32 * unit(n) * 8192.0);
        let m = recipe.matrix;
        (usual && (1..3).all(|n| (zero(n) - 8192.0).abs() < 0.5)).then_some(Self {
            black: fixed(zero(0))?,
            light: fixed(unit(0) * 16384.0)?,
            red: chroma(m[0][2], 2)?,
            green: [chroma(m[1][1], 1)?, chroma(m[1][2], 2)?],
            blue: chroma(m[2][1], 1)?,
        })
    }
}

/// How many pixels are computed at a time: whole registers, and the pattern repeats.
pub(super) const RUN: usize = 16;

/// `RUN` pixels, as blue and green and then red and coverage, or with red first.
#[inline(always)]
unsafe fn few<V: Row>(out: &mut [[u8; 4]; RUN], [y, u, v]: [&[i16; RUN]; 3], c: Colours, steps: &[i16; RUN], blue_first: bool) {
    let (mut low, mut high) = ([0i16; RUN], [0i16; RUN]);
    for n in (0..RUN).step_by(V::N) {
        // SAFETY: `N` is eight or sixteen, and the CPU supports `V`.
        unsafe {
            let read = |row: &[i16; RUN]| V::read(row.as_ptr().add(n));
            let light = read(y).minus(V::all(c.black)).times(V::all(2)).scale(V::all(c.light)).plus_full(read(steps));
            let [u, v] = [u, v].map(|row| read(row).minus(V::all(8192)).times(V::all(4)));
            let shown = |more: V| light.plus_full(more).shown();
            let green = shown(u.scale(V::all(c.green[0])).plus(v.scale(V::all(c.green[1]))));
            let (blue, red) = (shown(u.scale(V::all(c.blue))), shown(v.scale(V::all(c.red))));
            let (first, last) = if blue_first { (blue, red) } else { (red, blue) };
            first.or(green.times(V::all(256))).write(low.as_mut_ptr().add(n));
            last.or(V::all(-256)).write(high.as_mut_ptr().add(n));
        }
    }
    for n in 0..RUN {
        let ([a, b], [c, d]) = (low[n].to_le_bytes(), high[n].to_le_bytes());
        out[n] = [a, b, c, d];
    }
}

/// A finished row.
#[inline(always)]
unsafe fn mix<V: Row>(out: &mut [[u8; 4]], rows: [&[i16]; 3], c: Colours, curves: Option<&Curves>, steps: &[i16; RUN], blue_first: bool) {
    let (runs, rest) = out.as_chunks_mut::<RUN>();
    let [(y, y_rest), (u, u_rest), (v, v_rest)] = rows.map(|row| row.as_chunks::<RUN>());
    // SAFETY: promised by the caller.
    unsafe {
        for (((out, y), u), v) in runs.iter_mut().zip(y).zip(u).zip(v) {
            match curves {
                None => few::<V>(out, [y, u, v], c, steps, blue_first),
                Some(curves) => bent::<V>(out, [y, u, v], c, curves, steps, blue_first),
            }
        }
        if !rest.is_empty() {
            let full = |part: &[i16]| std::array::from_fn(|n| part.get(n).copied().unwrap_or(0));
            let mut last = [[0; 4]; RUN];
            let rows = [&full(y_rest), &full(u_rest), &full(v_rest)];
            match curves {
                None => few::<V>(&mut last, rows, c, steps, blue_first),
                Some(curves) => bent::<V>(&mut last, rows, c, curves, steps, blue_first),
            }
            rest.copy_from_slice(&last[..rest.len()]);
        }
    }
}

/// Like `few`, but with a conversion that is not linear on the way.
#[inline(always)]
unsafe fn bent<V: Row>(out: &mut [[u8; 4]; RUN], [y, u, v]: [&[i16; RUN]; 3], c: Colours, curves: &Curves, steps: &[i16; RUN], blue_first: bool) {
    let mut colours = [[0i16; RUN]; 3];
    for n in (0..RUN).step_by(V::N) {
        // SAFETY: as in `few`.
        unsafe {
            let read = |row: &[i16; RUN]| V::read(row.as_ptr().add(n));
            let light = read(y).minus(V::all(c.black)).times(V::all(2)).scale(V::all(c.light));
            let [u, v] = [u, v].map(|row| read(row).minus(V::all(8192)).times(V::all(4)));
            let green = u.scale(V::all(c.green[0])).plus(v.scale(V::all(c.green[1])));
            for (to, more) in colours.iter_mut().zip([v.scale(V::all(c.red)), green, u.scale(V::all(c.blue))]) {
                light.plus_full(more).within(WHITE as i16).write(to.as_mut_ptr().add(n));
            }
        }
    }
    curves.bend(&mut colours);
    if blue_first {
        colours.swap(0, 2);
    }
    let [first, green, last] = &colours;
    for n in 0..RUN {
        let shown = |v: i16| ((v + steps[n]) >> 6).min(255) as u8;
        out[n] = [shown(first[n]), shown(green[n]), shown(last[n]), 255];
    }
}

/// The pattern in src/gl.rs, `pattern`, in 64ths of a step.
fn steps(y: usize, on: bool) -> [i16; RUN] {
    std::array::from_fn(|x| {
        let a = x ^ y;
        let n = (a & 1) << 5 | (y & 1) << 4 | (a & 2) << 2 | (y & 2) << 1 | (a & 4) >> 1 | (y & 4) >> 2;
        if on { n as i16 } else { 32 }
    })
}

/// How a plane gets the size of the screen: the width, the height and how wide the plane is.
#[derive(Default)]
struct Scaled {
    across: Axis,
    down: Axis,
    size: usize,
}

/// The rows in a plane on their way to the size of the screen. Each thread has its own.
#[derive(Default)]
struct Lines {
    /// The row before it gets the width of the screen.
    tall: Vec<i16>,
    /// The finished row.
    row: Vec<i16>,
    /// Rows from the plane that already have the width of the screen, and which ones they are.
    kept: Vec<(usize, Vec<i16>)>,
}

impl Scaled {
    fn new((w, h): (usize, usize), size: (usize, usize), from: [f64; 2], apart: [f64; 2]) -> Self {
        let (across, down) = (Axis::new(w, size.0, from[0], apart[0]), Axis::new(h, size.1, from[1], apart[1]));
        Self { across, down, size: size.0 }
    }
}

impl Lines {
    /// Makes room for a new picture, `width` wide on the screen. What was saved from the previous one is
    /// not valid.
    fn ready(&mut self, plane: &Scaled, width: usize) {
        if self.row.len() != width || self.tall.len() != plane.size {
            // The middle is black and white, for a plane that is missing.
            *self = Self { tall: vec![0; plane.size], row: vec![8192; width], kept: Vec::new() };
        }
        self.kept.iter_mut().for_each(|k| k.0 = usize::MAX);
    }

    /// Row `n` on the screen, in `row`.
    ///
    /// # Safety
    /// The CPU must support `V`.
    #[inline(always)]
    unsafe fn line<V: Row, S: Sample>(&mut self, plane: &Scaled, data: &[S], stride: usize, up: i16, n: usize) {
        let (Self { tall, row, kept }, Scaled { across: wide, down, .. }) = (self, plane);
        let size = tall.len();
        if size == 0 {
            return; // Black and white.
        }
        let source = |y: usize| &data[y * stride..][..size];
        let (first, weights) = down.of(n);
        let used = || weights.iter().enumerate().filter(|w| *w.1 != 0).map(|(at, &weight)| (first + at, weight));
        if wide.same || !down.larger {
            // The rows are blended first, and the width is changed on what is left.
            let to = if wide.same { &mut *row } else { &mut *tall };
            for (n, (y, weight)) in used().enumerate() {
                // SAFETY: promised by the caller.
                unsafe { add::<V, S>(to, source(y), weight, up, n == 0) };
            }
            if !wide.same {
                // SAFETY: as above.
                unsafe { across::<V>(row, tall, wide) };
            }
            return;
        }
        // The same row is used several times, so it gets its width once.
        for (y, _) in used() {
            if kept.iter().any(|k| k.0 == y) {
                continue;
            }
            let at = kept.iter().position(|k| !(first..first + down.taps).contains(&k.0)).unwrap_or_else(|| {
                kept.push((usize::MAX, vec![0; row.len()]));
                kept.len() - 1
            });
            // SAFETY: as above.
            unsafe {
                add::<V, S>(tall, source(y), WHOLE as i16, up, true);
                across::<V>(&mut kept[at].1, tall, wide);
            }
            kept[at].0 = y;
        }
        for (n, (y, weight)) in used().enumerate() {
            let from = &kept.iter().find(|k| k.0 == y).expect("just made").1;
            // SAFETY: as above.
            unsafe { add::<V, i16>(row, from, weight, 1, n == 0) };
        }
    }
}

/// What determines how the picture is computed. If it is the same as last time, everything is already
/// computed.
type Shape = ([(usize, usize); 3], [i32; 4], [f32; 6], [[f32; 2]; 2]);

/// Computes pictures and owns the memory for them.
#[derive(Default)]
pub struct Flat {
    shape: Option<Shape>,
    planes: [Scaled; 3],
    lines: Vec<[Lines; 3]>,
    pixels: Vec<[u8; 4]>,
    /// The few rows that are being finished, when the picture comes in bands.
    band: Vec<[u8; 4]>,
    /// The latest picture came in bands, and the memory of `pixels` has been given back.
    banded: bool,
    /// The latest conversion that needed one.
    curves: Option<Curves>,
    /// Another path than the best one, and this many threads. For the tests.
    path: Option<Path>,
    threads: Option<usize>,
}

impl Flat {
    /// The picture in the size of the surface, with the first row last when `upwards`. `None` when
    /// OpenGL is needed: a rotated picture and Dolby Vision profile 5. The other profiles are shown without
    /// their curves here, because the CPU does not have time for them.
    ///
    /// The pixels are given to `put`, with the number of their first row. With `bands` they may come a few
    /// rows at a time, from the first to the last, and then the whole picture is never in memory here.
    /// Nothing is given before it is clear that all of it can be.
    #[allow(clippy::too_many_arguments)]
    pub fn paint(&mut self, picture: &Picture, recipe: &Recipe, tone: Option<Tone>, place: &Place, placing: &Placing, upwards: bool, blue_first: bool, bands: bool, put: &mut dyn FnMut(usize, &[[u8; 4]])) -> Option<()> {
        let format = &picture.format;
        let bits = [0, 1, 2].map(|n| format.bits(n).max(8));
        let map = place.map;
        let straight = map[1] == 0.0 && map[3] == 0.0 && map[0] > 0.0 && map[4] > 0.0;
        if picture.is_odd() || !straight || bits.iter().any(|&b| b > 14) {
            return None;
        }
        let colours = Colours::new(recipe, bits)?;
        let straight = recipe.plan.is_none() && tone.is_none();
        if !straight && !self.curves.as_ref().is_some_and(|c| c.fits(recipe, tone)) {
            self.curves = Some(Curves::new(recipe, tone));
        }
        let curves = self.curves.as_ref().filter(|_| !straight);
        let [w, h] = [place.area[2] as usize, place.area[3] as usize];
        let views = [0, 1, 2].map(|n| picture.plane(n));
        let shape = (views.map(|v| (v.width, v.height)), place.area, map, [placing.size1, placing.shift1]);
        if self.shape != Some(shape) {
            self.planes = std::array::from_fn(|n| {
                let (size, shift) = if n == 0 { (placing.size0, [0.0; 2]) } else { (placing.size1, placing.shift1) };
                let apart = [0, 1].map(|i| f64::from(map[4 * i]) / [w, h][i] as f64 * f64::from(size[i]));
                let from = [0, 1].map(|i| apart[i] / 2.0 + f64::from(map[2 + 3 * i] * size[i] + shift[i]));
                Scaled::new((w, h), shape.0[n], from, apart)
            });
            // Old contents are never visible, because every row is rewritten.
            self.pixels.resize(w * h, [0; 4]);
            self.banded = false;
            self.shape = Some(shape);
        }
        let threads = self.threads.unwrap_or_else(|| {
            let cost = if curves.is_some() { BENT } else { PLAIN };
            let cores = std::thread::available_parallelism().map_or(1, |n| n.get());
            (w * h * cost / ENOUGH).clamp(1, cores.min(MOST))
        });
        let threads = threads.min(h).max(1);
        self.lines.resize_with(threads, Default::default);
        for lines in &mut self.lines {
            (0..3).for_each(|n| lines[n].ready(&self.planes[n], w));
        }
        let rows = h.div_ceil(threads).max(1);
        let same = Same {
            planes: &self.planes,
            strides: views.map(|v| v.stride),
            up: bits.map(|b| 1 << (14 - b)),
            width: w,
            rows: h,
            colours,
            curves,
            dither: recipe.dither != 0.0 || tone.is_some(),
            upwards,
            blue_first,
        };
        let path = self.path.unwrap_or_else(Path::chosen);
        let samples = views.map(|v| v.samples);
        let one = |(first, (pixels, lines)): (usize, (&mut [[u8; 4]], &mut [Lines; 3]))| {
            match samples {
                [Samples::U8(y), Samples::U8(u), Samples::U8(v)] => path.run(Part { same: &same, lines, pixels, first, data: [y, u, v] }),
                [Samples::U16(y), Samples::U16(u), Samples::U16(v)] => path.run(Part { same: &same, lines, pixels, first, data: [y, u, v] }),
                _ => return false,
            }
            true
        };
        if bands && threads == 1 && w > 0 {
            if !self.banded {
                let bytes = size_of_val(&self.pixels[..]);
                // SAFETY: the memory is our own, zeros are valid pixels, and every one is written before
                // it is read.
                unsafe { budget::empty(self.pixels.as_mut_ptr().cast(), bytes) };
                self.banded = true;
            }
            self.band.resize(BAND.min(h) * w, [0; 4]);
            let lines = &mut self.lines[0];
            for first in (0..h).step_by(BAND) {
                let pixels = &mut self.band[..BAND.min(h - first) * w];
                // Only the first can fail, because the planes are the same.
                if !one((first, (pixels, lines))) {
                    return None;
                }
                put(first, pixels);
            }
            return Some(());
        }
        self.banded = false;
        let parts = self.pixels.chunks_mut((rows * w).max(1)).zip(&mut self.lines).enumerate().map(|(n, part)| (n * rows, part));
        let done = std::thread::scope(|scope| {
            let (mut own, mut others, mut started) = (None, Vec::new(), true);
            for part in parts {
                if part.0 == 0 {
                    own = Some(part);
                    continue;
                }
                match std::thread::Builder::new().name("dope-rita".into()).spawn_scoped(scope, || one(part)) {
                    Ok(thread) => others.push(thread),
                    // The computer is out of threads. OpenGL has to draw.
                    Err(_) => started = false,
                }
            }
            let own = own.is_none_or(one);
            others.into_iter().fold(own && started, |all, thread| thread.join().unwrap_or(false) && all)
        });
        if done {
            put(0, &self.pixels);
        }
        done.then_some(())
    }
}

/// How many rows are finished at a time. They stay in the processor's own cache until they are copied.
const BAND: usize = 32;
/// The maximum number of threads. More helps little, and the picture is being decoded at the same time.
const MOST: usize = 4;
/// What a pixel costs, in tenths of a nanosecond, measured on a Ryzen.
const PLAIN: usize = 24;
const BENT: usize = 140;
/// How much work a thread must have to be worth starting: three thousandths of a second.
const ENOUGH: usize = 30_000_000;

/// What is the same for all rows.
struct Same<'a> {
    planes: &'a [Scaled; 3],
    strides: [usize; 3],
    up: [i16; 3],
    width: usize,
    rows: usize,
    colours: Colours,
    curves: Option<&'a Curves>,
    dither: bool,
    upwards: bool,
    blue_first: bool,
}

/// A thread's part: whole rows in `pixels`, where the first is row `first`.
struct Part<'a, S> {
    same: &'a Same<'a>,
    lines: &'a mut [Lines; 3],
    pixels: &'a mut [[u8; 4]],
    first: usize,
    data: [&'a [S]; 3],
}

impl<S: Sample> Work for Part<'_, S> {
    type Out = ();

    fn plain(self) {
        // SAFETY: plain integers work on all CPUs.
        unsafe { self.all::<i16>() }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: promised by the caller.
        unsafe { self.all::<Fast<V>>() }
    }
}

impl<S: Sample> Part<'_, S> {
    #[inline(always)]
    unsafe fn all<V: Row>(self) {
        let Self { same, lines, pixels, first, data } = self;
        for (at, out) in pixels.chunks_exact_mut(same.width.max(1)).enumerate() {
            let at = first + at;
            let n = if same.upwards { same.rows - 1 - at } else { at };
            for plane in 0..3 {
                // SAFETY: promised by the caller.
                unsafe { lines[plane].line::<V, S>(&same.planes[plane], data[plane], same.strides[plane], same.up[plane], n) };
            }
            let [y, u, v] = &*lines;
            // SAFETY: as above.
            unsafe { mix::<V>(out, [&y.row, &u.row, &v.row], same.colours, same.curves, &steps(at, same.dither), same.blue_first) };
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::draw::view::{Subject, View};
    use crate::video::{Colour, Kind, Pixels, Plane, Sampling, Transfer, VideoFormat};

    fn picture(format: VideoFormat) -> Picture {
        let mut seed = 7u32;
        let mut next = move || {
            seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            seed >> 12
        };
        // Rows that are longer than the picture, and all values that fit.
        let size = |n: usize| format.plane(n);
        let pixels: Pixels = if format.depth.0 > 8 {
            [0, 1, 2].map(|n| Plane { data: (0..(size(n).0 + 5) * size(n).1).map(|_| (next() & ((1 << format.depth.0) - 1)) as u16).collect(), stride: size(n).0 + 5 }).into()
        } else {
            [0, 1, 2].map(|n| Plane { data: (0..(size(n).0 + 5) * size(n).1).map(|_| next() as u8).collect(), stride: size(n).0 + 5 }).into()
        };
        Picture { format, kind: Kind::I, pixels, pts: None, progressive: true, top_first: true, repeat_first: false, damaged: false, dolby: None }
    }

    /// All CPUs give the same picture, pixel for pixel, in all sizes.
    #[test]
    fn alla_vagar_ger_samma_bild() {
        for (depth, sampling, full_range) in [(8, Sampling::C420, false), (10, Sampling::C420, false), (12, Sampling::C422, true), (8, Sampling::C444, true), (8, Sampling::Mono, false), (10, Sampling::C420, true)] {
            // Ten bits with full range stand for HDR.
            let transfer = if depth == 10 && full_range { Transfer::Pq } else { Transfer::Sdr };
            let format = VideoFormat { width: 171, height: 97, depth: (depth, depth), sampling, colour: Colour { full_range, transfer, ..Colour::default() }, ..VideoFormat::default() };
            let (picture, recipe) = (picture(format), Recipe::new(&format, false));
            for (w, h) in [(171, 97), (342, 194), (33, 19), (250, 60), (100, 200), (1, 1), (512, 288)] {
                let place = View::default().place(Subject { size: (171, 97), aspect: format.aspect, turn: 0 }, w, h);
                let placing = Placing::new(&format, &place);
                let shared = |path: Path, threads: usize, upwards: bool, blue_first: bool| {
                    let mut flat = Flat { path: Some(path), threads: Some(threads), ..Flat::default() };
                    // Several times, so that what is saved from the previous picture does not interfere.
                    let drawn = [false, false, true, true, false].map(|bands| {
                        let mut all = Vec::new();
                        let mut put = |first: usize, pixels: &[[u8; 4]]| {
                            assert_eq!(first * place.area[2] as usize, all.len(), "raderna kommer i ordning");
                            all.extend_from_slice(pixels);
                        };
                        flat.paint(&picture, &recipe, None, &place, &placing, upwards, blue_first, bands, &mut put).unwrap();
                        all
                    });
                    assert!(drawn.iter().all(|d| *d == drawn[0]), "band ger samma bild, {path:?}, {threads} trådar, {w}x{h}");
                    let [first, ..] = drawn;
                    first
                };
                let drawn = |path: Path, upwards: bool, blue_first: bool| shared(path, 1, upwards, blue_first);
                let right = drawn(Path::PLAIN, false, false);
                assert!(right.iter().all(|p| p[3] == 255), "alla punkter ritas, {sampling:?} till {w}x{h}");
                for path in Path::all() {
                    assert!(drawn(path, false, false) == right, "{path:?}, {depth} bitar {sampling:?} till {w}x{h}");
                    let other = drawn(path, false, true);
                    assert!(other.iter().zip(&right).all(|(a, b)| [a[2], a[1], a[0], a[3]] == *b), "{path:?}, blått först");
                    for threads in [2, 3, 7] {
                        assert!(shared(path, threads, false, false) == right, "{path:?}, {threads} trådar, {w}x{h}");
                        assert!(shared(path, threads, true, false) == drawn(Path::PLAIN, true, false), "{path:?}, {threads} trådar, nerifrån, {w}x{h}");
                    }
                }
            }
        }
    }

    /// The weights always add up, and a pixel that is shown as it is is not blended with any other.
    #[test]
    fn vikterna() {
        for (count, size) in [(1920, 1920), (480, 1920), (1920, 480), (7, 1000), (1000, 7), (3, 1), (1, 3)] {
            let apart = size as f64 / count as f64;
            let axis = Axis::new(count, size, apart / 2.0, apart);
            assert!((0..count).all(|n| axis.of(n).1.iter().map(|&w| i32::from(w)).sum::<i32>() == WHOLE && axis.of(n).0 + axis.taps <= size));
            assert_eq!(axis.same, count == size, "{count} av {size}");
        }
    }
}
