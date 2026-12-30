//! The whole prediction from one reference in one sweep, for aarch64 with NEON: both
//! filters, the rounding and the write, without an intermediate buffer. It gives the same
//! numbers as the plain code in `inter`, which is the model for it.
//!
//! The block is done in strips of 16, 8 or 4 columns. The rows that the vertical
//! filter needs stay in registers: for each row out, one new row is read and
//! filtered horizontally, and the others move one step. That way each row is read and
//! computed only once, and no intermediate result goes through memory.
//!
//! Bytes are multiplied as signed, as the pixel minus 128, and with halved taps: all
//! taps in Subpel_Filters are even, so the sum is exact and fits in 16 bits.
//! 16-bit pixels are multiplied to 32.
//!
//! The bounds are checked once for the whole block, in `block`. After that everything
//! uses pointers.
use super::super::super::neon::mlal_high_s8;
use super::super::super::plane::{Pixel, PlaneMut, PlaneRef};
use super::super::{MAX_SIZE, Rounding};
use std::arch::aarch64::*;
use std::marker::PhantomData;

/// What becomes of the prediction.
const PIXELS: u8 = 0;
const WORDS: u8 = 1;
const MEAN: u8 = 2;

/// Where the block goes. `KIND` is PIXELS (clipped and written to the picture), WORDS
/// (preds[] minus `bias` to the working memory) or MEAN (the average with the
/// first prediction, which is in `first`, written to the picture).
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
    /// To the block with the corner (x, y) in `dst`.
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

/// Pointer to the corner of the block, when the whole block lies in the plane.
fn corner<P: Pixel>(dst: &mut PlaneMut<'_, P>, x: usize, y: usize, w: usize, h: usize) -> *mut P {
    assert!(w > 0 && h > 0 && x + w <= dst.width() && y + h <= dst.height());
    dst.row_mut(x, y, w).as_mut_ptr()
}

/// The kernels read this many pixels in each row, counted from the first one the filter
/// needs. They read whole registers, so it can be more than the
/// filter needs; `n` is the pairs of taps horizontally.
pub(super) fn reads(_bytes: usize, w: usize, n: usize) -> usize {
    match n {
        0 => w.max(4),
        _ if w <= 4 => 8,
        _ => w + 8,
    }
}

/// Runs `$body` for the `2 * $n` taps, with `$k` as a constant.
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

/// What the write needs, ready in registers.
#[derive(Clone, Copy)]
struct Put<P> {
    pixels: *mut P,
    stride: usize,
    words: *mut i16,
    first: *const i16,
    w: usize,
    h: usize,
    max: int16x8_t,
    /// MEAN: bias, and the shift to pixels.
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

    /// MEAN: Round2( a + b, post + 1 ) is Round2( ( a + b ) >> 1, post ), because
    /// what is added is even when post is at least one. With bias the sum
    /// saturates: everything outside 16 bits is outside the pixels and is clipped
    /// anyway. The rounding remains.
    #[target_feature(enable = "neon")]
    #[inline]
    fn half_sum(&self, value: int16x8_t, first: int16x8_t) -> int16x8_t {
        vqaddq_s16(vhaddq_s16(value, first), self.bias)
    }

    /// The numbers as 16-bit pixels. With PIXELS they are already at least zero,
    /// see `narrow`.
    #[target_feature(enable = "neon")]
    #[inline]
    fn clip<const KIND: u8>(&self, value: int16x8_t) -> uint16x8_t {
        let value = if KIND == MEAN { vmaxq_s16(vrshlq_s16(value, self.count), vdupq_n_s16(0)) } else { value };
        vreinterpretq_u16_s16(vminq_s16(value, self.max))
    }

    /// Sixteen numbers to row `r` from column `c`.
    ///
    /// # Safety
    /// The row and the columns must lie in the block that `Out` was created for.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn put16<const KIND: u8>(&self, r: usize, c: usize, low: int16x8_t, high: int16x8_t) {
        debug_assert!(r < self.h && c + 16 <= self.w);
        // SAFETY: the caller's promise; `Out` has checked that the block fits.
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
                // With eight bits post is four, checked in `block`.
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

