//! De tyngsta stegen, för processorn som kör. Kärnorna skrivs en gång,
//! över `Eight`, och byggs för varje processors egna register.
use super::filter;
use super::frame::Pixel;
use super::motion::{self, Fetch};
use super::recon::{Recon, Spot};
use super::seam::{self, Dots, Seams, seam};
use super::transform::{self, Lanes, Plain, Sink};

/// Hur det räknas. Utan annat besked på det snabbaste sättet som
/// processorn klarar.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Simd(Kind);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(in crate::video) enum Kind {
    Portable,
    /// Det som alla processorer av sorten har.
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
    /// Allt som går att använda här, långsammast först.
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

/// Ett sätt att räkna. `row_with` i `work.rs` byggs en gång för varje.
pub trait Engine<P: Pixel>: Copy {
    /// Åtta tal för kantfiltret.
    type Eight: Eight;
    /// Kantfiltren får räkna två gånger åtta tal på en gång, med AVX2.
    const WIDE: bool = false;
    /// # Safety
    /// Som `transform::inverse`.
    unsafe fn inverse(coefs: &[i32; 1024], tx: u8, live: (usize, usize), kind: u8, to: *mut P, stride: usize, max: i32);
    /// # Safety
    /// Som `motion::fetch`.
    unsafe fn fetch(f: Fetch, from: *const P, from_stride: usize, to: *mut P, to_stride: usize);
    /// `Recon::intra`. En egen funktion, så att den som går igenom blocken blir
    /// liten nog för registren.
    ///
    /// # Safety
    /// Som `Recon::intra`.
    #[inline(never)]
    unsafe fn intra<const N: usize>(recon: &Recon<P>, spot: &Spot, to: *mut P) {
        // SAFETY: lovat av den som anropar.
        unsafe { recon.intra::<N>(spot, to) }
    }
    /// Kantfiltret längs en skarv genom fyra rutor.
    ///
    /// # Safety
    /// Som `seam::seam`.
    #[inline(always)]
    unsafe fn seam(at: *mut P, stride: usize, upright: bool, s: Seams, depth: u8) {
        // SAFETY: lovat av den som anropar.
        unsafe { filter::seam_words::<P, Self::Eight>(at, stride, upright, s, depth, Self::WIDE) }
    }
}

/// Åtta tal om sexton bitar, eller två gånger åtta som räknas på en gång. Jämförelser ger alla bitar satta eller inga.
pub trait Eight: Copy {
    /// Åtta punkter från vardera platsen. Med bara åtta tal används den
    /// första.
    ///
    /// # Safety
    /// Åtta punkter ska gå att läsa på platserna som används.
    #[inline(always)]
    unsafe fn load_two<P: Pixel>(from: [*const P; 2]) -> Self {
        // SAFETY: lovat av den som anropar.
        unsafe { Self::load(from[0]) }
    }
    /// # Safety
    /// Som `load_two`, för att skriva.
    #[inline(always)]
    unsafe fn store_two<P: Pixel>(self, to: [*mut P; 2]) {
        // SAFETY: lovat av den som anropar.
        unsafe { self.store(to[0]) }
    }
    /// Ett värde för vardera åttan.
    #[inline(always)]
    fn two(values: [i16; 2]) -> Self {
        Self::all(values[0])
    }
    /// # Safety
    /// Åtta punkter ska gå att läsa.
    unsafe fn load<P: Pixel>(from: *const P) -> Self;
    /// # Safety
    /// Åtta punkter ska gå att skriva.
    unsafe fn store<P: Pixel>(self, to: *mut P);
    fn all(value: i16) -> Self;
    fn plus(self, o: Self) -> Self;
    fn minus(self, o: Self) -> Self;
    /// Som `plus`, men stannar vid det största talet.
    fn plus_full(self, o: Self) -> Self;
    fn times(self, o: Self) -> Self;
    fn least(self, o: Self) -> Self;
    fn most(self, o: Self) -> Self;
    fn above(self, o: Self) -> Self;
    fn and(self, o: Self) -> Self;
    /// `self` där masken inte är satt.
    fn without(self, mask: Self) -> Self;
    fn or(self, o: Self) -> Self;
    fn down<const N: i32>(self) -> Self;
    /// Utan tecken.
    fn down_plain<const N: i32>(self) -> Self;
    /// Är någon bit satt?
    fn any(self) -> bool;
    fn turn(block: [Self; 8]) -> [Self; 8];
    /// Skriver åtta kolumner där bara de fyra i mitten är ändrade.
    ///
    /// # Safety
    /// Åtta rader om åtta punkter ska gå att skriva från varje plats som används.
    #[inline(always)]
    unsafe fn put_four<P: Pixel>(columns: [Self; 8], to: [*mut P; 2], stride: usize) {
        for (y, v) in Self::turn(columns).into_iter().enumerate() {
            // SAFETY: lovat av den som anropar.
            unsafe { v.store_two(to.map(|to| to.add(y * stride))) };
        }
    }

