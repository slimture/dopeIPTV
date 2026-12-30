//! Motion in eight bits with NEON, from the reference picture straight to the picture.
//!
//! The kernels in `mc.rs` are the same for all processors: they store each prediction in
//! sixteen bits and weight them together afterwards. NEON can do more than that. Bytes are
//! multiplied and added to a sixteen-bit value in a single instruction, and the sum can be
//! rounded, shifted and clipped to a byte in one more. So the filter and the last step are done
//! here in one go. The only things stored in between are the first of two predictions, and the
//! rows between two filters.
//!
//! Vertically the filter's rows stay in the registers, and each row is read only once. That
//! matters most on small processors.
use super::mc::{LIFT, PRED};
use std::arch::aarch64::*;
use std::array::from_fn;

/// A block from a reference picture and the filters it goes through.
pub(super) struct Block<'a, const N: usize> {
    pub source: &'a [u8],
    /// The top left pixel among those read, including the filter margins.
    pub at: usize,
    pub stride: usize,
    pub w: usize,
    pub h: usize,
    pub across: Option<&'a [i8; N]>,
    pub down: Option<&'a [i8; N]>,
}

/// Where the prediction goes in the picture: the rows from the block's first.
pub(super) struct Spot<'a> {
    pub rows: &'a mut [u8],
    pub stride: usize,
    pub x: usize,
}

/// A kind of filter: which coefficients subtract, and which one is always zero. `FIRST` adds.
trait Taps: Copy {
    const MINUS: [bool; 8];
    const FIRST: usize;
    const NOTHING: usize;
}

/// (8-224) onwards: quarter, half and three-quarter pixels in luma. The signs are the same, but
/// the quarter lacks the last one and the three-quarter the first.
#[derive(Clone, Copy)]
struct Luma<const NOTHING: usize>;
type Quarter = Luma<7>;
type Middle = Luma<8>;
type Late = Luma<0>;
/// All chroma filters.
#[derive(Clone, Copy)]
struct Colour;

impl<const NOTHING: usize> Taps for Luma<NOTHING> {
    const MINUS: [bool; 8] = [true, false, true, false, false, true, false, true];
    const FIRST: usize = 3;
    const NOTHING: usize = NOTHING;
}
impl Taps for Colour {
    const MINUS: [bool; 8] = [true, false, false, true, false, false, false, false];
    const FIRST: usize = 1;
    const NOTHING: usize = 8;
}

/// `$each` for every coefficient after the first, except the one that is zero. Written out,
/// because the compiler does not unroll loops over this many registers.
macro_rules! taps {
    ($T:ident, $N:ident, |$k:ident| $each:block) => {
        taps!(@ $T, $N, $k, $each, 0 1 2 3 4 5 6 7)
    };
    (@ $T:ident, $N:ident, $k:ident, $each:block, $($at:literal)*) => { $(
        if $at < $N && $at != $T::FIRST && $at != $T::NOTHING {
            #[allow(non_upper_case_globals)]
            const $k: usize = $at;
            $each
        }
    )* };
}

/// `$at` at eight positions in a row.
macro_rules! eight_of {
    (|$k:ident| $at:expr) => {
        eight_of!(@ $k, $at, 0 1 2 3 4 5 6 7)
    };
    (@ $k:ident, $at:expr, $($number:literal)*) => { [$({
        #[allow(non_upper_case_globals)]
        const $k: usize = $number;
        $at
    }),*] };
}

/// The upper half of two registers multiplied, and added to or subtracted from a sum. Written
/// in the kernel's own words each row becomes two instructions: the compiler hoists the upper
/// half of the coefficient out of the loop, and must then move down the row's half separately.
macro_rules! upper {
    ($name:literal, $sum:ident, $row:expr, $by:expr) => {
        std::arch::asm!(
            concat!($name, " {0:v}.8h, {1:v}.16b, {2:v}.16b"),
            inout(vreg) $sum, in(vreg) $row, in(vreg) $by,
            options(pure, nomem, nostack, preserves_flags)
        )
    };
}

