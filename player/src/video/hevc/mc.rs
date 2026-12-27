//! Prediktion ur andra bilder: interpolation mellan bildpunkterna och
//! sammanvägning av de två listorna (ITU-T H.265, 8.5.3.3).
//!
//! De enkla slingorna går åtta punkter i taget över fasta fält, så att
//! kompilatorn gör vektorkod av dem. De snabba är skrivna med `lanes`.
use super::ctu::{Dec, MvField};
use super::frame::{Pixel, PlaneRef, Wide};
use super::step::{self, Step};
#[cfg(target_arch = "aarch64")]
use super::mc_neon;
use crate::video::lanes::{Bytes, Lanes, Path, Work};

/// (8-224) till (8-226): filtren för kvarts, halv och trekvarts punkt.
static LUMA: [[i8; 8]; 4] =
    [[0, 0, 0, 64, 0, 0, 0, 0], [-1, 4, -10, 58, 17, -5, 1, 0], [-1, 4, -11, 40, 40, -11, 4, -1], [0, 1, -5, 17, 58, -10, 4, -1]];

/// (8-241) till (8-247): filtren för åttondelar.
static CHROMA: [[i8; 4]; 8] =
    [[0, 64, 0, 0], [-2, 58, 10, -2], [-4, 54, 16, -2], [-6, 46, 28, -4], [-4, 36, 36, -4], [-4, 28, 46, -6], [-2, 16, 54, -4], [-2, 10, 58, -2]];

/// Radlängden i fälten med prediktioner, och i blocket vid bildens kant.
pub(super) const PRED: usize = 64;
const EDGE: usize = 72;
/// Flest rader med filtrens kanter.
const TALL: usize = 64 + 7;
/// Prediktionerna sparas minus det här. Två filter efter varandra kan nå
/// 33 271, och med avdraget ryms de ändå i 16 bitar.
pub(super) const LIFT: i16 = 8192;

/// Arbetsminne för prediktionen.
pub(super) struct Scratch<P> {
    /// Prediktionen ur varje lista, med 14 bitar (8.5.3.3.3).
    pred: [[i16; PRED * 64]; 2],
    /// Raderna efter det vågräta filtret.
    middle: [i16; PRED * TALL],
    /// Blocken ur referensbilderna när de sticker ut över kanten.
    edge: [[P; EDGE * TALL]; 2],
}

impl<P: Pixel> Scratch<P> {
    pub fn new() -> Box<Self> {
        Box::new(Self { pred: [[0; PRED * 64]; 2], middle: [0; PRED * TALL], edge: [[P::default(); EDGE * TALL]; 2] })
    }
}

/// Filtrerar punkter till 14 bitar. Koefficient k läser `step` längre
/// fram för varje k: 1 är vågrätt och radlängden är lodrätt. `lift` dras
/// av från varje tal.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn filter<P: Pixel, const N: usize>(
    source: &[P],
    at: usize,
    step: usize,
    stride: usize,
    width: usize,
    rows: usize,
    taps: &[i8; N],
    shift: u32,
    lift: i16,
    out: &mut [i16],
) {
    let taps = taps.map(P::Sum::from_tap);
    // Sexton i taget så långt det går, och sedan åtta.
    let pairs = width / 16 * 16;
    for (y, line) in out.chunks_mut(PRED).take(rows).enumerate() {
        let from = &source[at + y * stride..];
        for (i, to) in line[..pairs].chunks_exact_mut(16).enumerate() {
            let mut sum = [P::Sum::default(); 16];
            for (k, &tap) in taps.iter().enumerate() {
                let samples: &[P; 16] = from[i * 16 + k * step..][..16].try_into().unwrap();
                for j in 0..16 {
                    sum[j] = sum[j].mul_add(tap, samples[j].to_sum());
                }
            }
            for j in 0..16 {
                to[j] = sum[j].narrow(shift) - lift;
            }
        }
        if pairs < width {
            let to = &mut line[pairs..width];
            let mut sum = [P::Sum::default(); 8];
            for (k, &tap) in taps.iter().enumerate() {
                let samples: &[P; 8] = from[pairs + k * step..][..8].try_into().unwrap();
                for j in 0..8 {
                    sum[j] = sum[j].mul_add(tap, samples[j].to_sum());
                }
            }
            for j in 0..8 {
                to[j] = sum[j].narrow(shift) - lift;
            }
        }
    }
}

/// Det lodräta filtret över rader som redan är filtrerade vågrätt.
#[inline(always)]
fn filter_middle<const N: usize>(middle: &[i16], width: usize, rows: usize, taps: &[i8; N], out: &mut [i16]) {
    let taps = taps.map(i32::from);
    for (y, line) in out.chunks_mut(PRED).take(rows).enumerate() {
        let from = &middle[y * PRED..];
        for (i, to) in line[..width].chunks_exact_mut(8).enumerate() {
            let mut sum = [0i32; 8];
            for (k, &tap) in taps.iter().enumerate() {
                let samples: &[i16; 8] = from[i * 8 + k * PRED..][..8].try_into().unwrap();
                for j in 0..8 {
                    sum[j] += tap * i32::from(samples[j]);
                }
            }
            for j in 0..8 {
                to[j] = ((sum[j] >> 6) - i32::from(LIFT)) as i16;
            }
        }
    }
}

/// Hela punkter: bara upp till 14 bitar.
#[inline(always)]
fn widen<P: Pixel>(source: &[P], at: usize, stride: usize, width: usize, rows: usize, shift: u32, out: &mut [i16]) {
    for (y, line) in out.chunks_mut(PRED).take(rows).enumerate() {
        let from = &source[at + y * stride..][..width];
        for (to, from) in line[..width].chunks_exact_mut(8).zip(from.chunks_exact(8)) {
            for j in 0..8 {
                to[j] = ((from[j].to_i32() << shift) - i32::from(LIFT)) as i16;
            }
        }
    }
}

/// Ett block ur en referensbild, genom filtren till 14 bitar minus `LIFT`.
struct Sharpen<'a, P, const N: usize> {
    source: &'a [P],
    /// Punkten uppe till vänster bland dem som läses, med filtrens kanter.
    at: usize,
    stride: usize,
    /// I hela åttor.
    width: usize,
    rows: usize,
    across: Option<&'a [i8; N]>,
    down: Option<&'a [i8; N]>,
    depth: u32,
    out: &'a mut [i16],
    middle: &'a mut [i16],
}

