//! Rörelsen i åtta bitar med NEON, från referensbilden rakt till bilden.
//!
//! Kärnorna i `mc.rs` är desamma för alla processorer: de sparar varje
//! prediktion i sexton bitar och väger ihop dem efteråt. NEON kan mer än så.
//! Byte gångras och läggs till ett tal om sexton bitar i en enda instruktion,
//! och summan kan rundas av, skiftas och kapas till en byte i en till. Därför
//! görs filtret och det sista steget här på en gång. Det enda som mellanlagras
//! är den första av två prediktioner, och raderna mellan två filter.
//!
//! Lodrätt ligger filtrets rader kvar i registren, och varje rad läses bara
//! en gång. Det betyder mest på små processorer.
use super::mc::{LIFT, PRED};
use std::arch::aarch64::*;
use std::array::from_fn;

/// Ett block ur en referensbild och filtren det ska genom.
pub(super) struct Block<'a, const N: usize> {
    pub source: &'a [u8],
    /// Punkten uppe till vänster bland dem som läses, med filtrens kanter.
    pub at: usize,
    pub stride: usize,
    pub w: usize,
    pub h: usize,
    pub across: Option<&'a [i8; N]>,
    pub down: Option<&'a [i8; N]>,
}

/// Där prediktionen ska hamna i bilden: raderna från blockets första.
pub(super) struct Spot<'a> {
    pub rows: &'a mut [u8],
    pub stride: usize,
    pub x: usize,
}

/// En sorts filter: vilka koefficienter som drar ifrån, och vilken som alltid
/// är noll. `FIRST` lägger till.
trait Taps: Copy {
    const MINUS: [bool; 8];
    const FIRST: usize;
    const NOTHING: usize;
}

/// (8-224) och framåt: kvarts, halv och trekvarts punkt i ljuset. Tecknen är
/// desamma, men kvarten saknar den sista och trekvarten den första.
#[derive(Clone, Copy)]
struct Luma<const NOTHING: usize>;
type Quarter = Luma<7>;
type Middle = Luma<8>;
type Late = Luma<0>;
/// Alla filter i färgen.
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

/// `$each` för varje koefficient efter den första, utom den som är noll.
/// Utskrivet, för kompilatorn rullar inte ut slingor över så här många register.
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

/// `$at` på åtta platser i rad.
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

/// Den övre halvan av två register gångrad, och lagd till eller dragen från en
/// summa. Skrivs med kärnans egna ord blir varje rad två instruktioner:
/// kompilatorn lyfter ut koefficientens övre halva ur slingan, och måste då
/// flytta ner radens för sig.
macro_rules! upper {
    ($name:literal, $sum:ident, $row:expr, $by:expr) => {
        std::arch::asm!(
            concat!($name, " {0:v}.8h, {1:v}.16b, {2:v}.16b"),
            inout(vreg) $sum, in(vreg) $row, in(vreg) $by,
            options(pure, nomem, nostack, preserves_flags)
        )
    };
}

