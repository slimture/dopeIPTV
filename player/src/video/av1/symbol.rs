//! Symbolavkodaren ur standardens avsnitt 8.2. Standarden beskriver den bit
//! för bit; här ligger SymbolValue överst i ett fönster om 64 bitar med
//! kommande bitar under, så att det räcker att fylla på då och då. Bitarna
//! ligger inverterade i fönstret, precis som i standarden, och efter rutans
//! slut läses nollor.

/// Väljer utan gren: vilken symbol det blir går inte att gissa, och en
/// felgissad gren kostar mer än att räkna båda.
#[inline(always)]
fn select<T: Copy>(condition: bool, yes: T, no: T) -> T {
    std::hint::select_unpredictable(condition, yes, no)
}

/// Fyller på fönstret. Tar och ger värden i stället för att ändra i
/// avkodaren, så att den som har avkodaren i register under en slinga inte
/// behöver lägga den i minnet för anropets skull.
#[cold]
#[inline(never)]
fn refill(data: &[u8], mut pos: usize, mut window: u64, ahead: i32) -> (usize, u64, i32) {
    // Nästa oinlästa bit hör hemma på plats 47 - ahead.
    if let Some(bytes) = data.get(pos..).and_then(|rest| rest.first_chunk::<8>()) {
        // Hela byte räknas som inlästa. Bitarna ur nästa byte som också får plats
        // hamnar rätt redan nu, och att lägga dit dem igen ändrar inget.
        let window = window | !u64::from_be_bytes(*bytes) >> (16 + ahead);
        let more = (48 - ahead) >> 3;
        return (pos + more as usize, window, ahead + 8 * more);
    }
    let mut shift = 40 - ahead;
    while shift >= 0 {
        let byte = data.get(pos).copied().unwrap_or(0);
        window |= u64::from(byte ^ 0xff) << shift;
        pos += 1;
        shift -= 8;
    }
    (pos, window, 40 - shift)
}

/// En anpassad tabell för `N` symboler på `L` platser: två, fyra, åtta eller
/// sexton, så att den ryms i ett eller två register.
///
/// Standarden sparar 32768 gånger sannolikheten för symbolen eller en tidigare,
/// sist 32768 och en räknare. Avkodningen räknar bara med det som är kvar
/// ovanför, så här ligger 32768 minus talet. Den sista symbolens tal vore
/// alltid noll och behövs inte. Räknaren ligger på den sista platsen, och
/// mellan dem är det noll. Talen går bara att ändra genom att läsa symboler,
/// så de är alltid under 32768, och räknaren är aldrig över 32.
#[repr(transparent)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Cdf<const N: usize, const L: usize>([u16; L]);

impl<const N: usize, const L: usize> Cdf<N, L> {
    /// Ur standardens form: ett tal per symbol och sist räknaren. Talen ska
    /// ligga mellan 1 och 32768.
    pub const fn new(table: &[u16]) -> Self {
        const { assert!(N >= 2 && L.is_power_of_two() && N <= L && (N > L / 2 || L == 2)) };
        assert!(table.len() == N + 1 && table[N - 1] == 32768 && table[N] <= 32);
        let mut places = [0; L];
        let mut i = 0;
        while i + 1 < N {
            assert!(table[i] >= 1 && table[i] <= 32768);
            places[i] = 32768 - table[i];
            i += 1;
        }
        places[L - 1] = table[N];
        Self(places)
    }

    /// Standardens tal för symbol `i`, utan räknaren.
    #[inline(always)]
    pub fn at(&self, i: usize) -> u16 {
        if i + 1 < N { 32768 - self.0[i] } else { 32768 }
    }

    /// I standardens form, för proven.
    pub fn table(&self) -> Vec<u16> {
        (0..N).map(|i| self.at(i)).chain([self.0[L - 1]]).collect()
    }

    /// Nollar räknaren.
    #[inline(always)]
    pub fn clear_counter(&mut self) {
        self.0[L - 1] = 0;
    }
}

