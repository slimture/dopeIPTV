//! The inverse transforms (7.13) and the last step in 7.12.3: the residual is computed
//! from the dequantized coefficients and added to the picture.
//!
//! The standard computes one row or column at a time in the array T. Here every
//! position in T stands for `L` rows or columns at once (`V`), so that one
//! pass through the kernel is enough for several and the compiler can put them in
//! vector registers. The angles of the butterflies are computed when the program is built.
//!
//! The kernels are written once, for everything that is a `Num`. The plain version
//! computes with `V`, ordinary 32-bit numbers. The fast ones have their own registers and
//! their own passes in `itx_simd.rs`. The numbers are the same, also for broken streams.
use std::ops::{Add, Mul, Neg, Sub};

use super::consts::*;
use super::cpu::{self, Level};
use super::plane::{Pixel, PlaneMut, same_mut};
use super::tables::{COS128_LOOKUP, TRANSFORM_ROW_SHIFT, TX_HEIGHT_LOG2, TX_WIDTH_LOG2};

#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
#[path = "itx_simd.rs"]
mod simd;
/// `simd` for x86-64 without AVX2, see build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/itx_simd_sse.rs"));
}

/// A position in the standard's T, for several rows or columns at once, with
/// the steps the kernels are built from.
trait Num: Copy {
    const ZERO: Self;

    /// B( a, b, angle, 0, r ) in 7.13.2.1 with cos128 and sin128 of the angle
    /// computed: ( a * cos - b * sin, a * sin + b * cos ), rounded.
    fn rot(a: Self, b: Self, cos: i32, sin: i32) -> (Self, Self);

    /// `rot` where b is zero.
    #[inline(always)]
    fn rot0(a: Self, cos: i32, sin: i32) -> (Self, Self) {
        Self::rot(a, Self::ZERO, cos, sin)
    }

    /// H( a, b, 0, r ) in 7.13.2.1: ( a + b, a - b ), clipped to `r`.
    fn had(a: Self, b: Self, r: Clip) -> (Self, Self);

    fn negate(self) -> Self;

    /// 7.13.2.6
    fn adst4(t: [Self; 4]) -> [Self; 4];

    /// 7.13.2.15 for one position, with 7.13.2.11 to 7.13.2.14.
    fn identity<const N: usize>(self) -> Self;
}

/// A position in the standard's T, for `L` rows or columns at once. All
/// blocks are a multiple of four in both directions, so `L` is 4 or 8.
///
/// Everything is computed modulo 2^32. In a valid stream every number that is stored fits
/// (the requirements in 7.13.2.1 and 7.13.2.6), and then the answer is the standard's even if
/// a partial sum has wrapped around on the way. A broken stream gets other numbers but
/// no panic.
///
/// With `NARROW`, what the butterflies and ADST4 store is clipped to 16 bits,
/// signed. Pictures with 8 bits are computed this way, and the columns in those with 10, where
/// the standard requires those numbers to fit: then the fast paths may compute with 16 bits and
/// still give the same answer for everything, also for broken streams. The identity has no such
/// requirement.
#[derive(Clone, Copy)]
struct V<const L: usize, const NARROW: bool = false>([i32; L]);

impl<const L: usize, const NARROW: bool> V<L, NARROW> {
    // The loops are written by hand: with `array::map` the kernels were sometimes
    // not vectorized.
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

    /// The first `L` numbers in `from`.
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

    /// Round2( x, n ) in 4.7, also for n = 0.
    #[inline(always)]
    fn round2(self, n: u32) -> Self {
        self.map(|a| a.wrapping_add((1 << n) >> 1) >> n)
    }

    /// Round2( x, n ) for n > 0 without x + 2^(n-1) having to fit.
    #[inline(always)]
    fn round2_wide(self, n: u32) -> Self {
        self.map(|a| (a >> n) + ((a >> (n - 1)) & 1))
    }

    #[inline(always)]
    fn clip(self, c: Clip) -> Self {
        self.map(|a| a.max(c.lo).min(c.hi))
    }