impl<P: Pixel, const N: usize> Work for Sharpen<'_, P, N> {
    type Out = ();

    fn plain(self) {
        let Self { source, at, stride, width, rows, depth, out, middle, .. } = self;
        let shift = depth - 8;
        match (self.across, self.down) {
            (None, None) => widen(source, at, stride, width, rows, 14 - depth, out),
            (Some(across), None) => filter(source, at, 1, stride, width, rows, across, shift, LIFT, out),
            (None, Some(down)) => filter(source, at, stride, stride, width, rows, down, shift, LIFT, out),
            (Some(across), Some(down)) => {
                filter(source, at, 1, stride, width, rows + N - 1, across, shift, 0, middle);
                filter_middle(middle, width, rows, down, out);
            }
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let Self { source, at, stride, width, rows, depth, out, middle, .. } = self;
        let wide = width + if self.across.is_some() { N - 1 } else { 0 };
        let tall = rows + if self.down.is_some() { N - 1 } else { 0 };
        assert!(width.is_multiple_of(8) && width <= PRED && (1..=64).contains(&rows) && stride >= wide);
        assert!(at + (tall - 1) * stride + wide <= source.len());
        assert!(out.len() >= PRED * rows && middle.len() >= PRED * tall);
        let shift = depth - 8;
        // SAFETY: processorn är lovad av den som anropar. Gränserna är
        // prövade ovan: filtren läser `tall` rader om `wide` punkter från
        // `at`, och skriver `rows` rader (eller `tall` i `middle`) om
        // `width` tal med `PRED` mellan raderna.
        unsafe {
            let from = source.as_ptr().add(at);
            let out = out.as_mut_ptr();
            match (self.across, self.down) {
                (None, None) => widen_fast::<P, V, H>(from, stride, width, rows, 14 - depth, out),
                (Some(across), None) => across_fast::<P, V, H, N>(from, stride, width, rows, across, shift, LIFT, out),
                (None, Some(down)) if P::BYTES == 1 => {
                    down_bytes::<V, H, N>(from.cast(), stride, width, rows, down, LIFT, out);
                }
                (None, Some(down)) => down_words::<V, H, N>(from.cast(), stride, width, rows, down, shift, LIFT, out),
                (Some(across), Some(down)) => {
                    let middle = middle.as_mut_ptr();
                    across_fast::<P, V, H, N>(from, stride, width, tall, across, shift, 0, middle);
                    down_words::<V, H, N>(middle, PRED, width, rows, down, 6, LIFT, out);
                }
            }
        }
    }
}

/// Går över en rad i steg om `V::N` och sedan åtta. `width` är hela åttor.
/// Ett makro, för instruktioner i en stängning (closure) byggs inte in.
macro_rules! steps {
    ($V:ident, $width:expr, $x:ident, $wide:expr, $narrow:expr $(,)?) => {{
        let mut $x = 0;
        while $x + $V::N <= $width {
            $wide;
            $x += $V::N;
        }
        if $V::N > 8 && $x < $width {
            $narrow;
        }
    }};
}

/// # Safety
/// Som i `Sharpen::run`: `rows` rader om `width` går att läsa, och att skriva
/// med `PRED` tal mellan raderna.
#[inline(always)]
unsafe fn widen_fast<P: Pixel, V: Lanes, H: Lanes>(from: *const P, stride: usize, width: usize, rows: usize, shift: u32, out: *mut i16) {
    #[inline(always)]
    unsafe fn one<P: Pixel, V: Lanes>(from: *const P, by: i16, out: *mut i16) {
        // SAFETY: lovat av den som anropar.
        unsafe { V::read_dots(from).times(V::all(by)).minus(V::all(LIFT)).write(out) }
    }
    let by = 1 << shift;
    for y in 0..rows {
        // SAFETY: `x` går bara över `width` tal i var rad.
        unsafe {
            let (from, out) = (from.add(y * stride), out.add(y * PRED));
            steps!(V, width, x, one::<P, V>(from.add(x), by, out.add(x)), one::<P, H>(from.add(x), by, out.add(x)));
        }
    }
}

/// Faktorerna två och två.
#[inline(always)]
fn pairs<F: Copy, const N: usize>(taps: &[i8; N], pair: impl Fn(i8, i8) -> F) -> [F; 4] {
    // Filtret för färg har bara två par, och då läses inte resten.
    std::array::from_fn(|i| if 2 * i < N { pair(taps[2 * i], taps[2 * i + 1]) } else { pair(0, 0) })
}

/// Vågrätt. Summorna av byte ryms i sexton bitar, och ingen når taket där
/// instruktionen för byte börjar mätta. För ord ryms de efter skiftet.
///
/// # Safety
/// Som i `widen_fast`, med `N - 1` punkter till att läsa i var rad.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
unsafe fn across_fast<P: Pixel, V: Lanes, H: Lanes, const N: usize>(
    from: *const P,
    stride: usize,
    width: usize,
    rows: usize,
    taps: &[i8; N],
    shift: u32,
    lift: i16,
    out: *mut i16,
) {
    // SAFETY: `x` går bara över `width` tal i var rad, och filtret läser
    // högst `N - 1` till.
    unsafe {
        if P::BYTES == 1 {
            let (wide, narrow) = (pairs(taps, V::byte_factors), pairs(taps, H::byte_factors));
            let (wide, narrow) = (&wide[..N / 2], &narrow[..N / 2]);
            for y in 0..rows {
                let (from, out) = (from.cast::<u8>().add(y * stride), out.add(y * PRED));
                let mut x = 0;
                while x + 2 * V::N <= width {
                    let [a, b] = V::slide_bytes(from.add(x), wide);
                    a.minus(V::all(lift)).write(out.add(x));
                    b.minus(V::all(lift)).write(out.add(x + V::N));
                    x += 2 * V::N;
                }
                if x + V::N <= width {
                    V::slide_half(from.add(x), wide).minus(V::all(lift)).write(out.add(x));
                    x += V::N;
                }
                if x < width {
                    H::slide_half(from.add(x), narrow).minus(H::all(lift)).write(out.add(x));
                }
            }
        } else {
            let (wide, narrow) = (pairs(taps, |a, b| V::factors(a.into(), b.into())), pairs(taps, |a, b| H::factors(a.into(), b.into())));
            let (wide, narrow) = (&wide[..N / 2], &narrow[..N / 2]);
            for y in 0..rows {
                let (from, out) = (from.cast::<i16>().add(y * stride), out.add(y * PRED));
                steps!(
                    V,
                    width,
                    x,
                    V::close(V::slide(from.add(x), wide), shift).minus(V::all(lift)).write(out.add(x)),
                    H::close(H::slide(from.add(x), narrow), shift).minus(H::all(lift)).write(out.add(x)),
                );
            }
        }
    }
}

