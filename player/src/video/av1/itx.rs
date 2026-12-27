//! De inversa transformerna (7.13) och sista steget i 7.12.3: resten räknas
//! fram ur de avkvantiserade koefficienterna och läggs till bilden.
//!
//! Standarden räknar en rad eller kolumn i taget i fältet T. Här står varje
//! plats i T för `L` rader eller kolumner på en gång (`V`), så att en
//! genomgång av kärnan räcker till flera och kompilatorn kan lägga dem i
//! vektorregister. Fjärilarnas vinklar räknas ut när programmet byggs.
//!
//! Kärnorna är skrivna en gång, för allt som är ett `Num`. Den enkla vägen
//! räknar med `V`, vanliga tal om 32 bitar. De snabba har egna register och
//! egna pass i `itx_simd.rs`. Talen blir desamma, också för trasiga strömmar.
use std::ops::{Add, Mul, Neg, Sub};

use super::consts::*;
use super::cpu::{self, Level};
use super::plane::{Pixel, PlaneMut, same_mut};
use super::tables::{COS128_LOOKUP, TRANSFORM_ROW_SHIFT, TX_HEIGHT_LOG2, TX_WIDTH_LOG2};

#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
#[path = "itx_simd.rs"]
mod simd;
/// `simd` för x86-64 utan AVX2, se build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/itx_simd_sse.rs"));
}

/// En plats i standardens T, för flera rader eller kolumner samtidigt, med
/// de steg som kärnorna är byggda av.
trait Num: Copy {
    const ZERO: Self;

    /// B( a, b, angle, 0, r ) i 7.13.2.1 med cos128 och sin128 av vinkeln
    /// uträknade: ( a * cos - b * sin, a * sin + b * cos ), avrundade.
    fn rot(a: Self, b: Self, cos: i32, sin: i32) -> (Self, Self);

    /// `rot` där b är noll.
    #[inline(always)]
    fn rot0(a: Self, cos: i32, sin: i32) -> (Self, Self) {
        Self::rot(a, Self::ZERO, cos, sin)
    }

    /// H( a, b, 0, r ) i 7.13.2.1: ( a + b, a - b ), klippta till `r`.
    fn had(a: Self, b: Self, r: Clip) -> (Self, Self);

    fn negate(self) -> Self;

    /// 7.13.2.6
    fn adst4(t: [Self; 4]) -> [Self; 4];

    /// 7.13.2.15 för en plats, med 7.13.2.11 till 7.13.2.14.
    fn identity<const N: usize>(self) -> Self;
}

/// En plats i standardens T, för `L` rader eller kolumner samtidigt. Alla
/// block är en multipel av fyra åt båda håll, så `L` är 4 eller 8.
///
/// Allt räknas modulo 2^32. Hos en giltig ström ryms varje tal som sparas
/// (kraven i 7.13.2.1 och 7.13.2.6), och då blir svaret standardens även om
/// en delsumma på vägen har slagit runt. En trasig ström får andra tal men
/// ingen panik.
///
/// Med `NARROW` klipps det som fjärilarna och ADST4 sparar till 16 bitar med
/// tecken. Så räknas bilder med 8 bitar, och kolumnerna i dem med 10, där
/// standarden kräver att de talen ryms: då får de snabba vägarna räkna med 16 bitar och ändå ge samma svar
/// för allt, också för trasiga strömmar. Identiteten har inget sådant krav.
#[derive(Clone, Copy)]
struct V<const L: usize, const NARROW: bool = false>([i32; L]);

impl<const L: usize, const NARROW: bool> V<L, NARROW> {
    // Slingorna är skrivna för hand: med `array::map` blev kärnorna ibland
    // inte vektoriserade.
    #[inline(always)]
    fn map(self, f: impl Fn(i32) -> i32) -> Self {
        let mut out = self.0;
        for a in &mut out {
            *a = f(*a);
        }
        V(out)
    }

    #[inline(always)]
    fn zip(self, other: Self, f: impl Fn(i32, i32) -> i32) -> Self {
        let mut out = self.0;
        for (a, &b) in out.iter_mut().zip(&other.0) {
            *a = f(*a, b);
        }
        V(out)
    }

    /// De första `L` talen i `from`.
    #[inline(always)]
    fn load(from: &[i32]) -> Self {
        from.first_chunk().map_or(Self::ZERO, |a| V(*a))
    }

    #[inline(always)]
    fn store(self, to: &mut [i32]) {
        if let Some(a) = to.first_chunk_mut() {
            *a = self.0;
        }
    }

    #[inline(always)]
    fn shr(self, n: u32) -> Self {
        self.map(|a| a >> n)
    }

    /// Round2( x, n ) i 4.7, också för n = 0.
    #[inline(always)]
    fn round2(self, n: u32) -> Self {
        self.map(|a| a.wrapping_add((1 << n) >> 1) >> n)
    }

    /// Round2( x, n ) för n > 0 utan att x + 2^(n-1) behöver rymmas.
    #[inline(always)]
    fn round2_wide(self, n: u32) -> Self {
        self.map(|a| (a >> n) + ((a >> (n - 1)) & 1))
    }

    #[inline(always)]
    fn clip(self, c: Clip) -> Self {
        self.map(|a| a.max(c.lo).min(c.hi))
    }

    /// Det ett uträknat tal blir när det sparas i T.
    #[inline(always)]
    fn kept(self) -> Self {
        if NARROW { self.clip(Clip::signed(16)) } else { self }
    }
}

impl<const L: usize, const NARROW: bool> Num for V<L, NARROW> {
    const ZERO: Self = V([0; L]);

    #[inline(always)]
    fn rot(a: Self, b: Self, cos: i32, sin: i32) -> (Self, Self) {
        ((a * cos - b * sin).round2(12).kept(), (a * sin + b * cos).round2(12).kept())
    }

    #[inline(always)]
    fn had(a: Self, b: Self, r: Clip) -> (Self, Self) {
        ((a + b).clip(r), (a - b).clip(r))
    }

    #[inline(always)]
    fn negate(self) -> Self {
        // -( -32768 ) får bli 32768 också med `NARROW`: det är sista steget,
        // och efter avrundningen och klippningen blir det som med 32767.
        -self
    }

    #[inline(always)]
    fn adst4(t: [Self; 4]) -> [Self; 4] {
        let mut s = [Self::ZERO; 7];
        s[0] = t[0] * SINPI_1_9;
        s[1] = t[0] * SINPI_2_9;
        s[2] = t[1] * SINPI_3_9;
        s[3] = t[2] * SINPI_4_9;
        s[4] = t[2] * SINPI_1_9;
        s[5] = t[3] * SINPI_2_9;
        s[6] = t[3] * SINPI_4_9;
        let a7 = t[0] - t[2];
        let b7 = a7 + t[3];

        s[0] = s[0] + s[3];
        s[1] = s[1] - s[4];
        s[3] = s[2];
        s[2] = b7 * SINPI_3_9;

        s[0] = s[0] + s[5];
        s[1] = s[1] - s[6];

        let x = [s[0] + s[3], s[1] + s[3], s[2], s[0] + s[1] - s[3]];
        // x får fylla alla 32 bitarna (r + 12 med 12 bitars bild), så
        // avrundningen kan inte lägga till något först.
        x.map(|x| x.round2_wide(12).kept())
    }

    /// Round2( T[ i ] * 5793, 12 ) och Round2( T[ i ] * 11586, 12 ) har ingen
    /// gräns i standarden och ryms inte i 32 bitar med 12 bitars bild. Därför
    /// dras den hela delen ut först: 5793 = 4096 + 1697 och 11586 = 2 * 4096 + 3394.
    #[inline(always)]
    fn identity<const N: usize>(self) -> Self {
        match N {
            4 => self + (self * 1697).round2(12),
            8 => self * 2,
            16 => self * 2 + (self * 3394).round2(12),
            _ => self * 4,
        }
    }
}

const SINPI_1_9: i32 = 1321;
const SINPI_2_9: i32 = 2482;
const SINPI_3_9: i32 = 3344;
const SINPI_4_9: i32 = 3803;

impl<const L: usize, const NARROW: bool> Add for V<L, NARROW> {
    type Output = Self;
    #[inline(always)]
    fn add(self, other: Self) -> Self {
        self.zip(other, i32::wrapping_add)
    }
}

impl<const L: usize, const NARROW: bool> Sub for V<L, NARROW> {
    type Output = Self;
    #[inline(always)]
    fn sub(self, other: Self) -> Self {
        self.zip(other, i32::wrapping_sub)
    }
}

impl<const L: usize, const NARROW: bool> Mul<i32> for V<L, NARROW> {
    type Output = Self;
    #[inline(always)]
    fn mul(self, k: i32) -> Self {
        self.map(|a| a.wrapping_mul(k))
    }
}

impl<const L: usize, const NARROW: bool> Neg for V<L, NARROW> {
    type Output = Self;
    #[inline(always)]
    fn neg(self) -> Self {
        self.map(i32::wrapping_neg)
    }
}

/// Det största och minsta talet med tecken i ett antal bitar (4.1).
#[derive(Clone, Copy)]
struct Clip {
    lo: i32,
    hi: i32,
}

impl Clip {
    /// `bits` ska vara 1 till 31.
    const fn signed(bits: u32) -> Clip {
        Clip { lo: -(1 << (bits - 1)), hi: (1 << (bits - 1)) - 1 }
    }
}

/// brev( numBits, x ) i 7.13.2.1
const fn brev(num_bits: i32, x: i32) -> i32 {
    let mut t = 0;
    let mut i = 0;
    while i < num_bits {
        let bit = (x >> i) & 1;
        t += bit << (num_bits - 1 - i);
        i += 1;
    }
    t
}

/// cos128( angle ) i 7.13.2.1
const fn cos128(angle: i32) -> i32 {
    let angle2 = (angle & 255) as usize;
    if angle2 <= 64 {
        COS128_LOOKUP[angle2] as i32
    } else if angle2 <= 128 {
        -(COS128_LOOKUP[128 - angle2] as i32)
    } else if angle2 <= 192 {
        -(COS128_LOOKUP[angle2 - 128] as i32)
    } else {
        COS128_LOOKUP[256 - angle2] as i32
    }
}

/// sin128( angle ) i 7.13.2.1
const fn sin128(angle: i32) -> i32 {
    cos128(angle - 64)
}

/// B( a, b, angle, 0, r ) i 7.13.2.1 med cos128( angle ) och sin128( angle )
/// redan uträknade, och bytet av plats i B( a, b, angle, 1, r ) om `flip`.
///
/// Läggs alltid in på plats, utom i byggen för felsökning: utan optimering
/// ger de hundratals kopiorna annars en kärna en halv megabyte på stacken.
#[cfg_attr(debug_assertions, inline)]
#[cfg_attr(not(debug_assertions), inline(always))]
fn rot<T: Num, const N: usize>(t: &mut [T; N], a: usize, b: usize, cos: i32, sin: i32, flip: bool) {
    let (x, y) = T::rot(t[a], t[b], cos, sin);
    (t[a], t[b]) = if flip { (y, x) } else { (x, y) };
}

/// Den första fjärilen för platserna a och b, där b kommer ur den övre
/// halvan av talen in. `from` säger varifrån de är hämtade, och från och med
/// tal nummer `known` är allt noll.
#[cfg_attr(debug_assertions, inline)]
#[cfg_attr(not(debug_assertions), inline(always))]
fn first<T: Num, const N: usize>(t: &mut [T; N], a: usize, b: usize, cos: i32, sin: i32, from: &[usize; N], known: usize) {
    if from[b] < known {
        (t[a], t[b]) = T::rot(t[a], t[b], cos, sin);
    } else if from[a] < known {
        (t[a], t[b]) = T::rot0(t[a], cos, sin);
    }
}

/// H( a, b, 0, r ) i 7.13.2.1. Läggs in på plats som `rot`.
#[cfg_attr(debug_assertions, inline)]
#[cfg_attr(not(debug_assertions), inline(always))]
fn had<T: Num, const N: usize>(t: &mut [T; N], a: usize, b: usize, r: Clip) {
    (t[a], t[b]) = T::had(t[a], t[b], r);
}

/// Standardens "for i = 0..k", utrullad så att `$i` är ett känt tal i varje
/// varv och vinklarna kan räknas ut när programmet byggs.
macro_rules! each {
    ($i:ident = 0..1 $body:block) => { each!(@ $i [0, 1] $body) };
    ($i:ident = 0..3 $body:block) => { each!(@ $i [0, 1, 2, 3] $body) };
    ($i:ident = 0..7 $body:block) => { each!(@ $i [0, 1, 2, 3, 4, 5, 6, 7] $body) };
    ($i:ident = 0..15 $body:block) => {
        each!(@ $i [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15] $body)
    };
    ($i:ident = 0..31 $body:block) => {
        each!(@ $i [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
                    16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31] $body)
    };
    (@ $i:ident [$($v:literal),*] $body:block) => {{ $({ const $i: i32 = $v; $body })* }};
}

/// B( a, b, angle, flip, r ) i 7.13.2.1. Kravet på r bitar är strömmens.
macro_rules! b {
    ($t:ident, $a:expr, $b:expr, $angle:expr, $flip:expr) => {
        rot($t, ($a) as usize, ($b) as usize, const { cos128($angle) }, const { sin128($angle) }, ($flip) != 0)
    };
}

/// `first` med vinkeln känd när programmet byggs.
macro_rules! f {
    ($t:ident, $a:expr, $b:expr, $angle:expr, $from:ident, $known:ident) => {
        first($t, ($a) as usize, ($b) as usize, const { cos128($angle) }, const { sin128($angle) }, &$from, $known)
    };
}

/// H( a, b, flip, r ) i 7.13.2.1
macro_rules! h {
    ($t:ident, $a:expr, $b:expr, $flip:expr, $r:ident) => {
        if ($flip) != 0 { had($t, ($b) as usize, ($a) as usize, $r) } else { had($t, ($a) as usize, ($b) as usize, $r) }
    };
}