    /// What a computed number becomes when it is stored in T.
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
        // -( -32768 ) may become 32768 also with `NARROW`: it is the last step,
        // and after the rounding and the clipping the result is the same as with 32767.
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
        // x may fill all 32 bits (r + 12 with a 12-bit picture), so
        // the rounding cannot add anything first.
        x.map(|x| x.round2_wide(12).kept())
    }

    /// Round2( T[ i ] * 5793, 12 ) and Round2( T[ i ] * 11586, 12 ) have no
    /// limit in the standard and do not fit in 32 bits with a 12-bit picture. Therefore
    /// the whole part is taken out first: 5793 = 4096 + 1697 and 11586 = 2 * 4096 + 3394.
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

/// The largest and smallest signed number in a number of bits (4.1).
#[derive(Clone, Copy)]
struct Clip {
    lo: i32,
    hi: i32,
}

impl Clip {
    /// `bits` must be 1 to 31.
    const fn signed(bits: u32) -> Clip {
        Clip { lo: -(1 << (bits - 1)), hi: (1 << (bits - 1)) - 1 }
    }
}

/// brev( numBits, x ) in 7.13.2.1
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

/// cos128( angle ) in 7.13.2.1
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

/// sin128( angle ) in 7.13.2.1
const fn sin128(angle: i32) -> i32 {
    cos128(angle - 64)
}

/// B( a, b, angle, 0, r ) in 7.13.2.1 with cos128( angle ) and sin128( angle )
/// already computed, and the swap in B( a, b, angle, 1, r ) if `flip`.
///
/// Always inlined, except in debug builds: without optimization
/// the hundreds of copies otherwise give a kernel half a megabyte on the stack.
#[cfg_attr(debug_assertions, inline)]
#[cfg_attr(not(debug_assertions), inline(always))]
fn rot<T: Num, const N: usize>(t: &mut [T; N], a: usize, b: usize, cos: i32, sin: i32, flip: bool) {
    let (x, y) = T::rot(t[a], t[b], cos, sin);
    (t[a], t[b]) = if flip { (y, x) } else { (x, y) };
}

/// The first butterfly for positions a and b, where b comes from the upper
/// half of the input numbers. `from` says where they are taken from, and from
/// number `known` on, everything is zero.
#[cfg_attr(debug_assertions, inline)]
#[cfg_attr(not(debug_assertions), inline(always))]
fn first<T: Num, const N: usize>(t: &mut [T; N], a: usize, b: usize, cos: i32, sin: i32, from: &[usize; N], known: usize) {
    if from[b] < known {
        (t[a], t[b]) = T::rot(t[a], t[b], cos, sin);
    } else if from[a] < known {
        (t[a], t[b]) = T::rot0(t[a], cos, sin);
    }
}

/// H( a, b, 0, r ) in 7.13.2.1. Inlined like `rot`.
#[cfg_attr(debug_assertions, inline)]
#[cfg_attr(not(debug_assertions), inline(always))]
fn had<T: Num, const N: usize>(t: &mut [T; N], a: usize, b: usize, r: Clip) {
    (t[a], t[b]) = T::had(t[a], t[b], r);
}

/// The standard's "for i = 0..k", unrolled so that `$i` is a known number in every
/// iteration and the angles can be computed when the program is built.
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

/// B( a, b, angle, flip, r ) in 7.13.2.1. The requirement of r bits is on the stream.
macro_rules! b {
    ($t:ident, $a:expr, $b:expr, $angle:expr, $flip:expr) => {
        rot($t, ($a) as usize, ($b) as usize, const { cos128($angle) }, const { sin128($angle) }, ($flip) != 0)
    };
}

/// `first` with the angle known when the program is built.
macro_rules! f {
    ($t:ident, $a:expr, $b:expr, $angle:expr, $from:ident, $known:ident) => {
        first($t, ($a) as usize, ($b) as usize, const { cos128($angle) }, const { sin128($angle) }, &$from, $known)
    };
}

/// H( a, b, flip, r ) in 7.13.2.1
macro_rules! h {
    ($t:ident, $a:expr, $b:expr, $flip:expr, $r:ident) => {
        if ($flip) != 0 { had($t, ($b) as usize, ($a) as usize, $r) } else { had($t, ($a) as usize, ($b) as usize, $r) }
    };
}