/// Lodrätt över byte.
///
/// # Safety
/// Som i `widen_fast`, med `N - 1` rader till att läsa.
#[inline(always)]
unsafe fn down_bytes<V: Lanes, H: Lanes, const N: usize>(
    from: *const u8,
    stride: usize,
    width: usize,
    rows: usize,
    taps: &[i8; N],
    lift: i16,
    out: *mut i16,
) {
    /// Som `strip` i `down_words`.
    ///
    /// # Safety
    /// `V::N` byte ska gå att läsa i `rows + N - 1` rader, och `V::N` tal att
    /// skriva i `rows`, som är högst 64.
    #[inline(always)]
    unsafe fn strip<V: Lanes, const N: usize>(from: *const u8, stride: usize, rows: usize, by: &[V::Factors; 4], lift: i16, out: *mut i16) {
        let mut woven = [const { std::mem::MaybeUninit::<V>::uninit() }; TALL];
        // SAFETY: lovat av den som anropar. Paren y till y + N - 2 är skrivna
        // när rad y räknas.
        unsafe {
            let pair = |y: usize| V::weave_half(from.add(y * stride), from.add((y + 1) * stride));
            for (y, rows) in woven[..N - 2].iter_mut().enumerate() {
                rows.write(pair(y));
            }
            let start = V::all(-lift);
            for y in 0..rows {
                let last = pair(y + N - 2);
                woven.get_unchecked_mut(y + N - 2).write(last);
                let mut sum = start;
                for k in 0..N / 2 - 1 {
                    sum = sum.gather_woven(woven.get_unchecked(y + 2 * k).assume_init(), by[k]);
                }
                sum.gather_woven(last, by[N / 2 - 1]).write(out.add(y * PRED));
            }
        }
    }
    let (wide, narrow) = (pairs(taps, V::byte_factors), pairs(taps, H::byte_factors));
    if V::WEAVES {
        assert!(rows <= 64);
        // SAFETY: som nedan, en remsa i taget.
        unsafe {
            steps!(
                V,
                width,
                x,
                strip::<V, N>(from.add(x), stride, rows, &wide, lift, out.add(x)),
                strip::<H, N>(from.add(x), stride, rows, &narrow, lift, out.add(x)),
            );
        }
        return;
    }
    let (wide, narrow) = (&wide[..N / 2], &narrow[..N / 2]);
    for y in 0..rows {
        // SAFETY: `x` går bara över `width` tal i var rad, och filtret läser
        // `N` rader från rad y.
        unsafe {
            let (from, out) = (from.add(y * stride), out.add(y * PRED));
            let mut x = 0;
            while x + 2 * V::N <= width {
                let [a, b] = V::drop_bytes(from.add(x), stride, wide);
                a.minus(V::all(lift)).write(out.add(x));
                b.minus(V::all(lift)).write(out.add(x + V::N));
                x += 2 * V::N;
            }
            if x + V::N <= width {
                V::drop_half(from.add(x), stride, wide).minus(V::all(lift)).write(out.add(x));
                x += V::N;
            }
            if x < width {
                H::drop_half(from.add(x), stride, narrow).minus(H::all(lift)).write(out.add(x));
            }
        }
    }
}

/// Lodrätt över tal om sexton bitar: punkter, eller raderna efter det
/// vågräta filtret.
///
/// # Safety
/// Som i `down_bytes`.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
unsafe fn down_words<V: Lanes, H: Lanes, const N: usize>(
    from: *const i16,
    stride: usize,
    width: usize,
    rows: usize,
    taps: &[i8; N],
    shift: u32,
    lift: i16,
    out: *mut i16,
) {
    /// # Safety
    /// `V::N` tal ska gå att läsa i `2 * by.len()` rader, och att skriva.
    #[inline(always)]
    unsafe fn one<V: Lanes>(from: *const i16, stride: usize, by: &[V::Factors], start: i32, shift: u32, out: *mut i16) {
        // SAFETY: lovat av den som anropar.
        unsafe {
            let mut sum = V::long(start);
            for (k, &by) in by.iter().enumerate() {
                let rows = V::couple(V::read(from.add(2 * k * stride)), V::read(from.add((2 * k + 1) * stride)));
                sum = V::gather(sum, rows, by);
            }
            V::close(sum, shift).write(out);
        }
    }
    /// En remsa som är `V::N` bred. Rad y och y + 1 flätas ihop en gång, och
    /// används sedan av de `N / 2` rader ut som läser dem.
    ///
    /// # Safety
    /// Som i `one`, för `rows` rader.
    #[inline(always)]
    #[allow(clippy::too_many_arguments)]
    unsafe fn strip<V: Lanes, const N: usize>(from: *const i16, stride: usize, rows: usize, by: &[V::Factors; 4], start: i32, shift: u32, out: *mut i16) {
        let mut couples = [const { std::mem::MaybeUninit::<V::Couple>::uninit() }; TALL];
        // SAFETY: lovat av den som anropar. Paren y till y + N - 2 är skrivna
        // när rad y räknas, och `rows` är högst 64.
        unsafe {
            let mut above = V::read(from);
            let mut next = |y: usize| {
                let row = V::read(from.add((y + 1) * stride));
                let couple = V::couple(above, row);
                above = row;
                couple
            };
            for (y, couple) in couples[..N - 2].iter_mut().enumerate() {
                couple.write(next(y));
            }
            for y in 0..rows {
                let last = next(y + N - 2);
                couples.get_unchecked_mut(y + N - 2).write(last);
                let mut sum = V::long(start);
                for k in 0..N / 2 - 1 {
                    sum = V::gather(sum, couples.get_unchecked(y + 2 * k).assume_init(), by[k]);
                }
                V::close(V::gather(sum, last, by[N / 2 - 1]), shift).write(out.add(y * PRED));
            }
        }
    }
    let (wide, narrow) = (pairs(taps, |a, b| V::factors(a.into(), b.into())), pairs(taps, |a, b| H::factors(a.into(), b.into())));
    // Avdraget görs före skiftet, för annars kan summan gå över sexton bitar.
    let start = -(i32::from(lift) << shift);
    if !V::WEAVES {
        let (wide, narrow) = (&wide[..N / 2], &narrow[..N / 2]);
        for y in 0..rows {
            // SAFETY: som i `down_bytes`.
            unsafe {
                let (from, out) = (from.add(y * stride), out.add(y * PRED));
                steps!(
                    V,
                    width,
                    x,
                    one::<V>(from.add(x), stride, wide, start, shift, out.add(x)),
                    one::<H>(from.add(x), stride, narrow, start, shift, out.add(x)),
                );
            }
        }
        return;
    }
    assert!(rows <= 64);
    // SAFETY: som ovan, en remsa i taget.
    unsafe {
        steps!(
            V,
            width,
            x,
            strip::<V, N>(from.add(x), stride, rows, &wide, start, shift, out.add(x)),
            strip::<H, N>(from.add(x), stride, rows, &narrow, start, shift, out.add(x)),
        );
    }
}

