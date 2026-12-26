//! CDEF för x86-64 med AVX2. Ger samma tal som den enkla koden i `cdef`, som
//! är förlagan, också för värden som ingen ström kan ge. Varje läsning och
//! skrivning går genom ett fält av rätt längd.
use std::arch::x86_64::*;

use super::super::plane::{Pixel, PlaneMut, PlaneRef, same, same_mut, same_plane, same_plane_mut};
use super::super::tables::{CDEF_DIRECTIONS, DIV_TABLE};
use super::{Area, Block, MISSING, NARROW_FIRST, Place, STRIDE, Strength, Taps, WIDE_FIRST, cdef_filter_with, strongest};

/// `cdef_filter` med den här filens steg.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub(super) fn cdef_filter<P: Pixel>(
    src: &PlaneRef<P>,
    dst: &mut PlaneMut<P>,
    area: &Area,
    x0: usize,
    y0: usize,
    w: usize,
    h: usize,
    taps: &Taps,
) {
    if let (true, 4 | 8, 4 | 8) = (surrounded(src, area, x0, y0, w, h), w, h) {
        if let (Some(src), Some(dst)) = (same_plane::<P, u8>(src), same_plane_mut::<P, u8>(dst))
            && few_bits(taps)
        {
            let (from, stride) = (src.ptr(x0, y0), src.stride() as isize);
            let (to, to_stride) = (whole(dst, x0, y0, w, h), dst.stride() as isize);
            // SAFETY: `surrounded` har sett att allt inom två punkter från
            // blocket finns i `src`, och `whole` att blocket finns i `dst`.
            unsafe {
                if w == 8 {
                    for y in (0..h as isize).step_by(4) {
                        let (from, to) = (from.offset(y * stride), to.offset(y * to_stride));
                        let out = bytes(taps, stride, |at| rows_of_8(from.offset(at), stride));
                        put_rows_of_8(to, to_stride, out);
                    }
                } else {
                    // Med bara fyra rader räknas de två gånger och skrivs två gånger.
                    let more = h as isize - 4;
                    let (from, to) = ([from, from.offset(more * stride)], [to, to.offset(more * to_stride)]);
                    let out = bytes(taps, stride, |at| rows_of_4(from.map(|p| p.offset(at)), stride));
                    put_rows_of_4(to, to_stride, out);
                }
            }
            return;
        }
        if let (Some(src), Some(dst)) = (same_plane::<P, u16>(src), same_plane_mut::<P, u16>(dst)) {
            let (from, stride) = (src.ptr(x0, y0), src.stride() as isize);
            let (to, to_stride) = (whole(dst, x0, y0, w, h), dst.stride() as isize);
            // SAFETY: som ovan.
            unsafe {
                if w == 8 {
                    for y in (0..h as isize).step_by(2) {
                        let (from, to) = (from.offset(y * stride), to.offset(y * to_stride));
                        let out = words(taps, stride, |at| two_rows(from.offset(at), stride));
                        _mm_storeu_si128(to.cast(), _mm256_castsi256_si128(out));
                        _mm_storeu_si128(to.offset(to_stride).cast(), _mm256_extracti128_si256::<1>(out));
                    }
                } else {
                    for y in (0..h as isize).step_by(4) {
                        let (from, to) = (from.offset(y * stride), to.offset(y * to_stride));
                        let out = words(taps, stride, |at| rows_of_8(from.offset(at).cast(), 2 * stride));
                        put_rows_of_8(to.cast(), 2 * to_stride, out);
                    }
                }
            }
            return;
        }
    }
    cdef_filter_with(
        src,
        dst,
        area,
        x0,
        y0,
        w,
        h,
        taps,
        |src, x0, y0, wide, h, block| build_inside(src, x0, y0, wide, h, block),
        |inside, block, wide, groups, taps, out| filter_block(inside, block, wide, groups, taps, out),
        |dst, x0, y0, wide, h, out| write_whole(dst, x0, y0, wide, h, out),
    );
}

/// Ligger blocket så långt in i bilden att allt inom två punkter finns?
#[inline(always)]
fn surrounded<P: Pixel>(src: &PlaneRef<P>, area: &Area, x0: usize, y0: usize, w: usize, h: usize) -> bool {
    let (width, height) = (area.width.min(src.width()), area.height.min(src.height()));
    x0 >= 2 && y0 >= 2 && x0.saturating_add(w + 2) <= width && y0.saturating_add(h + 2) <= height
}

/// Pekare till blocket i `dst`, som ska rymma det helt.
#[inline(always)]
fn whole<P: Pixel>(dst: &mut PlaneMut<P>, x0: usize, y0: usize, w: usize, h: usize) -> *mut P {
    let _ = dst.ptr(x0 + w - 1, y0 + h - 1);
    dst.ptr(x0, y0)
}

/// Ryms allt i byte? Så är det för alla styrkor en ström kan ge i 8 bitar.
#[inline(always)]
fn few_bits(taps: &Taps) -> bool {
    taps.primary.threshold <= 15 && taps.secondary.threshold <= 15
}

