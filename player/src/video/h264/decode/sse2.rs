//! Det kodarens lanes.rs räknar med, för x86_64: åtta tal åt gången med SSE2.
use std::arch::x86_64::*;
use std::ops::{Add, BitAnd, Sub};

// SAFETY, för hela filen: SSE2 hör till x86_64, och det kontrolleras
// här. Därför får instruktionerna användas utan att fråga processorn.
// Där något mer krävs står det vid stället.
const _: () = assert!(cfg!(target_feature = "sse2"));

/// Åtta byte, i den låga halvan.
#[derive(Clone, Copy)]
pub struct Bytes(pub __m128i);

/// Åtta tal om sexton bitar.
#[derive(Clone, Copy)]
pub struct Wide(pub __m128i);

impl Bytes {
    #[inline(always)]
    pub fn load(s: &[u8]) -> Bytes {
        let s: &[u8; 8] = s[..8].try_into().unwrap();
        // SAFETY: åtta byte går att läsa.
        Bytes(unsafe { _mm_loadl_epi64(s.as_ptr().cast()) })
    }

    /// Fyra byte, och nollor efter dem.
    #[inline(always)]
    pub fn load4(s: &[u8]) -> Bytes {
        let v = i32::from_le_bytes(s[..4].try_into().unwrap());
        Bytes(unsafe { _mm_cvtsi32_si128(v) })
    }

    #[inline(always)]
    pub fn store(self, d: &mut [u8]) {
        let d: &mut [u8; 8] = (&mut d[..8]).try_into().unwrap();
        // SAFETY: åtta byte går att skriva.
        unsafe { _mm_storel_epi64(d.as_mut_ptr().cast(), self.0) }
    }

    #[inline(always)]
    pub fn store4(self, d: &mut [u8]) {
        let v = unsafe { _mm_cvtsi128_si32(self.0) };
        d[..4].copy_from_slice(&v.to_le_bytes());
    }

    /// (a + b + 1) >> 1.
    #[inline(always)]
    pub fn avg(self, other: Bytes) -> Bytes {
        Bytes(unsafe { _mm_avg_epu8(self.0, other.0) })
    }

    #[inline(always)]
    pub fn wide(self) -> Wide {
        Wide(unsafe { _mm_unpacklo_epi8(self.0, _mm_setzero_si128()) })
    }
}

impl Wide {
    #[inline(always)]
    pub fn zero() -> Wide {
        Wide(unsafe { _mm_setzero_si128() })
    }

    #[inline(always)]
    pub fn splat(v: i16) -> Wide {
        Wide(unsafe { _mm_set1_epi16(v) })
    }

    #[inline(always)]
    pub fn shl<const N: i32>(self) -> Wide {
        Wide(unsafe { _mm_slli_epi16::<N>(self.0) })
    }

    /// Med tecken.
    #[inline(always)]
    pub fn shr<const N: i32>(self) -> Wide {
        Wide(unsafe { _mm_srai_epi16::<N>(self.0) })
    }

    /// De låga sexton bitarna av produkten.
    #[inline(always)]
    pub fn mul(self, other: Wide) -> Wide {
        Wide(unsafe { _mm_mullo_epi16(self.0, other.0) })
    }

    #[inline(always)]
    pub fn max(self, other: Wide) -> Wide {
        Wide(unsafe { _mm_max_epi16(self.0, other.0) })
    }

    /// Clip1 för åtta bitar.
    #[inline(always)]
    pub fn bytes(self) -> Bytes {
        Bytes(unsafe { _mm_packus_epi16(self.0, self.0) })
    }
}

impl Add for Wide {
    type Output = Wide;

    #[inline(always)]
    fn add(self, other: Wide) -> Wide {
        Wide(unsafe { _mm_add_epi16(self.0, other.0) })
    }
}

impl Sub for Wide {
    type Output = Wide;

    #[inline(always)]
    fn sub(self, other: Wide) -> Wide {
        Wide(unsafe { _mm_sub_epi16(self.0, other.0) })
    }
}

impl BitAnd for Wide {
    type Output = Wide;

    #[inline(always)]
    fn bitand(self, other: Wide) -> Wide {
        Wide(unsafe { _mm_and_si128(self.0, other.0) })
    }
}

/// j ur sex rader b1 (8-245 och 8-247): 1, -5, 20, 20, -5, 1 i 32
/// bitar, och sedan Clip1((v + 512) >> 10).
#[inline(always)]
pub fn centre(rows: [Wide; 6]) -> Bytes {
    let (outer, near, mid) = ((rows[0] + rows[5]).0, (rows[1] + rows[4]).0, (rows[2] + rows[3]).0);
    unsafe {
        // Par av sexton bitar gånger (1, -5) och (20, 0), lagda ihop.
        let pair = _mm_set1_epi32(0xfffb_0001u32 as i32);
        let twenty = _mm_set1_epi32(20);
        let zero = _mm_setzero_si128();
        let round = |sum: __m128i| _mm_srai_epi32::<10>(_mm_add_epi32(sum, _mm_set1_epi32(512)));
        let low = _mm_add_epi32(_mm_madd_epi16(_mm_unpacklo_epi16(outer, near), pair), _mm_madd_epi16(_mm_unpacklo_epi16(mid, zero), twenty));
        let high = _mm_add_epi32(_mm_madd_epi16(_mm_unpackhi_epi16(outer, near), pair), _mm_madd_epi16(_mm_unpackhi_epi16(mid, zero), twenty));
        Wide(_mm_packs_epi32(round(low), round(high))).bytes()
    }
}