    /// Like `put16` for `N` numbers: eight, four or two.
    ///
    /// # Safety
    /// Like `put16`.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn put<const KIND: u8, const N: usize>(&self, r: usize, c: usize, value: int16x8_t) {
        debug_assert!(r < self.h && c + N <= self.w);
        // SAFETY: the caller's promise; `Out` has checked that the block fits.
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

    /// Like `put` for blocks that are four or two wide.
    ///
    /// # Safety
    /// The row must lie in the block.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn put_4_or_2<const KIND: u8>(&self, r: usize, value: int16x8_t) {
        // SAFETY: the caller's promise.
        unsafe { if self.w == 4 { self.put::<KIND, 4>(r, 0, value) } else { self.put::<KIND, 2>(r, 0, value) } }
    }

    /// Sixteen finished eight-bit pixels.
    ///
    /// # Safety
    /// Like `put16`, and `P` must be a byte.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn bytes16(&self, r: usize, c: usize, value: uint8x16_t) {
        debug_assert!(P::BYTES == 1 && r < self.h && c + 16 <= self.w);
        // SAFETY: the caller's promise; `Out` has checked that the block fits.
        unsafe { vst1q_u8(self.pixels.add(r * self.stride + c).cast(), value) }
    }
}

/// The first `N` 16-bit numbers.
///
/// # Safety
/// It must be possible to write `N` numbers from `to`.
#[target_feature(enable = "neon")]
#[inline]
unsafe fn store<const N: usize>(to: *mut i16, value: int16x8_t) {
    // SAFETY: the caller's promise.
    unsafe {
        match N {
            8 => vst1q_s16(to, value),
            4 => vst1_s16(to, vget_low_s16(value)),
            _ => to.cast::<u32>().write_unaligned(vgetq_lane_u32::<0>(vreinterpretq_u32_s16(value))),
        }
    }
}

/// The first `N` bytes.
///
/// # Safety
/// It must be possible to write `N` bytes from `to`.
#[target_feature(enable = "neon")]
#[inline]
unsafe fn store_bytes<const N: usize>(to: *mut u8, value: uint8x8_t) {
    // SAFETY: the caller's promise.
    unsafe {
        match N {
            8 => vst1_u8(to, value),
            4 => to.cast::<u32>().write_unaligned(vget_lane_u32::<0>(vreinterpret_u32_u8(value))),
            _ => to.cast::<u16>().write_unaligned(vget_lane_u16::<0>(vreinterpret_u16_u8(value))),
        }
    }
}

/// The source: the corner of what is read and the distance between the rows, in bytes.
#[derive(Clone, Copy)]
struct From {
    at: *const u8,
    stride: usize,
    /// Only for debug_assert: what `block` has checked, in bytes and rows.
    row: usize,
    rows: usize,
}

impl From {
    /// Pointer to byte `c` in row `r`, where `len` bytes are to be read.
    ///
    /// # Safety
    /// What is read must lie in the block that `block` has checked.
    #[inline(always)]
    unsafe fn at(&self, r: usize, c: usize, len: usize) -> *const u8 {
        debug_assert!(r < self.rows && c + len <= self.row);
        // SAFETY: the caller's promise.
        unsafe { self.at.add(r * self.stride + c) }
    }