/// Avkodare för en ruta (tile). Går att ta en kopia av: slingorna som läser
/// mest arbetar i en egen och lämnar tillbaka den när de är klara.
#[derive(Clone)]
pub struct SymbolDecoder<'a> {
    pub(super) data: &'a [u8],
    /// Nästa byte att läsa in. Räknar också de nollor som läses efter slutet.
    pub(super) pos: usize,
    /// SymbolValue i bitarna 48 till 63, kommande bitar under.
    pub(super) window: u64,
    /// SymbolRange.
    pub(super) span: u32,
    /// Antal inlästa bitar under SymbolValue.
    pub(super) ahead: i32,
    update: bool,
}

impl<'a> SymbolDecoder<'a> {
    /// init_symbol. `data` är hela rutan.
    pub fn new(data: &'a [u8], disable_cdf_update: bool) -> Self {
        let (pos, window, ahead) = refill(data, 0, 0, -15);
        Self { data, pos, window, span: 0x8000, ahead, update: !disable_cdf_update }
    }

    #[inline(always)]
    fn renorm(&mut self, span: u32, window: u64) {
        // span är minst 1 och ryms i 16 bitar.
        let bits = (span as u16).leading_zeros();
        self.span = span << bits;
        self.window = window << bits;
        self.ahead -= bits as i32;
        if self.ahead < 0 {
            (self.pos, self.window, self.ahead) = refill(self.data, self.pos, self.window, self.ahead);
        }
    }

    /// read_symbol. Tabellens form är känd när programmet byggs, så varje
    /// längd får sin egen väg.
    #[inline(always)]
    pub fn symbol<const N: usize, const L: usize>(&mut self, cdf: &mut Cdf<N, L>) -> usize {
        if self.update { self.read::<N, L, true>(cdf) } else { self.read::<N, L, false>(cdf) }
    }

    /// `symbol` för slingor som redan vet om tabellerna anpassas. `UPDATE` ska
    /// vara det som avkodaren skapades med (`updates`).
    #[inline(always)]
    pub fn read<const N: usize, const L: usize, const UPDATE: bool>(&mut self, cdf: &mut Cdf<N, L>) -> usize {
        if L == 2 {
            return self.two::<UPDATE>(&mut cdf.0[..]);
        }
        #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
        if L == 4 {
            return self.four::<N, UPDATE>(cdf.0.first_chunk_mut().unwrap());
        }
        #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
        return self.lanes::<N, L, UPDATE>(cdf);
        #[cfg(not(any(target_arch = "x86_64", target_arch = "aarch64")))]
        self.plain::<N, L, UPDATE>(cdf)
    }

    /// Symbolen är vald: `prev` är gränsen ovanför den och `cur` dess egen.
    #[inline(always)]
    fn take(&mut self, prev: u32, cur: u32) {
        self.renorm(prev - cur, self.window - (u64::from(cur) << 48));
    }

    /// Två symboler: ett tal och räknaren.
    #[inline(always)]
    fn two<const UPDATE: bool>(&mut self, cdf: &mut [u16]) -> usize {
        let [f, count]: &mut [u16; 2] = cdf.try_into().unwrap();
        let (old, times) = (u32::from(*f), u32::from(*count));
        let limit = (((self.span >> 8) * (old >> 6)) >> 1) + 4;
        // SymbolValue är under gränsen när hela fönstret är det.
        let (rest, one) = self.window.overflowing_sub(u64::from(limit) << 48);
        self.renorm(select(one, limit, self.span - limit), select(one, self.window, rest));
        if UPDATE {
            let rate = 4 + (times >> 4);
            *f = select(one, old + ((32768 - old) >> rate), old - (old >> rate)) as u16;
            *count = (times + 1 - (times >> 5)) as u16;
        }
        usize::from(one)
    }

    /// Hur fort en tabell anpassas: långsammare ju fler gånger den använts.
    /// Räknaren stannar på 32, så (count > 15) + (count > 31) är count >> 4.
    #[inline(always)]
    fn rate<const N: usize>(count: u16) -> u32 {
        u32::from(count >> 4) + if N > 3 { 5 } else { 4 }
    }

