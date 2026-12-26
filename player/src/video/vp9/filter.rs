//! Kantfiltret som jämnar ut skarvarna mellan block (8.8).
use super::frame::{Pixel, Raw};
use super::header::Header;
use super::simd::Eight;
use super::probs::{TX_16X16, TX_4X4, TX_8X8};
use super::tile::{Block, HIGH_8, WIDE_8};

/// Det filtret vill veta om en ruta om 8x8.
#[derive(Clone, Copy, Default)]
struct Cell {
    level: u8,
    size: u8,
    tx: u8,
    uv_tx: u8,
    /// Skarvarna inuti blocket ska också filtreras.
    inside: bool,
}

/// Gränserna för en styrka (8.8.4).
#[derive(Clone, Copy, Default)]
pub struct Limits {
    pub limit: i32,
    pub edge: i32,
    pub thresh: i32,
}

/// En rad av rutor om 64x64 att filtrera.
#[derive(Default)]
pub struct Rows {
    cells: Vec<Cell>,
    limits: Vec<Limits>,
    mi_cols: usize,
    mi_rows: usize,
    row: usize,
    shift: (usize, usize),
    depth: u8,
}

/// Bredast filter för en skarv: 4, 8 eller 16 punkter, eller inget.
const NONE: u8 = 3;

impl Rows {
    /// `row` är första raden i rutor om 8x8.
    pub fn begin(&mut self, h: &Header, row: usize) {
        (self.mi_cols, self.mi_rows) = h.mi();
        self.row = row;
        self.shift = (h.format.sx.into(), h.format.sy.into());
        self.depth = h.format.depth;
        self.cells.clear();
        self.cells.resize(8 * self.mi_cols, Cell::default());
        let sharpness = i32::from(h.loop_filter.sharpness);
        self.limits.clear();
        self.limits.extend((0..64).map(|level: i32| {
            let shift = if sharpness > 4 { 2 } else { i32::from(sharpness > 0) };
            let mut limit = level >> shift;
            if sharpness > 0 {
                limit = limit.min(9 - sharpness);
            }
            let limit = limit.max(1);
            Limits { limit, edge: 2 * (level + 2) + limit, thresh: level >> 4 }
        }));
    }

    pub fn add(&mut self, b: &Block) {
        let size = usize::from(b.size);
        let (row, col) = (usize::from(b.row) - self.row, usize::from(b.col));
        let cell = Cell { level: b.level, size: b.size, tx: b.tx, uv_tx: b.uv_tx, inside: !b.skip || !b.inter() };
        let w = usize::from(WIDE_8[size]).min(self.mi_cols - col);
        for line in self.cells[row * self.mi_cols + col..].chunks_mut(self.mi_cols).take(HIGH_8[size].into()) {
            line[..w].fill(cell);
        }
    }

    /// Filtrerar en ruta om 64x64 med början i kolumn `col`. Alltid åtta
    /// punkter i taget, eller två gånger åtta med AVX2 (`double`) när
    /// två rutor bredvid varandra har samma sorts skarv: det som når utanför bilden syns inte och läses
    /// aldrig.
    ///
    /// # Safety
    /// Ingen annan får röra rutan och åtta punkter ovanför och till
    /// vänster om den så länge. Med `double` ska processorn ha AVX2.
    #[inline(always)]
    pub unsafe fn block<P: Pixel, V: Eight>(&self, planes: &[Raw<P>; 3], col: usize, double: bool) {
        for (index, plane) in planes.iter().enumerate() {
            let (sx, sy) = if index == 0 { (0, 0) } else { self.shift };
            // SAFETY: lovat av den som anropar.
            unsafe {
                self.columns::<P, V>(plane, index > 0, col, sx, sy, double);
                self.lines::<P, V>(plane, index > 0, col, sx, sy, double);
            }
        }
    }

