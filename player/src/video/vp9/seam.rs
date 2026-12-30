//! The deblocking filter for eight bits (8.8.5), with one byte per pixel. Then 16
//! or 32 pixels fit in a register, and only the wide filters need more.
use super::filter::{TWO, WHOLE};

/// Pixels in a row, in units of eight. A mask has all bits set or none.
pub trait Dots: Copy {
    /// The same pixels with sixteen bits each.
    type Words: Copy;
    /// # Safety
    /// All the pixels must be readable.
    unsafe fn load(from: *const u8) -> Self;
    /// # Safety
    /// All the pixels must be writable.
    unsafe fn store(self, to: *mut u8);
    fn all(value: u8) -> Self;
    /// One byte for each unit, the lowest first.
    fn spread(values: u32) -> Self;
    /// Without going past 255 or below 0.
    fn plus_full(self, o: Self) -> Self;
    fn minus_full(self, o: Self) -> Self;
    /// Signed, from -128 to 127.
    fn plus_signed(self, o: Self) -> Self;
    fn minus_signed(self, o: Self) -> Self;
    fn plus(self, o: Self) -> Self;
    fn minus(self, o: Self) -> Self;
    fn most(self, o: Self) -> Self;
    fn mean(self, o: Self) -> Self;
    fn same(self, o: Self) -> Self;
    fn and(self, o: Self) -> Self;
    fn or(self, o: Self) -> Self;
    fn turn_sign(self) -> Self;
    /// `self` where the mask is not set.
    fn without(self, mask: Self) -> Self;
    fn down<const N: i32>(self) -> Self;
    fn any(self) -> bool;
    /// `yes` where the mask is set, otherwise `self`.
    #[inline(always)]
    fn choose(self, yes: Self, mask: Self) -> Self {
        yes.and(mask).or(self.without(mask))
    }
    fn words(self) -> Self::Words;
    fn word(value: i16) -> Self::Words;
    fn add(a: Self::Words, b: Self::Words) -> Self::Words;
    fn sub(a: Self::Words, b: Self::Words) -> Self::Words;
    /// Shifted down and packed to bytes again.
    fn close<const N: i32>(words: Self::Words) -> Self;
    /// Eight columns side by side, with one row for each pixel.
    ///
    /// # Safety
    /// The pixels must be readable, and eight more on each row.
    unsafe fn columns(from: *const u8, stride: usize) -> [Self; 8];
    /// # Safety
    /// The pixels must be writable.
    unsafe fn put_columns(columns: [Self; 8], to: *mut u8, stride: usize);
    /// # Safety
    /// The pixels must be writable.
    unsafe fn put_four(columns: [Self; 4], to: *mut u8, stride: usize);

    #[inline(always)]
    fn apart(self, o: Self) -> Self {
        self.minus_full(o).or(o.minus_full(self))
    }
}

/// The edges in some units side by side. One byte for each unit in all
/// three: the width as in `filter::Square`, the strength and its limit.
#[derive(Clone, Copy)]
pub struct Seams {
    pub kinds: u32,
    pub levels: u32,
    pub limits: u32,
}

