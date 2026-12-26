//! Hela förutsägelsen ur en referens i ett svep, för aarch64 med NEON: båda
//! filtren, avrundningen och skrivningen, utan mellanlager. Den ger samma tal
//! som den enkla koden i `inter`, som är förlagan.
//!
//! Rutan görs i remsor om 16, 8 eller 4 kolumner. Raderna som det lodräta
//! filtret behöver ligger kvar i register: för varje rad ut läses och
//! filtreras en ny rad vågrätt, och de andra flyttas ett steg. Så läses och
//! räknas varje rad bara en gång, och inget mellanresultat går via minnet.
//!
//! Byte gångras med tecken, som punkten minus 128, och med halva tappar: alla
//! tappar i Subpel_Filters är jämna, så summan blir exakt och ryms i 16 bitar.
//! Punkter om 16 bitar gångras till 32.
//!
//! Gränserna prövas en gång för hela rutan, i `block`. Efter det går allt med
//! pekare.
use super::super::super::neon::mlal_high_s8;
use super::super::super::plane::{Pixel, PlaneMut, PlaneRef};
use super::super::{MAX_SIZE, Rounding};
use std::arch::aarch64::*;
use std::marker::PhantomData;

/// Det som blir av förutsägelsen.
const PIXELS: u8 = 0;
const WORDS: u8 = 1;
const MEAN: u8 = 2;

/// Vart rutan ska. `KIND` är PIXELS (klipps och skrivs i bilden), WORDS
/// (preds[] minus `bias` till arbetsminnet) eller MEAN (medelvärdet med den
/// första förutsägelsen, som ligger i `first`, skrivs i bilden).
pub(super) struct Out<'a, P: Pixel, const KIND: u8> {
    pixels: *mut P,
    stride: usize,
    words: *mut i16,
    first: *const i16,
    w: usize,
    h: usize,
    max: i32,
    bias: i32,
    life: PhantomData<&'a mut [P]>,
}

impl<'a, P: Pixel> Out<'a, P, PIXELS> {
    /// Till rutan med hörnet (x, y) i `dst`.
    pub(super) fn pixels(dst: &'a mut PlaneMut<'_, P>, x: usize, y: usize, w: usize, h: usize, max: i32) -> Self {
        let pixels = corner(dst, x, y, w, h);
        let null = std::ptr::null_mut();
        Self { pixels, stride: dst.stride(), words: null, first: null, w, h, max, bias: 0, life: PhantomData }
    }
}

impl<'a, P: Pixel> Out<'a, P, WORDS> {
    pub(super) fn words(pred: &'a mut [i16], w: usize, h: usize, bias: i32) -> Self {
        let words = pred[..w * h].as_mut_ptr();
        Self { pixels: std::ptr::null_mut(), stride: 0, words, first: std::ptr::null(), w, h, max: 0, bias, life: PhantomData }
    }
}

impl<'a, P: Pixel> Out<'a, P, MEAN> {
    #[allow(clippy::too_many_arguments)]
    pub(super) fn mean(first: &'a [i16], bias: i32, dst: &'a mut PlaneMut<'_, P>, x: usize, y: usize, w: usize, h: usize, max: i32) -> Self {
        let first = first[..w * h].as_ptr();
        let pixels = corner(dst, x, y, w, h);
        Self { pixels, stride: dst.stride(), words: std::ptr::null_mut(), first, w, h, max, bias, life: PhantomData }
    }
}

/// Pekare till rutans hörn, när hela rutan ligger i planet.
fn corner<P: Pixel>(dst: &mut PlaneMut<'_, P>, x: usize, y: usize, w: usize, h: usize) -> *mut P {
    assert!(w > 0 && h > 0 && x + w <= dst.width() && y + h <= dst.height());
    dst.row_mut(x, y, w).as_mut_ptr()
}

/// Så många punkter räknat från den första som filtret behöver läser
/// kärnorna i varje rad. De läser hela register, så det kan vara fler än vad
/// filtret behöver; `n` är paren av tappar vågrätt.
pub(super) fn reads(_bytes: usize, w: usize, n: usize) -> usize {
    match n {
        0 => w.max(4),
        _ if w <= 4 => 8,
        _ => w + 8,
    }
}

/// Kör `$body` för de `2 * $n` tapparna, med `$k` som konstant.
macro_rules! each_tap {
    ($n:expr, $k:ident => $body:block) => {
        each_tap!(@ $k $body 0 1 2 3);
        if $n >= 3 {
            each_tap!(@ $k $body 4 5);
        }
        if $n >= 4 {
            each_tap!(@ $k $body 6 7);
        }
    };
    (@ $k:ident $body:block $($at:literal)*) => {
        $({
            const $k: i32 = $at;
            $body
        })*
    };
}

/// Det som skrivningen behöver, färdigt i register.
#[derive(Clone, Copy)]
struct Put<P> {
    pixels: *mut P,
    stride: usize,
    words: *mut i16,
    first: *const i16,
    w: usize,
    h: usize,
    max: int16x8_t,
    /// MEAN: bias, och skiftet till bildpunkter.
    bias: int16x8_t,
    count: int16x8_t,
}

