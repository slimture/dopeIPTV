//! Transformerna i egna register: passen i 7.13.3 och tillägget till bilden.
//! Kärnorna är desamma som på den enkla vägen (`Num` i itx.rs).
//!
//! Med 8 bitar i bilden ryms allt som sparas i 16 bitar (det enkla passet
//! klipper det annars dit), så varje register får dubbelt så många rader
//! eller kolumner som med 32. Med 10 gäller det kolumnerna, och raderna när
//! talen är små (se `small`). Resten räknas med 32 bitar (`Long`). Raderna vänds åtta kolumner i taget, både på
//! vägen in och ut, och kolumnernas svar läggs direkt till bilden.
use super::super::plane::{Pixel, PlaneMut};
use super::*;
use std::mem::MaybeUninit;

#[cfg(target_arch = "x86_64")]
#[path = "itx_x86.rs"]
mod arch;
#[cfg(target_arch = "aarch64")]
#[path = "itx_neon.rs"]
mod arch;

/// Vägen som den här koden är byggd för.
#[cfg(target_arch = "x86_64")]
pub const LEVEL: Level = Level::Avx2;
#[cfg(target_arch = "aarch64")]
pub const LEVEL: Level = Level::Neon;

/// Ett register med en plats i T för `LANES` rader eller kolumner.
///
/// Funktionerna använder instruktioner som bara finns på vägen `LEVEL`. De
/// nås bara genom `block`, som kräver den.
trait Reg: Num {
    /// Så som resten ligger mellan passen.
    type Elem: Copy;
    const NOTHING: Self::Elem;
    const LANES: usize;

    /// Kolumnerna `at` till `at + 8` ur de `LANES` första raderna i `coefs`,
    /// ett register per kolumn, och om något av talen är annat än noll. Det
    /// lästa nollas. Med `tw` 4 finns bara fyra kolumner. Det som ligger
    /// utanför `coefs` är noll.
    fn take_rows(coefs: &mut [i32], tw: usize, at: usize) -> ([Self; 8], bool);

    fn load(from: &[Self::Elem]) -> Self;

    /// 7.12.3: klippt till `r`.
    fn clipped(self, r: Clip) -> Self;

    /// Round2( v * 2896, 12 )
    fn rect(self) -> Self;

    /// Round2( v, n )
    fn rounded(self, n: u32) -> Self;

    /// Identiteten av längd N och `rounded` i ett steg. Dubblingarna i den
    /// får bli större än det som ryms i registret, men inte svaret efter
    /// klippningen till kolumnernas gränser. `n` är 0 till 2.
    fn identity_rounded<const N: usize>(self, n: u32) -> Self;

    /// Lägger talen till bildpunkterna, 4 eller `LANES`, och klipper till `max`.
    fn add_to<P: Pixel>(self, row: &mut [P], max: i32);
}

/// Hur ett register läggs i `res` mellan passen, som tal av sorten `E`.
trait Put<E>: Reg {
    /// Skriver åtta kolumner till `LANES` rader om `stride` tal. Talen är
    /// klippta till kolumnernas gränser och ryms i E.
    fn put_rows(t: &[Self; 8], res: &mut [E], stride: usize);
}

/// Det som ett `Num` med 16 bitar kan utöver kärnornas steg.
trait Narrow: Num {
    /// ( v * k + 2^14 ) >> 15, där k ryms i 16 bitar.
    fn scaled(self, k: i32) -> Self;
    /// ( a + b + 1 ) >> 1 utan att summan behöver rymmas.
    fn middle(self, other: Self) -> Self;
    /// v >> 1
    fn halved(self) -> Self;
}

/// `Num::identity` där det som inte ryms mättas. Räcker för kolumnerna: ett
/// mättat tal är efter skiftet ändå större än hela bitdjupet.
#[inline(always)]
fn identity_narrow<T: Narrow, const N: usize>(v: T) -> T {
    let add = |a: T, b: T| T::had(a, b, Clip::signed(16)).0;
    match N {
        4 => add(v, v.scaled(1697 * 8)),
        8 => add(v, v),
        16 => add(add(v, v), v.scaled(3394 * 8)),
        _ => add(add(v, v), add(v, v)),
    }
}

/// `Reg::identity_rounded`. m är den del av produkten som inte är hela v.
/// För N = 16 och n = 2 är ( 2v + m + 2 ) >> 2 lika med
/// ( v + ( m >> 1 ) + 1 ) >> 1: den bit av m som faller bort kan inte ändra
/// den hela delen.
#[inline(always)]
fn identity_shifted<T: Narrow, const N: usize>(v: T, n: u32) -> T {
    let add = |a: T, b: T| T::had(a, b, Clip::signed(16)).0;
    match (N, n) {
        (4, 1) => v.middle(v.scaled(1697 * 8)),
        (8, 1) | (32, 2) => v,
        (8, 2) => v.scaled(1 << 14),
        (16, 1) => add(v, v.scaled(3394 * 8).scaled(1 << 14)),
        (16, 2) => v.middle(v.scaled(3394 * 8).halved()),
        (32, 1) => add(v, v),
        (_, 0) => identity_narrow::<T, N>(v),
        // Finns inte i standardens tabell över skiften.
        _ => identity_narrow::<T, N>(v).scaled(1 << (15 - n)),
    }
}