    /// Eight bytes, minus 128.
    ///
    /// # Safety
    /// Like `at`, for eight bytes.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn b8(&self, r: usize, c: usize) -> int8x8_t {
        // SAFETY: the caller's promise.
        unsafe { vreinterpret_s8_u8(veor_u8(vld1_u8(self.at(r, c, 8)), vdup_n_u8(128))) }
    }

    /// Like `b8`, in the lower half of a full register.
    ///
    /// # Safety
    /// Like `b8`.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn b8_wide(&self, r: usize, c: usize) -> int8x16_t {
        // SAFETY: the caller's promise.
        let value = unsafe { vcombine_u8(vld1_u8(self.at(r, c, 8)), vdup_n_u8(0)) };
        vreinterpretq_s8_u8(veorq_u8(value, vdupq_n_u8(128)))
    }

    /// Four bytes minus 128, in the lower half.
    ///
    /// # Safety
    /// Like `at`, for four bytes.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn b4(&self, r: usize) -> int8x8_t {
        // SAFETY: the caller's promise.
        let value = unsafe { vreinterpret_u8_u32(vld1_dup_u32(self.at(r, 0, 4).cast())) };
        vreinterpret_s8_u8(veor_u8(value, vdup_n_u8(128)))
    }

    /// Sixteen bytes, minus 128.
    ///
    /// # Safety
    /// Like `at`, for sixteen bytes.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn b16(&self, r: usize, c: usize) -> int8x16_t {
        // SAFETY: the caller's promise.
        unsafe { vreinterpretq_s8_u8(veorq_u8(vld1q_u8(self.at(r, c, 16)), vdupq_n_u8(128))) }
    }

    /// Eight 16-bit pixels from pixel `c`.
    ///
    /// # Safety
    /// Like `at`, for sixteen bytes.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn w8(&self, r: usize, c: usize) -> int16x8_t {
        // SAFETY: the caller's promise.
        unsafe { vld1q_s16(self.at(r, 2 * c, 16).cast()) }
    }

    /// Four 16-bit pixels.
    ///
    /// # Safety
    /// Like `at`, for eight bytes.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn w4(&self, r: usize) -> int16x4_t {
        // SAFETY: the caller's promise.
        unsafe { vld1_s16(self.at(r, 0, 8).cast()) }
    }
}

/// The middle `2 * N` taps halved, one in each register, and what the
/// sum must start from: `add`, plus 128 times the sum of the taps, which
/// puts back what is missing in the pixels.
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

/// The middle `2 * N` taps in full, in one register.
#[target_feature(enable = "neon")]
#[inline]
fn word_taps<const N: usize>(taps: &[i16; 8]) -> int16x8_t {
    let mut middle = [0i16; 8];
    middle[..2 * N].copy_from_slice(&taps[4 - N..4 + N]);
    // SAFETY: the array is eight numbers.
    unsafe { vld1q_s16(middle.as_ptr()) }
}

/// The rounding of a 32-bit sum.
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

/// The steps that round a 32-bit sum. The shift is almost always one of
/// four; it is then a constant and fits in the same instruction that narrows the
/// numbers. OTHER is another shift, from `Round`: 12 bits, and inter-intra and
/// OBMC to the working memory.
const OTHER: u8 = 0;
/// After the horizontal step: 3.
const FIRST: u8 = 1;
/// After both: 11 to the picture, otherwise 7.
const BOTH: u8 = 2;
/// Only one step with the other included: 7 to the picture, otherwise 3.
const SINGLE: u8 = 3;

/// Eight 32-bit sums, where `round.add` is already included, shifted and narrowed.
/// To the picture (KIND = PIXELS) the numbers become at least zero, except after FIRST.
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

/// Four sums, in the lower half.
#[target_feature(enable = "neon")]
#[inline]
fn narrow4<const KIND: u8, const STEP: u8>(sum: int32x4_t, round: Round) -> int16x8_t {
    narrow::<KIND, STEP>(sum, sum, round)
}

/// Horizontally over sixteen bytes from `a`, with the next eight in the lower half of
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

/// Eight outputs from sixteen bytes.
#[target_feature(enable = "neon")]
#[inline]
fn across_bytes8<const N: usize>(a: int8x16_t, taps: &ByteTaps) -> int16x8_t {
    let mut sum = taps.start;
    each_tap!(N, K => {
        sum = vmlal_s8(sum, vget_low_s8(vextq_s8::<K>(a, a)), vget_low_s8(taps.taps[K as usize]));
    });
    sum
}