impl<P: Pixel> Put<P> {
    #[target_feature(enable = "neon")]
    #[inline]
    fn new<const KIND: u8>(out: &Out<'_, P, KIND>, post: u32) -> Self {
        Put {
            pixels: out.pixels,
            stride: out.stride,
            words: out.words,
            first: out.first,
            w: out.w,
            h: out.h,
            max: vdupq_n_s16(out.max as i16),
            bias: vdupq_n_s16(out.bias as i16),
            count: vdupq_n_s16(-(post as i16)),
        }
    }

    /// MEAN: Round2( a + b, post + 1 ) är Round2( ( a + b ) >> 1, post ), för
    /// det som läggs till är jämnt när post är minst ett. Med bias mättas
    /// summan: allt utanför 16 bitar ligger utanför bildpunkterna och klipps
    /// ändå. Avrundningen återstår.
    #[target_feature(enable = "neon")]
    #[inline]
    fn half_sum(&self, value: int16x8_t, first: int16x8_t) -> int16x8_t {
        vqaddq_s16(vhaddq_s16(value, first), self.bias)
    }

    /// Talet som bildpunkter om 16 bitar. Med PIXELS är det redan minst noll,
    /// se `narrow`.
    #[target_feature(enable = "neon")]
    #[inline]
    fn clip<const KIND: u8>(&self, value: int16x8_t) -> uint16x8_t {
        let value = if KIND == MEAN { vmaxq_s16(vrshlq_s16(value, self.count), vdupq_n_s16(0)) } else { value };
        vreinterpretq_u16_s16(vminq_s16(value, self.max))
    }

    /// Sexton tal till rad `r` från kolumn `c`.
    ///
    /// # Safety
    /// Raden och kolumnerna ska ligga i rutan som `Out` skapades för.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn put16<const KIND: u8>(&self, r: usize, c: usize, low: int16x8_t, high: int16x8_t) {
        debug_assert!(r < self.h && c + 16 <= self.w);
        // SAFETY: anroparens löfte; `Out` har prövat att rutan ryms.
        unsafe {
            if KIND == WORDS {
                let to = self.words.add(r * self.w + c);
                return vst1q_s16_x2(to, int16x8x2_t(low, high));
            }
            let (mut low, mut high) = (low, high);
            if KIND == MEAN {
                let first = vld1q_s16_x2(self.first.add(r * self.w + c));
                (low, high) = (self.half_sum(low, first.0), self.half_sum(high, first.1));
            }
            let to = self.pixels.add(r * self.stride + c);
            if P::BYTES == 1 {
                // I åtta bitar är post fyra, prövat i `block`.
                let value = if KIND == MEAN {
                    vqrshrun_high_n_s16::<4>(vqrshrun_n_s16::<4>(low), high)
                } else {
                    vqmovun_high_s16(vqmovun_s16(low), high)
                };
                vst1q_u8(to.cast(), value);
            } else {
                vst1q_u16_x2(to.cast(), uint16x8x2_t(self.clip::<KIND>(low), self.clip::<KIND>(high)));
            }
        }
    }

    /// Som `put16` för `N` tal: åtta, fyra eller två.
    ///
    /// # Safety
    /// Som `put16`.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn put<const KIND: u8, const N: usize>(&self, r: usize, c: usize, value: int16x8_t) {
        debug_assert!(r < self.h && c + N <= self.w);
        // SAFETY: anroparens löfte; `Out` har prövat att rutan ryms.
        unsafe {
            if KIND == WORDS {
                return store::<N>(self.words.add(r * self.w + c), value);
            }
            let mut value = value;
            if KIND == MEAN {
                let first = self.first.add(r * self.w + c);
                let first = match N {
                    8 => vld1q_s16(first),
                    4 => vcombine_s16(vld1_s16(first), vdup_n_s16(0)),
                    _ => vreinterpretq_s16_u32(vsetq_lane_u32::<0>(first.cast::<u32>().read_unaligned(), vdupq_n_u32(0))),
                };
                value = self.half_sum(value, first);
            }
            let to = self.pixels.add(r * self.stride + c);
            if P::BYTES == 1 {
                store_bytes::<N>(to.cast(), if KIND == MEAN { vqrshrun_n_s16::<4>(value) } else { vqmovun_s16(value) });
            } else {
                store::<N>(to.cast(), vreinterpretq_s16_u16(self.clip::<KIND>(value)));
            }
        }
    }

    /// Som `put` för rutor som är fyra eller två breda.
    ///
    /// # Safety
    /// Raden ska ligga i rutan.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn put_4_or_2<const KIND: u8>(&self, r: usize, value: int16x8_t) {
        // SAFETY: anroparens löfte.
        unsafe { if self.w == 4 { self.put::<KIND, 4>(r, 0, value) } else { self.put::<KIND, 2>(r, 0, value) } }
    }

    /// Sexton färdiga bildpunkter om åtta bitar.
    ///
    /// # Safety
    /// Som `put16`, och `P` ska vara en byte.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn bytes16(&self, r: usize, c: usize, value: uint8x16_t) {
        debug_assert!(P::BYTES == 1 && r < self.h && c + 16 <= self.w);
        // SAFETY: anroparens löfte; `Out` har prövat att rutan ryms.
        unsafe { vst1q_u8(self.pixels.add(r * self.stride + c).cast(), value) }
    }
}