/// Filters along an edge, which is at `at`: vertical if `UPRIGHT`.
///
/// # Safety
/// Eight pixels on each side must exist, four when none is the widest.
#[inline(always)]
pub unsafe fn seam<D: Dots, const UPRIGHT: bool>(at: *mut u8, stride: usize, s: Seams) {
    // SAFETY: promised by the caller, applies to all blocks in the function.
    let [p3, p2, p1, p0, q0, q1, q2, q3] = unsafe {
        if UPRIGHT {
            D::columns(at.sub(4), stride)
        } else {
            let a = at.sub(4 * stride);
            let b = at;
            [
                D::load(a),
                D::load(a.add(stride)),
                D::load(a.add(2 * stride)),
                D::load(a.add(3 * stride)),
                D::load(b),
                D::load(b.add(stride)),
                D::load(b.add(2 * stride)),
                D::load(b.add(3 * stride)),
            ]
        }
    };
    let (zero, one) = (D::all(0), D::all(1));
    let kinds = D::spread(s.kinds);
    let (level, limit) = (D::spread(s.levels), D::spread(s.limits));
    // 2 * (level + 2) + limit, at most 193.
    let edge = level.plus(level).plus(D::all(4)).plus(limit);
    let thresh = level.down::<4>();
    let (inner_p, inner_q) = (p1.apart(p0), q1.apart(q0));
    let inner = inner_p.most(inner_q);
    let steps = inner.most(p3.apart(p2).most(p2.apart(p1))).most(q2.apart(q1).most(q3.apart(q2)));
    let across = p0.apart(q0);
    let across = across.plus_full(across).plus_full(p1.apart(q1).down::<1>());
    let still = steps.minus_full(limit).or(across.minus_full(edge)).or(kinds.same(zero));
    let moving = still.same(zero);
    if !moving.any() {
        return;
    }
    let mut flat3 = zero;
    // The largest width is 3, so the byte has only two bits.
    if s.kinds & 0x0202_0202 != 0 {
        let most = inner.most(p2.apart(p0).most(p3.apart(p0))).most(q2.apart(q0).most(q3.apart(q0)));
        flat3 = most.minus_full(one).same(zero).and(moving).without(kinds.minus_full(one).same(zero));
    }
    // 8.8.5.2
    let calm = inner.minus_full(thresh).same(zero);
    let [ps1, ps0, qs0, qs1] = [p1.turn_sign(), p0.turn_sign(), q0.turn_sign(), q1.turn_sign()];
    let apart = qs0.minus_signed(ps0);
    let filter = ps1.minus_signed(qs1).without(calm);
    let filter = filter.plus_signed(apart).plus_signed(apart).plus_signed(apart).and(moving);
    // With 16 more, so that the numbers are positive.
    let bias = D::all(16);
    let a = filter.plus_signed(D::all(4)).turn_sign().down::<3>();
    let b = filter.plus_signed(D::all(3)).turn_sign().down::<3>();
    let c = a.mean(bias).minus(bias).and(calm);
    let (a, b) = (a.minus(bias), b.minus(bias));
    let n1 = ps1.plus_signed(c).turn_sign();
    let n0 = ps0.plus_signed(b).turn_sign();
    let m0 = qs0.minus_signed(a).turn_sign();
    let m1 = qs1.minus_signed(c).turn_sign();
    if !flat3.any() {
        // SAFETY: see above.
        unsafe {
            if UPRIGHT {
                D::put_four([n1, n0, m0, m1], at.sub(2), stride);
            } else {
                n1.store(at.sub(2 * stride));
                n0.store(at.sub(stride));
                m0.store(at);
                m1.store(at.add(stride));
            }
        }
        return;
    }
    let near = [p3, p2, p1, p0, q0, q1, q2, q3];
    let mut out = [p3, p2, n1, n0, m0, m1, q2, q3];
    smooth::<D, 8, 3, 3>(&near, &mut out, flat3);
    if s.kinds & (s.kinds >> 1) & 0x0101_0101 != 0 {
        // SAFETY: some unit is the widest, so eight pixels exist.
        let (far_p, far_q) = unsafe {
            if UPRIGHT {
                let [a, b, c, d, ..] = D::columns(at.sub(8), stride);
                let [.., e, f, g, h] = D::columns(at, stride);
                ([a, b, c, d], [e, f, g, h])
            } else {
                let (a, b) = (at.sub(8 * stride), at.add(4 * stride));
                (
                    [D::load(a), D::load(a.add(stride)), D::load(a.add(2 * stride)), D::load(a.add(3 * stride))],
                    [D::load(b), D::load(b.add(stride)), D::load(b.add(2 * stride)), D::load(b.add(3 * stride))],
                )
            }
        };
        let most_p = far_p[0].apart(p0).most(far_p[1].apart(p0)).most(far_p[2].apart(p0).most(far_p[3].apart(p0)));
        let most_q = far_q[0].apart(q0).most(far_q[1].apart(q0)).most(far_q[2].apart(q0).most(far_q[3].apart(q0)));
        let flat7 = most_p.most(most_q).minus_full(one).same(zero).and(flat3).and(kinds.same(D::all(WHOLE)));
        if flat7.any() {
            let old = [
                far_p[0], far_p[1], far_p[2], far_p[3], p3, p2, p1, p0, q0, q1, q2, q3, far_q[0], far_q[1], far_q[2], far_q[3],
            ];
            let mut new = old;
            new[4..12].copy_from_slice(&out);
            smooth::<D, 16, 7, 4>(&old, &mut new, flat7);
            // SAFETY: see above.
            unsafe {
                if UPRIGHT {
                    let [a, b, c, d, e, f, g, h, i, j, k, l, m, n, o, p] = new;
                    D::put_columns([a, b, c, d, e, f, g, h], at.sub(8), stride);
                    D::put_columns([i, j, k, l, m, n, o, p], at, stride);
                } else {
                    let first = at.sub(8 * stride);
                    let mut i = 1;
                    while i < 15 {
                        new[i].store(first.add(i * stride));
                        i += 1;
                    }
                }
            }
            return;
        }
    }
    // SAFETY: see above.
    unsafe {
        if UPRIGHT {
            D::put_columns(out, at.sub(4), stride);
        } else {
            let first = at.sub(4 * stride);
            let mut i = 1;
            while i < 7 {
                out[i].store(first.add(i * stride));
                i += 1;
            }
        }
    }
}

/// 8.8.5.3: the average of the `2 * REACH + 1` pixels around each pixel and
/// the pixel itself, where the mask is set. `TWICE` is `2 * REACH + 2`.
#[inline(always)]
fn smooth<D: Dots, const TWICE: usize, const REACH: usize, const SHIFT: i32>(from: &[D; TWICE], to: &mut [D; TWICE], mask: D) {
    let mut wide = [D::word(0); TWICE];
    let mut i = 0;
    while i < TWICE {
        wide[i] = from[i].words();
        i += 1;
    }
    // The window moves one pixel at a time. Outside it is the last pixel.
    let mut sum = D::word(REACH as i16 + 1);
    let mut j = 0;
    while j < REACH {
        sum = D::add(sum, wide[0]);
        j += 1;
    }
    j = 1;
    while j <= REACH + 1 {
        sum = D::add(sum, wide[j]);
        j += 1;
    }
    let mut i = 1;
    while i < TWICE - 1 {
        to[i] = to[i].choose(D::close::<SHIFT>(D::add(sum, wide[i])), mask);
        let (new, old) = (i + REACH + 1, i.saturating_sub(REACH));
        sum = D::sub(D::add(sum, wide[if new < TWICE { new } else { TWICE - 1 }]), wide[old]);
        i += 1;
    }
}

const _: () = assert!(TWO == 2 && WHOLE == 3);

/// Plain code.
#[derive(Clone, Copy)]
pub struct Array([u8; 16]);

impl Array {
    #[inline(always)]
    fn with(self, o: Self, f: impl Fn(u8, u8) -> u8) -> Self {
        Self(std::array::from_fn(|i| f(self.0[i], o.0[i])))
    }
}