/// Summan för sexton punkter, två gånger åtta tal. De ryms: som mest 22 440
/// och som minst -6 120. Raderna är alltid åtta, men filtren i färgen läser
/// bara de fyra första.
#[inline(always)]
unsafe fn sixteen<T: Taps, const N: usize>(rows: [uint8x16_t; 8], by: &[uint8x16_t; 8]) -> [int16x8_t; 2] {
    // SAFETY: alla processorer med aarch64 har NEON.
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

/// Samma för åtta punkter.
#[inline(always)]
unsafe fn eight<T: Taps, const N: usize>(rows: [uint8x8_t; 8], by: &[uint8x16_t; 8]) -> int16x8_t {
    // SAFETY: alla processorer med aarch64 har NEON.
    unsafe {
        let mut sum = vmull_u8(rows[T::FIRST], vget_low_u8(by[T::FIRST]));
        taps!(T, N, |K| {
            let by = vget_low_u8(by[K]);
            sum = if T::MINUS[K] { vmlsl_u8(sum, rows[K], by) } else { vmlal_u8(sum, rows[K], by) };
        });
        vreinterpretq_s16_u16(sum)
    }
}

/// Filtrets belopp, ett i varje register.
#[inline(always)]
unsafe fn sizes<const N: usize>(taps: &[i8; N]) -> [uint8x16_t; 8] {
    // SAFETY: alla processorer med aarch64 har NEON.
    unsafe { eight_of!(|K| vdupq_n_u8(taps[K % N].unsigned_abs())) }
}

/// Filtret över rader som redan är filtrerade vågrätt: åtta tal om 32 bitar,
/// eller bara de fyra första med `HALF`. Kärnans egna ord även här: raderna
/// används i flera varv, och då breddar kompilatorn dem för sig i förväg. Det
/// ger fler instruktioner och tar dubbelt så många register.
#[inline(always)]
unsafe fn words<T: Taps, const N: usize, const HALF: bool>(rows: [int16x8_t; 8], by: int16x8_t, start: int32x4_t) -> [int32x4_t; 2] {
    // SAFETY: alla processorer med aarch64 har NEON.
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

/// Var talen hamnar. Värdena är filtrets summor: 14 bitar med tecken. `at` är
/// platsen i raden, och `below` går en rad ner.
trait Goal: Copy {
    /// Före skiftet i `long`.
    const START: i32;
    unsafe fn sixteen(self, x: usize, value: [int16x8_t; 2]);
    unsafe fn eight(self, x: usize, value: int16x8_t);
    /// Färre än åtta punkter.
    unsafe fn part(self, x: usize, value: int16x8_t, count: usize);
    /// Från summorna i `words`, som ska skiftas sex steg.
    unsafe fn long(self, x: usize, sum: [int32x4_t; 2]);
    unsafe fn long_part(self, x: usize, sum: [int32x4_t; 2], count: usize);
    unsafe fn below(self) -> Self;
}

/// Prediktionen sparas. Efter två filter ryms den bara minus `LIFT`.
#[derive(Clone, Copy)]
struct Keep(*mut i16);

impl Goal for Keep {
    const START: i32 = -((LIFT as i32) << 6);
    #[inline(always)]
    unsafe fn sixteen(self, x: usize, [a, b]: [int16x8_t; 2]) {
        // SAFETY: lovat av den som anropar. Så är det i hela blocket.
        unsafe {
            vst1q_s16(self.0.add(x), a);
            vst1q_s16(self.0.add(x + 8), b);
        }
    }
    #[inline(always)]
    unsafe fn eight(self, x: usize, value: int16x8_t) {
        // SAFETY: som ovan.
        unsafe { vst1q_s16(self.0.add(x), value) }
    }
    #[inline(always)]
    unsafe fn part(self, x: usize, value: int16x8_t, _: usize) {
        // SAFETY: som ovan. Raden rymmer hela åttor.
        unsafe { self.eight(x, value) }
    }
    #[inline(always)]
    unsafe fn long(self, x: usize, [a, b]: [int32x4_t; 2]) {
        // SAFETY: som ovan.
        unsafe { self.eight(x, vshrn_high_n_s32::<6>(vshrn_n_s32::<6>(a), b)) }
    }
    #[inline(always)]
    unsafe fn long_part(self, x: usize, sum: [int32x4_t; 2], _: usize) {
        // SAFETY: som ovan.
        unsafe { self.long(x, sum) }
    }
    #[inline(always)]
    unsafe fn below(self) -> Self {
        // SAFETY: som ovan.
        Self(unsafe { self.0.add(PRED) })
    }
}

/// Skriver `count` byte, en till sju.
#[inline(always)]
unsafe fn few(to: *mut u8, value: uint8x8_t, count: usize) {
    // SAFETY: lovat av den som anropar.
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

/// En lista (8-262): rakt till bilden.
#[derive(Clone, Copy)]
struct One {
    to: *mut u8,
    stride: usize,
}

impl Goal for One {
    const START: i32 = 0;
    #[inline(always)]
    unsafe fn sixteen(self, x: usize, [a, b]: [int16x8_t; 2]) {
        // SAFETY: lovat av den som anropar.
        unsafe { vst1q_u8(self.to.add(x), vqrshrun_high_n_s16::<6>(vqrshrun_n_s16::<6>(a), b)) }
    }
    #[inline(always)]
    unsafe fn eight(self, x: usize, value: int16x8_t) {
        // SAFETY: som ovan.
        unsafe { vst1_u8(self.to.add(x), vqrshrun_n_s16::<6>(value)) }
    }
    #[inline(always)]
    unsafe fn part(self, x: usize, value: int16x8_t, count: usize) {
        // SAFETY: som ovan.
        unsafe { few(self.to.add(x), vqrshrun_n_s16::<6>(value), count) }
    }
    // De två skiften om sex blir ett om tolv: det första rundar neråt.
    #[inline(always)]
    unsafe fn long(self, x: usize, [a, b]: [int32x4_t; 2]) {
        // SAFETY: som ovan.
        unsafe { vst1_u8(self.to.add(x), vqmovn_u16(vqrshrun_high_n_s32::<12>(vqrshrun_n_s32::<12>(a), b))) }
    }
    #[inline(always)]
    unsafe fn long_part(self, x: usize, [a, b]: [int32x4_t; 2], count: usize) {
        // SAFETY: som ovan.
        unsafe {
            let low = vqrshrun_n_s32::<12>(a);
            let both = if count <= 4 { vcombine_u16(low, low) } else { vqrshrun_high_n_s32::<12>(low, b) };
            few(self.to.add(x), vqmovn_u16(both), count);
        }
    }
    #[inline(always)]
    unsafe fn below(self) -> Self {
        // SAFETY: som ovan. Sista raden går det inte att gå ner från, men
        // adressen används då inte.
        Self { to: self.to.wrapping_add(self.stride), ..self }
    }
}

/// En lista med vikt och tillägg (8-265).
#[derive(Clone, Copy)]
struct Weighed {
    to: *mut u8,
    stride: usize,
    by: int16x4_t,
    /// Avrundningen och tillägget före skiftet, och samma med avdraget som
    /// ska tillbaka efter två filter.
    round: int32x4_t,
    lifted: int32x4_t,
    /// Skiftet neråt, som ett negativt tal.
    shift: int32x4_t,
}

impl Weighed {
    #[inline(always)]
    unsafe fn weigh(self, value: int16x8_t, round: int32x4_t) -> int16x8_t {
        // SAFETY: alla processorer med aarch64 har NEON.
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
        // SAFETY: lovat av den som anropar.
        unsafe { vst1q_u8(self.to.add(x), vqmovun_high_s16(vqmovun_s16(self.weigh(a, self.round)), self.weigh(b, self.round))) }
    }
    #[inline(always)]
    unsafe fn eight(self, x: usize, value: int16x8_t) {
        // SAFETY: som ovan.
        unsafe { vst1_u8(self.to.add(x), vqmovun_s16(self.weigh(value, self.round))) }
    }
    #[inline(always)]
    unsafe fn part(self, x: usize, value: int16x8_t, count: usize) {
        // SAFETY: som ovan.
        unsafe { few(self.to.add(x), vqmovun_s16(self.weigh(value, self.round)), count) }
    }
    #[inline(always)]
    unsafe fn long(self, x: usize, [a, b]: [int32x4_t; 2]) {
        // SAFETY: som ovan.
        unsafe { vst1_u8(self.to.add(x), vqmovun_s16(self.weigh(vshrn_high_n_s32::<6>(vshrn_n_s32::<6>(a), b), self.lifted))) }
    }
    #[inline(always)]
    unsafe fn long_part(self, x: usize, [a, b]: [int32x4_t; 2], count: usize) {
        // SAFETY: som ovan.
        unsafe { few(self.to.add(x), vqmovun_s16(self.weigh(vshrn_high_n_s32::<6>(vshrn_n_s32::<6>(a), b), self.lifted)), count) }
    }
    #[inline(always)]
    unsafe fn below(self) -> Self {
        // SAFETY: som i `One`.
        Self { to: self.to.wrapping_add(self.stride), ..self }
    }
}

/// Två listor (8-264): medelvärdet av prediktionen och den som `Keep` sparade.
/// `lift` är avdragen som ska tillbaka, om `LIFTED`.
#[derive(Clone, Copy)]
struct Two<const LIFTED: bool> {
    to: *mut u8,
    stride: usize,
    first: *const i16,
    lift: int16x8_t,
}

impl<const LIFTED: bool> Two<LIFTED> {
    /// Slår summan i taket hamnar den ändå över 255 efter skiftet.
    #[inline(always)]
    unsafe fn sum(self, x: usize, value: int16x8_t) -> int16x8_t {
        // SAFETY: lovat av den som anropar.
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
        // SAFETY: lovat av den som anropar.
        unsafe {
            let (a, b) = (self.sum(x, a), self.sum(x + 8, b));
            vst1q_u8(self.to.add(x), vqrshrun_high_n_s16::<7>(vqrshrun_n_s16::<7>(a), b));
        }
    }
    #[inline(always)]
    unsafe fn eight(self, x: usize, value: int16x8_t) {
        // SAFETY: som ovan.
        unsafe { vst1_u8(self.to.add(x), vqrshrun_n_s16::<7>(self.sum(x, value))) }
    }
    #[inline(always)]
    unsafe fn part(self, x: usize, value: int16x8_t, count: usize) {
        // SAFETY: som ovan. Raden i `first` har hela åttor.
        unsafe { few(self.to.add(x), vqrshrun_n_s16::<7>(self.sum(x, value)), count) }
    }
    #[inline(always)]
    unsafe fn long(self, x: usize, [a, b]: [int32x4_t; 2]) {
        // SAFETY: som ovan.
        unsafe { self.eight(x, vshrn_high_n_s32::<6>(vshrn_n_s32::<6>(a), b)) }
    }
    #[inline(always)]
    unsafe fn long_part(self, x: usize, [a, b]: [int32x4_t; 2], count: usize) {
        // SAFETY: som ovan.
        unsafe { self.part(x, vshrn_high_n_s32::<6>(vshrn_n_s32::<6>(a), b), count) }
    }
    #[inline(always)]
    unsafe fn below(self) -> Self {
        // SAFETY: som i `One`.
        Self { to: self.to.wrapping_add(self.stride), first: self.first.wrapping_add(PRED), ..self }
    }
}

/// Hela punkter, upp till 14 bitar.
#[inline(always)]
unsafe fn whole<G: Goal>(from: *const u8, stride: usize, w: usize, h: usize, goal: G) {
    let (mut from, mut goal) = (from, goal);
    for _ in 0..h {
        // SAFETY: lovat av den som anropar.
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
    // SAFETY: lovat av den som anropar: raden har `N - 1` punkter till efter
    // hela åttor.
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

/// Går `h` rader neråt i en kolumn. Filtrets rader ligger i `N` register, och
/// efter `N` rader är de tillbaka på samma plats. Därför
/// är de åtta stegen utskrivna: inget behöver flyttas mellan registren.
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
    // SAFETY: lovat av den som anropar: `h + N - 1` rader går att läsa.
    unsafe {
        let mut window = eight_of!(|K| read(from.add(K.min(N - 2) * stride)));
        from = from.add((N - 1) * stride);
        macro_rules! turn {
            ($($s:literal)*) => { $(
                // Filtren i färgen är tillbaka efter fyra steg, och gör då två varv.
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
    // SAFETY: lovat av den som anropar: det finns `N - 1` rader till, och
    // raderna har hela åttor.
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
    // SAFETY: lovat av den som anropar: det finns `N - 1` rader till, med
    // `PRED` tal mellan raderna och hela åttor i var och en.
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

/// Ger `$do` sorten av filter som koefficienterna hör till. I smala block går
/// alla ljusfilter samma väg: hoppet dit går inte att gissa, och kostar mer än
/// att räkna med en koefficient som är noll.
macro_rules! sort {
    ($taps:expr, $w:expr, $T:ident, $do:expr) => {{
        // Filtret för färg har fyra koefficienter, och ljusets åtta.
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
/// `source` är prövad av `run`, och `goal` rymmer blocket.
#[inline(always)]
unsafe fn filter<G: Goal, const N: usize>(block: Block<N>, middle: &mut [i16], goal: G) {
    let Block { source, at, stride, w, h, across: along, down: under } = block;
    // SAFETY: lovat av den som anropar.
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
    /// Allt som kärnorna läser ska finnas. De läser raden i hela åttor.
    /// `middle` är plats för raderna mellan två filter.
    fn check(&self, middle: &[i16]) {
        let wide = self.w.next_multiple_of(8) + if self.across.is_some() { N - 1 } else { 0 };
        let tall = self.h + if self.down.is_some() { N - 1 } else { 0 };
        assert!((N == 4 || N == 8) && (1..=PRED).contains(&self.w) && (1..=64).contains(&self.h) && self.stride >= wide);
        assert!(self.at + (tall - 1) * self.stride + wide <= self.source.len());
        assert!(middle.len() >= PRED * tall);
    }

    /// Talen i den här prediktionen är sparade minus `LIFT`.
    fn lifted(&self) -> bool {
        self.across.is_some() && self.down.is_some()
    }
}

impl Spot<'_> {
    fn check(&self, w: usize, h: usize) {
        assert!(self.x + w <= self.stride && (h - 1) * self.stride + self.x + w <= self.rows.len());
    }
}

/// En lista utan vikter.
#[inline(never)]
pub(super) fn one<const N: usize>(block: Block<N>, middle: &mut [i16], spot: Spot) {
    block.check(middle);
    spot.check(block.w, block.h);
    // SAFETY: gränserna är prövade ovan.
    unsafe { filter(block, middle, One { to: spot.rows.as_mut_ptr().add(spot.x), stride: spot.stride }) }
}

/// En lista med vikt, tillägg och skiftet log2WD.
#[inline(never)]
pub(super) fn weighed<const N: usize>(block: Block<N>, [weight, offset]: [i32; 2], log2: u32, middle: &mut [i16], spot: Spot) {
    block.check(middle);
    spot.check(block.w, block.h);
    assert!(i32::from(weight as i16) == weight && log2 < 31);
    let round = ((1 << log2) >> 1) + (offset << log2);
    // SAFETY: gränserna är prövade ovan.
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

/// Två listor utan vikter. Den första prediktionen går genom `keep`.
#[inline(never)]
pub(super) fn two<const N: usize>(first: Block<N>, second: Block<N>, keep: &mut [i16], middle: &mut [i16], spot: Spot) {
    first.check(middle);
    second.check(middle);
    assert!(first.w == second.w && first.h == second.h && keep.len() >= PRED * first.h);
    spot.check(first.w, first.h);
    let lift = i16::from(first.lifted()) + i16::from(second.lifted());
    // SAFETY: gränserna är prövade ovan.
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
