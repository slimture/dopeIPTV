//! Kantfiltret som jämnar ut skarvarna mellan block (8.8).
use super::frame::{Pixel, Raw};
use super::header::Header;
use super::seam::Seams;
use super::simd::{Eight, Engine};
use super::probs::{TX_16X16, TX_4X4, TX_8X8};
use super::tile::{Block, HIGH_8, WIDE_8};

/// Bredden på filtret i en skarv, en byte per ruta om åtta punkter: 0 är
/// ingen skarv, sedan 4, 8 och 16 punkter.
const FOUR: u8 = 1;
pub(super) const TWO: u8 = 2;
pub(super) const WHOLE: u8 = 3;

/// Skarvarna i en ruta om 64x64, i ett plan. Varje tal är en rad av rutor om
/// 8x8 punkter i planet, med den första rutan i den lägsta byten.
#[derive(Clone, Copy, Default)]
struct Square {
    /// Lodräta: två för varje ruta, den i kanten och den mitt i.
    upright: [u128; 8],
    /// Vågräta: två rader för varje rad av rutor.
    flat: [u64; 16],
    level: [u64; 8],
    limit: [u64; 8],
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
    /// För varje ruta: ljuset och färgen.
    squares: Vec<[Square; 2]>,
    /// Gränsen för varje styrka.
    limits: Vec<u8>,
    mi_cols: usize,
    mi_rows: usize,
    row: usize,
    shift: (usize, usize),
    depth: u8,
}

/// Samma byte i de `count` första platserna.
#[inline(always)]
fn fill(value: u8, count: usize) -> u64 {
    (u64::from(value) * 0x0101_0101_0101_0101) & (u64::MAX >> (64 - 8 * count))
}

impl Rows {
    /// `row` är första raden i rutor om 8x8.
    pub fn begin(&mut self, h: &Header, row: usize) {
        (self.mi_cols, self.mi_rows) = h.mi();
        self.row = row;
        self.shift = (h.format.sx.into(), h.format.sy.into());
        self.depth = h.format.depth;
        self.squares.clear();
        self.squares.resize(self.mi_cols.div_ceil(8), Default::default());
        let sharpness = h.loop_filter.sharpness;
        self.limits.clear();
        self.limits.extend((0..64u8).map(|level| {
            let shift = if sharpness > 4 { 2 } else { u8::from(sharpness > 0) };
            let mut limit = level >> shift;
            if sharpness > 0 {
                limit = limit.min(9u8.saturating_sub(sharpness));
            }
            limit.max(1)
        }));
    }

    /// Lägger till skarvarna i ett block. Blocket ligger i en enda ruta.
    #[inline]
    pub fn add(&mut self, b: &Block) {
        if b.level == 0 {
            return;
        }
        self.plane::<false>(b, (0, 0));
        self.plane::<true>(b, self.shift);
    }

    #[inline(always)]
    fn plane<const COLOUR: bool>(&mut self, b: &Block, (sx, sy): (usize, usize)) {
        let size = usize::from(b.size);
        let (row, col) = (usize::from(b.row), usize::from(b.col));
        let (wide, high) = (WIDE_8[size], HIGH_8[size]);
        let (w, h) = (usize::from(wide).min(self.mi_cols - col), usize::from(high).min(self.mi_rows - row));
        // I planets egna rutor: de vars första ruta om 8x8 är med i blocket.
        let units = |from: usize, count: usize, shift: usize| {
            let first = (from & 7).div_ceil(1 << shift);
            (first, ((from & 7) + count).div_ceil(1 << shift) - first)
        };
        let ((x, across), (y, down)) = (units(col, w, sx), units(row, h, sy));
        if across == 0 || down == 0 {
            return;
        }
        let tx = if COLOUR { b.uv_tx } else { b.tx };
        let inside = !b.skip || !b.inter();
        let square = &mut self.squares[col / 8][usize::from(COLOUR)];

        // Lodräta skarvar, lika på alla blockets rader.
        let left = col & !7;
        let mut upright = 0u128;
        for i in x..x + across {
            let at = left + (i << sx);
            let mut two = 0;
            if at > 0 {
                two = u16::from(kind(tx, inside, sx, wide, at, self.mi_cols));
            }
            // Mitten av rutan: i färgplanen börjar nästa kolumn där.
            if tx == TX_4X4 && inside && (sx == 0 || at + 1 < self.mi_cols) {
                two |= u16::from(FOUR) << 8;
            }
            upright |= u128::from(two) << (16 * i);
        }
        let shift = 8 * x;
        let (level, limit) = (fill(b.level, across) << shift, fill(self.limits[usize::from(b.level & 63)], across) << shift);
        let top = self.row;
        // Sista halva rutan i färgplanen filtreras inte inuti.
        let half = sx == 1 && left + ((x + across - 1) << 1) + 1 >= self.mi_cols;
        let inner = if across > usize::from(half) { fill(FOUR, across - usize::from(half)) << shift } else { 0 };
        for i in y..(y + down).min(8) {
            square.upright[i] |= upright;
            square.level[i] |= level;
            square.limit[i] |= limit;
            let at = top + (i << sy);
            if at > 0 {
                square.flat[2 * i] |= fill(kind(tx, inside, sy, high, at, self.mi_rows), across) << shift;
            }
            if tx == TX_4X4 && inside && (sy == 0 || at + 1 < self.mi_rows) {
                square.flat[2 * i + 1] |= inner;
            }
        }
    }

