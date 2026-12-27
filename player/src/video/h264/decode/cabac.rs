//! Aritmetisk avkodning (ITU-T H.264, 9.3): motorn och de syntaxelement
//! som inte behöver veta något om grannarna.
use std::cell::Cell;
use std::hint::select_unpredictable;
use std::sync::LazyLock;

use crate::video::lanes::{Lanes, Path, Work};
use super::pixel::Coef;
use super::tables::{CTX_INIT, LAST_8X8, NEXT_LPS, RANGE_LPS, SIG_8X8_FIELD, SIG_8X8_FRAME};
use super::transform::Spread;

/// Antal tillstånd. De första 460 räcker utan 4:4:4.
pub const CONTEXTS: usize = 1024;

/// Tillstånd som `pStateIdx << 1 | valMPS`, och vart de går.
pub struct Moves {
    pub mps: [u8; 128],
    pub lps: [u8; 128],
    /// Starttillstånd för varje tabell (I och cabac_init_idc 0 till 2)
    /// och SliceQPY (9.3.1.1).
    pub start: Vec<[u8; CONTEXTS]>,
}

/// Första tillståndet för varje slag av block (tabell 9-34 och 9-40):
/// significant_coeff_flag och last_significant_coeff_flag för helbild
/// och fält, och sist coeff_abs_level_minus1.
/// Slagen 6 till 9 är Cb i 4:4:4 (DC, AC, 4x4 och 8x8) och 10 till 13 Cr.
pub const SIG_FRAME: [usize; 14] =
    [105, 105 + 15, 105 + 29, 105 + 44, 105 + 47, 402, 484, 484 + 15, 484 + 29, 660, 528, 528 + 15, 528 + 29, 718];
pub const SIG_FIELD: [usize; 14] =
    [277, 277 + 15, 277 + 29, 277 + 44, 277 + 47, 436, 776, 776 + 15, 776 + 29, 675, 820, 820 + 15, 820 + 29, 733];
pub const LAST_FRAME: [usize; 14] =
    [166, 166 + 15, 166 + 29, 166 + 44, 166 + 47, 417, 572, 572 + 15, 572 + 29, 690, 616, 616 + 15, 616 + 29, 748];
pub const LAST_FIELD: [usize; 14] =
    [338, 338 + 15, 338 + 29, 338 + 44, 338 + 47, 451, 864, 864 + 15, 864 + 29, 699, 908, 908 + 15, 908 + 29, 757];
pub const LEVEL: [usize; 14] = [227, 227 + 10, 227 + 20, 227 + 30, 227 + 39, 426, 952, 952 + 10, 952 + 20, 708, 982, 982 + 10, 982 + 20, 766];
/// coded_block_flag. För 8x8-block står den bara i 4:4:4.
pub const CODED: [usize; 14] = [85, 89, 93, 97, 101, 1012, 460, 464, 468, 1016, 472, 476, 480, 1020];

/// Tillstånden för Cb och Cr börjar på samma värden som lumans (tabell 9-24
/// till 9-33): var de börjar, hur många de är och vilka de liknar.
const ALIKE: [(usize, usize, usize); 25] = [
    (460, 12, 85),
    (472, 12, 85),
    (484, 44, 105),
    (528, 44, 105),
    (572, 44, 166),
    (616, 44, 166),
    (660, 15, 402),
    (675, 15, 436),
    (690, 9, 417),
    (699, 9, 451),
    (708, 10, 426),
    (718, 15, 402),
    (733, 15, 436),
    (748, 9, 417),
    (757, 9, 451),
    (766, 10, 426),
    (776, 44, 277),
    (820, 44, 277),
    (864, 44, 338),
    (908, 44, 338),
    (952, 30, 227),
    (982, 30, 227),
    // 8x8-blockens flagga, för luma, Cb och Cr, börjar som 4x4-blockens.
    (1012, 4, 93),
    (1016, 4, 93),
    (1020, 4, 93),
];