/// 7.13.2.2 som tabell: plats i får talet från plats brev( n, i ).
const fn dct_permutation<const N: usize>() -> [usize; N] {
    let mut from = [0; N];
    let mut i = 0;
    while i < N {
        from[i] = brev(N.trailing_zeros() as i32, i as i32) as usize;
        i += 1;
    }
    from
}

/// 7.13.2.3: den inversa DCT:n av längd N, 4 till 64, på plats i `t`.
/// Med `HALVED` h är talen in noll från och med plats N >> h. Svaret blir
/// detsamma som med 0, men det som ändå blir noll räknas inte.
#[inline(always)]
fn inverse_dct<T: Num, const N: usize, const HALVED: usize>(t: &mut [T; N], r: Clip) {
    let n = N.trailing_zeros();
    let known = N >> HALVED;
    // 1.
    let copy = *t;
    let from = const { dct_permutation::<N>() };
    for (v, &i) in t.iter_mut().zip(&from) {
        *v = copy[i % N];
    }
    // 2.
    if n == 6 {
        each!(I = 0..15 { f!(t, 32 + I, 63 - I, 63 - 4 * brev(4, I), from, known) });
    }
    // 3.
    if n >= 5 {
        each!(I = 0..7 { f!(t, 16 + I, 31 - I, 6 + (brev(3, 7 - I) << 3), from, known) });
    }
    // 4.
    if n == 6 {
        each!(I = 0..15 { h!(t, 32 + I * 2, 33 + I * 2, I & 1, r) });
    }
    // 5.
    if n >= 4 {
        each!(I = 0..3 { f!(t, 8 + I, 15 - I, 12 + (brev(2, 3 - I) << 4), from, known) });
    }
    // 6.
    if n >= 5 {
        each!(I = 0..7 { h!(t, 16 + 2 * I, 17 + 2 * I, I & 1, r) });
    }
    // 7.
    if n == 6 {
        each!(I = 0..3 { each!(J = 0..1 {
            b!(t, 62 - I * 4 - J, 33 + I * 4 + J, 60 - 16 * brev(2, I) + 64 * J, 1)
        }) });
    }
    // 8.
    if n >= 3 {
        each!(I = 0..1 { f!(t, 4 + I, 7 - I, 56 - 32 * I, from, known) });
    }
    // 9.
    if n >= 4 {
        each!(I = 0..3 { h!(t, 8 + 2 * I, 9 + 2 * I, I & 1, r) });
    }
    // 10.
    if n >= 5 {
        each!(I = 0..1 { each!(J = 0..1 {
            b!(t, 30 - 4 * I - J, 17 + 4 * I + J, 24 + (J << 6) + ((1 - I) << 5), 1)
        }) });
    }
    // 11.
    if n == 6 {
        each!(I = 0..7 { each!(J = 0..1 { h!(t, 32 + I * 4 + J, 35 + I * 4 - J, I & 1, r) }) });
    }
    // 12.
    f!(t, 0, 1, 32, from, known);
    t.swap(0, 1);
    f!(t, 2, 3, 48, from, known);
    // 13.
    if n >= 3 {
        each!(I = 0..1 { h!(t, 4 + 2 * I, 5 + 2 * I, I, r) });
    }
    // 14.
    if n >= 4 {
        each!(I = 0..1 { b!(t, 14 - I, 9 + I, 48 + 64 * I, 1) });
    }
    // 15.
    if n >= 5 {
        each!(I = 0..3 { each!(J = 0..1 { h!(t, 16 + 4 * I + J, 19 + 4 * I - J, I & 1, r) }) });
    }
    // 16.
    if n == 6 {
        each!(I = 0..1 { each!(J = 0..3 {
            b!(t, 61 - I * 8 - J, 34 + I * 8 + J, 56 - I * 32 + (J >> 1) * 64, 1)
        }) });
    }
    // 17.
    each!(I = 0..1 { h!(t, I, 3 - I, 0, r) });
    // 18.
    if n >= 3 {
        b!(t, 6, 5, 32, 1);
    }
    // 19.
    if n >= 4 {
        each!(I = 0..1 { each!(J = 0..1 { h!(t, 8 + 4 * I + J, 11 + 4 * I - J, I, r) }) });
    }
    // 20.
    if n >= 5 {
        each!(I = 0..3 { b!(t, 29 - I, 18 + I, 48 + (I >> 1) * 64, 1) });
    }
    // 21.
    if n == 6 {
        each!(I = 0..3 { each!(J = 0..3 { h!(t, 32 + 8 * I + J, 39 + 8 * I - J, I & 1, r) }) });
    }
    // 22.
    if n >= 3 {
        each!(I = 0..3 { h!(t, I, 7 - I, 0, r) });
    }
    // 23.
    if n >= 4 {
        each!(I = 0..1 { b!(t, 13 - I, 10 + I, 32, 1) });
    }
    // 24.
    if n >= 5 {
        each!(I = 0..1 { each!(J = 0..3 { h!(t, 16 + I * 8 + J, 23 + I * 8 - J, I, r) }) });
    }
    // 25.
    if n == 6 {
        each!(I = 0..7 { b!(t, 59 - I, 36 + I, if I < 4 { 48 } else { 112 }, 1) });
    }
    // 26.
    if n >= 4 {
        each!(I = 0..7 { h!(t, I, 15 - I, 0, r) });
    }
    // 27.
    if n >= 5 {
        each!(I = 0..3 { b!(t, 27 - I, 20 + I, 32, 1) });
    }
    // 28.
    if n == 6 {
        each!(I = 0..7 {
            h!(t, 32 + I, 47 - I, 0, r);
            h!(t, 48 + I, 63 - I, 1, r)
        });
    }
    // 29.
    if n >= 5 {
        each!(I = 0..15 { h!(t, I, 31 - I, 0, r) });
    }
    // 30.
    if n == 6 {
        each!(I = 0..7 { b!(t, 55 - I, 40 + I, 32, 1) });
    }
    // 31.
    if n == 6 {
        each!(I = 0..31 { h!(t, I, 63 - I, 0, r) });
    }
}

/// 7.13.2.4
#[inline(always)]
fn adst_input_permutation<T: Num, const N: usize>(t: &mut [T; N]) {
    let copy = *t;
    for (i, v) in t.iter_mut().enumerate() {
        let idx = if i & 1 != 0 { i - 1 } else { N - i - 1 };
        *v = copy[idx % N];
    }
}

/// 7.13.2.5, för N lika med 8 eller 16.
#[inline(always)]
fn adst_output_permutation<T: Num, const N: usize>(t: &mut [T; N]) {
    let n = N.trailing_zeros();
    let copy = *t;
    for (i, v) in t.iter_mut().enumerate() {
        let a = (i >> 3) & 1;
        let b = ((i >> 2) & 1) ^ ((i >> 3) & 1);
        let c = ((i >> 1) & 1) ^ ((i >> 2) & 1);
        let d = (i & 1) ^ ((i >> 1) & 1);
        let idx = ((d << 3) | (c << 2) | (b << 1) | a) >> (4 - n);
        *v = if i & 1 != 0 { copy[idx % N].negate() } else { copy[idx % N] };
    }
}

/// 7.13.2.7
#[inline(always)]
fn inverse_adst8<T: Num>(t: &mut [T; 8], r: Clip) {
    // 1.
    adst_input_permutation(t);
    // 2.
    each!(I = 0..3 { b!(t, 2 * I, 2 * I + 1, 60 - 16 * I, 1) });
    // 3.
    each!(I = 0..3 { h!(t, I, 4 + I, 0, r) });
    // 4.
    each!(I = 0..1 { b!(t, 4 + 3 * I, 5 + I, 48 - 32 * I, 1) });
    // 5.
    each!(I = 0..1 { each!(J = 0..1 { h!(t, 4 * J + I, 2 + 4 * J + I, 0, r) }) });
    // 6.
    each!(I = 0..1 { b!(t, 2 + 4 * I, 3 + 4 * I, 32, 1) });
    // 7.
    adst_output_permutation(t);
}

/// 7.13.2.8
#[inline(always)]
fn inverse_adst16<T: Num>(t: &mut [T; 16], r: Clip) {
    // 1.
    adst_input_permutation(t);
    // 2.
    each!(I = 0..7 { b!(t, 2 * I, 2 * I + 1, 62 - 8 * I, 1) });
    // 3.
    each!(I = 0..7 { h!(t, I, 8 + I, 0, r) });
    // 4.
    each!(I = 0..1 {
        b!(t, 8 + 2 * I, 9 + 2 * I, 56 - 32 * I, 1);
        b!(t, 13 + 2 * I, 12 + 2 * I, 8 + 32 * I, 1)
    });
    // 5.
    each!(I = 0..3 { each!(J = 0..1 { h!(t, 8 * J + I, 4 + 8 * J + I, 0, r) }) });
    // 6.
    each!(I = 0..1 { each!(J = 0..1 { b!(t, 4 + 8 * J + 3 * I, 5 + 8 * J + I, 48 - 32 * I, 1) }) });
    // 7.
    each!(I = 0..1 { each!(J = 0..3 { h!(t, 4 * J + I, 2 + 4 * J + I, 0, r) }) });
    // 8.
    each!(I = 0..3 { b!(t, 2 + 4 * I, 3 + 4 * I, 32, 1) });
    // 9.
    adst_output_permutation(t);
}

/// 7.13.2.10
#[inline(always)]
fn inverse_wht<const L: usize, const NARROW: bool>(t: &mut [V<L, NARROW>; 4], shift: u32) {
    let mut a = t[0].shr(shift);
    let mut c = t[1].shr(shift);
    let mut d = t[2].shr(shift);
    let mut b = t[3].shr(shift);
    a = a + c;
    d = d - b;
    let e = (a - d).shr(1);
    b = e - b;
    c = e - c;
    a = a - b;
    d = d + c;
    *t = [a, b, c, d];
}

/// Vilken transform en riktning får i 7.13.3.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Dct,
    Adst,
    Identity,
    Wht,
}

impl Kind {
    /// Om transformen finns för längden 2^n.
    const fn has(self, n: u32) -> bool {
        match self {
            Kind::Dct => 2 <= n && n <= 6,
            Kind::Adst => 2 <= n && n <= 4,
            Kind::Identity => 2 <= n && n <= 5,
            Kind::Wht => n == 2,
        }
    }
}

/// Det 7.13.3 och 7.12.3 bestämmer om blocket innan något räknas.
#[derive(Clone, Copy)]
struct Tx {
    log2w: u32,
    log2h: u32,
    row: Kind,
    col: Kind,
    flip_ud: bool,
    flip_lr: bool,
    /// Abs( log2W - log2H ) är 1: raderna skalas med 2896 / 4096 först.
    rect: bool,
    row_shift: u32,
    col_shift: u32,
    /// rowClampRange, och samma gränser som Dequant har fått i 7.12.3.
    row_clamp: Clip,
    col_clamp: Clip,
}

/// `Tx::new` för alla storlekar och sorter, med 8, 10 och 12 bitar.
static ALL_TX: [[[Option<Tx>; TX_TYPES]; TX_SIZES_ALL]; 3] = {
    let mut all = [const { [const { [const { None }; TX_TYPES] }; TX_SIZES_ALL] }; 3];
    let mut at = 0;
    while at < 3 * TX_SIZES_ALL * TX_TYPES {
        let (depth, size, kind) = (at / (TX_SIZES_ALL * TX_TYPES), at / TX_TYPES % TX_SIZES_ALL, at % TX_TYPES);
        all[depth][size][kind] = Tx::new(size as u8, kind as u8, false, 8 + 2 * depth as u8);
        at += 1;
    }
    all
};

impl Tx {
    /// Samma svar som `new`, färdigräknat.
    #[inline(always)]
    fn of(tx_size: u8, tx_type: u8, lossless: bool, bit_depth: u8) -> Option<Tx> {
        if lossless || bit_depth & 1 != 0 {
            return Tx::new(tx_size, tx_type, lossless, bit_depth);
        }
        let depth = ALL_TX.get(usize::from(bit_depth).checked_sub(8)? / 2)?;
        *depth.get(usize::from(tx_size))?.get(usize::from(tx_type))?
    }

    /// None om talen inte hör ihop: se `inverse_transform_add`.
    const fn new(tx_size: u8, tx_type: u8, lossless: bool, bit_depth: u8) -> Option<Tx> {
        let size = tx_size as usize;
        if size >= TX_SIZES_ALL || tx_type as usize >= TX_TYPES || !matches!(bit_depth, 8 | 10 | 12) {
            return None;
        }
        let log2w = TX_WIDTH_LOG2[size] as u32;
        let log2h = TX_HEIGHT_LOG2[size] as u32;
        let (row, col) = if lossless {
            (Kind::Wht, Kind::Wht)
        } else {
            // Namnet säger kolumnernas transform först, sedan radernas.
            let row = match tx_type {
                DCT_DCT | ADST_DCT | FLIPADST_DCT | H_DCT => Kind::Dct,
                DCT_ADST | ADST_ADST | DCT_FLIPADST | FLIPADST_FLIPADST | ADST_FLIPADST | FLIPADST_ADST
                | H_ADST | H_FLIPADST => Kind::Adst,
                _ => Kind::Identity,
            };
            let col = match tx_type {
                DCT_DCT | DCT_ADST | DCT_FLIPADST | V_DCT => Kind::Dct,
                ADST_DCT | ADST_ADST | FLIPADST_DCT | FLIPADST_FLIPADST | ADST_FLIPADST | FLIPADST_ADST
                | V_ADST | V_FLIPADST => Kind::Adst,
                _ => Kind::Identity,
            };
            (row, col)
        };
        if !row.has(log2w) || !col.has(log2h) {
            return None;
        }
        let bit_depth = bit_depth as u32;
        Some(Tx {
            log2w,
            log2h,
            row,
            col,
            flip_ud: matches!(tx_type, FLIPADST_DCT | FLIPADST_ADST | V_FLIPADST | FLIPADST_FLIPADST),
            flip_lr: matches!(tx_type, DCT_FLIPADST | ADST_FLIPADST | H_FLIPADST | FLIPADST_FLIPADST),
            rect: log2w.abs_diff(log2h) == 1,
            row_shift: if lossless { 0 } else { TRANSFORM_ROW_SHIFT[size] as u32 },
            col_shift: if lossless { 0 } else { 4 },
            row_clamp: Clip::signed(bit_depth + 8),
            col_clamp: Clip::signed(if bit_depth + 6 > 16 { bit_depth + 6 } else { 16 }),
        })
    }
}

