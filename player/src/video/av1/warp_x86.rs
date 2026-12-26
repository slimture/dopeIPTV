//! Förvrängningen (7.11.3.5) för x86-64 med AVX2, en bit om 8x8 i taget. Den
//! ger samma tal som `block_warp` i `warp`, som är förlagan. Varje läsning
//! och skrivning går genom en skiva av rätt längd.
//!
//! Varje utdata har sitt eget filter. De åtta filtren för en rad hämtas ur
//! tabellen och flyttas om, så att tapparna två och två för alla åtta utdata
//! ligger i samma register och kan gångras med pmaddwd. Jämna kolumner
//! ligger i registrets undre halva och udda i den övre: då är det som
//! gångras med dem vågrätt två vanliga läsningar ur raden. Vågrätt ligger
//! tapparna redan intill varandra, och då räcker det att lägga ihop längs
//! raden (`row_of_words`, och `rows_of_bytes` för byte).
use super::super::plane::{Pixel, PlaneRef, same};
use super::{Shear, WARP_WORDS, WarpTarget, edge_row};
use std::arch::x86_64::*;

#[target_feature(enable = "avx2")]
#[inline]
fn load_b16(from: &[u8; 16]) -> __m128i {
    // SAFETY: fältet är 16 byte.
    unsafe { _mm_loadu_si128(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn load_b32(from: &[u8; 32]) -> __m256i {
    // SAFETY: fältet är 32 byte.
    unsafe { _mm256_loadu_si256(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn load_w8<T: Word>(from: &[T]) -> __m128i {
    let from = &from[..8];
    // SAFETY: skivan är 16 byte.
    unsafe { _mm_loadu_si128(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn store_w8(to: &mut [i16], value: __m128i) {
    let to = &mut to[..8];
    // SAFETY: skivan är 16 byte.
    unsafe { _mm_storeu_si128(to.as_mut_ptr().cast(), value) }
}

/// Tal om 16 bitar som får läsas rakt av.
trait Word: Copy {}
impl Word for u16 {}
impl Word for i16 {}

/// Två register om 128 bitar som ett om 256, det första underst.
#[target_feature(enable = "avx2")]
#[inline]
fn join(low: __m128i, high: __m128i) -> __m256i {
    _mm256_inserti128_si256::<1>(_mm256_castsi128_si256(low), high)
}

/// Filtrets nummer i tabellen för läget `sx`. Vad som än står i `sx` ryms
/// numret i en byte, och tabellerna har 256 platser.
fn filter_number(sx: i32) -> u8 {
    ((sx >> super::WARPEDDIFF_PREC_BITS) + super::WARPEDPIXEL_PREC_SHIFTS) as u8
}

/// `filter_number` för åtta lägen, i samma ordning.
#[target_feature(enable = "avx2")]
#[inline]
fn filter_numbers(sx: __m256i) -> [u8; 8] {
    let offs = _mm256_add_epi32(_mm256_srai_epi32::<{ super::WARPEDDIFF_PREC_BITS }>(sx), _mm256_set1_epi32(super::WARPEDPIXEL_PREC_SHIFTS));
    let bytes = _mm256_packus_epi16(_mm256_packs_epi32(offs, offs), offs);
    let both = _mm_unpacklo_epi32(_mm256_castsi256_si128(bytes), _mm256_extracti128_si256::<1>(bytes));
    _mm_cvtsi128_si64(both).to_le_bytes()
}

/// Filtren för åtta utdata, där `sx` är lägena (sx eller sy i 7.11.3.5, med
/// avrundningen redan lagd till) för kolumnerna i registrets ordning.
/// Ger tapparna två och två: par `k` för alla åtta i register `k`.
#[target_feature(enable = "avx2")]
#[inline]
fn coefficients(sx: __m256i) -> [__m256i; 4] {
    let at = filter_numbers(sx);
    let filter = |i: usize| load_w8(&WARP_WORDS[usize::from(at[i])]);
    let rows = [join(filter(0), filter(4)), join(filter(1), filter(5)), join(filter(2), filter(6)), join(filter(3), filter(7))];
    let (a, b) = (_mm256_unpacklo_epi32(rows[0], rows[1]), _mm256_unpackhi_epi32(rows[0], rows[1]));
    let (c, d) = (_mm256_unpacklo_epi32(rows[2], rows[3]), _mm256_unpackhi_epi32(rows[2], rows[3]));
    [_mm256_unpacklo_epi64(a, c), _mm256_unpackhi_epi64(a, c), _mm256_unpacklo_epi64(b, d), _mm256_unpackhi_epi64(b, d)]
}

/// Som `coefficients` när alla åtta utdata har samma läge `sx`, och därmed
/// samma filter.
#[target_feature(enable = "avx2")]
#[inline]
fn same_coefficients(sx: i32) -> [__m256i; 4] {
    let filter = load_w8(&WARP_WORDS[usize::from(filter_number(sx))]);
    let filter = join(filter, filter);
    [
        _mm256_shuffle_epi32::<0x00>(filter),
        _mm256_shuffle_epi32::<0x55>(filter),
        _mm256_shuffle_epi32::<0xAA>(filter),
        _mm256_shuffle_epi32::<0xFF>(filter),
    ]
}

/// De två första utdata i var halva av registret, och de två sista: byten
/// `j` till `j + 7` för utdata `j`, i samma ordning som `WARP_BYTES`.
const fn byte_masks() -> [[u8; 32]; 2] {
    let mut masks = [[0u8; 32]; 2];
    let mut out = 0;
    while out < 8 {
        let mut t = 0;
        while t < 8 {
            // Utdata 0, 1 | 4, 5 i den första masken och 2, 3 | 6, 7 i den andra.
            masks[out / 2 % 2][16 * (out / 4) + 8 * (out % 2) + t] = (out + super::BYTE_ORDER[t]) as u8;
            t += 1;
        }
        out += 1;
    }
    masks
}

static BYTE_MASKS: [[u8; 32]; 2] = byte_masks();

/// Så mycket lägre än i standarden är mellanresultatet i `rows_of_bytes`.
const LOWER: i32 = super::BYTE_SUM_MID >> 3;

/// Det vågräta steget för byte, med round0 = 3: `pairs[ i ]` blir raderna i
/// och i + 1 flätade, kolumnerna 0 till 3 i den undre halvan och 4 till 7 i
/// den övre, allt `LOWER` för lågt så att det ryms i 16 bitar.
///
/// Varje utdata är åtta byte gånger åtta tappar, två utdata i var halva av
/// ett register. pmaddubsw och två vågräta additioner ger då summan utan
/// att filtren behöver flyttas om.
#[target_feature(enable = "avx2")]
#[inline]
fn rows_of_bytes(line: impl Fn(i32) -> __m128i, base: i32, shear: &Shear) -> [__m256i; 14] {
    let masks = [load_b32(&BYTE_MASKS[0]), load_b32(&BYTE_MASKS[1])];
    let steps = _mm256_mullo_epi32(_mm256_setr_epi32(-4, -3, -2, -1, 0, 1, 2, 3), _mm256_set1_epi32(shear.alpha));
    let filters = |i1: i32| {
        let base = base + shear.beta * i1;
        if shear.alpha == 0 {
            return [_mm256_set1_epi64x(super::WARP_BYTES[usize::from(filter_number(base))]); 2];
        }
        let f = filter_numbers(_mm256_add_epi32(_mm256_set1_epi32(base), steps)).map(|n| super::WARP_BYTES[usize::from(n)]);
        [_mm256_setr_epi64x(f[0], f[1], f[4], f[5]), _mm256_setr_epi64x(f[2], f[3], f[6], f[7])]
    };
    let mut coef = [_mm256_setzero_si256(); 2];
    // Varje rad för sig: de två halva summorna för varje utdata.
    let mut rows = [_mm256_setzero_si256(); 16];
    for (row, i1) in rows[..15].iter_mut().zip(-7..) {
        if i1 == -7 || shear.beta != 0 {
            coef = filters(i1);
        }
        let taps = _mm256_broadcastsi128_si256(line(i1));
        *row = _mm256_hadd_epi16(
            _mm256_maddubs_epi16(_mm256_shuffle_epi8(taps, masks[0]), coef[0]),
            _mm256_maddubs_epi16(_mm256_shuffle_epi8(taps, masks[1]), coef[1]),
        );
    }
    let round = _mm256_set1_epi16((4 - super::BYTE_SUM_MID) as i16);
    let weave = _mm256_broadcastsi128_si256(_mm_setr_epi8(0, 1, 8, 9, 2, 3, 10, 11, 4, 5, 12, 13, 6, 7, 14, 15));
    let mut pairs = [_mm256_setzero_si256(); 14];
    let mut prev = _mm256_setzero_si256();
    for k in 0..8 {
        // Rad 2 * k i de undre åtta byten av var halva och nästa i de övre.
        let two = _mm256_srai_epi16::<3>(_mm256_add_epi16(_mm256_hadd_epi16(rows[2 * k], rows[2 * k + 1]), round));
        if k > 0 {
            pairs[2 * k - 1] = _mm256_shuffle_epi8(_mm256_alignr_epi8::<8>(two, prev), weave);
        }
        if k < 7 {
            pairs[2 * k] = _mm256_shuffle_epi8(two, weave);
        }
        prev = two;
    }
    pairs
}

/// Filtren för en rad i det vågräta steget: register `k` har dem för utdata
/// `2 * k` och `2 * k + 1`. `base` är läget mitt i raden och `steps`
/// skjuvningen gånger kolumnernas avstånd dit, de jämna kolumnerna först.
#[target_feature(enable = "avx2")]
#[inline]
fn whole_filters(base: i32, step: i32, steps: __m256i) -> [__m256i; 4] {
    if step == 0 {
        return [_mm256_broadcastsi128_si256(load_w8(&WARP_WORDS[usize::from(filter_number(base))])); 4];
    }
    let at = filter_numbers(_mm256_add_epi32(_mm256_set1_epi32(base), steps));
    let mut out = [_mm256_setzero_si256(); 4];
    for (k, out) in out.iter_mut().enumerate() {
        *out = join(load_w8(&WARP_WORDS[usize::from(at[k])]), load_w8(&WARP_WORDS[usize::from(at[k + 4])]));
    }
    out
}

/// Summorna för en rad om åtta utdata, de jämna underst: utdata `j` är
/// punkterna `j` till `j + 7` gånger sitt filter. Två vågräta additioner
/// lägger ihop dem, så filtren behöver inte flyttas om.
#[target_feature(enable = "avx2")]
#[inline]
fn row_of_words(taps: &[u16; 15], coef: &[__m256i; 4]) -> __m256i {
    let mut sums = [_mm256_setzero_si256(); 4];
    for (k, sum) in sums.iter_mut().enumerate() {
        *sum = _mm256_madd_epi16(join(load_w8(&taps[2 * k..2 * k + 8]), load_w8(&taps[2 * k + 1..2 * k + 9])), coef[k]);
    }
    _mm256_hadd_epi32(_mm256_hadd_epi32(sums[0], sums[1]), _mm256_hadd_epi32(sums[2], sums[3]))
}

/// En bit om 8x8 till `pred`, som är `w` bred, med bitens övre vänstra hörn
/// på plats `at`: Round2( summa, round1 ) - bias. För byte ska `round0` vara
/// 3, som standarden har för åtta bitar. `shear` ska vara så liten
/// att filtrens index ryms i tabellen (se `warp_block`), och `last_x` och
/// `last_y` ska ligga i planet.
///
/// När beta eller delta är noll har alla rader samma filter, och när alpha
/// eller gamma är noll har alla kolumner i en rad samma: då hämtas de en
/// gång. Så är det för en avbildning som bara förstorar.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub(super) fn warp_piece<P: Pixel>(
    src: &PlaneRef<'_, P>,
    last_x: i32,
    last_y: i32,
    target: &WarpTarget,
    shear: &Shear,
    round0: u32,
    round1: u32,
    bias: i32,
    pred: &mut [i16],
    w: usize,
    at: usize,
) {
    let ix4 = target.ix4.clamp(-8, i64::from(last_x) + 8) as i32;
    let iy4 = target.iy4.clamp(-8, i64::from(last_y) + 8) as i32;
    let round = 1 << (super::WARPEDDIFF_PREC_BITS - 1);
    let bytes = P::BYTES == 1;
    let ramp = if bytes { _mm256_setr_epi32(-4, -3, -2, -1, 0, 1, 2, 3) } else { _mm256_setr_epi32(-4, -2, 0, 2, -3, -1, 1, 3) };
    // Filtren för en rad: `base` är läget mitt i raden, `step` skjuvningen
    // mellan kolumnerna och `steps` den gånger kolumnernas avstånd från mitten.
    let filters = |base: i32, step: i32, steps: __m256i| {
        if step == 0 { same_coefficients(base) } else { coefficients(_mm256_add_epi32(_mm256_set1_epi32(base), steps)) }
    };

    let inside = ix4 - 7 >= 0 && ix4 + 7 <= last_x;
    let row = |i1: i32| src.row((iy4 + i1).clamp(0, last_y) as usize);
    let mut coef = [_mm256_setzero_si256(); 4];
    let pairs = if bytes {
        debug_assert_eq!(round0, 3);
        let line = |i1: i32| {
            let line = same::<P, u8>(row(i1)).unwrap_or_default();
            // Sexton byte om de finns, annars de femton som behövs.
            if inside && let Some(sixteen) = line[(ix4 - 7) as usize..].first_chunk::<16>() {
                return load_b16(sixteen);
            }
            let mut sixteen = [0; 16];
            sixteen[..15].copy_from_slice(&edge_row(line, ix4, last_x));
            load_b16(&sixteen)
        };
        rows_of_bytes(line, target.sx4 + round, shear)
    } else {
        // Femton rader om åtta tal, som ryms i 16 bitar. Två rader i följd
        // läggs i varje fält om 32 bitar, så som det lodräta steget vill ha
        // dem.
        let steps = _mm256_mullo_epi32(ramp, _mm256_set1_epi32(shear.alpha));
        let half = _mm256_set1_epi32((1 << round0) >> 1);
        let count = _mm_cvtsi32_si128(round0 as i32);
        let mut pairs = [_mm256_setzero_si256(); 14];
        let mut prev = _mm256_setzero_si256();
        for (i, i1) in (-7i32..8).enumerate() {
            let line = same::<P, u16>(row(i1)).unwrap_or_default();
            let edge;
            let taps = if inside {
                line[(ix4 - 7) as usize..].first_chunk::<15>().unwrap()
            } else {
                edge = edge_row(line, ix4, last_x);
                &edge
            };
            if i == 0 || shear.beta != 0 {
                coef = whole_filters(target.sx4 + round + shear.beta * i1, shear.alpha, steps);
            }
            let row = _mm256_sra_epi32(_mm256_add_epi32(row_of_words(taps, &coef), half), count);
            if i > 0 {
                pairs[i - 1] = _mm256_blend_epi16::<0xAA>(prev, _mm256_slli_epi32::<16>(row));
            }
            prev = row;
        }
        pairs
    };

    // Lodrätt.
    let steps = _mm256_mullo_epi32(ramp, _mm256_set1_epi32(shear.gamma));
    // Tapparna har summan 128, så det som fattas vågrätt läggs till här.
    let lower = if bytes { LOWER * 128 } else { 0 };
    let add = _mm256_set1_epi32(((1 << round1) >> 1) - (bias << round1) + lower);
    let count = _mm_cvtsi32_si128(round1 as i32);
    for (r, i1) in (-4i32..4).enumerate() {
        if r == 0 || shear.delta != 0 {
            coef = filters(target.sy4 + round + shear.delta * i1, shear.gamma, steps);
        }
        let mut sum = add;
        for k in 0..4 {
            sum = _mm256_add_epi32(sum, _mm256_madd_epi16(pairs[r + 2 * k], coef[k]));
        }
        let sum = _mm256_sra_epi32(sum, count);
        let (low, high) = (_mm256_castsi256_si128(sum), _mm256_extracti128_si256::<1>(sum));
        let value = if bytes {
            _mm_packs_epi32(low, high)
        } else {
            // Jämna kolumner underst och udda överst: fläta ihop dem.
            _mm_blend_epi16::<0xAA>(low, _mm_slli_epi32::<16>(high))
        };
        store_w8(&mut pred[at + r * w..at + r * w + 8], value);
    }
}