/// De `N` första talen om 16 bitar.
///
/// # Safety
/// `N` tal ska gå att skriva från `to`.
#[target_feature(enable = "neon")]
#[inline]
unsafe fn store<const N: usize>(to: *mut i16, value: int16x8_t) {
    // SAFETY: anroparens löfte.
    unsafe {
        match N {
            8 => vst1q_s16(to, value),
            4 => vst1_s16(to, vget_low_s16(value)),
            _ => to.cast::<u32>().write_unaligned(vgetq_lane_u32::<0>(vreinterpretq_u32_s16(value))),
        }
    }
}

/// De `N` första byten.
///
/// # Safety
/// `N` byte ska gå att skriva från `to`.
#[target_feature(enable = "neon")]
#[inline]
unsafe fn store_bytes<const N: usize>(to: *mut u8, value: uint8x8_t) {
    // SAFETY: anroparens löfte.
    unsafe {
        match N {
            8 => vst1_u8(to, value),
            4 => to.cast::<u32>().write_unaligned(vget_lane_u32::<0>(vreinterpret_u32_u8(value))),
            _ => to.cast::<u16>().write_unaligned(vget_lane_u16::<0>(vreinterpret_u16_u8(value))),
        }
    }
}

/// Källan: hörnet av det som läses och avståndet mellan raderna, i byte.
#[derive(Clone, Copy)]
struct From {
    at: *const u8,
    stride: usize,
    /// Bara för debug_assert: det som `block` har prövat, i byte och rader.
    row: usize,
    rows: usize,
}

impl From {
    /// Pekare till byte `c` på rad `r`, där `len` byte ska läsas.
    ///
    /// # Safety
    /// Det som läses ska ligga i den ruta som `block` har prövat.
    #[inline(always)]
    unsafe fn at(&self, r: usize, c: usize, len: usize) -> *const u8 {
        debug_assert!(r < self.rows && c + len <= self.row);
        // SAFETY: anroparens löfte.
        unsafe { self.at.add(r * self.stride + c) }
    }

    /// Åtta byte, minus 128.
    ///
    /// # Safety
    /// Som `at`, för åtta byte.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn b8(&self, r: usize, c: usize) -> int8x8_t {
        // SAFETY: anroparens löfte.
        unsafe { vreinterpret_s8_u8(veor_u8(vld1_u8(self.at(r, c, 8)), vdup_n_u8(128))) }
    }

    /// Som `b8`, i den undre halvan av ett helt register.
    ///
    /// # Safety
    /// Som `b8`.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn b8_wide(&self, r: usize, c: usize) -> int8x16_t {
        // SAFETY: anroparens löfte.
        let value = unsafe { vcombine_u8(vld1_u8(self.at(r, c, 8)), vdup_n_u8(0)) };
        vreinterpretq_s8_u8(veorq_u8(value, vdupq_n_u8(128)))
    }

    /// Fyra byte minus 128, i den undre halvan.
    ///
    /// # Safety
    /// Som `at`, för fyra byte.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn b4(&self, r: usize) -> int8x8_t {
        // SAFETY: anroparens löfte.
        let value = unsafe { vreinterpret_u8_u32(vld1_dup_u32(self.at(r, 0, 4).cast())) };
        vreinterpret_s8_u8(veor_u8(value, vdup_n_u8(128)))
    }

    /// Sexton byte, minus 128.
    ///
    /// # Safety
    /// Som `at`, för sexton byte.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn b16(&self, r: usize, c: usize) -> int8x16_t {
        // SAFETY: anroparens löfte.
        unsafe { vreinterpretq_s8_u8(veorq_u8(vld1q_u8(self.at(r, c, 16)), vdupq_n_u8(128))) }
    }

    /// Åtta punkter om 16 bitar från punkt `c`.
    ///
    /// # Safety
    /// Som `at`, för sexton byte.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn w8(&self, r: usize, c: usize) -> int16x8_t {
        // SAFETY: anroparens löfte.
        unsafe { vld1q_s16(self.at(r, 2 * c, 16).cast()) }
    }

    /// Fyra punkter om 16 bitar.
    ///
    /// # Safety
    /// Som `at`, för åtta byte.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn w4(&self, r: usize) -> int16x4_t {
        // SAFETY: anroparens löfte.
        unsafe { vld1_s16(self.at(r, 0, 8).cast()) }
    }
}

/// De `2 * N` mittersta tapparna halverade, en i varje register, och det som
/// summan ska börja på: `add`, och 128 gånger tapparnas summa som lägger
/// tillbaka det som fattas i punkterna.
#[derive(Clone, Copy)]
struct ByteTaps {
    taps: [int8x16_t; 8],
    start: int16x8_t,
}

impl ByteTaps {
    #[target_feature(enable = "neon")]
    #[inline]
    fn new<const N: usize>(taps: &[i16; 8], add: i16) -> Self {
        let mut halves = [vdupq_n_s8(0); 8];
        let mut total = 0i16;
        for (half, tap) in halves.iter_mut().zip(&taps[4 - N..4 + N]) {
            *half = vdupq_n_s8((tap >> 1) as i8);
            total += tap >> 1;
        }
        ByteTaps { taps: halves, start: vdupq_n_s16(total.wrapping_mul(128).wrapping_add(add)) }
    }
}