pub static MOVES: LazyLock<Moves> = LazyLock::new(|| {
    let (mut mps, mut lps) = ([0; 128], [0; 128]);
    for state in 0..64usize {
        for bit in 0..2usize {
            let packed = state << 1 | bit;
            // transIdxMPS: nästa tillstånd, men 62 är det sista som nås.
            let next = if state == 63 { 63 } else { (state + 1).min(62) };
            mps[packed] = (next << 1 | bit) as u8;
            // I tillstånd 0 byter det vanliga utfallet sida.
            let flipped = if state == 0 { 1 - bit } else { bit };
            lps[packed] = NEXT_LPS[state] << 1 | flipped as u8;
        }
    }
    let mut start = Vec::with_capacity(4 * 52);
    for table in &CTX_INIT {
        for qp in 0..52i32 {
            let mut states = [0u8; CONTEXTS];
            for (state, &(m, n)) in states.iter_mut().zip(table) {
                let pre = (((i32::from(m) * qp) >> 4) + i32::from(n)).clamp(1, 126);
                *state = if pre <= 63 { ((63 - pre) << 1) as u8 } else { ((pre - 64) << 1 | 1) as u8 };
            }
            for (to, count, from) in ALIKE {
                states.copy_within(from..from + count, to);
            }
            // end_of_slice_flag anpassar sig inte.
            states[276] = 63 << 1;
            start.push(states);
        }
    }
    Moves { mps, lps, start }
});

/// Det motorn slår upp i varje steg, ett tal per tillstånd: rangeTabLPS för de
/// fyra delarna av codIRange i var sin byte, sedan nästa tillstånd efter det
/// ovanliga utfallet och sist efter det vanliga.
///
/// Dubbelt så lång som den behöver vara, så att varje byte är en plats i den.
type Tables = [u64; 256];

static TABLES: Tables = {
    let mut out = [0; 256];
    let mut i = 0;
    while i < 128 {
        let (state, bit) = (i >> 1, (i & 1) as u8);
        // I tillstånd 0 byter det vanliga utfallet sida.
        let lps = NEXT_LPS[state] << 1 | if state == 0 { 1 - bit } else { bit };
        // transIdxMPS: nästa tillstånd, men 62 är det sista som nås.
        let mps = (if state >= 62 { state as u8 } else { state as u8 + 1 }) << 1 | bit;
        out[i] = u32::from_le_bytes(RANGE_LPS[state]) as u64 | (lps as u64) << 32 | (mps as u64) << 40;
        i += 1;
    }
    out
};

/// Motorn utan tillstånden, så att en slinga kan hålla den i registren.
///
/// `range` är codIRange. `value` är codIOffset följt av `bits` hämtade men
/// oanvända bitar, så att jämförelsen görs med `range << bits`. Då behöver bara
/// `range` och `bits` flyttas efter varje steg.
#[derive(Clone, Copy)]
struct Engine<'a> {
    data: &'a [u8],
    /// Nästa byte att hämta.
    pos: usize,
    value: u64,
    range: u32,
    bits: u32,
}

/// Så många bitar kan ett steg som mest använda.
const STEP: u32 = 8;

/// De åtta byten från `pos`, när datat tar slut bland dem.
#[cold]
#[inline(never)]
fn tail(data: &[u8], pos: usize) -> u64 {
    let mut bytes = [0; 8];
    let rest = data.get(pos..).unwrap_or(&[]);
    let count = rest.len().min(8);
    bytes[..count].copy_from_slice(&rest[..count]);
    u64::from_be_bytes(bytes)
}

impl<'a> Engine<'a> {
    /// 9.3.1.2: nio bitar till codIOffset.
    fn new(data: &'a [u8], start: usize) -> Self {
        let mut e = Self { data, pos: start, value: 0, range: 510, bits: 0 };
        e.value = e.next() >> 8;
        (e.pos, e.bits) = (start + 7, 56 - 9);
        e
    }

    #[inline(always)]
    fn next(&self) -> u64 {
        match self.data.get(self.pos..).and_then(|rest| rest.first_chunk::<8>()) {
            Some(bytes) => u64::from_be_bytes(*bytes),
            None => tail(self.data, self.pos),
        }
    }