    #[inline(always)]
    fn apart(self, o: Self) -> Self {
        self.most(o).minus(self.least(o))
    }
    /// `yes` där masken är satt, annars `self`.
    #[inline(always)]
    fn choose(self, yes: Self, mask: Self) -> Self {
        yes.and(mask).or(self.without(mask))
    }
}

/// Vanlig kod, för alla processorer.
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
        // SAFETY: lovat av den som anropar.
        Self(std::array::from_fn(|i| unsafe { (*from.add(i)).to_i32() } as i16))
    }
    #[inline(always)]
    unsafe fn store<P: Pixel>(self, to: *mut P) {
        for (i, v) in self.0.iter().enumerate() {
            // SAFETY: lovat av den som anropar.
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

/// Kantfiltret för en byte per punkt, med två rutor i registret.
///
/// # Safety
/// Som `seam::seam`.
#[inline(always)]
pub unsafe fn seam_bytes<D: Dots>(at: *mut u8, stride: usize, upright: bool, s: Seams) {
    // SAFETY: lovat av den som anropar.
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
        // SAFETY: lovat av den som anropar.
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
        // SAFETY: lovat av den som anropar.
        unsafe { motion::fetch(f, from, from_stride, to, to_stride) }
    }
    unsafe fn seam(at: *mut P, stride: usize, upright: bool, s: Seams, depth: u8) {
        // SAFETY: lovat av den som anropar.
        unsafe {
            if P::BYTES == 1 {
                seam_bytes::<seam::Array>(at.cast(), stride, upright, s);
            } else {
                filter::seam_words::<P, Array>(at, stride, upright, s, depth, false);
            }
        }
    }
}

/// Tal med transformens steg ur `Eight`, som ett register kan räkna.
pub trait Steps: Eight {
    /// Summan av produkterna, rundad och skiftad 14 steg.
    fn products(a: Self, by_a: i32, b: Self, by_b: i32) -> Self;
    #[allow(clippy::too_many_arguments)]
    fn products4(a: Self, by_a: i32, b: Self, by_b: i32, c: Self, by_c: i32, d: Self, by_d: i32) -> Self;
    /// # Safety
    /// Åtta tal ska gå att läsa.
    unsafe fn pack(from: *const i32) -> Self;
    /// # Safety
    /// Fyra punkter ska gå att läsa och skriva.
    unsafe fn add_four(self, to: *mut u8);
}

/// `Steps` som transformens tal.
#[derive(Clone, Copy)]
pub struct Eights<E>(pub E);

impl<E: Steps> Lanes for Eights<E> {
    const COUNT: usize = 8;
    type Block = [Self; 128];
    #[inline(always)]
    unsafe fn load(from: *const i32) -> Self {
        // SAFETY: lovat av den som anropar.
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
        // SAFETY: lovat av den som anropar.
        unsafe {
            if count == 4 {
                v.add_four(to);
            } else {
                v.plus_full(E::load(to)).most(E::all(0)).least(E::all(255)).store(to);
            }
        }
    }
}

/// Åtta punkters filter för åtta bitar, åtta punkter i taget. Används där
/// det inte finns något snabbare.
///
/// # Safety
/// Som `motion::fetch`, och åtta punkter förbi det.
#[inline(always)]
#[allow(dead_code)]
pub unsafe fn fetch_eights<E: Eight>(f: Fetch, from: *const u8, from_stride: usize, to: *mut u8, to_stride: usize) {
    // SAFETY: lovat av den som anropar.
    unsafe {
        motion::two_steps!(u8, f, from, from_stride, to, to_stride, 8, |filter, average, from, step, to| {
            let mut taps = [E::all(0); 8];
            for (i, tap) in taps.iter_mut().enumerate() {
                *tap = E::load(from.add(i * step)).times(E::all(filter[i]));
            }
            let [a, b, c, d, e, f, g, h] = taps;
            // De två i mitten är störst, och läggs till sist.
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