/// 7.13.2.2 as a table: position i gets the number from position brev( n, i ).
const fn dct_permutation<const N: usize>() -> [usize; N] {
    let mut from = [0; N];
    let mut i = 0;
    while i < N {
        from[i] = brev(N.trailing_zeros() as i32, i as i32) as usize;
        i += 1;
    }
    from
}

/// 7.13.2.3: the inverse DCT of length N, 4 to 64, in place in `t`.
/// With `HALVED` h the input numbers are zero from position N >> h on. The answer is
/// the same as with 0, but what becomes zero anyway is not computed.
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

/// 7.13.2.5, for N equal to 8 or 16.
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

/// Which transform a direction gets in 7.13.3.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Dct,
    Adst,
    Identity,
    Wht,
}

impl Kind {
    /// Whether the transform exists for the length 2^n.
    const fn has(self, n: u32) -> bool {
        match self {
            Kind::Dct => 2 <= n && n <= 6,
            Kind::Adst => 2 <= n && n <= 4,
            Kind::Identity => 2 <= n && n <= 5,
            Kind::Wht => n == 2,
        }
    }
}

/// What 7.13.3 and 7.12.3 decide about the block before anything is computed.
#[derive(Clone, Copy)]
struct Tx {
    log2w: u32,
    log2h: u32,
    row: Kind,
    col: Kind,
    flip_ud: bool,
    flip_lr: bool,
    /// Abs( log2W - log2H ) is 1: the rows are first scaled by 2896 / 4096.
    rect: bool,
    row_shift: u32,
    col_shift: u32,
    /// rowClampRange, and the same limits that Dequant has been given in 7.12.3.
    row_clamp: Clip,
    col_clamp: Clip,
}

/// `Tx::new` for all sizes and types, with 8, 10 and 12 bits.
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
    /// The same answer as `new`, precomputed.
    #[inline(always)]
    fn of(tx_size: u8, tx_type: u8, lossless: bool, bit_depth: u8) -> Option<Tx> {
        if lossless || bit_depth & 1 != 0 {
            return Tx::new(tx_size, tx_type, lossless, bit_depth);
        }
        let depth = ALL_TX.get(usize::from(bit_depth).checked_sub(8)? / 2)?;
        *depth.get(usize::from(tx_size))?.get(usize::from(tx_type))?
    }

    /// None if the numbers do not belong together: see `inverse_transform_add`.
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
            // The name gives the transform of the columns first, then that of the rows.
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

/// The row transforms in 7.13.3 for the first `rows` rows, `L` at a time, with
/// the clipping before the columns. What is read is zeroed in `coefs`, and rows
/// after that are not read: in the last round they count as zeros.
/// flipLR is done here: the columns are computed separately, so their order in `res`
/// does not matter afterwards. `kernel` is the transform of the rows.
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
            // Dequant is already clipped like this in 7.12.3. Done again so that
            // nothing below can overflow, whatever comes in.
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

/// The column transforms in 7.13.3, in place in `res` where only the first `rows`
/// rows are nonzero. flipUD is done here. `kernel` is the transform of the
/// columns, and the width of the block is a multiple of `L`.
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

/// Round2( x, n ) in 4.7
#[inline(always)]
fn round2(x: i32, n: u32) -> i32 {
    (x + ((1 << n) >> 1)) >> n
}

/// What is added to every pixel when DC is the only coefficient and both
/// directions have DCT. In 7.13.2.3 step 12 then gives Round2( T[ 0 ] * 2896, 12 )
/// at positions 0 and 1, and the H steps spread that number, clipped, to all positions.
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

/// The last step in 7.12.3 when all pixels get the same addition. `max` must
/// fit in the pixel. In a byte or two the addition is done with
/// saturation, which gives the same number as the clipping: upward `max` takes over and downward
/// the number stops at 0. That way many pixels fit in every register.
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

/// The last step in 7.12.3: the residual is added to the picture and clipped to the bit depth.
#[inline(always)]
fn add<P: Pixel>(dst: &mut PlaneMut<P>, x: usize, y: usize, w: usize, res: &[i32], max: i32) {
    for (i, res) in res.chunks_exact(w).enumerate() {
        for (p, &r) in dst.row_mut(x, y + i, w).iter_mut().zip(res) {
            *p = P::from_i32((p.to_i32() + r).max(0).min(max));
        }
    }
}