    /// Ser till att det finns minst `least` bitar, högst 40.
    #[inline(always)]
    fn refill(&mut self, least: u32) {
        if self.bits >= least {
            return;
        }
        // Hela byte, så många som ryms bredvid codIOffset i 64 bitar.
        let more = (64 - 9 - self.bits) & !7;
        self.value = self.value.wrapping_shl(more) | self.next().wrapping_shr(64 - more);
        self.pos += (more / 8) as usize;
        self.bits += more;
    }

    /// DecodeDecision (9.3.3.2.1), utan hopp på utfallet. `refill` ska ha lovat
    /// `STEP` bitar.
    #[inline(always)]
    fn step(&mut self, tables: &Tables, state: &Cell<u8>) -> bool {
        let old = state.get();
        let entry = tables[usize::from(old)];
        let lps = u32::from(entry.wrapping_shr(self.range >> 3 & 0x18) as u8);
        let mps = self.range.wrapping_sub(lps);
        let split = u64::from(mps).wrapping_shl(self.bits);
        let (rest, usual) = self.value.overflowing_sub(split);
        self.value = select_unpredictable(usual, self.value, rest);
        state.set((entry >> 32).wrapping_shr(8 * u32::from(usual)) as u8);
        // Båda utfallen flyttas på plats medan jämförelsen görs: varje steg
        // väntar på det förra, så det är kedjan som tar tid.
        let (few, many) = ((mps >> 8) ^ 1, lps.leading_zeros().wrapping_sub(23));
        self.range = select_unpredictable(usual, mps.wrapping_shl(few), lps.wrapping_shl(many));
        self.bits = self.bits.wrapping_sub(select_unpredictable(usual, few, many));
        (old ^ u8::from(usual)) & 1 == 0
    }

    #[inline(always)]
    fn decide(&mut self, tables: &Tables, state: &Cell<u8>) -> bool {
        self.refill(STEP);
        self.step(tables, state)
    }

    /// DecodeBypass (9.3.3.2.3).
    #[inline(always)]
    fn bypass(&mut self) -> bool {
        self.refill(STEP);
        self.bits -= 1;
        let (rest, less) = self.value.overflowing_sub(u64::from(self.range).wrapping_shl(self.bits));
        self.value = select_unpredictable(less, self.value, rest);
        !less
    }

    /// Exp-Golomb av ordning `k` i förbikopplat läge (9.3.2.3). `None`
    /// om koden är längre än något giltigt värde.
    #[inline(never)]
    fn exp_golomb(mut self, mut k: u32) -> (Self, Option<u32>) {
        let mut value = 0u32;
        while self.bypass() {
            value += 1 << k;
            k += 1;
            if k > 24 {
                return (self, None);
            }
        }
        while k > 0 {
            k -= 1;
            value += u32::from(self.bypass()) << k;
        }
        (self, Some(value))
    }
}

pub struct Cabac<'a> {
    engine: Engine<'a>,
    pub states: [u8; CONTEXTS],
}

struct Residual<'c, 'a, const KIND: u8, F> {
    cabac: &'c mut Cabac<'a>,
    cat: usize,
    count: usize,
    field: bool,
    put: F,
}

impl<const KIND: u8, F: FnMut(usize, i32)> Work for Residual<'_, '_, KIND, F> {
    type Out = bool;

    #[inline(never)]
    fn plain(self) -> bool {
        self.cabac.residual_as::<KIND>(self.cat, self.count, self.field, self.put)
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) -> bool {
        self.cabac.residual_as::<KIND>(self.cat, self.count, self.field, self.put)
    }
}

struct Small<'c, 'a, 'p, C> {
    cabac: &'c mut Cabac<'a>,
    cat: usize,
    field: bool,
    place: Spread<'p>,
    out: &'c mut [C; 16],
}

impl<C: Coef> Small<'_, '_, '_, C> {
    #[inline(always)]
    fn read(self) -> u32 {
        let Self { cabac, cat, field, place, out } = self;
        let mut places = 0u32;
        let fine = cabac.residual_as::<EACH>(cat, 16 - place.skip, field, |k, level| {
            places |= 1 << ((k + place.skip) % 16);
            place.put(out, k, level);
        });
        if fine { places } else { 0 }
    }
}

