//! The syntax elements in a macroblock (ITU-T H.264, 7.3.5), read with
//! CABAC or CAVLC. Whoever parses the macroblock sees no difference.
use super::bits::Reader;
#[cfg(target_arch = "x86_64")]
use super::cabac::Bmi;
use super::cabac::{CODED, Cabac, Native, Shift};
use super::cavlc::{self, Context, TABLES, Tables};
use super::pixel::Coef;
use super::tables::{CBP_CHROMA, CBP_LUMA};
use super::transform::Spread;
use crate::video::h264::bits::{Fault, Res};

/// The neighbors' contribution to coded_block_pattern (9.3.3.1.1.4).
#[derive(Clone, Copy, Default)]
pub struct CbpCtx {
    /// condTermFlagA for the two 8x8 blocks in the left column.
    pub a: [bool; 2],
    /// condTermFlagB for the two in the top row.
    pub b: [bool; 2],
    /// The same for the two chroma bits.
    pub chroma_a: [bool; 2],
    pub chroma_b: [bool; 2],
}

/// Kinds of blocks in residual(), numbered like ctxBlockCat (table 9-42).
pub const LUMA_DC: usize = 0;
pub const LUMA_AC: usize = 1;
pub const LUMA_4X4: usize = 2;
pub const CHROMA_DC: usize = 3;
pub const CHROMA_AC: usize = 4;
pub const LUMA_8X8: usize = 5;
/// Added for Cb and Cr in 4:4:4, which are coded like luma. The 8x8 blocks have
/// their own numbers.
pub const PLANES: [usize; 3] = [0, 6, 10];
pub const LARGE: [usize; 3] = [LUMA_8X8, 9, 13];
/// `ctx` for a block without coded_block_flag: 8x8 with CABAC outside 4:4:4.
pub const UNFLAGGED: u32 = u32::MAX;

/// What a source that writes needs to know to choose something valid.
/// One that reads does not care.
#[derive(Clone, Copy)]
pub enum Hint {
    /// Which neighbors prediction within the picture may use: left,
    /// for the upper and lower half separately, above and the corner. Last,
    /// whether the sample diagonally up to the left of row 8 may be used although
    /// the rows below it may not, or the other way around.
    Around([bool; 2], bool, bool, bool),
    /// Predicted motion for the next mvd, and the limits the
    /// finished vector must lie within.
    Motion { predicted: i32, low: i32, high: i32 },
    /// QPY before the next mb_qp_delta, and the lowest possible.
    Qp { now: i32, lowest: i32 },
    /// The sum of the absolute values of the levels may be this large in the blocks that follow,
    /// until the next such hint.
    Step(i32),
    /// Which values the next ref_idx can have: one bit for each position in
    /// the list that holds a picture that exists.
    Refs(u32),
    /// Whether direct prediction can be used in the macroblock or pair.
    Direct(bool),
    /// The macroblock is the last one that fits in the slice.
    Last,
}

pub trait Source {
    const CABAC: bool;
    const WRITES: bool = false;

