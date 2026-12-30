//! The processor's wide registers, so that a kernel is written once and then built for each
//! kind: SSE4.1 and AVX2 on x86-64 and NEON on aarch64.
//!
//! A kernel is a `Work`: a struct with what it needs, `plain` with the plain code and `run`
//! with the fast code. `Path` says which path can be taken. It is worked out once, and can only
//! be obtained for paths the processor supports. All paths must give exactly the same result;
//! the plain one is the reference.
use std::marker::PhantomData;
use std::sync::atomic::{AtomicU8, Ordering};

#[cfg(target_arch = "aarch64")]
mod neon;
#[cfg(target_arch = "x86_64")]
mod x86;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
enum Kind {
    Plain = 1,
    #[cfg(target_arch = "x86_64")]
    Sse41 = 2,
    #[cfg(target_arch = "x86_64")]
    Avx2 = 3,
    #[cfg(target_arch = "aarch64")]
    Neon = 4,
}

/// A path the processor supports. It is not possible to create any other.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Path(Kind);

/// The path in use. 0 means that nobody has asked yet.
static CHOSEN: AtomicU8 = AtomicU8::new(0);

/// A kernel with what it computes on.
pub trait Work {
    type Out;
    /// The plain code.
    fn plain(self) -> Self::Out;
    /// The fast one. `V` is the widest registers and `H` eight values.
    ///
    /// # Safety
    /// The processor must support `V` and `H`.
    unsafe fn run<V: Lanes, H: Lanes>(self) -> Self::Out;
}

/// How the kernels run inside a larger task. The task is itself a `Work` and chooses the path
/// once, so that the kernels are inlined into it.
pub trait Way {
    /// # Safety
    /// The processor must support the path.
    unsafe fn go<W: Work>(work: W) -> W::Out;
    /// The same, but as a call of its own: a large kernel used in several places otherwise pushes
    /// out the caller's registers.
    ///
    /// # Safety
    /// The processor must support the path.
    unsafe fn call<W: Work>(work: W) -> W::Out;
}

/// With the plain code.
pub struct Simple;

/// With the registers from `Work::run`.
pub struct Wide<V, H>(PhantomData<(V, H)>);

impl Way for Simple {
    #[inline(always)]
    unsafe fn go<W: Work>(work: W) -> W::Out {
        work.plain()
    }

    #[inline(always)]
    unsafe fn call<W: Work>(work: W) -> W::Out {
        work.plain()
    }
}

impl<V: Lanes, H: Lanes> Way for Wide<V, H> {
    #[inline(always)]
    unsafe fn go<W: Work>(work: W) -> W::Out {
        // SAFETY: guaranteed by the caller.
        unsafe { work.run::<V, H>() }
    }

    #[inline(always)]
    unsafe fn call<W: Work>(work: W) -> W::Out {
        // SAFETY: guaranteed by the caller.
        unsafe { V::enter(work) }
    }
}

impl Path {
    pub const PLAIN: Path = Path(Kind::Plain);

    /// All paths the processor supports, the plain one first and the best last.
    pub fn all() -> Vec<Path> {
        #[allow(unused_mut)]
        let mut all = vec![Self::PLAIN];
        #[cfg(target_arch = "x86_64")]
        {
            if std::is_x86_feature_detected!("ssse3") && std::is_x86_feature_detected!("sse4.1") {
                all.push(Path(Kind::Sse41));
                // The BMI shifts came with AVX2, and the path relies on them.
                let shifts = std::is_x86_feature_detected!("bmi1") && std::is_x86_feature_detected!("bmi2") && std::is_x86_feature_detected!("lzcnt");
                if std::is_x86_feature_detected!("avx2") && shifts {
                    all.push(Path(Kind::Avx2));
                }
            }
        }
        #[cfg(target_arch = "aarch64")]
        all.push(Path(Kind::Neon));
        all
    }

    /// The path in use in the program.
    #[inline]
    pub fn chosen() -> Path {
        match CHOSEN.load(Ordering::Relaxed) {
            1 => Self::PLAIN,
            #[cfg(target_arch = "x86_64")]
            2 => Path(Kind::Sse41),
            #[cfg(target_arch = "x86_64")]
            3 => Path(Kind::Avx2),
            #[cfg(target_arch = "aarch64")]
            4 => Path(Kind::Neon),
            _ => Self::find(),
        }
    }

    #[cold]
    fn find() -> Path {
        let best = Self::all().pop().unwrap_or(Self::PLAIN);
        best.choose();
        best
    }