/// The sum for sixteen pixels, two times eight values. They fit: at most 22,440 and at least
/// -6,120. There are always eight rows, but the chroma filters read only the first four.
#[inline(always)]
unsafe fn sixteen<T: Taps, const N: usize>(rows: [uint8x16_t; 8], by: &[uint8x16_t; 8]) -> [int16x8_t; 2] {
    // SAFETY: all aarch64 processors have NEON.
    unsafe {
        let mut low = vmull_u8(vget_low_u8(rows[T::FIRST]), vget_low_u8(by[T::FIRST]));
        let mut high: uint16x8_t;
        std::arch::asm!(
            "umull2 {0:v}.8h, {1:v}.16b, {2:v}.16b",
            lateout(vreg) high, in(vreg) rows[T::FIRST], in(vreg) by[T::FIRST],
            options(pure, nomem, nostack, preserves_flags)
        );
        taps!(T, N, |K| {
            let (row, by) = (rows[K], by[K]);
            if T::MINUS[K] {
                low = vmlsl_u8(low, vget_low_u8(row), vget_low_u8(by));
                upper!("umlsl2", high, row, by);
            } else {
                low = vmlal_u8(low, vget_low_u8(row), vget_low_u8(by));
                upper!("umlal2", high, row, by);
            }
        });
        [vreinterpretq_s16_u16(low), vreinterpretq_s16_u16(high)]
    }
}

/// The same for eight pixels.
#[inline(always)]
unsafe fn eight<T: Taps, const N: usize>(rows: [uint8x8_t; 8], by: &[uint8x16_t; 8]) -> int16x8_t {
    // SAFETY: all aarch64 processors have NEON.
    unsafe {
        let mut sum = vmull_u8(rows[T::FIRST], vget_low_u8(by[T::FIRST]));
        taps!(T, N, |K| {
            let by = vget_low_u8(by[K]);
            sum = if T::MINUS[K] { vmlsl_u8(sum, rows[K], by) } else { vmlal_u8(sum, rows[K], by) };
        });
        vreinterpretq_s16_u16(sum)
    }
}

/// The magnitudes of the filter, one in each register.
#[inline(always)]
unsafe fn sizes<const N: usize>(taps: &[i8; N]) -> [uint8x16_t; 8] {
    // SAFETY: all aarch64 processors have NEON.
    unsafe { eight_of!(|K| vdupq_n_u8(taps[K % N].unsigned_abs())) }
}

/// The filter over rows already filtered horizontally: eight 32-bit values, or only the first
/// four with `HALF`. The kernel's own words here too: the rows are used in several rounds, and
/// then the compiler widens them separately in advance. That gives more instructions and takes
/// twice as many registers.
#[inline(always)]
unsafe fn words<T: Taps, const N: usize, const HALF: bool>(rows: [int16x8_t; 8], by: int16x8_t, start: int32x4_t) -> [int32x4_t; 2] {
    // SAFETY: all aarch64 processors have NEON.
    unsafe {
        let (mut low, mut high) = (start, start);
        macro_rules! add {
            ($($k:literal)*) => { $(
                if $k < N && $k != T::NOTHING {
                    let row = rows[$k];
                    std::arch::asm!(
                        concat!("smlal {0:v}.4s, {1:v}.4h, {2:v}.h[", $k, "]"),
                        inout(vreg) low, in(vreg) row, in(vreg_low16) by,
                        options(pure, nomem, nostack, preserves_flags)
                    );
                    if !HALF {
                        std::arch::asm!(
                            concat!("smlal2 {0:v}.4s, {1:v}.8h, {2:v}.h[", $k, "]"),
                            inout(vreg) high, in(vreg) row, in(vreg_low16) by,
                            options(pure, nomem, nostack, preserves_flags)
                        );
                    }
                }
            )* };
        }
        add!(0 1 2 3 4 5 6 7);
        [low, high]
    }
}

/// Where the values end up. They are the filter's sums: 14 bits with sign. `at` is the position
/// in the row, and `below` moves one row down.
trait Goal: Copy {
    /// Before the shift in `long`.
    const START: i32;
    unsafe fn sixteen(self, x: usize, value: [int16x8_t; 2]);
    unsafe fn eight(self, x: usize, value: int16x8_t);
    /// Fewer than eight pixels.
    unsafe fn part(self, x: usize, value: int16x8_t, count: usize);
    /// From the sums in `words`, which are to be shifted six steps.
    unsafe fn long(self, x: usize, sum: [int32x4_t; 2]);
    unsafe fn long_part(self, x: usize, sum: [int32x4_t; 2], count: usize);
    unsafe fn below(self) -> Self;
}