    /// Fler än två symboler, ett tal i taget: förlagan till `lanes`.
    #[cfg(any(test, not(any(target_arch = "x86_64", target_arch = "aarch64"))))]
    fn plain<const N: usize, const L: usize, const UPDATE: bool>(&mut self, cdf: &mut Cdf<N, L>) -> usize {
        let value = (self.window >> 48) as u32;
        let (mut prev, mut cur) = (self.span, 0);
        let mut symbol = 0;
        // Den sista symbolen har gränsen noll och behöver inte räknas.
        while symbol + 1 < N {
            let limit = (((self.span >> 8) * (u32::from(cdf.0[symbol]) >> 6)) >> 1) + 4 * (N - 1 - symbol) as u32;
            if value >= limit {
                cur = limit;
                break;
            }
            prev = limit;
            symbol += 1;
        }
        self.take(prev, cur);
        if UPDATE {
            let rate = Self::rate::<N>(cdf.0[L - 1]);
            for (i, f) in cdf.0[..N - 1].iter_mut().enumerate() {
                *f = if i < symbol { *f + ((32768 - *f) >> rate) } else { *f - (*f >> rate) };
            }
            cdf.0[L - 1] += u16::from(cdf.0[L - 1] < 32);
        }
        symbol
    }

    /// Tre eller fyra symboler. Nästa symbol väntar på bredden och fönstret
    /// efter den här, och bara det, så gränserna räknas och väljs med vanliga
    /// register: vägen genom ett brett register och minnet är nästan dubbelt
    /// så lång. Tabellen anpassas brett, för den väntar ingen på.
    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    #[inline(always)]
    fn four<const N: usize, const UPDATE: bool>(&mut self, cdf: &mut [u16; 4]) -> usize {
        let value = (self.window >> 48) as u32;
        let range = self.span >> 8;
        // Efter tabellens sista tal är gränsen noll, som alltid är nådd.
        let limit = |i: usize| if i + 1 < N { ((range * (u32::from(cdf[i]) >> 6)) >> 1) + 4 * (N - 1 - i) as u32 } else { 0 };
        let limits = [limit(0), limit(1), limit(2)];
        let before = [value < limits[0], value < limits[1], value < limits[2]];
        let cur = select(before[2], 0, limits[2]);
        let cur = select(before[1], cur, limits[1]);
        let cur = select(before[0], cur, limits[0]);
        let prev = select(before[2], limits[2], limits[1]);
        let prev = select(before[1], prev, limits[0]);
        let prev = select(before[0], prev, self.span);
        let symbol = usize::from(before[0]) + usize::from(before[1]) + usize::from(before[2]);
        if UPDATE {
            Self::adapt_four::<N>(cdf, symbol);
        }
        self.take(prev, cur);
        symbol
    }

    /// Anpassar tabellen i `four` efter symbolen.
    #[cfg(target_arch = "x86_64")]
    #[inline(always)]
    fn adapt_four<const N: usize>(cdf: &mut [u16; 4], symbol: usize) {
        use std::arch::x86_64::*;
        let rate = Self::rate::<N>(cdf[3]);
        // SAFETY: SSE2 finns alltid på x86-64, och tabellen har fyra tal.
        unsafe {
            let f = _mm_loadl_epi64(cdf.as_ptr().cast());
            // Båda svaren räknas medan symbolen väljs: läser nästa symbol
            // samma tabell väntar den på det här också.
            let rate = _mm_cvtsi32_si128(rate as i32);
            let up = _mm_add_epi16(f, _mm_srl_epi16(_mm_sub_epi16(_mm_set1_epi16(i16::MIN), f), rate));
            let down = _mm_sub_epi16(f, _mm_srl_epi16(f, rate));
            // Satt från och med symbolen.
            let reached = _mm_cvtsi64_si128((u64::MAX << (16 * symbol as u32)) as i64);
            let new = _mm_or_si128(_mm_and_si128(reached, down), _mm_andnot_si128(reached, up));
            // Räknaren ett steg upp, tills den är 32. Takten är så hög att
            // den själv skiftas bort ovan.
            let one = _mm_setr_epi16(0, 0, 0, 1, 0, 0, 0, 0);
            let one = _mm_and_si128(_mm_cmpgt_epi16(_mm_set1_epi16(32), f), one);
            _mm_storel_epi64(cdf.as_mut_ptr().cast(), _mm_add_epi16(new, one));
        }
    }