    /// Is the path AVX2? Then BMI1, BMI2 and LZCNT exist too.
    #[cfg(target_arch = "x86_64")]
    #[inline(always)]
    pub fn avx2(self) -> bool {
        self.0 == Kind::Avx2
    }

    /// Is the path NEON? Then kernels that only exist there may be used.
    #[cfg(target_arch = "aarch64")]
    #[inline(always)]
    pub fn neon(self) -> bool {
        self.0 == Kind::Neon
    }

    /// Makes the whole program take this path, for tests and measurements.
    pub fn choose(self) {
        CHOSEN.store(self.0 as u8, Ordering::Relaxed);
    }

    #[inline(always)]
    pub fn run<W: Work>(self, work: W) -> W::Out {
        match self.0 {
            Kind::Plain => work.plain(),
            // SAFETY: the path only exists when the processor supports it, see `all`.
            #[cfg(target_arch = "x86_64")]
            Kind::Sse41 => unsafe { x86::run_sse41(work) },
            // SAFETY: as above.
            #[cfg(target_arch = "x86_64")]
            Kind::Avx2 => unsafe { x86::run_avx2(work) },
            // SAFETY: all aarch64 processors have NEON.
            #[cfg(target_arch = "aarch64")]
            Kind::Neon => unsafe { work.run::<neon::Neon, neon::Neon>() },
        }
    }
}

/// Asks the processor to fetch the memory there. The address does not have to be valid.
#[inline(always)]
pub fn fetch<P>(from: *const P) {
    // SAFETY: the instruction is only a hint and reads nothing, and it exists in every processor
    // of the kind.
    #[cfg(target_arch = "x86_64")]
    unsafe {
        std::arch::x86_64::_mm_prefetch::<{ std::arch::x86_64::_MM_HINT_T0 }>(from.cast())
    }
    // SAFETY: as above.
    #[cfg(target_arch = "aarch64")]
    unsafe {
        std::arch::asm!("prfm pldl1keep, [{}]", in(reg) from, options(nostack, preserves_flags, readonly))
    }
    #[cfg(not(any(target_arch = "x86_64", target_arch = "aarch64")))]
    let _ = from;
}

/// The same, for memory that is about to be written. On aarch64 the processor is told so. On
/// x86-64 it becomes an ordinary fetch, because not all processors have an instruction for it.
#[inline(always)]
pub fn fetch_to_write<P>(to: *const P) {
    // SAFETY: as in `fetch`. On processors without the instruction it does nothing.
    #[cfg(target_arch = "x86_64")]
    unsafe {
        std::arch::x86_64::_mm_prefetch::<{ std::arch::x86_64::_MM_HINT_ET0 }>(to.cast())
    }
    // SAFETY: as in `fetch`.
    #[cfg(target_arch = "aarch64")]
    unsafe {
        std::arch::asm!("prfm pstl1keep, [{}]", in(reg) to, options(nostack, preserves_flags, readonly))
    }
    #[cfg(not(any(target_arch = "x86_64", target_arch = "aarch64")))]
    let _ = to;
}

/// Sixteen bytes, or eight. May only be used where the processor is known.
pub trait Bytes: Copy {
    fn all(value: u8) -> Self;
    /// # Safety
    /// 16 bytes must be readable, or 8 if `HALF`; the rest become zeros.
    unsafe fn read<const HALF: bool>(from: *const u8) -> Self;
    /// # Safety
    /// 16 bytes must be writable, or 8 if `HALF`.
    unsafe fn write<const HALF: bool>(self, to: *mut u8);
    /// ( self + o + 1 ) >> 1
    fn mean(self, o: Self) -> Self;
    fn minus(self, o: Self) -> Self;
    fn and(self, o: Self) -> Self;
    fn or(self, o: Self) -> Self;
    /// The bits that differ.
    fn differ(self, o: Self) -> Self;
}

/// Eight floats. No operations are fused into one, so that all paths round the same way. May
/// only be used where the processor is known, like `Lanes`.
pub trait Reals: Copy {
    fn all(value: f32) -> Self;
    fn read(from: &[f32; 8]) -> Self;
    fn plus(self, o: Self) -> Self;
    fn minus(self, o: Self) -> Self;
    fn times(self, o: Self) -> Self;
    /// Rounds to whole pixels, upwards from the middle, adds what is in `to` if `add` says so, and
    /// clips to 0..=255. The values must be within one million.
    ///
    /// # Safety
    /// Eight bytes must be readable and writable.
    unsafe fn lay(self, to: *mut u8, add: bool);
    /// Like `lay`, for two rows.
    ///
    /// # Safety
    /// Eight bytes must be readable and writable in both places.
    #[inline(always)]
    unsafe fn lay_two(rows: [Self; 2], to: [*mut u8; 2], add: bool) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            rows[0].lay(to[0], add);
            rows[1].lay(to[1], add);
        }
    }
    fn keep(self, to: &mut [f32; 8]);
}