    /// Filtrerar en ruta om 64x64 med början i kolumn `col`. Alltid sexton
    /// punkter eller fler i taget: det som når utanför bilden syns inte och
    /// läses aldrig.
    ///
    /// # Safety
    /// Ingen annan får röra rutan och åtta punkter ovanför och till
    /// vänster om den så länge. Processorn klarar `E`.
    #[inline(always)]
    pub unsafe fn block<P: Pixel, E: Engine<P>>(&self, planes: &[Raw<P>; 3], col: usize) {
        for (index, plane) in planes.iter().enumerate() {
            let (sx, sy) = if index == 0 { (0, 0) } else { self.shift };
            let square = &self.squares[col / 8][usize::from(index > 0)];
            // SAFETY: rutorna ligger i planet, som har plats för hela rutor
            // om 64x64, och en skarv har alltid något före sig.
            unsafe {
                let at = plane.data.add((self.row * 8 >> sy) * plane.stride + (col * 8 >> sx));
                for y in (0..8 >> sy).step_by(4) {
                    let rows: [u128; 4] = std::array::from_fn(|i| square.upright[y + i]);
                    // Samma ruta i de fyra raderna.
                    let down = |rows: &[u64; 8], x: usize| (0..4).fold(0, |all, i| all | ((rows[y + i] >> (8 * x)) as u32 & 0xff) << (8 * i));
                    let mut left = rows[0] | rows[1] | rows[2] | rows[3];
                    while left != 0 {
                        let i = left.trailing_zeros() as usize / 8;
                        left &= !(0xff << (8 * i));
                        let kinds = (0..4).fold(0, |all, n| all | ((rows[n] >> (8 * i)) as u32 & 0xff) << (8 * n));
                        let s = Seams { kinds, levels: down(&square.level, i / 2), limits: down(&square.limit, i / 2) };
                        E::seam(at.add(8 * y * plane.stride + 4 * i), plane.stride, true, s, self.depth);
                    }
                }
                for y in 0..16 >> sy {
                    let mut left = square.flat[y];
                    let (mut level, mut limit) = (square.level[y / 2], square.limit[y / 2]);
                    let mut at = at.add(4 * y * plane.stride);
                    while left != 0 {
                        if left as u32 != 0 {
                            E::seam(at, plane.stride, false, Seams { kinds: left as u32, levels: level as u32, limits: limit as u32 }, self.depth);
                        }
                        (left, level, limit) = (left >> 32, level >> 32, limit >> 32);
                        at = at.add(32);
                    }
                }
            }
        }
    }
}

/// Hur skarven först i en ruta ska filtreras. `sub` är hur mycket planet är
/// förminskat tvärs skarven, `wide` blockets bredd åt det hållet, och `at`
/// rutans läge i bilden, båda i rutor om 8x8.
#[inline(always)]
fn kind(tx: u8, inside: bool, sub: usize, wide: u8, at: usize, total: usize) -> u8 {
    // Läget i planets egna rutor om 8x8.
    let step = (at & 7) >> sub;
    let size = usize::from(wide).max(1 << sub);
    // Storlekarna är jämna tvåpotenser.
    let block_edge = at & (size - 1) == 0;
    let tx_edge = step & ((1 << tx >> 1).max(1) - 1) == 0;
    if !(block_edge || tx_edge && inside) {
        return 0;
    }
    if tx >= TX_16X16 {
        return if sub == 1 && at == total - 1 { TWO } else { WHOLE };
    }
    if tx == TX_8X8 || step & 3 == 0 { TWO } else { FOUR }
}