    /// Som ovan med NEON.
    #[cfg(target_arch = "aarch64")]
    #[inline(always)]
    fn adapt_four<const N: usize>(cdf: &mut [u16; 4], symbol: usize) {
        use std::arch::aarch64::*;
        const ONE: [u16; 4] = [0, 0, 0, 1];
        let rate = Self::rate::<N>(cdf[3]);
        // SAFETY: NEON finns alltid på aarch64, och fälten har fyra tal.
        unsafe {
            let f = vld1_u16(cdf.as_ptr());
            let rate = vdup_n_s16(-(rate as i16));
            let up = vadd_u16(f, vshl_u16(vsub_u16(vdup_n_u16(0x8000), f), rate));
            let down = vsub_u16(f, vshl_u16(f, rate));
            // Satt från och med symbolen.
            let reached = vcreate_u16(u64::MAX << (16 * symbol as u32));
            // Räknaren ett steg upp, tills den är 32.
            let one = vand_u16(vclt_u16(f, vdup_n_u16(32)), vld1_u16(ONE.as_ptr()));
            vst1_u16(cdf.as_mut_ptr(), vadd_u16(vbsl_u16(reached, down, up), one));
        }
    }

    /// Fler än fyra symboler: alla gränser räknas på en gång, åtta tal per
    /// register (SSE2, som alla processorer med x86-64 har).
    ///
    /// Platserna efter tabellens sista tal är noll, och räknaren sist är
    /// högst 32. Båda ger gränsen noll, som alltid är nådd, och ändras inte
    /// av anpassningen: takten är då så hög att räknaren skiftas bort. Därför
    /// behövs inga undantag för dem.
    #[cfg(target_arch = "x86_64")]
    #[inline(always)]
    fn lanes<const N: usize, const L: usize, const UPDATE: bool>(&mut self, cdf: &mut Cdf<N, L>) -> usize {
        use std::arch::x86_64::*;
        assert!(L == 4 || L == 8 || L == 16);
        // Gränsen före den första symbolen är hela bredden.
        let mut limits = [0u16; 17];
        limits[0] = self.span as u16;
        let rate = Self::rate::<N>(cdf.0[L - 1]);
        // SAFETY: SSE2 finns alltid på x86-64. Läsningarna och skrivningarna
        // går mot fyra tal när L är fyra och annars åtta från en plats som är
        // noll eller åtta, och så många har tabellerna och `limits`.
        let symbol = unsafe {
            let range = _mm_shufflelo_epi16::<0>(_mm_cvtsi32_si128((self.span & 0xff00) as i32));
            let value = _mm_shufflelo_epi16::<0>(_mm_cvtsi32_si128((self.window >> 48) as i32));
            let (range, value) =
                if L == 4 { (range, value) } else { (_mm_unpacklo_epi64(range, range), _mm_unpacklo_epi64(value, value)) };
            let half = |at: usize| {
                let from = cdf.0.as_ptr().add(at);
                let f = if L == 4 { _mm_loadl_epi64(from.cast()) } else { _mm_loadu_si128(from.cast()) };
                // f är under 32768. Med de sex lägsta bitarna borta och dubblat är
                // den övre halvan av produkten med (span >> 8) << 8 just
                // ((span >> 8) * (f >> 6)) >> 1.
                let even = _mm_and_si128(f, _mm_set1_epi16(-64));
                let limit = _mm_mulhi_epu16(_mm_add_epi16(even, even), range);
                let limit = _mm_add_epi16(limit, _mm_loadu_si128(Least::<N>::TABLE.as_ptr().add(at).cast()));
                let to = limits.as_mut_ptr().add(1 + at);
                if L == 4 { _mm_storel_epi64(to.cast(), limit) } else { _mm_storeu_si128(to.cast(), limit) }
                // Satt från och med symbolen: value >= limit, utan tecken.
                (f, _mm_cmpeq_epi16(_mm_subs_epu16(limit, value), _mm_setzero_si128()))
            };
            let adapt = |last: bool, (f, reached): (__m128i, __m128i)| {
                // Före symbolen växer talet med ( 32768 - f ) >> rate, annars
                // krymper det med f >> rate.
                let left = _mm_sub_epi16(_mm_set1_epi16(i16::MIN), f);
                let from = _mm_or_si128(_mm_and_si128(reached, f), _mm_andnot_si128(reached, left));
                let step = _mm_srl_epi16(from, _mm_cvtsi32_si128(rate as i32));
                let new = _mm_add_epi16(f, _mm_sub_epi16(_mm_xor_si128(step, reached), reached));
                if last {
                    // Räknaren ett steg upp, tills den är 32.
                    let one = if L == 4 { _mm_setr_epi16(0, 0, 0, 1, 0, 0, 0, 0) } else { _mm_setr_epi16(0, 0, 0, 0, 0, 0, 0, 1) };
                    _mm_add_epi16(new, _mm_and_si128(_mm_cmpgt_epi16(_mm_set1_epi16(32), f), one))
                } else {
                    new
                }
            };
            if L == 16 {
                let mut half = half;
                let (low, high) = (half(0), half(8));
                let found = _mm_movemask_epi8(_mm_packs_epi16(low.1, high.1)) as u32;
                if UPDATE {
                    let to = cdf.0.as_mut_ptr();
                    _mm_storeu_si128(to.cast(), adapt(false, low));
                    _mm_storeu_si128(to.add(8).cast(), adapt(true, high));
                }
                found.trailing_zeros() as usize
            } else {
                let mut half = half;
                let low = half(0);
                let found = _mm_movemask_epi8(low.1) as u32;
                if UPDATE {
                    let to = cdf.0.as_mut_ptr();
                    let new = adapt(true, low);
                    if L == 4 { _mm_storel_epi64(to.cast(), new) } else { _mm_storeu_si128(to.cast(), new) }
                }
                found.trailing_zeros() as usize / 2
            }
        };
        // Räknarens plats är alltid nådd, så symbolen är redan under L.
        let symbol = symbol & (L - 1);
        self.take(limits[symbol].into(), limits[symbol + 1].into());
        symbol
    }