impl Reals for [f32; 8] {
    #[inline(always)]
    fn all(value: f32) -> Self {
        [value; 8]
    }
    #[inline(always)]
    fn read(from: &[f32; 8]) -> Self {
        *from
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        std::array::from_fn(|i| self[i] + o[i])
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        std::array::from_fn(|i| self[i] - o[i])
    }
    #[inline(always)]
    fn times(self, o: Self) -> Self {
        std::array::from_fn(|i| self[i] * o[i])
    }
    #[inline(always)]
    fn keep(self, to: &mut [f32; 8]) {
        *to = self;
    }
    #[inline(always)]
    unsafe fn lay(self, to: *mut u8, add: bool) {
        // SAFETY: guaranteed by the caller.
        let to = unsafe { &mut *to.cast::<[u8; 8]>() };
        for (to, value) in to.iter_mut().zip(self) {
            let base = if add { i32::from(*to) } else { 0 };
            *to = (base + (value + 1024.5) as i32 - 1024).clamp(0, 255) as u8;
        }
    }
}

/// `N` sixteen-bit values. Comparisons give all bits set or none. The arithmetic wraps around
/// unless stated otherwise. The methods may only be called from within `Work::run`, where the
/// processor is known; that is why they are not marked `unsafe` for anything but the pointers.
pub trait Lanes: Copy {
    const N: usize;
    /// `N` 32-bit values, in the order that suits `couple` and `close`.
    type Long: Copy;
    /// Two rows interleaved.
    type Couple: Copy;
    /// Two factors, one for each row in a pair.
    type Factors: Copy;
    /// Eight floats, regardless of `N`.
    type Reals: Reals;
    /// Sixteen bytes, regardless of `N`.
    type Bytes: Bytes;
    /// `couple` interleaves the rows and takes time, so that it pays to save the pairs.
    const WEAVES: bool;

    /// Runs `work` with these registers as the widest, as a call of its own.
    ///
    /// # Safety
    /// The processor must support them.
    unsafe fn enter<W: Work>(work: W) -> W::Out;

    /// # Safety
    /// `N` values must be readable.
    unsafe fn read(from: *const i16) -> Self;
    /// # Safety
    /// `N` values must be writable.
    unsafe fn write(self, to: *mut i16);
    /// Pixels of one or two bytes.
    ///
    /// # Safety
    /// `N` pixels must be readable.
    unsafe fn read_dots<P: Copy>(from: *const P) -> Self;
    /// A byte is clipped to 0..=255, two bytes are written as they are.
    ///
    /// # Safety
    /// `N` pixels must be writable.
    unsafe fn write_dots<P: Copy>(self, to: *mut P);
    /// Only the first four.
    ///
    /// # Safety
    /// Four pixels must be writable.
    unsafe fn write_four<P: Copy>(self, to: *mut P);
    /// Four pixels, and zeros in the rest.
    ///
    /// # Safety
    /// Four pixels must be readable.
    unsafe fn read_four<P: Copy>(from: *const P) -> Self;
    /// Eight pixels from each place. Registers with eight values take only the first.
    ///
    /// # Safety
    /// Eight pixels must be readable in the places that are used.
    unsafe fn read_two<P: Copy>(from: [*const P; 2]) -> Self;
    /// And back, clipped as in `write_dots`.
    ///
    /// # Safety
    /// Eight pixels must be writable in the places that are used.
    unsafe fn write_two<P: Copy>(self, to: [*mut P; 2]);
    /// Like `write_dots`, after the average with the pixels in `with`, rounded up. Two bytes must
    /// already be clipped.
    ///
    /// # Safety
    /// `N` pixels must be readable and `N` writable.
    unsafe fn write_mean<P: Copy>(self, with: *const P, to: *mut P);
    /// Like `write_mean`, and then the average with what is in `to`.
    ///
    /// # Safety
    /// `N` pixels must be readable in both places, and writable in `to`.
    unsafe fn write_means<P: Copy>(self, with: *const P, to: *mut P);

