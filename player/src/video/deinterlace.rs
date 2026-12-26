//! Avflätning. En sammanflätad bild är två halvbilder från olika ögonblick,
//! var och en med varannan rad. Här blir varje halvbild en hel bild, så att
//! 25 sammanflätade bilder blir 50 hela.
//!
//! En rad som saknas finns i halvbilderna precis före och efter. Står bilden
//! still tas den därifrån, med full skärpa. Rör den sig räknas den fram ur
//! raderna intill, längs den kant som passar bäst. Däremellan får det senare
//! bara avvika så mycket som rörelsen motiverar.
//!
//! Film skickas ofta som hela bilder, fast märkta som sammanflätade. Rutor där
//! halvbilderna redan passar ihop lämnas därför som de är.
//!
//! Koden här är den enkla. `fast` ger samma svar med processorns breda
//! register, och används där de finns.
mod fast;

use super::lanes::Path;
use super::stock::{Frame, Stock};
use super::{Picture, Pixels, Plane, Samples, View};
use std::sync::Arc;
use std::ops::{Add, BitAnd, BitOr, Mul, Neg, Not, Shl, Shr, Sub};

/// Så långt åt sidan söks lutande kanter, i bildpunkter.
const REACH: usize = 3;

/// En bildpunkt, och talen som räcker att räkna i.
trait Sample: Copy + Default + 'static {
    type Wide: Wide;
    fn wide(self) -> Self::Wide;
    fn narrow(value: Self::Wide) -> Self;
    fn view<'a>(view: &View<'a>) -> &'a [Self];
}

trait Wide:
    Copy + Ord + Default + From<i16> + Into<i32> + Add<Output = Self> + Sub<Output = Self> + Mul<Output = Self> + Neg<Output = Self>
    + Not<Output = Self> + BitAnd<Output = Self> + BitOr<Output = Self> + Shl<u32, Output = Self> + Shr<u32, Output = Self>
{
}

impl Wide for i16 {}
impl Wide for i32 {}

macro_rules! sample {
    ($sample:ty, $wide:ty, $kind:ident) => {
        impl Sample for $sample {
            type Wide = $wide;
            #[inline(always)]
            fn wide(self) -> $wide {
                self.into()
            }
            #[inline(always)]
            fn narrow(value: $wide) -> Self {
                value as Self
            }
            fn view<'a>(view: &View<'a>) -> &'a [Self] {
                let Samples::$kind(samples) = view.samples else { unreachable!("bilderna har samma format") };
                samples
            }
        }
    };
}
sample!(u8, i16, U8);
sample!(u16, i32, U16);

#[inline(always)]
fn abs<W: Wide>(value: W) -> W {
    value.max(-value)
}

/// Tre bilder i följd av samma format, varav den i mitten avflätas.
#[derive(Clone, Copy)]
pub struct Around<'a> {
    /// Den egna bilden duger när ingen annan finns.
    pub before: &'a Picture,
    pub this: &'a Picture,
    pub after: &'a Picture,
}

/// Minnet som de färdiga bilderna turas om med, för de två sorternas punkter.
#[derive(Clone, Default)]
pub struct Stocks {
    bytes: Stock<u8>,
    words: Stock<u16>,
}

/// En bild färdig att avflätas.
pub struct Deinterlacer<'a> {
    around: Around<'a>,
    whole: Whole,
    path: Path,
    stocks: Stocks,
}

impl<'a> Deinterlacer<'a> {
    pub fn new(around: Around<'a>) -> Self {
        Self::reusing(around, &Stocks::default())
    }

    /// Lägger bilderna i minne från tidigare bilder.
    pub fn reusing(around: Around<'a>, stocks: &Stocks) -> Self {
        Self::with(around, stocks, Path::chosen())
    }

    /// Alla vägar ger samma bild.
    fn with(around: Around<'a>, stocks: &Stocks, path: Path) -> Self {
        let whole = match around.this.plane(0).samples {
            Samples::U8(_) => Whole::find::<u8>(&around, path),
            Samples::U16(_) => Whole::find::<u16>(&around, path),
        };
        Self { whole, around, path, stocks: stocks.clone() }
    }

    /// Gör en hel bild av halvbilden som visas först, eller som visas sist.
    pub fn picture(&self, second: bool) -> Pixels {
        match self.around.this.plane(0).samples {
            Samples::U8(_) => self.frame(second, &self.stocks.bytes).pixels(),
            Samples::U16(_) => self.frame(second, &self.stocks.words).pixels(),
        }
    }