    /// Som ovan med NEON, som alla processorer med aarch64 har.
    #[cfg(target_arch = "aarch64")]
    #[inline(always)]
    fn lanes<const N: usize, const L: usize, const UPDATE: bool>(&mut self, cdf: &mut Cdf<N, L>) -> usize {
        use std::arch::aarch64::*;
        assert!(L == 4 || L == 8 || L == 16);
        let mut limits = [0u16; 17];
        limits[0] = self.span as u16;
        let rate = Self::rate::<N>(cdf.0[L - 1]);
        let mut symbol = 0;
        // SAFETY: NEON finns alltid på aarch64. Läsningarna och skrivningarna
        // går mot fyra tal när L är fyra och annars åtta från en plats som är
        // noll eller åtta, och så många har tabellerna och `limits`.
        unsafe {
            // span är minst 32768, så (span >> 8) << 8 är ett negativt tal med
            // tecken: 65536 för litet. Den dubblade övre halvan av produkten med
            // f blir då 2 * f för liten, och det läggs till igen.
            let range = vdupq_n_s16((self.span & 0xff00) as u16 as i16);
            let value = vdupq_n_u16((self.window >> 48) as u16);
            let mut at = 0;
            while at < L {
                let place = cdf.0.as_mut_ptr().add(at);
                let f = if L == 4 { vcombine_u16(vld1_u16(place), vdup_n_u16(0)) } else { vld1q_u16(place) };
                let even = vandq_u16(f, vdupq_n_u16(0xffc0));
                let limit = vreinterpretq_u16_s16(vqdmulhq_s16(vreinterpretq_s16_u16(even), range));
                let limit = vaddq_u16(vaddq_u16(limit, vaddq_u16(even, even)), vld1q_u16(Least::<N>::TABLE.as_ptr().add(at)));
                let to = limits.as_mut_ptr().add(1 + at);
                if L == 4 { vst1_u16(to, vget_low_u16(limit)) } else { vst1q_u16(to, limit) }
                // Satt före symbolen.
                let before = vcgtq_u16(limit, value);
                symbol += usize::from(vaddvq_u16(vshrq_n_u16::<15>(before)));
                if UPDATE {
                    let from = vbslq_u16(before, vsubq_u16(vdupq_n_u16(0x8000), f), f);
                    let step = vshlq_u16(from, vdupq_n_s16(-(rate as i16)));
                    let new = vbslq_u16(before, vaddq_u16(f, step), vsubq_u16(f, step));
                    if L == 4 { vst1_u16(place, vget_low_u16(new)) } else { vst1q_u16(place, new) }
                }
                at += 8;
            }
        }
        if UPDATE {
            cdf.0[L - 1] += u16::from(cdf.0[L - 1] < 32);
        }
        let symbol = symbol & (L - 1);
        self.take(limits[symbol].into(), limits[symbol + 1].into());
        symbol
    }

