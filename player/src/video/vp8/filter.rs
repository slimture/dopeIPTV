//! Kantfiltret (avsnitt 15). Åtta punkter längs skarven i taget.
use super::parse::Macroblock;
use crate::video::vp9::frame::Raw;
use crate::video::vp9::simd::Eight;

/// Gränserna för en skarv (15.4).
#[derive(Clone, Copy)]
struct Limits {
    edge: i16,
    inner: i16,
    high: i16,
}

/// Filtrerar skarvarna i ett makroblock.
///
/// # Safety
/// Blocken till vänster, ovanför och snett upp till höger är filtrerade,
/// och ingen annan rör det här. Med `double` ska processorn ha AVX2.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
pub unsafe fn macroblock<V: Eight>(
    planes: &[Raw<u8>; 3],
    column: usize,
    row: usize,
    mb: &Macroblock,
    sharpness: i32,
    key: bool,
    simple: bool,
    double: bool,
) {
    let level = i32::from(mb.level);
    if level == 0 {
        return;
    }
    let mut inner = level;
    if sharpness > 0 {
        inner = (inner >> if sharpness > 4 { 2 } else { 1 }).min(9 - sharpness);
    }
    let inner = inner.max(1);
    let high = match level {
        40.. => if key { 2 } else { 3 },
        20..40 => if key { 1 } else { 2 },
        15..20 => 1,
        _ => 0,
    };
    let limits = |edge: i32| Limits { edge: edge as i16, inner: inner as i16, high };
    let (outside, inside) = (limits(2 * (level + 2) + inner), limits(2 * level + inner));
    // SAFETY: lovat av den som anropar.
    unsafe {
        for upright in [true, false] {
            if if upright { column > 0 } else { row > 0 } {
                across::<V>(planes, column, row, 0, upright, true, simple, outside, double);
            }
            if mb.inner {
                for at in [4, 8, 12] {
                    across::<V>(planes, column, row, at, upright, false, simple, inside, double);
                }
            }
        }
    }
}

/// Skarven `at` punkter in i makroblocket: först i ljuset, sedan i båda
/// färgerna. Varje gång två gånger åtta punkter.
///
/// # Safety
/// Som `macroblock`.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
unsafe fn across<V: Eight>(
    planes: &[Raw<u8>; 3],
    column: usize,
    row: usize,
    at: usize,
    upright: bool,
    wide: bool,
    simple: bool,
    l: Limits,
    double: bool,
) {
    let [light, first, second] = planes;
    let place = |raw: &Raw<u8>, size: usize| {
        let at = if upright { at } else { at * raw.stride };
        // SAFETY: makroblocket ligger i planet.
        unsafe { raw.data.add(row * size * raw.stride + column * size + at) }
    };
    // SAFETY: lovat av den som anropar.
    unsafe {
        let start = place(light, 16);
        let next = start.add(if upright { 8 * light.stride } else { 8 });
        pair::<V>([start, next], light.stride, upright, wide, simple, l, double);
        if !simple && at < 8 {
            pair::<V>([place(first, 8), place(second, 8)], first.stride, upright, wide, simple, l, double);
        }
    }
}

/// Två gånger åtta punkter längs en skarv, på en gång om `double`.
///
/// # Safety
/// Som `edge` för båda platserna, och AVX2 finns om `double`.
#[inline(always)]
unsafe fn pair<V: Eight>(at: [*mut u8; 2], stride: usize, upright: bool, wide: bool, simple: bool, l: Limits, double: bool) {
    #[cfg(not(target_arch = "x86_64"))]
    let _ = double;
    // SAFETY: lovat av den som anropar.
    unsafe {
        #[cfg(target_arch = "x86_64")]
        if double {
            edge_avx2(at, stride, upright, wide, simple, l);
            return;
        }
        edge::<V>([at[0]; 2], stride, upright, wide, simple, l);
        edge::<V>([at[1]; 2], stride, upright, wide, simple, l);
    }
}

