//! Bilden färdig för skärmen, räknad av processorn själv. Utan grafikkort är det den som
//! ritar ändå, och då är det här mycket billigare än att låta OpenGL göra det punkt för punkt.
//!
//! Värdena räknas med fjorton bitar i sexton, så att en rad ryms i få register. Koden är
//! skriven så att kompilatorn gör den bred, och svaren är desamma på alla processorer.
use super::curves::Curves;
use crate::draw::view::{Place, Tone};
use crate::video::lanes::{Lanes, Path, Work};
use crate::video::light::{Placing, Recipe};
use crate::video::{Picture, Samples};

/// Vitt: 255 gånger 64, så att utjämningens 64 steg ryms mellan två färger.
pub(super) const WHITE: f32 = 16320.0;
/// Vikternas summa.
const WHOLE: i32 = 1 << 14;

/// Vilka punkter i planet som en punkt på skärmen täcker, åt ett håll, och hur mycket av var.
#[derive(Default)]
struct Axis {
    taps: usize,
    first: Vec<usize>,
    weights: Vec<i16>,
    /// Varje punkt på skärmen är precis en i planet.
    same: bool,
    /// Fler punkter på skärmen än i planet.
    larger: bool,
}

impl Axis {
    /// `count` punkter på skärmen. Den första hamnar på `from` i planet, som har `size`,
    /// och `apart` är det mellan dem. Medelvärdet över minst en hel punkt är också rak
    /// blandning, så samma uträkning gäller åt båda hållen.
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
            // Utanför kanten gäller den yttersta punkten.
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
            // Avrundningen läggs på den tyngsta, så att summan alltid är hel.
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

    /// Den enda punkt som räknas, om det bara är en.
    fn only(&self, n: usize) -> Option<usize> {
        let (first, weights) = self.of(n);
        weights.iter().position(|&w| i32::from(w) == WHOLE).map(|at| first + at)
    }
}

/// `a` gånger `b` i delar av 32768, avrundat. Som `Lanes::scale`.
#[inline(always)]
fn part(a: i16, b: i16) -> i16 {
    ((i32::from(a) * i32::from(b) + (1 << 14)) >> 15) as i16
}

/// En punkt i ett plan, eller i en rad som redan är omgjord.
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

/// Räknesätten som behövs: på ett helt register, eller på ett tal i taget där det inte går.
/// Som i `Lanes` får de bara användas där processorn är känd.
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
    /// Från noll till `most`.
    fn within(self, most: i16) -> Self;
    /// Utan de sex lägsta bitarna, och inom en byte.
    fn shown(self) -> Self;
}