/// De `2 * N` mittersta tapparna hela, i ett register.
#[target_feature(enable = "neon")]
#[inline]
fn word_taps<const N: usize>(taps: &[i16; 8]) -> int16x8_t {
    let mut middle = [0i16; 8];
    middle[..2 * N].copy_from_slice(&taps[4 - N..4 + N]);
    // SAFETY: fältet är åtta tal.
    unsafe { vld1q_s16(middle.as_ptr()) }
}

/// Avrundningen av en summa i 32 bitar.
#[derive(Clone, Copy)]
struct Round {
    add: int32x4_t,
    count: int32x4_t,
}

impl Round {
    /// ( x + add ) >> shift.
    #[target_feature(enable = "neon")]
    #[inline]
    fn new(add: i32, shift: u32) -> Self {
        Round { add: vdupq_n_s32(add), count: vdupq_n_s32(-(shift as i32)) }
    }
}

/// Stegen som avrundar en summa i 32 bitar. Skiftet är nästan alltid ett av
/// fyra; då är det en konstant och ryms i samma instruktion som gör talen
/// smala. OTHER är ett annat skift, ur `Round`: 12 bitar, och inter-intra och
/// OBMC till arbetsminnet.
const OTHER: u8 = 0;
/// Efter det vågräta steget: 3.
const FIRST: u8 = 1;
/// Efter båda: 11 till bilden, annars 7.
const BOTH: u8 = 2;
/// Bara ett steg med det andra inräknat: 7 till bilden, annars 3.
const SINGLE: u8 = 3;

/// Åtta summor i 32 bitar, där `round.add` redan är med, skiftade och smala.
/// Till bilden (KIND = PIXELS) blir talen minst noll, utom efter FIRST.
#[target_feature(enable = "neon")]
#[inline]
fn narrow<const KIND: u8, const STEP: u8>(low: int32x4_t, high: int32x4_t, round: Round) -> int16x8_t {
    macro_rules! by {
        ($n:literal) => {
            vshrn_high_n_s32::<$n>(vshrn_n_s32::<$n>(low), high)
        };
        (clip $n:literal) => {
            vreinterpretq_s16_u16(vqshrun_high_n_s32::<$n>(vqshrun_n_s32::<$n>(low), high))
        };
    }
    match (STEP, KIND) {
        (FIRST, _) => by!(3),
        (BOTH, PIXELS) => by!(clip 11),
        (BOTH, _) => by!(7),
        (SINGLE, PIXELS) => by!(clip 7),
        (SINGLE, _) => by!(3),
        _ => {
            let (low, high) = (vshlq_s32(low, round.count), vshlq_s32(high, round.count));
            if KIND == PIXELS {
                vreinterpretq_s16_u16(vqmovun_high_s32(vqmovun_s32(low), high))
            } else {
                vuzp1q_s16(vreinterpretq_s16_s32(low), vreinterpretq_s16_s32(high))
            }
        }
    }
}

/// Fyra summor, i den undre halvan.
#[target_feature(enable = "neon")]
#[inline]
fn narrow4<const KIND: u8, const STEP: u8>(sum: int32x4_t, round: Round) -> int16x8_t {
    narrow::<KIND, STEP>(sum, sum, round)
}

/// Vågrätt över sexton byte ur `a`, med de åtta efter i den undre halvan av
/// `b`.
#[target_feature(enable = "neon")]
#[inline]
fn across_bytes16<const N: usize>(a: int8x16_t, b: int8x16_t, taps: &ByteTaps) -> (int16x8_t, int16x8_t) {
    let (mut low, mut high) = (taps.start, taps.start);
    each_tap!(N, K => {
        let x = vextq_s8::<K>(a, b);
        low = vmlal_s8(low, vget_low_s8(x), vget_low_s8(taps.taps[K as usize]));
        high = mlal_high_s8(high, x, taps.taps[K as usize]);
    });
    (low, high)
}

/// Åtta utdata ur sexton byte.
#[target_feature(enable = "neon")]
#[inline]
fn across_bytes8<const N: usize>(a: int8x16_t, taps: &ByteTaps) -> int16x8_t {
    let mut sum = taps.start;
    each_tap!(N, K => {
        sum = vmlal_s8(sum, vget_low_s8(vextq_s8::<K>(a, a)), vget_low_s8(taps.taps[K as usize]));
    });
    sum
}

/// Fyra utdata ur åtta byte, med fyra tappar.
#[target_feature(enable = "neon")]
#[inline]
fn across_bytes4(a: int8x8_t, taps: &ByteTaps) -> int16x8_t {
    let mut sum = taps.start;
    each_tap!(2, K => {
        sum = vmlal_s8(sum, vext_s8::<K>(a, a), vget_low_s8(taps.taps[K as usize]));
    });
    sum
}