impl<C: Coef> Work for Small<'_, '_, '_, C> {
    type Out = u32;

    #[inline(never)]
    fn plain(self) -> u32 {
        self.read()
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) -> u32 {
        self.read()
    }
}

/// Hur ett blocks platser svarar mot tillstånd (9.3.3.1.3).
const EACH: u8 = 0;
/// Kromats DC: Min(levelListIdx / NumC8x8, 2).
const COLOUR: u8 = 1;
/// 8x8-block, med tabell 9-43.
const LARGE: u8 = 2;

impl<'a> Cabac<'a> {
    /// Börjar vid byten `start`. `table` är 0 för I-skivor och annars
    /// cabac_init_idc + 1.
    pub fn new(data: &'a [u8], start: usize, table: usize, slice_qp: i32) -> Self {
        let states = MOVES.start[table * 52 + slice_qp.clamp(0, 51) as usize];
        Self { engine: Engine::new(data, start), states }
    }

    /// 9.3.1.2: nio bitar till codIOffset.
    pub fn restart(&mut self, start: usize) {
        self.engine = Engine::new(self.engine.data, start);
    }

    /// Bitar som avkodaren i standarden hade läst hittills.
    pub fn consumed(&self) -> usize {
        (self.engine.pos * 8).wrapping_sub(self.engine.bits as usize)
    }

    /// Har vi läst förbi slutet på datat?
    pub fn overrun(&self) -> bool {
        self.consumed() > self.engine.data.len() * 8
    }

    /// DecodeDecision (9.3.3.2.1).
    #[inline]
    pub fn decide(&mut self, ctx: usize) -> bool {
        self.engine.decide(&TABLES, Cell::from_mut(&mut self.states[ctx % CONTEXTS]))
    }

    /// DecodeBypass (9.3.3.2.3).
    #[inline]
    pub fn bypass(&mut self) -> bool {
        self.engine.bypass()
    }

    /// DecodeTerminate (9.3.3.2.4).
    pub fn terminate(&mut self) -> bool {
        let e = &mut self.engine;
        e.refill(STEP);
        e.range -= 2;
        if e.value >= u64::from(e.range) << e.bits {
            return true;
        }
        let small = u32::from(e.range < 256);
        e.range <<= small;
        e.bits -= small;
        false
    }

    /// Efter ett I_PCM-block i `terminate`: var provvärdena börjar.
    pub fn pcm_start(&self) -> usize {
        self.consumed().div_ceil(8)
    }

    /// Unär kod med ett tillstånd för första biten, ett för andra och
    /// ett för resten, högst `max` ettor.
    fn unary(&mut self, first: usize, second: usize, rest: usize, max: u32) -> u32 {
        if !self.decide(first) {
            return 0;
        }
        let mut value = 1;
        let mut ctx = second;
        while value < max && self.decide(ctx) {
            value += 1;
            ctx = rest;
        }
        value
    }

    /// mb_type i en I-skiva, eller resten av mb_type för ett
    /// intrablock i en P- eller B-skiva (tabell 9-36). `first` är
    /// tillståndet för första biten och `ctx` dem för de övriga:
    /// luma, kroma, kroma igen och de två bitarna för läget.
    /// Svaret är mb_type 0 till 25 som i tabell 7-11.
    pub fn mb_type_intra(&mut self, first: usize, ctx: [usize; 5]) -> u32 {
        if !self.decide(first) {
            return 0;
        }
        if self.terminate() {
            return 25;
        }
        let luma = u32::from(self.decide(ctx[0]));
        let mut chroma = 0;
        if self.decide(ctx[1]) {
            chroma = 1 + u32::from(self.decide(ctx[2]));
        }
        let mode = u32::from(self.decide(ctx[3])) << 1 | u32::from(self.decide(ctx[4]));
        1 + mode + 4 * chroma + 12 * luma
    }

    /// mb_type i en I-skiva. `inc` är ctxIdxInc för första biten.
    pub fn mb_type_i(&mut self, inc: usize) -> u32 {
        self.mb_type_intra(3 + inc, [6, 7, 8, 9, 10])
    }