/// Samma fyra gånger fyra punkter i båda färgplanen på en gång, i åtta bitar.
/// Svarar nej och gör inget om blocket inte är sådant eller ligger vid kanten.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub(super) fn both_colours<P: Pixel>(
    src: [&PlaneRef<P>; 2],
    to_u: &mut PlaneMut<P>,
    to_v: &mut PlaneMut<P>,
    area: &Area,
    x0: usize,
    y0: usize,
    taps: &Taps,
) -> bool {
    let (x0, y0) = (x0 >> 1, y0 >> 1);
    let [Some(u), Some(v)] = src.map(same_plane::<P, u8>) else { return false };
    let (Some(to_u), Some(to_v)) = (same_plane_mut::<P, u8>(to_u), same_plane_mut::<P, u8>(to_v)) else { return false };
    if (area.sub_x, area.sub_y) != (1, 1)
        || !surrounded(u, area, x0, y0, 4, 4)
        || !surrounded(v, area, x0, y0, 4, 4)
        || u.stride() != v.stride()
        || to_u.stride() != to_v.stride()
        || !few_bits(taps)
    {
        return false;
    }
    let (from, stride) = ([u.ptr(x0, y0), v.ptr(x0, y0)], u.stride() as isize);
    let to_stride = to_u.stride() as isize;
    let to = [whole(to_u, x0, y0, 4, 4), whole(to_v, x0, y0, 4, 4)];
    // SAFETY: `surrounded` har sett att allt inom två punkter från blocket
    // finns i båda planen, och `whole` att blocket finns i dem som skrivs.
    unsafe {
        let out = bytes(taps, stride, |at| rows_of_4(from.map(|p| p.offset(at)), stride));
        put_rows_of_4(to, to_stride, out);
    }
    true
}

/// Fyra rader om åtta byte.
///
/// # Safety
/// Raderna ska gå att läsa.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn rows_of_8(from: *const u8, stride: isize) -> __m256i {
    // SAFETY: lovat av den som anropar.
    unsafe {
        let two = |from: *const u8| _mm_castpd_si128(_mm_loadh_pd(_mm_load_sd(from.cast()), from.offset(stride).cast()));
        _mm256_inserti128_si256::<1>(_mm256_castsi128_si256(two(from)), two(from.offset(2 * stride)))
    }
}

/// Fyra rader om fyra byte från vart och ett av två ställen.
///
/// # Safety
/// Raderna ska gå att läsa.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn rows_of_4(from: [*const u8; 2], stride: isize) -> __m256i {
    // SAFETY: lovat av den som anropar.
    let [low, high] = from.map(|from| unsafe {
        let row = |i: isize| from.offset(i * stride).cast::<i32>().read_unaligned();
        _mm_insert_epi32::<3>(_mm_insert_epi32::<2>(_mm_insert_epi32::<1>(_mm_cvtsi32_si128(row(0)), row(1)), row(2)), row(3))
    });
    _mm256_inserti128_si256::<1>(_mm256_castsi128_si256(low), high)
}

/// Två rader om sexton byte.
///
/// # Safety
/// Raderna ska gå att läsa.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn two_rows(from: *const u16, stride: isize) -> __m256i {
    // SAFETY: lovat av den som anropar.
    unsafe { _mm256_loadu2_m128i(from.offset(stride).cast(), from.cast()) }
}

/// # Safety
/// Fyra rader om åtta byte ska gå att skriva.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn put_rows_of_8(to: *mut u8, stride: isize, value: __m256i) {
    let (low, high) = (_mm256_castsi256_si128(value), _mm256_extracti128_si256::<1>(value));
    // SAFETY: lovat av den som anropar.
    unsafe {
        _mm_storel_pd(to.cast(), _mm_castsi128_pd(low));
        _mm_storeh_pd(to.offset(stride).cast(), _mm_castsi128_pd(low));
        _mm_storel_pd(to.offset(2 * stride).cast(), _mm_castsi128_pd(high));
        _mm_storeh_pd(to.offset(3 * stride).cast(), _mm_castsi128_pd(high));
    }
}

/// # Safety
/// Fyra rader om fyra byte ska gå att skriva på båda ställena.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn put_rows_of_4(to: [*mut u8; 2], stride: isize, value: __m256i) {
    let halves = [_mm256_castsi256_si128(value), _mm256_extracti128_si256::<1>(value)];
    for (to, half) in to.into_iter().zip(halves) {
        // SAFETY: lovat av den som anropar.
        unsafe {
            to.cast::<i32>().write_unaligned(_mm_cvtsi128_si32(half));
            to.offset(stride).cast::<i32>().write_unaligned(_mm_extract_epi32::<1>(half));
            to.offset(2 * stride).cast::<i32>().write_unaligned(_mm_extract_epi32::<2>(half));
            to.offset(3 * stride).cast::<i32>().write_unaligned(_mm_extract_epi32::<3>(half));
        }
    }
}

/// Hur långt bort i planet punkterna i en riktning ligger, för k = 0 och 1.
/// De finns alltid åt båda håll.
#[inline(always)]
fn steps(dir: usize, stride: isize) -> [isize; 2] {
    CDEF_DIRECTIONS[dir & 7].map(|[dy, dx]| isize::from(dy) * stride + isize::from(dx))
}