/// Åtta utdata ur sexton punkter om 16 bitar.
#[target_feature(enable = "neon")]
#[inline]
fn across_words8<const N: usize>(a: int16x8_t, b: int16x8_t, taps: int16x8_t, round: Round) -> (int32x4_t, int32x4_t) {
    let (mut low, mut high) = (round.add, round.add);
    each_tap!(N, K => {
        let x = vextq_s16::<K>(a, b);
        low = vmlal_laneq_s16::<K>(low, vget_low_s16(x), taps);
        high = vmlal_high_laneq_s16::<K>(high, x, taps);
    });
    (low, high)
}

/// Fyra utdata ur åtta punkter om 16 bitar, med fyra tappar.
#[target_feature(enable = "neon")]
#[inline]
fn across_words4(a: int16x8_t, taps: int16x8_t, round: Round) -> int32x4_t {
    let mut sum = round.add;
    each_tap!(2, K => {
        sum = vmlal_laneq_s16::<K>(sum, vget_low_s16(vextq_s16::<K>(a, a)), taps);
    });
    sum
}

/// Lodrätt över åtta kolumner: `rows` är raderna som filtret täcker.
#[target_feature(enable = "neon")]
#[inline]
fn down8<const N: usize>(rows: impl Fn(usize) -> int16x8_t, taps: int16x8_t, round: Round) -> (int32x4_t, int32x4_t) {
    let (mut low, mut high) = (round.add, round.add);
    each_tap!(N, K => {
        let x = rows(K as usize);
        low = vmlal_laneq_s16::<K>(low, vget_low_s16(x), taps);
        high = vmlal_high_laneq_s16::<K>(high, x, taps);
    });
    (low, high)
}

/// Samma för fyra kolumner.
#[target_feature(enable = "neon")]
#[inline]
fn down4<const N: usize>(rows: impl Fn(usize) -> int16x4_t, taps: int16x8_t, round: Round) -> int32x4_t {
    let mut sum = round.add;
    each_tap!(N, K => {
        sum = vmlal_laneq_s16::<K>(sum, rows(K as usize), taps);
    });
    sum
}

/// Går lodrätt genom en remsa: `line(r)` ger rad `r` av det som filtret
/// läser, en gång var, och `emit(r, fönster)` får de `2 * V` raderna till rad
/// `r` ut.
#[inline(always)]
fn slide<T: Copy, const V: usize>(h: usize, line: impl Fn(usize) -> T, mut emit: impl FnMut(usize, &[T; 8])) {
    // Utskrivet rad för rad: som slingor blir flyttarna kopior i minnet, och
    // då väntar varje läsning på skrivningen före.
    let mut window = [line(0); 8];
    macro_rules! fill {
        ($($k:literal)*) => { $(window[$k] = line($k);)* };
    }
    macro_rules! step {
        ($($k:literal)*) => { $(window[$k] = window[$k + 1];)* };
    }
    fill!(1 2);
    if V >= 3 {
        fill!(3 4);
    }
    if V >= 4 {
        fill!(5 6);
    }
    for r in 0..h {
        window[2 * V - 1] = line(r + 2 * V - 1);
        emit(r, &window);
        step!(0 1 2);
        if V >= 3 {
            step!(3 4);
        }
        if V >= 4 {
            step!(5 6);
        }
    }
}

/// Båda filtren. `FAST` är att skiften är de vanliga, se `narrow`.
///
/// # Safety
/// `from` ska rymma `h + 2 * V - 1` rader om `reads` punkter, och rutan i
/// `put` ska vara den som `block` har prövat.
#[target_feature(enable = "neon")]
unsafe fn both_ways<P: Pixel, const KIND: u8, const H: usize, const V: usize, const FAST: bool>(
    from: From,
    filters: (&[i16; 8], &[i16; 8]),
    across: Round,
    down: Round,
    put: &Put<P>,
) {
    let (w, h) = (put.w, put.h);
    let taps_v = word_taps::<V>(filters.1);
    let finish = |(low, high): (int32x4_t, int32x4_t)| {
        if FAST { narrow::<KIND, BOTH>(low, high, down) } else { narrow::<KIND, OTHER>(low, high, down) }
    };
    let finish4 = |sum: int32x4_t| {
        if FAST { narrow4::<KIND, BOTH>(sum, down) } else { narrow4::<KIND, OTHER>(sum, down) }
    };
    // SAFETY (hela funktionen): läsningarna håller sig inom `reads` punkter
    // på `h + 2 * V - 1` rader, och skrivningarna inom rutan.
    unsafe {
        if P::BYTES == 1 {
            // Halva tappar: ( 2 * s + 4 ) >> 3 är ( s + 2 ) >> 2.
            if w <= 4 {
                let taps = ByteTaps::new::<2>(filters.0, 2);
                let line = |r: usize| vget_low_s16(vshrq_n_s16::<2>(across_bytes4(from.b8(r, 0), &taps)));
                slide::<_, V>(h, line, |r, rows| put.put_4_or_2::<KIND>(r, finish4(down4::<V>(|k| rows[k], taps_v, down))));
                return;
            }
            let taps = ByteTaps::new::<H>(filters.0, 2);
            if w == 8 {
                let line = |r: usize| vshrq_n_s16::<2>(across_bytes8::<H>(from.b16(r, 0), &taps));
                slide::<_, V>(h, line, |r, rows| put.put::<KIND, 8>(r, 0, finish(down8::<V>(|k| rows[k], taps_v, down))));
                return;
            }
            for c in (0..w).step_by(16) {
                let line = |r: usize| {
                    let (low, high) = across_bytes16::<H>(from.b16(r, c), from.b8_wide(r, c + 16), &taps);
                    (vshrq_n_s16::<2>(low), vshrq_n_s16::<2>(high))
                };
                slide::<_, V>(h, line, |r, rows| {
                    let low = finish(down8::<V>(|k| rows[k].0, taps_v, down));
                    let high = finish(down8::<V>(|k| rows[k].1, taps_v, down));
                    put.put16::<KIND>(r, c, low, high);
                });
            }
        } else {
            if w <= 4 {
                let taps = word_taps::<2>(filters.0);
                let line = |r: usize| {
                    let sum = across_words4(from.w8(r, 0), taps, across);
                    vget_low_s16(if FAST { narrow4::<WORDS, FIRST>(sum, across) } else { narrow4::<WORDS, OTHER>(sum, across) })
                };
                slide::<_, V>(h, line, |r, rows| put.put_4_or_2::<KIND>(r, finish4(down4::<V>(|k| rows[k], taps_v, down))));
                return;
            }
            let taps = word_taps::<H>(filters.0);
            for c in (0..w).step_by(8) {
                let line = |r: usize| {
                    let (low, high) = across_words8::<H>(from.w8(r, c), from.w8(r, c + 8), taps, across);
                    if FAST { narrow::<WORDS, FIRST>(low, high, across) } else { narrow::<WORDS, OTHER>(low, high, across) }
                };
                slide::<_, V>(h, line, |r, rows| put.put::<KIND, 8>(r, c, finish(down8::<V>(|k| rows[k], taps_v, down))));
            }
        }
    }
}