impl Dots for Array {
    type Words = [i16; 16];
    #[inline(always)]
    unsafe fn load(from: *const u8) -> Self {
        // SAFETY: promised by the caller.
        Self(unsafe { from.cast::<[u8; 16]>().read_unaligned() })
    }
    #[inline(always)]
    unsafe fn store(self, to: *mut u8) {
        // SAFETY: promised by the caller.
        unsafe { to.cast::<[u8; 16]>().write_unaligned(self.0) }
    }
    #[inline(always)]
    fn all(value: u8) -> Self {
        Self([value; 16])
    }
    #[inline(always)]
    fn spread(values: u32) -> Self {
        Self(std::array::from_fn(|i| (values >> (i & !7)) as u8))
    }
    #[inline(always)]
    fn plus_full(self, o: Self) -> Self {
        self.with(o, u8::saturating_add)
    }
    #[inline(always)]
    fn minus_full(self, o: Self) -> Self {
        self.with(o, u8::saturating_sub)
    }
    #[inline(always)]
    fn plus_signed(self, o: Self) -> Self {
        self.with(o, |a, b| (a as i8).saturating_add(b as i8) as u8)
    }
    #[inline(always)]
    fn minus_signed(self, o: Self) -> Self {
        self.with(o, |a, b| (a as i8).saturating_sub(b as i8) as u8)
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        self.with(o, u8::wrapping_add)
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        self.with(o, u8::wrapping_sub)
    }
    #[inline(always)]
    fn most(self, o: Self) -> Self {
        self.with(o, u8::max)
    }
    #[inline(always)]
    fn mean(self, o: Self) -> Self {
        self.with(o, |a, b| ((u16::from(a) + u16::from(b) + 1) >> 1) as u8)
    }
    #[inline(always)]
    fn same(self, o: Self) -> Self {
        self.with(o, |a, b| if a == b { 255 } else { 0 })
    }
    #[inline(always)]
    fn and(self, o: Self) -> Self {
        self.with(o, |a, b| a & b)
    }
    #[inline(always)]
    fn or(self, o: Self) -> Self {
        self.with(o, |a, b| a | b)
    }
    #[inline(always)]
    fn turn_sign(self) -> Self {
        Self(self.0.map(|v| v ^ 0x80))
    }
    #[inline(always)]
    fn without(self, mask: Self) -> Self {
        self.with(mask, |a, b| a & !b)
    }
    #[inline(always)]
    fn down<const N: i32>(self) -> Self {
        Self(self.0.map(|v| v >> N))
    }
    #[inline(always)]
    fn any(self) -> bool {
        self.0 != [0; 16]
    }
    #[inline(always)]
    fn words(self) -> [i16; 16] {
        self.0.map(i16::from)
    }
    #[inline(always)]
    fn word(value: i16) -> [i16; 16] {
        [value; 16]
    }
    #[inline(always)]
    fn add(a: [i16; 16], b: [i16; 16]) -> [i16; 16] {
        std::array::from_fn(|i| a[i].wrapping_add(b[i]))
    }
    #[inline(always)]
    fn sub(a: [i16; 16], b: [i16; 16]) -> [i16; 16] {
        std::array::from_fn(|i| a[i].wrapping_sub(b[i]))
    }
    #[inline(always)]
    fn close<const N: i32>(words: [i16; 16]) -> Self {
        Self(words.map(|v| (v >> N) as u8))
    }
    #[inline(always)]
    unsafe fn columns(from: *const u8, stride: usize) -> [Self; 8] {
        // SAFETY: promised by the caller.
        std::array::from_fn(|x| Self(std::array::from_fn(|y| unsafe { from.add(y * stride + x).read() })))
    }
    #[inline(always)]
    unsafe fn put_columns(columns: [Self; 8], to: *mut u8, stride: usize) {
        for y in 0..16 {
            let row: [u8; 8] = std::array::from_fn(|x| columns[x].0[y]);
            // SAFETY: promised by the caller.
            unsafe { to.add(y * stride).cast::<[u8; 8]>().write_unaligned(row) };
        }
    }
    #[inline(always)]
    unsafe fn put_four(columns: [Self; 4], to: *mut u8, stride: usize) {
        for y in 0..16 {
            let row: [u8; 4] = std::array::from_fn(|x| columns[x].0[y]);
            // SAFETY: promised by the caller.
            unsafe { to.add(y * stride).cast::<[u8; 4]>().write_unaligned(row) };
        }
    }
}

#[cfg(target_arch = "x86_64")]
pub mod x86 {
    use super::Dots;
    use crate::video::vp9::x86::{to_bytes, to_bytes_wide};
    use std::arch::x86_64::*;

    /// Sixteen pixels. With `VEX` AVX2 exists, and the wide numbers are in a
    /// double register.
    #[derive(Clone, Copy)]
    pub struct Sse(__m128i);
    #[derive(Clone, Copy)]
    pub struct Avx(__m128i);
    /// Thirty-two pixels, two times sixteen.
    #[derive(Clone, Copy)]
    pub struct Wide(__m256i);