/// Ett block ur ett plan i en referensbild, med det som filtren behöver runt om.
#[derive(Clone, Copy)]
struct Cut<'a, P, const N: usize> {
    source: &'a [P],
    /// Punkten uppe till vänster bland dem som läses.
    at: usize,
    stride: usize,
    across: Option<&'static [i8; N]>,
    down: Option<&'static [i8; N]>,
}

impl<'a, P: Pixel, const N: usize> Cut<'a, P, N> {
    fn whole(&self) -> bool {
        self.across.is_none() && self.down.is_none()
    }

    /// Samma block åt kärnorna för åtta bitar.
    #[cfg(target_arch = "aarch64")]
    fn bytes(self, w: usize, h: usize) -> mc_neon::Block<'a, N> {
        let Self { source, at, stride, across, down } = self;
        mc_neon::Block { source: P::bytes(source).unwrap_or(&[]), at, stride, w, h, across, down }
    }

    /// Steget som mäts, se `step.rs`.
    fn step(&self) -> Step {
        match (N, self.across.is_some(), self.down.is_some()) {
            (8, false, false) => Step::LumaWhole,
            (8, true, false) => Step::LumaAcross,
            (8, false, true) => Step::LumaDown,
            (8, true, true) => Step::LumaBoth,
            (_, false, false) => Step::ChromaWhole,
            (_, true, false) => Step::ChromaAcross,
            (_, false, true) => Step::ChromaDown,
            (_, true, true) => Step::ChromaBoth,
        }
    }
}

/// Letar upp blocket (8.5.3.3.3). ( x, y ) är dess plats i planet, och `mv`
/// pekar i bråkdelar om `1 << fraction`. Raderna går att läsa i hela åttor.
#[allow(clippy::too_many_arguments)]
#[inline(always)]
fn cut<'a, P: Pixel, const N: usize>(
    plane: &PlaneRef<'a, P>,
    filters: &'static [[i8; N]],
    fraction: u32,
    [x, y]: [usize; 2],
    [w, h]: [usize; 2],
    mv: [i32; 2],
    edge: &'a mut [P],
) -> Cut<'a, P, N> {
    let mask = (1i32 << fraction) - 1;
    let (fx, fy) = ((mv[0] & mask) as usize, (mv[1] & mask) as usize);
    let (x0, y0) = (x as isize + (mv[0] >> fraction) as isize, y as isize + (mv[1] >> fraction) as isize);
    let width = w.next_multiple_of(8);
    let (before, after) = (N / 2 - 1, N / 2);
    let (left, right) = if fx != 0 { (before, after) } else { (0, 0) };
    let (top, bottom) = if fy != 0 { (before, after) } else { (0, 0) };
    let (pw, ph) = (plane.width as isize, plane.height as isize);
    let (wide, tall) = (width + left + right, h + top + bottom);
    let (x1, y1) = (x0 - left as isize, y0 - top as isize);
    let (across, down) = ((fx != 0).then(|| &filters[fx]), (fy != 0).then(|| &filters[fy]));
    if x1 >= 0 && y1 >= 0 && x1 + wide as isize <= pw && y1 + tall as isize <= ph {
        return Cut { source: plane.rows(y1 as usize, tall), at: x1 as usize, stride: plane.stride, across, down };
    }
    // (8-222) och (8-223): utanför bilden gäller närmaste punkt i den.
    // Först så många som ligger till vänster om bilden, sedan i den.
    let outside = (-x1).clamp(0, wide as isize) as usize;
    let within = (pw - x1).clamp(outside as isize, wide as isize) as usize;
    for (j, line) in edge.chunks_mut(EDGE).take(tall).enumerate() {
        let row = plane.row((y1 + j as isize).clamp(0, ph - 1) as usize);
        line[..outside].fill(row[0]);
        if outside < within {
            let from = (x1 + outside as isize) as usize;
            line[outside..within].copy_from_slice(&row[from..from + within - outside]);
        }
        line[within..wide].fill(row[plane.width - 1]);
    }
    Cut { source: edge, at: 0, stride: EDGE, across, down }
}

/// Hur prediktionerna blir bildpunkter (8.5.3.3.4).
#[derive(Clone, Copy)]
enum Blend {
    /// (8-262) och (8-263): en lista.
    One { shift: u32 },
    /// (8-264): medelvärdet av två.
    Two { shift: u32 },
    /// (8-265): en lista med vikt och tillägg.
    WeightedOne { weight: i32, offset: i32, log2: u32 },
    /// (8-266): två listor med vikter. `offset` är o0 + o1 + 1.
    WeightedTwo { weights: [i32; 2], offset: i32, log2: u32 },
}

/// Skriver blocket i bilden. `rows` börjar på blockets första rad.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn store<P: Pixel>(
    rows: &mut [P],
    stride: usize,
    x: usize,
    w: usize,
    h: usize,
    first: &[i16],
    second: &[i16],
    most: i32,
    each: impl Fn(i32, i32) -> i32,
) {
    for (y, row) in rows.chunks_mut(stride).take(h).enumerate() {
        let a = &first[y * PRED..][..w];
        let b = &second[y * PRED..][..w];
        let mut to = row[x..x + w].chunks_exact_mut(8);
        let (mut a8, mut b8) = (a.chunks_exact(8), b.chunks_exact(8));
        for ((to, a), b) in (&mut to).zip(&mut a8).zip(&mut b8) {
            for j in 0..8 {
                to[j] = P::from_i32(each(i32::from(a[j]), i32::from(b[j])).clamp(0, most));
            }
        }
        for ((to, &a), &b) in to.into_remainder().iter_mut().zip(a8.remainder()).zip(b8.remainder()) {
            *to = P::from_i32(each(i32::from(a), i32::from(b)).clamp(0, most));
        }
    }
}