/// Radtransformerna i 7.13.3 för de `rows` första raderna, `L` i taget, med
/// klippningen före kolumnerna. Det lästa nollas i `coefs`, och rader
/// därefter läses inte: i den sista omgången räknas de som nollor.
/// flipLR görs här: kolumnerna räknas var för sig, så deras ordning i `res`
/// spelar ingen roll efteråt. `kernel` är radernas transform.
#[inline(always)]
fn row_pass<const N: usize, const L: usize, const NARROW: bool>(
    tx: &Tx,
    coefs: &mut [i32],
    rows: usize,
    res: &mut [i32],
    kernel: impl Fn(&mut [V<L, NARROW>; N]),
) {
    let tw = N.min(32);
    let blocks = coefs.chunks_exact_mut(L * tw).zip(res.chunks_exact_mut(L * N));
    for (block, (coefs, res)) in blocks.take(rows.div_ceil(L)).enumerate() {
        let mut t = [V::<L, NARROW>::ZERO; N];
        for (lane, row) in coefs.chunks_exact_mut(tw).take(rows - block * L).enumerate() {
            for (v, c) in t.iter_mut().zip(row) {
                v.0[lane] = *c;
                *c = 0;
            }
        }
        for v in &mut t[..tw] {
            // Dequant är redan klippt så här i 7.12.3. Görs igen för att
            // inget nedan ska kunna spilla, vad som än kommer in.
            *v = v.clip(tx.row_clamp);
            if tx.rect {
                *v = (*v * 2896).round2(12);
            }
        }
        kernel(&mut t);
        for v in &mut t {
            *v = v.round2(tx.row_shift).clip(tx.col_clamp);
        }
        for (lane, row) in res.chunks_exact_mut(N).enumerate() {
            if tx.flip_lr {
                for (out, v) in row.iter_mut().rev().zip(&t) {
                    *out = v.0[lane];
                }
            } else {
                for (out, v) in row.iter_mut().zip(&t) {
                    *out = v.0[lane];
                }
            }
        }
    }
}

/// Kolumntransformerna i 7.13.3, på plats i `res` där bara de `rows` första
/// raderna är annat än noll. flipUD görs här. `kernel` är kolumnernas
/// transform, och blockets bredd är en multipel av `L`.
#[inline(always)]
fn col_pass<const N: usize, const L: usize, const NARROW: bool>(
    tx: &Tx,
    rows: usize,
    res: &mut [i32],
    kernel: impl Fn(&mut [V<L, NARROW>; N]),
) {
    let w = 1 << tx.log2w;
    for x in (0..w).step_by(L) {
        let mut t = [V::<L, NARROW>::ZERO; N];
        for (v, row) in t.iter_mut().zip(res.chunks_exact(w)).take(rows) {
            *v = V::load(&row[x..]);
        }
        kernel(&mut t);
        if tx.flip_ud {
            for (v, row) in t.iter().zip(res.chunks_exact_mut(w).rev()) {
                v.round2(tx.col_shift).store(&mut row[x..]);
            }
        } else {
            for (v, row) in t.iter().zip(res.chunks_exact_mut(w)) {
                v.round2(tx.col_shift).store(&mut row[x..]);
            }
        }
    }
}

/// Round2( x, n ) i 4.7
#[inline(always)]
fn round2(x: i32, n: u32) -> i32 {
    (x + ((1 << n) >> 1)) >> n
}

/// Tillskottet till varje punkt när DC är den enda koefficienten och båda
/// riktningarna har DCT. I 7.13.2.3 ger då steg 12 Round2( T[ 0 ] * 2896, 12 )
/// på plats 0 och 1, och H-stegen sprider det talet, klippt, till alla platser.
fn dc_only(tx: &Tx, dc: i32) -> i32 {
    let mut v = dc.max(tx.row_clamp.lo).min(tx.row_clamp.hi);
    if tx.rect {
        v = round2(v * 2896, 12);
    }
    v = round2(v * 2896, 12).max(tx.row_clamp.lo).min(tx.row_clamp.hi);
    v = round2(v, tx.row_shift).max(tx.col_clamp.lo).min(tx.col_clamp.hi);
    v = round2(v * 2896, 12).max(tx.col_clamp.lo).min(tx.col_clamp.hi);
    round2(v, tx.col_shift)
}

/// Sista steget i 7.12.3 när alla punkter får samma tillskott. `max` ska
/// rymmas i bildpunkten. I en byte eller två läggs tillskottet till med
/// mättnad, som ger samma tal som klippningen: uppåt tar `max` vid och nedåt
/// stannar talet på 0. Så får många punkter plats i varje register.
#[inline(always)]
fn add_dc<P: Pixel>(dst: &mut PlaneMut<P>, x: usize, y: usize, w: usize, h: usize, dc: i32, max: i32) {
    for y in y..y + h {
        let row = dst.row_mut(x, y, w);
        if let Some(row) = same_mut::<P, u8>(row) {
            let (up, down, top) = (dc.clamp(0, 255) as u8, dc.clamp(-255, 0).unsigned_abs() as u8, max.clamp(0, 255) as u8);
            for p in row {
                *p = p.saturating_add(up).saturating_sub(down).min(top);
            }
        } else if let Some(row) = same_mut::<P, u16>(row) {
            let (up, down) = (dc.clamp(0, 65535) as u16, dc.clamp(-65535, 0).unsigned_abs() as u16);
            let top = max.clamp(0, 65535) as u16;
            for p in row {
                *p = p.saturating_add(up).saturating_sub(down).min(top);
            }
        } else {
            for p in row {
                *p = P::from_i32((p.to_i32() + dc).max(0).min(max));
            }
        }
    }
}

/// Sista steget i 7.12.3: resten läggs till bilden och klipps till bitdjupet.
#[inline(always)]
fn add<P: Pixel>(dst: &mut PlaneMut<P>, x: usize, y: usize, w: usize, res: &[i32], max: i32) {
    for (i, res) in res.chunks_exact(w).enumerate() {
        for (p, &r) in dst.row_mut(x, y + i, w).iter_mut().zip(res) {
            *p = P::from_i32((p.to_i32() + r).max(0).min(max));
        }
    }
}

/// `$f::<$first, N, $more>( ... )` för den längd N som `$log2` säger.
macro_rules! by_length {
    ($log2:expr, $f:ident [$($first:ty)?] [$($more:tt),*] ($($args:tt)*)) => {
        match $log2 {
            2 => $f::<$($first,)? 4, $($more),*>($($args)*),
            3 => $f::<$($first,)? 8, $($more),*>($($args)*),
            4 => $f::<$($first,)? 16, $($more),*>($($args)*),
            5 => $f::<$($first,)? 32, $($more),*>($($args)*),
            _ => $f::<$($first,)? 64, $($more),*>($($args)*),
        }
    };
}
#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
use by_length;

/// Den enkla vägen, fyra rader eller kolumner i taget.
mod plain {
    use super::*;

    // Kärnorna i egna funktioner: en kopia per längd, för både rader och
    // kolumner.
    #[inline(never)]
    fn dct<const N: usize, const L: usize, const NARROW: bool>(t: &mut [V<L, NARROW>; N], r: Clip) {
        inverse_dct::<_, N, 0>(t, r)
    }

    #[inline(never)]
    fn adst16<const L: usize, const NARROW: bool>(t: &mut [V<L, NARROW>; 16], r: Clip) {
        inverse_adst16(t, r)
    }

    /// Valet i 7.13.3. ADST finns bara för längderna 4, 8 och 16 (7.13.2.9).
    pub(super) fn transform<const N: usize, const L: usize, const NARROW: bool>(
        kind: Kind,
        t: &mut [V<L, NARROW>; N],
        r: Clip,
        wht_shift: u32,
    ) {
        match (kind, N) {
            (Kind::Dct, _) => dct(t, r),
            (Kind::Adst, 4) => {
                if let Some(t) = t.first_chunk_mut() {
                    *t = Num::adst4(*t);
                }
            }
            (Kind::Adst, 8) => {
                if let Some(t) = t.first_chunk_mut() {
                    inverse_adst8(t, r);
                }
            }
            (Kind::Adst, 16) => {
                if let Some(t) = t.first_chunk_mut() {
                    adst16(t, r);
                }
            }
            (Kind::Adst, _) => {}
            (Kind::Identity, _) => {
                for v in t {
                    *v = v.identity::<N>();
                }
            }
            (Kind::Wht, _) => {
                if let Some(t) = t.first_chunk_mut() {
                    inverse_wht(t, wht_shift);
                }
            }
        }
    }

    /// Transformerna och tillägget för ett block på högst AREA punkter. Egen
    /// funktion för att små block inte ska betala för de storas buffert.
    #[inline(never)]
    fn transform_add<P: Pixel, const AREA: usize, const ROWS: bool, const COLUMNS: bool>(
        dst: &mut PlaneMut<P>,
        x: usize,
        y: usize,
        tx: &Tx,
        coefs: &mut [i32],
        rows: usize,
        max: i32,
    ) {
        let mut buffer = [0i32; AREA];
        let w = 1 << tx.log2w;
        // 7.13.3: Residual, rad för rad, redan vänd enligt flipUD och flipLR.
        let Some(res) = buffer.get_mut(..w << tx.log2h) else { return };
        by_length!(tx.log2w, row_pass [] [4, ROWS] (tx, coefs, rows, res, |t| transform(tx.row, t, tx.row_clamp, 2)));
        by_length!(tx.log2h, col_pass [] [4, COLUMNS] (tx, rows, res, |t| transform(tx.col, t, tx.col_clamp, 0)));
        add(dst, x, y, w, res, max);
    }

    /// Ett block där de `rows` första raderna, en multipel av fyra, har
    /// koefficienter.
    pub(super) fn block<P: Pixel>(
        dst: &mut PlaneMut<P>,
        x: usize,
        y: usize,
        tx: &Tx,
        coefs: &mut [i32],
        rows: usize,
        max: i32,
    ) {
        match max {
            255 => sized::<P, true, true>(dst, x, y, tx, coefs, rows, max),
            1023 => sized::<P, false, true>(dst, x, y, tx, coefs, rows, max),
            _ => sized::<P, false, false>(dst, x, y, tx, coefs, rows, max),
        }
    }

    fn sized<P: Pixel, const ROWS: bool, const COLUMNS: bool>(
        dst: &mut PlaneMut<P>,
        x: usize,
        y: usize,
        tx: &Tx,
        coefs: &mut [i32],
        rows: usize,
        max: i32,
    ) {
        match 1usize << (tx.log2w + tx.log2h) {
            ..=64 => transform_add::<P, 64, ROWS, COLUMNS>(dst, x, y, tx, coefs, rows, max),
            ..=256 => transform_add::<P, 256, ROWS, COLUMNS>(dst, x, y, tx, coefs, rows, max),
            ..=1024 => transform_add::<P, 1024, ROWS, COLUMNS>(dst, x, y, tx, coefs, rows, max),
            _ => transform_add::<P, 4096, ROWS, COLUMNS>(dst, x, y, tx, coefs, rows, max),
        }
    }
}

/// 7.13.3 och sista steget i 7.12.3: den inversa transformen av ett block
/// avkvantiserade koefficienter, lagd till bilden med klippning.
///
/// `coefs[i * tw + j]` är standardens Dequant[ i ][ j ], där `tw` och `th` är
/// blockets bredd och höjd men högst 32. Tal utanför Dequants område klipps
/// dit, som i 7.12.3. `eob` är antalet koefficienter i avsökningsordning:
/// bara de platserna får vara annat än noll, och med `eob` 0 händer inget.
/// `coefs` lämnas tillbaka nollad.
///
/// Förutsättningar: `tx_type` finns för `tx_size` (ADST upp till 16 och
/// identitet upp till 32 åt det hållet), `lossless` kommer bara med TX_4X4,
/// `bit_depth` är 8, 10 eller 12 och ryms i `P`, `coefs` har minst `tw * th`
/// tal och blocket ryms i `dst`. Annars nollas `coefs` och bilden lämnas orörd.
/// Bilden ska redan ligga inom bitdjupet.
#[allow(clippy::too_many_arguments)]
pub fn inverse_transform_add<P: Pixel>(
    dst: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    tx_size: u8,
    tx_type: u8,
    lossless: bool,
    bit_depth: u8,
    coefs: &mut [i32],
    eob: usize,
) {
    // SAFETY: `cpu::level` ger bara vägar som processorn klarar.
    unsafe { transform_add_at(cpu::level(), dst, x, y, tx_size, tx_type, lossless, bit_depth, coefs, eob) }
}