    /// Hur skarven först i en ruta (`inner` är falskt) och den mitt i den
    /// ska filtreras. `along` är rutans läge i 64x64 tvärs skarven, och
    /// `at` dess läge i hela bilden, båda i rutor om 8x8.
    #[inline(always)]
    fn kind(cell: &Cell, colour: bool, sub: usize, wide: u8, at: usize, total: usize, inner: bool) -> u8 {
        let tx = if colour { cell.uv_tx } else { cell.tx };
        if inner {
            return if tx == TX_4X4 && cell.inside { TX_4X4 } else { NONE };
        }
        // Läget i planets egna rutor om 8x8.
        let step = (at & 7) >> sub;
        let size = usize::from(wide).max(1 << sub);
        // Storlekarna är jämna tvåpotenser.
        let block_edge = at & (size - 1) == 0;
        let tx_edge = step & ((1 << tx >> 1).max(1) - 1) == 0;
        if !(block_edge || tx_edge && cell.inside) {
            return NONE;
        }
        let mut kind = tx.min(TX_16X16);
        if tx == TX_4X4 && step & 3 == 0 {
            kind = TX_8X8;
        }
        if kind == TX_16X16 && sub == 1 && at == total - 1 {
            kind = TX_8X8;
        }
        kind
    }

    /// Sorten och gränserna för skarven i en ruta, om den finns: se `kind`.
    #[inline(always)]
    #[allow(clippy::too_many_arguments)]
    fn sort(&self, cell: Option<&Cell>, colour: bool, sub: usize, upright: bool, at: usize, total: usize, inner: bool) -> (u8, &Limits) {
        match cell {
            Some(cell) if cell.level != 0 => {
                let wide = if upright { WIDE_8 } else { HIGH_8 }[usize::from(cell.size)];
                (Self::kind(cell, colour, sub, wide, at, total, inner), &self.limits[usize::from(cell.level & 63)])
            }
            _ => (NONE, &self.limits[0]),
        }
    }

    /// Skarven i två rutor bredvid varandra längs den, från `at`, som ligger
    /// `next` ifrån varandra. En ruta utan skarv har sorten `NONE`.
    ///
    /// # Safety
    /// Som `edge`, för de rutor som har en skarv, och AVX2 finns om `double`.
    #[inline(always)]
    unsafe fn pair<P: Pixel, V: Eight>(
        &self,
        at: *mut P,
        next: usize,
        stride: usize,
        upright: bool,
        kinds: [(u8, &Limits); 2],
        double: bool,
    ) {
        let [first, second] = kinds;
        // SAFETY: lovat av den som anropar.
        unsafe {
            #[cfg(not(target_arch = "x86_64"))]
            let _ = double;
            #[cfg(target_arch = "x86_64")]
            if double && first.0 == second.0 && first.0 != NONE {
                edge_avx2::<P>([at, at.add(next)], stride, upright, first.0, [first.1, second.1], self.depth);
                return;
            }
            if first.0 != NONE {
                edge::<P, V>([at; 2], stride, upright, first.0, [first.1; 2], self.depth);
            }
            if second.0 != NONE {
                edge::<P, V>([at.add(next); 2], stride, upright, second.0, [second.1; 2], self.depth);
            }
        }
    }

    /// Lodräta skarvar.
    #[inline(always)]
    unsafe fn columns<P: Pixel, V: Eight>(&self, plane: &Raw<P>, colour: bool, col: usize, sx: usize, sy: usize, double: bool) {
        let end = (col + 8).min(self.mi_cols);
        for row in (self.row..(self.row + 8).min(self.mi_rows)).step_by(2 << sy) {
            let below = row + (1 << sy);
            let line = |row: usize| &self.cells[(row - self.row) * self.mi_cols..][..self.mi_cols];
            let (first, second) = (line(row), if below < self.mi_rows { line(below) } else { &[] });
            for c in (col..end).step_by(1 << sx) {
                let sort = |line: &[Cell], inner| self.sort(line.get(c), colour, sx, true, c, self.mi_cols, inner);
                // SAFETY: rutorna ligger i planet, och den andra finns om
                // den har en skarv.
                unsafe {
                    let at = plane.data.add((row * 8 >> sy) * plane.stride + (c * 8 >> sx));
                    if c > 0 {
                        self.pair::<P, V>(at, 8 * plane.stride, plane.stride, true, [sort(first, false), sort(second, false)], double);
                    }
                    // Mitten av rutan: i färgplanen börjar nästa kolumn där.
                    if sx == 0 || c + 1 < self.mi_cols {
                        self.pair::<P, V>(at.add(4), 8 * plane.stride, plane.stride, true, [sort(first, true), sort(second, true)], double);
                    }
                }
            }
        }
    }

