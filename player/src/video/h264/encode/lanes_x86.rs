//! Det kodaren räknar med utöver det i avkodarens sse2.rs. SSE2 hör till
//! x86_64, se SAFETY där.
pub use crate::video::h264::decode::sse2::{Bytes, Wide, centre};
use std::arch::x86_64::*;

/// Två summor av skillnader.
#[derive(Clone, Copy)]
pub struct Sum(__m128i);

impl Sum {
    #[inline(always)]
    pub fn zero() -> Sum {
        Sum(unsafe { _mm_setzero_si128() })
    }

    #[inline(always)]
    pub fn sad(self, a: Row, b: Row) -> Sum {
        Sum(unsafe { _mm_add_epi32(self.0, _mm_sad_epu8(a.0, b.0)) })
    }

    #[inline(always)]
    pub fn all(self) -> u32 {
        unsafe { _mm_cvtsi128_si32(_mm_add_epi32(self.0, _mm_srli_si128::<8>(self.0))) as u32 }
    }
}

/// Sexton byte.
#[derive(Clone, Copy)]
pub struct Row(__m128i);

impl Row {
    #[inline(always)]
    pub fn load(s: &[u8]) -> Row {
        let s: &[u8; 16] = s[..16].try_into().unwrap();
        // SAFETY: sexton byte går att läsa.
        Row(unsafe { _mm_loadu_si128(s.as_ptr().cast()) })
    }

    #[inline(always)]
    pub fn store(self, d: &mut [u8]) {
        let d: &mut [u8; 16] = (&mut d[..16]).try_into().unwrap();
        // SAFETY: sexton byte går att skriva.
        unsafe { _mm_storeu_si128(d.as_mut_ptr().cast(), self.0) }
    }

    #[inline(always)]
    pub fn join(low: Bytes, high: Bytes) -> Row {
        Row(unsafe { _mm_unpacklo_epi64(low.0, high.0) })
    }

    #[inline(always)]
    pub fn halves(self) -> [Wide; 2] {
        unsafe { [Wide(_mm_unpacklo_epi8(self.0, _mm_setzero_si128())), Wide(_mm_unpackhi_epi8(self.0, _mm_setzero_si128()))] }
    }

    #[inline(always)]
    pub fn avg(self, other: Row) -> Row {
        Row(unsafe { _mm_avg_epu8(self.0, other.0) })
    }
}

impl Wide {
    #[inline(always)]
    pub fn load(s: &[i16]) -> Wide {
        let s: &[i16; 8] = s[..8].try_into().unwrap();
        // SAFETY: åtta tal går att läsa.
        Wide(unsafe { _mm_loadu_si128(s.as_ptr().cast()) })
    }

    #[inline(always)]
    pub fn store(self, d: &mut [i16]) {
        let d: &mut [i16; 8] = (&mut d[..8]).try_into().unwrap();
        // SAFETY: åtta tal går att skriva.
        unsafe { _mm_storeu_si128(d.as_mut_ptr().cast(), self.0) }
    }

    #[inline(always)]
    pub fn abs(self) -> Wide {
        self.max(Wide::zero() - self)
    }

    /// De höga sexton bitarna av produkten, utan tecken.
    #[inline(always)]
    pub fn high(self, other: Wide) -> Wide {
        Wide(unsafe { _mm_mulhi_epu16(self.0, other.0) })
    }

    /// Skift neråt utan tecken, med ett antal som inte är känt i förväg.
    #[inline(always)]
    pub fn down(self, count: u32) -> Wide {
        Wide(unsafe { _mm_srl_epi16(self.0, _mm_cvtsi32_si128(count as i32)) })
    }

    /// Med tecknet från `of`.
    #[inline(always)]
    pub fn signed(self, of: Wide) -> Wide {
        unsafe {
            let s = _mm_srai_epi16::<15>(of.0);
            Wide(_mm_sub_epi16(_mm_xor_si128(self.0, s), s))
        }
    }

    #[inline(always)]
    pub fn or(self, other: Wide) -> Wide {
        Wide(unsafe { _mm_or_si128(self.0, other.0) })
    }

    /// Finns något annat än noll i de fyra första talen, och i de fyra sista?
    #[inline(always)]
    pub fn filled(self) -> [bool; 2] {
        let zeros = unsafe { _mm_movemask_epi8(_mm_cmpeq_epi16(self.0, _mm_setzero_si128())) };
        [zeros & 0xff != 0xff, zeros & 0xff00 != 0xff00]
    }

    /// Produkterna, summerade.
    #[inline(always)]
    pub fn dot(self, other: Wide) -> i32 {
        unsafe {
            let s = _mm_madd_epi16(self.0, other.0);
            let s = _mm_add_epi32(s, _mm_shuffle_epi32::<0b01_00_11_10>(s));
            _mm_cvtsi128_si32(_mm_add_epi32(s, _mm_shuffle_epi32::<0b10_11_00_01>(s)))
        }
    }
}

/// Två block om 4x4 bredvid varandra: raderna i vart och ett blir kolumner.
#[inline(always)]
pub fn turn4(r: [Wide; 4]) -> [Wide; 4] {
    unsafe {
        let (a, b) = (_mm_unpacklo_epi16(r[0].0, r[1].0), _mm_unpackhi_epi16(r[0].0, r[1].0));
        let (c, d) = (_mm_unpacklo_epi16(r[2].0, r[3].0), _mm_unpackhi_epi16(r[2].0, r[3].0));
        let (l01, l23) = (_mm_unpacklo_epi32(a, c), _mm_unpackhi_epi32(a, c));
        let (r01, r23) = (_mm_unpacklo_epi32(b, d), _mm_unpackhi_epi32(b, d));
        [Wide(_mm_unpacklo_epi64(l01, r01)), Wide(_mm_unpackhi_epi64(l01, r01)), Wide(_mm_unpacklo_epi64(l23, r23)), Wide(_mm_unpackhi_epi64(l23, r23))]
    }
}

/// Åtta rader blir åtta kolumner.
#[inline(always)]
pub fn turn8(r: [Wide; 8]) -> [Wide; 8] {
    let ([a0, a1, a2, a3], [b0, b1, b2, b3]) = (turn4([r[0], r[1], r[2], r[3]]), turn4([r[4], r[5], r[6], r[7]]));
    let low = |a: Wide, b: Wide| Wide(unsafe { _mm_unpacklo_epi64(a.0, b.0) });
    let high = |a: Wide, b: Wide| Wide(unsafe { _mm_unpackhi_epi64(a.0, b.0) });
    [low(a0, b0), low(a1, b1), low(a2, b2), low(a3, b3), high(a0, b0), high(a1, b1), high(a2, b2), high(a3, b3)]
}