/// Räkningen i `edge`, med tal av sorten `$V`. Ett makro, för att AVX2 bara
/// kan läggas in på plats i en funktion som är byggd för det.
macro_rules! edge_steps {
    ($V:ty, $at:ident, $stride:ident, $upright:ident, $wide:ident, $simple:ident, $l:ident) => {{
        let mut line = [<$V>::all(0); 8];
        // SAFETY: lovat av den som anropar.
        unsafe {
            if $upright {
                line = <$V>::turn(std::array::from_fn(|y| <$V>::load_two($at.map(|at| at.add(y * $stride).sub(4).cast_const()))));
            } else {
                for (i, v) in line.iter_mut().enumerate() {
                    *v = <$V>::load_two($at.map(|at| at.offset((i as isize - 4) * $stride as isize).cast_const()));
                }
            }
        }
        let [p3, p2, p1, p0, q0, q1, q2, q3] = line;
        let across = p0.apart(q0);
        // Satt där inget ska göras.
        let mut still = across.plus(across).plus(p1.apart(q1).down::<1>()).above(<$V>::all($l.edge));
        let mut high = <$V>::all(-1);
        if !$simple {
            let near = p1.apart(p0).most(q1.apart(q0));
            let steps = near.most(p3.apart(p2)).most(p2.apart(p1)).most(q3.apart(q2)).most(q2.apart(q1));
            still = still.or(steps.above(<$V>::all($l.inner)));
            high = near.above(<$V>::all($l.high));
        }
        if !<$V>::all(-1).without(still).any() {
            return;
        }
        let half = <$V>::all(128);
        let clamp = |v: $V| v.most(<$V>::all(-128)).least(<$V>::all(127));
        let [ps2, ps1, ps0, qs0, qs1, qs2] = [p2, p1, p0, q0, q1, q2].map(|v| v.minus(half));
        let apart = qs0.minus(ps0);
        let three = apart.plus(apart).plus(apart);
        let outer = clamp(ps1.minus(qs1));
        // Mellan makroblock är de yttre punkterna alltid med.
        let first = clamp(if $wide { outer } else { outer.and(high) }.plus(three)).without(still);
        let narrow = if $wide { first.and(high) } else { first };
        let (a, b) = (clamp(narrow.plus(<$V>::all(4))).down::<3>(), clamp(narrow.plus(<$V>::all(3))).down::<3>());
        let (mut op1, mut oq1) = (ps1, qs1);
        let (mut op0, mut oq0) = (ps0.plus(b), qs0.minus(a));
        if $wide && !$simple {
            let w = first.without(high);
            // Ryms i sexton bitar: 27 gånger 128 är 3456.
            let share = |n: i16| w.times(<$V>::all(n)).plus(<$V>::all(63)).down::<7>();
            let (a, b, c) = (share(27), share(18), share(9));
            (op0, oq0) = (clamp(op0).plus(a), clamp(oq0).minus(a));
            (op1, oq1) = (ps1.plus(b), qs1.minus(b));
            line[1] = clamp(ps2.plus(c)).plus(half);
            line[6] = clamp(qs2.minus(c)).plus(half);
        } else if !$simple {
            let c = a.plus(<$V>::all(1)).down::<1>().without(high);
            (op1, oq1) = (ps1.plus(c), qs1.minus(c));
        }
        for (to, v) in line[2..6].iter_mut().zip([op1, op0, oq0, oq1]) {
            *to = clamp(v).plus(half);
        }
        // SAFETY: lovat av den som anropar.
        unsafe {
            if $upright {
                for (y, v) in <$V>::turn(line).into_iter().enumerate() {
                    v.store_two($at.map(|at| at.add(y * $stride).sub(4)));
                }
            } else {
                for (i, v) in line.iter().enumerate().take(7).skip(1) {
                    v.store_two($at.map(|at| at.offset((i as isize - 4) * $stride as isize)));
                }
            }
        }
    }};
}

/// Åtta punkter längs en skarv, som är lodrät när `upright` är satt.
/// `wide` är filtret mellan makroblock. När `V` är två gånger åtta tal
/// filtreras åtta punkter från vardera platsen, annars bara från den första.
///
/// # Safety
/// Fyra punkter på var sida ska finnas.
#[inline(always)]
unsafe fn edge<V: Eight>(at: [*mut u8; 2], stride: usize, upright: bool, wide: bool, simple: bool, l: Limits) {
    edge_steps!(V, at, stride, upright, wide, simple, l)
}

/// `edge` med två gånger åtta tal.
///
/// # Safety
/// Som `edge`, och AVX2 finns.
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn edge_avx2(at: [*mut u8; 2], stride: usize, upright: bool, wide: bool, simple: bool, l: Limits) {
    edge_steps!(crate::video::vp9::x86::Sixteen, at, stride, upright, wide, simple, l)
}