/// The prediction is stored. After two filters it fits only minus `LIFT`.
#[derive(Clone, Copy)]
struct Keep(*mut i16);

impl Goal for Keep {
    const START: i32 = -((LIFT as i32) << 6);
    #[inline(always)]
    unsafe fn sixteen(self, x: usize, [a, b]: [int16x8_t; 2]) {
        // SAFETY: guaranteed by the caller. This holds for the whole block.
        unsafe {
            vst1q_s16(self.0.add(x), a);
            vst1q_s16(self.0.add(x + 8), b);
        }
    }
    #[inline(always)]
    unsafe fn eight(self, x: usize, value: int16x8_t) {
        // SAFETY: as above.
        unsafe { vst1q_s16(self.0.add(x), value) }
    }
    #[inline(always)]
    unsafe fn part(self, x: usize, value: int16x8_t, _: usize) {
        // SAFETY: as above. The row holds multiples of eight.
        unsafe { self.eight(x, value) }
    }
    #[inline(always)]
    unsafe fn long(self, x: usize, [a, b]: [int32x4_t; 2]) {
        // SAFETY: as above.
        unsafe { self.eight(x, vshrn_high_n_s32::<6>(vshrn_n_s32::<6>(a), b)) }
    }
    #[inline(always)]
    unsafe fn long_part(self, x: usize, sum: [int32x4_t; 2], _: usize) {
        // SAFETY: as above.
        unsafe { self.long(x, sum) }
    }
    #[inline(always)]
    unsafe fn below(self) -> Self {
        // SAFETY: as above.
        Self(unsafe { self.0.add(PRED) })
    }
}

/// Writes `count` bytes, one to seven.
#[inline(always)]
unsafe fn few(to: *mut u8, value: uint8x8_t, count: usize) {
    // SAFETY: guaranteed by the caller.
    unsafe {
        let mut bits = vget_lane_u64::<0>(vreinterpret_u64_u8(value));
        let mut to = to;
        if count & 4 != 0 {
            to.cast::<u32>().write_unaligned(bits as u32);
            bits >>= 32;
            to = to.add(4);
        }
        if count & 2 != 0 {
            to.cast::<u16>().write_unaligned(bits as u16);
            bits >>= 16;
            to = to.add(2);
        }
        if count & 1 != 0 {
            *to = bits as u8;
        }
    }
}

/// One list (8-262): straight to the picture.
#[derive(Clone, Copy)]
struct One {
    to: *mut u8,
    stride: usize,
}

impl Goal for One {
    const START: i32 = 0;
    #[inline(always)]
    unsafe fn sixteen(self, x: usize, [a, b]: [int16x8_t; 2]) {
        // SAFETY: guaranteed by the caller.
        unsafe { vst1q_u8(self.to.add(x), vqrshrun_high_n_s16::<6>(vqrshrun_n_s16::<6>(a), b)) }
    }
    #[inline(always)]
    unsafe fn eight(self, x: usize, value: int16x8_t) {
        // SAFETY: as above.
        unsafe { vst1_u8(self.to.add(x), vqrshrun_n_s16::<6>(value)) }
    }
    #[inline(always)]
    unsafe fn part(self, x: usize, value: int16x8_t, count: usize) {
        // SAFETY: as above.
        unsafe { few(self.to.add(x), vqrshrun_n_s16::<6>(value), count) }
    }
    // The two shifts by six become one by twelve: the first rounds down.
    #[inline(always)]
    unsafe fn long(self, x: usize, [a, b]: [int32x4_t; 2]) {
        // SAFETY: as above.
        unsafe { vst1_u8(self.to.add(x), vqmovn_u16(vqrshrun_high_n_s32::<12>(vqrshrun_n_s32::<12>(a), b))) }
    }
    #[inline(always)]
    unsafe fn long_part(self, x: usize, [a, b]: [int32x4_t; 2], count: usize) {
        // SAFETY: as above.
        unsafe {
            let low = vqrshrun_n_s32::<12>(a);
            let both = if count <= 4 { vcombine_u16(low, low) } else { vqrshrun_high_n_s32::<12>(low, b) };
            few(self.to.add(x), vqmovn_u16(both), count);
        }
    }
    #[inline(always)]
    unsafe fn below(self) -> Self {
        // SAFETY: as above. There is no going down from the last row, but the address is not used
        // then.
        Self { to: self.to.wrapping_add(self.stride), ..self }
    }
}