/// `$f::<$first, N, $more>( ... )` for the length N that `$log2` gives.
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

/// The plain version, four rows or columns at a time.
mod plain {
    use super::*;

    // The kernels in functions of their own: one copy per length, for both rows and
    // columns.
    #[inline(never)]
    fn dct<const N: usize, const L: usize, const NARROW: bool>(t: &mut [V<L, NARROW>; N], r: Clip) {
        inverse_dct::<_, N, 0>(t, r)
    }

    #[inline(never)]
    fn adst16<const L: usize, const NARROW: bool>(t: &mut [V<L, NARROW>; 16], r: Clip) {
        inverse_adst16(t, r)
    }

    /// The choice in 7.13.3. ADST exists only for the lengths 4, 8 and 16 (7.13.2.9).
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

    /// The transforms and the addition for a block of at most AREA pixels. A function of its
    /// own so that small blocks do not pay for the buffer of the large ones.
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
        // 7.13.3: Residual, row by row, already flipped according to flipUD and flipLR.
        let Some(res) = buffer.get_mut(..w << tx.log2h) else { return };
        by_length!(tx.log2w, row_pass [] [4, ROWS] (tx, coefs, rows, res, |t| transform(tx.row, t, tx.row_clamp, 2)));
        by_length!(tx.log2h, col_pass [] [4, COLUMNS] (tx, rows, res, |t| transform(tx.col, t, tx.col_clamp, 0)));
        add(dst, x, y, w, res, max);
    }

    /// A block where the first `rows` rows, a multiple of four, have
    /// coefficients.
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

/// 7.13.3 and the last step in 7.12.3: the inverse transform of a block of
/// dequantized coefficients, added to the picture with clipping.
///
/// `coefs[i * tw + j]` is the standard's Dequant[ i ][ j ], where `tw` and `th` are
/// the width and height of the block but at most 32. Numbers outside Dequant's range are clipped
/// to it, as in 7.12.3. `eob` is the number of coefficients in scan order:
/// only those positions may be nonzero, and with `eob` 0 nothing happens.
/// `coefs` is handed back zeroed.
///
/// Preconditions: `tx_type` exists for `tx_size` (ADST up to 16 and
/// identity up to 32 in that direction), `lossless` comes only with TX_4X4,
/// `bit_depth` is 8, 10 or 12 and fits in `P`, `coefs` has at least `tw * th`
/// numbers and the block fits in `dst`. Otherwise `coefs` is zeroed and the picture is left
/// untouched. The picture must already be within the bit depth.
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
    // SAFETY: `cpu::level` gives only paths that the processor supports.
    unsafe { transform_add_at(cpu::level(), dst, x, y, tx_size, tx_type, lossless, bit_depth, coefs, eob) }
}

/// `inverse_transform_add` with the path given.
///
/// # Safety
/// `level` must be a path that the processor supports.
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
            // SAFETY: the processor supports the path, the caller has promised that.
            return unsafe { simd::dc(dst, x, y, w, h, dc, max) };
        }
        #[cfg(target_arch = "x86_64")]
        if level == sse::LEVEL {
            // SAFETY: as above.
            return unsafe { sse::dc(dst, x, y, w, h, dc, max) };
        }
        return add_dc(dst, x, y, w, h, dc, max);
    }

    // In all scan orders position c is on row c or higher up, so
    // the rows from eob on are zero. Among the others, the last one that has
    // anything is searched for: a row of zeros gives a row of zeros (also through Round2 and
    // the clippings), so it does not have to be computed.
    let mut rows = th.min(eob);
    while rows > 0 && coefs[(rows - 1) * tw..rows * tw].iter().fold(0, |a, &c| a | c) == 0 {
        rows -= 1;
    }
    if rows == 0 {
        // Only zeros: the picture does not change, since it is already within the bit depth.
        return;
    }
    let rows = rows.next_multiple_of(4);
    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    if level == simd::LEVEL && !lossless && simd::fits::<P>(bit_depth) {
        // SAFETY: the processor supports the path, the caller has promised that.
        return unsafe { simd::block(dst, x, y, &tx, coefs, rows, max) };
    }
    #[cfg(target_arch = "x86_64")]
    if level == sse::LEVEL && !lossless && sse::fits::<P>(bit_depth) {
        // SAFETY: as above.
        return unsafe { sse::block(dst, x, y, &tx, coefs, rows, max) };
    }
    let _ = level;
    plain::block(dst, x, y, &tx, coefs, rows, max)
}