/// Four outputs from eight bytes, with four taps.
#[target_feature(enable = "neon")]
#[inline]
fn across_bytes4(a: int8x8_t, taps: &ByteTaps) -> int16x8_t {
    let mut sum = taps.start;
    each_tap!(2, K => {
        sum = vmlal_s8(sum, vext_s8::<K>(a, a), vget_low_s8(taps.taps[K as usize]));
    });
    sum
}

/// Eight outputs from sixteen 16-bit pixels.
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

/// Four outputs from eight 16-bit pixels, with four taps.
#[target_feature(enable = "neon")]
#[inline]
fn across_words4(a: int16x8_t, taps: int16x8_t, round: Round) -> int32x4_t {
    let mut sum = round.add;
    each_tap!(2, K => {
        sum = vmlal_laneq_s16::<K>(sum, vget_low_s16(vextq_s16::<K>(a, a)), taps);
    });
    sum
}

/// Vertically over eight columns: `rows` are the rows the filter covers.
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

/// The same for four columns.
#[target_feature(enable = "neon")]
#[inline]
fn down4<const N: usize>(rows: impl Fn(usize) -> int16x4_t, taps: int16x8_t, round: Round) -> int32x4_t {
    let mut sum = round.add;
    each_tap!(N, K => {
        sum = vmlal_laneq_s16::<K>(sum, rows(K as usize), taps);
    });
    sum
}