#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn blend_block<P: Pixel>(
    rows: &mut [P],
    stride: usize,
    x: usize,
    w: usize,
    h: usize,
    first: &[i16],
    second: &[i16],
    most: i32,
    blend: Blend,
) {
    // Prediktionerna är sparade minus `LIFT`.
    let lift = i32::from(LIFT);
    match blend {
        Blend::One { shift } => {
            let round = lift + ((1 << shift) >> 1);
            store(rows, stride, x, w, h, first, first, most, |a, _| (a + round) >> shift);
        }
        Blend::Two { shift } => {
            let round = 2 * lift + ((1 << shift) >> 1);
            store(rows, stride, x, w, h, first, second, most, |a, b| (a + b + round) >> shift);
        }
        Blend::WeightedOne { weight, offset, log2 } => {
            let round = lift * weight + ((1 << log2) >> 1);
            store(rows, stride, x, w, h, first, first, most, |a, _| ((a * weight + round) >> log2) + offset);
        }
        Blend::WeightedTwo { weights, offset, log2 } => {
            let round = lift * (weights[0] + weights[1]) + (offset << log2);
            store(rows, stride, x, w, h, first, second, most, |a, b| (a * weights[0] + b * weights[1] + round) >> (log2 + 1));
        }
    }
}

/// Prediktionerna vägs ihop och skrivs i bilden.
struct Mix<'a, P> {
    /// Börjar på blockets första rad.
    rows: &'a mut [P],
    stride: usize,
    x: usize,
    w: usize,
    h: usize,
    first: &'a [i16],
    second: &'a [i16],
    depth: u32,
    how: Blend,
}

impl<P: Pixel> Work for Mix<'_, P> {
    type Out = ();

    fn plain(self) {
        blend_block(self.rows, self.stride, self.x, self.w, self.h, self.first, self.second, (1 << self.depth) - 1, self.how);
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let Self { rows, stride, x, w, h, first, second, depth, how } = self;
        // Prediktionerna finns i hela åttor.
        assert!(w > 0 && h > 0 && w <= PRED && x + w <= stride && (h - 1) * stride + x + w <= rows.len());
        assert!(first.len() >= PRED * h && second.len() >= PRED * h);
        let to = rows.as_mut_ptr();
        for y in 0..h {
            // SAFETY: processorn är lovad av den som anropar, och gränserna
            // är prövade ovan: raderna har `w` punkter att skriva från `x`,
            // och prediktionerna `PRED` tal i var och en av `h` rader.
            unsafe {
                let to = to.add(y * stride + x);
                let (a, b) = (first.as_ptr().add(y * PRED), second.as_ptr().add(y * PRED));
                let mut i = 0;
                while i + V::N <= w {
                    mix::<P, V>(a.add(i), b.add(i), depth, how).write_dots(to.add(i));
                    i += V::N;
                }
                if V::N > 8 && i + 8 <= w {
                    mix::<P, H>(a.add(i), b.add(i), depth, how).write_dots(to.add(i));
                    i += 8;
                }
                if i < w {
                    // Färre än åtta kvar: fyra, två och en.
                    let mut last = [P::default(); 8];
                    mix::<P, H>(a.add(i), b.add(i), depth, how).write_dots(last.as_mut_ptr());
                    let mut done = 0;
                    for size in [4, 2, 1] {
                        if (w - i) & size != 0 {
                            to.add(i + done).cast::<u8>().copy_from_nonoverlapping(last.as_ptr().add(done).cast(), size * P::BYTES);
                            done += size;
                        }
                    }
                }
            }
        }
    }
}

/// `V::N` punkter, kapade till bitdjupet. Utan vikter räcker sexton bitar:
/// en summa som slår i taket hamnar ändå utanför punkternas område. Avdraget
/// `LIFT` går jämnt upp med skiftet, och läggs därför till efteråt.
///
/// # Safety
/// `V::N` tal ska gå att läsa ur båda.
#[inline(always)]
unsafe fn mix<P: Pixel, V: Lanes>(a: *const i16, b: *const i16, depth: u32, how: Blend) -> V {
    // SAFETY: lovat av den som anropar.
    let (a, b) = unsafe { (V::read(a), V::read(b)) };
    let lift = i32::from(LIFT);
    let value = match how {
        Blend::One { shift } => a.scale(V::all(1 << (15 - shift))).plus(V::all((lift >> shift) as i16)),
        Blend::Two { shift } => a.plus_full(b).scale(V::all(1 << (15 - shift))).plus(V::all((2 * lift >> shift) as i16)),
        Blend::WeightedOne { weight, offset, log2 } => {
            let round = lift * weight + ((1 << log2) >> 1) + (offset << log2);
            V::close(V::gather(V::long(round), V::couple(a, a), V::factors(weight as i16, 0)), log2)
        }
        Blend::WeightedTwo { weights, offset, log2 } => {
            let round = lift * (weights[0] + weights[1]) + (offset << log2);
            V::close(V::gather(V::long(round), V::couple(a, b), V::factors(weights[0] as i16, weights[1] as i16)), log2 + 1)
        }
    };
    // En byte kapas när den skrivs.
    if P::BYTES == 1 { value } else { value.within(V::all(0), V::all((1 << depth) - 1)) }
}