    /// mb_type i en P-skiva: 0 till 3, och 5 till 30 för intra.
    pub fn mb_type_p(&mut self) -> u32 {
        if self.decide(14) {
            return 5 + self.mb_type_intra(17, [18, 19, 19, 20, 20]);
        }
        if !self.decide(15) {
            3 * u32::from(self.decide(16))
        } else {
            2 - u32::from(self.decide(17))
        }
    }

    /// mb_type i en B-skiva: 0 till 22, och 23 till 48 för intra
    /// (tabell 9-37).
    pub fn mb_type_b(&mut self, inc: usize) -> u32 {
        if !self.decide(27 + inc) {
            return 0;
        }
        if !self.decide(30) {
            return 1 + u32::from(self.decide(32));
        }
        let mut bits = u32::from(self.decide(31)) << 3;
        bits |= u32::from(self.decide(32)) << 2;
        bits |= u32::from(self.decide(32)) << 1;
        bits |= u32::from(self.decide(32));
        match bits {
            0..=7 => 3 + bits,
            13 => 23 + self.mb_type_intra(32, [33, 34, 34, 35, 35]),
            14 => 11,
            15 => 22,
            _ => 12 + ((bits & 7) << 1 | u32::from(self.decide(32))),
        }
    }

    /// sub_mb_type i en P-skiva (tabell 9-38).
    pub fn sub_mb_type_p(&mut self) -> u32 {
        if self.decide(21) {
            0
        } else if !self.decide(22) {
            1
        } else {
            3 - u32::from(self.decide(23))
        }
    }

    /// sub_mb_type i en B-skiva.
    pub fn sub_mb_type_b(&mut self) -> u32 {
        if !self.decide(36) {
            return 0;
        }
        if !self.decide(37) {
            return 1 + u32::from(self.decide(39));
        }
        if !self.decide(38) {
            return 3 + (u32::from(self.decide(39)) << 1 | u32::from(self.decide(39)));
        }
        if self.decide(39) {
            return 11 + u32::from(self.decide(39));
        }
        7 + (u32::from(self.decide(39)) << 1 | u32::from(self.decide(39)))
    }

    /// ref_idx_l0 eller ref_idx_l1. `None` om värdet är orimligt stort.
    pub fn ref_idx(&mut self, inc: usize) -> Option<u32> {
        let value = self.unary(54 + inc, 58, 59, 32);
        (value < 32).then_some(value)
    }

    /// En komponent av mvd_l0 eller mvd_l1 (UEG3 med uCoff 9). `base`
    /// är 40 för den vågräta och 47 för den lodräta, `inc` 0 till 2.
    pub fn mvd(&mut self, base: usize, inc: usize) -> Option<i32> {
        if !self.decide(base + inc) {
            return Some(0);
        }
        let mut size = 1;
        let mut ctx = base + 3;
        while size < 9 && self.decide(ctx) {
            size += 1;
            ctx = (ctx + 1).min(base + 6);
        }
        if size == 9 {
            let (engine, more) = self.engine.exp_golomb(3);
            self.engine = engine;
            size += more?;
        }
        let size = size as i32;
        Some(if self.bypass() { -size } else { size })
    }

    /// mb_qp_delta. `inc` är 1 om förra makroblocket ändrade QP.
    pub fn mb_qp_delta(&mut self, inc: usize) -> Option<i32> {
        let code = self.unary(60 + inc, 62, 63, 256) as i32;
        // Tabell 9-3: 1, -1, 2, -2 och så vidare.
        (code < 256).then_some(if code & 1 != 0 { (code + 1) >> 1 } else { -(code >> 1) })
    }

    /// intra_chroma_pred_mode.
    pub fn intra_chroma_pred_mode(&mut self, inc: usize) -> u32 {
        self.unary(64 + inc, 67, 67, 3)
    }

    /// prev_intra4x4_pred_mode_flag och rem_intra4x4_pred_mode, och
    /// samma för 8x8. `None` betyder: använd det förutsagda läget.
    pub fn intra_pred_mode(&mut self) -> Option<u8> {
        if self.decide(68) {
            return None;
        }
        let mut mode = u8::from(self.decide(69));
        mode |= u8::from(self.decide(69)) << 1;
        mode |= u8::from(self.decide(69)) << 2;
        Some(mode)
    }