    fn all(value: i16) -> Self;
    fn plus(self, o: Self) -> Self;
    fn minus(self, o: Self) -> Self;
    /// Stops at the largest and smallest value.
    fn plus_full(self, o: Self) -> Self;
    fn minus_full(self, o: Self) -> Self;
    fn times(self, o: Self) -> Self;
    /// ( self + o + 1 ) >> 1, unsigned.
    fn mean(self, o: Self) -> Self;
    /// ( self * o + 2^14 ) >> 15
    fn scale(self, o: Self) -> Self;
    fn least(self, o: Self) -> Self;
    fn most(self, o: Self) -> Self;
    fn above(self, o: Self) -> Self;
    fn same(self, o: Self) -> Self;
    fn and(self, o: Self) -> Self;
    fn or(self, o: Self) -> Self;
    /// `self` where the mask is not set.
    fn without(self, mask: Self) -> Self;
    fn down<const B: i32>(self) -> Self;
    /// Shifts down unsigned.
    fn fall(self, count: u32) -> Self;
    /// `table[ self ]`. Every value must be 0 to 7.
    fn pick(self, table: &[i16; 8]) -> Self;
    /// Is any bit set?
    fn any(self) -> bool;
    /// The sum of all.
    fn total(self) -> i32;
    /// Reverses the order within each group of four.
    fn swap4(self) -> Self;
    /// The first value in each group of four, in the whole group.
    fn first4(self) -> Self;
    /// All bits set in every other value, from the second.
    fn uneven() -> Self;
    /// Swaps the values two by two.
    fn swap2(self) -> Self;
    /// One bit for every two values: the highest in the second value.
    fn pairs(self) -> u32;
    /// `a` in the first eight values and `b` in the rest.
    fn halves(a: i16, b: i16) -> Self;
    /// Swaps the two in the middle of each group of four.
    fn cross4(self) -> Self;
    /// Reverses the order of all.
    fn mirror(self) -> Self;
    /// The first eight in each row, mirrored in the diagonal.
    fn turn8(block: [Self; 8]) -> [Self; 8];
    /// Four rows where each group of four is mirrored in the diagonal on its own.
    fn turn4(block: [Self; 4]) -> [Self; 4];
    /// The first group of four from `a` and then from `b`, of every eight.
    fn firsts(a: Self, b: Self) -> Self;
    /// The second group from `a` and then from `b`.
    fn seconds(a: Self, b: Self) -> Self;

    fn long(value: i32) -> Self::Long;
    fn long_plus(a: Self::Long, b: Self::Long) -> Self::Long;
    fn long_minus(a: Self::Long, b: Self::Long) -> Self::Long;
    /// Shifts down and clips to sixteen bits.
    fn close(a: Self::Long, shift: u32) -> Self;
    fn couple(a: Self, b: Self) -> Self::Couple;
    fn factors(a: i16, b: i16) -> Self::Factors;
    /// # Safety
    /// Two values must be readable.
    unsafe fn factors_at(from: *const i16) -> Self::Factors;
    /// sum + a * fa + b * fb
    fn gather(sum: Self::Long, rows: Self::Couple, by: Self::Factors) -> Self::Long;
    /// A filter along the row: the sum of `from[ x + k ]` times factor k, two factors at a time.
    /// The values are sixteen bits without reaching 32768.
    ///
    /// # Safety
    /// `N - 1 + 2 * by.len()` values must be readable.
    unsafe fn slide(from: *const i16, by: &[Self::Factors]) -> Self::Long;

    /// Factors for one-byte pixels, from -128 to 127.
    fn byte_factors(a: i8, b: i8) -> Self::Factors;
    /// The same filter over bytes, with sixteen-bit sums: 2 * `N` pixels.
    ///
    /// # Safety
    /// `2 * N - 1 + 2 * by.len()` bytes must be readable.
    unsafe fn slide_bytes(from: *const u8, by: &[Self::Factors]) -> [Self; 2];
    /// Half as many pixels.
    ///
    /// # Safety
    /// `N - 1 + 2 * by.len()` bytes must be readable.
    unsafe fn slide_half(from: *const u8, by: &[Self::Factors]) -> Self;
    /// The filter over rows that are `stride` bytes apart, with 2 * `N` pixels.
    ///
    /// # Safety
    /// `2 * N` bytes must be readable in `2 * by.len()` rows.
    unsafe fn drop_bytes(from: *const u8, stride: usize, by: &[Self::Factors]) -> [Self; 2];
    /// Half as many pixels.
    ///
    /// # Safety
    /// `N` bytes must be readable in `2 * by.len()` rows.
    unsafe fn drop_half(from: *const u8, stride: usize, by: &[Self::Factors]) -> Self;
    /// `N` bytes from two rows, interleaved for `gather_woven`.
    ///
    /// # Safety
    /// `N` bytes must be readable in both.
    unsafe fn weave_half(a: *const u8, b: *const u8) -> Self;
    /// sum + a * fa + b * fb, for rows from `weave_half`.
    fn gather_woven(self, rows: Self, by: Self::Factors) -> Self;