    // SSE2 always exists on x86-64, and the other two are used only where AVX2
    // exists. `unsafe` otherwise concerns the pointers.
    macro_rules! dots {
        ($me:ty, $words:ty, $load:ident, $store:ident, $set:ident, $adds:ident, $subs:ident, $addsi:ident, $subsi:ident,
         $add:ident, $sub:ident, $max:ident, $avg:ident, $eq:ident, $and:ident, $or:ident, $xor:ident, $andnot:ident, $srl:ident, $mask:ident,
         { $($own:tt)* }) => {
            impl Dots for $me {
                type Words = $words;
                #[inline(always)]
                unsafe fn load(from: *const u8) -> Self {
                    // SAFETY: promised by the caller.
                    Self(unsafe { $load(from.cast()) })
                }
                #[inline(always)]
                unsafe fn store(self, to: *mut u8) {
                    // SAFETY: promised by the caller.
                    unsafe { $store(to.cast(), self.0) }
                }
                #[inline(always)]
                fn all(value: u8) -> Self {
                    Self(unsafe { $set(value as i8) })
                }
                #[inline(always)]
                fn plus_full(self, o: Self) -> Self {
                    Self(unsafe { $adds(self.0, o.0) })
                }
                #[inline(always)]
                fn minus_full(self, o: Self) -> Self {
                    Self(unsafe { $subs(self.0, o.0) })
                }
                #[inline(always)]
                fn plus_signed(self, o: Self) -> Self {
                    Self(unsafe { $addsi(self.0, o.0) })
                }
                #[inline(always)]
                fn minus_signed(self, o: Self) -> Self {
                    Self(unsafe { $subsi(self.0, o.0) })
                }
                #[inline(always)]
                fn plus(self, o: Self) -> Self {
                    Self(unsafe { $add(self.0, o.0) })
                }
                #[inline(always)]
                fn minus(self, o: Self) -> Self {
                    Self(unsafe { $sub(self.0, o.0) })
                }
                #[inline(always)]
                fn most(self, o: Self) -> Self {
                    Self(unsafe { $max(self.0, o.0) })
                }
                #[inline(always)]
                fn mean(self, o: Self) -> Self {
                    Self(unsafe { $avg(self.0, o.0) })
                }
                #[inline(always)]
                fn same(self, o: Self) -> Self {
                    Self(unsafe { $eq(self.0, o.0) })
                }
                #[inline(always)]
                fn and(self, o: Self) -> Self {
                    Self(unsafe { $and(self.0, o.0) })
                }
                #[inline(always)]
                fn or(self, o: Self) -> Self {
                    Self(unsafe { $or(self.0, o.0) })
                }
                #[inline(always)]
                fn turn_sign(self) -> Self {
                    Self(unsafe { $xor(self.0, $set(-128)) })
                }
                #[inline(always)]
                fn without(self, mask: Self) -> Self {
                    Self(unsafe { $andnot(mask.0, self.0) })
                }
                #[inline(always)]
                fn down<const N: i32>(self) -> Self {
                    Self(unsafe { $and($srl::<N>(self.0), $set((0xffu8 >> N) as i8)) })
                }
                #[inline(always)]
                fn any(self) -> bool {
                    unsafe { $mask(self.0) != 0 }
                }
                $($own)*
            }
        };
    }

    /// Sixteen rows of eight pixels become eight columns of sixteen.
    macro_rules! turns {
        () => {
            #[inline(always)]
            unsafe fn columns(from: *const u8, stride: usize) -> [Self; 8] {
                // SAFETY: promised by the caller.
                unsafe {
                    let mut r = [_mm_setzero_si128(); 8];
                    let mut i = 0;
                    while i < 8 {
                        let a = _mm_loadl_epi64(from.add(i * stride).cast());
                        let b = _mm_loadl_epi64(from.add((i + 8) * stride).cast());
                        r[i] = _mm_unpacklo_epi8(a, b);
                        i += 1;
                    }
                    // Rows i and i + 8 alternate; three more rounds.
                    let r = round(round(round(r)));
                    [Self(r[0]), Self(r[1]), Self(r[2]), Self(r[3]), Self(r[4]), Self(r[5]), Self(r[6]), Self(r[7])]
                }
            }
            #[inline(always)]
            unsafe fn put_columns(c: [Self; 8], to: *mut u8, stride: usize) {
                // SAFETY: promised by the caller.
                unsafe {
                    let r = round(round(round([c[0].0, c[1].0, c[2].0, c[3].0, c[4].0, c[5].0, c[6].0, c[7].0])));
                    let mut i = 0;
                    while i < 8 {
                        _mm_storel_epi64(to.add(2 * i * stride).cast(), r[i]);
                        _mm_storeh_pd(to.add((2 * i + 1) * stride).cast(), _mm_castsi128_pd(r[i]));
                        i += 1;
                    }
                }
            }
            #[inline(always)]
            unsafe fn put_four(c: [Self; 4], to: *mut u8, stride: usize) {
                // SAFETY: promised by the caller.
                unsafe {
                    let (a, b) = (_mm_unpacklo_epi8(c[0].0, c[1].0), _mm_unpackhi_epi8(c[0].0, c[1].0));
                    let (d, e) = (_mm_unpacklo_epi8(c[2].0, c[3].0), _mm_unpackhi_epi8(c[2].0, c[3].0));
                    let r = [_mm_unpacklo_epi16(a, d), _mm_unpackhi_epi16(a, d), _mm_unpacklo_epi16(b, e), _mm_unpackhi_epi16(b, e)];
                    let mut i = 0;
                    while i < 4 {
                        four_rows(r[i], to.add(4 * i * stride), stride);
                        i += 1;
                    }
                }
            }
        };
    }

    /// Four pixels on each row.
    ///
    /// # Safety
    /// The pixels must be writable.
    #[inline(always)]
    unsafe fn four_rows(v: __m128i, to: *mut u8, stride: usize) {
        // SAFETY: promised by the caller.
        unsafe {
            let (low, high) = (_mm_cvtsi128_si64(v), _mm_cvtsi128_si64(_mm_unpackhi_epi64(v, v)));
            to.cast::<i32>().write_unaligned(low as i32);
            to.add(stride).cast::<i32>().write_unaligned((low >> 32) as i32);
            to.add(2 * stride).cast::<i32>().write_unaligned(high as i32);
            to.add(3 * stride).cast::<i32>().write_unaligned((high >> 32) as i32);
        }
    }

