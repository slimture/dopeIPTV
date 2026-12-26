//! Hela förutsägelsen ur en referens i ett svep, för x86-64 med AVX2: båda
//! filtren, avrundningen och skrivningen, utan mellanlager för rutan. Den ger
//! samma tal som den enkla koden i `inter`, som är förlagan.
//!
//! Rutan görs i remsor om 16, 8 eller 4 kolumner. Det vågräta steget lämnar
//! raderna i och i + 1 flätade, så som pmaddwd vill ha dem, i `pairs`; det
//! lodräta läser dem därifrån i samma instruktion som gångrar. Då behövs
//! inga flyttar mellan register, och varje rad flätas bara en gång.
//!
//! Gränserna prövas en gång för hela rutan, i `block`. Efter det går allt
//! med pekare: en prövning för varje läsning kostade mer än själva filtret.
use super::super::super::plane::{Pixel, PlaneMut, PlaneRef};
use super::super::{MAX_SIZE, Rounding};
use std::arch::x86_64::*;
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
pub(super) fn reads(bytes: usize, w: usize, n: usize) -> usize {
    match (bytes, n) {
        (_, 0) => w.max(4),
        (1, _) => w.max(8) + 8,
        _ if w <= 4 => 8,
        _ => w + 2 * n - 1,
    }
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
    max: __m256i,
    /// MEAN: det som läggs till summan av de två förutsägelserna, och skiftet.
    add: __m256i,
    count: __m128i,
}

impl<P: Pixel> Put<P> {
    #[target_feature(enable = "avx2")]
    #[inline]
    fn new<const KIND: u8>(out: &Out<'_, P, KIND>, post: u32) -> Self {
        Put {
            pixels: out.pixels,
            stride: out.stride,
            words: out.words,
            first: out.first,
            w: out.w,
            h: out.h,
            max: _mm256_set1_epi16(out.max as i16),
            // 2 * bias och halva steget. Summan mättas: allt utanför 16 bitar
            // ligger utanför bildpunkterna och klipps ändå.
            add: _mm256_set1_epi16((2 * out.bias + (1 << post)) as i16),
            count: _mm_cvtsi32_si128(post as i32 + 1),
        }
    }

    /// Sexton tal till rad `r` från kolumn `c`.
    ///
    /// # Safety
    /// Raden och kolumnerna ska ligga i rutan som `Out` skapades för.
    #[target_feature(enable = "avx2")]
    #[inline]
    unsafe fn put16<const KIND: u8>(&self, r: usize, c: usize, value: __m256i) {
        debug_assert!(r < self.h && c + 16 <= self.w);
        // SAFETY: anroparens löfte; `Out` har prövat att rutan ryms.
        unsafe {
            if KIND == WORDS {
                return _mm256_storeu_si256(self.words.add(r * self.w + c).cast(), value);
            }
            let mut value = value;
            if KIND == MEAN {
                let first = _mm256_loadu_si256(self.first.add(r * self.w + c).cast());
                value = _mm256_sra_epi16(_mm256_adds_epi16(_mm256_adds_epi16(value, first), self.add), self.count);
            }
            let to = self.pixels.add(r * self.stride + c);
            if P::BYTES == 1 {
                _mm_storeu_si128(to.cast(), _mm_packus_epi16(_mm256_castsi256_si128(value), _mm256_extracti128_si256::<1>(value)));
            } else {
                _mm256_storeu_si256(to.cast(), _mm256_min_epi16(_mm256_max_epi16(value, _mm256_setzero_si256()), self.max));
            }
        }
    }

    /// Som `put16` för `N` tal: åtta, fyra eller två.
    ///
    /// # Safety
    /// Som `put16`.
    #[target_feature(enable = "avx2")]
    #[inline]
    unsafe fn put<const KIND: u8, const N: usize>(&self, r: usize, c: usize, value: __m128i) {
        debug_assert!(r < self.h && c + N <= self.w);
        // SAFETY: anroparens löfte; `Out` har prövat att rutan ryms.
        unsafe {
            if KIND == WORDS {
                return store::<N>(self.words.add(r * self.w + c).cast(), value);
            }
            let mut value = value;
            if KIND == MEAN {
                let first = self.first.add(r * self.w + c);
                let first = match N {
                    8 => _mm_loadu_si128(first.cast()),
                    4 => _mm_loadl_epi64(first.cast()),
                    _ => _mm_cvtsi32_si128(first.cast::<i32>().read_unaligned()),
                };
                let add = _mm256_castsi256_si128(self.add);
                value = _mm_sra_epi16(_mm_adds_epi16(_mm_adds_epi16(value, first), add), self.count);
            }
            let to = self.pixels.add(r * self.stride + c);
            if P::BYTES == 1 {
                let value = _mm_packus_epi16(value, value);
                match N {
                    8 => _mm_storel_epi64(to.cast(), value),
                    4 => to.cast::<i32>().write_unaligned(_mm_cvtsi128_si32(value)),
                    _ => to.cast::<i16>().write_unaligned(_mm_cvtsi128_si32(value) as i16),
                }
            } else {
                store::<N>(to.cast(), _mm_min_epi16(_mm_max_epi16(value, _mm_setzero_si128()), _mm256_castsi256_si128(self.max)));
            }
        }
    }
}