    fn hint(&mut self, _hint: Hint) {}
    /// mb_skip_flag, or the next step in mb_skip_run.
    fn skip(&mut self, b_slice: bool, inc: usize) -> Res<bool>;
    /// mb_field_decoding_flag.
    fn field(&mut self, inc: usize) -> Res<bool>;
    /// Is the slice over after this macroblock?
    fn end(&mut self) -> Res<bool>;
    /// mb_type as in tables 7-11, 7-13 and 7-14. `slice` is 0 for P, 1
    /// for B and 2 for I.
    fn mb_type(&mut self, slice: usize, inc: usize) -> Res<u32>;
    fn sub_type(&mut self, b_slice: bool) -> Res<u32>;
    fn transform8(&mut self, inc: usize) -> Res<bool>;
    /// The mode for a block in Intra_4x4 or Intra_8x8, given the
    /// predicted one. `allowed` has one bit per mode that the neighbors permit.
    fn intra_mode(&mut self, predicted: u8, allowed: u16) -> Res<u8>;
    fn chroma_mode(&mut self, inc: usize, allowed: u8) -> Res<u8>;
    /// ref_idx when the list has `count` positions.
    fn ref_idx(&mut self, inc: usize, count: u32) -> Res<u32>;
    /// One component of mvd. `sum` is the neighbors' absMvdComp together.
    fn mvd(&mut self, vertical: bool, sum: u32) -> Res<i32>;
    /// coded_block_pattern: luma in the four lowest bits, chroma in the
    /// next two. `chroma` is false when the picture has no color.
    fn cbp(&mut self, intra: bool, chroma: bool, ctx: &CbpCtx) -> Res<u8>;
    fn qp_delta(&mut self, inc: usize) -> Res<i32>;
    /// The samples in an I_PCM block, with `bits` bits each.
    fn pcm(&mut self, bits: u32, out: &mut [i32]) -> Res<()>;
    /// A block of coefficients. `ctx` is ctxIdxInc for
    /// coded_block_flag or nC, and `max` is maxNumCoeff. The answer is
    /// zero if the block is empty; with CAVLC it is otherwise TotalCoeff.
    fn block(&mut self, cat: usize, ctx: u32, max: usize, field: bool, put: impl FnMut(usize, i32)) -> Res<u8>;
    /// Like `block`, but the levels are scaled and put in place in `out`. The
    /// second part of the answer is zero if there is nothing other than DC.
    #[inline(always)]
    fn spread<C: Coef>(&mut self, cat: usize, ctx: u32, field: bool, place: Spread, out: &mut [C; 16]) -> Res<(u8, usize)> {
        let mut last = 0;
        let found = self.block(cat, ctx, 16 - place.skip, field, |k, level| {
            last |= k + place.skip;
            place.put(out, k, level);
        })?;
        Ok((found, last))
    }
    /// Have we read more than there was?
    fn overrun(&self) -> bool;
    /// Did the slice end where it should, on the terminating one?
    fn finished(&self) -> bool;
}

pub struct CabacSource<'a, S = Native> {
    pub cabac: Cabac<'a, S>,
    data: &'a [u8],
    /// The position of the terminating one.
    stop: usize,
}

impl<'a> CabacSource<'a> {
    /// `start` is the first byte after cabac_alignment_one_bit.
    pub fn new(data: &'a [u8], start: usize, table: usize, slice_qp: i32) -> Self {
        Self { cabac: Cabac::new(data, start, table, slice_qp), data, stop: super::bits::stop_bit(data).unwrap_or(0) }
    }
}

#[cfg(target_arch = "x86_64")]
impl<'a> CabacSource<'a, Bmi> {
    /// Like `new`, if the processor has what is required.
    pub fn quick(data: &'a [u8], start: usize, table: usize, slice_qp: i32) -> Option<Self> {
        let cabac = Cabac::quick(data, start, table, slice_qp)?;
        Some(Self { cabac, data, stop: super::bits::stop_bit(data).unwrap_or(0) })
    }
}