/// Två hela block utan vikter. (8-264) blir då bara medelvärdet, avrundat
/// uppåt: båda är skiftade lika långt upp, och det som läggs till är hälften
/// av det som skiftas bort.
struct Average<'a, P> {
    /// Börjar på blockets första rad.
    rows: &'a mut [P],
    stride: usize,
    x: usize,
    w: usize,
    h: usize,
    /// Blocken, med platsen för den första punkten och radlängden.
    from: [(&'a [P], usize, usize); 2],
}

impl<P: Pixel> Work for Average<'_, P> {
    type Out = ();

    fn plain(self) {
        let [(a, a0, a_stride), (b, b0, b_stride)] = self.from;
        for (y, row) in self.rows.chunks_mut(self.stride).take(self.h).enumerate() {
            let (a, b) = (&a[a0 + y * a_stride..][..self.w], &b[b0 + y * b_stride..][..self.w]);
            for ((to, a), b) in row[self.x..self.x + self.w].iter_mut().zip(a).zip(b) {
                *to = P::from_i32((a.to_i32() + b.to_i32() + 1) >> 1);
            }
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let Self { rows, stride, x, w, h, from } = self;
        assert!(w > 0 && h > 0 && x + w <= stride && (h - 1) * stride + x + w <= rows.len());
        for (source, at, stride) in from {
            assert!(at + (h - 1) * stride + w <= source.len());
        }
        /// # Safety
        /// `COUNT` byte ska gå att läsa och skriva.
        #[inline(always)]
        unsafe fn few<const COUNT: usize, B: Bytes>([a, b]: [*const u8; 2], to: *mut u8) {
            // SAFETY: lovat av den som anropar.
            unsafe {
                let mut dots = [[0u8; 8]; 3];
                dots[0].as_mut_ptr().copy_from_nonoverlapping(a, COUNT);
                dots[1].as_mut_ptr().copy_from_nonoverlapping(b, COUNT);
                B::read::<true>(dots[0].as_ptr()).mean(B::read::<true>(dots[1].as_ptr())).write::<true>(dots[2].as_mut_ptr());
                to.copy_from_nonoverlapping(dots[2].as_ptr(), COUNT);
            }
        }
        // SAFETY: processorn är lovad av den som anropar, och gränserna är
        // prövade ovan: varje rad har `w` punkter.
        unsafe {
            let [mut a, mut b] = from.map(|(source, at, _)| source.as_ptr().add(at));
            let mut to = rows.as_mut_ptr().add(x);
            for _ in 0..h {
                let mut i = 0;
                if P::BYTES == 1 {
                    let (a, b, to) = (a.cast::<u8>(), b.cast::<u8>(), to.cast::<u8>());
                    while i + 16 <= w {
                        V::Bytes::read::<false>(a.add(i)).mean(V::Bytes::read::<false>(b.add(i))).write::<false>(to.add(i));
                        i += 16;
                    }
                    if w & 8 != 0 {
                        V::Bytes::read::<true>(a.add(i)).mean(V::Bytes::read::<true>(b.add(i))).write::<true>(to.add(i));
                        i += 8;
                    }
                    if w & 4 != 0 {
                        few::<4, V::Bytes>([a.add(i), b.add(i)], to.add(i));
                        i += 4;
                    }
                    if w & 2 != 0 {
                        few::<2, V::Bytes>([a.add(i), b.add(i)], to.add(i));
                        i += 2;
                    }
                    if w & 1 != 0 {
                        few::<1, V::Bytes>([a.add(i), b.add(i)], to.add(i));
                    }
                } else {
                    while i + V::N <= w {
                        V::read_dots(a.add(i)).mean(V::read_dots(b.add(i))).write_dots(to.add(i));
                        i += V::N;
                    }
                    while i + 8 <= w {
                        H::read_dots(a.add(i)).mean(H::read_dots(b.add(i))).write_dots(to.add(i));
                        i += 8;
                    }
                    for i in i..w {
                        *to.add(i) = P::from_i32(((*a.add(i)).to_i32() + (*b.add(i)).to_i32() + 1) >> 1);
                    }
                }
                (a, b, to) = (a.wrapping_add(from[0].2), b.wrapping_add(from[1].2), to.wrapping_add(stride));
            }
        }
    }
}

/// Var blocket ska in i bilden.
struct Place<'a, P> {
    /// Börjar på blockets första rad.
    rows: &'a mut [P],
    stride: usize,
    x: usize,
    w: usize,
    h: usize,
}

/// En hel kopia av blocket.
fn copy<P: Pixel>(place: Place<P>, source: &[P], at: usize, stride: usize) {
    let Place { rows, stride: to_stride, x, w, h } = place;
    /// Med känd bredd blir det några få instruktioner i stället för ett anrop.
    #[inline(always)]
    fn fixed<P: Copy, const W: usize>(rows: &mut [P], stride: usize, from: &[P], from_stride: usize) {
        for (to, from) in rows.chunks_mut(stride).zip(from.chunks(from_stride)) {
            to[..W].copy_from_slice(&from[..W]);
        }
    }
    let (rows, source) = (&mut rows[x..(h - 1) * to_stride + x + w], &source[at..at + (h - 1) * stride + w]);
    match w {
        4 => fixed::<P, 4>(rows, to_stride, source, stride),
        8 => fixed::<P, 8>(rows, to_stride, source, stride),
        16 => fixed::<P, 16>(rows, to_stride, source, stride),
        32 => fixed::<P, 32>(rows, to_stride, source, stride),
        64 => fixed::<P, 64>(rows, to_stride, source, stride),
        _ => {
            for (to, from) in rows.chunks_mut(to_stride).zip(source.chunks(stride)) {
                to[..w].copy_from_slice(&from[..w]);
            }
        }
    }
}

/// Blocket i bilden ur en eller två listor (8.5.3.3.3 och 8.5.3.3.4). Med en
/// lista står den först.
fn build<P: Pixel, const N: usize>(
    path: Path,
    place: Place<P>,
    cuts: [Option<Cut<P, N>>; 2],
    how: Blend,
    depth: u32,
    pred: &mut [[i16; PRED * 64]; 2],
    middle: &mut [i16],
) {
    let [Some(first), second] = cuts else { return };
    let Place { rows, stride, x, w, h } = place;
    let ready = match how {
        Blend::One { .. } if first.whole() => {
            let _step = step::enter(Step::Copy);
            return copy(Place { rows, stride, x, w, h }, first.source, first.at, first.stride);
        }
        Blend::One { .. } | Blend::WeightedOne { .. } => true,
        Blend::Two { .. } => {
            if let Some(second) = second.filter(|second| first.whole() && second.whole()) {
                let _step = step::enter(if N == 8 { Step::MixLuma } else { Step::MixChroma });
                let from = [(first.source, first.at, first.stride), (second.source, second.at, second.stride)];
                return path.run(Average { rows, stride, x, w, h, from });
            }
            true
        }
        _ => false,
    };
    #[cfg(target_arch = "aarch64")]
    if ready && path.neon() && P::BYTES == 1 {
        let _step = step::enter(second.as_ref().unwrap_or(&first).step());
        let spot = mc_neon::Spot { rows: P::bytes_mut(rows).unwrap_or(&mut []), stride, x };
        return match second {
            None if let Blend::WeightedOne { weight, offset, log2 } = how => {
                mc_neon::weighed(first.bytes(w, h), [weight, offset], log2, middle, spot);
            }
            None => mc_neon::one(first.bytes(w, h), middle, spot),
            Some(second) => mc_neon::two(first.bytes(w, h), second.bytes(w, h), &mut pred[0], middle, spot),
        };
    }
    let _ = ready;
    let width = w.next_multiple_of(8);
    for (cut, out) in [Some(first), second].into_iter().flatten().zip(pred.iter_mut()) {
        let _step = step::enter(cut.step());
        let Cut { source, at, stride, across, down } = cut;
        path.run(Sharpen { source, at, stride, width, rows: h, across, down, depth, out, middle });
    }
    let _step = step::enter(if N == 8 { Step::MixLuma } else { Step::MixChroma });
    path.run(Mix { rows, stride, x, w, h, first: &pred[0], second: &pred[1], depth, how });
}