    /// Vågräta skarvar.
    #[inline(always)]
    unsafe fn lines<P: Pixel, V: Eight>(&self, plane: &Raw<P>, colour: bool, col: usize, sx: usize, sy: usize, double: bool) {
        let end = (col + 8).min(self.mi_cols);
        for row in (self.row..(self.row + 8).min(self.mi_rows)).step_by(1 << sy) {
            let line = &self.cells[(row - self.row) * self.mi_cols..][..self.mi_cols];
            for inner in [false, true] {
                if if inner { sy == 1 && row + 1 >= self.mi_rows } else { row == 0 } {
                    continue;
                }
                for c in (col..end).step_by(2 << sx) {
                    let sort = |c: usize| {
                        // Sista halva rutan i färgplanen filtreras inte inuti.
                        let half = sx == 1 && c + 1 >= self.mi_cols;
                        let cell = if c >= end || (inner && half) { None } else { line.get(c) };
                        self.sort(cell, colour, sy, false, row, self.mi_rows, inner)
                    };
                    let kinds = [sort(c), sort(c + (1 << sx))];
                    let y = (row * 8 >> sy) + if inner { 4 } else { 0 };
                    // SAFETY: rutorna ligger i planet, med en ruta ovanför,
                    // och den andra finns om den har en skarv.
                    unsafe { self.pair::<P, V>(plane.data.add(y * plane.stride + (c * 8 >> sx)), 8, plane.stride, false, kinds, double) };
                }
            }
        }
    }
}

/// Räkningen i `edge`, med tal av sorten `$V`. Ett makro, för att AVX2 bara
/// kan läggas in på plats i en funktion som är byggd för det.
macro_rules! edge_steps {
    ($P:ident, $V:ty, $at:ident, $stride:ident, $upright:ident, $kind:ident, $l:ident, $depth:ident) => {{
        let up = $depth - 8;
        let all = |v: i32| <$V>::all((v << up) as i16);
        let two = |of: fn(&Limits) -> i32| <$V>::two($l.map(|l| (of(l) << up) as i16));
        let far = $kind == TX_16X16;
        // Punkterna före skarven och efter den, i ordning tvärs över.
        let mut line = [<$V>::all(0); 16];
        // SAFETY: lovat av den som anropar.
        unsafe {
            let load = |x: isize| <$V>::turn(std::array::from_fn(|y| <$V>::load_two($at.map(|at| at.add(y * $stride).offset(x).cast_const()))));
            match ($upright, far) {
                (true, true) => {
                    line[..8].copy_from_slice(&load(-8));
                    line[8..].copy_from_slice(&load(0));
                }
                (true, false) => line[4..12].copy_from_slice(&load(-4)),
                (false, _) => {
                    let range = if far { 0..16 } else { 4..12 };
                    for i in range {
                        line[i] = <$V>::load_two($at.map(|at| at.offset((i as isize - 8) * $stride as isize).cast_const()));
                    }
                }
            }
        }
        let [p3, p2, p1, p0, q0, q1, q2, q3] = std::array::from_fn(|i| line[i + 4]);
        let (inner_p, inner_q) = (p1.apart(p0), q1.apart(q0));
        let steps = p3.apart(p2).most(p2.apart(p1)).most(inner_p).most(inner_q).most(q2.apart(q1)).most(q3.apart(q2));
        let across = p0.apart(q0);
        let across = across.plus(across).plus(p1.apart(q1).down::<1>());
        // Satt där inget ska göras.
        let still = steps.above(two(|l| l.limit)).or(across.above(two(|l| l.edge)));
        let one = all(1);
        let moving = <$V>::all(-1).without(still);
        if !moving.any() {
            return;
        }
        let flat = |values: [$V; 4], middle: $V| {
            values.iter().fold(<$V>::all(0), |most, v| most.most(v.apart(middle)))
        };
        let mut flat3 = <$V>::all(0);
        if $kind != TX_4X4 {
            let most = flat([p1, p2, p3, p3], p0).most(flat([q1, q2, q3, q3], q0));
            flat3 = moving.without(most.above(one));
        }
        // 8.8.5.2
        let high = inner_p.most(inner_q).above(two(|l| l.thresh));
        let half = all(0x80);
        let (low, top) = (<$V>::all(0).minus(half), half.minus(<$V>::all(1)));
        let clamp = |v: $V| v.most(low).least(top);
        let [ps1, ps0, qs0, qs1] = [p1, p0, q0, q1].map(|v| v.minus(half));
        let apart = qs0.minus(ps0);
        let filter = clamp(ps1.minus(qs1)).and(high);
        let filter = clamp(filter.plus(apart).plus(apart).plus(apart)).without(still);
        let (a, b) = (clamp(filter.plus(<$V>::all(4))).down::<3>(), clamp(filter.plus(<$V>::all(3))).down::<3>());
        let c = a.plus(<$V>::all(1)).down::<1>().without(high);
        let narrow = [ps1.plus(c), ps0.plus(b), qs0.minus(a), qs1.minus(c)].map(|v| clamp(v).plus(half));
        let old = line;
        line[6..10].copy_from_slice(&narrow);
        let mut reach = 2;
        if flat3.any() {
            reach = 3;
            wide::<$V, 3>(&old, &mut line, flat3);
            if far {
                let most = flat(std::array::from_fn(|i| old[i]), p0).most(flat(std::array::from_fn(|i| old[12 + i]), q0));
                let flat7 = flat3.without(most.above(one));
                if flat7.any() {
                    reach = 7;
                    wide::<$V, 7>(&old, &mut line, flat7);
                }
            }
        }
        // SAFETY: lovat av den som anropar.
        unsafe {
            let save = |x: isize, block: [$V; 8]| {
                for (y, v) in <$V>::turn(block).into_iter().enumerate() {
                    v.store_two($at.map(|at| at.add(y * $stride).offset(x)));
                }
            };
            if !$upright {
                for i in 8 - reach..8 + reach {
                    line[i].store_two($at.map(|at| at.offset((i as isize - 8) * $stride as isize)));
                }
            } else if reach == 7 {
                save(-8, std::array::from_fn(|i| line[i]));
                save(0, std::array::from_fn(|i| line[8 + i]));
            } else {
                save(-4, std::array::from_fn(|i| line[4 + i]));
            }
        }
    }};
}