/// Om vägen räknar det här bitdjupet.
pub fn fits<P: Pixel>(bit_depth: u8) -> bool {
    if bit_depth == 8 { P::BYTES == 1 } else { P::BYTES == 2 }
}

#[inline(never)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn dct<T: Num, const N: usize, const HALVED: usize>(t: &mut [T; N], r: Clip) {
    inverse_dct::<T, N, HALVED>(t, r)
}

#[inline(never)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn adst8<T: Num>(t: &mut [T; 8], r: Clip) {
    inverse_adst8(t, r)
}

#[inline(never)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn adst16<T: Num>(t: &mut [T; 16], r: Clip) {
    inverse_adst16(t, r)
}

/// Valet i 7.13.3 när talen från och med plats `known` är noll.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn transform<T: Num, const N: usize>(kind: Kind, t: &mut [T; N], r: Clip, known: usize) {
    match (kind, N) {
        (Kind::Dct, 32..) if known <= N / 8 => dct::<T, N, 3>(t, r),
        (Kind::Dct, 16..) if known <= N / 4 => dct::<T, N, 2>(t, r),
        (Kind::Dct, 8..) if known <= N / 2 => dct::<T, N, 1>(t, r),
        (Kind::Dct, _) => dct::<T, N, 0>(t, r),
        (Kind::Adst, 4) => {
            if let Some(t) = t.first_chunk_mut() {
                *t = T::adst4(*t);
            }
        }
        (Kind::Adst, 8) => {
            if let Some(t) = t.first_chunk_mut() {
                adst8(t, r);
            }
        }
        (Kind::Adst, 16) => {
            if let Some(t) = t.first_chunk_mut() {
                adst16(t, r);
            }
        }
        (Kind::Identity, _) => {
            for v in t {
                *v = v.identity::<N>();
            }
        }
        (Kind::Adst | Kind::Wht, _) => {}
    }
}

/// `row_pass` i itx.rs. `res` har `stride` tal per rad, minst åtta, och är
/// noll när det kommer hit.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn rows_of<R: Put<E>, const N: usize, E>(tx: &Tx, coefs: &mut [i32], rows: usize, res: &mut [E], stride: usize) {
    let tw = N.min(32);
    for (coefs, res) in coefs[..rows * tw].chunks_mut(R::LANES * tw).zip(res.chunks_mut(R::LANES * stride)) {
        let mut t = [R::ZERO; N];
        let mut known = 0;
        for at in (0..tw).step_by(8) {
            let (columns, any) = R::take_rows(coefs, tw, at);
            if any {
                known = (at + 8).min(tw);
                for (v, column) in t[at..known].iter_mut().zip(columns) {
                    let v_in = column.clipped(tx.row_clamp);
                    *v = if tx.rect { v_in.rect() } else { v_in };
                }
            }
        }
        if known == 0 {
            continue;
        }
        if tx.row == Kind::Identity {
            for v in &mut t[..known] {
                *v = v.identity_rounded::<N>(tx.row_shift).clipped(tx.col_clamp);
            }
        } else {
            transform(tx.row, &mut t, tx.row_clamp, known);
            for v in &mut t {
                *v = v.rounded(tx.row_shift).clipped(tx.col_clamp);
            }
        }
        if tx.flip_lr {
            t.reverse();
        }
        let (parts, rest) = t.as_chunks::<8>();
        for (at, part) in parts.iter().enumerate() {
            R::put_rows(part, &mut res[at * 8..], stride);
        }
        // Bara blocken som är fyra breda.
        if let Some(rest) = rest.first_chunk::<4>() {
            let [a, b, c, d] = *rest;
            R::put_rows(&[a, b, c, d, R::ZERO, R::ZERO, R::ZERO, R::ZERO], res, stride);
        }
    }
}

/// `col_pass` i itx.rs och sista steget i 7.12.3.
#[inline]
#[allow(clippy::too_many_arguments)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn columns_of<R: Reg, const N: usize, P: Pixel>(
    dst: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    tx: &Tx,
    rows: usize,
    res: &[R::Elem],
    stride: usize,
    max: i32,
) {
    let w = 1usize << tx.log2w;
    for at in (0..w).step_by(R::LANES) {
        let mut t = [R::ZERO; N];
        for (v, row) in t.iter_mut().zip(res.chunks(stride)).take(rows) {
            *v = R::load(&row[at..]);
        }
        transform(tx.col, &mut t, tx.col_clamp, rows);
        for (i, v) in t.iter().enumerate() {
            let line = if tx.flip_ud { N - 1 - i } else { i };
            v.rounded(tx.col_shift).add_to(dst.row_mut(x + at, y + line, w.min(R::LANES)), max);
        }
    }
}