/// De `N` första talen om 16 bitar.
///
/// # Safety
/// `N` tal ska gå att skriva från `to`.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn store<const N: usize>(to: *mut i16, value: __m128i) {
    // SAFETY: anroparens löfte.
    unsafe {
        match N {
            8 => _mm_storeu_si128(to.cast(), value),
            4 => _mm_storel_epi64(to.cast(), value),
            _ => to.cast::<i32>().write_unaligned(_mm_cvtsi128_si32(value)),
        }
    }
}

/// Paren av byte för pmaddubsw: utdata `j` i var halva tar byte `j + 2 * k`
/// och nästa för par `k`, räknat från halvans första byte.
static BYTES: [[u8; 32]; 4] = {
    let mut masks = [[0u8; 32]; 4];
    let mut k = 0;
    while k < 4 {
        let mut i = 0;
        while i < 32 {
            masks[k][i] = (2 * k + i % 16 / 2 + i % 2) as u8;
            i += 1;
        }
        k += 1;
    }
    masks
};

/// Samma för två rader med åtta byte var i ett register om 16, fyra utdata
/// för varje rad.
static BYTES4: [[u8; 16]; 2] = {
    let mut masks = [[0u8; 16]; 2];
    let mut k = 0;
    while k < 2 {
        let mut i = 0;
        while i < 16 {
            masks[k][i] = (i / 8 * 8 + 2 * k + i % 8 / 2 + i % 2) as u8;
            i += 1;
        }
        k += 1;
    }
    masks
};

/// Paren för pmaddwd: fyra utdata ur åtta tal om 16 bitar.
static WORDS4: [[u8; 16]; 2] = {
    let mut masks = [[0u8; 16]; 2];
    let mut k = 0;
    while k < 2 {
        let mut i = 0;
        while i < 16 {
            // Utdata i / 4 tar talen i / 4 + 2 * k och nästa.
            masks[k][i] = (2 * (i / 4 + 2 * k + i % 4 / 2) + i % 2) as u8;
            i += 1;
        }
        k += 1;
    }
    masks
};