impl<P: Pixel> Dec<'_, P> {
    /// 8.5.3.3: prediktionen för ett block ur dess rörelse, skriven i bilden.
    pub(super) fn predict(&mut self, x: usize, y: usize, w: usize, h: usize, motion: &MvField) {
        let _step = step::enter(Step::Motion);
        let used = [motion.ref_idx[0] >= 0, motion.ref_idx[1] >= 0];
        let both = used[0] && used[1];
        let weights = self.header.weights.as_deref().filter(|_| self.slice_refs.weighted);
        for list in 0..2 {
            if used[list] {
                // Raderna som läses ska vara färdiga i referensbilden. Ett
                // block ovanför bilden läser dess översta rad.
                let reach = y as isize + (isize::from(motion.mv[list][1]) >> 2) + h as isize + 8;
                self.refs[usize::from(motion.pic[list])].frame.wait(reach.clamp(1, self.height as isize) as usize);
            }
        }
        // Listorna som används, den första först.
        let lists = [usize::from(!used[0]), 1];
        for c in 0..if self.chroma != 0 { 3 } else { 1 } {
            let (sx, sy) = if c == 0 { (0, 0) } else { (self.sx, self.sy) };
            let depth = if c == 0 { self.depth_luma } else { self.depth_chroma };
            let (xc, yc, wc, hc) = (x >> sx, y >> sy, w >> sx, h >> sy);
            let shift1 = 14 - depth;
            let how = match weights {
                None if both => Blend::Two { shift: shift1 + 1 },
                None => Blend::One { shift: shift1 },
                Some(table) => {
                    // 8.5.3.3.4.3
                    let high = self.sps.range.high_precision_offsets_enabled;
                    let offset_shift = if high { 0 } else { depth - 8 };
                    let denom = if c == 0 { table.luma_log2_denom } else { table.chroma_log2_denom };
                    let log2 = u32::from(denom) + shift1;
                    let weight = |list: usize| {
                        let entry = table.lists[list].get(motion.ref_idx[list].max(0) as usize).copied().unwrap_or_default();
                        let (weight, offset) = if c == 0 { entry.luma } else { entry.chroma[c - 1] };
                        (i32::from(weight), i32::from(offset) << offset_shift)
                    };
                    if both {
                        let ((w0, o0), (w1, o1)) = (weight(0), weight(1));
                        Blend::WeightedTwo { weights: [w0, w1], offset: o0 + o1 + 1, log2 }
                    } else {
                        let (weight, offset) = weight(lists[0]);
                        Blend::WeightedOne { weight, offset, log2 }
                    }
                }
            };
            let scratch = &mut *self.scratch;
            let [edge0, edge1] = &mut scratch.edge;
            let stride = self.planes[c].stride;
            let place = Place { rows: self.planes[c].rows_mut(yc, hc), stride, x: xc, w: wc, h: hc };
            let (refs, path) = (&self.refs, self.path);
            let plane = |list: usize| &refs[usize::from(motion.pic[list])].planes[c];
            // (8-210) och (8-211): färgen räknar i åttondelar av en punkt.
            macro_rules! build {
                ($filters:expr, $fraction:expr, $vector:expr) => {{
                    let vector = $vector;
                    let cuts = [
                        Some(cut(plane(lists[0]), $filters, $fraction, [xc, yc], [wc, hc], vector(lists[0]), edge0)),
                        both.then(|| cut(plane(1), $filters, $fraction, [xc, yc], [wc, hc], vector(1), edge1)),
                    ];
                    build(path, place, cuts, how, depth, &mut scratch.pred, &mut scratch.middle);
                }};
            }
            let mv = |list: usize| motion.mv[list].map(i32::from);
            if c == 0 {
                build!(&LUMA, 2, mv);
            } else {
                build!(&CHROMA, 3, |list: usize| {
                    let mv = mv(list);
                    [mv[0] << (1 - sx), mv[1] << (1 - sy)]
                });
            }
        }
    }
}

#[cfg(test)]
mod prov {
    use super::*;

    struct Random(u64);

    impl Random {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 7;
            self.0 ^= self.0 << 17;
            self.0
        }