/// Upp till fyra rutor längs en skarv, med sexton bitar per punkt: två i
/// taget med AVX2 (`double`), annars en.
///
/// # Safety
/// Som `edge`, för de rutor som har en skarv eller ligger bredvid en som har
/// det, och AVX2 finns om `double`.
#[inline(always)]
pub unsafe fn seam_words<P: Pixel, V: Eight>(at: *mut P, stride: usize, upright: bool, s: Seams, depth: u8, double: bool) {
    let next = if upright { 8 * stride } else { 8 };
    let byte = |values: u32, i: usize| (values >> (8 * i)) as u8;
    let limits = |i: usize| {
        let (level, limit) = (i32::from(byte(s.levels, i)), i32::from(byte(s.limits, i)));
        Limits { limit, edge: 2 * (level + 2) + limit, thresh: level >> 4 }
    };
    for i in [0, 2] {
        let (first, second) = (byte(s.kinds, i), byte(s.kinds, i + 1));
        if first | second == 0 {
            continue;
        }
        let (a, b) = (limits(i), limits(i + 1));
        // SAFETY: lovat av den som anropar.
        unsafe {
            let at = at.add(i * next);
            #[cfg(not(target_arch = "x86_64"))]
            let _ = double;
            #[cfg(target_arch = "x86_64")]
            if double {
                edge_avx2::<P>([at, at.add(next)], stride, upright, [first, second], [&a, &b], depth);
                continue;
            }
            if first != 0 {
                edge::<P, V>([at; 2], stride, upright, [first; 2], [&a; 2], depth);
            }
            if second != 0 {
                edge::<P, V>([at.add(next); 2], stride, upright, [second; 2], [&b; 2], depth);
            }
        }
    }
}