#[target_feature(enable = "avx2")]
#[inline]
fn mask32(mask: &[u8; 32]) -> __m256i {
    // SAFETY: fältet är 32 byte.
    unsafe { _mm256_loadu_si256(mask.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn mask16(mask: &[u8; 16]) -> __m128i {
    // SAFETY: fältet är 16 byte.
    unsafe { _mm_loadu_si128(mask.as_ptr().cast()) }
}

/// De `2 * N` mittersta tapparna två och två: halverade i 16 bitar för
/// pmaddubsw (alla tappar är jämna, så inget går förlorat), hela i 32 bitar
/// för pmaddwd.
#[target_feature(enable = "avx2")]
#[inline]
fn byte_taps<const N: usize>(taps: &[i16; 8]) -> [__m256i; N] {
    std::array::from_fn(|k| {
        let (a, b) = (taps[4 - N + 2 * k] >> 1, taps[5 - N + 2 * k] >> 1);
        _mm256_set1_epi16(i16::from_le_bytes([a as u8, b as u8]))
    })
}

#[target_feature(enable = "avx2")]
#[inline]
fn word_taps<const N: usize>(taps: &[i16; 8]) -> [__m256i; N] {
    std::array::from_fn(|k| {
        let (a, b) = (taps[4 - N + 2 * k], taps[5 - N + 2 * k]);
        _mm256_set1_epi32((i32::from(b) << 16) | (i32::from(a) & 0xffff))
    })
}

/// Två halvor om 128 bitar ur minnet, den första underst.
///
/// # Safety
/// 16 byte ska gå att läsa från `low` och från `high`.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn load2(low: *const u8, high: *const u8) -> __m256i {
    // SAFETY: anroparens löfte.
    unsafe { _mm256_inserti128_si256::<1>(_mm256_castsi128_si256(_mm_loadu_si128(low.cast())), _mm_loadu_si128(high.cast())) }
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
}

/// Avrundningen i det vågräta steget.
#[derive(Clone, Copy)]
struct Round {
    add: __m256i,
    count: __m128i,
}

impl Round {
    /// ( x + add ) >> shift, i fält om 16 eller 32 bitar.
    #[target_feature(enable = "avx2")]
    #[inline]
    fn new<const BITS: u32>(add: i32, shift: u32) -> Self {
        let add = if BITS == 16 { _mm256_set1_epi16(add as i16) } else { _mm256_set1_epi32(add) };
        Round { add, count: _mm_cvtsi32_si128(shift as i32) }
    }
}

/// Vågrätt över byte: åtta utdata i var halva av `bytes`.
#[target_feature(enable = "avx2")]
#[inline]
fn across_bytes<const N: usize>(bytes: __m256i, taps: &[__m256i; N], round: Round) -> __m256i {
    let mut sum = _mm256_maddubs_epi16(_mm256_shuffle_epi8(bytes, mask32(&BYTES[0])), taps[0]);
    for k in 1..N {
        sum = _mm256_add_epi16(sum, _mm256_maddubs_epi16(_mm256_shuffle_epi8(bytes, mask32(&BYTES[k])), taps[k]));
    }
    _mm256_sra_epi16(_mm256_add_epi16(sum, round.add), round.count)
}

/// Samma för två rader om fyra utdata, med åtta byte ur var rad.
#[target_feature(enable = "avx2")]
#[inline]
fn across_bytes4(bytes: __m128i, taps: &[__m256i; 2], round: Round) -> __m128i {
    let a = _mm_maddubs_epi16(_mm_shuffle_epi8(bytes, mask16(&BYTES4[0])), _mm256_castsi256_si128(taps[0]));
    let b = _mm_maddubs_epi16(_mm_shuffle_epi8(bytes, mask16(&BYTES4[1])), _mm256_castsi256_si128(taps[1]));
    _mm_sra_epi16(_mm_add_epi16(_mm_add_epi16(a, b), _mm256_castsi256_si128(round.add)), round.count)
}

/// Vågrätt över sexton punkter om 16 bitar: de jämna utdata och de udda, i
/// fält om 32 bitar.
///
/// # Safety
/// `from` ska gå att läsa i `16 + 2 * N - 1` punkter.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn across16<const N: usize>(from: *const u8, taps: &[__m256i; N], round: Round) -> (__m256i, __m256i) {
    let (mut even, mut odd) = (round.add, round.add);
    for (k, tap) in taps.iter().enumerate() {
        // SAFETY: den sista läsningen slutar 2 * N - 1 punkter efter de sexton.
        let (a, b) = unsafe { (_mm256_loadu_si256(from.add(4 * k).cast()), _mm256_loadu_si256(from.add(4 * k + 2).cast())) };
        even = _mm256_add_epi32(even, _mm256_madd_epi16(a, *tap));
        odd = _mm256_add_epi32(odd, _mm256_madd_epi16(b, *tap));
    }
    (_mm256_sra_epi32(even, round.count), _mm256_sra_epi32(odd, round.count))
}

/// Samma för åtta punkter: de jämna utdata i den undre halvan, de udda i den
/// övre.
///
/// # Safety
/// `from` ska gå att läsa i `8 + 2 * N - 1` punkter.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn across8<const N: usize>(from: *const u8, taps: &[__m256i; N], round: Round) -> __m256i {
    let mut sum = round.add;
    for (k, tap) in taps.iter().enumerate() {
        // SAFETY: den sista läsningen slutar 2 * N - 1 punkter efter de åtta.
        let both = unsafe { load2(from.add(4 * k), from.add(4 * k + 2)) };
        sum = _mm256_add_epi32(sum, _mm256_madd_epi16(both, *tap));
    }
    _mm256_sra_epi32(sum, round.count)
}

/// Fyra utdata i fält om 32 bitar, ur åtta punkter om 16 bitar.
#[target_feature(enable = "avx2")]
#[inline]
fn across4(points: __m128i, taps: &[__m256i; 2], round: Round) -> __m128i {
    let a = _mm_madd_epi16(_mm_shuffle_epi8(points, mask16(&WORDS4[0])), _mm256_castsi256_si128(taps[0]));
    let b = _mm_madd_epi16(_mm_shuffle_epi8(points, mask16(&WORDS4[1])), _mm256_castsi256_si128(taps[1]));
    _mm_sra_epi32(_mm_add_epi32(_mm_add_epi32(a, b), _mm256_castsi256_si128(round.add)), round.count)
}

/// Jämna och udda utdata i fält om 32 bitar, som tal om 16 bitar i ordning.
#[target_feature(enable = "avx2")]
#[inline]
fn weave16(even: __m256i, odd: __m256i) -> __m256i {
    _mm256_blend_epi16::<0xAA>(even, _mm256_slli_epi32::<16>(odd))
}