/// Båda passen med register `R` för raderna och `C` för kolumnerna. `AREA` är
/// minst bredden gånger höjden, var och en räknad som minst åtta.
#[inline(never)]
#[allow(clippy::too_many_arguments)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn passes<R: Put<C::Elem>, C: Reg, P: Pixel, const AREA: usize>(
    dst: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    tx: &Tx,
    coefs: &mut [i32],
    rows: usize,
    max: i32,
) {
    let mut res = [const { MaybeUninit::<C::Elem>::uninit() }; AREA];
    let stride = (1usize << tx.log2w).max(8);
    // Kolumnerna läser bara raderna som räknas, så bara de behöver vara noll.
    // Ett helt block om 64x64 är 16 kB, och oftast har det bara några rader.
    // Raderna görs i grupper om `LANES`, så det blir jämna sådana.
    let used = &mut res[..(rows.next_multiple_of(R::LANES) * stride).min(AREA)];
    used.fill(MaybeUninit::new(C::NOTHING));
    // SAFETY: alla platser i `used` skrevs just.
    let res = unsafe { &mut *(std::ptr::from_mut(used) as *mut [C::Elem]) };
    by_length!(tx.log2w, rows_of [R] [_] (tx, coefs, rows, res, stride));
    by_length!(tx.log2h, columns_of [C] [P] (dst, x, y, tx, rows, res, stride, max));
}

/// Så stor får summan av en rads koefficienter vara, utan tecken, för att
/// raden ska räknas med 16 bitar fast bilden har 10.
///
/// Varje tal i kärnorna är en summa av koefficienterna gånger faktorer som är
/// högst 2 (provat i `inget_vaxer_mer_an_dubbelt`). Allt ligger då under
/// 32000 och lite avrundning, så varken mättnad eller klippning händer på
/// vägen, och svaret blir detsamma som med 32 bitar.
pub const SMALL: u32 = 16000;

/// Om koefficienterna är så små i alla rader om `tw` tal.
#[inline(always)]
fn small(coefs: &[i32], tw: usize) -> bool {
    // Med taket per tal kan summan inte slå runt.
    coefs.chunks_exact(tw).all(|row| row.iter().map(|c| c.unsigned_abs().min(SMALL + 1)).sum::<u32>() <= SMALL)
}

/// `plain::block` på den här vägen, för bitdjup som `fits` och utan WHT.
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
pub fn block<P: Pixel>(dst: &mut PlaneMut<P>, x: usize, y: usize, tx: &Tx, coefs: &mut [i32], rows: usize, max: i32) {
    use arch::{Eight, Long, Sixteen};
    let area = 1usize << (tx.log2w.max(3) + tx.log2h.max(3));
    if max > 1023 {
        return match area {
            ..=64 => passes::<Long, Long, P, 64>(dst, x, y, tx, coefs, rows, max),
            ..=256 => passes::<Long, Long, P, 256>(dst, x, y, tx, coefs, rows, max),
            ..=1024 => passes::<Long, Long, P, 1024>(dst, x, y, tx, coefs, rows, max),
            _ => passes::<Long, Long, P, 4096>(dst, x, y, tx, coefs, rows, max),
        };
    }
    // Med 10 bitar får raderna 18, men kolumnerna 16 som med 8.
    if max != 255 && !small(&coefs[..rows << tx.log2w.min(5)], 1 << tx.log2w.min(5)) {
        return match (tx.log2w > 3, area) {
            (false, _) => passes::<Long, Eight, P, 256>(dst, x, y, tx, coefs, rows, max),
            (true, ..=256) => passes::<Long, Sixteen, P, 256>(dst, x, y, tx, coefs, rows, max),
            (true, ..=1024) => passes::<Long, Sixteen, P, 1024>(dst, x, y, tx, coefs, rows, max),
            (true, _) => passes::<Long, Sixteen, P, 4096>(dst, x, y, tx, coefs, rows, max),
        };
    }
    match (tx.log2w > 3, rows > 8) {
        (false, false) => passes::<Eight, Eight, P, 256>(dst, x, y, tx, coefs, rows, max),
        (false, true) => passes::<Sixteen, Eight, P, 256>(dst, x, y, tx, coefs, rows, max),
        (true, false) if area <= 256 => passes::<Eight, Sixteen, P, 256>(dst, x, y, tx, coefs, rows, max),
        (true, true) if area <= 256 => passes::<Sixteen, Sixteen, P, 256>(dst, x, y, tx, coefs, rows, max),
        (true, false) => passes::<Eight, Sixteen, P, 4096>(dst, x, y, tx, coefs, rows, max),
        (true, true) => passes::<Sixteen, Sixteen, P, 4096>(dst, x, y, tx, coefs, rows, max),
    }
}

/// `add_dc` byggd för den här vägen.
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
pub fn dc<P: Pixel>(dst: &mut PlaneMut<P>, x: usize, y: usize, w: usize, h: usize, dc: i32, max: i32) {
    add_dc(dst, x, y, w, h, dc, max)
}