        fn below(&mut self, limit: usize) -> usize {
            (self.next() % limit as u64) as usize
        }
    }

    const STRIDE: usize = 80;

    /// 8.5.3.3.3 med vanliga heltal: prediktionen i en punkt, utan att
    /// något kapas på vägen. Filtret är noll där punkten är hel.
    fn model<const N: usize>(source: &[i64], at: usize, taps: [Option<&[i8; N]>; 2], depth: u32) -> i64 {
        let line = |at: usize, taps: &[i8; N], step: usize| -> i64 { (0..N).map(|k| i64::from(taps[k]) * source[at + k * step]).sum() };
        match taps {
            [None, None] => source[at] << (14 - depth),
            [Some(across), None] => line(at, across, 1) >> (depth - 8),
            [None, Some(down)] => line(at, down, STRIDE) >> (depth - 8),
            [Some(across), Some(down)] => (0..N).map(|k| i64::from(down[k]) * (line(at + k * STRIDE, across, 1) >> (depth - 8))).sum::<i64>() >> 6,
        }
    }

    /// Ett block ur två slumpade bilder genom filtren och sammanvägningen,
    /// mot standardens formler räknade med stora heltal. `worst` lägger
    /// punkterna så att filtren ger sitt största tal.
    fn compare<P: Pixel, const N: usize>(r: &mut Random, depth: u32, filters: &'static [[i8; N]], worst: bool) {
        let (width, rows, at) = (8 * (1 + r.below(8)), 1 + r.below(64), r.below(9));
        let w = width - r.below(8);
        let most = (1i64 << depth) - 1;
        let pick = |r: &mut Random| match r.below(4) {
            0 => None,
            _ if worst => Some(&filters[filters.len() / 2]),
            _ => Some(&filters[1 + r.below(filters.len() - 1)]),
        };
        let mut sources = Vec::new();
        let mut taps = Vec::new();
        for _ in 0..2 {
            let chosen = [pick(r), pick(r)];
            // Skivan är precis så lång som filtren får läsa.
            let tall = rows + if chosen[1].is_some() { N - 1 } else { 0 };
            let wide = width + if chosen[0].is_some() { N - 1 } else { 0 };
            let extreme = worst || r.below(4) == 0;
            let source: Vec<i64> = (0..at + (tall - 1) * STRIDE + wide)
                .map(|i| {
                    let (x, y) = ((i + STRIDE - at % STRIDE) % STRIDE, i / STRIDE);
                    let sign = |taps: Option<&[i8; N]>, k: usize| taps.is_none_or(|taps| taps[k % N] > 0);
                    match (worst, extreme) {
                        // Störst där båda filtren har samma tecken.
                        (true, _) => [0, most][usize::from(sign(chosen[0], x) == sign(chosen[1], y))],
                        (false, true) => [0, most][r.below(2)],
                        (false, false) => (r.next() % (most as u64 + 1)) as i64,
                    }
                })
                .collect();
            sources.push(source);
            taps.push(chosen);
        }
        let taps: [[Option<&'static [i8; N]>; 2]; 2] = [taps[0], taps[1]];
        // Vikterna i 8.5.3.3.4.3, och ibland inga.
        let shift1 = 14 - depth;
        let log2 = shift1 + r.below(8) as u32;
        let weight = |r: &mut Random| (r.below(256) as i32 - 128, (r.below(256) as i32 - 128) << (depth - 8));
        let ((w0, o0), (w1, o1)) = (weight(r), weight(r));
        let blends = [
            Blend::One { shift: shift1 },
            Blend::Two { shift: shift1 + 1 },
            Blend::WeightedOne { weight: w0, offset: o0, log2 },
            Blend::WeightedTwo { weights: [w0, w1], offset: o0 + o1 + 1, log2 },
        ];
        let how = blends[r.below(4)];
        let clip = |value: i64| value.clamp(0, most);
        for path in Path::all() {
            let mut pred = [vec![0i16; PRED * 64], vec![0i16; PRED * 64]];
            for ((source, &taps), pred) in sources.iter().zip(&taps).zip(pred.iter_mut()) {
                let source: Vec<P> = source.iter().map(|&sample| P::from_i32(sample as i32)).collect();
                let mut middle = vec![0i16; PRED * TALL];
                let [across, down] = taps;
                path.run(Sharpen { source: &source, at, stride: STRIDE, width, rows, across, down, depth, out: pred, middle: &mut middle });
            }
            let mut picture = vec![P::default(); rows * STRIDE];
            path.run(Mix { rows: &mut picture, stride: STRIDE, x: 3, w, h: rows, first: &pred[0], second: &pred[1], depth, how });
            // Och hela vägen, där en del steg slås ihop eller hoppas över.
            let blocks: Vec<Vec<P>> = sources.iter().map(|source| source.iter().map(|&sample| P::from_i32(sample as i32)).collect()).collect();
            let one = matches!(how, Blend::One { .. } | Blend::WeightedOne { .. });
            let cuts = [0, 1].map(|i| {
                (i == 0 || !one).then(|| Cut { source: &blocks[i], at, stride: STRIDE, across: taps[i][0], down: taps[i][1] })
            });
            let mut built = vec![P::default(); (rows - 1) * STRIDE + 3 + w];
            let place = Place { rows: &mut built, stride: STRIDE, x: 3, w, h: rows };
            let mut dirty = [[r.next() as i16; PRED * 64]; 2];
            build(path, place, cuts, how, depth, &mut dirty, &mut vec![r.next() as i16; PRED * TALL]);
            built.resize(picture.len(), P::default());
            assert!(built == picture, "djup {depth} väg {path:?} värst {worst} bredd {w} rader {rows} filter {taps:?}");
            // Bredvid blocket får inget skrivas.
            assert!(picture.chunks(STRIDE).all(|row| row[..3].iter().chain(&row[3 + w..]).all(|&dot| dot == P::default())));
            for y in 0..rows {
                for x in 0..w {
                    let p: Vec<i64> = (0..2).map(|list| model(&sources[list], at + y * STRIDE + x, taps[list], depth)).collect();
                    let expected = match how {
                        Blend::One { shift } => clip((p[0] + (1 << shift >> 1)) >> shift),
                        Blend::Two { shift } => clip((p[0] + p[1] + (1 << shift >> 1)) >> shift),
                        Blend::WeightedOne { weight, offset, log2 } => {
                            clip(((p[0] * i64::from(weight) + (1 << log2 >> 1)) >> log2) + i64::from(offset))
                        }
                        Blend::WeightedTwo { weights, offset, log2 } => clip(
                            (p[0] * i64::from(weights[0]) + p[1] * i64::from(weights[1]) + (i64::from(offset) << log2)) >> (log2 + 1),
                        ),
                    };
                    let got = i64::from(picture[y * STRIDE + 3 + x].to_i32());
                    assert_eq!(got, expected, "djup {depth} väg {path:?} värst {worst} bredd {w} rader {rows} punkt {x},{y} filter {taps:?}");
                }
            }
        }
    }

    /// Alla vägar ger standardens tal, också när
    /// två filter efter varandra går över 16 bitar.
    #[test]
    fn interpolationen_mot_standardens_formler() {
        let mut r = Random(0x2545_f491_4f6c_dd1d);
        for round in 0..2400 {
            let worst = round % 8 == 7;
            match round % 4 {
                0 => {
                    compare::<u8, 8>(&mut r, 8, &LUMA, worst);
                    compare::<u8, 4>(&mut r, 8, &CHROMA, worst);
                }
                n => {
                    compare::<u16, 8>(&mut r, [9, 10, 12][n - 1], &LUMA, worst);
                    compare::<u16, 4>(&mut r, [9, 10, 12][n - 1], &CHROMA, worst);
                }
            }
        }
    }
}