impl<S: Shift> Source for CabacSource<'_, S> {
    const CABAC: bool = true;

    #[inline]
    fn skip(&mut self, b_slice: bool, inc: usize) -> Res<bool> {
        Ok(self.cabac.decide(if b_slice { 24 } else { 11 } + inc))
    }

    fn field(&mut self, inc: usize) -> Res<bool> {
        Ok(self.cabac.decide(70 + inc))
    }

    #[inline]
    fn end(&mut self) -> Res<bool> {
        Ok(self.cabac.terminate())
    }

    #[inline]
    fn mb_type(&mut self, slice: usize, inc: usize) -> Res<u32> {
        Ok(match slice {
            0 => self.cabac.mb_type_p(),
            1 => self.cabac.mb_type_b(inc),
            _ => self.cabac.mb_type_i(inc),
        })
    }

    fn sub_type(&mut self, b_slice: bool) -> Res<u32> {
        Ok(if b_slice { self.cabac.sub_mb_type_b() } else { self.cabac.sub_mb_type_p() })
    }

    fn transform8(&mut self, inc: usize) -> Res<bool> {
        Ok(self.cabac.decide(399 + inc))
    }

    #[inline]
    fn intra_mode(&mut self, predicted: u8, _allowed: u16) -> Res<u8> {
        Ok(match self.cabac.intra_pred_mode() {
            None => predicted,
            Some(rem) => rem + u8::from(rem >= predicted),
        })
    }

    fn chroma_mode(&mut self, inc: usize, _allowed: u8) -> Res<u8> {
        Ok(self.cabac.intra_chroma_pred_mode(inc) as u8)
    }

    #[inline]
    fn ref_idx(&mut self, inc: usize, count: u32) -> Res<u32> {
        match self.cabac.ref_idx(inc) {
            Some(value) if value < count => Ok(value),
            _ => Err(Fault::Invalid("ref_idx")),
        }
    }

    #[inline]
    fn mvd(&mut self, vertical: bool, sum: u32) -> Res<i32> {
        let inc = if sum < 3 { 0 } else if sum <= 32 { 1 } else { 2 };
        self.cabac.mvd(if vertical { 47 } else { 40 }, inc).ok_or(Fault::Invalid("mvd"))
    }

    fn cbp(&mut self, _intra: bool, chroma: bool, ctx: &CbpCtx) -> Res<u8> {
        let mut bits = 0u8;
        for block in 0..4 {
            // Within the macroblock a neighbor whose bit is zero counts.
            let a = if block & 1 != 0 { bits >> (block - 1) & 1 == 0 } else { ctx.a[block >> 1] };
            let b = if block & 2 != 0 { bits >> (block - 2) & 1 == 0 } else { ctx.b[block & 1] };
            bits |= u8::from(self.cabac.decide(73 + usize::from(a) + 2 * usize::from(b))) << block;
        }
        if chroma && self.cabac.decide(77 + usize::from(ctx.chroma_a[0]) + 2 * usize::from(ctx.chroma_b[0])) {
            let more = self.cabac.decide(81 + usize::from(ctx.chroma_a[1]) + 2 * usize::from(ctx.chroma_b[1]));
            bits |= if more { 0x20 } else { 0x10 };
        }
        Ok(bits)
    }

    fn qp_delta(&mut self, inc: usize) -> Res<i32> {
        self.cabac.mb_qp_delta(inc).ok_or(Fault::Invalid("mb_qp_delta"))
    }

    fn pcm(&mut self, bits: u32, out: &mut [i32]) -> Res<()> {
        let start = self.cabac.pcm_start();
        let size = (out.len() * bits as usize).div_ceil(8);
        if start + size > self.data.len() {
            return Err(Fault::End);
        }
        let mut reader = Reader::new(self.data, start * 8);
        for sample in out.iter_mut() {
            *sample = reader.bits(bits) as i32;
        }
        // The decoder starts over after the samples (9.3.1.2).
        self.cabac.restart(start + size);
        Ok(())
    }

    #[inline]
    fn block(&mut self, cat: usize, ctx: u32, max: usize, field: bool, put: impl FnMut(usize, i32)) -> Res<u8> {
        if ctx != UNFLAGGED && !self.cabac.decide(CODED[cat] + ctx as usize) {
            return Ok(0);
        }
        if self.cabac.residual(cat, max, field, put) { Ok(1) } else { Err(Fault::Invalid("coeff_abs_level_minus1")) }
    }

    #[inline(always)]
    fn spread<C: Coef>(&mut self, cat: usize, ctx: u32, field: bool, place: Spread, out: &mut [C; 16]) -> Res<(u8, usize)> {
        if !self.cabac.decide(CODED[cat] + ctx as usize) {
            return Ok((0, 0));
        }
        match self.cabac.residual_small(cat, field, place, out) {
            0 => Err(Fault::Invalid("coeff_abs_level_minus1")),
            places => Ok((1, places as usize >> 1)),
        }
    }

    fn overrun(&self) -> bool {
        self.cabac.overrun()
    }

    fn finished(&self) -> bool {
        // The last bit the decoder reads is the terminating one
        // (9.3.3.2.4). libx264 adds one more bit at the end of the same byte, so
        // the one that ends the data can be up to a byte later:
        // that has to do, otherwise every such slice would be wrong.
        let used = self.cabac.consumed();
        used <= self.stop + 1 && self.stop + 1 - used <= 8
    }
}

pub struct CavlcSource<'a> {
    bits: Reader<'a>,
    tables: &'static Tables,
    /// Macroblocks left to skip in mb_skip_run.
    run: u32,
    /// The previous macroblock was skipped.
    skipped: bool,
    /// A macroblock follows directly on a finished run of skipped ones.
    follows: bool,
}