    /// Two rows of 2 * `N` bytes times one factor each, summed.
    ///
    /// # Safety
    /// 2 * `N` bytes must be readable in both.
    unsafe fn mix_bytes(a: *const u8, b: *const u8, by: Self::Factors) -> [Self; 2];
    /// Half as many bytes.
    ///
    /// # Safety
    /// `N` bytes must be readable in both.
    unsafe fn mix_half(a: *const u8, b: *const u8, by: Self::Factors) -> Self;
    /// Each byte and the next times one factor each, summed: eight from each place, as in
    /// `read_two`.
    ///
    /// # Safety
    /// Sixteen bytes must be readable in the places that are used.
    unsafe fn beside_two(from: [*const u8; 2], by: Self::Factors) -> Self;
    /// The filter 1, -5, 20, 20, -5, 1 along the row: `N` sums from `N` + 5 bytes.
    ///
    /// # Safety
    /// `N` + 5 bytes must be readable.
    #[inline(always)]
    unsafe fn six_beside(from: *const u8) -> Self {
        // SAFETY: guaranteed by the caller.
        let [a, b, c, d, e, f] = unsafe {
            [
                Self::read_dots(from),
                Self::read_dots(from.add(1)),
                Self::read_dots(from.add(2)),
                Self::read_dots(from.add(3)),
                Self::read_dots(from.add(4)),
                Self::read_dots(from.add(5)),
            ]
        };
        a.plus(f).plus(c.plus(d).times(Self::all(20))).minus(b.plus(e).times(Self::all(5)))
    }
    /// Four bytes from each of eight rows, `along` apart, in the places that `read_two` reads. The
    /// result is the four columns.
    ///
    /// # Safety
    /// Four bytes must be readable in eight rows in the places that are used.
    unsafe fn read_columns(from: [*const u8; 2], along: usize) -> [Self; 4];
    /// Two columns back, clipped to bytes.
    ///
    /// # Safety
    /// Two bytes must be writable in eight rows in the places that are used.
    unsafe fn write_columns(columns: [Self; 2], to: [*mut u8; 2], along: usize);
    /// 2 * `N` values clipped to bytes.
    ///
    /// # Safety
    /// 2 * `N` bytes must be writable.
    unsafe fn write_bytes(rows: [Self; 2], to: *mut u8);