/// 7.15.3 för 32 punkter i åtta bitar, lästa rakt ur bilden med `load`, som
/// tar avståndet från punkterna själva.
///
/// Allt utom summan med vikter ryms i byte: en begränsad skillnad är högst 15
/// (`few_bits`), och högst fyra läggs ihop innan de vägs.
#[target_feature(enable = "avx2")]
#[inline]
fn bytes(taps: &Taps, stride: isize, load: impl Fn(isize) -> __m256i) -> __m256i {
    match (taps.primary.threshold != 0, taps.secondary.threshold != 0) {
        (true, true) => bytes_with::<true, true>(taps, stride, load),
        (true, false) => bytes_with::<true, false>(taps, stride, load),
        _ => bytes_with::<false, true>(taps, stride, load),
    }
}

#[target_feature(enable = "avx2")]
#[inline]
fn bytes_with<const PRI: bool, const SEC: bool>(taps: &Taps, stride: isize, load: impl Fn(isize) -> __m256i) -> __m256i {
    let x = load(0);
    let (mut max, mut min) = (x, x);
    let zero = _mm256_setzero_si256();
    let (mut low, mut high) = (zero, zero);
    let mut class = |strength: &Strength, steps: &[[isize; 2]]| {
        let threshold = _mm256_set1_epi8(strength.threshold as i8);
        let count = _mm_cvtsi32_si128(strength.shift as i32);
        // Skiftet görs i ord, så det som kommer från bytet ovanför tas bort.
        let mask = _mm256_set1_epi8((0xffu32 >> strength.shift.min(8)) as i8);
        // constrain(p - x), lagt till summan. Skillnaden uppåt och den nedåt
        // räknas för sig, och en av dem är alltid noll.
        let mut add = |sum: __m256i, p: __m256i| {
            let (up, down) = (_mm256_subs_epu8(p, x), _mm256_subs_epu8(x, p));
            let size = _mm256_or_si256(up, down);
            let room = _mm256_subs_epu8(threshold, _mm256_and_si256(_mm256_srl_epi16(size, count), mask));
            if PRI && SEC {
                (max, min) = (_mm256_max_epu8(max, p), _mm256_min_epu8(min, p));
            }
            _mm256_sub_epi8(_mm256_add_epi8(sum, _mm256_min_epu8(room, up)), _mm256_min_epu8(room, down))
        };
        let (mut near, mut far) = (zero, zero);
        for step in steps {
            near = add(near, load(step[0]));
            near = add(near, load(-step[0]));
            far = add(far, load(step[1]));
            far = add(far, load(-step[1]));
        }
        let weights = _mm256_set1_epi16(i16::from_le_bytes(strength.weights.map(|w| w as u8)));
        low = _mm256_add_epi16(low, _mm256_maddubs_epi16(weights, _mm256_unpacklo_epi8(near, far)));
        high = _mm256_add_epi16(high, _mm256_maddubs_epi16(weights, _mm256_unpackhi_epi8(near, far)));
    };
    if PRI {
        class(&taps.primary, &[steps(taps.dir, stride)]);
    }
    if SEC {
        class(&taps.secondary, &[steps(taps.dir + 2, stride), steps(taps.dir + 6, stride)]);
    }
    let [low, high] = [round(low), round(high)];
    // Med förskjutna värden blir den mättade additionen den som klipper till 0 och 255.
    let bias = _mm256_set1_epi8(-128);
    let value = _mm256_xor_si256(_mm256_adds_epi8(_mm256_xor_si256(x, bias), _mm256_packs_epi16(low, high)), bias);
    if PRI && SEC { _mm256_min_epu8(_mm256_max_epu8(value, min), max) } else { value }
}

/// (8 + sum - (sum < 0)) >> 4
#[target_feature(enable = "avx2")]
#[inline]
fn round(sum: __m256i) -> __m256i {
    _mm256_srai_epi16::<4>(_mm256_add_epi16(_mm256_add_epi16(sum, _mm256_set1_epi16(8)), _mm256_srai_epi16::<15>(sum)))
}

/// Som `bytes` för sexton punkter om 16 bitar.
#[target_feature(enable = "avx2")]
#[inline]
fn words(taps: &Taps, stride: isize, load: impl Fn(isize) -> __m256i) -> __m256i {
    match (taps.primary.threshold != 0, taps.secondary.threshold != 0) {
        (true, true) => words_with::<true, true>(taps, stride, load),
        (true, false) => words_with::<true, false>(taps, stride, load),
        _ => words_with::<false, true>(taps, stride, load),
    }
}