/// One list with weight and offset (8-265).
#[derive(Clone, Copy)]
struct Weighed {
    to: *mut u8,
    stride: usize,
    by: int16x4_t,
    /// The rounding and the offset before the shift, and the same with the subtraction that must be
    /// added back after two filters.
    round: int32x4_t,
    lifted: int32x4_t,
    /// The shift down, as a negative number.
    shift: int32x4_t,
}

impl Weighed {
    #[inline(always)]
    unsafe fn weigh(self, value: int16x8_t, round: int32x4_t) -> int16x8_t {
        // SAFETY: all aarch64 processors have NEON.
        unsafe {
            let low = vshlq_s32(vmlal_lane_s16::<0>(round, vget_low_s16(value), self.by), self.shift);
            let high = vshlq_s32(vmlal_high_lane_s16::<0>(round, value, self.by), self.shift);
            vqmovn_high_s32(vqmovn_s32(low), high)
        }
    }
}

impl Goal for Weighed {
    const START: i32 = Keep::START;
    #[inline(always)]
    unsafe fn sixteen(self, x: usize, [a, b]: [int16x8_t; 2]) {
        // SAFETY: guaranteed by the caller.
        unsafe { vst1q_u8(self.to.add(x), vqmovun_high_s16(vqmovun_s16(self.weigh(a, self.round)), self.weigh(b, self.round))) }
    }
    #[inline(always)]
    unsafe fn eight(self, x: usize, value: int16x8_t) {
        // SAFETY: as above.
        unsafe { vst1_u8(self.to.add(x), vqmovun_s16(self.weigh(value, self.round))) }
    }
    #[inline(always)]
    unsafe fn part(self, x: usize, value: int16x8_t, count: usize) {
        // SAFETY: as above.
        unsafe { few(self.to.add(x), vqmovun_s16(self.weigh(value, self.round)), count) }
    }
    #[inline(always)]
    unsafe fn long(self, x: usize, [a, b]: [int32x4_t; 2]) {
        // SAFETY: as above.
        unsafe { vst1_u8(self.to.add(x), vqmovun_s16(self.weigh(vshrn_high_n_s32::<6>(vshrn_n_s32::<6>(a), b), self.lifted))) }
    }
    #[inline(always)]
    unsafe fn long_part(self, x: usize, [a, b]: [int32x4_t; 2], count: usize) {
        // SAFETY: as above.
        unsafe { few(self.to.add(x), vqmovun_s16(self.weigh(vshrn_high_n_s32::<6>(vshrn_n_s32::<6>(a), b), self.lifted)), count) }
    }
    #[inline(always)]
    unsafe fn below(self) -> Self {
        // SAFETY: as in `One`.
        Self { to: self.to.wrapping_add(self.stride), ..self }
    }
}

/// Two lists (8-264): the average of the prediction and the one `Keep` stored. `lift` is the
/// subtractions to add back, if `LIFTED`.
#[derive(Clone, Copy)]
struct Two<const LIFTED: bool> {
    to: *mut u8,
    stride: usize,
    first: *const i16,
    lift: int16x8_t,
}

impl<const LIFTED: bool> Two<LIFTED> {
    /// If the sum hits the ceiling it still ends up above 255 after the shift.
    #[inline(always)]
    unsafe fn sum(self, x: usize, value: int16x8_t) -> int16x8_t {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let sum = vqaddq_s16(value, vld1q_s16(self.first.add(x)));
            if LIFTED { vqaddq_s16(sum, self.lift) } else { sum }
        }
    }
}