#[target_feature(enable = "avx2")]
#[inline]
fn weave8(both: __m256i) -> __m128i {
    _mm_blend_epi16::<0xAA>(_mm256_castsi256_si128(both), _mm_slli_epi32::<16>(_mm256_extracti128_si256::<1>(both)))
}

/// Ordningen i `pairs` och därmed i det lodräta stegets fält om 32 bitar.
/// ORDERED: kolumn 0 till 3 och 8 till 11 i det ena registret (0 till 3 och 4
/// till 7 när det bara finns ett). ODDS: jämna kolumner för sig.
const ORDERED: bool = false;
const ODDS: bool = true;

/// Det lodräta steget för sexton kolumner: `h` rader ur `pairs`, två
/// register per rad.
///
/// # Safety
/// `pairs` ska ha `2 * ( h + 2 * N - 2 )` register, och kolumnerna från `c`
/// ska ligga i rutan.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn down16<P: Pixel, const KIND: u8, const N: usize, const ORDER: bool>(
    pairs: *const __m256i,
    taps: &[__m256i; N],
    round: Round,
    put: &Put<P>,
    c: usize,
) {
    for r in 0..put.h {
        let (mut a, mut b) = (round.add, round.add);
        for (k, tap) in taps.iter().enumerate() {
            // SAFETY: r + 2 * k är högst h + 2 * N - 3.
            let (low, high) = unsafe { (_mm256_loadu_si256(pairs.add(2 * r + 4 * k)), _mm256_loadu_si256(pairs.add(2 * r + 4 * k + 1))) };
            a = _mm256_add_epi32(a, _mm256_madd_epi16(low, *tap));
            b = _mm256_add_epi32(b, _mm256_madd_epi16(high, *tap));
        }
        let (a, b) = (_mm256_sra_epi32(a, round.count), _mm256_sra_epi32(b, round.count));
        let value = if ORDER == ODDS { weave16(a, b) } else { _mm256_packs_epi32(a, b) };
        // SAFETY: anroparens löfte.
        unsafe { put.put16::<KIND>(r, c, value) };
    }
}

/// Samma för åtta kolumner, ett register per rad.
///
/// # Safety
/// `pairs` ska ha `h + 2 * N - 2` register, och kolumnerna ska ligga i rutan.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn down8<P: Pixel, const KIND: u8, const N: usize, const ORDER: bool>(
    pairs: *const __m256i,
    taps: &[__m256i; N],
    round: Round,
    put: &Put<P>,
    c: usize,
) {
    for r in 0..put.h {
        let mut sum = round.add;
        for (k, tap) in taps.iter().enumerate() {
            // SAFETY: r + 2 * k är högst h + 2 * N - 3.
            let both = unsafe { _mm256_loadu_si256(pairs.add(r + 2 * k)) };
            sum = _mm256_add_epi32(sum, _mm256_madd_epi16(both, *tap));
        }
        let sum = _mm256_sra_epi32(sum, round.count);
        let value = if ORDER == ODDS { weave8(sum) } else { _mm_packs_epi32(_mm256_castsi256_si128(sum), _mm256_extracti128_si256::<1>(sum)) };
        // SAFETY: anroparens löfte.
        unsafe { put.put::<KIND, 8>(r, c, value) };
    }
}

/// Samma för `W` kolumner, fyra eller två, i halva register.
///
/// # Safety
/// `pairs` ska ha `h + 2 * N - 2` halva register, och rutan ska vara `W` bred.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn down4<P: Pixel, const KIND: u8, const N: usize, const W: usize>(pairs: *const __m128i, taps: &[__m256i; N], round: Round, put: &Put<P>) {
    for r in 0..put.h {
        let mut sum = _mm256_castsi256_si128(round.add);
        for (k, tap) in taps.iter().enumerate() {
            // SAFETY: r + 2 * k är högst h + 2 * N - 3.
            let both = unsafe { _mm_loadu_si128(pairs.add(r + 2 * k)) };
            sum = _mm_add_epi32(sum, _mm_madd_epi16(both, _mm256_castsi256_si128(*tap)));
        }
        let sum = _mm_sra_epi32(sum, round.count);
        // SAFETY: anroparens löfte.
        unsafe { put.put::<KIND, W>(r, 0, _mm_packs_epi32(sum, sum)) };
    }
}