    /// Like `round`, in each half.
    ///
    /// # Safety
    /// AVX2 exists.
    #[inline(always)]
    unsafe fn round_wide(b: [__m256i; 8]) -> [__m256i; 8] {
        // SAFETY: promised by the caller.
        unsafe {
            [
                _mm256_unpacklo_epi8(b[0], b[4]),
                _mm256_unpackhi_epi8(b[0], b[4]),
                _mm256_unpacklo_epi8(b[1], b[5]),
                _mm256_unpackhi_epi8(b[1], b[5]),
                _mm256_unpacklo_epi8(b[2], b[6]),
                _mm256_unpackhi_epi8(b[2], b[6]),
                _mm256_unpacklo_epi8(b[3], b[7]),
                _mm256_unpackhi_epi8(b[3], b[7]),
            ]
        }
    }

    /// Interleaves i and i + 4.
    #[inline(always)]
    unsafe fn round(b: [__m128i; 8]) -> [__m128i; 8] {
        // SAFETY: SSE2 always exists.
        unsafe {
            [
                _mm_unpacklo_epi8(b[0], b[4]),
                _mm_unpackhi_epi8(b[0], b[4]),
                _mm_unpacklo_epi8(b[1], b[5]),
                _mm_unpackhi_epi8(b[1], b[5]),
                _mm_unpacklo_epi8(b[2], b[6]),
                _mm_unpackhi_epi8(b[2], b[6]),
                _mm_unpacklo_epi8(b[3], b[7]),
                _mm_unpackhi_epi8(b[3], b[7]),
            ]
        }
    }

    dots!(Sse, [__m128i; 2], _mm_loadu_si128, _mm_storeu_si128, _mm_set1_epi8, _mm_adds_epu8, _mm_subs_epu8, _mm_adds_epi8, _mm_subs_epi8,
        _mm_add_epi8, _mm_sub_epi8, _mm_max_epu8, _mm_avg_epu8, _mm_cmpeq_epi8, _mm_and_si128, _mm_or_si128, _mm_xor_si128, _mm_andnot_si128,
        _mm_srli_epi16, _mm_movemask_epi8, {
        #[inline(always)]
        fn spread(values: u32) -> Self {
            unsafe {
                let v = _mm_cvtsi32_si128(values as i32);
                let v = _mm_unpacklo_epi8(v, v);
                let v = _mm_unpacklo_epi16(v, v);
                Self(_mm_unpacklo_epi32(v, v))
            }
        }
        #[inline(always)]
        fn words(self) -> Self::Words {
            unsafe { [_mm_unpacklo_epi8(self.0, _mm_setzero_si128()), _mm_unpackhi_epi8(self.0, _mm_setzero_si128())] }
        }
        #[inline(always)]
        fn word(value: i16) -> Self::Words {
            unsafe { [_mm_set1_epi16(value); 2] }
        }
        #[inline(always)]
        fn add(a: Self::Words, b: Self::Words) -> Self::Words {
            unsafe { [_mm_add_epi16(a[0], b[0]), _mm_add_epi16(a[1], b[1])] }
        }
        #[inline(always)]
        fn sub(a: Self::Words, b: Self::Words) -> Self::Words {
            unsafe { [_mm_sub_epi16(a[0], b[0]), _mm_sub_epi16(a[1], b[1])] }
        }
        #[inline(always)]
        fn close<const N: i32>(w: Self::Words) -> Self {
            unsafe { Self(to_bytes::<false>(_mm_srli_epi16::<N>(w[0]), _mm_srli_epi16::<N>(w[1]))) }
        }
        turns!();
    });

    dots!(Avx, __m256i, _mm_loadu_si128, _mm_storeu_si128, _mm_set1_epi8, _mm_adds_epu8, _mm_subs_epu8, _mm_adds_epi8, _mm_subs_epi8,
        _mm_add_epi8, _mm_sub_epi8, _mm_max_epu8, _mm_avg_epu8, _mm_cmpeq_epi8, _mm_and_si128, _mm_or_si128, _mm_xor_si128, _mm_andnot_si128,
        _mm_srli_epi16, _mm_movemask_epi8, {
        #[inline(always)]
        fn spread(values: u32) -> Self {
            unsafe {
                let each = _mm_setr_epi8(0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1);
                Self(_mm_shuffle_epi8(_mm_cvtsi32_si128(values as i32), each))
            }
        }
        #[inline(always)]
        fn choose(self, yes: Self, mask: Self) -> Self {
            Self(unsafe { _mm_blendv_epi8(self.0, yes.0, mask.0) })
        }
        #[inline(always)]
        fn words(self) -> __m256i {
            unsafe { _mm256_cvtepu8_epi16(self.0) }
        }
        #[inline(always)]
        fn word(value: i16) -> __m256i {
            unsafe { _mm256_set1_epi16(value) }
        }
        #[inline(always)]
        fn add(a: __m256i, b: __m256i) -> __m256i {
            unsafe { _mm256_add_epi16(a, b) }
        }
        #[inline(always)]
        fn sub(a: __m256i, b: __m256i) -> __m256i {
            unsafe { _mm256_sub_epi16(a, b) }
        }
        #[inline(always)]
        fn close<const N: i32>(w: __m256i) -> Self {
            unsafe {
                let v = _mm256_srli_epi16::<N>(w);
                Self(to_bytes::<true>(_mm256_castsi256_si128(v), _mm256_extracti128_si256::<1>(v)))
            }
        }
        turns!();
    });