/// Utan `PRI` eller `SEC` behövs varken största eller minsta värde: vikterna
/// är då tillsammans 12 av 16, så svaret hamnar alltid mellan punkten själv
/// och dem omkring.
#[target_feature(enable = "avx2")]
#[inline]
fn words_with<const PRI: bool, const SEC: bool>(taps: &Taps, stride: isize, load: impl Fn(isize) -> __m256i) -> __m256i {
    let x = load(0);
    let (mut max, mut min) = (x, x);
    let mut total = _mm256_setzero_si256();
    let mut class = |strength: &Strength, steps: &[[isize; 2]]| {
        let threshold = _mm256_set1_epi16(strength.threshold);
        let count = _mm_cvtsi32_si128(strength.shift as i32);
        let mut add = |sum: __m256i, p: __m256i| {
            if PRI && SEC {
                (max, min) = (_mm256_max_epi16(max, p), _mm256_min_epi16(min, p));
            }
            let diff = _mm256_sub_epi16(p, x);
            let size = _mm256_abs_epi16(diff);
            let room = _mm256_subs_epu16(threshold, _mm256_srl_epi16(size, count));
            _mm256_add_epi16(sum, _mm256_sign_epi16(_mm256_min_epi16(room, size), diff))
        };
        let (mut near, mut far) = (_mm256_setzero_si256(), _mm256_setzero_si256());
        for step in steps {
            near = add(near, load(step[0]));
            near = add(near, load(-step[0]));
            far = add(far, load(step[1]));
            far = add(far, load(-step[1]));
        }
        for (part, weight) in [(near, strength.weights[0]), (far, strength.weights[1])] {
            total = _mm256_add_epi16(total, _mm256_mullo_epi16(part, _mm256_set1_epi16(weight)));
        }
    };
    if PRI {
        class(&taps.primary, &[steps(taps.dir, stride)]);
    }
    if SEC {
        class(&taps.secondary, &[steps(taps.dir + 2, stride), steps(taps.dir + 6, stride)]);
    }
    let value = _mm256_add_epi16(x, round(total));
    if PRI && SEC { _mm256_min_epi16(_mm256_max_epi16(value, min), max) } else { value }
}

/// Sexton tal ur ett register till ett fält.
#[target_feature(enable = "avx2")]
#[inline]
fn store16(to: &mut [i16; 16], value: __m256i) {
    // SAFETY: fältet är 32 byte.
    unsafe { _mm256_storeu_si256(to.as_mut_ptr().cast(), value) }
}

/// Åtta tal ur ett register till ett fält.
#[target_feature(enable = "avx2")]
#[inline]
fn store8(to: &mut [i16; 8], value: __m128i) {
    // SAFETY: fältet är 16 byte.
    unsafe { _mm_storeu_si128(to.as_mut_ptr().cast(), value) }
}

/// Åtta punkter om en byte, i nedre halvan av ett register.
#[target_feature(enable = "avx2")]
#[inline]
fn bytes8(from: &[u8; 8]) -> __m128i {
    // SAFETY: fältet är 8 byte.
    unsafe { _mm_loadl_epi64(from.as_ptr().cast()) }
}

/// Åtta punkter om 16 bitar.
#[target_feature(enable = "avx2")]
#[inline]
fn words8(from: &[u16; 8]) -> __m128i {
    // SAFETY: fältet är 16 byte.
    unsafe { _mm_loadu_si128(from.as_ptr().cast()) }
}

/// Som `build_inside` i den enkla koden.
#[target_feature(enable = "avx2")]
#[inline]
pub(super) fn build_inside<P: Pixel>(src: &PlaneRef<P>, x0: usize, y0: usize, wide: bool, h: usize, block: &mut Block) {
    // Rad r i upplägget: bildens rad y0 - 2 + r från x0 - 2.
    let row = |r: usize| &src.row(y0 - 2 + r)[x0 - 2..];
    if wide {
        for (r, to) in block.as_chunks_mut::<STRIDE>().0.iter_mut().enumerate().take(h + 4) {
            widen12(row(r), to);
        }
    } else {
        for (r, to) in block.as_chunks_mut::<STRIDE>().0.iter_mut().enumerate().take(h + 3) {
            interleave8(row(r), row(r + 1), to);
        }
    }
}

/// De tolv första punkterna i `from` till de tolv första platserna i `to`.
#[target_feature(enable = "avx2")]
#[inline]
fn widen12<P: Pixel>(from: &[P], to: &mut [i16; 16]) {
    // Av sexton lästa punkter är det bara tolv som hör hit.
    let twelve = |v: __m256i| _mm256_blend_epi32::<0b1100_0000>(v, _mm256_setzero_si256());
    if let Some(from) = same::<P, u8>(from) {
        if let Some(px) = from.first_chunk::<16>() {
            // SAFETY: fältet är 16 byte.
            return store16(to, twelve(_mm256_cvtepu8_epi16(unsafe { _mm_loadu_si128(px.as_ptr().cast()) })));
        }
        if let (Some(first), Some(last)) = (from.first_chunk::<8>(), from.get(4..).and_then(|rest| rest.first_chunk::<8>())) {
            let (first, last) = (_mm_cvtepu8_epi16(bytes8(first)), _mm_cvtepu8_epi16(bytes8(last)));
            return store16(to, _mm256_set_m128i(_mm_srli_si128::<8>(last), first));
        }
    } else if let Some(from) = same::<P, u16>(from) {
        if let Some(px) = from.first_chunk::<16>() {
            // SAFETY: fältet är 32 byte.
            return store16(to, twelve(unsafe { _mm256_loadu_si256(px.as_ptr().cast()) }));
        }
        if let (Some(first), Some(last)) = (from.first_chunk::<8>(), from.get(4..).and_then(|rest| rest.first_chunk::<8>())) {
            return store16(to, _mm256_set_m128i(_mm_srli_si128::<8>(words8(last)), words8(first)));
        }
    }
    for (to, from) in to.iter_mut().zip(&from[..12]) {
        *to = from.to_i32() as i16;
    }
}