/// `inverse_transform_add` med vägen utpekad.
///
/// # Safety
/// `level` ska vara en väg som processorn klarar.
#[allow(clippy::too_many_arguments)]
unsafe fn transform_add_at<P: Pixel>(
    level: Level,
    dst: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    tx_size: u8,
    tx_type: u8,
    lossless: bool,
    bit_depth: u8,
    coefs: &mut [i32],
    eob: usize,
) {
    let Some(tx) = Tx::of(tx_size, tx_type, lossless, bit_depth) else {
        coefs.fill(0);
        return;
    };
    let (w, h) = (1usize << tx.log2w, 1usize << tx.log2h);
    let (tw, th) = (w.min(32), h.min(32));
    let inside = w <= dst.width() && x <= dst.width() - w && h <= dst.height() && y <= dst.height() - h;
    if !inside || coefs.len() < tw * th || (P::BYTES == 1 && bit_depth != 8) {
        coefs.fill(0);
        return;
    }
    let coefs = &mut coefs[..tw * th];
    let max = (1 << bit_depth) - 1;

    if eob == 1 && tx.row == Kind::Dct && tx.col == Kind::Dct {
        let dc = dc_only(&tx, coefs[0]);
        coefs[0] = 0;
        #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
        if level == simd::LEVEL {
            // SAFETY: processorn klarar vägen, det har anroparen lovat.
            return unsafe { simd::dc(dst, x, y, w, h, dc, max) };
        }
        #[cfg(target_arch = "x86_64")]
        if level == sse::LEVEL {
            // SAFETY: som ovan.
            return unsafe { sse::dc(dst, x, y, w, h, dc, max) };
        }
        return add_dc(dst, x, y, w, h, dc, max);
    }

    // I alla avsökningsordningar ligger plats c på rad c eller högre upp, så
    // raderna från och med eob är noll. Bland de övriga söks den sista som har
    // något: en rad av nollor ger en rad av nollor (också genom Round2 och
    // klippningarna), så den behöver inte räknas.
    let mut rows = th.min(eob);
    while rows > 0 && coefs[(rows - 1) * tw..rows * tw].iter().fold(0, |a, &c| a | c) == 0 {
        rows -= 1;
    }
    if rows == 0 {
        // Bara nollor: bilden ändras inte, för den ligger redan inom bitdjupet.
        return;
    }
    let rows = rows.next_multiple_of(4);
    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    if level == simd::LEVEL && !lossless && simd::fits::<P>(bit_depth) {
        // SAFETY: processorn klarar vägen, det har anroparen lovat.
        return unsafe { simd::block(dst, x, y, &tx, coefs, rows, max) };
    }
    #[cfg(target_arch = "x86_64")]
    if level == sse::LEVEL && !lossless && sse::fits::<P>(bit_depth) {
        // SAFETY: som ovan.
        return unsafe { sse::block(dst, x, y, &tx, coefs, rows, max) };
    }
    let _ = level;
    plain::block(dst, x, y, &tx, coefs, rows, max)
}

#[cfg(test)]
mod tests {
    use super::super::tables::*;
    use super::*;

    /// Skuggar modulens funktion, så att proven nedan går genom den här:
    /// blocket räknas på varje väg som processorn klarar, och alla ska ge
    /// samma bild och lämna `coefs` nollad.
    #[allow(clippy::too_many_arguments)]
    fn inverse_transform_add<P: Pixel>(
        dst: &mut PlaneMut<P>,
        x: usize,
        y: usize,
        tx_size: u8,
        tx_type: u8,
        lossless: bool,
        bit_depth: u8,
        coefs: &mut [i32],
        eob: usize,
    ) {
        let (width, height) = (dst.width(), dst.height());
        let before: Vec<P> = (0..height).flat_map(|row| dst.row(0, row, width).to_vec()).collect();
        let input = coefs.to_vec();
        super::inverse_transform_add(dst, x, y, tx_size, tx_type, lossless, bit_depth, coefs, eob);
        for level in levels() {
            let (mut data, mut other) = (before.clone(), input.clone());
            let mut plane = PlaneMut::from_slice(&mut data, width, width, height);
            // SAFETY: `levels` ger bara vägar som processorn klarar.
            unsafe { transform_add_at(level, &mut plane, x, y, tx_size, tx_type, lossless, bit_depth, &mut other, eob) };
            let same = (0..height).all(|row| dst.row(0, row, width) == &data[row * width..][..width]);
            let what = format!("{tx_size} {tx_type} {lossless} {bit_depth} eob {eob}");
            assert!(same && other == *coefs, "{level:?} ger en annan bild: {what}");
        }
    }