#[cfg(test)]
mod tests {
    use super::super::tables::*;
    use super::*;

    /// Shadows the module's function, so that the tests below go through this one:
    /// the block is computed on every path the processor supports, and all must give
    /// the same picture and leave `coefs` zeroed.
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
            // SAFETY: `levels` gives only paths that the processor supports.
            unsafe { transform_add_at(level, &mut plane, x, y, tx_size, tx_type, lossless, bit_depth, &mut other, eob) };
            let same = (0..height).all(|row| dst.row(0, row, width) == &data[row * width..][..width]);
            let what = format!("{tx_size} {tx_type} {lossless} {bit_depth} eob {eob}");
            assert!(same && other == *coefs, "{level:?} ger en annan bild: {what}");
        }
    }

    /// Random numbers that are the same every time (splitmix64).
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

        /// Uniformly between -amp and amp.
        fn signed(&mut self, amp: i64) -> i64 {
            (self.next() % (2 * amp as u64 + 1)) as i64 - amp
        }
    }

    // From here to `text_block`: the standard's text, word for word and with 64
    // bits, to compare the fast version with.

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

    /// "Representable by a signed integer with x bits" in 4.1.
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

    /// The standard's T and the functions in 7.13.2.
    struct Text {
        t: [i64; 64],
        /// False when the stream has broken a requirement in 7.13.2.
        valid: bool,
        /// False when a number did not fit where the fast version computes with 32
        /// bits. Then the answers differ, and they are allowed to.
        exact: bool,
        /// An 8-bit picture, and the columns in a 10-bit one: there the
        /// fast version clips to 16 bits.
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

        /// 7.13.2.2 and 7.13.2.3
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
            // 2^15 can be the answer also in a valid stream. It is clipped later.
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

        /// 7.13.2.11 to 7.13.2.15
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

    /// A block to test.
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

        /// The number of coefficients: the width and the height, but at most 32.
        fn coded(&self) -> (usize, usize) {
            let (w, h) = self.dims();
            (w.min(32), h.min(32))
        }
    }

    /// 7.13.3: Residual from Dequant, and whether the stream was valid and whether the
    /// fast version should give the same numbers.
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

    /// 7.12.3 from step 1f: `frame` after the block with its top left corner at
    /// (x, y), and whether the fast version should give the same picture. `coefs` is the numbers
    /// that step 1f clips into Dequant.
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

    /// The border around the block in the test plane: it must be left untouched.
    const EDGE: usize = 5;

    /// A plane with a random picture, sized for the block: (pixels, row length, width, height).
    fn plane_for(case: &Case, seed: u64) -> (Vec<i32>, usize, usize, usize) {
        let (w, h) = case.dims();
        let mut rng = Rng(seed);
        let (width, height) = (w + 2 * EDGE, h + 2 * EDGE);
        let stride = width + rng.below(4);
        let max = (1usize << case.bit_depth) - 1;
        // Sometimes near the edges of the bit depth, so that the clipping is tested.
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

    /// The plane after `inverse_transform_add`.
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

    /// The same plane after the standard's text, and whether the fast version should give the same.
    fn text(case: &Case, coefs: &[i32], seed: u64) -> (Vec<i64>, bool) {
        let (data, stride, _, height) = plane_for(case, seed);
        let mut frame: Vec<Vec<i64>> =
            (0..height).map(|y| data[y * stride..][..stride].iter().map(|&p| i64::from(p)).collect()).collect();
        let exact = text_block(case, coefs, &mut frame, EDGE, EDGE);
        (frame.concat(), exact)
    }

    /// `fast` with the kind of pixels that the bit depth has. Eight bits may
    /// be in both kinds.
    fn fast_any(case: &Case, coefs: &[i32], eob: usize, seed: u64) -> Vec<i64> {
        if case.bit_depth == 8 && seed % 4 != 0 {
            fast::<u8>(case, coefs, eob, seed)
        } else {
            fast::<u16>(case, coefs, eob, seed)
        }
    }

    /// Compares the fast version with the text. Returns true if the pictures should be
    /// equal (and then they were).
    fn check(case: &Case, coefs: &[i32], eob: usize, seed: u64) -> bool {
        let (want, exact) = text(case, coefs, seed);
        let got = fast_any(case, coefs, eob, seed);
        if exact {
            assert!(got == want, "fel bild: {case:?} eob {eob} frö {seed}");
        }
        exact
    }

    /// Whether 7.13.2 has the transforms that the type needs for the size.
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

    /// All blocks that exist: size, type and bit depth, and the lossless ones.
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

    /// A 1D transform as the table in section 3 describes it.
    #[derive(Clone, Copy, PartialEq, Debug)]
    enum F {
        Dct,
        Adst,
        FlipAdst,
        Id,
    }

    /// The table of transform types in section 3: (rows, columns).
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

    /// What output i gets from input k in the transform of length n, as it was
    /// intended before it was turned into integers.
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

    /// The text against floating point: DCT and ADST in all lengths do what their names say.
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
                // The rounding gives a few units; a butterfly in the wrong place gives hundreds.
                assert!(worst < 16.0, "{f:?} {len}: avvikelse {worst}");
            }
        }
    }

    /// The paths that can be tested on this processor.
    fn levels() -> Vec<Level> {
        cpu::all().collect()
    }

    /// The kernel for `L` rows at once against the text for each of them, on
    /// the plain version. Returns true if all should be equal (and then they were).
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

    /// All kernels of length N and with L side by side, with random numbers and with
    /// the extremes, for the three clippings that exist. The input numbers always
    /// fit in r bits: 7.12.3 and the clipping between rows and
    /// columns see to that.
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
                // Largest and smallest everywhere, alternating, and a single large one.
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

    /// Valid numbers right at the edge of 32 bits. Only the rows in a 12-bit
    /// picture reach that, and random numbers do not find it.
    #[test]
    fn giltigt_vid_kanten_av_32_bitar() {
        let cases: [(Kind, [i64; 4], [i64; 4]); 3] = [
            // x[ 0 ] becomes 2147482471: the rounding must not add 2048 first.
            (Kind::Adst, [196118, 196117, 196117, 196117], [524288, 33612, 160112, 77567]),
            // B gives exactly the largest number that fits in 20 bits.
            (Kind::Dct, [370767, 0, -370766, 0], [1, 524287, 524287, 1]),
            // x becomes -2147485360 and does not fit in 32 bits, but Round2( x, 12 )
            // is -524288 and valid: the partial sum may wrap around.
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

            // The same numbers as the first row in a block.
            let tx_type = if kind == Kind::Adst { DCT_ADST } else { DCT_DCT };
            let case = Case { tx_size: TX_4X4, tx_type, lossless: false, bit_depth: 12 };
            let mut coefs = vec![0i32; 16];
            for (c, &v) in coefs.iter_mut().zip(&input) {
                *c = v as i32;
            }
            assert!(check(&case, &coefs, 16, 11));
        }
    }

    /// Coefficients of different kinds for a block.
    fn pattern(case: &Case, style: usize, rng: &mut Rng) -> Vec<i32> {
        let (tw, th) = case.coded();
        let lim = 1i64 << (case.bit_depth + 7);
        let mut coefs = vec![0i32; tw * th];
        match style {
            // A few in the low corner, as in an ordinary stream.
            0 => {
                for _ in 0..1 + rng.below(6) {
                    coefs[rng.below(th.min(8)) * tw + rng.below(tw.min(8))] = rng.signed(lim / 64) as i32;
                }
            }
            // All, small.
            1 => coefs.iter_mut().for_each(|c| *c = rng.signed(64) as i32),
            // All, moderate.
            2 => coefs.iter_mut().for_each(|c| *c = rng.signed(lim / 256) as i32),
            // A single one anywhere, as large as it may be.
            3 => coefs[rng.below(tw * th)] = [-lim, lim - 1][rng.below(2)] as i32,
            // All, over the whole range of Dequant.
            4 => coefs.iter_mut().for_each(|c| *c = rng.signed(lim - 1) as i32),
            // Extremes, also ones that 7.12.3 would have clipped.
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

    /// A number that remembers how large anything became on the way through a kernel.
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

    /// What `SMALL` in itx_simd.rs is based on. The kernels are linear, so it
    /// is enough to see how large a one at each position separately becomes at most.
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

    /// 10 bits with coefficients around the limit where the fast paths switch
    /// between 16 and 32 bits: the sum exactly on it, just above and below.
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
                    // The same sign all the time, alternating, or random.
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

    /// Coefficients only in one corner of the block, large and small: the fast
    /// paths skip what they know is zero, and must still give the same picture.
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

    /// Values that no valid streams have must not cause a panic, and where nothing
    /// overflows the picture must still be that of the text.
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

    /// All sizes and types against floating point: catches rows and columns that have
    /// been swapped, flips in the wrong direction and wrong shifts.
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
            // Six coefficients that each give at most 300: then nothing is
            // clipped, neither on the way nor to the bit depth.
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

    /// The short path for DC only gives the same picture as the long one, and as the text.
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

    /// get_scan in 5.11.41 as positions in `coefs`, or None where the type does not
    /// have an order for the size.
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

    /// The code skips the rows from eob on, and the first position is
    /// DC: this holds for all scan orders. And with coefficients at
    /// exactly the first eob positions the picture is that of the text.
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
                // Only the last one: the rows before it are zero but must still be included.
                let mut coefs = vec![0i32; tw * th];
                coefs[scan[eob - 1]] = 1000;
                assert!(check(&case, &coefs, eob, rng.next()));
                count += 2;
            }
        }
        println!("{count} block");
    }

    /// The forward transform that belongs to 7.13.2.10: the same steps backwards.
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

    /// Lossless must be just that: the difference between one picture and another,
    /// forward transformed, gives the first picture back exactly.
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

    /// The identity touches only its own pixel: every pixel separately, straight from
    /// 7.13.2.11 to 7.13.2.14 and 7.13.3.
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

    /// Wrong numbers from the caller: no panic, the picture untouched and the buffer zeroed.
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
        // Sizes, types and bit depths that do not exist.
        for tx_size in [19, 20, 100, 255] {
            run(64, 64, 0, 0, tx_size, DCT_DCT, false, 8, 4096, true);
        }
        for tx_type in [16, 17, 255] {
            run(64, 64, 0, 0, TX_8X8, tx_type, false, 8, 64, true);
        }
        for bit_depth in [0, 1, 7, 9, 11, 13, 16, 255] {
            run(64, 64, 0, 0, TX_8X8, DCT_DCT, false, bit_depth, 64, true);
        }
        // Ten bits in a plane with eight.
        run(64, 64, 0, 0, TX_8X8, DCT_DCT, false, 10, 64, false);
        // Transforms that do not exist in that length.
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
        // Too few coefficients.
        run(64, 64, 0, 0, TX_8X8, DCT_DCT, false, 8, 63, false);
        run(64, 64, 0, 0, TX_64X64, DCT_DCT, false, 8, 1023, false);
        run(64, 64, 0, 0, TX_4X4, DCT_DCT, true, 8, 0, false);
        // Blocks that do not fit.
        for (x, y) in [(57, 0), (0, 57), (64, 64), (usize::MAX, 0), (0, usize::MAX), (usize::MAX - 3, usize::MAX - 3)] {
            run(64, 64, x, y, TX_8X8, DCT_DCT, false, 8, 64, false);
        }
        run(32, 64, 0, 0, TX_64X64, DCT_DCT, false, 8, 1024, false);
        run(64, 32, 0, 0, TX_64X64, DCT_DCT, false, 8, 1024, false);
        run(3, 3, 0, 0, TX_4X4, DCT_DCT, false, 8, 16, false);
    }

    /// The block may lie anywhere in the plane, also right in the corners, and
    /// nothing but the block changes. Without coefficients (eob 0) nothing happens.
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

    /// Random calls, valid and invalid mixed and without regard to
    /// eob: no panic, nothing outside the block changes and the picture stays
    /// within the bit depth.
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
            // Every other time the block is sure to fit, otherwise as it happens.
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
        // This many of the calls were valid and did something.
        println!("{changed} av 20000 anrop ändrade bilden");
        assert!(changed > 2000);
    }
}