    dots!(Wide, [__m256i; 2], _mm256_loadu_si256, _mm256_storeu_si256, _mm256_set1_epi8, _mm256_adds_epu8, _mm256_subs_epu8,
        _mm256_adds_epi8, _mm256_subs_epi8, _mm256_add_epi8, _mm256_sub_epi8, _mm256_max_epu8, _mm256_avg_epu8, _mm256_cmpeq_epi8,
        _mm256_and_si256, _mm256_or_si256, _mm256_xor_si256, _mm256_andnot_si256, _mm256_srli_epi16, _mm256_movemask_epi8, {
        #[inline(always)]
        fn spread(values: u32) -> Self {
            unsafe {
                let each = _mm256_setr_epi8(
                    0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3, 3, 3,
                );
                Self(_mm256_shuffle_epi8(_mm256_set1_epi32(values as i32), each))
            }
        }
        #[inline(always)]
        fn choose(self, yes: Self, mask: Self) -> Self {
            Self(unsafe { _mm256_blendv_epi8(self.0, yes.0, mask.0) })
        }
        #[inline(always)]
        fn words(self) -> Self::Words {
            unsafe { [_mm256_unpacklo_epi8(self.0, _mm256_setzero_si256()), _mm256_unpackhi_epi8(self.0, _mm256_setzero_si256())] }
        }
        #[inline(always)]
        fn word(value: i16) -> Self::Words {
            unsafe { [_mm256_set1_epi16(value); 2] }
        }
        #[inline(always)]
        fn add(a: Self::Words, b: Self::Words) -> Self::Words {
            unsafe { [_mm256_add_epi16(a[0], b[0]), _mm256_add_epi16(a[1], b[1])] }
        }
        #[inline(always)]
        fn sub(a: Self::Words, b: Self::Words) -> Self::Words {
            unsafe { [_mm256_sub_epi16(a[0], b[0]), _mm256_sub_epi16(a[1], b[1])] }
        }
        #[inline(always)]
        fn close<const N: i32>(w: Self::Words) -> Self {
            unsafe { Self(to_bytes_wide(_mm256_srli_epi16::<N>(w[0]), _mm256_srli_epi16::<N>(w[1]))) }
        }
        // Rows 0 to 15 in the low halves and 16 to 31 in the high ones.
        #[inline(always)]
        unsafe fn columns(from: *const u8, stride: usize) -> [Self; 8] {
            // SAFETY: promised by the caller. Each read goes eight
            // pixels past the columns.
            unsafe {
                let two = |i: usize| _mm256_loadu2_m128i(from.add((i + 16) * stride).cast(), from.add(i * stride).cast());
                let mut r = [_mm256_setzero_si256(); 8];
                let mut i = 0;
                while i < 8 {
                    r[i] = _mm256_unpacklo_epi8(two(i), two(i + 8));
                    i += 1;
                }
                let r = round_wide(round_wide(round_wide(r)));
                [Self(r[0]), Self(r[1]), Self(r[2]), Self(r[3]), Self(r[4]), Self(r[5]), Self(r[6]), Self(r[7])]
            }
        }
        #[inline(always)]
        unsafe fn put_columns(c: [Self; 8], to: *mut u8, stride: usize) {
            // SAFETY: promised by the caller.
            unsafe {
                let r = round_wide(round_wide(round_wide([c[0].0, c[1].0, c[2].0, c[3].0, c[4].0, c[5].0, c[6].0, c[7].0])));
                let mut i = 0;
                while i < 8 {
                    let (low, high) = (_mm256_castsi256_si128(r[i]), _mm256_extracti128_si256::<1>(r[i]));
                    _mm_storel_epi64(to.add(2 * i * stride).cast(), low);
                    _mm_storeh_pd(to.add((2 * i + 1) * stride).cast(), _mm_castsi128_pd(low));
                    _mm_storel_epi64(to.add((2 * i + 16) * stride).cast(), high);
                    _mm_storeh_pd(to.add((2 * i + 17) * stride).cast(), _mm_castsi128_pd(high));
                    i += 1;
                }
            }
        }
        #[inline(always)]
        unsafe fn put_four(c: [Self; 4], to: *mut u8, stride: usize) {
            // SAFETY: promised by the caller.
            unsafe {
                let (a, b) = (_mm256_unpacklo_epi8(c[0].0, c[1].0), _mm256_unpackhi_epi8(c[0].0, c[1].0));
                let (d, e) = (_mm256_unpacklo_epi8(c[2].0, c[3].0), _mm256_unpackhi_epi8(c[2].0, c[3].0));
                let r = [_mm256_unpacklo_epi16(a, d), _mm256_unpackhi_epi16(a, d), _mm256_unpacklo_epi16(b, e), _mm256_unpackhi_epi16(b, e)];
                let mut i = 0;
                while i < 4 {
                    four_rows(_mm256_castsi256_si128(r[i]), to.add(4 * i * stride), stride);
                    four_rows(_mm256_extracti128_si256::<1>(r[i]), to.add((4 * i + 16) * stride), stride);
                    i += 1;
                }
            }
        }
    });

    /// Four units.
    ///
    /// # Safety
    /// As `seam`, and AVX2 exists.
    #[target_feature(enable = "avx2")]
    pub unsafe fn upright(at: *mut u8, stride: usize, s: super::Seams) {
        // SAFETY: promised by the caller.
        unsafe { super::seam::<Wide, true>(at, stride, s) }
    }