/// Räkningen i `edge`, med tal av sorten `$V`. Ett makro, för att AVX2 bara
/// kan läggas in på plats i en funktion som är byggd för det.
macro_rules! edge_steps {
    ($P:ident, $V:ty, $at:ident, $stride:ident, $upright:ident, $kinds:ident, $l:ident, $depth:ident) => {{
        let up = $depth - 8;
        let all = |v: i32| <$V>::all((v << up) as i16);
        let two = |of: fn(&Limits) -> i32| <$V>::two($l.map(|l| (of(l) << up) as i16));
        // Satt för den ruta där det gäller.
        let which = |of: fn(u8) -> bool| <$V>::two($kinds.map(|kind| -i16::from(of(kind))));
        let far = $kinds.contains(&WHOLE);
        let row = |i: usize| {
            // SAFETY: lovat av den som anropar.
            unsafe { <$V>::load_two($at.map(|at| at.offset((i as isize - 8) * $stride as isize).cast_const())) }
        };
        let columns = |x: isize| {
            // SAFETY: lovat av den som anropar.
            <$V>::turn(std::array::from_fn(|y| unsafe { <$V>::load_two($at.map(|at| at.add(y * $stride).offset(x).cast_const())) }))
        };
        let near: [$V; 8] = if $upright { columns(-4) } else { std::array::from_fn(|i| row(i + 4)) };
        let [p3, p2, p1, p0, q0, q1, q2, q3] = near;
        let (inner_p, inner_q) = (p1.apart(p0), q1.apart(q0));
        let steps = p3.apart(p2).most(p2.apart(p1)).most(inner_p).most(inner_q).most(q2.apart(q1)).most(q3.apart(q2));
        let across = p0.apart(q0);
        let across = across.plus(across).plus(p1.apart(q1).down::<1>());
        // Satt där inget ska göras.
        let still = steps.above(two(|l| l.limit)).or(across.above(two(|l| l.edge))).or(which(|kind| kind == 0));
        let one = all(1);
        let moving = <$V>::all(-1).without(still);
        if !moving.any() {
            return;
        }
        let flat = |values: [$V; 4], middle: $V| {
            values.iter().fold(<$V>::all(0), |most, v| most.most(v.apart(middle)))
        };
        let mut flat3 = <$V>::all(0);
        if $kinds[0].max($kinds[1]) > FOUR {
            let most = flat([p1, p2, p3, p3], p0).most(flat([q1, q2, q3, q3], q0));
            flat3 = moving.without(most.above(one)).and(which(|kind| kind > FOUR));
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
        let [n1, n0, m0, m1] = [ps1.plus(c), ps0.plus(b), qs0.minus(a), qs1.minus(c)].map(|v| clamp(v).plus(half));
        let mut out = [p3, p2, n1, n0, m0, m1, q2, q3];
        let store = |i: isize, v: $V| {
            // SAFETY: lovat av den som anropar.
            unsafe { v.store_two($at.map(|at| at.offset(i * $stride as isize))) }
        };
        let save = |x: isize, block: [$V; 8]| {
            for (y, v) in <$V>::turn(block).into_iter().enumerate() {
                // SAFETY: lovat av den som anropar.
                unsafe { v.store_two($at.map(|at| at.add(y * $stride).offset(x))) };
            }
        };
        if !flat3.any() {
            if $upright {
                // SAFETY: lovat av den som anropar.
                unsafe { <$V>::put_four(out, $at.map(|at| at.sub(4)), $stride) };
            } else {
                store(-2, n1);
                store(-1, n0);
                store(0, m0);
                store(1, m1);
            }
            return;
        }
        wide::<$V, 8, 3>(&near, &mut out, flat3);
        if far {
            // De yttersta punkterna behövs sällan, och hämtas först nu.
            let (far_p, far_q): ([$V; 4], [$V; 4]) = if $upright {
                let ([a, b, c, d, ..], [.., e, f, g, h]) = (columns(-8), columns(0));
                ([a, b, c, d], [e, f, g, h])
            } else {
                (std::array::from_fn(row), std::array::from_fn(|i| row(i + 12)))
            };
            let most = flat(far_p, p0).most(flat(far_q, q0));
            let flat7 = flat3.without(most.above(one)).and(which(|kind| kind == WHOLE));
            if flat7.any() {
                let ([a, b, c, d], [e, f, g, h]) = (far_p, far_q);
                let old = [a, b, c, d, p3, p2, p1, p0, q0, q1, q2, q3, e, f, g, h];
                let [r3, r2, r1, r0, s0, s1, s2, s3] = out;
                let mut new = [a, b, c, d, r3, r2, r1, r0, s0, s1, s2, s3, e, f, g, h];
                wide::<$V, 16, 7>(&old, &mut new, flat7);
                if $upright {
                    save(-8, std::array::from_fn(|i| new[i]));
                    save(0, std::array::from_fn(|i| new[8 + i]));
                } else {
                    for i in 1..15 {
                        store(i as isize - 8, new[i]);
                    }
                }
                return;
            }
        }
        if $upright {
            save(-4, out);
        } else {
            for i in 1..7 {
                store(i as isize - 4, out[i]);
            }
        }
    }};
}

/// Filtrerar åtta punkter längs en skarv (8.8.5): lodrät om `upright`. När
/// `V` är två gånger åtta tal filtreras åtta från vardera platsen i `at`,
/// annars bara från den första.
///
/// # Safety
/// Åtta punkter på var sida ska finnas, fyra när ingen av `kinds` är `WHOLE`.
#[inline(always)]
unsafe fn edge<P: Pixel, V: Eight>(at: [*mut P; 2], stride: usize, upright: bool, kinds: [u8; 2], l: [&Limits; 2], depth: u8) {
    edge_steps!(P, V, at, stride, upright, kinds, l, depth)
}

/// `edge` med två gånger åtta tal.
///
/// # Safety
/// Som `edge`, och AVX2 finns.
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn edge_avx2<P: Pixel>(at: [*mut P; 2], stride: usize, upright: bool, kinds: [u8; 2], l: [&Limits; 2], depth: u8) {
    edge_steps!(P, super::x86::Sixteen, at, stride, upright, kinds, l, depth)
}

/// 8.8.5.3: medelvärdet av de `2 * REACH + 1` punkterna runt varje punkt och
/// punkten själv, där masken är satt. Skarven är mitt i `from`, och `TWICE` är
/// `2 * REACH + 2`. Med `while`, så att kompilatorn vecklar ut allt.
#[inline(always)]
fn wide<V: Eight, const TWICE: usize, const REACH: usize>(from: &[V; TWICE], to: &mut [V; TWICE], mask: V) {
    // Fönstret flyttas en punkt i taget, och utanför är det sista punkten. Med
    // tolv bitar behövs alla sexton bitarna i summan, utan tecken.
    let mut sum = V::all(REACH as i16 + 1);
    let mut j = 0;
    while j < REACH {
        sum = sum.plus(from[0]);
        j += 1;
    }
    j = 1;
    while j <= REACH + 1 {
        sum = sum.plus(from[j]);
        j += 1;
    }
    let mut i = 1;
    while i < TWICE - 1 {
        let total = sum.plus(from[i]);
        let mean = if REACH == 3 { total.down_plain::<3>() } else { total.down_plain::<4>() };
        to[i] = to[i].choose(mean, mask);
        let (new, old) = (i + REACH + 1, i.saturating_sub(REACH));
        sum = sum.plus(from[if new < TWICE { new } else { TWICE - 1 }]).minus(from[old]);
        i += 1;
    }
}