    fn frame<T: Sample>(&self, second: bool, stock: &Stock<T>) -> Arc<Frame<T>> {
        let mut planes = stock.take([0, 1, 2].map(|index| {
            let view = self.around.this.plane(index);
            (view.width, view.height)
        }));
        self.planes(second, &mut planes);
        Arc::new(Frame::new(planes, stock.clone()))
    }

    fn planes<T: Sample>(&self, second: bool, out: &mut [Plane<T>; 3]) {
        let Around { before, this, after } = self.around;
        let format = &this.format;
        for (index, out) in out.iter_mut().enumerate() {
            let [before, this, after] = [before, this, after].map(|p| Lines::<T>::of(p, index));
            // Halvbilderna av andra slaget, precis före och efter.
            let (past, future) = if second { (this, after) } else { (before, this) };
            let bottom = self.around.this.top_first == second;
            let shift = if index == 0 { (0, 0) } else { format.sampling.shift() };
            Job { before, this, after, past, future, bottom, shift, extra: format.bits(index).saturating_sub(8) }.run(&self.whole, self.path, &mut out.data);
        }
    }
}

/// Raderna i ett plan.
struct Lines<'a, T> {
    samples: &'a [T],
    stride: usize,
    width: usize,
    height: usize,
}

impl<T> Clone for Lines<'_, T> {
    fn clone(&self) -> Self {
        *self
    }
}
impl<T> Copy for Lines<'_, T> {}

impl<'a, T: Sample> Lines<'a, T> {
    fn of(picture: &'a Picture, index: usize) -> Self {
        let view = picture.plane(index);
        Self { samples: T::view(&view), stride: view.stride, width: view.width, height: view.height }
    }

    fn row(&self, y: usize) -> &'a [T] {
        &self.samples[y * self.stride..][..self.width]
    }
}

struct Job<'a, T> {
    before: Lines<'a, T>,
    this: Lines<'a, T>,
    after: Lines<'a, T>,
    past: Lines<'a, T>,
    future: Lines<'a, T>,
    bottom: bool,
    /// Log2 av hur mycket mindre planet är än ljusstyrkan, som rutorna är
    /// räknade i.
    shift: (usize, usize),
    /// Bitar utöver åtta.
    extra: u32,
}

impl<T: Sample> Job<'_, T> {
    fn run(&self, whole: &Whole, path: Path, out: &mut [T]) {
        let (stride, rows) = (self.this.width, self.this.height);
        if rows < 2 {
            (0..rows).for_each(|y| out.copy_from_slice(self.this.row(y)));
            return;
        }
        let mut edges = Edges::<T>::new(stride, self.extra);
        for (y, line) in out.chunks_exact_mut(stride).enumerate() {
            let whole = whole.row(y << self.shift.1);
            if (y % 2 == 1) == self.bottom || whole.iter().all(|&w| w) {
                line.copy_from_slice(self.this.row(y));
                continue;
            }
            // Raderna intill hör till den egna halvbilden. Vid kanten finns bara en.
            let above = if y > 0 { y - 1 } else { y + 1 };
            let below = if y + 1 < rows { y + 1 } else { y - 1 };
            let far_above = if above >= 2 { above - 2 } else { above };
            let far_below = if below + 2 < rows { below + 2 } else { below };
            let own = [far_above, above, below, far_below].map(|y| self.this.row(y));
            let times = [self.past.row(y), self.future.row(y)];
            edges.pad(own[1], own[2]);
            let width = WIDE >> self.shift.0;
            let row = fast::Row {
                out: &mut *line,
                padded: [&edges.padded[0], &edges.padded[1]],
                far: [own[0], own[3]],
                times,
                before: [above, below].map(|y| self.before.row(y)),
                after: [above, below].map(|y| self.after.row(y)),
                whole,
                block: width,
                extra: self.extra,
            };
            if !row.run(path) {
                straight(&mut edges.best, own);
                edges.lean();
                blend(
                    line,
                    &edges.best,
                    times,
                    [above, below].map(|y| [self.before.row(y), self.this.row(y), self.after.row(y)]),
                    (T::Wide::from(256) << self.extra) - T::Wide::from(1),
                );
            }
            let blocks = line.chunks_mut(width).zip(self.this.row(y).chunks(width));
            for ((line, this), _) in blocks.zip(whole).filter(|(_, whole)| **whole) {
                line.copy_from_slice(this);
            }
        }
    }
}

/// Rutornas storlek i ljusstyrka.
const WIDE: usize = 32;
const HIGH: usize = 16;