/// Båda filtren.
///
/// # Safety
/// `from` ska rymma `h + 2 * V - 1` rader om `reads` punkter, och `pairs`
/// ska vara prövat av `block`.
#[target_feature(enable = "avx2")]
unsafe fn both_ways<P: Pixel, const KIND: u8, const H: usize, const V: usize>(
    from: From,
    filters: (&[i16; 8], &[i16; 8]),
    across: Round,
    down: Round,
    pairs: *mut __m256i,
    put: &Put<P>,
) {
    let (w, rows) = (put.w, put.h + 2 * V - 1);
    let taps_v = word_taps::<V>(filters.1);
    // SAFETY (hela funktionen): läsningarna håller sig inom `reads` punkter
    // på `rows` rader, och `pairs` skrivs med ett par mindre än raderna.
    unsafe {
        if P::BYTES == 1 {
            let taps = byte_taps::<H>(filters.0);
            let mut c = 0;
            while c + 16 <= w {
                let line = |r: usize| across_bytes(load2(from.at(r, c, 24), from.at(r, c + 8, 16)), &taps, across);
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(2 * r - 2), _mm256_unpacklo_epi16(prev, next));
                    _mm256_storeu_si256(pairs.add(2 * r - 1), _mm256_unpackhi_epi16(prev, next));
                    prev = next;
                }
                down16::<P, KIND, V, ORDERED>(pairs, &taps_v, down, put, c);
                c += 16;
            }
            if w == 8 {
                // Två rader på en gång, en i var halva. Fyra tal ur raden
                // flyttas till var halva, så att paren hamnar i ordning.
                let line = |r: usize| across_bytes(load2(from.at(r, 0, 16), from.at(r + 1, 0, 16)), &taps, across);
                let first = _mm256_castsi128_si256(_mm_loadu_si128(from.at(0, 0, 16).cast()));
                let mut prev = _mm256_permute4x64_epi64::<0x10>(across_bytes(first, &taps, across));
                for r in (1..rows).step_by(2) {
                    let two = line(r);
                    let (a, b) = (_mm256_permute4x64_epi64::<0x10>(two), _mm256_permute4x64_epi64::<0x32>(two));
                    _mm256_storeu_si256(pairs.add(r - 1), _mm256_unpacklo_epi16(prev, a));
                    _mm256_storeu_si256(pairs.add(r), _mm256_unpacklo_epi16(a, b));
                    prev = b;
                }
                down8::<P, KIND, V, ORDERED>(pairs, &taps_v, down, put, 0);
            } else if w <= 4 {
                let taps = byte_taps::<2>(filters.0);
                let pairs = pairs.cast::<__m128i>();
                let half = |r: usize| _mm_loadl_epi64(from.at(r, 0, 8).cast());
                let mut prev = across_bytes4(half(0), &taps, across);
                for r in (1..rows).step_by(2) {
                    let two = across_bytes4(_mm_unpacklo_epi64(half(r), half(r + 1)), &taps, across);
                    let next = _mm_unpackhi_epi64(two, two);
                    _mm_storeu_si128(pairs.add(r - 1), _mm_unpacklo_epi16(prev, two));
                    _mm_storeu_si128(pairs.add(r), _mm_unpacklo_epi16(two, next));
                    prev = next;
                }
                down4_or_2::<P, KIND, V>(pairs, &taps_v, down, put);
            }
        } else {
            let taps = word_taps::<H>(filters.0);
            let mut c = 0;
            while c + 16 <= w {
                let line = |r: usize| across16(from.at(r, 2 * c, 32 + 4 * H - 2), &taps, across);
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(2 * r - 2), weave16(prev.0, next.0));
                    _mm256_storeu_si256(pairs.add(2 * r - 1), weave16(prev.1, next.1));
                    prev = next;
                }
                down16::<P, KIND, V, ODDS>(pairs, &taps_v, down, put, c);
                c += 16;
            }
            if w == 8 {
                let line = |r: usize| across8(from.at(r, 0, 16 + 4 * H - 2), &taps, across);
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(r - 1), weave16(prev, next));
                    prev = next;
                }
                down8::<P, KIND, V, ODDS>(pairs, &taps_v, down, put, 0);
            } else if w <= 4 {
                let taps = word_taps::<2>(filters.0);
                let pairs = pairs.cast::<__m128i>();
                let line = |r: usize| across4(_mm_loadu_si128(from.at(r, 0, 16).cast()), &taps, across);
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm_storeu_si128(pairs.add(r - 1), _mm_blend_epi16::<0xAA>(prev, _mm_slli_epi32::<16>(next)));
                    prev = next;
                }
                down4_or_2::<P, KIND, V>(pairs, &taps_v, down, put);
            }
        }
    }
}

/// # Safety
/// Som `down4`.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn down4_or_2<P: Pixel, const KIND: u8, const N: usize>(pairs: *const __m128i, taps: &[__m256i; N], round: Round, put: &Put<P>) {
    // SAFETY: anroparens löfte.
    unsafe {
        if put.w == 4 { down4::<P, KIND, N, 4>(pairs, taps, round, put) } else { down4::<P, KIND, N, 2>(pairs, taps, round, put) }
    }
}