/// Det sista steget för byte som bara filtreras åt ett håll, ur en halv summa
/// i 16 bitar: skiftet är 6 till bilden och 2 när `FAST` gäller, annars
/// `count`. `add` är redan med.
#[derive(Clone, Copy)]
struct Single {
    count: int16x8_t,
    bias: int16x8_t,
}

impl Single {
    #[target_feature(enable = "neon")]
    #[inline]
    fn words<const FAST: bool>(self, sum: int16x8_t) -> int16x8_t {
        let value = if FAST { vshrq_n_s16::<2>(sum) } else { vshlq_s16(sum, self.count) };
        vsubq_s16(value, self.bias)
    }

    /// # Safety
    /// Som `Put::put16`.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn put16<P: Pixel, const KIND: u8, const FAST: bool>(self, put: &Put<P>, r: usize, c: usize, (low, high): (int16x8_t, int16x8_t)) {
        // SAFETY: anroparens löfte.
        unsafe {
            if KIND == PIXELS {
                put.bytes16(r, c, vqshrun_high_n_s16::<6>(vqshrun_n_s16::<6>(low), high));
            } else {
                put.put16::<KIND>(r, c, self.words::<FAST>(low), self.words::<FAST>(high));
            }
        }
    }

    /// Åtta tal, eller så många som rutan är bred.
    ///
    /// # Safety
    /// Som `Put::put`.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn put<P: Pixel, const KIND: u8, const FAST: bool>(self, put: &Put<P>, r: usize, sum: int16x8_t) {
        let value = if KIND == PIXELS { vshrq_n_s16::<6>(sum) } else { self.words::<FAST>(sum) };
        // SAFETY: anroparens löfte.
        unsafe { if put.w == 8 { put.put::<KIND, 8>(r, 0, value) } else { put.put_4_or_2::<KIND>(r, value) } }
    }
}

/// Bara vågrätt. Avrundningen är de två stegens i ett: `round` för punkter om
/// 16 bitar, `add` och `single` för byte.
///
/// # Safety
/// `from` ska rymma `h` rader om `reads` punkter.
#[target_feature(enable = "neon")]
unsafe fn only_across<P: Pixel, const KIND: u8, const H: usize, const FAST: bool>(
    from: From,
    filter: &[i16; 8],
    round: Round,
    (add, single): (i16, Single),
    put: &Put<P>,
) {
    let (w, h) = (put.w, put.h);
    // SAFETY (hela funktionen): läsningarna håller sig inom `reads` punkter
    // på `h` rader och skrivningarna inom rutan.
    unsafe {
        if P::BYTES == 1 {
            if w <= 4 {
                let taps = ByteTaps::new::<2>(filter, add);
                for r in 0..h {
                    single.put::<P, KIND, FAST>(put, r, across_bytes4(from.b8(r, 0), &taps));
                }
                return;
            }
            let taps = ByteTaps::new::<H>(filter, add);
            for r in 0..h {
                if w == 8 {
                    single.put::<P, KIND, FAST>(put, r, across_bytes8::<H>(from.b16(r, 0), &taps));
                    continue;
                }
                for c in (0..w).step_by(16) {
                    let sums = across_bytes16::<H>(from.b16(r, c), from.b8_wide(r, c + 16), &taps);
                    single.put16::<P, KIND, FAST>(put, r, c, sums);
                }
            }
        } else if w <= 4 {
            let taps = word_taps::<2>(filter);
            for r in 0..h {
                let sum = across_words4(from.w8(r, 0), taps, round);
                put.put_4_or_2::<KIND>(r, if FAST { narrow4::<KIND, SINGLE>(sum, round) } else { narrow4::<KIND, OTHER>(sum, round) });
            }
        } else {
            let taps = word_taps::<H>(filter);
            for r in 0..h {
                for c in (0..w).step_by(8) {
                    let (low, high) = across_words8::<H>(from.w8(r, c), from.w8(r, c + 8), taps, round);
                    let value = if FAST { narrow::<KIND, SINGLE>(low, high, round) } else { narrow::<KIND, OTHER>(low, high, round) };
                    put.put::<KIND, 8>(r, c, value);
                }
            }
        }
    }
}