/// Vilka rutor som redan är hela bilder.
struct Whole {
    blocks: Vec<bool>,
    across: usize,
}

impl Whole {
    /// Halvbilder från samma ögonblick passar ihop med varandra men inte med
    /// grannarna. I riktigt sammanflätad bild är det lika långt åt båda håll,
    /// och i stilla bild passar allt.
    fn find<T: Sample>(around: &Around, path: Path) -> Self {
        let extra = around.this.format.bits(0).saturating_sub(8);
        let top_first = around.this.top_first;
        let [before, this, after] = [around.before, around.this, around.after].map(|p| Lines::<T>::of(p, 0));
        let rows = this.height;
        let across = this.width.div_ceil(WIDE);
        let mut blocks = Vec::with_capacity(across * rows.div_ceil(HIGH));
        let mut combs = vec![[0u32; 3]; across];
        let mut changes = vec![[0u32; 2]; across];
        for top in (0..rows).step_by(HIGH) {
            combs.fill([0; 3]);
            changes.fill([0; 2]);
            let first = if top_first { top + 2 } else { top + 1 };
            for y in (first..rows.min(top + HIGH + 1)).step_by(2).filter(|y| y + 1 < rows) {
                let near = [y - 1, y, y + 1];
                let measure = fast::Measure {
                    this: near.map(|y| this.row(y)),
                    before: near.map(|y| before.row(y)),
                    after: [y - 1, y].map(|y| after.row(y)),
                    combs: &mut combs,
                    changes: &mut changes,
                };
                // En ruta som inte är hel i högerkanten får den enkla koden.
                let done = measure.run(path, extra);
                let left = done * WIDE;
                if left == this.width {
                    continue;
                }
                let (combs, changes) = (&mut combs[done..], &mut changes[done..]);
                let pairs = [(this, this), (this, before), (after, this)];
                for (i, (own, other)) in pairs.into_iter().enumerate() {
                    comb(combs, i, &own.row(y)[left..], &other.row(y - 1)[left..], &other.row(y + 1)[left..]);
                }
                for y in [y - 1, y] {
                    change(changes, 0, &this.row(y)[left..], &before.row(y)[left..]);
                    change(changes, 1, &this.row(y)[left..], &after.row(y)[left..]);
                }
            }
            let (least, still) = (((WIDE * HIGH / 2) as u32) << extra, STILL << extra);
            blocks.extend(combs.iter().zip(&changes).map(|(&[own, back, ahead], &[was, will])| {
                let fits = |other: u32| other > least && own * MATCH < other;
                // Är bilden likadan åt ena hållet räcker det med det andra.
                (fits(back) || was < still) && (fits(ahead) || will < still) && fits(back.max(ahead))
            }));
        }
        Self { blocks, across }
    }

    /// Rutorna längs en rad i ljusstyrkan.
    fn row(&self, y: usize) -> &[bool] {
        &self.blocks[y / HIGH * self.across..][..self.across]
    }
}

/// Största sammanlagda ändring i en ruta som räknas som likadan.
const STILL: u32 = 32;
/// Så många gånger bättre måste den egna bilden passa ihop.
const MATCH: u32 = 3;

/// Lägger ihop hur mycket en rad sticker ut från båda sina grannar.
#[inline(never)]
fn comb<T: Sample>(sums: &mut [[u32; 3]], index: usize, own: &[T], above: &[T], below: &[T]) {
    let lines = own.chunks(WIDE).zip(above.chunks(WIDE)).zip(below.chunks(WIDE));
    for (sum, ((own, above), below)) in sums.iter_mut().zip(lines) {
        let mut total = T::Wide::default();
        for ((&own, &above), &below) in own.iter().zip(above).zip(below) {
            let (a, b) = (own.wide() - above.wide(), own.wide() - below.wide());
            total = total + a.min(b).max(-a.max(b)).max(T::Wide::default());
        }
        sum[index] += total.into() as u32;
    }
}

/// Lägger ihop hur mycket en rad har ändrats.
#[inline(never)]
fn change<T: Sample>(sums: &mut [[u32; 2]], index: usize, this: &[T], other: &[T]) {
    for (sum, (this, other)) in sums.iter_mut().zip(this.chunks(WIDE).zip(other.chunks(WIDE))) {
        sum[index] += this.iter().zip(other).fold(0, |sum, (&a, &b)| sum + abs(a.wide() - b.wide()).into() as u32);
    }
}