/// De åtta första punkterna i `a` och i `b`, varvade punkt för punkt.
#[target_feature(enable = "avx2")]
#[inline]
fn interleave8<P: Pixel>(a: &[P], b: &[P], to: &mut [i16; 16]) {
    if let (Some(a), Some(b)) = (same::<P, u8>(a), same::<P, u8>(b))
        && let (Some(a), Some(b)) = (a.first_chunk::<8>(), b.first_chunk::<8>())
    {
        return store16(to, _mm256_cvtepu8_epi16(_mm_unpacklo_epi8(bytes8(a), bytes8(b))));
    }
    if let (Some(a), Some(b)) = (same::<P, u16>(a), same::<P, u16>(b))
        && let (Some(a), Some(b)) = (a.first_chunk::<8>(), b.first_chunk::<8>())
    {
        let (a, b) = (words8(a), words8(b));
        return store16(to, _mm256_set_m128i(_mm_unpackhi_epi16(a, b), _mm_unpacklo_epi16(a, b)));
    }
    for (c, (a, b)) in a[..8].iter().zip(&b[..8]).enumerate() {
        to[2 * c] = a.to_i32() as i16;
        to[2 * c + 1] = b.to_i32() as i16;
    }
}

/// Som `write_whole` i den enkla koden.
#[target_feature(enable = "avx2")]
#[inline]
pub(super) fn write_whole<P: Pixel>(dst: &mut PlaneMut<P>, x0: usize, y0: usize, wide: bool, h: usize, out: &[[i16; 8]; 8]) {
    if wide {
        for (g, out) in out.iter().enumerate().take(h) {
            narrow8(dst.row_mut(x0, y0 + g, 8), words8i(out));
        }
    } else {
        // Varje grupp är två rader, varvade punkt för punkt: lägg dem efter varandra.
        let order = _mm_setr_epi8(0, 1, 4, 5, 8, 9, 12, 13, 2, 3, 6, 7, 10, 11, 14, 15);
        for (g, out) in out.iter().enumerate().take(h / 2) {
            let rows = _mm_shuffle_epi8(words8i(out), order);
            narrow4(dst.row_mut(x0, y0 + 2 * g, 4), rows);
            narrow4(dst.row_mut(x0, y0 + 2 * g + 1, 4), _mm_srli_si128::<8>(rows));
        }
    }
}

#[target_feature(enable = "avx2")]
#[inline]
fn words8i(from: &[i16; 8]) -> __m128i {
    // SAFETY: fältet är 16 byte.
    unsafe { _mm_loadu_si128(from.as_ptr().cast()) }
}

/// De åtta talen i `values` som punkter, de låga bitarna som `Pixel::from_i32`.
#[target_feature(enable = "avx2")]
#[inline]
fn narrow8<P: Pixel>(to: &mut [P], values: __m128i) {
    let mut wide = [0i16; 8];
    if let Some(to) = same_mut::<P, u8>(to).and_then(|to| to.first_chunk_mut::<8>()) {
        let low = _mm_and_si128(values, _mm_set1_epi16(0xff));
        // SAFETY: fältet är 8 byte.
        return unsafe { _mm_storel_epi64(to.as_mut_ptr().cast(), _mm_packus_epi16(low, low)) };
    }
    if let Some(to) = same_mut::<P, u16>(to).and_then(|to| to.first_chunk_mut::<8>()) {
        // SAFETY: fältet är 16 byte.
        return unsafe { _mm_storeu_si128(to.as_mut_ptr().cast(), values) };
    }
    store8(&mut wide, values);
    for (to, value) in to[..8].iter_mut().zip(wide) {
        *to = P::from_i32(i32::from(value));
    }
}

/// Som `narrow8` för de fyra första talen.
#[target_feature(enable = "avx2")]
#[inline]
fn narrow4<P: Pixel>(to: &mut [P], values: __m128i) {
    let mut wide = [0i16; 8];
    if let Some(to) = same_mut::<P, u8>(to).and_then(|to| to.first_chunk_mut::<4>()) {
        let low = _mm_and_si128(values, _mm_set1_epi16(0xff));
        *to = (_mm_cvtsi128_si32(_mm_packus_epi16(low, low)) as u32).to_le_bytes();
        return;
    }
    if let Some(to) = same_mut::<P, u16>(to).and_then(|to| to.first_chunk_mut::<4>()) {
        let all = _mm_cvtsi128_si64(values) as u64;
        *to = std::array::from_fn(|i| (all >> (16 * i)) as u16);
        return;
    }
    store8(&mut wide, values);
    for (to, value) in to[..4].iter_mut().zip(wide) {
        *to = P::from_i32(i32::from(value));
    }
}