/// Goes vertically through a strip: `line(r)` gives row `r` of what the filter
/// reads, once each, and `emit(r, window)` gets the `2 * V` rows for row
/// `r` out.
#[inline(always)]
fn slide<T: Copy, const V: usize>(h: usize, line: impl Fn(usize) -> T, mut emit: impl FnMut(usize, &[T; 8])) {
    // Written out row by row: as loops the moves become copies in memory, and
    // then every load waits for the store before it.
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

/// Both filters. `FAST` means that the shifts are the usual ones, see `narrow`.
///
/// # Safety
/// `from` must hold `h + 2 * V - 1` rows of `reads` pixels, and the block in
/// `put` must be the one that `block` has checked.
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
    // SAFETY (the whole function): the reads stay within `reads` pixels
    // in `h + 2 * V - 1` rows, and the writes within the block.
    unsafe {
        if P::BYTES == 1 {
            // Halved taps: ( 2 * s + 4 ) >> 3 is ( s + 2 ) >> 2.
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

/// The last step for bytes that are filtered in one direction only, from a halved
/// 16-bit sum: the shift is 6 to the picture and 2 when `FAST` holds, otherwise
/// `count`. `add` is already included.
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
    /// Like `Put::put16`.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn put16<P: Pixel, const KIND: u8, const FAST: bool>(self, put: &Put<P>, r: usize, c: usize, (low, high): (int16x8_t, int16x8_t)) {
        // SAFETY: the caller's promise.
        unsafe {
            if KIND == PIXELS {
                put.bytes16(r, c, vqshrun_high_n_s16::<6>(vqshrun_n_s16::<6>(low), high));
            } else {
                put.put16::<KIND>(r, c, self.words::<FAST>(low), self.words::<FAST>(high));
            }
        }
    }

    /// Eight numbers, or as many as the block is wide.
    ///
    /// # Safety
    /// Like `Put::put`.
    #[target_feature(enable = "neon")]
    #[inline]
    unsafe fn put<P: Pixel, const KIND: u8, const FAST: bool>(self, put: &Put<P>, r: usize, sum: int16x8_t) {
        let value = if KIND == PIXELS { vshrq_n_s16::<6>(sum) } else { self.words::<FAST>(sum) };
        // SAFETY: the caller's promise.
        unsafe { if put.w == 8 { put.put::<KIND, 8>(r, 0, value) } else { put.put_4_or_2::<KIND>(r, value) } }
    }
}

/// Horizontal only. The rounding is that of the two steps in one: `round` for 16-bit
/// pixels, `add` and `single` for bytes.
///
/// # Safety
/// `from` must hold `h` rows of `reads` pixels.
#[target_feature(enable = "neon")]
unsafe fn only_across<P: Pixel, const KIND: u8, const H: usize, const FAST: bool>(
    from: From,
    filter: &[i16; 8],
    round: Round,
    (add, single): (i16, Single),
    put: &Put<P>,
) {
    let (w, h) = (put.w, put.h);
    // SAFETY (the whole function): the reads stay within `reads` pixels
    // in `h` rows and the writes within the block.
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

/// Vertical only, straight from the plane.
///
/// # Safety
/// Like `both_ways`.
#[target_feature(enable = "neon")]
unsafe fn only_down<P: Pixel, const KIND: u8, const V: usize, const FAST: bool>(
    from: From,
    filter: &[i16; 8],
    round: Round,
    (add, single): (i16, Single),
    put: &Put<P>,
) {
    let (w, h) = (put.w, put.h);
    // SAFETY (the whole function): as in `both_ways`.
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

/// The block at whole pixels: the pixel times 1 << post, minus bias.
///
/// # Safety
/// `from` must hold `h` rows of `reads` pixels.
#[target_feature(enable = "neon")]
unsafe fn whole<P: Pixel, const KIND: u8>(from: From, post: u32, put: &Put<P>) {
    let count = vdupq_n_s16(post as i16);
    let scale = |value: int16x8_t| vsubq_s16(vshlq_s16(value, count), put.bias);
    let w = put.w;
    for r in 0..put.h {
        // SAFETY: the reads stay within the row and the writes within the block.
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

/// The block with the corner (x, y) in `src`, `out.w` by `out.h` pixels, where
/// the dimensions are powers of two from 2 to 128. `filters` are the taps horizontally
/// and vertically and `pairs` how many pairs of them are not zero in that
/// direction: 2, 3 or 4, or 0 when the position is a whole pixel. A block that is
/// at most four wide always has 2 horizontally.
///
/// What is read is rows y + 1 - pairs.1 to y + h + pairs.1 - 1 and
/// `reads` pixels from x + 1 - pairs.0; it must lie in the plane. The pixels
/// must be within the bit depth.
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
    // The picture gets its pixels finished by the two shifts, and the average has
    // at least one step left: four with eight bits.
    assert!(match KIND {
        PIXELS => rnd.post == 0,
        MEAN => rnd.post >= 1 && (P::BYTES == 2 || rnd.post == 4),
        _ => true,
    });
    let before = |at: usize, n: usize| (at + usize::from(n > 0)).checked_sub(n);
    let (Some(left), Some(top)) = (before(x, nx), before(y, ny)) else { panic!("the tile starts outside the plane") };
    let cols = reads(P::BYTES, w, nx);
    let rows = if ny == 0 { h } else { h + 2 * ny - 1 };
    assert!(left + cols <= src.width() && top + rows <= src.height());
    let from = From { at: src.ptr(left, top).cast(), stride: src.stride() * P::BYTES, row: cols * P::BYTES, rows };
    let bias = out.bias;
    let put = Put::new(&out, rnd.post);
    // The second step multiplies by 128 when the position is a whole pixel in that direction.
    let left_over = rnd.round1 - 7;
    let shift = rnd.round0 + left_over;
    let round = |add: i32| Round::new(add - (bias << shift), shift);
    // Bytes are computed with halved taps, and the shift is then one less.
    let single = |add: i32| ((add / 2) as i16, Single { count: vdupq_n_s16(1 - shift as i16), bias: put.bias });
    // Eight bits to the picture always has the usual shifts.
    let always = P::BYTES == 1 && KIND != WORDS;
    let fast = if KIND == PIXELS { shift == 7 } else { shift == 3 };
    assert!(fast || !always);
    // SAFETY (all calls): the block that is read is checked above, and the one written
    // when `out` was created.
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
                // Round2( Round2( s, round0 ), the rest ) in a single shift.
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