impl<const LIFTED: bool> Goal for Two<LIFTED> {
    const START: i32 = Keep::START;
    #[inline(always)]
    unsafe fn sixteen(self, x: usize, [a, b]: [int16x8_t; 2]) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let (a, b) = (self.sum(x, a), self.sum(x + 8, b));
            vst1q_u8(self.to.add(x), vqrshrun_high_n_s16::<7>(vqrshrun_n_s16::<7>(a), b));
        }
    }
    #[inline(always)]
    unsafe fn eight(self, x: usize, value: int16x8_t) {
        // SAFETY: as above.
        unsafe { vst1_u8(self.to.add(x), vqrshrun_n_s16::<7>(self.sum(x, value))) }
    }
    #[inline(always)]
    unsafe fn part(self, x: usize, value: int16x8_t, count: usize) {
        // SAFETY: as above. The row in `first` has multiples of eight.
        unsafe { few(self.to.add(x), vqrshrun_n_s16::<7>(self.sum(x, value)), count) }
    }
    #[inline(always)]
    unsafe fn long(self, x: usize, [a, b]: [int32x4_t; 2]) {
        // SAFETY: as above.
        unsafe { self.eight(x, vshrn_high_n_s32::<6>(vshrn_n_s32::<6>(a), b)) }
    }
    #[inline(always)]
    unsafe fn long_part(self, x: usize, [a, b]: [int32x4_t; 2], count: usize) {
        // SAFETY: as above.
        unsafe { self.part(x, vshrn_high_n_s32::<6>(vshrn_n_s32::<6>(a), b), count) }
    }
    #[inline(always)]
    unsafe fn below(self) -> Self {
        // SAFETY: as in `One`.
        Self { to: self.to.wrapping_add(self.stride), first: self.first.wrapping_add(PRED), ..self }
    }
}

/// Whole pixels, up to 14 bits.
#[inline(always)]
unsafe fn whole<G: Goal>(from: *const u8, stride: usize, w: usize, h: usize, goal: G) {
    let (mut from, mut goal) = (from, goal);
    for _ in 0..h {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let mut x = 0;
            while x + 16 <= w {
                let dots = vld1q_u8(from.add(x));
                goal.sixteen(x, [vshll_n_u8::<6>(vget_low_u8(dots)), vshll_high_n_u8::<6>(dots)].map(|v| vreinterpretq_s16_u16(v)));
                x += 16;
            }
            if x < w {
                let value = |x: usize| vreinterpretq_s16_u16(vshll_n_u8::<6>(vld1_u8(from.add(x))));
                if x + 8 <= w {
                    goal.eight(x, value(x));
                    x += 8;
                }
                if x < w {
                    goal.part(x, value(x), w - x);
                }
            }
            (from, goal) = (from.wrapping_add(stride), goal.below());
        }
    }
}

#[inline(always)]
unsafe fn across<T: Taps, G: Goal, const N: usize>(from: *const u8, stride: usize, w: usize, h: usize, taps: &[i8; N], goal: G) {
    let (mut from, mut goal) = (from, goal);
    // SAFETY: guaranteed by the caller: the row has `N - 1` more pixels after the multiples of
    // eight.
    unsafe {
        let by = sizes(taps);
        for _ in 0..h {
            let mut x = 0;
            while x + 16 <= w {
                goal.sixteen(x, sixteen::<T, N>(eight_of!(|K| vld1q_u8(from.add(x + K % N))), &by));
                x += 16;
            }
            if x < w {
                let value = |x: usize| eight::<T, N>(eight_of!(|K| vld1_u8(from.add(x + K % N))), &by);
                if x + 8 <= w {
                    goal.eight(x, value(x));
                    x += 8;
                }
                if x < w {
                    goal.part(x, value(x), w - x);
                }
            }
            (from, goal) = (from.wrapping_add(stride), goal.below());
        }
    }
}