    /// Anpassas tabellerna?
    #[inline(always)]
    pub fn updates(&self) -> bool {
        self.update
    }

    /// read_bool: en bit med lika sannolikhet för noll och ett.
    #[inline(always)]
    pub fn bool(&mut self) -> bool {
        let limit = ((self.span >> 8) << 7) + 4;
        // SymbolValue är under gränsen när hela fönstret är det.
        let (rest, one) = self.window.overflowing_sub(u64::from(limit) << 48);
        self.renorm(select(one, limit, self.span - limit), select(one, self.window, rest));
        one
    }

    /// read_literal, L(n) i standarden: `n` bitar med den högsta först.
    #[inline]
    pub fn literal(&mut self, n: u32) -> u32 {
        let mut x = 0;
        for _ in 0..n {
            x = 2 * x + u32::from(self.bool());
        }
        x
    }

    /// NS(n) i standarden: ett tal under `n`, där de lägsta talen får en bit
    /// mindre. `n` ska vara minst 1.
    pub fn ns(&mut self, n: u32) -> u32 {
        let w = 32 - n.leading_zeros();
        let m = (1u32 << w) - n;
        let v = self.literal(w - 1);
        if v < m {
            return v;
        }
        (v << 1) - m + self.literal(1)
    }

    /// Antal bitar som är förbrukade, räknat från rutans början. Kan gå förbi
    /// slutet när strömmen är trasig.
    pub fn consumed(&self) -> usize {
        (self.pos as i64 * 8 - 15 - i64::from(self.ahead)).max(0) as usize
    }

    /// Kravet i exit_symbol (8.2.4): där avkodaren står ska det finnas en
    /// etta, och efter den bara nollor till rutans slut. Stämmer det inte har
    /// tolkningen gått snett någonstans i rutan.
    pub fn ends_cleanly(&self) -> bool {
        let at = self.consumed();
        if at >= self.data.len() * 8 {
            return false;
        }
        let (byte, bit) = (at / 8, at % 8);
        self.data[byte] & (0xff >> bit) == 0x80 >> bit && self.data[byte + 1..].iter().all(|&b| b == 0)
    }
}

/// 4 * (N - 1 - i) för symbol i av N, och noll efter dem: den minsta bredd
/// varje följande symbol ska ha kvar (EC_MIN_PROB).
#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
struct Least<const N: usize>;

#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
impl<const N: usize> Least<N> {
    const TABLE: [u16; 16] = {
        let mut all = [0u16; 16];
        let mut i = 0;
        while i + 1 < N {
            all[i] = 4 * (N - 1 - i) as u16;
            i += 1;
        }
        all
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Standardens beskrivning rakt av, en bit i taget, att jämföra med.
    struct Plain<'a> {
        data: &'a [u8],
        bit: usize,
        value: u32,
        range: u32,
        max_bits: i64,
    }

    impl<'a> Plain<'a> {
        fn f(&mut self, n: u32) -> u32 {
            let mut x = 0;
            for _ in 0..n {
                let byte = self.data[self.bit / 8];
                x = 2 * x + u32::from((byte >> (7 - self.bit % 8)) & 1);
                self.bit += 1;
            }
            x
        }