/// Räknar fram raden rakt lodrätt ur fyra rader i den egna halvbilden.
#[inline(never)]
fn straight<T: Sample>(out: &mut [T::Wide], own: [&[T]; 4]) {
    let n = out.len();
    let [a, b, c, d] = own.map(|r| &r[..n]);
    let (nine, eight) = (T::Wide::from(9), T::Wide::from(8));
    for x in 0..n {
        out[x] = (nine * (b[x].wide() + c[x].wide()) - a[x].wide() - d[x].wide() + eight) >> 4;
    }
}

/// Väger det framräknade mot det som fanns i halvbilderna intill i tiden.
#[inline(never)]
fn blend<T: Sample>(out: &mut [T], guess: &[T::Wide], [past, future]: [&[T]; 2], [above, below]: [[&[T]; 3]; 2], most: T::Wide) {
    let n = out.len();
    let (guess, past, future) = (&guess[..n], &past[..n], &future[..n]);
    let ([a0, a1, a2], [b0, b1, b2]) = (above.map(|r| &r[..n]), below.map(|r| &r[..n]));
    let wide = T::wide;
    let (zero, one) = (T::Wide::default(), T::Wide::from(1));
    for x in 0..n {
        let still = (wide(past[x]) + wide(future[x]) + one) >> 1;
        // Hur mycket har punkten och dess grannar ändrats?
        let own = abs(wide(past[x]) - wide(future[x]));
        let back = abs(wide(a0[x]) - wide(a1[x])) + abs(wide(b0[x]) - wide(b1[x]));
        let ahead = abs(wide(a2[x]) - wide(a1[x])) + abs(wide(b2[x]) - wide(b1[x]));
        let motion = (own.max(back).max(ahead) + one) >> 1;
        out[x] = T::narrow(guess[x].max(still - motion).min(still + motion).max(zero).min(most));
    }
}

/// Byter ut den raka uträkningen där en lutande kant passar tydligt bättre.
struct Edges<T: Sample> {
    padded: [Vec<T>; 2],
    best: Vec<T::Wide>,
    cost: Vec<T::Wide>,
    difference: Vec<T::Wide>,
    /// Bitar utöver åtta.
    extra: u32,
}

/// Punkter utanför kanten, så att sökningen inte behöver bry sig om den.
const PAD: usize = REACH + 1;

impl<T: Sample> Edges<T> {
    fn new(width: usize, extra: u32) -> Self {
        let padded = || vec![T::default(); width + 2 * PAD];
        let wide = |width| vec![T::Wide::default(); width];
        Self {
            padded: [padded(), padded()],
            best: wide(width),
            cost: wide(width),
            difference: wide(width + 2),
            extra,
        }
    }

    fn pad(&mut self, above: &[T], below: &[T]) {
        let width = above.len();
        for (padded, source) in self.padded.iter_mut().zip([above, below]) {
            padded[..PAD].fill(source[0]);
            padded[PAD + width..].fill(source[width - 1]);
            padded[PAD..PAD + width].copy_from_slice(source);
        }
    }

    fn lean(&mut self) {
        let width = self.best.len();
        let reach = REACH as isize;
        for lean in std::iter::once(0).chain((1..=reach).flat_map(|l| [-l, l])) {
            // Punkten ovanför `lean` åt ena hållet och under åt andra.
            let from = |lean: isize| (PAD as isize - 1 + lean) as usize;
            let above = &self.padded[0][from(lean)..][..width + 2];
            let below = &self.padded[1][from(-lean)..][..width + 2];
            differ(&mut self.difference, above, below);
            if lean == 0 {
                sum(&mut self.cost, &self.difference, T::Wide::from(DOUBT) << self.extra);
            } else {
                let penalty = T::Wide::from(PENALTY * (1 + lean.unsigned_abs() as i16)) << self.extra;
                choose::<T>(&mut self.best, &mut self.cost, &self.difference, &above[1..], &below[1..], penalty);
            }
        }
    }
}

/// Rakt lodrätt gäller om inte en lutning passar mycket bättre: skillnaden
/// ska vara under en bråkdel av den raka, och ytterligare en bit därunder.
const SHARE: u32 = 2;
const DOUBT: i16 = 12;
/// Och varje steg utåt ska löna sig för sig.
const PENALTY: i16 = 4;

#[inline(never)]
fn differ<T: Sample>(out: &mut [T::Wide], above: &[T], below: &[T]) {
    for ((d, &a), &b) in out.iter_mut().zip(above).zip(below) {
        *d = abs(a.wide() - b.wide());
    }
}