/// Goes `h` rows down a column. The filter's rows lie in `N` registers, and after `N` rows they
/// are back in the same place. That is why the eight steps are written out: nothing has to be
/// moved between the registers.
#[inline(always)]
unsafe fn slide<S, R: Copy, G: Goal, const N: usize>(
    from: *const S,
    stride: usize,
    h: usize,
    goal: G,
    read: impl Fn(*const S) -> R,
    each: impl Fn([R; 8], G),
) {
    let (mut from, mut goal, mut left) = (from, goal, h);
    // SAFETY: guaranteed by the caller: `h + N - 1` rows can be read.
    unsafe {
        let mut window = eight_of!(|K| read(from.add(K.min(N - 2) * stride)));
        from = from.add((N - 1) * stride);
        macro_rules! turn {
            ($($s:literal)*) => { $(
                // The chroma filters are back after four steps, and then do two rounds.
                window[($s + N - 1) % N] = read(from);
                each(eight_of!(|K| window[($s + K) % N]), goal);
                left -= 1;
                if left == 0 {
                    return;
                }
                (from, goal) = (from.add(stride), goal.below());
            )* };
        }
        loop {
            turn!(0 1 2 3 4 5 6 7);
        }
    }
}

#[inline(always)]
unsafe fn down<T: Taps, G: Goal, const N: usize>(from: *const u8, stride: usize, w: usize, h: usize, taps: &[i8; N], goal: G) {
    // SAFETY: guaranteed by the caller: there are `N - 1` more rows, and the rows have multiples
    // of eight.
    unsafe {
        let by = sizes(taps);
        let mut x = 0;
        while x + 16 <= w {
            slide::<_, _, G, N>(from.add(x), stride, h, goal, |at| vld1q_u8(at), |rows, to| to.sixteen(x, sixteen::<T, N>(rows, &by)));
            x += 16;
        }
        if x + 8 <= w {
            slide::<_, _, G, N>(from.add(x), stride, h, goal, |at| vld1_u8(at), |rows, to| to.eight(x, eight::<T, N>(rows, &by)));
            x += 8;
        }
        if x < w {
            slide::<_, _, G, N>(from.add(x), stride, h, goal, |at| vld1_u8(at), |rows, to| to.part(x, eight::<T, N>(rows, &by), w - x));
        }
    }
}

#[inline(always)]
unsafe fn down_words<T: Taps, G: Goal, const N: usize>(from: *const i16, w: usize, h: usize, taps: &[i8; N], goal: G) {
    // SAFETY: guaranteed by the caller: there are `N - 1` more rows, with `PRED` values between
    // the rows and multiples of eight in each.
    unsafe {
        let by: [i16; 8] = from_fn(|k| if k < N { taps[k].into() } else { 0 });
        let (by, start) = (vld1q_s16(by.as_ptr()), vdupq_n_s32(G::START));
        let mut x = 0;
        while x + 8 <= w {
            slide::<_, _, G, N>(from.add(x), PRED, h, goal, |at| vld1q_s16(at), |rows, to| to.long(x, words::<T, N, false>(rows, by, start)));
            x += 8;
        }
        if x < w && w - x <= 4 {
            slide::<_, _, G, N>(from.add(x), PRED, h, goal, |at| vld1q_s16(at), |rows, to| to.long_part(x, words::<T, N, true>(rows, by, start), w - x));
        } else if x < w {
            slide::<_, _, G, N>(from.add(x), PRED, h, goal, |at| vld1q_s16(at), |rows, to| to.long_part(x, words::<T, N, false>(rows, by, start), w - x));
        }
    }
}

/// Gives `$do` the kind of filter the coefficients belong to. In narrow blocks all luma filters
/// take the same path: the jump there cannot be predicted, and costs more than computing with a
/// coefficient that is zero.
macro_rules! sort {
    ($taps:expr, $w:expr, $T:ident, $do:expr) => {{
        // The chroma filter has four coefficients, and the luma filter eight.
        if N == 4 {
            type $T = Colour;
            $do
        } else if $w <= 16 {
            type $T = Middle;
            $do
        } else if $taps[7] == 0 {
            type $T = Quarter;
            $do
        } else if $taps[0] == 0 {
            type $T = Late;
            $do
        } else {
            type $T = Middle;
            $do
        }
    }};
}