    /// Two units.
    ///
    /// # Safety
    /// As `seam`, and AVX2 exists.
    #[target_feature(enable = "avx2")]
    pub unsafe fn upright_two(at: *mut u8, stride: usize, s: super::Seams) {
        // SAFETY: promised by the caller.
        unsafe { super::seam::<Avx, true>(at, stride, s) }
    }

    /// Four units.
    ///
    /// # Safety
    /// As `seam`, and AVX2 exists.
    #[target_feature(enable = "avx2")]
    pub unsafe fn flat(at: *mut u8, stride: usize, s: super::Seams) {
        // SAFETY: promised by the caller.
        unsafe { super::seam::<Wide, false>(at, stride, s) }
    }

    /// Two units.
    ///
    /// # Safety
    /// As `seam`, and AVX2 exists.
    #[target_feature(enable = "avx2")]
    pub unsafe fn flat_two(at: *mut u8, stride: usize, s: super::Seams) {
        // SAFETY: promised by the caller.
        unsafe { super::seam::<Avx, false>(at, stride, s) }
    }
}

#[cfg(target_arch = "aarch64")]
pub mod neon {
    use super::Dots;
    use std::arch::aarch64::*;

    #[derive(Clone, Copy)]
    pub struct Neon(uint8x16_t);

    #[inline(always)]
    fn signed(v: Neon) -> int8x16_t {
        unsafe { vreinterpretq_s8_u8(v.0) }
    }

    /// Interleaves i and i + 4.
    #[inline(always)]
    fn round(b: [uint8x16_t; 8]) -> [uint8x16_t; 8] {
        unsafe {
            [
                vzip1q_u8(b[0], b[4]),
                vzip2q_u8(b[0], b[4]),
                vzip1q_u8(b[1], b[5]),
                vzip2q_u8(b[1], b[5]),
                vzip1q_u8(b[2], b[6]),
                vzip2q_u8(b[2], b[6]),
                vzip1q_u8(b[3], b[7]),
                vzip2q_u8(b[3], b[7]),
            ]
        }
    }