    /// ( self + 16 ) >> 5, for values that do not wrap around.
    #[inline(always)]
    fn round5(self) -> Self {
        self.plus(Self::all(16)).down::<5>()
    }
    #[inline(always)]
    fn abs(self) -> Self {
        self.most(Self::all(0).minus(self))
    }
    /// |self - o|
    #[inline(always)]
    fn apart(self, o: Self) -> Self {
        self.most(o).minus(self.least(o))
    }
    #[inline(always)]
    fn within(self, low: Self, high: Self) -> Self {
        self.most(low).least(high)
    }
    /// `yes` where the mask is set, otherwise `self`.
    #[inline(always)]
    fn choose(self, yes: Self, mask: Self) -> Self {
        yes.and(mask).or(self.without(mask))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Every operation against ordinary integers, with random values and extremes.
    struct Check<'a>([&'a [i16; 64]; 2]);

    impl Work for Check<'_> {
        type Out = ();
        fn plain(self) {}
        #[inline(always)]
        unsafe fn run<V: Lanes, H: Lanes>(self) {
            assert!(H::N == 8);
            // SAFETY: guaranteed by the caller.
            unsafe {
                check::<V>(self.0);
                check::<H>(self.0);
            }
        }
    }

    /// # Safety
    /// The processor must support `V`.
    #[inline(always)]
    unsafe fn check<V: Lanes>([a, b]: [&[i16; 64]; 2]) {
        let n = V::N;
        // SAFETY: the arrays are 64 long, and the most that is read is 2 * 16 + 7.
        unsafe {
            let (x, y) = (V::read(a.as_ptr()), V::read(b.as_ptr()));
            let out = |v: V| {
                let mut out = [0i16; 16];
                v.write(out.as_mut_ptr());
                out
            };
            let same = |what: &str, v: V, f: &dyn Fn(usize) -> i16| {
                let got = out(v);
                for i in 0..n {
                    assert_eq!(got[i], f(i), "{what}, plats {i}: {} och {}", a[i], b[i]);
                }
            };
            let wide = |i: usize| (i32::from(a[i]), i32::from(b[i]));
            let clip = |v: i32| v.clamp(-32768, 32767) as i16;
            let mask = |yes: bool| -i16::from(yes);
            same("plus", x.plus(y), &|i| a[i].wrapping_add(b[i]));
            same("minus", x.minus(y), &|i| a[i].wrapping_sub(b[i]));
            same("plus_full", x.plus_full(y), &|i| a[i].saturating_add(b[i]));
            same("minus_full", x.minus_full(y), &|i| a[i].saturating_sub(b[i]));
            same("mean", x.mean(y), &|i| ((a[i] as u16 as u32 + b[i] as u16 as u32 + 1) >> 1) as i16);
            same("times", x.times(y), &|i| a[i].wrapping_mul(b[i]));
            let positive = y.within(V::all(0), V::all(16384));
            same("scale", x.scale(positive), &|i| ((wide(i).0 * wide(i).1.clamp(0, 16384) + (1 << 14)) >> 15) as i16);
            same("least", x.least(y), &|i| a[i].min(b[i]));
            same("most", x.most(y), &|i| a[i].max(b[i]));
            same("above", x.above(y), &|i| mask(a[i] > b[i]));
            same("same", x.same(y), &|i| mask(a[i] == b[i]));
            same("and", x.and(y), &|i| a[i] & b[i]);
            same("or", x.or(y), &|i| a[i] | b[i]);
            same("without", x.without(y), &|i| a[i] & !b[i]);
            same("down", x.down::<3>(), &|i| a[i] >> 3);
            same("swap4", x.swap4(), &|i| a[i ^ 3]);
            same("cross4", x.cross4(), &|i| a[[i, i + 1, i.wrapping_sub(1), i][i % 4]]);
            same("uneven", V::uneven(), &|i| mask(i % 2 == 1));
            same("swap2", x.swap2(), &|i| a[i ^ 1]);
            same("halves", V::halves(a[0], a[1]), &|i| a[i / 8]);
            assert_eq!(x.pairs(), (0..n / 2).fold(0, |bits, i| bits | u32::from(a[2 * i + 1] < 0) << i));
            for count in [1, 6] {
                same("fall", x.fall(count), &|i| (a[i] as u16 >> count) as i16);
            }
            let table: &[i16; 8] = b[..8].try_into().unwrap();
            same("pick", x.and(V::all(7)).pick(table), &|i| table[a[i] as usize & 7]);
            same("first4", x.first4(), &|i| a[i & !3]);
            same("mirror", x.mirror(), &|i| a[n - 1 - i]);
            assert_eq!(x.any(), a[..n].iter().any(|&v| v != 0));
            assert!(!V::all(0).any());
            assert_eq!(x.total(), a[..n].iter().map(|&v| i32::from(v)).sum::<i32>());
            let block = V::turn8(std::array::from_fn(|r| V::read(a[r * 7..].as_ptr())));
            for (c, line) in block.into_iter().enumerate() {
                let line = out(line);
                for r in 0..8 {
                    assert_eq!(line[r], a[r * 7 + c], "turn8 {r},{c}");
                }
            }
            let block = V::turn4(std::array::from_fn(|r| V::read(a[r * 7..].as_ptr())));
            for (c, line) in block.into_iter().enumerate() {
                same("turn4", line, &|i| a[(i % 4) * 7 + (i & !3) + c]);
            }
            same("firsts", V::firsts(x, y), &|i| if i & 4 == 0 { a[i] } else { b[i - 4] });
            same("seconds", V::seconds(x, y), &|i| if i & 4 == 0 { a[i + 4] } else { b[i] });
            for shift in [1, 7, 12] {
                let (fa, fb) = (b[40], b[41] | 1);
                let sum = V::gather(V::long(1 << (shift - 1)), V::couple(x, y), V::factors(fa, fb));
                let one = |i: usize| (1i32 << (shift - 1)).wrapping_add(wide(i).0 * i32::from(fa)).wrapping_add(wide(i).1 * i32::from(fb));
                let again = V::gather(V::long(1 << (shift - 1)), V::couple(x, y), V::factors_at([fa, fb].as_ptr()));
                assert_eq!(out(V::close(sum, shift)), out(V::close(again, shift)));
                same("gather", V::close(sum, shift), &|i| clip(one(i) >> shift));
                let more = V::long_minus(V::long_plus(sum, sum), V::long(5));
                same("long", V::close(more, shift), &|i| clip(one(i).wrapping_mul(2).wrapping_sub(5) >> shift));
            }
            // The pixels: bytes and words, which are at most 4095.
            let bytes: Vec<u8> = a.iter().map(|&v| v as u8).collect();
            let words: Vec<u16> = a.iter().map(|&v| v as u16 & 4095).collect();
            same("read_dots 8", V::read_dots(bytes.as_ptr()), &|i| i16::from(bytes[i]));
            same("read_dots 16", V::read_dots(words.as_ptr()), &|i| words[i] as i16);
            same("read_four 8", V::read_four(bytes.as_ptr()), &|i| if i < 4 { i16::from(bytes[i]) } else { 0 });
            same("read_four 16", V::read_four(words.as_ptr()), &|i| if i < 4 { words[i] as i16 } else { 0 });
            let (mut eight, mut sixteen) = ([0u8; 16], [0u16; 16]);
            x.write_dots(eight.as_mut_ptr());
            x.write_dots(sixteen.as_mut_ptr());
            for i in 0..n {
                assert_eq!(eight[i], a[i].clamp(0, 255) as u8);
                assert_eq!(sixteen[i], a[i] as u16);
            }
            let (mut eight, mut sixteen) = ([0u8; 40], [0u16; 40]);
            x.write_four(eight.as_mut_ptr());
            x.write_four(sixteen.as_mut_ptr());
            let kept = x.within(V::all(0), V::all(4095));
            x.write_mean(bytes[20..].as_ptr(), eight[20..].as_mut_ptr());
            kept.write_mean(words[20..].as_ptr(), sixteen[20..].as_mut_ptr());
            let (mut twice, mut twices) = ([0u8; 16], [0u16; 16]);
            (twice[..n].copy_from_slice(&bytes[40..40 + n]), twices[..n].copy_from_slice(&words[40..40 + n]));
            x.write_means(bytes[20..].as_ptr(), twice.as_mut_ptr());
            kept.write_means(words[20..].as_ptr(), twices.as_mut_ptr());
            for i in 0..n {
                assert_eq!(u16::from(twice[i]), (u16::from(eight[20 + i]) + u16::from(bytes[40 + i]) + 1) >> 1);
                assert_eq!(twices[i], (sixteen[20 + i] + words[40 + i] + 1) >> 1);
            }
            for i in 0..n {
                let (one, two) = (a[i].clamp(0, 255) as u8, a[i] as u16);
                assert_eq!((eight[i], sixteen[i]), if i < 4 { (one, two) } else { (0, 0) });
                assert_eq!(eight[20 + i], ((u16::from(one) + u16::from(bytes[20 + i]) + 1) >> 1) as u8);
                assert_eq!(sixteen[20 + i], (a[i].clamp(0, 4095) as u16 + words[20 + i] + 1) >> 1);
            }
            same("read_two 8", V::read_two([bytes.as_ptr(), bytes[30..].as_ptr()]), &|i| i16::from(bytes[if i < 8 { i } else { 22 + i }]));
            same("read_two 16", V::read_two([words.as_ptr(), words[30..].as_ptr()]), &|i| words[if i < 8 { i } else { 22 + i }] as i16);
            let (mut eight, mut sixteen) = ([[0u8; 8]; 2], [[0u16; 8]; 2]);
            let [one, two] = &mut eight;
            x.write_two([one.as_mut_ptr(), two.as_mut_ptr()]);
            let [one, two] = &mut sixteen;
            x.write_two([one.as_mut_ptr(), two.as_mut_ptr()]);
            for i in 0..n {
                assert_eq!((eight[i / 8][i % 8], sixteen[i / 8][i % 8]), (a[i].clamp(0, 255) as u8, a[i] as u16));
            }
            for (fa, fb) in [(32, 32), (-13, 77), (127, -63)] {
                let mixed = V::mix_bytes(bytes.as_ptr(), bytes[31..].as_ptr(), V::byte_factors(fa, fb));
                for (half, line) in mixed.into_iter().enumerate() {
                    same("mix_bytes", line, &|i| (i32::from(bytes[half * n + i]) * i32::from(fa) + i32::from(bytes[31 + half * n + i]) * i32::from(fb)) as i16);
                }
            }
            same("mix_half", V::mix_half(bytes.as_ptr(), bytes[31..].as_ptr(), V::byte_factors(-13, 77)), &|i| (i32::from(bytes[i]) * -13 + i32::from(bytes[31 + i]) * 77) as i16);
            let two = [bytes.as_ptr(), bytes[23..].as_ptr()];
            let beside = V::beside_two(two, V::byte_factors(5, 3));
            same("beside_two", beside, &|i| {
                let at = if i < 8 { i } else { 15 + i };
                i16::from(bytes[at]) * 5 + i16::from(bytes[at + 1]) * 3
            });
            same("round5", x.minus_full(V::all(16)).round5(), &|i| (a[i].saturating_sub(16) + 16) >> 5);
            // Exactly as long as may be read.
            let line = bytes[7..12 + n].to_vec();
            same("six_beside", V::six_beside(line.as_ptr()), &|i| [1, -5, 20, 20, -5, 1].iter().zip(&line[i..]).map(|(&t, &v)| t * i16::from(v)).sum());
            for (c, column) in V::read_columns(two, 5).into_iter().enumerate() {
                same("read_columns", column, &|i| i16::from(bytes[if i < 8 { 5 * i } else { 23 + 5 * (i - 8) } + c]));
            }
            let mut rows = [[9u8; 24]; 2];
            let [one, two] = &mut rows;
            V::write_columns([x, y], [one.as_mut_ptr(), two.as_mut_ptr()], 3);
            for i in 0..n {
                let line = &rows[i / 8][3 * (i % 8)..][..3];
                assert_eq!(line, [a[i].clamp(0, 255) as u8, b[i].clamp(0, 255) as u8, 9], "write_columns {i}");
            }
            let mut all = [0u8; 32];
            V::write_bytes([x, y], all.as_mut_ptr());
            for i in 0..2 * n {
                assert_eq!(all[i], if i < n { a[i] } else { b[i - n] }.clamp(0, 255) as u8, "write_bytes {i}");
            }
            // The filters: the sum of the factors' magnitudes is at most 128.
            for taps in [[-1i8, 4, -11, 40, 40, -11, 4, -1], [-4, 36, 36, -4, 0, 0, 0, 0]] {
                let count = taps.iter().rposition(|&t| t != 0).unwrap() / 2 + 1;
                let two: Vec<_> = taps.chunks(2).take(count).map(|t| V::byte_factors(t[0], t[1])).collect();
                let four: Vec<_> = taps.chunks(2).take(count).map(|t| V::factors(t[0].into(), t[1].into())).collect();
                let sum = |at: &dyn Fn(usize) -> i32| taps.iter().enumerate().map(|(k, &t)| if t == 0 { 0 } else { i32::from(t) * at(k) }).sum::<i32>();
                same("slide", V::close(V::slide(words.as_ptr().cast(), &four), 2), &|i| clip(sum(&|k| words[i + k].into()) >> 2));
                let [low, high] = V::slide_bytes(bytes.as_ptr(), &two);
                same("slide_bytes", low, &|i| sum(&|k| bytes[i + k].into()) as i16);
                same("slide_bytes", high, &|i| sum(&|k| bytes[n + i + k].into()) as i16);
                same("slide_half", V::slide_half(bytes.as_ptr(), &two), &|i| sum(&|k| bytes[i + k].into()) as i16);
                let [low, high] = V::drop_bytes(bytes.as_ptr(), 3, &two);
                same("drop_bytes", low, &|i| sum(&|k| bytes[i + 3 * k].into()) as i16);
                same("drop_bytes", high, &|i| sum(&|k| bytes[n + i + 3 * k].into()) as i16);
                same("drop_half", V::drop_half(bytes.as_ptr(), 3, &two), &|i| sum(&|k| bytes[i + 3 * k].into()) as i16);
                let woven = |k: usize| V::weave_half(bytes.as_ptr().add(6 * k), bytes.as_ptr().add(6 * k + 3));
                let gathered = (0..two.len()).fold(V::all(0), |sum, k| sum.gather_woven(woven(k), two[k]));
                same("gather_woven", gathered, &|i| sum(&|k| bytes[i + 3 * k].into()) as i16);
            }
        }
    }

    #[test]
    fn räknesätten_ger_samma_som_vanliga_heltal() {
        let mut state = 0x2545_f491_4f6c_dd1du64;
        let mut next = || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state
        };
        let edges = [0, 1, -1, 32767, -32768, 255, 256, -32767, 16384];
        for path in Path::all() {
            for _ in 0..2000 {
                let [a, b] = [(); 2].map(|()| {
                    std::array::from_fn::<i16, 64, _>(|_| match next() % 4 {
                        0 => edges[next() as usize % edges.len()],
                        1 => (next() % 512) as i16 - 256,
                        _ => next() as i16,
                    })
                });
                path.run(Check([&a, &b]));
            }
        }
    }

    #[test]
    fn vägen_väljs_en_gång() {
        assert!(Path::all().contains(&Path::chosen()));
        assert_eq!(Path::all()[0], Path::PLAIN);
    }
}