impl<'a> CavlcSource<'a> {
    /// `at` is the bit where slice_data() starts.
    pub fn new(data: &'a [u8], at: usize) -> Self {
        Self { bits: Reader::new(data, at), tables: &TABLES, run: 0, skipped: false, follows: false }
    }
}

impl Source for CavlcSource<'_> {
    const CABAC: bool = false;

    fn skip(&mut self, _b_slice: bool, _inc: usize) -> Res<bool> {
        if self.run > 0 {
            self.run -= 1;
            self.skipped = true;
        } else if std::mem::take(&mut self.follows) {
            self.skipped = false;
        } else {
            let run = self.bits.ue()?;
            self.skipped = run > 0;
            self.run = run.saturating_sub(1);
        }
        Ok(self.skipped)
    }

    fn field(&mut self, _inc: usize) -> Res<bool> {
        Ok(self.bits.flag())
    }

    fn end(&mut self) -> Res<bool> {
        if self.run > 0 {
            return Ok(false);
        }
        if self.bits.overrun() {
            return Err(Fault::End);
        }
        let more = self.bits.more_data();
        // After mb_skip_run comes a macroblock without a new mb_skip_run.
        self.follows = std::mem::take(&mut self.skipped) && more;
        Ok(!more)
    }

    fn mb_type(&mut self, slice: usize, _inc: usize) -> Res<u32> {
        let value = self.bits.ue()?;
        if value > [30, 48, 25][slice] { Err(Fault::Invalid("mb_type")) } else { Ok(value) }
    }

    fn sub_type(&mut self, b_slice: bool) -> Res<u32> {
        let value = self.bits.ue()?;
        if value > if b_slice { 12 } else { 3 } { Err(Fault::Invalid("sub_mb_type")) } else { Ok(value) }
    }

    fn transform8(&mut self, _inc: usize) -> Res<bool> {
        Ok(self.bits.flag())
    }

    #[inline]
    fn intra_mode(&mut self, predicted: u8, _allowed: u16) -> Res<u8> {
        if self.bits.flag() {
            return Ok(predicted);
        }
        let rem = self.bits.bits(3) as u8;
        Ok(rem + u8::from(rem >= predicted))
    }

    fn chroma_mode(&mut self, _inc: usize, _allowed: u8) -> Res<u8> {
        let value = self.bits.ue()?;
        if value > 3 { Err(Fault::Invalid("intra_chroma_pred_mode")) } else { Ok(value as u8) }
    }

    fn ref_idx(&mut self, _inc: usize, count: u32) -> Res<u32> {
        let value = self.bits.te(count - 1)?;
        if value >= count { Err(Fault::Invalid("ref_idx")) } else { Ok(value) }
    }

    fn mvd(&mut self, _vertical: bool, _sum: u32) -> Res<i32> {
        self.bits.se()
    }

    fn cbp(&mut self, intra: bool, chroma: bool, _ctx: &CbpCtx) -> Res<u8> {
        let code = self.bits.ue()? as usize;
        let table = usize::from(!intra);
        if chroma {
            CBP_CHROMA[table].get(code).copied().ok_or(Fault::Invalid("coded_block_pattern"))
        } else {
            CBP_LUMA[table].get(code).copied().ok_or(Fault::Invalid("coded_block_pattern"))
        }
    }

    fn qp_delta(&mut self, _inc: usize) -> Res<i32> {
        self.bits.se()
    }

    fn pcm(&mut self, bits: u32, out: &mut [i32]) -> Res<()> {
        self.bits.align();
        for sample in out.iter_mut() {
            *sample = self.bits.bits(bits) as i32;
        }
        if self.bits.overrun() { Err(Fault::End) } else { Ok(()) }
    }

    #[inline]
    fn block(&mut self, cat: usize, ctx: u32, max: usize, _field: bool, put: impl FnMut(usize, i32)) -> Res<u8> {
        let context = match (cat, max) {
            (CHROMA_DC, 4) => Context::ChromaDc420,
            (CHROMA_DC, _) => Context::ChromaDc422,
            _ => Context::Count(ctx),
        };
        cavlc::residual(&mut self.bits, self.tables, context, max, put).map(|total| total as u8)
    }

    fn overrun(&self) -> bool {
        self.bits.overrun()
    }

    fn finished(&self) -> bool {
        !self.bits.more_data() && !self.bits.overrun()
    }
}