#[inline(never)]
fn sum<W: Wide>(cost: &mut [W], difference: &[W], doubt: W) {
    let n = cost.len();
    let (left, middle, right) = (&difference[..n], &difference[1..][..n], &difference[2..][..n]);
    for x in 0..n {
        let straight = left[x] + middle[x] + right[x];
        cost[x] = (straight >> SHARE) - doubt;
    }
}

#[inline(never)]
fn choose<T: Sample>(best: &mut [T::Wide], cost: &mut [T::Wide], difference: &[T::Wide], above: &[T], below: &[T], penalty: T::Wide) {
    let n = best.len();
    let (cost, above, below) = (&mut cost[..n], &above[..n], &below[..n]);
    let (left, middle, right) = (&difference[..n], &difference[1..][..n], &difference[2..][..n]);
    for x in 0..n {
        let new = left[x] + middle[x] + right[x] + penalty;
        let value = (above[x].wide() + below[x].wide() + T::Wide::from(1)) >> 1;
        let better = -T::Wide::from(i16::from(new < cost[x]));
        best[x] = (value & better) | (best[x] & !better);
        cost[x] = new.min(cost[x]);
    }
}

#[cfg(test)]
mod prov {
    use super::*;
    use crate::video::{Kind, Sampling, VideoFormat};

    /// Bilder där vissa rutor står still, vissa rör sig med lutande kanter,
    /// vissa är hela bilder och vissa är brus och ytterlägen.
    fn picture<T: Sample>(size: (usize, usize), sampling: Sampling, extra: u32, time: usize, seed: u64) -> Picture
    where
        Pixels: From<[Plane<T>; 3]>,
    {
        let mut state = seed;
        let mut next = move || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state as usize >> 9
        };
        let depth = 8 + extra as u8;
        let format = VideoFormat { width: size.0, height: size.1, sampling, depth: (depth, depth), ..VideoFormat::default() };
        let most = (256 << extra) - 1;
        let planes = [0, 1, 2].map(|index| {
            let (width, height) = format.plane(index);
            let stride = width + 5;
            let mut data = vec![T::default(); stride * height];
            for y in 0..height {
                for x in 0..width {
                    let when = match (x / 40 + y / 24) % 5 {
                        0 => 0,
                        1 => 2 * time,
                        _ => 2 * time + y % 2,
                    };
                    let value = match (x / 40 + y / 24) % 5 {
                        4 => [0, most, next() % (most + 1), next() % 3][next() % 4],
                        3 => (x + y / 2 + 5 * when) / 6 % 2 * most,
                        _ => ((x * 3 + y * 7 + when * 11) << extra) % (most + 1) / 2 + next() % 3,
                    };
                    data[y * stride + x] = T::narrow(T::Wide::from(value as i16));
                }
            }
            Plane { data, stride }
        });
        Picture { format, kind: Kind::I, pixels: planes.into(), pts: None, progressive: false, top_first: true, repeat_first: false, damaged: false, dolby: None }
    }

    fn compare<T: Sample + PartialEq>(size: (usize, usize), sampling: Sampling, extra: u32, seed: u64)
    where
        Pixels: From<[Plane<T>; 3]>,
    {
        let [before, this, after] = [0, 1, 2].map(|time| picture::<T>(size, sampling, extra, time, seed + time as u64));
        let around = Around { before: &before, this: &this, after: &after };
        let make = |path| {
            let one = Deinterlacer::with(around, &Stocks::default(), path);
            (one.whole.blocks.clone(), [false, true].map(|second| one.frame(second, &Stock::<T>::default())))
        };
        let wanted = make(Path::PLAIN);
        for path in Path::all() {
            let got = make(path);
            assert!(got.0 == wanted.0, "{path:?} {size:?} {extra}: rutorna");
            for (got, wanted) in got.1.iter().flat_map(|f| &f.planes).zip(wanted.1.iter().flat_map(|f| &f.planes)) {
                assert!(got.data == wanted.data, "{path:?} {size:?} {extra}: punkterna");
            }
        }
    }

    #[test]
    fn alla_vägar_ger_samma_bild() {
        for (i, size) in [(320, 96), (330, 98), (40, 34), (18, 16), (14, 10), (322, 50)].into_iter().enumerate() {
            for sampling in [Sampling::C420, Sampling::C422, Sampling::C444] {
                let seed = 77 + 1000 * i as u64;
                compare::<u8>(size, sampling, 0, seed);
                compare::<u16>(size, sampling, 2, seed);
                compare::<u16>(size, sampling, 4, seed);
            }
        }
    }
}