impl Row for i16 {
    const N: usize = 1;
    #[inline(always)]
    unsafe fn read(from: *const i16) -> Self {
        // SAFETY: lovat av den som anropar.
        unsafe { *from }
    }
    #[inline(always)]
    unsafe fn dots<S: Sample>(from: *const S) -> Self {
        // SAFETY: som ovan.
        unsafe { (*from).number() }
    }
    #[inline(always)]
    unsafe fn write(self, to: *mut i16) {
        // SAFETY: som ovan.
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
        // SAFETY: lovat av den som anropar.
        Self(unsafe { V::read(from) })
    }
    #[inline(always)]
    unsafe fn dots<S: Sample>(from: *const S) -> Self {
        // SAFETY: som ovan.
        Self(unsafe { V::read_dots(from) })
    }
    #[inline(always)]
    unsafe fn write(self, to: *mut i16) {
        // SAFETY: som ovan.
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

/// `weight` delar av raden, `up` gånger så stor. Läggs till i `out`, eller skrivs dit med `begin`.
#[inline(always)]
unsafe fn add<V: Row, S: Sample>(out: &mut [i16], row: &[S], weight: i16, up: i16, begin: bool) {
    let count = out.len().min(row.len());
    let whole = count / V::N * V::N;
    // SAFETY: hela register ryms i båda, och processorn klarar `V`.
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

/// Raden i skärmens bredd.
#[inline(always)]
unsafe fn across<V: Row>(out: &mut [i16], row: &[i16], axis: &Axis) {
    if axis.taps != 2 {
        for ((o, &first), weights) in out.iter_mut().zip(&axis.first).zip(axis.weights.chunks_exact(axis.taps)) {
            let all: i32 = row[first..first + axis.taps].iter().zip(weights).map(|(&v, &w)| i32::from(v) * i32::from(w)).sum();
            *o = ((all + (WHOLE >> 1)) >> 14) as i16;
        }
        return;
    }
    // Två grannar: den ena, och så mycket av skillnaden till den andra.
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
            // SAFETY: `at` är högst den näst sista.
            (left[n], right[n]) = unsafe { (*row.get_unchecked(at), *row.get_unchecked(at + 1)) };
            by[n] = weights[2 * n + 1];
        }
        for n in (0..RUN).step_by(V::N) {
            // SAFETY: `N` är en, åtta eller sexton, och processorn klarar `V`.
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

/// Från ljusstyrka och två färger till rött, grönt och blått, i heltal.
#[derive(Clone, Copy, PartialEq, Debug)]
struct Colours {
    black: i16,
    light: i16,
    red: i16,
    green: [i16; 2],
    blue: i16,
}

impl Colours {
    /// `None` när färgerna inte är av den vanliga sorten.
    fn new(recipe: &Recipe, bits: [u32; 3]) -> Option<Self> {
        let m = recipe.matrix.map(|row| row.map(|v| v as f32));
        let usual = m[0][..2] == [1.0, 0.0] && m[1][0] == 1.0 && m[2][0] == 1.0 && m[2][2] == 0.0;
        // Så mycket ger ett steg av fjorton bitar.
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

/// Så många punkter räknas åt gången: hela register, och mönstret upprepas.
pub(super) const RUN: usize = 16;

/// `RUN` punkter, som blått och grönt och sedan rött och täckning, eller med rött först.
#[inline(always)]
unsafe fn few<V: Row>(out: &mut [[u8; 4]; RUN], [y, u, v]: [&[i16; RUN]; 3], c: Colours, steps: &[i16; RUN], blue_first: bool) {
    let (mut low, mut high) = ([0i16; RUN], [0i16; RUN]);
    for n in (0..RUN).step_by(V::N) {
        // SAFETY: `N` är åtta eller sexton, och processorn klarar `V`.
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

/// En färdig rad.
#[inline(always)]
unsafe fn mix<V: Row>(out: &mut [[u8; 4]], rows: [&[i16]; 3], c: Colours, curves: Option<&Curves>, steps: &[i16; RUN], blue_first: bool) {
    let (runs, rest) = out.as_chunks_mut::<RUN>();
    let [(y, y_rest), (u, u_rest), (v, v_rest)] = rows.map(|row| row.as_chunks::<RUN>());
    // SAFETY: lovat av den som anropar.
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

/// Som `few`, men med en omräkning som inte är rak på vägen.
#[inline(always)]
unsafe fn bent<V: Row>(out: &mut [[u8; 4]; RUN], [y, u, v]: [&[i16; RUN]; 3], c: Colours, curves: &Curves, steps: &[i16; RUN], blue_first: bool) {
    let mut colours = [[0i16; RUN]; 3];
    for n in (0..RUN).step_by(V::N) {
        // SAFETY: som i `few`.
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

/// Mönstret i src/gl.rs, `pattern`, i 64-delar av ett steg.
fn steps(y: usize, on: bool) -> [i16; RUN] {
    std::array::from_fn(|x| {
        let a = x ^ y;
        let n = (a & 1) << 5 | (y & 1) << 4 | (a & 2) << 2 | (y & 2) << 1 | (a & 4) >> 1 | (y & 4) >> 2;
        if on { n as i16 } else { 32 }
    })
}

/// Hur ett plan får skärmens storlek: bredden, höjden och hur brett planet är.
#[derive(Default)]
struct Scaled {
    across: Axis,
    down: Axis,
    size: usize,
}

/// Raderna i ett plan på väg till skärmens storlek. Varje tråd har sina.
#[derive(Default)]
struct Lines {
    /// Raden innan den får skärmens bredd.
    tall: Vec<i16>,
    /// Den färdiga raden.
    row: Vec<i16>,
    /// Rader ur planet som redan har skärmens bredd, och vilka de är.
    kept: Vec<(usize, Vec<i16>)>,
}

impl Scaled {
    fn new((w, h): (usize, usize), size: (usize, usize), from: [f64; 2], apart: [f64; 2]) -> Self {
        let (across, down) = (Axis::new(w, size.0, from[0], apart[0]), Axis::new(h, size.1, from[1], apart[1]));
        Self { across, down, size: size.0 }
    }
}

impl Lines {
    /// Gör plats för en ny bild, `width` bred på skärmen. Det som sparades från den förra gäller inte.
    fn ready(&mut self, plane: &Scaled, width: usize) {
        if self.row.len() != width || self.tall.len() != plane.size {
            // Mitten är svartvitt, för ett plan som saknas.
            *self = Self { tall: vec![0; plane.size], row: vec![8192; width], kept: Vec::new() };
        }
        self.kept.iter_mut().for_each(|k| k.0 = usize::MAX);
    }

    /// Rad `n` på skärmen, i `row`.
    ///
    /// # Safety
    /// Processorn ska klara `V`.
    #[inline(always)]
    unsafe fn line<V: Row, S: Sample>(&mut self, plane: &Scaled, data: &[S], stride: usize, up: i16, n: usize) {
        let (Self { tall, row, kept }, Scaled { across: wide, down, .. }) = (self, plane);
        let size = tall.len();
        if size == 0 {
            return; // Svartvitt.
        }
        let source = |y: usize| &data[y * stride..][..size];
        let (first, weights) = down.of(n);
        let used = || weights.iter().enumerate().filter(|w| *w.1 != 0).map(|(at, &weight)| (first + at, weight));
        if wide.same || !down.larger {
            // Raderna blandas först, och bredden ändras på det som blev kvar.
            let to = if wide.same { &mut *row } else { &mut *tall };
            for (n, (y, weight)) in used().enumerate() {
                // SAFETY: lovat av den som anropar.
                unsafe { add::<V, S>(to, source(y), weight, up, n == 0) };
            }
            if !wide.same {
                // SAFETY: som ovan.
                unsafe { across::<V>(row, tall, wide) };
            }
            return;
        }
        // Samma rad används flera gånger, så den får sin bredd en gång.
        for (y, _) in used() {
            if kept.iter().any(|k| k.0 == y) {
                continue;
            }
            let at = kept.iter().position(|k| !(first..first + down.taps).contains(&k.0)).unwrap_or_else(|| {
                kept.push((usize::MAX, vec![0; row.len()]));
                kept.len() - 1
            });
            // SAFETY: som ovan.
            unsafe {
                add::<V, S>(tall, source(y), WHOLE as i16, up, true);
                across::<V>(&mut kept[at].1, tall, wide);
            }
            kept[at].0 = y;
        }
        for (n, (y, weight)) in used().enumerate() {
            let from = &kept.iter().find(|k| k.0 == y).expect("nyss gjord").1;
            // SAFETY: som ovan.
            unsafe { add::<V, i16>(row, from, weight, 1, n == 0) };
        }
    }
}

/// Det som bestämmer hur bilden räknas. Är det samma som förra gången är allt redan uträknat.
type Shape = ([(usize, usize); 3], [i32; 4], [f32; 6], [[f32; 2]; 2]);

/// Räknar bilder och äger minnet för dem.
#[derive(Default)]
pub struct Flat {
    shape: Option<Shape>,
    planes: [Scaled; 3],
    lines: Vec<[Lines; 3]>,
    pixels: Vec<[u8; 4]>,
    /// Den senaste omräkningen som behövde en.
    curves: Option<Curves>,
    /// En annan väg än den bästa, och så många trådar. För proven.
    path: Option<Path>,
    threads: Option<usize>,
}

impl Flat {
    /// Bilden i ytans storlek, med första raden sist när `upwards`. `None` när
    /// OpenGL behövs: vriden bild och Dolby Vision profil 5. De andra profilerna visas utan sina kurvor här,
    /// för processorn hinner inte med dem.
    pub fn paint(&mut self, picture: &Picture, recipe: &Recipe, tone: Option<Tone>, place: &Place, placing: &Placing, upwards: bool, blue_first: bool) -> Option<&[[u8; 4]]> {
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
            // Gammalt innehåll syns aldrig, för varje rad skrivs om.
            self.pixels.resize(w * h, [0; 4]);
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
        let parts = self.pixels.chunks_mut((rows * w).max(1)).zip(&mut self.lines).enumerate();
        let samples = views.map(|v| v.samples);
        let one = |(n, (pixels, lines)): (usize, (&mut [[u8; 4]], &mut [Lines; 3]))| {
            let first = n * rows;
            match samples {
                [Samples::U8(y), Samples::U8(u), Samples::U8(v)] => path.run(Part { same: &same, lines, pixels, first, data: [y, u, v] }),
                [Samples::U16(y), Samples::U16(u), Samples::U16(v)] => path.run(Part { same: &same, lines, pixels, first, data: [y, u, v] }),
                _ => return false,
            }
            true
        };
        let done = std::thread::scope(|scope| {
            let (mut own, mut others, mut started) = (None, Vec::new(), true);
            for part in parts {
                if part.0 == 0 {
                    own = Some(part);
                    continue;
                }
                match std::thread::Builder::new().name("dope-rita".into()).spawn_scoped(scope, || one(part)) {
                    Ok(thread) => others.push(thread),
                    // Datorn har slut på trådar. OpenGL får rita.
                    Err(_) => started = false,
                }
            }
            let own = own.is_none_or(one);
            others.into_iter().fold(own && started, |all, thread| thread.join().unwrap_or(false) && all)
        });
        done.then_some(&self.pixels[..])
    }
}

/// Så många trådar som mest. Fler hjälper lite, och bilden avkodas samtidigt.
const MOST: usize = 4;
/// Vad en punkt kostar, i tiondelar av en miljarddels sekund, mätt på en Ryzen.
const PLAIN: usize = 24;
const BENT: usize = 140;
/// Så mycket arbete ska en tråd ha för att vara värd att starta: tre tusendelar av en sekund.
const ENOUGH: usize = 30_000_000;

/// Det som är lika för alla rader.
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

/// En tråds del: hela rader i `pixels`, där den första är rad `first`.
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
        // SAFETY: vanliga heltal går på alla processorer.
        unsafe { self.all::<i16>() }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: lovat av den som anropar.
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
                // SAFETY: lovat av den som anropar.
                unsafe { lines[plane].line::<V, S>(&same.planes[plane], data[plane], same.strides[plane], same.up[plane], n) };
            }
            let [y, u, v] = &*lines;
            // SAFETY: som ovan.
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
        // Rader som är längre än bilden, och alla värden som ryms.
        let size = |n: usize| format.plane(n);
        let pixels: Pixels = if format.depth.0 > 8 {
            [0, 1, 2].map(|n| Plane { data: (0..(size(n).0 + 5) * size(n).1).map(|_| (next() & ((1 << format.depth.0) - 1)) as u16).collect(), stride: size(n).0 + 5 }).into()
        } else {
            [0, 1, 2].map(|n| Plane { data: (0..(size(n).0 + 5) * size(n).1).map(|_| next() as u8).collect(), stride: size(n).0 + 5 }).into()
        };
        Picture { format, kind: Kind::I, pixels, pts: None, progressive: true, top_first: true, repeat_first: false, damaged: false, dolby: None }
    }

    /// Alla processorer ger samma bild, punkt för punkt, i alla storlekar.
    #[test]
    fn alla_vagar_ger_samma_bild() {
        for (depth, sampling, full_range) in [(8, Sampling::C420, false), (10, Sampling::C420, false), (12, Sampling::C422, true), (8, Sampling::C444, true), (8, Sampling::Mono, false), (10, Sampling::C420, true)] {
            // Tio bitar med fullt omfång får vara HDR.
            let transfer = if depth == 10 && full_range { Transfer::Pq } else { Transfer::Sdr };
            let format = VideoFormat { width: 171, height: 97, depth: (depth, depth), sampling, colour: Colour { full_range, transfer, ..Colour::default() }, ..VideoFormat::default() };
            let (picture, recipe) = (picture(format), Recipe::new(&format, false));
            for (w, h) in [(171, 97), (342, 194), (33, 19), (250, 60), (100, 200), (1, 1), (512, 288)] {
                let place = View::default().place(Subject { size: (171, 97), aspect: format.aspect, turn: 0 }, w, h);
                let placing = Placing::new(&format, &place);
                let shared = |path: Path, threads: usize, upwards: bool, blue_first: bool| {
                    let mut flat = Flat { path: Some(path), threads: Some(threads), ..Flat::default() };
                    // Två gånger, så att det som sparas från förra bilden inte stör.
                    flat.paint(&picture, &recipe, None, &place, &placing, upwards, blue_first).unwrap();
                    flat.paint(&picture, &recipe, None, &place, &placing, upwards, blue_first).unwrap().to_vec()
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

    /// Vikterna är alltid hela, och en punkt som visas som den är blandas inte med någon.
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