/// Filtrerar åtta punkter längs en skarv (8.8.5): lodrät om `upright`. När
/// `V` är två gånger åtta tal filtreras åtta från vardera platsen i `at`,
/// annars bara från den första.
///
/// # Safety
/// Åtta punkter på var sida ska finnas, fyra när `kind` är mindre än 16.
#[inline(always)]
unsafe fn edge<P: Pixel, V: Eight>(at: [*mut P; 2], stride: usize, upright: bool, kind: u8, l: [&Limits; 2], depth: u8) {
    edge_steps!(P, V, at, stride, upright, kind, l, depth)
}

/// `edge` med två gånger åtta tal.
///
/// # Safety
/// Som `edge`, och AVX2 finns.
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn edge_avx2<P: Pixel>(at: [*mut P; 2], stride: usize, upright: bool, kind: u8, l: [&Limits; 2], depth: u8) {
    edge_steps!(P, super::x86::Sixteen, at, stride, upright, kind, l, depth)
}

/// 8.8.5.3: medelvärdet av punkterna runt varje punkt, där masken är satt.
/// Skarven är mitt i `from`.
#[inline(always)]
fn wide<V: Eight, const N: usize>(from: &[V; 16], to: &mut [V; 16], mask: V) {
    let value = |i: isize| from[(i.clamp(-(N as isize) - 1, N as isize) + 8) as usize];
    let n = N as isize;
    // Fönstret flyttas en punkt i taget. Med tolv bitar behövs alla sexton
    // bitarna i summan, utan tecken.
    let mut sum = V::all(N as i16 + 1);
    for j in -n..=n {
        sum = sum.plus(value(j - n));
    }
    for i in -n..n {
        let total = sum.plus(value(i));
        let mean = if N == 3 { total.down_plain::<3>() } else { total.down_plain::<4>() };
        let place = &mut to[(i + 8) as usize];
        *place = place.choose(mean, mask);
        sum = sum.plus(value(i + n + 1)).minus(value(i - n));
    }
}