/// Bara lodrätt, rakt ur planet.
///
/// # Safety
/// Som `both_ways`.
#[target_feature(enable = "neon")]
unsafe fn only_down<P: Pixel, const KIND: u8, const V: usize, const FAST: bool>(
    from: From,
    filter: &[i16; 8],
    round: Round,
    (add, single): (i16, Single),
    put: &Put<P>,
) {
    let (w, h) = (put.w, put.h);
    // SAFETY (hela funktionen): som i `both_ways`.
    unsafe {
        if P::BYTES == 1 {
            let taps = ByteTaps::new::<V>(filter, add);
            if w <= 8 {
                let emit = |r: usize, rows: &[int8x8_t; 8]| {
                    let mut sum = taps.start;
                    each_tap!(V, K => {
                        sum = vmlal_s8(sum, rows[K as usize], vget_low_s8(taps.taps[K as usize]));
                    });
                    single.put::<P, KIND, FAST>(put, r, sum);
                };
                if w == 8 { slide::<_, V>(h, |r| from.b8(r, 0), emit) } else { slide::<_, V>(h, |r| from.b4(r), emit) }
                return;
            }
            for c in (0..w).step_by(16) {
                slide::<_, V>(h, |r| from.b16(r, c), |r, rows| {
                    let (mut low, mut high) = (taps.start, taps.start);
                    each_tap!(V, K => {
                        let (x, tap) = (rows[K as usize], taps.taps[K as usize]);
                        low = vmlal_s8(low, vget_low_s8(x), vget_low_s8(tap));
                        high = mlal_high_s8(high, x, tap);
                    });
                    single.put16::<P, KIND, FAST>(put, r, c, (low, high));
                });
            }
        } else {
            let taps = word_taps::<V>(filter);
            if w <= 4 {
                slide::<_, V>(h, |r| from.w4(r), |r, rows| {
                    let sum = down4::<V>(|k| rows[k], taps, round);
                    put.put_4_or_2::<KIND>(r, if FAST { narrow4::<KIND, SINGLE>(sum, round) } else { narrow4::<KIND, OTHER>(sum, round) });
                });
                return;
            }
            for c in (0..w).step_by(8) {
                slide::<_, V>(h, |r| from.w8(r, c), |r, rows| {
                    let (low, high) = down8::<V>(|k| rows[k], taps, round);
                    let value = if FAST { narrow::<KIND, SINGLE>(low, high, round) } else { narrow::<KIND, OTHER>(low, high, round) };
                    put.put::<KIND, 8>(r, c, value);
                });
            }
        }
    }
}

/// Rutan på hela punkter: punkten gånger 1 << post, minus bias.
///
/// # Safety
/// `from` ska rymma `h` rader om `reads` punkter.
#[target_feature(enable = "neon")]
unsafe fn whole<P: Pixel, const KIND: u8>(from: From, post: u32, put: &Put<P>) {
    let count = vdupq_n_s16(post as i16);
    let scale = |value: int16x8_t| vsubq_s16(vshlq_s16(value, count), put.bias);
    let w = put.w;
    for r in 0..put.h {
        // SAFETY: läsningarna håller sig inom raden och skrivningarna inom rutan.
        unsafe {
            if w >= 16 {
                for c in (0..w).step_by(16) {
                    let (low, high) = if P::BYTES == 1 {
                        let value = vld1q_u8(from.at(r, c, 16));
                        (vreinterpretq_s16_u16(vmovl_u8(vget_low_u8(value))), vreinterpretq_s16_u16(vmovl_high_u8(value)))
                    } else {
                        (from.w8(r, c), from.w8(r, c + 8))
                    };
                    put.put16::<KIND>(r, c, scale(low), scale(high));
                }
                continue;
            }
            let value = match (P::BYTES, w) {
                (1, 8) => vreinterpretq_s16_u16(vmovl_u8(vld1_u8(from.at(r, 0, 8)))),
                (1, _) => vreinterpretq_s16_u16(vmovl_u8(vreinterpret_u8_u32(vld1_dup_u32(from.at(r, 0, 4).cast())))),
                (_, 8) => from.w8(r, 0),
                _ => vcombine_s16(from.w4(r), vdup_n_s16(0)),
            };
            if w == 8 { put.put::<KIND, 8>(r, 0, scale(value)) } else { put.put_4_or_2::<KIND>(r, scale(value)) }
        }
    }
}