    /// Tecknet och storleken för nivåerna i ett block som har
    /// koefficienter (7.3.5.3.3). `cat` är ctxBlockCat (0 till 5),
    /// `count` maxNumCoeff och `field` om makroblocket är ett fält.
    /// Varje nivå lämnas till `put` med sin plats i listan. Falskt om
    /// en nivå är orimligt stor.
    #[inline]
    pub fn residual(&mut self, cat: usize, count: usize, field: bool, put: impl FnMut(usize, i32)) -> bool {
        // Slingan är densamma på alla vägar, men byggd för fler
        // instruktioner där de finns.
        let path = Path::chosen();
        match cat {
            3 => path.run(Residual::<COLOUR, _> { cabac: self, cat, count, field, put }),
            5 | 9 | 13 => path.run(Residual::<LARGE, _> { cabac: self, cat, count, field, put }),
            _ => path.run(Residual::<EACH, _> { cabac: self, cat, count, field, put }),
        }
    }

    /// `residual` för ett 4x4-block, med eller utan DC. Alla sådana block
    /// går genom samma kod, så att den ligger kvar närmast processorn.
    /// Svaret har en bit för var plats i listan som har en nivå, eller är
    /// noll om en nivå är orimligt stor.
    pub fn residual_small<C: Coef>(&mut self, cat: usize, field: bool, place: Spread, out: &mut [C; 16]) -> u32 {
        Path::chosen().run(Small { cabac: self, cat, field, place, out })
    }

    #[inline(always)]
    fn residual_as<const KIND: u8>(&mut self, cat: usize, count: usize, field: bool, mut put: impl FnMut(usize, i32)) -> bool {
        let (sig, last) = if field { (SIG_FIELD[cat], LAST_FIELD[cat]) } else { (SIG_FRAME[cat], LAST_FRAME[cat]) };
        let sig_large = if field { &SIG_8X8_FIELD } else { &SIG_8X8_FRAME };
        let mut e = self.engine;
        let tables = &TABLES;
        let states = Cell::from_mut(&mut self.states).as_array_of_cells();
        let near = |first: usize| states[first % CONTEXTS..].first_chunk::<16>().unwrap_or(states.first_chunk().unwrap());
        let (sig, last) = (near(sig), near(last));
        // Vilka platser som har en koefficient, sista platsen först.
        let mut found = [0u8; 64];
        let mut total = 0;
        let end = count.clamp(1, 64) - 1;
        let mut i = 0;
        while i < end {
            let (sig_inc, last_inc) = match KIND {
                COLOUR => {
                    let inc = (i / (count / 4).max(1)).min(2);
                    (inc, inc)
                }
                LARGE => (usize::from(sig_large[i]), usize::from(LAST_8X8[i])),
                _ => (i, i),
            };
            e.refill(2 * STEP);
            if e.step(tables, &sig[sig_inc % 16]) {
                found[total % 64] = i as u8;
                total += 1;
                if e.step(tables, &last[last_inc % 16]) {
                    break;
                }
            }
            i += 1;
        }
        if i == end {
            // Den sista platsen har en koefficient om ingen före den var
            // den sista.
            found[total % 64] = i as u8;
            total += 1;
        }
        // Nivåerna kommer bakifrån (9.3.3.1.3). Tillståndet för den första
        // biten är ett mer än antalet ettor hittills, högst fyra, tills en
        // större nivå har kommit.
        let level = near(LEVEL[cat]);
        let most = if KIND == COLOUR { 3 } else { 4 };
        let (mut first, mut larger) = (1usize, 0usize);
        let mut left = total;
        while left > 0 {
            left -= 1;
            let mut size = 1i32;
            if e.decide(tables, &level[first % 16]) {
                let state = &level[(5 + larger) % 16];
                size = 2;
                while size < 15 && e.decide(tables, state) {
                    size += 1;
                }
                if size == 15 {
                    let more;
                    (e, more) = e.exp_golomb(0);
                    let Some(more) = more else {
                        self.engine = e;
                        return false;
                    };
                    size += more as i32;
                }
                larger = (larger + 1).min(most);
                first = 0;
            } else if first != 0 {
                first = (first + 1).min(4);
            }
            let negative = -i32::from(e.bypass());
            put(usize::from(found[left % 64]), (size ^ negative) - negative);
        }
        self.engine = e;
        true
    }
}