        fn new(data: &'a [u8]) -> Self {
            let mut p = Self { data, bit: 0, value: 0, range: 1 << 15, max_bits: 8 * data.len() as i64 - 15 };
            let num_bits = (data.len() * 8).min(15) as u32;
            let buf = p.f(num_bits);
            p.value = ((1 << 15) - 1) ^ (buf << (15 - num_bits));
            p
        }

        fn symbol(&mut self, cdf: &mut [u16], update: bool) -> usize {
            let n = cdf.len() - 1;
            let mut cur = self.range;
            let mut symbol: isize = -1;
            let mut prev;
            loop {
                symbol += 1;
                prev = cur;
                let f = (1 << 15) - u32::from(cdf[symbol as usize]);
                cur = ((self.range >> 8) * (f >> 6)) >> 1;
                cur += 4 * (n as u32 - symbol as u32 - 1);
                if self.value >= cur {
                    break;
                }
            }
            let symbol = symbol as usize;
            self.range = prev - cur;
            self.value -= cur;
            let bits = 15 - (31 - self.range.leading_zeros());
            self.range <<= bits;
            let num_bits = i64::from(bits).min(self.max_bits.max(0)) as u32;
            let new_data = self.f(num_bits);
            let padded = new_data << (bits - num_bits);
            self.value = padded ^ (((self.value + 1) << bits) - 1);
            self.max_bits -= i64::from(bits);
            if update {
                let rate = 3 + u32::from(cdf[n] > 15) + u32::from(cdf[n] > 31) + (31 - (n as u32).leading_zeros()).min(2);
                let mut tmp = 0u32;
                for i in 0..n - 1 {
                    if i == symbol {
                        tmp = 1 << 15;
                    }
                    let c = u32::from(cdf[i]);
                    cdf[i] = if tmp < c { c - ((c - tmp) >> rate) } else { c + ((tmp - c) >> rate) } as u16;
                }
                cdf[n] += u16::from(cdf[n] < 32);
            }
            symbol
        }

        fn bool(&mut self) -> bool {
            let mut cdf = [1 << 14, 1 << 15, 0];
            self.symbol(&mut cdf, true) != 0
        }