/// Som `filter_block` i den enkla koden, med två grupper i taget. `groups`
/// ska vara jämnt.
#[target_feature(enable = "avx2")]
pub(super) fn filter_block(inside: bool, block: &Block, wide: bool, groups: usize, taps: &Taps, out: &mut [[i16; 8]; 8]) {
    const NARROW: usize = 2 * STRIDE;
    let strengths = (taps.primary.threshold != 0, taps.secondary.threshold != 0);
    if wide {
        match (inside, strengths.0, strengths.1) {
            (false, ..) => filter_groups::<true, true, true, STRIDE>(block, WIDE_FIRST, groups, 0, taps, out),
            (true, true, true) => filter_groups::<false, true, true, STRIDE>(block, WIDE_FIRST, groups, 0, taps, out),
            (true, true, false) => filter_groups::<false, true, false, STRIDE>(block, WIDE_FIRST, groups, 0, taps, out),
            (true, false, _) => filter_groups::<false, false, true, STRIDE>(block, WIDE_FIRST, groups, 0, taps, out),
        }
    } else {
        match (inside, strengths.0, strengths.1) {
            (false, ..) => filter_groups::<true, true, true, NARROW>(block, NARROW_FIRST, groups, 1, taps, out),
            (true, true, true) => filter_groups::<false, true, true, NARROW>(block, NARROW_FIRST, groups, 1, taps, out),
            (true, true, false) => filter_groups::<false, true, false, NARROW>(block, NARROW_FIRST, groups, 1, taps, out),
            (true, false, _) => filter_groups::<false, false, true, NARROW>(block, NARROW_FIRST, groups, 1, taps, out),
        }
    }
}

/// `filter_groups` i den enkla koden för två grupper i taget: den vid
/// `first + 2 * g * STEP` och nästa, `STEP` platser längre fram.
#[target_feature(enable = "avx2")]
#[inline]
fn filter_groups<const EDGE: bool, const PRI: bool, const SEC: bool, const STEP: usize>(
    block: &Block,
    first: usize,
    groups: usize,
    layout: usize,
    taps: &Taps,
    out: &mut [[i16; 8]; 8],
) {
    let (primary, secondary) = taps.places.split_at(4);
    for (g, out) in out.as_flattened_mut().chunks_exact_mut(16).enumerate().take(groups / 2) {
        let centre = first + 2 * g * STEP;
        let Some(x) = pair::<STEP>(block, centre) else { return };
        let mut all = Lanes { x, sum: _mm256_setzero_si256(), max: x, min: x };
        if PRI && all.class::<EDGE, STEP>(block, centre, layout, primary, &taps.primary).is_none() {
            return;
        }
        if SEC && all.class::<EDGE, STEP>(block, centre, layout, secondary, &taps.secondary).is_none() {
            return;
        }
        // SAFETY: skivan är 32 byte.
        unsafe { _mm256_storeu_si256(out.as_mut_ptr().cast(), all.finish()) };
    }
}

/// Två grupper om åtta punkter i ett block: den vid `at` i nedre halvan och
/// den `STEP` platser längre fram i övre.
#[target_feature(enable = "avx2")]
#[inline]
fn pair<const STEP: usize>(block: &Block, at: usize) -> Option<__m256i> {
    let both = block.get(at..)?.get(..STEP + 8)?;
    let (low, high): (&[i16; 8], &[i16; 8]) = (both.first_chunk()?, both.last_chunk()?);
    // SAFETY: fälten är 16 byte var.
    Some(unsafe { _mm256_loadu2_m128i(high.as_ptr().cast(), low.as_ptr().cast()) })
}

/// Sexton punkter som filtreras ihop: `Lanes` i den enkla koden, två gånger.
struct Lanes {
    x: __m256i,
    sum: __m256i,
    max: __m256i,
    min: __m256i,
}

impl Lanes {
    /// De primära eller de sekundära punkterna. Punkter med samma vikt läggs
    /// ihop först och gångras sedan: det ger samma tal, för allt räknas
    /// modulo två upphöjt till 16.
    #[target_feature(enable = "avx2")]
    #[inline]
    fn class<const EDGE: bool, const STEP: usize>(
        &mut self,
        block: &Block,
        centre: usize,
        layout: usize,
        places: &[Place],
        strength: &Strength,
    ) -> Option<()> {
        let threshold = _mm256_set1_epi16(strength.threshold);
        let shift = _mm_cvtsi32_si128(strength.shift as i32);
        let (near, far) = places.split_at(places.len() / 2);
        for (places, weight) in [(near, strength.weights[0]), (far, strength.weights[1])] {
            let mut part = _mm256_setzero_si256();
            for place in places {
                let p = pair::<STEP>(block, centre.wrapping_add_signed(place[layout]))?;
                part = _mm256_add_epi16(part, self.constrain::<EDGE>(p, threshold, shift));
            }
            self.sum = _mm256_add_epi16(self.sum, _mm256_mullo_epi16(part, _mm256_set1_epi16(weight)));
        }
        Some(())
    }