/// Bara vågrätt. Avrundningen i `round` är de två stegens i ett.
///
/// # Safety
/// `from` ska rymma `h` rader om `reads` punkter.
#[target_feature(enable = "avx2")]
unsafe fn only_across<P: Pixel, const KIND: u8, const H: usize>(from: From, filter: &[i16; 8], round: Round, bias: __m256i, put: &Put<P>) {
    let w = put.w;
    let half_bias = _mm256_castsi256_si128(bias);
    // SAFETY (hela funktionen): läsningarna håller sig inom `reads` punkter
    // på `h` rader och skrivningarna inom rutan.
    unsafe {
        if P::BYTES == 1 {
            let taps = byte_taps::<H>(filter);
            if w >= 16 {
                for r in 0..put.h {
                    for c in (0..w).step_by(16) {
                        let value = across_bytes(load2(from.at(r, c, 24), from.at(r, c + 8, 16)), &taps, round);
                        put.put16::<KIND>(r, c, if KIND == PIXELS { value } else { _mm256_sub_epi16(value, bias) });
                    }
                }
            } else if w == 8 {
                for r in (0..put.h).step_by(2) {
                    let two = across_bytes(load2(from.at(r, 0, 16), from.at(r + 1, 0, 16)), &taps, round);
                    let two = if KIND == PIXELS { two } else { _mm256_sub_epi16(two, bias) };
                    put.put::<KIND, 8>(r, 0, _mm256_castsi256_si128(two));
                    put.put::<KIND, 8>(r + 1, 0, _mm256_extracti128_si256::<1>(two));
                }
            } else {
                let taps = byte_taps::<2>(filter);
                let half = |r: usize| _mm_loadl_epi64(from.at(r, 0, 8).cast());
                for r in (0..put.h).step_by(2) {
                    let two = across_bytes4(_mm_unpacklo_epi64(half(r), half(r + 1)), &taps, round);
                    let two = if KIND == PIXELS { two } else { _mm_sub_epi16(two, half_bias) };
                    put_4_or_2::<P, KIND>(put, r, two);
                    put_4_or_2::<P, KIND>(put, r + 1, _mm_unpackhi_epi64(two, two));
                }
            }
        } else {
            let taps = word_taps::<H>(filter);
            for r in 0..put.h {
                if w >= 16 {
                    for c in (0..w).step_by(16) {
                        let (even, odd) = across16(from.at(r, 2 * c, 32 + 4 * H - 2), &taps, round);
                        put.put16::<KIND>(r, c, weave16(even, odd));
                    }
                } else if w == 8 {
                    put.put::<KIND, 8>(r, 0, weave8(across8(from.at(r, 0, 16 + 4 * H - 2), &taps, round)));
                } else {
                    let taps = word_taps::<2>(filter);
                    let value = across4(_mm_loadu_si128(from.at(r, 0, 16).cast()), &taps, round);
                    put_4_or_2::<P, KIND>(put, r, _mm_packs_epi32(value, value));
                }
            }
        }
    }
}

/// # Safety
/// Raden ska ligga i rutan, som ska vara fyra eller två bred.
#[target_feature(enable = "avx2")]
#[inline]
unsafe fn put_4_or_2<P: Pixel, const KIND: u8>(put: &Put<P>, r: usize, value: __m128i) {
    // SAFETY: anroparens löfte.
    unsafe { if put.w == 4 { put.put::<KIND, 4>(r, 0, value) } else { put.put::<KIND, 2>(r, 0, value) } }
}

