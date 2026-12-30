//! The heaviest steps, for the processor that is running. The kernels are written once,
//! over `Eight`, and built for each processor's own registers.
use super::filter;
use super::frame::Pixel;
use super::motion::{self, Fetch};
use super::recon::{Recon, Spot};
use super::seam::{self, Dots, Seams, seam};
use super::transform::{self, Lanes, Plain, Sink};

/// How the computing is done. Unless told otherwise, in the fastest way that
/// the processor supports.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Simd(Kind);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(in crate::video) enum Kind {
    Portable,
    /// What all processors of the kind have.
    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    Base,
    #[cfg(target_arch = "x86_64")]
    Avx2,
}

#[cfg(target_arch = "x86_64")]
pub(in crate::video) type Base = super::x86::Sse2;
#[cfg(target_arch = "aarch64")]
pub(in crate::video) type Base = super::neon::Neon;

impl Simd {
    /// Everything that can be used here, slowest first.
    pub fn available() -> Vec<Self> {
        #[cfg_attr(not(any(target_arch = "x86_64", target_arch = "aarch64")), allow(unused_mut))]
        let mut all = vec![Self(Kind::Portable)];
        #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
        all.push(Self(Kind::Base));
        #[cfg(target_arch = "x86_64")]
        if is_x86_feature_detected!("avx2") {
            all.push(Self(Kind::Avx2));
        }
        all
    }

    pub(in crate::video) fn kind(self) -> Kind {
        self.0
    }
}

impl Default for Simd {
    fn default() -> Self {
        Self::available().pop().unwrap_or(Self(Kind::Portable))
    }
}

/// A way to compute. `row_with` in `work.rs` is built once for each.
pub trait Engine<P: Pixel>: Copy {
    /// Eight numbers for the deblocking filter.
    type Eight: Eight;
    /// The deblocking filters may compute two times eight numbers at once, with AVX2.
    const WIDE: bool = false;
    /// # Safety
    /// As `transform::inverse`.
    unsafe fn inverse(coefs: &[i32; 1024], tx: u8, live: (usize, usize), kind: u8, to: *mut P, stride: usize, max: i32);
    /// # Safety
    /// As `motion::fetch`.
    unsafe fn fetch(f: Fetch, from: *const P, from_stride: usize, to: *mut P, to_stride: usize);
    /// `Recon::intra`. A function of its own, so that the one going through the blocks becomes
    /// small enough for the registers.
    ///
    /// # Safety
    /// As `Recon::intra`.
    #[inline(never)]
    unsafe fn intra<const N: usize>(recon: &Recon<P>, spot: &Spot, to: *mut P) {
        // SAFETY: promised by the caller.
        unsafe { recon.intra::<N>(spot, to) }
    }
    /// The deblocking filter along an edge through four units.
    ///
    /// # Safety
    /// As `seam::seam`.
    #[inline(always)]
    unsafe fn seam(at: *mut P, stride: usize, upright: bool, s: Seams, depth: u8) {
        // SAFETY: promised by the caller.
        unsafe { filter::seam_words::<P, Self::Eight>(at, stride, upright, s, depth, Self::WIDE) }
    }
}

/// Eight numbers of sixteen bits, or two times eight that are computed at once. Comparisons give
/// all bits set or none.
pub trait Eight: Copy {
    /// Eight pixels from each place. With only eight numbers the
    /// first is used.
    ///
    /// # Safety
    /// Eight pixels must be readable at the places used.
    #[inline(always)]
    unsafe fn load_two<P: Pixel>(from: [*const P; 2]) -> Self {
        // SAFETY: promised by the caller.
        unsafe { Self::load(from[0]) }
    }
    /// # Safety
    /// As `load_two`, for writing.
    #[inline(always)]
    unsafe fn store_two<P: Pixel>(self, to: [*mut P; 2]) {
        // SAFETY: promised by the caller.
        unsafe { self.store(to[0]) }
    }
    /// One value for each group of eight.
    #[inline(always)]
    fn two(values: [i16; 2]) -> Self {
        Self::all(values[0])
    }
    /// # Safety
    /// Eight pixels must be readable.
    unsafe fn load<P: Pixel>(from: *const P) -> Self;
    /// # Safety
    /// Eight pixels must be writable.
    unsafe fn store<P: Pixel>(self, to: *mut P);
    fn all(value: i16) -> Self;
    fn plus(self, o: Self) -> Self;
    fn minus(self, o: Self) -> Self;
    /// Like `plus`, but stops at the largest number.
    fn plus_full(self, o: Self) -> Self;
    fn times(self, o: Self) -> Self;
    fn least(self, o: Self) -> Self;
    fn most(self, o: Self) -> Self;
    fn above(self, o: Self) -> Self;
    fn and(self, o: Self) -> Self;
    /// `self` where the mask is not set.
    fn without(self, mask: Self) -> Self;
    fn or(self, o: Self) -> Self;
    fn down<const N: i32>(self) -> Self;
    /// Unsigned.
    fn down_plain<const N: i32>(self) -> Self;
    /// Is any bit set?
    fn any(self) -> bool;
    fn turn(block: [Self; 8]) -> [Self; 8];
    /// Writes eight columns where only the middle four are changed.
    ///
    /// # Safety
    /// Eight rows of eight pixels must be writable from each place used.
    #[inline(always)]
    unsafe fn put_four<P: Pixel>(columns: [Self; 8], to: [*mut P; 2], stride: usize) {
        for (y, v) in Self::turn(columns).into_iter().enumerate() {
            // SAFETY: promised by the caller.
            unsafe { v.store_two(to.map(|to| to.add(y * stride))) };
        }
    }