    /// constrain(p - x) för punkterna `p`, som också räknas till största och
    /// minsta värde. Steg för steg som `Lanes::add` i den enkla koden.
    #[target_feature(enable = "avx2")]
    #[inline]
    fn constrain<const EDGE: bool>(&mut self, p: __m256i, threshold: __m256i, shift: __m128i) -> __m256i {
        let p = if EDGE { _mm256_blendv_epi8(p, self.x, _mm256_cmpeq_epi16(p, _mm256_set1_epi16(MISSING))) } else { p };
        let diff = _mm256_sub_epi16(p, self.x);
        let size = _mm256_abs_epi16(diff);
        let room = _mm256_max_epi16(_mm256_sub_epi16(threshold, _mm256_sra_epi16(size, shift)), _mm256_setzero_si256());
        self.max = _mm256_max_epi16(self.max, p);
        self.min = _mm256_min_epi16(self.min, p);
        // Tecknet tillbaka: där skillnaden är noll är också det begränsade talet noll.
        _mm256_sign_epi16(_mm256_min_epi16(room, size), diff)
    }

    /// Clip3( min, max, x + ((8 + sum - (sum < 0)) >> 4) )
    #[target_feature(enable = "avx2")]
    #[inline]
    fn finish(&self) -> __m256i {
        let rounded = _mm256_add_epi16(_mm256_add_epi16(self.sum, _mm256_set1_epi16(8)), _mm256_srai_epi16::<15>(self.sum));
        let value = _mm256_add_epi16(self.x, _mm256_srai_epi16::<4>(rounded));
        _mm256_min_epi16(_mm256_max_epi16(value, self.min), self.max)
    }
}

/// Åtta punkter som den enkla kodens riktningssökning ser dem: skiftade ned
/// till åtta bitar och med 128 fråndraget.
#[target_feature(enable = "avx2")]
#[inline]
fn centred<P: Pixel>(px: &[P; 8], bits: u32) -> __m128i {
    let wide = if let Some(px) = same::<P, u8>(px).and_then(|px| px.first_chunk::<8>()) {
        // SAFETY: fältet är 8 byte.
        _mm_cvtepu8_epi16(unsafe { _mm_loadl_epi64(px.as_ptr().cast()) })
    } else if let Some(px) = same::<P, u16>(px).and_then(|px| px.first_chunk::<8>()) {
        // SAFETY: fältet är 16 byte.
        unsafe { _mm_loadu_si128(px.as_ptr().cast()) }
    } else {
        // Andra sorter finns inte i avkodaren. Räkna dem som den enkla koden.
        let plain: [i16; 8] = px.map(|from| ((from.to_i32() >> bits).min(255) - 128) as i16);
        // SAFETY: fältet är 16 byte.
        return unsafe { _mm_loadu_si128(plain.as_ptr().cast()) };
    };
    let low = _mm_min_epu16(_mm_srl_epi16(wide, _mm_cvtsi32_si128(bits as i32)), _mm_set1_epi16(255));
    _mm_sub_epi16(low, _mm_set1_epi16(128))
}

/// Flyttar varje halva `$lanes` punkter uppåt eller nedåt och fyller på med nollor.
macro_rules! up {
    ($v:expr, $lanes:literal) => {
        _mm256_slli_si256::<{ 2 * $lanes }>($v)
    };
}
macro_rules! down {
    ($v:expr, $lanes:literal) => {
        _mm256_srli_si256::<{ 2 * $lanes }>($v)
    };
}