        fn ends_cleanly(&self) -> bool {
            if self.max_bits < -14 {
                return false;
            }
            let trailing = self.bit as i64 - 15.min(self.max_bits + 15);
            let end = self.data.len() * 8;
            let bit = |i: usize| (self.data[i / 8] >> (7 - i % 8)) & 1;
            bit(trailing as usize) == 1 && (trailing as usize + 1..end).all(|i| bit(i) == 0)
        }
    }

    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u32 {
            self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (self.0 >> 33) as u32
        }
    }

    /// En slumpad fördelning med N symboler, där ingen har bredden noll.
    fn random_cdf(rng: &mut Rng, n: usize) -> Vec<u16> {
        let mut cuts: Vec<u32> = (0..n - 1).map(|_| 1 + rng.next() % 32767).collect();
        cuts.sort_unstable();
        let mut cdf: Vec<u16> = cuts.iter().map(|&c| c as u16).collect();
        cdf.push(32768);
        cdf.push(0);
        cdf
    }

    /// En tabell av vilken form som helst, för proven.
    trait Any {
        fn read(&mut self, d: &mut SymbolDecoder<'_>, plain: bool) -> usize;
        fn table(&self) -> Vec<u16>;
    }

    impl<const N: usize, const L: usize> Any for Cdf<N, L> {
        fn read(&mut self, d: &mut SymbolDecoder<'_>, plain: bool) -> usize {
            match (plain, d.update) {
                (false, _) => d.symbol(self),
                (true, true) => d.plain::<N, L, true>(self),
                (true, false) => d.plain::<N, L, false>(self),
            }
        }

        fn table(&self) -> Vec<u16> {
            Cdf::table(self)
        }
    }

    fn any(table: &[u16]) -> Box<dyn Any> {
        macro_rules! pick {
            ($($n:literal $l:literal),*) => {
                match table.len() - 1 { $($n => Box::new(Cdf::<$n, $l>::new(table)),)* _ => unreachable!() }
            };
        }
        pick!(2 2, 3 4, 4 4, 5 8, 6 8, 7 8, 8 8, 9 16, 10 16, 11 16, 12 16, 13 16, 14 16, 15 16, 16 16)
    }

    /// Tabeller som är så sneda de kan bli, i stigande ordning.
    fn steep_cdf(rng: &mut Rng, n: usize, sort: usize) -> Vec<u16> {
        let mut cdf: Vec<u16> = match sort % 4 {
            0 => random_cdf(rng, n)[..n - 1].to_vec(),
            1 => (1..n as u16).collect(),
            2 => (1..n as u16).map(|i| 32768 - n as u16 + i).collect(),
            _ => (1..n).map(|_| [1, 2, 63, 64, 65, 32704, 32767, 32768][rng.next() as usize % 8]).collect(),
        };
        cdf.sort_unstable();
        cdf.extend([32768, (rng.next() % 33) as u16]);
        cdf
    }

    #[test]
    fn fönstret_ger_samma_symboler_som_standardens_bit_för_bit() {
        let mut rng = Rng(7);
        for round in 0..600 {
            let len = 1 + (rng.next() % 200) as usize;
            let data: Vec<u8> = (0..len)
                .map(|_| match round % 4 {
                    0 => rng.next() as u8,
                    1 => (rng.next() % 4) as u8 * 85,
                    2 => 0xff,
                    _ => 0,
                })
                .collect();
            let update = round % 5 != 0;
            let mut same: Vec<Vec<u16>> = (0..15).map(|i| steep_cdf(&mut rng, 2 + i, round / 4)).collect();
            let mut cdfs: Vec<_> = same.iter().map(|table| any(table)).collect();
            let mut slow: Vec<_> = same.iter().map(|table| any(table)).collect();
            let mut fast = SymbolDecoder::new(&data, !update);
            let mut one_by_one = SymbolDecoder::new(&data, !update);
            let mut plain = Plain::new(&data);
            // Läser också långt förbi slutet, som en trasig ström kan göra.
            for step in 0..len * 6 + 40 {
                assert_eq!(fast.ends_cleanly(), plain.ends_cleanly(), "slutet, varv {round} steg {step}");
                let which = (rng.next() % 17) as usize;
                if which >= 15 {
                    assert_eq!(fast.bool(), plain.bool(), "bit, varv {round} steg {step}");
                    one_by_one.bool();
                } else {
                    let a = cdfs[which].read(&mut fast, false);
                    let b = plain.symbol(&mut same[which], update);
                    let c = slow[which].read(&mut one_by_one, true);
                    assert_eq!((a, c), (b, b), "symbol, varv {round} steg {step}");
                    assert_eq!(cdfs[which].table(), same[which], "tabell, varv {round} steg {step}");
                    assert_eq!(slow[which].table(), same[which], "enkel tabell, varv {round} steg {step}");
                }
                assert_eq!((fast.window, fast.span, fast.ahead), (one_by_one.window, one_by_one.span, one_by_one.ahead));
            }
        }
    }

    #[test]
    fn tal_läses_med_högsta_biten_först() {
        let data = [0x5a, 0x3c, 0x99, 0x01, 0xfe, 0x42, 0x10, 0x80];
        let mut a = SymbolDecoder::new(&data, false);
        let mut b = SymbolDecoder::new(&data, false);
        let x = a.literal(5);
        let mut y = 0;
        for _ in 0..5 {
            y = 2 * y + u32::from(b.bool());
        }
        assert_eq!(x, y);
        // NS(5): 0, 1, 2 får två bitar, 3 och 4 får tre.
        let v = a.ns(5);
        let first = b.literal(2);
        let expected = if first < 3 { first } else { (first << 1) - 3 + b.literal(1) };
        assert_eq!(v, expected);
        assert!(v < 5);
    }

    #[test]
    fn tom_ruta_går_att_läsa_utan_panik() {
        let mut d = SymbolDecoder::new(&[], false);
        let mut cdf = Cdf::<2, 2>::new(&[16384, 32768, 0]);
        for _ in 0..100 {
            d.symbol(&mut cdf);
            d.bool();
        }
        assert!(!d.ends_cleanly());
    }
}