    #[inline(always)]
    fn apart(self, o: Self) -> Self {
        self.most(o).minus(self.least(o))
    }
    /// `yes` where the mask is set, otherwise `self`.
    #[inline(always)]
    fn choose(self, yes: Self, mask: Self) -> Self {
        yes.and(mask).or(self.without(mask))
    }
}

/// Plain code, for all processors.
#[derive(Clone, Copy)]
pub struct Portable;

#[derive(Clone, Copy)]
pub struct Array([i16; 8]);

impl Array {
    #[inline(always)]
    fn with(self, o: Self, f: impl Fn(i16, i16) -> i16) -> Self {
        Self(std::array::from_fn(|i| f(self.0[i], o.0[i])))
    }
}

impl Eight for Array {
    #[inline(always)]
    unsafe fn load<P: Pixel>(from: *const P) -> Self {
        // SAFETY: promised by the caller.
        Self(std::array::from_fn(|i| unsafe { (*from.add(i)).to_i32() } as i16))
    }
    #[inline(always)]
    unsafe fn store<P: Pixel>(self, to: *mut P) {
        for (i, v) in self.0.iter().enumerate() {
            // SAFETY: promised by the caller.
            unsafe { to.add(i).write(P::from_i32((*v).into())) };
        }
    }
    #[inline(always)]
    fn all(value: i16) -> Self {
        Self([value; 8])
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        self.with(o, i16::wrapping_add)
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        self.with(o, i16::wrapping_sub)
    }
    #[inline(always)]
    fn plus_full(self, o: Self) -> Self {
        self.with(o, i16::saturating_add)
    }
    #[inline(always)]
    fn times(self, o: Self) -> Self {
        self.with(o, i16::wrapping_mul)
    }
    #[inline(always)]
    fn least(self, o: Self) -> Self {
        self.with(o, i16::min)
    }
    #[inline(always)]
    fn most(self, o: Self) -> Self {
        self.with(o, i16::max)
    }
    #[inline(always)]
    fn above(self, o: Self) -> Self {
        self.with(o, |a, b| -i16::from(a > b))
    }
    #[inline(always)]
    fn and(self, o: Self) -> Self {
        self.with(o, |a, b| a & b)
    }
    #[inline(always)]
    fn without(self, mask: Self) -> Self {
        self.with(mask, |a, b| a & !b)
    }
    #[inline(always)]
    fn or(self, o: Self) -> Self {
        self.with(o, |a, b| a | b)
    }
    #[inline(always)]
    fn down<const N: i32>(self) -> Self {
        Self(self.0.map(|v| v >> N))
    }
    #[inline(always)]
    fn down_plain<const N: i32>(self) -> Self {
        Self(self.0.map(|v| ((v as u16) >> N) as i16))
    }
    #[inline(always)]
    fn any(self) -> bool {
        self.0 != [0; 8]
    }
    #[inline(always)]
    fn turn(block: [Self; 8]) -> [Self; 8] {
        std::array::from_fn(|x| Self(std::array::from_fn(|y| block[y].0[x])))
    }
}

/// The deblocking filter for one byte per pixel, with two units in the register.
///
/// # Safety
/// As `seam::seam`.
#[inline(always)]
pub unsafe fn seam_bytes<D: Dots>(at: *mut u8, stride: usize, upright: bool, s: Seams) {
    // SAFETY: promised by the caller.
    unsafe {
        let rest = Seams { kinds: s.kinds >> 16, levels: s.levels >> 16, limits: s.limits >> 16 };
        if s.kinds as u16 != 0 {
            if upright { seam::<D, true>(at, stride, s) } else { seam::<D, false>(at, stride, s) }
        }
        if rest.kinds != 0 {
            if upright { seam::<D, true>(at.add(16 * stride), stride, rest) } else { seam::<D, false>(at.add(16), stride, rest) }
        }
    }
}