    /// Slumptal som blir likadana varje gång (splitmix64).
    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut z = self.0;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            z ^ (z >> 31)
        }

        fn below(&mut self, n: usize) -> usize {
            (self.next() % n as u64) as usize
        }

        /// Jämnt mellan -amp och amp.
        fn signed(&mut self, amp: i64) -> i64 {
            (self.next() % (2 * amp as u64 + 1)) as i64 - amp
        }
    }

    // Härifrån till `text_block`: standardens text, ordagrant och med 64
    // bitar, att jämföra den snabba vägen med.

    fn round2_text(x: i64, n: u32) -> i64 {
        if n == 0 {
            return x;
        }
        (x + (1 << (n - 1))) >> n
    }

    fn clip3(x: i64, y: i64, z: i64) -> i64 {
        if z < x {
            x
        } else if z > y {
            y
        } else {
            z
        }
    }

    /// "Representable by a signed integer with x bits" i 4.1.
    fn fits(v: i64, x: u32) -> bool {
        v >= -(1i64 << (x - 1)) && v <= (1i64 << (x - 1)) - 1
    }

    fn brev_text(num_bits: i64, x: i64) -> i64 {
        let mut t = 0;
        for i in 0..num_bits {
            let bit = (x >> i) & 1;
            t += bit << (num_bits - 1 - i);
        }
        t
    }

    fn cos128_text(angle: i64) -> i64 {
        let angle2 = (angle & 255) as usize;
        match angle2 {
            0..=64 => i64::from(COS128_LOOKUP[angle2]),
            65..=128 => i64::from(COS128_LOOKUP[128 - angle2]) * -1,
            129..=192 => i64::from(COS128_LOOKUP[angle2 - 128]) * -1,
            _ => i64::from(COS128_LOOKUP[256 - angle2]),
        }
    }

    fn sin128_text(angle: i64) -> i64 {
        cos128_text(angle - 64)
    }

    /// Standardens T och funktionerna i 7.13.2.
    struct Text {
        t: [i64; 64],
        /// Falskt när strömmen har brutit mot ett krav i 7.13.2.
        valid: bool,
        /// Falskt när ett tal inte rymdes där den snabba vägen räknar med 32
        /// bitar. Då är svaren olika, och det får de vara.
        exact: bool,
        /// 8 bitars bild, och kolumnerna i 10 bitars: där klipper den
        /// snabba vägen till 16 bitar.
        narrow: bool,
    }

    impl Text {
        fn new() -> Text {
            Text { t: [0; 64], valid: true, exact: true, narrow: false }
        }

        fn b(&mut self, a: i64, b: i64, angle: i64, flip: i64, r: u32) {
            let (a, b) = (a as usize, b as usize);
            let x = self.t[a] * cos128_text(angle) - self.t[b] * sin128_text(angle);
            let y = self.t[a] * sin128_text(angle) + self.t[b] * cos128_text(angle);
            self.t[a] = round2_text(x, 12);
            self.t[b] = round2_text(y, 12);
            self.valid &= fits(self.t[a], r) && fits(self.t[b], r);
            self.exact &= fits(x + 2048, 32) && fits(y + 2048, 32);
            self.exact &= !self.narrow || fits(self.t[a], 16) && fits(self.t[b], 16);
            if flip == 1 {
                self.t.swap(a, b);
            }
        }

        fn h(&mut self, a: i64, b: i64, flip: i64, r: u32) {
            if flip == 1 {
                return self.h(b, a, 0, r);
            }
            let (a, b) = (a as usize, b as usize);
            let x = self.t[a];
            let y = self.t[b];
            self.t[a] = clip3(-(1 << (r - 1)), (1 << (r - 1)) - 1, x + y);
            self.t[b] = clip3(-(1 << (r - 1)), (1 << (r - 1)) - 1, x - y);
        }

        /// 7.13.2.2 och 7.13.2.3
        fn dct(&mut self, n: i64, r: u32) {
            let copy = self.t;
            for i in 0..1 << n {
                self.t[i as usize] = copy[brev_text(n, i) as usize];
            }
            if n == 6 {
                for i in 0..=15 {
                    self.b(32 + i, 63 - i, 63 - 4 * brev_text(4, i), 0, r);
                }
            }
            if n >= 5 {
                for i in 0..=7 {
                    self.b(16 + i, 31 - i, 6 + (brev_text(3, 7 - i) << 3), 0, r);
                }
            }
            if n == 6 {
                for i in 0..=15 {
                    self.h(32 + i * 2, 33 + i * 2, i & 1, r);
                }
            }
            if n >= 4 {
                for i in 0..=3 {
                    self.b(8 + i, 15 - i, 12 + (brev_text(2, 3 - i) << 4), 0, r);
                }
            }
            if n >= 5 {
                for i in 0..=7 {
                    self.h(16 + 2 * i, 17 + 2 * i, i & 1, r);
                }
            }
            if n == 6 {
                for i in 0..=3 {
                    for j in 0..=1 {
                        self.b(62 - i * 4 - j, 33 + i * 4 + j, 60 - 16 * brev_text(2, i) + 64 * j, 1, r);
                    }
                }
            }
            if n >= 3 {
                for i in 0..=1 {
                    self.b(4 + i, 7 - i, 56 - 32 * i, 0, r);
                }
            }
            if n >= 4 {
                for i in 0..=3 {
                    self.h(8 + 2 * i, 9 + 2 * i, i & 1, r);
                }
            }
            if n >= 5 {
                for i in 0..=1 {
                    for j in 0..=1 {
                        self.b(30 - 4 * i - j, 17 + 4 * i + j, 24 + (j << 6) + ((1 - i) << 5), 1, r);
                    }
                }
            }
            if n == 6 {
                for i in 0..=7 {
                    for j in 0..=1 {
                        self.h(32 + i * 4 + j, 35 + i * 4 - j, i & 1, r);
                    }
                }
            }
            for i in 0..=1 {
                self.b(2 * i, 2 * i + 1, 32 + 16 * i, 1 - i, r);
            }
            if n >= 3 {
                for i in 0..=1 {
                    self.h(4 + 2 * i, 5 + 2 * i, i, r);
                }
            }
            if n >= 4 {
                for i in 0..=1 {
                    self.b(14 - i, 9 + i, 48 + 64 * i, 1, r);
                }
            }
            if n >= 5 {
                for i in 0..=3 {
                    for j in 0..=1 {
                        self.h(16 + 4 * i + j, 19 + 4 * i - j, i & 1, r);
                    }
                }
            }
            if n == 6 {
                for i in 0..=1 {
                    for j in 0..=3 {
                        self.b(61 - i * 8 - j, 34 + i * 8 + j, 56 - i * 32 + (j >> 1) * 64, 1, r);
                    }
                }
            }
            for i in 0..=1 {
                self.h(i, 3 - i, 0, r);
            }
            if n >= 3 {
                self.b(6, 5, 32, 1, r);
            }
            if n >= 4 {
                for i in 0..=1 {
                    for j in 0..=1 {
                        self.h(8 + 4 * i + j, 11 + 4 * i - j, i, r);
                    }
                }
            }
            if n >= 5 {
                for i in 0..=3 {
                    self.b(29 - i, 18 + i, 48 + (i >> 1) * 64, 1, r);
                }
            }
            if n == 6 {
                for i in 0..=3 {
                    for j in 0..=3 {
                        self.h(32 + 8 * i + j, 39 + 8 * i - j, i & 1, r);
                    }
                }
            }
            if n >= 3 {
                for i in 0..=3 {
                    self.h(i, 7 - i, 0, r);
                }
            }
            if n >= 4 {
                for i in 0..=1 {
                    self.b(13 - i, 10 + i, 32, 1, r);
                }
            }
            if n >= 5 {
                for i in 0..=1 {
                    for j in 0..=3 {
                        self.h(16 + i * 8 + j, 23 + i * 8 - j, i, r);
                    }
                }
            }
            if n == 6 {
                for i in 0..=7 {
                    self.b(59 - i, 36 + i, if i < 4 { 48 } else { 112 }, 1, r);
                }
            }
            if n >= 4 {
                for i in 0..=7 {
                    self.h(i, 15 - i, 0, r);
                }
            }
            if n >= 5 {
                for i in 0..=3 {
                    self.b(27 - i, 20 + i, 32, 1, r);
                }
            }
            if n == 6 {
                for i in 0..=7 {
                    self.h(32 + i, 47 - i, 0, r);
                    self.h(48 + i, 63 - i, 1, r);
                }
            }
            if n >= 5 {
                for i in 0..=15 {
                    self.h(i, 31 - i, 0, r);
                }
            }
            if n == 6 {
                for i in 0..=7 {
                    self.b(55 - i, 40 + i, 32, 1, r);
                }
            }
            if n == 6 {
                for i in 0..=31 {
                    self.h(i, 63 - i, 0, r);
                }
            }
        }

        /// 7.13.2.4
        fn adst_input_permutation(&mut self, n: i64) {
            let n0 = 1 << n;
            let copy = self.t;
            for i in 0..n0 {
                let idx = if i & 1 != 0 { i - 1 } else { n0 - i - 1 };
                self.t[i as usize] = copy[idx as usize];
            }
        }

        /// 7.13.2.5
        fn adst_output_permutation(&mut self, n: i64) {
            let n0 = 1 << n;
            let copy = self.t;
            for i in 0..n0 {
                let a = (i >> 3) & 1;
                let b = ((i >> 2) & 1) ^ ((i >> 3) & 1);
                let c = ((i >> 1) & 1) ^ ((i >> 2) & 1);
                let d = (i & 1) ^ ((i >> 1) & 1);
                let idx = ((d << 3) | (c << 2) | (b << 1) | a) >> (4 - n);
                self.t[i as usize] = if i & 1 != 0 { -copy[idx as usize] } else { copy[idx as usize] };
            }
        }

        /// 7.13.2.6
        fn adst4(&mut self, r: u32) {
            const SINPI_1_9: i64 = 1321;
            const SINPI_2_9: i64 = 2482;
            const SINPI_3_9: i64 = 3344;
            const SINPI_4_9: i64 = 3803;
            let t = &mut self.t;
            let mut s = [0i64; 7];
            let mut x = [0i64; 4];
            let mut stored = Vec::new();

            s[0] = SINPI_1_9 * t[0];
            s[1] = SINPI_2_9 * t[0];
            s[2] = SINPI_3_9 * t[1];
            s[3] = SINPI_4_9 * t[2];
            s[4] = SINPI_1_9 * t[2];
            s[5] = SINPI_2_9 * t[3];
            s[6] = SINPI_4_9 * t[3];
            let a7 = t[0] - t[2];
            let b7 = a7 + t[3];
            stored.extend(s);

            s[0] = s[0] + s[3];
            s[1] = s[1] - s[4];
            s[3] = s[2];
            s[2] = SINPI_3_9 * b7;
            stored.extend(s);

            s[0] = s[0] + s[5];
            s[1] = s[1] - s[6];
            stored.extend(s);

            x[0] = s[0] + s[3];
            x[1] = s[1] + s[3];
            x[2] = s[2];
            x[3] = s[0] + s[1];
            stored.extend(x);

            x[3] = x[3] - s[3];
            stored.extend(x);

            t[0] = round2_text(x[0], 12);
            t[1] = round2_text(x[1], 12);
            t[2] = round2_text(x[2], 12);
            t[3] = round2_text(x[3], 12);

            self.valid &= stored.iter().all(|&v| fits(v, r + 12)) && fits(a7, r + 1) && fits(b7, r);
            self.exact &= x.iter().all(|&v| fits(v, 32));
            // 2^15 kan bli svaret också i en giltig ström. Det klipps senare.
            self.exact &= !self.narrow || t[..4].iter().all(|&v| fits(v, 16) || v == 1 << 15);
        }

        /// 7.13.2.7
        fn adst8(&mut self, r: u32) {
            self.adst_input_permutation(3);
            for i in 0..=3 {
                self.b(2 * i, 2 * i + 1, 60 - 16 * i, 1, r);
            }
            for i in 0..=3 {
                self.h(i, 4 + i, 0, r);
            }
            for i in 0..=1 {
                self.b(4 + 3 * i, 5 + i, 48 - 32 * i, 1, r);
            }
            for i in 0..=1 {
                for j in 0..=1 {
                    self.h(4 * j + i, 2 + 4 * j + i, 0, r);
                }
            }
            for i in 0..=1 {
                self.b(2 + 4 * i, 3 + 4 * i, 32, 1, r);
            }
            self.adst_output_permutation(3);
        }

        /// 7.13.2.8
        fn adst16(&mut self, r: u32) {
            self.adst_input_permutation(4);
            for i in 0..=7 {
                self.b(2 * i, 2 * i + 1, 62 - 8 * i, 1, r);
            }
            for i in 0..=7 {
                self.h(i, 8 + i, 0, r);
            }
            for i in 0..=1 {
                self.b(8 + 2 * i, 9 + 2 * i, 56 - 32 * i, 1, r);
                self.b(13 + 2 * i, 12 + 2 * i, 8 + 32 * i, 1, r);
            }
            for i in 0..=3 {
                for j in 0..=1 {
                    self.h(8 * j + i, 4 + 8 * j + i, 0, r);
                }
            }
            for i in 0..=1 {
                for j in 0..=1 {
                    self.b(4 + 8 * j + 3 * i, 5 + 8 * j + i, 48 - 32 * i, 1, r);
                }
            }
            for i in 0..=1 {
                for j in 0..=3 {
                    self.h(4 * j + i, 2 + 4 * j + i, 0, r);
                }
            }
            for i in 0..=3 {
                self.b(2 + 4 * i, 3 + 4 * i, 32, 1, r);
            }
            self.adst_output_permutation(4);
        }

        /// 7.13.2.9
        fn adst(&mut self, n: i64, r: u32) {
            if n == 2 {
                self.adst4(r);
            } else if n == 3 {
                self.adst8(r);
            } else {
                self.adst16(r);
            }
        }

        /// 7.13.2.10
        fn wht(&mut self, shift: u32) {
            let t = &mut self.t;
            let mut a = t[0] >> shift;
            let mut c = t[1] >> shift;
            let mut d = t[2] >> shift;
            let mut b = t[3] >> shift;
            a += c;
            d -= b;
            let e = (a - d) >> 1;
            b = e - b;
            c = e - c;
            a -= b;
            d += c;
            t[0] = a;
            t[1] = b;
            t[2] = c;
            t[3] = d;
        }

        /// 7.13.2.11 till 7.13.2.15
        fn identity(&mut self, n: i64) {
            for i in 0..1usize << n {
                self.t[i] = match n {
                    2 => round2_text(self.t[i] * 5793, 12),
                    3 => self.t[i] * 2,
                    4 => round2_text(self.t[i] * 11586, 12),
                    _ => self.t[i] * 4,
                };
            }
        }
    }

    /// Ett block att pröva.
    #[derive(Clone, Copy, Debug)]
    struct Case {
        tx_size: u8,
        tx_type: u8,
        lossless: bool,
        bit_depth: u8,
    }

    impl Case {
        fn dims(&self) -> (usize, usize) {
            (usize::from(TX_WIDTH[usize::from(self.tx_size)]), usize::from(TX_HEIGHT[usize::from(self.tx_size)]))
        }

        /// Antalet koefficienter: bredden och höjden, men högst 32.
        fn coded(&self) -> (usize, usize) {
            let (w, h) = self.dims();
            (w.min(32), h.min(32))
        }
    }

    /// 7.13.3: Residual ur Dequant, och om strömmen var giltig och om den
    /// snabba vägen ska ge samma tal.
    fn text_residual(case: &Case, dequant: &[[i64; 64]; 64]) -> (Vec<Vec<i64>>, bool, bool) {
        let tx_sz = usize::from(case.tx_size);
        let plane_tx_type = case.tx_type;
        let lossless = case.lossless;
        let bit_depth = u32::from(case.bit_depth);

        let log2w = i64::from(TX_WIDTH_LOG2[tx_sz]);
        let log2h = i64::from(TX_HEIGHT_LOG2[tx_sz]);
        let w = 1usize << log2w;
        let h = 1usize << log2h;
        let row_shift = if lossless { 0 } else { u32::from(TRANSFORM_ROW_SHIFT[tx_sz]) };
        let col_shift = if lossless { 0 } else { 4 };
        let row_clamp_range = bit_depth + 8;
        let col_clamp_range = (bit_depth + 6).max(16);

        let mut residual = vec![vec![0i64; w]; h];
        let mut text = Text { narrow: bit_depth == 8, ..Text::new() };
        for i in 0..h {
            for j in 0..w {
                text.t[j] = if i < 32 && j < 32 { dequant[i][j] } else { 0 };
            }
            if (log2w - log2h).abs() == 1 {
                for j in 0..w {
                    text.t[j] = round2_text(text.t[j] * 2896, 12);
                }
            }
            if lossless {
                text.wht(2);
            } else if [DCT_DCT, ADST_DCT, FLIPADST_DCT, H_DCT].contains(&plane_tx_type) {
                text.dct(log2w, row_clamp_range);
            } else if [
                DCT_ADST,
                ADST_ADST,
                DCT_FLIPADST,
                FLIPADST_FLIPADST,
                ADST_FLIPADST,
                FLIPADST_ADST,
                H_ADST,
                H_FLIPADST,
            ]
            .contains(&plane_tx_type)
            {
                text.adst(log2w, row_clamp_range);
            } else {
                text.identity(log2w);
            }
            for j in 0..w {
                residual[i][j] = round2_text(text.t[j], row_shift);
            }
        }
        for row in &mut residual {
            for v in row {
                *v = clip3(-(1 << (col_clamp_range - 1)), (1 << (col_clamp_range - 1)) - 1, *v);
            }
        }
        text.narrow = bit_depth <= 10;
        for j in 0..w {
            for i in 0..h {
                text.t[i] = residual[i][j];
            }
            if lossless {
                text.wht(0);
            } else if [DCT_DCT, DCT_ADST, DCT_FLIPADST, V_DCT].contains(&plane_tx_type) {
                text.dct(log2h, col_clamp_range);
            } else if [
                ADST_DCT,
                ADST_ADST,
                FLIPADST_DCT,
                FLIPADST_FLIPADST,
                ADST_FLIPADST,
                FLIPADST_ADST,
                V_ADST,
                V_FLIPADST,
            ]
            .contains(&plane_tx_type)
            {
                text.adst(log2h, col_clamp_range);
            } else {
                text.identity(log2h);
            }
            for i in 0..h {
                residual[i][j] = round2_text(text.t[i], col_shift);
            }
        }
        (residual, text.valid, text.exact)
    }

    /// 7.12.3 från steg 1f: `frame` efter blocket med övre vänstra hörnet i
    /// (x, y), och om den snabba vägen ska ge samma bild. `coefs` är talen
    /// som steg 1f klipper till Dequant.
    fn text_block(case: &Case, coefs: &[i32], frame: &mut [Vec<i64>], x: usize, y: usize) -> bool {
        let bit_depth = u32::from(case.bit_depth);
        let (w, h) = case.dims();
        let (tw, th) = case.coded();
        let flip_ud = [FLIPADST_DCT, FLIPADST_ADST, V_FLIPADST, FLIPADST_FLIPADST].contains(&case.tx_type);
        let flip_lr = [DCT_FLIPADST, ADST_FLIPADST, H_FLIPADST, FLIPADST_FLIPADST].contains(&case.tx_type);

        let mut dequant = [[0i64; 64]; 64];
        for i in 0..th {
            for j in 0..tw {
                let dq2 = i64::from(coefs[i * tw + j]);
                dequant[i][j] = clip3(-(1 << (7 + bit_depth)), (1 << (7 + bit_depth)) - 1, dq2);
            }
        }
        let (residual, valid, exact) = text_residual(case, &dequant);
        assert!(exact || !valid, "en giltig ström ska alltid ge samma tal: {case:?}");
        for i in 0..h {
            for j in 0..w {
                let xx = if flip_lr { w - j - 1 } else { j };
                let yy = if flip_ud { h - i - 1 } else { i };
                let sum = frame[y + yy][x + xx] + residual[i][j];
                frame[y + yy][x + xx] = clip3(0, (1 << bit_depth) - 1, sum);
            }
        }
        exact
    }

    /// Kanten runt blocket i provplanet: den ska lämnas orörd.
    const EDGE: usize = 5;

    /// Ett plan med slumpad bild, lagom för blocket: (punkter, radlängd, bredd, höjd).
    fn plane_for(case: &Case, seed: u64) -> (Vec<i32>, usize, usize, usize) {
        let (w, h) = case.dims();
        let mut rng = Rng(seed);
        let (width, height) = (w + 2 * EDGE, h + 2 * EDGE);
        let stride = width + rng.below(4);
        let max = (1usize << case.bit_depth) - 1;
        // Ibland nära kanterna av bitdjupet, så att klippningen prövas.
        let style = rng.below(4);
        let data = (0..stride * height)
            .map(|_| match style {
                0 => rng.below(max / 8) as i32,
                1 => (max - rng.below(max / 8)) as i32,
                _ => rng.below(max + 1) as i32,
            })
            .collect();
        (data, stride, width, height)
    }

    /// Planet efter `inverse_transform_add`.
    fn fast<P: Pixel>(case: &Case, coefs: &[i32], eob: usize, seed: u64) -> Vec<i64> {
        let (data, stride, width, height) = plane_for(case, seed);
        let mut data: Vec<P> = data.into_iter().map(P::from_i32).collect();
        let mut coefs = coefs.to_vec();
        let mut plane = PlaneMut::from_slice(&mut data, stride, width, height);
        inverse_transform_add(
            &mut plane,
            EDGE,
            EDGE,
            case.tx_size,
            case.tx_type,
            case.lossless,
            case.bit_depth,
            &mut coefs,
            eob,
        );
        assert!(coefs.iter().all(|&c| c == 0), "koefficienterna är inte nollade: {case:?}");
        data.iter().map(|p| i64::from(p.to_i32())).collect()
    }

    /// Samma plan efter standardens text, och om den snabba vägen ska ge samma.
    fn text(case: &Case, coefs: &[i32], seed: u64) -> (Vec<i64>, bool) {
        let (data, stride, _, height) = plane_for(case, seed);
        let mut frame: Vec<Vec<i64>> =
            (0..height).map(|y| data[y * stride..][..stride].iter().map(|&p| i64::from(p)).collect()).collect();
        let exact = text_block(case, coefs, &mut frame, EDGE, EDGE);
        (frame.concat(), exact)
    }

    /// `fast` med den sorts bildpunkter som bitdjupet har. Åtta bitar får
    /// ligga i båda sorterna.
    fn fast_any(case: &Case, coefs: &[i32], eob: usize, seed: u64) -> Vec<i64> {
        if case.bit_depth == 8 && seed % 4 != 0 {
            fast::<u8>(case, coefs, eob, seed)
        } else {
            fast::<u16>(case, coefs, eob, seed)
        }
    }

    /// Jämför den snabba vägen med texten. Ger sant om bilderna skulle vara
    /// lika (och då var de det).
    fn check(case: &Case, coefs: &[i32], eob: usize, seed: u64) -> bool {
        let (want, exact) = text(case, coefs, seed);
        let got = fast_any(case, coefs, eob, seed);
        if exact {
            assert!(got == want, "fel bild: {case:?} eob {eob} frö {seed}");
        }
        exact
    }

    /// Om 7.13.2 har de transformer som typen behöver för storleken.
    fn exists(tx_size: u8, tx_type: u8) -> bool {
        let w = TX_WIDTH[usize::from(tx_size)];
        let h = TX_HEIGHT[usize::from(tx_size)];
        let (row, col) = NAMES[usize::from(tx_type)];
        let ok = |f: F, n: u8| match f {
            F::Dct => true,
            F::Adst | F::FlipAdst => n <= 16,
            F::Id => n <= 32,
        };
        ok(row, w) && ok(col, h)
    }

    /// Alla block som finns: storlek, typ och bitdjup, och de förlustfria.
    fn cases() -> Vec<Case> {
        let mut all = Vec::new();
        for bit_depth in [8, 10, 12] {
            for tx_size in 0..TX_SIZES_ALL as u8 {
                for tx_type in 0..TX_TYPES as u8 {
                    if exists(tx_size, tx_type) {
                        all.push(Case { tx_size, tx_type, lossless: false, bit_depth });
                    }
                }
            }
            for tx_type in 0..TX_TYPES as u8 {
                all.push(Case { tx_size: TX_4X4, tx_type, lossless: true, bit_depth });
            }
        }
        all
    }

    /// En 1D-transform som tabellen i avsnitt 3 beskriver den.
    #[derive(Clone, Copy, PartialEq, Debug)]
    enum F {
        Dct,
        Adst,
        FlipAdst,
        Id,
    }

    /// Tabellen över transformtyper i avsnitt 3: (rader, kolumner).
    const NAMES: [(F, F); 16] = [
        (F::Dct, F::Dct),           // DCT_DCT
        (F::Dct, F::Adst),          // ADST_DCT
        (F::Adst, F::Dct),          // DCT_ADST
        (F::Adst, F::Adst),         // ADST_ADST
        (F::Dct, F::FlipAdst),      // FLIPADST_DCT
        (F::FlipAdst, F::Dct),      // DCT_FLIPADST
        (F::FlipAdst, F::FlipAdst), // FLIPADST_FLIPADST
        (F::FlipAdst, F::Adst),     // ADST_FLIPADST
        (F::Adst, F::FlipAdst),     // FLIPADST_ADST
        (F::Id, F::Id),             // IDTX
        (F::Id, F::Dct),            // V_DCT
        (F::Dct, F::Id),            // H_DCT
        (F::Id, F::Adst),           // V_ADST
        (F::Adst, F::Id),           // H_ADST
        (F::Id, F::FlipAdst),       // V_FLIPADST
        (F::FlipAdst, F::Id),       // H_FLIPADST
    ];

    /// Vad utgång i får av ingång k i transformen av längd n, som den är
    /// tänkt innan den gjordes om till heltal.
    fn basis(f: F, n: usize, i: usize, k: usize) -> f64 {
        use std::f64::consts::{PI, SQRT_2};
        let (nf, fi, fk) = (n as f64, i as f64, k as f64);
        match f {
            F::Dct => (if k == 0 { 1.0 / SQRT_2 } else { 1.0 }) * ((2.0 * fi + 1.0) * fk * PI / (2.0 * nf)).cos(),
            F::Adst if n == 4 => 2.0 * SQRT_2 / 3.0 * ((fi + 1.0) * (2.0 * fk + 1.0) * PI / 9.0).sin(),
            F::Adst => ((2.0 * fi + 1.0) * (2.0 * fk + 1.0) * PI / (4.0 * nf)).sin(),
            F::FlipAdst => basis(F::Adst, n, n - 1 - i, k),
            F::Id => match n {
                _ if i != k => 0.0,
                4 => SQRT_2,
                8 => 2.0,
                16 => 2.0 * SQRT_2,
                _ => 4.0,
            },
        }
    }

    #[test]
    fn cos128_ar_cosinus() {
        use std::f64::consts::PI;
        for angle in -300..600 {
            let cos = (4096.0 * (f64::from(angle) * PI / 128.0).cos()).round() as i64;
            let sin = (4096.0 * (f64::from(angle) * PI / 128.0).sin()).round() as i64;
            assert_eq!(i64::from(cos128(angle)), cos, "cos128({angle})");
            assert_eq!(i64::from(sin128(angle)), sin, "sin128({angle})");
            assert_eq!(cos128_text(i64::from(angle)), cos);
            assert_eq!(sin128_text(i64::from(angle)), sin);
        }
    }

    #[test]
    fn brev_vander_bitarna() {
        for bits in 1..=6 {
            for x in 0..1 << bits {
                let want = (x as u32).reverse_bits() >> (32 - bits);
                assert_eq!(brev(bits, x) as u32, want);
                assert_eq!(brev_text(i64::from(bits), i64::from(x)) as u32, want);
            }
        }
    }

    /// Texten mot flyttal: DCT och ADST i alla längder gör det de heter.
    #[test]
    fn texten_mot_flyttal() {
        let mut rng = Rng(1);
        for (f, sizes) in [(F::Dct, 2..=6), (F::Adst, 2..=4)] {
            for n in sizes {
                let len = 1usize << n;
                let mut worst = 0f64;
                for _ in 0..200 {
                    let input: Vec<i64> = (0..len).map(|_| rng.signed(1000)).collect();
                    let mut text = Text::new();
                    text.t[..len].copy_from_slice(&input);
                    if f == F::Dct {
                        text.dct(n, 20);
                    } else {
                        text.adst(n, 20);
                    }
                    assert!(text.valid && text.exact);
                    for i in 0..len {
                        let want: f64 = (0..len).map(|k| input[k] as f64 * basis(f, len, i, k)).sum();
                        worst = worst.max((text.t[i] as f64 - want).abs());
                    }
                }
                // Avrundningen ger några enheter; en fjäril på fel plats ger hundratals.
                assert!(worst < 16.0, "{f:?} {len}: avvikelse {worst}");
            }
        }
    }

    /// Vägarna som går att pröva på den här processorn.
    fn levels() -> Vec<Level> {
        cpu::all().collect()
    }

    /// Kärnan för `L` rader på en gång mot texten för var och en av dem, på
    /// den enkla vägen. Ger sant om alla skulle bli lika (och då blev de det).
    fn kernel_vs_text<const N: usize, const L: usize>(kind: Kind, r: u32, shift: u32, input: &[[i64; N]; L]) -> bool {
        let n = i64::from(N.trailing_zeros());
        let mut t = [V::<L>::ZERO; N];
        for (lane, row) in input.iter().enumerate() {
            for (v, &x) in t.iter_mut().zip(row) {
                v.0[lane] = x as i32;
            }
        }
        plain::transform(kind, &mut t, Clip::signed(r), shift);
        let mut all = true;
        for (lane, row) in input.iter().enumerate() {
            let mut text = Text::new();
            text.t[..N].copy_from_slice(row);
            match kind {
                Kind::Dct => text.dct(n, r),
                Kind::Adst => text.adst(n, r),
                Kind::Identity => text.identity(n),
                Kind::Wht => text.wht(shift),
            }
            assert!(text.exact || !text.valid, "en giltig ström ska alltid ge samma tal");
            assert!(text.exact || r == 20, "bara raderna i 12 bitars bild kan spilla");
            if text.exact {
                for k in 0..N {
                    assert_eq!(i64::from(t[k].0[lane]), text.t[k], "{N}x{L} r {r} plats {k}: in {row:?}");
                }
            }
            all &= text.exact;
        }
        all
    }

    /// Alla kärnor av längd N och med L i bredd, med slumpade tal och med
    /// ytterligheterna, för de tre klippningar som finns. Talen in ryms
    /// alltid i r bitar: det ser 7.12.3 och klippningen mellan rader och
    /// kolumner till.
    fn kernels<const N: usize, const L: usize>(rng: &mut Rng) -> (usize, usize) {
        let (mut exact, mut total) = (0, 0);
        for kind in [Kind::Dct, Kind::Adst, Kind::Identity, Kind::Wht] {
            if !kind.has(N.trailing_zeros()) {
                continue;
            }
            for r in [16, 18, 20] {
                let (lo, hi) = (-(1i64 << (r - 1)), (1i64 << (r - 1)) - 1);
                let mut inputs = Vec::new();
                for amp in [1, 2, 300, hi >> 6, hi >> 3, hi >> 1, hi] {
                    for _ in 0..40 {
                        inputs.push([[0i64; N]; L].map(|row| row.map(|_| rng.signed(amp).max(lo))));
                    }
                }
                // Störst och minst överallt, varannan, och en ensam stor.
                let mut lane = 0;
                inputs.push([[0i64; N]; L].map(|_| {
                    lane += 1;
                    match lane % 4 {
                        1 => [hi; N],
                        3 => [hi; N].map(|_| [lo, hi][rng.below(2)]),
                        _ => [lo; N],
                    }
                }));
                let mut k = 0;
                inputs.push([[0i64; N]; L].map(|row| {
                    row.map(|_| {
                        k += 1;
                        if k % 2 == 0 { hi } else { lo }
                    })
                }));
                for _ in 0..40 {
                    inputs.push([[0i64; N]; L].map(|mut row| {
                        row[rng.below(N)] = [lo, hi][rng.below(2)];
                        row
                    }));
                }
                for input in &inputs {
                    for shift in [0, 2] {
                        total += 1;
                        exact += usize::from(kernel_vs_text(kind, r, shift, input));
                    }
                }
            }
        }
        (exact, total)
    }

    #[test]
    fn karnorna_mot_texten() {
        let mut rng = Rng(2);
        let counts = [
            kernels::<4, 4>(&mut rng),
            kernels::<8, 4>(&mut rng),
            kernels::<16, 4>(&mut rng),
            kernels::<32, 4>(&mut rng),
            kernels::<64, 4>(&mut rng),
            kernels::<4, 8>(&mut rng),
            kernels::<8, 8>(&mut rng),
            kernels::<16, 8>(&mut rng),
            kernels::<32, 8>(&mut rng),
            kernels::<64, 8>(&mut rng),
        ];
        let exact: usize = counts.iter().map(|c| c.0).sum();
        let total: usize = counts.iter().map(|c| c.1).sum();
        println!("{exact} av {total} jämförda");
        assert!(exact * 10 > total * 9);
    }

    /// Giltiga tal precis vid kanten av 32 bitar. Dit når bara raderna i 12
    /// bitars bild, och slumpen hittar inte dit.
    #[test]
    fn giltigt_vid_kanten_av_32_bitar() {
        let cases: [(Kind, [i64; 4], [i64; 4]); 3] = [
            // x[ 0 ] blir 2147482471: avrundningen får inte lägga till 2048 först.
            (Kind::Adst, [196118, 196117, 196117, 196117], [524288, 33612, 160112, 77567]),
            // B ger precis det största talet som ryms i 20 bitar.
            (Kind::Dct, [370767, 0, -370766, 0], [1, 524287, 524287, 1]),
            // x blir -2147485360 och ryms inte i 32 bitar, men Round2( x, 12 )
            // är -524288 och giltigt: delsumman får slå runt.
            (Kind::Dct, [-370768, 0, 370767, 0], [-1, -524288, -524288, -1]),
        ];
        for (kind, input, want) in cases {
            let mut text = Text::new();
            text.t[..4].copy_from_slice(&input);
            match kind {
                Kind::Adst => text.adst(2, 20),
                _ => text.dct(2, 20),
            }
            assert!(text.valid && text.exact);
            assert_eq!(text.t[..4], want);
            assert!(kernel_vs_text(kind, 20, 0, &[input; 4]));
            assert!(kernel_vs_text(kind, 20, 0, &[input; 8]));

            // Samma tal som första rad i ett block.
            let tx_type = if kind == Kind::Adst { DCT_ADST } else { DCT_DCT };
            let case = Case { tx_size: TX_4X4, tx_type, lossless: false, bit_depth: 12 };
            let mut coefs = vec![0i32; 16];
            for (c, &v) in coefs.iter_mut().zip(&input) {
                *c = v as i32;
            }
            assert!(check(&case, &coefs, 16, 11));
        }
    }

    /// Koefficienter av olika slag för ett block.
    fn pattern(case: &Case, style: usize, rng: &mut Rng) -> Vec<i32> {
        let (tw, th) = case.coded();
        let lim = 1i64 << (case.bit_depth + 7);
        let mut coefs = vec![0i32; tw * th];
        match style {
            // Några få i det låga hörnet, som i en vanlig ström.
            0 => {
                for _ in 0..1 + rng.below(6) {
                    coefs[rng.below(th.min(8)) * tw + rng.below(tw.min(8))] = rng.signed(lim / 64) as i32;
                }
            }
            // Alla, små.
            1 => coefs.iter_mut().for_each(|c| *c = rng.signed(64) as i32),
            // Alla, måttliga.
            2 => coefs.iter_mut().for_each(|c| *c = rng.signed(lim / 256) as i32),
            // En enda var som helst, så stor den får vara.
            3 => coefs[rng.below(tw * th)] = [-lim, lim - 1][rng.below(2)] as i32,
            // Alla, över hela Dequants område.
            4 => coefs.iter_mut().for_each(|c| *c = rng.signed(lim - 1) as i32),
            // Ytterligheter, också sådana som 7.12.3 skulle ha klippt.
            5 => coefs.fill(i32::MAX),
            6 => coefs.fill(i32::MIN),
            7 => coefs.iter_mut().for_each(|c| *c = [i32::MIN, i32::MAX][rng.below(2)]),
            8 => coefs.iter_mut().enumerate().for_each(|(k, c)| {
                *c = if (k / tw + k % tw) % 2 == 0 { lim - 1 } else { -lim } as i32;
            }),
            _ => coefs.iter_mut().for_each(|c| *c = [-lim, lim - 1, 0, 1, -1][rng.below(5)] as i32),
        }
        coefs
    }

    #[test]
    fn blocken_mot_texten() {
        let mut rng = Rng(3);
        let (mut exact, mut total) = (0, 0);
        for case in cases() {
            let (tw, th) = case.coded();
            for trial in 0..10 {
                let coefs = pattern(&case, trial % 5, &mut rng);
                total += 1;
                exact += usize::from(check(&case, &coefs, tw * th, rng.next()));
            }
        }
        println!("{exact} av {total} block jämförda");
        assert!(exact * 10 > total * 8);
    }

    /// Ett tal som minns hur stort något blev på vägen genom en kärna.
    #[derive(Clone, Copy)]
    struct Probe(f64);

    thread_local! {
        static LARGEST: std::cell::Cell<f64> = const { std::cell::Cell::new(0.0) };
    }

    impl Probe {
        fn seen(v: f64) -> Probe {
            LARGEST.set(LARGEST.get().max(v.abs()));
            Probe(v)
        }
    }

    impl Num for Probe {
        const ZERO: Self = Probe(0.0);

        fn rot(a: Self, b: Self, cos: i32, sin: i32) -> (Self, Self) {
            let (cos, sin) = (f64::from(cos) / 4096.0, f64::from(sin) / 4096.0);
            (Self::seen(a.0 * cos - b.0 * sin), Self::seen(a.0 * sin + b.0 * cos))
        }

        fn had(a: Self, b: Self, _: Clip) -> (Self, Self) {
            (Self::seen(a.0 + b.0), Self::seen(a.0 - b.0))
        }

        fn negate(self) -> Self {
            Self::seen(-self.0)
        }

        fn adst4(t: [Self; 4]) -> [Self; 4] {
            let sum = |k: [i32; 4]| Self::seen(t.iter().zip(k).map(|(t, k)| t.0 * f64::from(k) / 4096.0).sum());
            [
                sum([SINPI_1_9, SINPI_3_9, SINPI_4_9, SINPI_2_9]),
                sum([SINPI_2_9, SINPI_3_9, -SINPI_1_9, -SINPI_4_9]),
                sum([SINPI_3_9, 0, -SINPI_3_9, SINPI_3_9]),
                sum([SINPI_4_9, -SINPI_3_9, SINPI_2_9, -SINPI_1_9]),
            ]
        }

        fn identity<const N: usize>(self) -> Self {
            self
        }
    }

    /// Det som `SMALL` i itx_simd.rs bygger på. Kärnorna är linjära, så det
    /// räcker att se vad en etta på varje plats för sig blir som störst.
    #[test]
    fn inget_vaxer_mer_an_dubbelt() {
        fn largest<const N: usize>(kernel: impl Fn(&mut [Probe; N])) -> f64 {
            LARGEST.set(0.0);
            for at in 0..N {
                let mut t = [Probe::ZERO; N];
                t[at] = Probe(1.0);
                kernel(&mut t);
            }
            LARGEST.get()
        }
        let r = Clip::signed(16);
        let all = [
            largest::<4>(|t| inverse_dct::<_, 4, 0>(t, r)),
            largest::<8>(|t| inverse_dct::<_, 8, 0>(t, r)),
            largest::<16>(|t| inverse_dct::<_, 16, 0>(t, r)),
            largest::<32>(|t| inverse_dct::<_, 32, 0>(t, r)),
            largest::<64>(|t| inverse_dct::<_, 64, 0>(t, r)),
            largest::<4>(|t| *t = Probe::adst4(*t)),
            largest::<8>(|t| inverse_adst8(t, r)),
            largest::<16>(|t| inverse_adst16(t, r)),
        ];
        println!("{all:?}");
        assert!(all.iter().all(|&v| v > 0.5 && v <= 2.0), "{all:?}");
    }

    /// 10 bitar med koefficienter kring gränsen där de snabba vägarna byter
    /// mellan 16 och 32 bitar: summan precis på den, strax över och under.
    #[test]
    fn sma_koefficienter_i_10_bitar() {
        let mut rng = Rng(77);
        let mut exact = 0;
        let mut total = 0;
        for case in cases().into_iter().filter(|case| case.bit_depth == 10 && !case.lossless) {
            let (tw, th) = case.coded();
            for trial in 0..24 {
                let mut coefs = vec![0i32; tw * th];
                let mut left = 16000 + [0, 1, -1, -4000][trial % 4];
                let signs = trial / 4 % 3;
                let count = [1, 2, 7, 64][rng.below(4)];
                for i in 0..count {
                    let at = rng.below(tw * th);
                    let part = if i + 1 == count { left } else { left / 2 };
                    left -= part;
                    // Samma tecken hela tiden, vartannat, eller slumpat.
                    let sign = if coefs[at] != 0 { coefs[at].signum() } else { [1, 1 - 2 * (i & 1), 1 - 2 * rng.below(2) as i32][signs] };
                    coefs[at] += sign * part;
                }
                total += 1;
                exact += usize::from(check(&case, &coefs, tw * th, rng.next()));
            }
        }
        println!("{exact} av {total} block jämförda");
        assert!(exact * 10 > total * 9);
    }

    /// Koefficienter bara i ett hörn av blocket, stort som litet: de snabba
    /// vägarna hoppar över det de vet är noll, och ska ändå ge samma bild.
    #[test]
    fn hornet_med_koefficienter_far_vara_hur_stort_som_helst() {
        let mut rng = Rng(14);
        for case in cases() {
            let (tw, th) = case.coded();
            let lim = 1i64 << (case.bit_depth + 7);
            for trial in 0..120 {
                let (w, h) = (1 + rng.below(tw), 1 + rng.below(th));
                let amp = [40, lim / 300, lim / 40, lim / 6, lim - 1][trial % 5];
                let mut coefs = vec![0i32; tw * th];
                for row in coefs.chunks_mut(tw).take(h) {
                    row[..w].iter_mut().for_each(|c| *c = rng.signed(amp) as i32);
                }
                check(&case, &coefs, tw * th, rng.next());
            }
        }
    }

    /// Värden som inga giltiga strömmar har ska inte ge panik, och där inget
    /// spiller ska bilden ändå bli textens.
    #[test]
    fn ytterligheter_ger_ingen_panik() {
        let mut rng = Rng(4);
        let (mut exact, mut total) = (0, 0);
        for case in cases() {
            let (tw, th) = case.coded();
            for style in 5..10 {
                let coefs = pattern(&case, style, &mut rng);
                total += 1;
                exact += usize::from(check(&case, &coefs, tw * th, rng.next()));
            }
        }
        println!("{exact} av {total} block jämförda");
    }

    /// Alla storlekar och typer mot flyttal: fångar rader och kolumner som
    /// bytt plats, vändning åt fel håll och fel skift.
    #[test]
    fn blocken_mot_flyttal() {
        use std::f64::consts::FRAC_1_SQRT_2;
        let mut rng = Rng(5);
        let mut worst = 0f64;
        for case in cases().into_iter().filter(|c| c.bit_depth == 12 && !c.lossless) {
            let size = usize::from(case.tx_size);
            let (w, h) = case.dims();
            let (tw, th) = case.coded();
            let (row, col) = NAMES[usize::from(case.tx_type)];
            let rect = TX_WIDTH_LOG2[size].abs_diff(TX_HEIGHT_LOG2[size]) == 1;
            let scale = if rect { FRAC_1_SQRT_2 } else { 1.0 } / f64::from(1 << (TRANSFORM_ROW_SHIFT[size] + 4));
            let peak = |f: F, n: usize| (0..n).map(|k| basis(f, n, k, k).abs()).fold(1.0, f64::max);
            // Sex koefficienter som var för sig ger högst 300: då klipps
            // ingenting, varken på vägen eller mot bitdjupet.
            let amp = (300.0 / (scale * peak(row, w) * peak(col, h))) as i64;
            for _ in 0..4 {
                let mut coefs = vec![0i32; tw * th];
                for _ in 0..6 {
                    coefs[rng.below(th) * tw + rng.below(tw)] = rng.signed(amp) as i32;
                }
                let mut want = vec![0f64; w * h];
                for (k, &c) in coefs.iter().enumerate().filter(|(_, c)| **c != 0) {
                    for i in 0..h {
                        for j in 0..w {
                            let part = basis(col, h, i, k / tw) * basis(row, w, j, k % tw);
                            want[i * w + j] += scale * f64::from(c) * part;
                        }
                    }
                }
                let mut data = vec![2048u16; w * h];
                let mut plane = PlaneMut::from_slice(&mut data, w, w, h);
                inverse_transform_add(&mut plane, 0, 0, case.tx_size, case.tx_type, false, 12, &mut coefs, tw * th);
                for (k, (&got, &want)) in data.iter().zip(&want).enumerate() {
                    let error = (f64::from(got) - 2048.0 - want).abs();
                    assert!(error < 4.0, "{case:?} punkt {k}: {got} mot {want:.2}");
                    worst = worst.max(error);
                }
            }
        }
        println!("största avvikelse {worst:.2}");
    }

    /// Den korta vägen för bara DC ger samma bild som den långa, och som texten.
    #[test]
    fn bara_dc_ger_samma_bild() {
        let mut rng = Rng(6);
        for bit_depth in [8, 10, 12] {
            for tx_size in 0..TX_SIZES_ALL as u8 {
                let case = Case { tx_size, tx_type: DCT_DCT, lossless: false, bit_depth };
                let (tw, th) = case.coded();
                let lim = 1i64 << (bit_depth + 7);
                let mut dcs = vec![0, 1, -1, 2, -2, 3, -3, 4, -4, lim - 1, -lim, lim, -lim - 1, lim / 2, -lim / 2];
                dcs.extend([i64::from(i32::MAX), i64::from(i32::MIN)]);
                dcs.extend((0..200).map(|_| rng.signed(lim)));
                dcs.extend((0..200).map(|_| rng.signed(1 << (bit_depth + 3))));
                for (k, dc) in dcs.into_iter().enumerate() {
                    let mut coefs = vec![0i32; tw * th];
                    coefs[0] = dc as i32;
                    let seed = rng.next();
                    let short = fast_any(&case, &coefs, 1, seed);
                    let long = fast_any(&case, &coefs, 2, seed);
                    assert!(short == long, "{case:?} dc {dc}");
                    if k % 4 == 0 {
                        let (want, exact) = text(&case, &coefs, seed);
                        assert!(exact && short == want, "{case:?} dc {dc}");
                    }
                }
            }
        }
    }

    /// get_scan i 5.11.41 som platser i `coefs`, eller None där typen inte
    /// har någon ordning för storleken.
    fn get_scan(tx_size: u8, tx_type: u8) -> Option<Vec<usize>> {
        fn v<T: Copy + Into<usize>>(scan: &[T]) -> Option<Vec<usize>> {
            Some(scan.iter().map(|&pos| pos.into()).collect())
        }
        let default = |tx_size| match tx_size {
            TX_4X4 => v(&DEFAULT_SCAN_4X4),
            TX_4X8 => v(&DEFAULT_SCAN_4X8),
            TX_8X4 => v(&DEFAULT_SCAN_8X4),
            TX_8X8 => v(&DEFAULT_SCAN_8X8),
            TX_8X16 => v(&DEFAULT_SCAN_8X16),
            TX_16X8 => v(&DEFAULT_SCAN_16X8),
            TX_16X16 => v(&DEFAULT_SCAN_16X16),
            TX_16X32 => v(&DEFAULT_SCAN_16X32),
            TX_32X16 => v(&DEFAULT_SCAN_32X16),
            TX_4X16 => v(&DEFAULT_SCAN_4X16),
            TX_16X4 => v(&DEFAULT_SCAN_16X4),
            TX_8X32 => v(&DEFAULT_SCAN_8X32),
            TX_32X8 => v(&DEFAULT_SCAN_32X8),
            _ => v(&DEFAULT_SCAN_32X32),
        };
        if tx_size == TX_16X64 {
            return v(&DEFAULT_SCAN_16X32);
        }
        if tx_size == TX_64X16 {
            return v(&DEFAULT_SCAN_32X16);
        }
        if TX_SIZE_SQR_UP[usize::from(tx_size)] == TX_64X64 {
            return v(&DEFAULT_SCAN_32X32);
        }
        if tx_type == IDTX {
            return default(tx_size);
        }
        if [V_DCT, V_ADST, V_FLIPADST].contains(&tx_type) {
            return match tx_size {
                TX_4X4 => v(&MROW_SCAN_4X4),
                TX_4X8 => v(&MROW_SCAN_4X8),
                TX_8X4 => v(&MROW_SCAN_8X4),
                TX_8X8 => v(&MROW_SCAN_8X8),
                TX_8X16 => v(&MROW_SCAN_8X16),
                TX_16X8 => v(&MROW_SCAN_16X8),
                TX_16X16 => v(&MROW_SCAN_16X16),
                TX_4X16 => v(&MROW_SCAN_4X16),
                TX_16X4 => v(&MROW_SCAN_16X4),
                _ => None,
            };
        }
        if [H_DCT, H_ADST, H_FLIPADST].contains(&tx_type) {
            return match tx_size {
                TX_4X4 => v(&MCOL_SCAN_4X4),
                TX_4X8 => v(&MCOL_SCAN_4X8),
                TX_8X4 => v(&MCOL_SCAN_8X4),
                TX_8X8 => v(&MCOL_SCAN_8X8),
                TX_8X16 => v(&MCOL_SCAN_8X16),
                TX_16X8 => v(&MCOL_SCAN_16X8),
                TX_16X16 => v(&MCOL_SCAN_16X16),
                TX_4X16 => v(&MCOL_SCAN_4X16),
                TX_16X4 => v(&MCOL_SCAN_16X4),
                _ => None,
            };
        }
        default(tx_size)
    }

    /// Koden hoppar över raderna från och med eob och den första platsen är
    /// DC: det håller för alla avsökningsordningar. Och med koefficienter på
    /// just de eob första platserna blir bilden textens.
    #[test]
    fn eob_sager_vilka_rader_som_ar_noll() {
        let mut rng = Rng(7);
        let mut count = 0;
        for case in cases().into_iter().filter(|c| !c.lossless) {
            let Some(scan) = get_scan(case.tx_size, case.tx_type) else { continue };
            let (tw, th) = case.coded();
            assert_eq!(scan.len(), tw * th);
            assert_eq!(scan[0], 0);
            for (c, &pos) in scan.iter().enumerate() {
                assert!(pos / tw <= c, "{case:?}: plats {c} ligger på rad {}", pos / tw);
            }
            let mut eobs = vec![1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15, 16, 17, 31, 32, 33, 64, 65, 200, 513, tw * th];
            eobs.extend((0..6).map(|_| 1 + rng.below(tw * th)));
            for eob in eobs.into_iter().filter(|&eob| eob <= tw * th) {
                let mut coefs = vec![0i32; tw * th];
                for &pos in &scan[..eob] {
                    coefs[pos] = [-1, 1][rng.below(2)] * (1 + rng.below(200)) as i32;
                }
                assert!(check(&case, &coefs, eob, rng.next()));
                // Bara den sista: raderna före är noll men ska ändå räknas med.
                let mut coefs = vec![0i32; tw * th];
                coefs[scan[eob - 1]] = 1000;
                assert!(check(&case, &coefs, eob, rng.next()));
                count += 2;
            }
        }
        println!("{count} block");
    }

    /// Framåttransformen som hör till 7.13.2.10: samma steg baklänges.
    fn forward_wht([mut a, mut b, mut c, mut d]: [i64; 4]) -> [i64; 4] {
        d -= c;
        a += b;
        let e = (a - d) >> 1;
        c = e - c;
        b = e - b;
        a -= c;
        d += b;
        [a, c, d, b]
    }

    /// Förlustfritt ska vara just det: skillnaden mellan en bild och en annan,
    /// framåttransformerad, ger den första bilden tillbaka på punkten.
    #[test]
    fn wht_ger_tillbaka_bilden() {
        let mut rng = Rng(8);
        for bit_depth in [8u8, 10, 12] {
            let max = (1usize << bit_depth) - 1;
            for trial in 0..500 {
                let amp = if trial % 2 == 0 { max + 1 } else { 40 };
                let orig: Vec<i64> = (0..16).map(|_| rng.below(max + 1) as i64).collect();
                let pred: Vec<i64> =
                    orig.iter().map(|&o| (o + rng.signed(amp as i64 - 1)).clamp(0, max as i64)).collect();
                let mut m = [[0i64; 4]; 4];
                for j in 0..4 {
                    let col = forward_wht([0, 1, 2, 3].map(|i| orig[i * 4 + j] - pred[i * 4 + j]));
                    for i in 0..4 {
                        m[i][j] = col[i];
                    }
                }
                let mut coefs: Vec<i32> = m.iter().flat_map(|&row| forward_wht(row)).map(|c| (c << 2) as i32).collect();
                assert!(coefs.iter().all(|&c| fits(i64::from(c), u32::from(bit_depth) + 8)));
                let mut data: Vec<u16> = pred.iter().map(|&p| p as u16).collect();
                let mut plane = PlaneMut::from_slice(&mut data, 4, 4, 4);
                inverse_transform_add(&mut plane, 0, 0, TX_4X4, DCT_DCT, true, bit_depth, &mut coefs, 16);
                assert!(data.iter().map(|&p| i64::from(p)).eq(orig.iter().copied()), "{pred:?} till {orig:?}");
            }
        }
    }

    /// Identiteten rör bara sin egen punkt: varje punkt för sig, rakt efter
    /// 7.13.2.11 till 7.13.2.14 och 7.13.3.
    #[test]
    fn identiteten_punkt_for_punkt() {
        let mut rng = Rng(9);
        let identity = |n: usize, x: i64| match n {
            4 => round2_text(x * 5793, 12),
            8 => x * 2,
            16 => round2_text(x * 11586, 12),
            _ => x * 4,
        };
        for case in cases().into_iter().filter(|c| c.tx_type == IDTX && !c.lossless) {
            let size = usize::from(case.tx_size);
            let bit_depth = u32::from(case.bit_depth);
            let (w, h) = case.dims();
            for style in [0, 2, 3, 4, 9] {
                let mut coefs = pattern(&case, style, &mut rng);
                let mut data: Vec<u16> = (0..w * h).map(|_| rng.below(1 << bit_depth) as u16).collect();
                let want: Vec<i64> = (0..w * h)
                    .map(|k| {
                        let mut v = i64::from(coefs[k]);
                        if TX_WIDTH_LOG2[size].abs_diff(TX_HEIGHT_LOG2[size]) == 1 {
                            v = round2_text(v * 2896, 12);
                        }
                        v = round2_text(identity(w, v), u32::from(TRANSFORM_ROW_SHIFT[size]));
                        let limit = 1 << (bit_depth + 6).max(16) - 1;
                        v = round2_text(identity(h, clip3(-limit, limit - 1, v)), 4);
                        clip3(0, (1 << bit_depth) - 1, i64::from(data[k]) + v)
                    })
                    .collect();
                let mut plane = PlaneMut::from_slice(&mut data, w, w, h);
                inverse_transform_add(&mut plane, 0, 0, case.tx_size, IDTX, false, case.bit_depth, &mut coefs, w * h);
                assert!(data.iter().map(|&p| i64::from(p)).eq(want.iter().copied()), "{case:?}");
            }
        }
    }

    /// Fel tal från anroparen: ingen panik, bilden orörd och bufferten nollad.
    #[test]
    fn fel_tal_ror_inte_bilden() {
        let run = |width: usize, height: usize, x, y, tx_size, tx_type, lossless, bit_depth, len: usize, wide: bool| {
            let mut coefs = vec![77i32; len];
            let unchanged = if wide {
                let mut data = vec![100u16; width * height];
                let mut plane = PlaneMut::from_slice(&mut data, width, width, height);
                inverse_transform_add(&mut plane, x, y, tx_size, tx_type, lossless, bit_depth, &mut coefs, len);
                data.iter().all(|&p| p == 100)
            } else {
                let mut data = vec![100u8; width * height];
                let mut plane = PlaneMut::from_slice(&mut data, width, width, height);
                inverse_transform_add(&mut plane, x, y, tx_size, tx_type, lossless, bit_depth, &mut coefs, len);
                data.iter().all(|&p| p == 100)
            };
            assert!(unchanged && coefs.iter().all(|&c| c == 0), "{tx_size} {tx_type} {lossless} {bit_depth} {len}");
        };
        // Storlekar, typer och bitdjup som inte finns.
        for tx_size in [19, 20, 100, 255] {
            run(64, 64, 0, 0, tx_size, DCT_DCT, false, 8, 4096, true);
        }
        for tx_type in [16, 17, 255] {
            run(64, 64, 0, 0, TX_8X8, tx_type, false, 8, 64, true);
        }
        for bit_depth in [0, 1, 7, 9, 11, 13, 16, 255] {
            run(64, 64, 0, 0, TX_8X8, DCT_DCT, false, bit_depth, 64, true);
        }
        // Tio bitar i ett plan med åtta.
        run(64, 64, 0, 0, TX_8X8, DCT_DCT, false, 10, 64, false);
        // Transformer som inte finns i den längden.
        for tx_size in 0..TX_SIZES_ALL as u8 {
            for tx_type in 0..TX_TYPES as u8 {
                if !exists(tx_size, tx_type) {
                    run(64, 64, 0, 0, tx_size, tx_type, false, 10, 1024, true);
                }
            }
            if tx_size != TX_4X4 {
                run(64, 64, 0, 0, tx_size, DCT_DCT, true, 10, 1024, true);
            }
        }
        // För få koefficienter.
        run(64, 64, 0, 0, TX_8X8, DCT_DCT, false, 8, 63, false);
        run(64, 64, 0, 0, TX_64X64, DCT_DCT, false, 8, 1023, false);
        run(64, 64, 0, 0, TX_4X4, DCT_DCT, true, 8, 0, false);
        // Block som inte ryms.
        for (x, y) in [(57, 0), (0, 57), (64, 64), (usize::MAX, 0), (0, usize::MAX), (usize::MAX - 3, usize::MAX - 3)] {
            run(64, 64, x, y, TX_8X8, DCT_DCT, false, 8, 64, false);
        }
        run(32, 64, 0, 0, TX_64X64, DCT_DCT, false, 8, 1024, false);
        run(64, 32, 0, 0, TX_64X64, DCT_DCT, false, 8, 1024, false);
        run(3, 3, 0, 0, TX_4X4, DCT_DCT, false, 8, 16, false);
    }

    /// Blocket får ligga var som helst i planet, också precis i hörnen, och
    /// inget annat än blocket ändras. Utan koefficienter (eob 0) händer inget.
    #[test]
    fn blocket_hamnar_ratt_i_planet() {
        let mut rng = Rng(10);
        for (tx_size, tx_type) in [(TX_4X4, ADST_ADST), (TX_16X8, FLIPADST_DCT), (TX_8X32, IDTX), (TX_64X64, DCT_DCT)] {
            let case = Case { tx_size, tx_type, lossless: false, bit_depth: 8 };
            let (w, h) = case.dims();
            let (tw, th) = case.coded();
            let (width, height, stride) = (w + 24, h + 16, w + 29);
            for (x, y) in [(0, 0), (24, 16), (24, 0), (0, 16), (4, 8), (12, 4)] {
                let coefs = pattern(&case, 0, &mut rng);
                let before: Vec<u8> = (0..stride * height).map(|_| rng.below(256) as u8).collect();
                let mut frame: Vec<Vec<i64>> =
                    before.chunks(stride).map(|row| row.iter().map(|&p| i64::from(p)).collect()).collect();
                assert!(text_block(&case, &coefs, &mut frame, x, y));

                let mut data = before.clone();
                let mut plane = PlaneMut::from_slice(&mut data, stride, width, height);
                let mut zero = vec![0i32; tw * th];
                inverse_transform_add(&mut plane, x, y, tx_size, tx_type, false, 8, &mut zero, 0);
                assert!(data == before);

                let mut plane = PlaneMut::from_slice(&mut data, stride, width, height);
                let mut coefs = coefs;
                inverse_transform_add(&mut plane, x, y, tx_size, tx_type, false, 8, &mut coefs, tw * th);
                assert!(data.iter().map(|&p| i64::from(p)).eq(frame.concat().into_iter()), "{case:?} i ({x}, {y})");
                assert!(data != before);
            }
        }
    }

    /// Slumpade anrop, giltiga och ogiltiga om vartannat och utan hänsyn till
    /// eob: ingen panik, inget utanför blocket ändras och bilden håller sig
    /// inom bitdjupet.
    #[test]
    fn slumpade_anrop_ger_ingen_panik() {
        #[allow(clippy::too_many_arguments)]
        fn run<P: Pixel>(
            before: &[u16],
            (stride, width, height): (usize, usize, usize),
            (x, y): (usize, usize),
            (tx_size, tx_type, lossless, bit_depth): (u8, u8, bool, u8),
            coefs: &mut [i32],
            eob: usize,
        ) -> Vec<u16> {
            let mut data: Vec<P> = before.iter().map(|&p| P::from_i32(i32::from(p))).collect();
            let mut plane = PlaneMut::from_slice(&mut data, stride, width, height);
            inverse_transform_add(&mut plane, x, y, tx_size, tx_type, lossless, bit_depth, coefs, eob);
            data.iter().map(|p| p.to_i32() as u16).collect()
        }

        let mut rng = Rng(12);
        let mut changed = 0;
        for round in 0..20000 {
            let tx_size = rng.below(22) as u8;
            let tx_type = rng.below(18) as u8;
            let lossless = rng.below(8) == 0;
            let bit_depth = [8, 8, 10, 12, 9, 0, 16][rng.below(7)];
            let known = usize::from(tx_size) < TX_SIZES_ALL;
            let (w, h) = if known { Case { tx_size, tx_type, lossless, bit_depth }.dims() } else { (8, 8) };
            // Varannan gång ryms blocket säkert, annars som det faller sig.
            let fits = rng.below(2) == 0;
            let (width, height) =
                if fits { (w + rng.below(9), h + rng.below(9)) } else { (1 + rng.below(w + 8), 1 + rng.below(h + 8)) };
            let stride = width + rng.below(3);
            let (x, y) = if fits {
                (rng.below(width - w + 1), rng.below(height - h + 1))
            } else {
                (rng.below(width + 2), rng.below(height + 2))
            };
            let max = if matches!(bit_depth, 8 | 10 | 12) { (1usize << bit_depth) - 1 } else { 255 };
            let before: Vec<u16> = (0..stride * height).map(|_| rng.below(max + 1) as u16).collect();
            let len = if rng.below(6) == 0 { rng.below(1100) } else { w.min(32) * h.min(32) };
            let style = rng.below(4);
            let mut coefs: Vec<i32> = (0..len)
                .map(|_| match style {
                    0 => rng.signed(300) as i32,
                    1 => rng.next() as i32,
                    2 => [i32::MIN, i32::MAX, 0][rng.below(3)],
                    _ if rng.below(20) == 0 => rng.signed(1 << 19) as i32,
                    _ => 0,
                })
                .collect();
            let eob = rng.below(len + 3);
            let args = (tx_size, tx_type, lossless, bit_depth);
            let after = if max > 255 || rng.below(2) == 0 {
                run::<u16>(&before, (stride, width, height), (x, y), args, &mut coefs, eob)
            } else {
                run::<u8>(&before, (stride, width, height), (x, y), args, &mut coefs, eob)
            };
            for (k, (&a, &b)) in after.iter().zip(&before).enumerate() {
                let (px, py) = (k % stride, k / stride);
                let inside = (x..x + w).contains(&px) && (y..y + h).contains(&py);
                assert!(usize::from(a) <= max && (inside || a == b), "varv {round}: punkt ({px}, {py})");
            }
            changed += usize::from(after != before);
        }
        // Så många av anropen var giltiga och gjorde något.
        println!("{changed} av 20000 anrop ändrade bilden");
        assert!(changed > 2000);
    }
}