/// Bara lodrätt, rakt ur planet.
///
/// # Safety
/// Som `both_ways`.
#[target_feature(enable = "avx2")]
unsafe fn only_down<P: Pixel, const KIND: u8, const V: usize>(from: From, filter: &[i16; 8], round: Round, bias: __m256i, pairs: *mut __m256i, put: &Put<P>) {
    let (w, rows) = (put.w, put.h + 2 * V - 1);
    // SAFETY (hela funktionen): som i `both_ways`.
    unsafe {
        if P::BYTES == 1 {
            let taps = byte_taps::<V>(filter);
            let mut c = 0;
            while c + 16 <= w {
                // Åtta byte i var halva, så att paren hamnar i ordning.
                let line = |r: usize| _mm256_permute4x64_epi64::<0x10>(_mm256_castsi128_si256(_mm_loadu_si128(from.at(r, c, 16).cast())));
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(r - 1), _mm256_unpacklo_epi8(prev, next));
                    prev = next;
                }
                for r in 0..put.h {
                    let mut sum = round.add;
                    for (k, tap) in taps.iter().enumerate() {
                        sum = _mm256_add_epi16(sum, _mm256_maddubs_epi16(_mm256_loadu_si256(pairs.add(r + 2 * k)), *tap));
                    }
                    let value = _mm256_sra_epi16(sum, round.count);
                    put.put16::<KIND>(r, c, if KIND == PIXELS { value } else { _mm256_sub_epi16(value, bias) });
                }
                c += 16;
            }
            if c < w {
                let pairs = pairs.cast::<__m128i>();
                let line = |r: usize| {
                    if w == 8 { _mm_loadl_epi64(from.at(r, 0, 8).cast()) } else { _mm_cvtsi32_si128(from.at(r, 0, 4).cast::<i32>().read_unaligned()) }
                };
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm_storeu_si128(pairs.add(r - 1), _mm_unpacklo_epi8(prev, next));
                    prev = next;
                }
                for r in 0..put.h {
                    let mut sum = _mm256_castsi256_si128(round.add);
                    for (k, tap) in taps.iter().enumerate() {
                        sum = _mm_add_epi16(sum, _mm_maddubs_epi16(_mm_loadu_si128(pairs.add(r + 2 * k)), _mm256_castsi256_si128(*tap)));
                    }
                    let mut value = _mm_sra_epi16(sum, round.count);
                    if KIND != PIXELS {
                        value = _mm_sub_epi16(value, _mm256_castsi256_si128(bias));
                    }
                    if w == 8 { put.put::<KIND, 8>(r, 0, value) } else { put_4_or_2::<P, KIND>(put, r, value) }
                }
            }
        } else {
            let taps = word_taps::<V>(filter);
            let mut c = 0;
            while c + 16 <= w {
                let line = |r: usize| _mm256_loadu_si256(from.at(r, 2 * c, 32).cast());
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(2 * r - 2), _mm256_unpacklo_epi16(prev, next));
                    _mm256_storeu_si256(pairs.add(2 * r - 1), _mm256_unpackhi_epi16(prev, next));
                    prev = next;
                }
                down16::<P, KIND, V, ORDERED>(pairs, &taps, round, put, c);
                c += 16;
            }
            if w == 8 {
                let line = |r: usize| _mm256_permute4x64_epi64::<0x10>(_mm256_castsi128_si256(_mm_loadu_si128(from.at(r, 0, 16).cast())));
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm256_storeu_si256(pairs.add(r - 1), _mm256_unpacklo_epi16(prev, next));
                    prev = next;
                }
                down8::<P, KIND, V, ORDERED>(pairs, &taps, round, put, 0);
            } else if w <= 4 {
                let pairs = pairs.cast::<__m128i>();
                let line = |r: usize| _mm_loadl_epi64(from.at(r, 0, 8).cast());
                let mut prev = line(0);
                for r in 1..rows {
                    let next = line(r);
                    _mm_storeu_si128(pairs.add(r - 1), _mm_unpacklo_epi16(prev, next));
                    prev = next;
                }
                down4_or_2::<P, KIND, V>(pairs, &taps, round, put);
            }
        }
    }
}

/// Rutan på hela punkter: punkten gånger 1 << post, minus bias.
///
/// # Safety
/// `from` ska rymma `h` rader om `reads` punkter.
#[target_feature(enable = "avx2")]
unsafe fn whole<P: Pixel, const KIND: u8>(from: From, post: u32, bias: __m256i, put: &Put<P>) {
    let count = _mm_cvtsi32_si128(post as i32);
    let half = _mm256_castsi256_si128(bias);
    let w = put.w;
    for r in 0..put.h {
        // SAFETY: läsningarna håller sig inom raden och skrivningarna inom rutan.
        unsafe {
            if w >= 16 {
                for c in (0..w).step_by(16) {
                    let value = if P::BYTES == 1 {
                        _mm256_cvtepu8_epi16(_mm_loadu_si128(from.at(r, c, 16).cast()))
                    } else {
                        _mm256_loadu_si256(from.at(r, 2 * c, 32).cast())
                    };
                    put.put16::<KIND>(r, c, _mm256_sub_epi16(_mm256_sll_epi16(value, count), bias));
                }
                continue;
            }
            let value = match (P::BYTES, w) {
                (1, 8) => _mm_cvtepu8_epi16(_mm_loadl_epi64(from.at(r, 0, 8).cast())),
                (1, _) => _mm_cvtepu8_epi16(_mm_cvtsi32_si128(from.at(r, 0, 4).cast::<i32>().read_unaligned())),
                (_, 8) => _mm_loadu_si128(from.at(r, 0, 16).cast()),
                _ => _mm_loadl_epi64(from.at(r, 0, 8).cast()),
            };
            let value = _mm_sub_epi16(_mm_sll_epi16(value, count), half);
            if w == 8 { put.put::<KIND, 8>(r, 0, value) } else { put_4_or_2::<P, KIND>(put, r, value) }
        }
    }
}