/// 7.15.2 för åtta rader om åtta punkter, som `direction` i den enkla koden.
///
/// Två riktningar räknas åt gången, en i vardera halvan av ett register:
/// raderna ligger två och två, rad i nedtill och rad 7 - i upptill, och en
/// riktnings spegelbild behöver då samma förskjutningar. Summorna längs en
/// riktning är upp till femton och ligger i två register, de åtta första
/// (`low`) och resten (`high`).
#[target_feature(enable = "avx2")]
pub(super) fn direction<P: Pixel>(px: &[&[P; 8]; 8], bits: u32) -> (usize, i32) {
    let rows = |i: usize| _mm256_set_m128i(centred(px[7 - i], bits), centred(px[i], bits));
    let (y0, y1, y2, y3) = (rows(0), rows(1), rows(2), rows(3));
    let add = |a: __m256i, b: __m256i| _mm256_add_epi16(a, b);
    let swap = |v: __m256i| _mm256_permute2x128_si256::<1>(v, v);

    // diagonal[0] nedtill och diagonal[1] upptill: rad i flyttas i steg i den
    // ena och 7 - i steg i den andra.
    let near = add(add(y0, up!(y1, 1)), add(up!(y2, 2), up!(y3, 3)));
    let far = add(add(up!(y0, 7), up!(y1, 6)), add(up!(y2, 5), up!(y3, 4)));
    let near_high = add(down!(y1, 7), add(down!(y2, 6), down!(y3, 5)));
    let far_high = add(add(down!(y0, 1), down!(y1, 2)), add(down!(y2, 3), down!(y3, 4)));
    let diagonal = (add(near, swap(far)), add(near_high, swap(far_high)));

    // steep[3] nedtill och steep[2] upptill: raderna två och två, flyttade
    // k steg i den ena och 3 - k i den andra.
    let (z0, z1) = (add(y0, y1), add(y2, y3));
    let upright = (
        add(add(z0, up!(z1, 1)), swap(add(up!(z1, 2), up!(z0, 3)))),
        add(down!(z1, 7), swap(add(down!(z1, 6), down!(z0, 5)))),
    );
    let all = add(z0, z1);
    let cols = _mm_add_epi16(_mm256_castsi256_si128(all), _mm256_extracti128_si256::<1>(all));

    // steep[0] nedtill och steep[1] upptill: radernas punkter två och två,
    // flyttade som för diagonalerna.
    let ones = _mm256_set1_epi16(1);
    let sums = [_mm256_madd_epi16(y0, ones), _mm256_madd_epi16(y1, ones), _mm256_madd_epi16(y2, ones), _mm256_madd_epi16(y3, ones)];
    let zero = _mm256_setzero_si256();
    let [w0, w1, w2, w3] = sums.map(|sum| _mm256_packs_epi32(sum, zero));
    let near = add(add(w0, up!(w1, 1)), add(up!(w2, 2), up!(w3, 3)));
    let far = add(add(up!(w0, 7), up!(w1, 6)), add(up!(w2, 5), up!(w3, 4)));
    let flat = (add(near, swap(far)), swap(add(down!(w0, 1), add(down!(w1, 2), down!(w2, 3)))));

    // Radernas summor: rad 0 till 3 nedtill och rad 7 till 4 upptill.
    let rows = _mm256_hadd_epi32(_mm256_hadd_epi32(sums[0], sums[1]), _mm256_hadd_epi32(sums[2], sums[3]));
    let rows = _mm256_mullo_epi32(rows, rows);
    let rows = _mm_add_epi32(_mm256_castsi256_si128(rows), _mm256_extracti128_si256::<1>(rows));
    let straight = _mm256_mullo_epi32(_mm256_set_m128i(_mm_madd_epi16(cols, cols), rows), _mm256_set1_epi32(div(8)));

    // Kvadraterna gånger sina vikter, och summan av de fyra talen i varje halva.
    let diagonal = weigh(diagonal, DIAGONAL_ORDER, [div(1), div(2), div(3), div(4)], [div(5), div(6), div(7), div(8)]);
    let flat = weigh(flat, STEEP_ORDER, [div(2), div(4), div(6), div(8)], [div(8); 4]);
    let upright = weigh(upright, STEEP_ORDER, [div(2), div(4), div(6), div(8)], [div(8); 4]);
    let costs = _mm256_hadd_epi32(_mm256_hadd_epi32(diagonal, flat), _mm256_hadd_epi32(straight, upright));
    // Nu ligger kostnaderna 0, 1, 2 och 7 nedtill och 4, 3, 6 och 5 upptill.
    let costs = _mm256_permutevar8x32_epi32(costs, _mm256_setr_epi32(0, 1, 2, 5, 4, 7, 6, 3));
    let mut cost = [0i32; 8];
    // SAFETY: fältet är 32 byte.
    unsafe { _mm256_storeu_si256(cost.as_mut_ptr().cast(), costs) };
    strongest(&cost)
}

fn div(i: usize) -> i32 {
    i32::from(DIV_TABLE[i])
}

/// Var i `high` den summa ligger som har samma vikt som summan på varje plats
/// i `low`: för diagonalerna hör summa i ihop med summa 14 - i, och för de
/// branta riktningarna summa j med summa 10 - j. Platser utan partner blir noll.
const DIAGONAL_ORDER: [i8; 16] = [12, 13, 10, 11, 8, 9, 6, 7, 4, 5, 2, 3, 0, 1, -1, -1];
const STEEP_ORDER: [i8; 16] = [4, 5, 2, 3, 0, 1, -1, -1, -1, -1, -1, -1, -1, -1, -1, -1];

/// Summan av `partial[k] * partial[k] * vikt` i fyra delar per halva, för
/// summorna `partial` längs två riktningar (`low` och `high`).
#[target_feature(enable = "avx2")]
#[inline]
fn weigh((low, high): (__m256i, __m256i), order: [i8; 16], weights_low: [i32; 4], weights_high: [i32; 4]) -> __m256i {
    // SAFETY: fältet är 16 byte.
    let order = _mm256_broadcastsi128_si256(unsafe { _mm_loadu_si128(order.as_ptr().cast()) });
    let partner = _mm256_shuffle_epi8(high, order);
    let (a, b) = (_mm256_unpacklo_epi16(low, partner), _mm256_unpackhi_epi16(low, partner));
    let both = |w: [i32; 4]| _mm256_setr_epi32(w[0], w[1], w[2], w[3], w[0], w[1], w[2], w[3]);
    _mm256_add_epi32(
        _mm256_mullo_epi32(_mm256_madd_epi16(a, a), both(weights_low)),
        _mm256_mullo_epi32(_mm256_madd_epi16(b, b), both(weights_high)),
    )
}