#[cfg(test)]
mod tests {
    use super::super::scribe::{Arith, Bits};
    use super::*;

    fn random(seed: &mut u64) -> u64 {
        *seed ^= *seed << 13;
        *seed ^= *seed >> 7;
        *seed ^= *seed << 17;
        *seed
    }

    #[test]
    fn avkodar_det_kodaren_skrev() {
        for round in 0..40u64 {
            let mut seed = 0x9e37_79b9_7f4a_7c15 ^ round;
            let (table, qp) = ((round % 4) as usize, (round * 7 % 52) as i32);
            // Kodaren i 9.3.4 är skriven efter en annan del av standarden.
            let mut encoder = Arith::new(table, qp);
            let mut out = Bits::default();
            // Sneda val, så att tillstånden vandrar åt båda hållen.
            let mut script = Vec::new();
            for _ in 0..3000 {
                let r = random(&mut seed);
                let kind = r % 16;
                let bit = (r >> 8) % 100 < (r >> 20) % 100;
                if kind < 12 {
                    let ctx = ((r >> 32) % 64) as usize * 7 % CONTEXTS;
                    encoder.decide(&mut out, ctx, bit);
                    script.push((Some(ctx), bit));
                } else if kind < 15 {
                    encoder.bypass(&mut out, bit);
                    script.push((None, bit));
                } else {
                    encoder.terminate(&mut out, false);
                    script.push((Some(276), false));
                }
            }
            encoder.terminate(&mut out, true);
            let mut cabac = Cabac::new(&out.bytes, 0, table, qp);
            for (i, &(ctx, bit)) in script.iter().enumerate() {
                let got = match ctx {
                    Some(276) => cabac.terminate(),
                    Some(ctx) => cabac.decide(ctx),
                    None => cabac.bypass(),
                };
                assert_eq!(got, bit, "omgång {round}, steg {i}");
            }
            assert!(cabac.terminate());
            // Den sista lästa biten är den avslutande ettan.
            assert_eq!(cabac.consumed(), out.len(), "omgång {round}");
            // Och kodaren har räknat bitarna som avkodaren hämtade efter
            // de nio första.
            assert_eq!(encoder.shifts + 9, out.len(), "omgång {round}");
            assert_eq!(encoder.bins, script.len() + 1);
            assert!(!cabac.overrun());
            assert_eq!(cabac.states, encoder.states);
        }
    }

    #[test]
    fn starttillstand_efter_formeln() {
        // ctxIdx 70 i en I-skiva har m = 0 och n = 11: preCtxState 11,
        // alltså pStateIdx 52 och valMPS 0.
        let cabac = Cabac::new(&[0; 4], 0, 0, 30);
        assert_eq!(cabac.states[70], 52 << 1);
        // ctxIdx 0: m = 20, n = -15. Med QP 26: (20 * 26 >> 4) - 15 = 17.
        assert_eq!(Cabac::new(&[0; 4], 0, 0, 26).states[0], (63 - 17) << 1);
        // ctxIdx 6: m = -28, n = 127. Med QP 0: 127 blir 126, alltså 62 och 1.
        assert_eq!(Cabac::new(&[0; 4], 0, 0, 0).states[6], 62 << 1 | 1);
        assert_eq!(Cabac::new(&[0; 4], 0, 2, 51).states[276], 126);
    }

    #[test]
    fn tar_slut_utan_att_fastna() {
        let mut cabac = Cabac::new(&[0xff; 3], 0, 1, 20);
        for i in 0..2000 {
            cabac.decide(i % CONTEXTS);
            cabac.bypass();
        }
        assert!(cabac.overrun());
        // Efter slutet kommer nollor, och allt går ändå att läsa.
        cabac.mvd(40, 0);
        cabac.mb_qp_delta(0);
        cabac.ref_idx(0);
        assert!(cabac.residual(5, 64, false, |_, _| {}) || cabac.overrun());
    }
}