    // NEON always exists on aarch64. That is why the calls below are safe; `unsafe`
    // concerns only the pointers.
    #[allow(unused_unsafe)]
    impl Dots for Neon {
        type Words = [uint16x8_t; 2];
        #[inline(always)]
        unsafe fn load(from: *const u8) -> Self {
            // SAFETY: promised by the caller.
            Self(unsafe { vld1q_u8(from) })
        }
        #[inline(always)]
        unsafe fn store(self, to: *mut u8) {
            // SAFETY: promised by the caller.
            unsafe { vst1q_u8(to, self.0) }
        }
        #[inline(always)]
        fn all(value: u8) -> Self {
            Self(unsafe { vdupq_n_u8(value) })
        }
        #[inline(always)]
        fn spread(values: u32) -> Self {
            Self(unsafe { vcombine_u8(vdup_n_u8(values as u8), vdup_n_u8((values >> 8) as u8)) })
        }
        #[inline(always)]
        fn plus_full(self, o: Self) -> Self {
            Self(unsafe { vqaddq_u8(self.0, o.0) })
        }
        #[inline(always)]
        fn minus_full(self, o: Self) -> Self {
            Self(unsafe { vqsubq_u8(self.0, o.0) })
        }
        #[inline(always)]
        fn plus_signed(self, o: Self) -> Self {
            Self(unsafe { vreinterpretq_u8_s8(vqaddq_s8(signed(self), signed(o))) })
        }
        #[inline(always)]
        fn minus_signed(self, o: Self) -> Self {
            Self(unsafe { vreinterpretq_u8_s8(vqsubq_s8(signed(self), signed(o))) })
        }
        #[inline(always)]
        fn plus(self, o: Self) -> Self {
            Self(unsafe { vaddq_u8(self.0, o.0) })
        }
        #[inline(always)]
        fn minus(self, o: Self) -> Self {
            Self(unsafe { vsubq_u8(self.0, o.0) })
        }
        #[inline(always)]
        fn most(self, o: Self) -> Self {
            Self(unsafe { vmaxq_u8(self.0, o.0) })
        }
        #[inline(always)]
        fn mean(self, o: Self) -> Self {
            Self(unsafe { vrhaddq_u8(self.0, o.0) })
        }
        #[inline(always)]
        fn same(self, o: Self) -> Self {
            Self(unsafe { vceqq_u8(self.0, o.0) })
        }
        #[inline(always)]
        fn and(self, o: Self) -> Self {
            Self(unsafe { vandq_u8(self.0, o.0) })
        }
        #[inline(always)]
        fn or(self, o: Self) -> Self {
            Self(unsafe { vorrq_u8(self.0, o.0) })
        }
        #[inline(always)]
        fn turn_sign(self) -> Self {
            Self(unsafe { veorq_u8(self.0, vdupq_n_u8(0x80)) })
        }
        #[inline(always)]
        fn without(self, mask: Self) -> Self {
            Self(unsafe { vbicq_u8(self.0, mask.0) })
        }
        #[inline(always)]
        fn down<const N: i32>(self) -> Self {
            Self(unsafe { vshrq_n_u8::<N>(self.0) })
        }
        #[inline(always)]
        fn any(self) -> bool {
            unsafe { vmaxvq_u8(self.0) != 0 }
        }
        #[inline(always)]
        fn choose(self, yes: Self, mask: Self) -> Self {
            Self(unsafe { vbslq_u8(mask.0, yes.0, self.0) })
        }
        #[inline(always)]
        fn apart(self, o: Self) -> Self {
            Self(unsafe { vabdq_u8(self.0, o.0) })
        }
        #[inline(always)]
        fn words(self) -> Self::Words {
            unsafe { [vmovl_u8(vget_low_u8(self.0)), vmovl_high_u8(self.0)] }
        }
        #[inline(always)]
        fn word(value: i16) -> Self::Words {
            unsafe { [vdupq_n_u16(value as u16); 2] }
        }
        #[inline(always)]
        fn add(a: Self::Words, b: Self::Words) -> Self::Words {
            unsafe { [vaddq_u16(a[0], b[0]), vaddq_u16(a[1], b[1])] }
        }
        #[inline(always)]
        fn sub(a: Self::Words, b: Self::Words) -> Self::Words {
            unsafe { [vsubq_u16(a[0], b[0]), vsubq_u16(a[1], b[1])] }
        }
        #[inline(always)]
        fn close<const N: i32>(w: Self::Words) -> Self {
            Self(unsafe { vshrn_high_n_u16::<N>(vshrn_n_u16::<N>(w[0]), w[1]) })
        }
        #[inline(always)]
        unsafe fn columns(from: *const u8, stride: usize) -> [Self; 8] {
            // SAFETY: promised by the caller.
            unsafe {
                let mut r = [vdupq_n_u8(0); 8];
                for (i, r) in r.iter_mut().enumerate() {
                    let (a, b) = (vld1_u8(from.add(i * stride)), vld1_u8(from.add((i + 8) * stride)));
                    *r = vcombine_u8(vzip1_u8(a, b), vzip2_u8(a, b));
                }
                round(round(round(r))).map(Self)
            }
        }
        #[inline(always)]
        unsafe fn put_columns(c: [Self; 8], to: *mut u8, stride: usize) {
            // SAFETY: promised by the caller.
            unsafe {
                for (i, r) in round(round(round(c.map(|v| v.0)))).into_iter().enumerate() {
                    vst1_u8(to.add(2 * i * stride), vget_low_u8(r));
                    vst1_u8(to.add((2 * i + 1) * stride), vget_high_u8(r));
                }
            }
        }
        #[inline(always)]
        unsafe fn put_four(c: [Self; 4], to: *mut u8, stride: usize) {
            // SAFETY: promised by the caller.
            unsafe {
                let (a, b) = (vzip1q_u8(c[0].0, c[1].0), vzip2q_u8(c[0].0, c[1].0));
                let (d, e) = (vzip1q_u8(c[2].0, c[3].0), vzip2q_u8(c[2].0, c[3].0));
                let wide = |a, b| (vreinterpretq_u16_u8(a), vreinterpretq_u16_u8(b));
                for (i, (a, b)) in [wide(a, d), wide(b, e)].into_iter().enumerate() {
                    let rows = [vreinterpretq_u32_u16(vzip1q_u16(a, b)), vreinterpretq_u32_u16(vzip2q_u16(a, b))];
                    for (j, r) in rows.into_iter().enumerate() {
                        let to = to.add((8 * i + 4 * j) * stride);
                        to.cast::<u32>().write_unaligned(vgetq_lane_u32::<0>(r));
                        to.add(stride).cast::<u32>().write_unaligned(vgetq_lane_u32::<1>(r));
                        to.add(2 * stride).cast::<u32>().write_unaligned(vgetq_lane_u32::<2>(r));
                        to.add(3 * stride).cast::<u32>().write_unaligned(vgetq_lane_u32::<3>(r));
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::vp9::filter::seam_words;
    use crate::video::vp9::simd::{self, Base, Engine, Portable, Simd};

    /// Random edges in all mixtures of types against the computation with
    /// sixteen bits, which was written from the standard.
    #[test]
    fn byte_ger_samma_som_ord() {
        const STRIDE: usize = 64;
        let mut seed = 5u64;
        let mut next = |below: u64| {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            seed % below
        };
        let avx2 = Simd::available().len() > 2;
        for round in 0..60000 {
            // Roughness from almost none to the full range, and a jump.
            let (rough, middle, jump) = ([2, 3, 6, 20, 80, 255][next(6) as usize], next(256) as i32, next(1 + round % 40) as i32);
            let upright = next(2) == 0;
            let from: Vec<u8> = (0..STRIDE * 56)
                .map(|i| {
                    let after = if upright { i % STRIDE >= 16 } else { i / STRIDE >= 16 };
                    (middle + next(rough) as i32 - rough as i32 / 2 + if after { jump } else { 0 }).clamp(0, 255) as u8
                })
                .collect();
            let mut four = |below: u64| (0..4).fold(0u32, |v, _| v << 8 | next(below) as u32);
            let s = Seams { kinds: four(4), levels: four(64), limits: four(63) + 0x0101_0101 };
            let at = 16 * STRIDE + 16;
            let mut words = from.clone();
            // SAFETY: the edge and eight pixels around it fit, and
            // the instructions exist.
            unsafe {
                seam_words::<u8, simd::Array>(words.as_mut_ptr().add(at), STRIDE, upright, s, 8, false);
                let check = |name: &str, run: unsafe fn(*mut u8, usize, bool, Seams, u8)| {
                    let mut bytes = from.clone();
                    run(bytes.as_mut_ptr().add(at), STRIDE, upright, s, 8);
                    assert!(bytes == words, "{name} {round} {upright} {:x} {:x} {:x}", s.kinds, s.levels, s.limits);
                };
                check("enkel", <Portable as Engine<u8>>::seam);
                #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
                check("grund", <Base as Engine<u8>>::seam);
                #[cfg(target_arch = "x86_64")]
                if avx2 {
                    check("AVX2", <crate::video::vp9::x86::Avx2 as Engine<u8>>::seam);
                }
                let _ = avx2;
            }
        }
    }
}