impl<P: Pixel> Engine<P> for Portable {
    type Eight = Array;
    unsafe fn inverse(coefs: &[i32; 1024], tx: u8, live: (usize, usize), kind: u8, to: *mut P, stride: usize, max: i32) {
        // SAFETY: promised by the caller.
        unsafe {
            match tx {
                0 => transform::inverse::<P, Plain, 4>(coefs, live, kind, to, stride, max),
                1 => transform::inverse::<P, Plain, 8>(coefs, live, kind, to, stride, max),
                2 => transform::inverse::<P, Plain, 16>(coefs, live, kind, to, stride, max),
                _ => transform::inverse::<P, Plain, 32>(coefs, live, kind, to, stride, max),
            }
        }
    }
    unsafe fn fetch(f: Fetch, from: *const P, from_stride: usize, to: *mut P, to_stride: usize) {
        // SAFETY: promised by the caller.
        unsafe { motion::fetch(f, from, from_stride, to, to_stride) }
    }
    unsafe fn seam(at: *mut P, stride: usize, upright: bool, s: Seams, depth: u8) {
        // SAFETY: promised by the caller.
        unsafe {
            if P::BYTES == 1 {
                seam_bytes::<seam::Array>(at.cast(), stride, upright, s);
            } else {
                filter::seam_words::<P, Array>(at, stride, upright, s, depth, false);
            }
        }
    }
}

/// Numbers with the transform's steps from `Eight`, which one register can compute.
pub trait Steps: Eight {
    /// The sum of the products, rounded and shifted 14 steps.
    fn products(a: Self, by_a: i32, b: Self, by_b: i32) -> Self;
    #[allow(clippy::too_many_arguments)]
    fn products4(a: Self, by_a: i32, b: Self, by_b: i32, c: Self, by_c: i32, d: Self, by_d: i32) -> Self;
    /// # Safety
    /// Eight numbers must be readable.
    unsafe fn pack(from: *const i32) -> Self;
    /// # Safety
    /// Four pixels must be readable and writable.
    unsafe fn add_four(self, to: *mut u8);
}

/// `Steps` as the transform's numbers.
#[derive(Clone, Copy)]
pub struct Eights<E>(pub E);

impl<E: Steps> Lanes for Eights<E> {
    const COUNT: usize = 8;
    type Block = [Self; 128];
    #[inline(always)]
    unsafe fn load(from: *const i32) -> Self {
        // SAFETY: promised by the caller.
        Self(unsafe { E::pack(from) })
    }
    #[inline(always)]
    fn zero() -> Self {
        Self(E::all(0))
    }
    #[inline(always)]
    fn add(self, o: Self) -> Self {
        Self(self.0.plus(o.0))
    }
    #[inline(always)]
    fn sub(self, o: Self) -> Self {
        Self(self.0.minus(o.0))
    }
    #[inline(always)]
    fn neg(self) -> Self {
        Self(E::all(0).minus(self.0))
    }
    #[inline(always)]
    fn scale(self, by: i32) -> Self {
        Self(E::products(self.0, by, E::all(0), 0))
    }
    #[inline(always)]
    fn dot2(a: Self, by_a: i32, b: Self, by_b: i32) -> Self {
        Self(E::products(a.0, by_a, b.0, by_b))
    }
    #[inline(always)]
    fn dot4(a: Self, by_a: i32, b: Self, by_b: i32, c: Self, by_c: i32, d: Self, by_d: i32) -> Self {
        Self(E::products4(a.0, by_a, b.0, by_b, c.0, by_c, d.0, by_d))
    }
    #[inline(always)]
    fn transpose(block: &mut [Self]) {
        let block: &mut [Self; 8] = block.try_into().unwrap();
        *block = E::turn(block.map(|v| v.0)).map(Self);
    }
}

impl<E: Steps> Sink<u8> for Eights<E> {
    #[inline(always)]
    unsafe fn add_to(self, to: *mut u8, count: usize, shift: i32, _: i32) {
        let half = self.0.plus_full(E::all(1 << (shift - 1)));
        let v = match shift {
            4 => half.down::<4>(),
            5 => half.down::<5>(),
            _ => half.down::<6>(),
        };
        // SAFETY: promised by the caller.
        unsafe {
            if count == 4 {
                v.add_four(to);
            } else {
                v.plus_full(E::load(to)).most(E::all(0)).least(E::all(255)).store(to);
            }
        }
    }
}

/// The eight-tap filter for eight bits, eight pixels at a time. Used where
/// there is nothing faster.
///
/// # Safety
/// As `motion::fetch`, and eight pixels past it.
#[inline(always)]
#[allow(dead_code)]
pub unsafe fn fetch_eights<E: Eight>(f: Fetch, from: *const u8, from_stride: usize, to: *mut u8, to_stride: usize) {
    // SAFETY: promised by the caller.
    unsafe {
        motion::two_steps!(u8, f, from, from_stride, to, to_stride, 8, |filter, average, from, step, to| {
            let mut taps = [E::all(0); 8];
            for (i, tap) in taps.iter_mut().enumerate() {
                *tap = E::load(from.add(i * step)).times(E::all(filter[i]));
            }
            let [a, b, c, d, e, f, g, h] = taps;
            // The two in the middle are largest, and are added last.
            let sum = a.plus(b).plus(c).plus(f).plus(g).plus(h);
            let sum = sum.plus_full(d.least(e)).plus_full(d.most(e)).plus_full(E::all(64)).down::<7>();
            let mut sum = sum.most(E::all(0)).least(E::all(255));
            if average {
                sum = sum.plus(E::load(to.cast_const())).plus(E::all(1)).down::<1>();
            }
            sum.store(to);
        });
    }
}