/// Mellanlagret `pairs` i tal om 16 bitar: två register för varje par av
/// rader i en remsa.
pub(super) const PAIRS: usize = 32 * (MAX_SIZE + 8);

/// Rutan med hörnet (x, y) i `src`, `out.w` gånger `out.h` punkter, där
/// måtten är jämna tvåpotenser från 2 till 128. `filters` är tapparna vågrätt
/// och lodrätt och `pairs` hur många par av dem som inte är noll på den
/// ledden: 2, 3 eller 4, eller 0 när läget är en hel punkt. En ruta som är
/// högst fyra bred har alltid 2 vågrätt.
///
/// Det som läses är rad y + 1 - pairs.1 till y + h + pairs.1 - 1 och
/// `reads` punkter från x + 1 - pairs.0; det ska ligga i planet. Punkterna
/// ska ligga inom bitdjupet.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub(super) fn block<P: Pixel, const KIND: u8>(
    src: &PlaneRef<'_, P>,
    x: usize,
    y: usize,
    filters: (&[i16; 8], &[i16; 8]),
    pairs: (usize, usize),
    rnd: Rounding,
    work: &mut [i16],
    out: Out<'_, P, KIND>,
) {
    let (w, h) = (out.w, out.h);
    let (nx, ny) = pairs;
    assert!(w.is_power_of_two() && h.is_power_of_two() && (2..=MAX_SIZE).contains(&w) && (2..=MAX_SIZE).contains(&h));
    assert!(matches!(nx, 0 | 2..=4) && matches!(ny, 0 | 2..=4) && (w > 4 || nx <= 2) && work.len() >= PAIRS);
    assert!(P::BYTES == 2 || rnd.round0 == 3);
    let before = |at: usize, n: usize| (at + usize::from(n > 0)).checked_sub(n);
    let (Some(left), Some(top)) = (before(x, nx), before(y, ny)) else { panic!("rutan börjar utanför planet") };
    let cols = reads(P::BYTES, w, nx);
    let rows = if ny == 0 { h } else { h + 2 * ny - 1 };
    assert!(left + cols <= src.width() && top + rows <= src.height());
    let from = From { at: src.ptr(left, top).cast(), stride: src.stride() * P::BYTES, row: cols * P::BYTES, rows };
    let bias = out.bias;
    let put = Put::new(&out, rnd.post);
    let pairs = work.as_mut_ptr().cast::<__m256i>();
    // Byte räknas med halva tappar, och då blir skiftet ett mindre.
    let one = |add: i32, shift: u32| {
        if P::BYTES == 1 { Round::new::<16>(add / 2, shift - 1) } else { Round::new::<32>(add - (bias << shift), shift) }
    };
    let bias16 = _mm256_set1_epi16(bias as i16);
    // Det andra steget gångrar med 128 när läget är en hel punkt på den ledden.
    let left_over = rnd.round1 - 7;
    // SAFETY (alla anrop): rutan som läses är prövad ovan, den som skrivs när
    // `out` skapades, och `pairs` rymmer två register för varje par av rader.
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
            (0, 0) => whole::<P, KIND>(from, rnd.post, bias16, &put),
            (_, 0) => {
                // Round2( Round2( s, round0 ), rest ) i ett enda skift.
                let add = ((1 << rnd.round0) >> 1) + (((1 << left_over) >> 1) << rnd.round0);
                let round = one(add, rnd.round0 + left_over);
                by_pairs!(nx, H => only_across::<P, KIND, H>(from, filters.0, round, bias16, &put))
            }
            (0, _) => {
                let shift = rnd.round0 + left_over;
                let round = one((1 << shift) >> 1, shift);
                by_pairs!(ny, V => only_down::<P, KIND, V>(from, filters.1, round, bias16, pairs, &put))
            }
            _ => {
                let half = (1 << rnd.round0) >> 1;
                let across = if P::BYTES == 1 { Round::new::<16>(half / 2, rnd.round0 - 1) } else { Round::new::<32>(half, rnd.round0) };
                let down = Round::new::<32>(((1 << rnd.round1) >> 1) - (bias << rnd.round1), rnd.round1);
                by_pairs!(nx, H => by_pairs!(ny, V => both_ways::<P, KIND, H, V>(from, filters, across, down, pairs, &put)))
            }
        }
    }
}