/// # Safety
/// `source` is checked by `run`, and `goal` holds the block.
#[inline(always)]
unsafe fn filter<G: Goal, const N: usize>(block: Block<N>, middle: &mut [i16], goal: G) {
    let Block { source, at, stride, w, h, across: along, down: under } = block;
    // SAFETY: guaranteed by the caller.
    unsafe {
        let from = source.as_ptr().add(at);
        match (along, under) {
            (None, None) => whole(from, stride, w, h, goal),
            (Some(taps), None) => sort!(taps, w, T, across::<T, G, N>(from, stride, w, h, taps, goal)),
            (None, Some(taps)) => sort!(taps, w, T, down::<T, G, N>(from, stride, w, h, taps, goal)),
            (Some(taps), Some(under)) => {
                let rows = Keep(middle.as_mut_ptr());
                sort!(taps, w, T, across::<T, Keep, N>(from, stride, w, h + N - 1, taps, rows));
                sort!(under, w, T, down_words::<T, G, N>(middle.as_ptr(), w, h, under, goal));
            }
        }
    }
}

impl<const N: usize> Block<'_, N> {
    /// Everything the kernels read must exist. They read the row in multiples of eight. `middle` is
    /// room for the rows between two filters.
    fn check(&self, middle: &[i16]) {
        let wide = self.w.next_multiple_of(8) + if self.across.is_some() { N - 1 } else { 0 };
        let tall = self.h + if self.down.is_some() { N - 1 } else { 0 };
        assert!((N == 4 || N == 8) && (1..=PRED).contains(&self.w) && (1..=64).contains(&self.h) && self.stride >= wide);
        assert!(self.at + (tall - 1) * self.stride + wide <= self.source.len());
        assert!(middle.len() >= PRED * tall);
    }

    /// The values in this prediction are stored minus `LIFT`.
    fn lifted(&self) -> bool {
        self.across.is_some() && self.down.is_some()
    }
}

impl Spot<'_> {
    fn check(&self, w: usize, h: usize) {
        assert!(self.x + w <= self.stride && (h - 1) * self.stride + self.x + w <= self.rows.len());
    }
}

/// One list without weights.
#[inline(never)]
pub(super) fn one<const N: usize>(block: Block<N>, middle: &mut [i16], spot: Spot) {
    block.check(middle);
    spot.check(block.w, block.h);
    // SAFETY: the bounds are checked above.
    unsafe { filter(block, middle, One { to: spot.rows.as_mut_ptr().add(spot.x), stride: spot.stride }) }
}

/// One list with weight, offset and the shift log2WD.
#[inline(never)]
pub(super) fn weighed<const N: usize>(block: Block<N>, [weight, offset]: [i32; 2], log2: u32, middle: &mut [i16], spot: Spot) {
    block.check(middle);
    spot.check(block.w, block.h);
    assert!(i32::from(weight as i16) == weight && log2 < 31);
    let round = ((1 << log2) >> 1) + (offset << log2);
    // SAFETY: the bounds are checked above.
    unsafe {
        let goal = Weighed {
            to: spot.rows.as_mut_ptr().add(spot.x),
            stride: spot.stride,
            by: vdup_n_s16(weight as i16),
            round: vdupq_n_s32(round),
            lifted: vdupq_n_s32(round + i32::from(LIFT) * weight),
            shift: vdupq_n_s32(-(log2 as i32)),
        };
        filter(block, middle, goal);
    }
}

/// Two lists without weights. The first prediction goes through `keep`.
#[inline(never)]
pub(super) fn two<const N: usize>(first: Block<N>, second: Block<N>, keep: &mut [i16], middle: &mut [i16], spot: Spot) {
    first.check(middle);
    second.check(middle);
    assert!(first.w == second.w && first.h == second.h && keep.len() >= PRED * first.h);
    spot.check(first.w, first.h);
    let lift = i16::from(first.lifted()) + i16::from(second.lifted());
    // SAFETY: the bounds are checked above.
    unsafe {
        filter(first, middle, Keep(keep.as_mut_ptr()));
        let (to, stride, first, by) = (spot.rows.as_mut_ptr().add(spot.x), spot.stride, keep.as_ptr(), vdupq_n_s16(lift * LIFT));
        if lift == 0 {
            filter(second, middle, Two::<false> { to, stride, first, lift: by });
        } else {
            filter(second, middle, Two::<true> { to, stride, first, lift: by });
        }
    }
}