/// Rutan med hörnet (x, y) i `src`, `out.w` gånger `out.h` punkter, där
/// måtten är jämna tvåpotenser från 2 till 128. `filters` är tapparna vågrätt
/// och lodrätt och `pairs` hur många par av dem som inte är noll på den
/// ledden: 2, 3 eller 4, eller 0 när läget är en hel punkt. En ruta som är
/// högst fyra bred har alltid 2 vågrätt.
///
/// Det som läses är rad y + 1 - pairs.1 till y + h + pairs.1 - 1 och
/// `reads` punkter från x + 1 - pairs.0; det ska ligga i planet. Punkterna
/// ska ligga inom bitdjupet.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub(super) fn block<P: Pixel, const KIND: u8>(
    src: &PlaneRef<'_, P>,
    x: usize,
    y: usize,
    filters: (&[i16; 8], &[i16; 8]),
    pairs: (usize, usize),
    rnd: Rounding,
    out: Out<'_, P, KIND>,
) {
    let (w, h) = (out.w, out.h);
    let (nx, ny) = pairs;
    assert!(w.is_power_of_two() && h.is_power_of_two() && (2..=MAX_SIZE).contains(&w) && (2..=MAX_SIZE).contains(&h));
    assert!(matches!(nx, 0 | 2..=4) && matches!(ny, 0 | 2..=4) && (w > 4 || nx <= 2));
    assert!(P::BYTES == 2 || rnd.round0 == 3);
    // Bilden får sina punkter färdiga av de två skiften, och medelvärdet har
    // minst ett steg kvar: fyra i åtta bitar.
    assert!(match KIND {
        PIXELS => rnd.post == 0,
        MEAN => rnd.post >= 1 && (P::BYTES == 2 || rnd.post == 4),
        _ => true,
    });
    let before = |at: usize, n: usize| (at + usize::from(n > 0)).checked_sub(n);
    let (Some(left), Some(top)) = (before(x, nx), before(y, ny)) else { panic!("rutan börjar utanför planet") };
    let cols = reads(P::BYTES, w, nx);
    let rows = if ny == 0 { h } else { h + 2 * ny - 1 };
    assert!(left + cols <= src.width() && top + rows <= src.height());
    let from = From { at: src.ptr(left, top).cast(), stride: src.stride() * P::BYTES, row: cols * P::BYTES, rows };
    let bias = out.bias;
    let put = Put::new(&out, rnd.post);
    // Det andra steget gångrar med 128 när läget är en hel punkt på den ledden.
    let left_over = rnd.round1 - 7;
    let shift = rnd.round0 + left_over;
    let round = |add: i32| Round::new(add - (bias << shift), shift);
    // Byte räknas med halva tappar, och då blir skiftet ett mindre.
    let single = |add: i32| ((add / 2) as i16, Single { count: vdupq_n_s16(1 - shift as i16), bias: put.bias });
    // Åtta bitar till bilden har alltid de vanliga skiften.
    let always = P::BYTES == 1 && KIND != WORDS;
    let fast = if KIND == PIXELS { shift == 7 } else { shift == 3 };
    assert!(fast || !always);
    // SAFETY (alla anrop): rutan som läses är prövad ovan, och den som skrivs
    // när `out` skapades.
    unsafe {
        macro_rules! by_pairs {
            ($n:expr, $m:ident => $body:expr) => {
                match $n {
                    2 => { const $m: usize = 2; $body }
                    3 => { const $m: usize = 3; $body }
                    _ => { const $m: usize = 4; $body }
                }
            };
        }
        match (nx, ny) {
            (0, 0) => whole::<P, KIND>(from, rnd.post, &put),
            (_, 0) => {
                // Round2( Round2( s, round0 ), rest ) i ett enda skift.
                let add = ((1 << rnd.round0) >> 1) + (((1 << left_over) >> 1) << rnd.round0);
                by_pairs!(nx, H => if always || fast {
                    only_across::<P, KIND, H, true>(from, filters.0, round(add), single(add), &put);
                } else {
                    only_across::<P, KIND, H, false>(from, filters.0, round(add), single(add), &put);
                });
            }
            (0, _) => {
                let add = (1 << shift) >> 1;
                by_pairs!(ny, V => if always || fast {
                    only_down::<P, KIND, V, true>(from, filters.1, round(add), single(add), &put);
                } else {
                    only_down::<P, KIND, V, false>(from, filters.1, round(add), single(add), &put);
                });
            }
            _ => {
                let across = Round::new((1 << rnd.round0) >> 1, rnd.round0);
                let down = Round::new(((1 << rnd.round1) >> 1) - (bias << rnd.round1), rnd.round1);
                let fast = rnd.round0 == 3 && rnd.round1 == if KIND == PIXELS { 11 } else { 7 };
                assert!(fast || !always);
                by_pairs!(nx, H => by_pairs!(ny, V => if always || fast {
                    both_ways::<P, KIND, H, V, true>(from, filters, across, down, &put);
                } else {
                    both_ways::<P, KIND, H, V, false>(from, filters, across, down, &put);
                }));
            }
        }
    }
}
