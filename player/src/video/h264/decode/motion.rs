//! Rörelsen i makroblock som förutsägs från andra bilder (ITU-T H.264,
//! 7.3.5.1, 7.3.5.2 och 8.4.1): referenser, vektorer och det som följer
//! av grannarna eller av en annan bild när inget står i strömmen.
use super::mb::{Canvas, DIRECT, FIELD, NONE, SKIP, T8, UNUSED, Work, cell, seen};
use super::picture::{SliceCtx, UNSCALED};
use super::pixel::Pixel;
use super::surface::{self, Layout, MbInfo};
use super::syntax::{Hint, Source};
use crate::video::h264::bits::Res;
use crate::video::lanes;

/// Vilken granne en del helst tar sin vektor från (8.4.1.3).
#[derive(Clone, Copy, PartialEq, Eq)]
enum Rule {
    Median,
    Above,
    Left,
    Right,
}

/// Förutsägelsesätt för de två delarna i B-makroblock av typ 4 till 21
/// (tabell 7-14): 1 är lista 0, 2 är lista 1 och 3 är båda.
const B_PAIRS: [[u8; 2]; 9] = [[1, 1], [2, 2], [1, 2], [2, 1], [1, 3], [2, 3], [3, 1], [3, 2], [3, 3]];
/// Samma för sub_mb_type i B (tabell 7-18), där 0 är direkt.
const B_SUB_MODE: [u8; 13] = [0, 1, 2, 3, 1, 1, 2, 2, 3, 3, 1, 2, 3];
/// Och formen: 0 för 8x8, 1 för 8x4, 2 för 4x8 och 3 för 4x4.
const B_SUB_SHAPE: [u8; 13] = [0, 0, 0, 0, 1, 2, 1, 2, 1, 2, 3, 3, 3];

/// Delarna i ett 8x8-block för varje form: plats och storlek i 4x4-block.
pub const PIECES: [&[(usize, usize, usize, usize)]; 4] = [
    &[(0, 0, 2, 2)],
    &[(0, 0, 2, 1), (0, 1, 2, 1)],
    &[(0, 0, 1, 2), (1, 0, 1, 2)],
    &[(0, 0, 1, 1), (1, 0, 1, 1), (0, 1, 1, 1), (1, 1, 1, 1)],
];

/// Det som står om ett block i bilden som direkt förutsägelse lutar sig
/// mot (8.4.1.2.1).
#[derive(Clone, Copy)]
struct Col {
    mv: [i16; 2],
    /// -1 när blocket är förutsagt inom bilden.
    rf: i8,
    key: u32,
}

/// En granne som inte finns.
static ABSENT: MbInfo =
    MbInfo { mv: [[[0; 2]; 16]; 2], ref_idx: [[NONE; 4]; 2], ref_key: [[surface::NO_REF; 4]; 2], nz: 0, flags: 0, qp: 0, slice: 0 };

/// Bilden på samma plats: var dess makroblock finns att läsa.
struct ColPicture<'b> {
    /// Det som är färdigt, från början.
    frozen: &'b [MbInfo],
    /// Det vi själva skriver, när bilden är vårt eget första fält.
    live: Option<(&'b [MbInfo], usize)>,
    layout: Layout,
}

impl<'b> ColPicture<'b> {
    fn mb(&self, index: usize) -> Option<&'b MbInfo> {
        match self.live {
            Some((data, start)) if index >= start => data.get(index - start),
            _ => self.frozen.get(index),
        }
    }
}

/// Stod ett block stilla (colZeroFlag i 8.4.1.2.2)? En lista som inte
/// används har index -1, och det har båda inom bilden.
#[inline(always)]
fn quiet(rf: i8, mv: [i16; 2]) -> bool {
    (rf == 0) & (-1..=1).contains(&mv[0]) & (-1..=1).contains(&mv[1])
}

/// En bit för varje 8x8-block som stod stilla, med direct_8x8_inference.
#[inline(always)]
fn still_blocks(info: &MbInfo) -> u32 {
    let still = |block: usize| {
        let list = usize::from(info.ref_idx[0][block] < 0);
        u32::from(quiet(info.ref_idx[list][block], info.mv[list][[0, 3, 12, 15][block]]))
    };
    if info.flags & surface::WHOLE != 0 {
        return 15 * still(0);
    }
    (0..4).fold(0, |bits, block| bits | still(block) << block)
}

/// Spelar det någon roll om blocken på samma plats stod stilla? Bara när en
/// vektor till den första bilden inte redan är noll.
#[inline(always)]
fn spatial_asks(s: &SliceCtx, rf: [i8; 2], mv: [[i16; 2]; 2]) -> bool {
    let moving = |list: usize| rf[list] == 0 && mv[list] != [0; 2];
    (moving(0) || moving(1)) && s.lists[1].first().is_some_and(|entry| !entry.long_term)
}

#[inline(always)]
fn median(a: i16, b: i16, c: i16) -> i16 {
    a.max(b).min(a.min(b).max(c))
}

impl<P: Pixel> Work<'_, P> {
    /// Grannarnas rörelse (8.4.1.3.2) in i ramen runt makroblocket.
    fn fill_motion(&mut self, canvas: &Canvas<P>, lists: usize) {
        let a = self.cur.around;
        let field = self.cur.at.field;
        if a.alike {
            // Varje granne är ett helt makroblock av samma slag. En lista som
            // inte används har redan vektorn noll och index -1.
            let m = &mut self.motion;
            let has = |has: bool, n: usize| if has { canvas.mb(n) } else { &ABSENT };
            let (top, left) = (has(a.has_top, a.top), has(a.has_left, a.left[0].mb()));
            let (tl, tr) = (has(a.has_tl, a.dleft[0].mb()), has(a.has_tr, a.tr));
            for list in 0..lists {
                let (mv, rf) = (&mut m.mv[list], &mut m.rf[list]);
                (mv[0], rf[0]) = (tl.mv[list][15], tl.ref_idx[list][3]);
                mv[1..5].copy_from_slice(&top.mv[list][12..]);
                let [_, _, c, d] = top.ref_idx[list];
                rf[1..5].copy_from_slice(&[c, c, d, d]);
                (mv[5], rf[5]) = (tr.mv[list][12], tr.ref_idx[list][2]);
                for by in 0..4 {
                    let beside = (left.mv[list][by * 4 + 3], left.ref_idx[list][(by >> 1) * 2 + 1]);
                    (mv[8 * (by + 1)], rf[8 * (by + 1)]) = beside;
                    if by < 3 {
                        (m.corner_mv[list][by + 1], m.corner_rf[list][by + 1]) = beside;
                    }
                }
            }
            return;
        }
        let fetch = |list: usize, has: bool, (n, row): (usize, usize), col: usize| -> ([i16; 2], i8) {
            if !has {
                return ([0; 2], NONE);
            }
            let info = canvas.mb(n);
            let mut rf = info.ref_idx[list][(row >> 1) * 2 + (col >> 1)];
            if rf < 0 {
                return ([0; 2], UNUSED);
            }
            let mut mv = info.mv[list][row * 4 + col];
            // Fält och helbild räknar höjd och referenser olika (8-217 till
            // 8-220).
            let other = info.flags & surface::FIELD != 0;
            if field && !other {
                mv[1] /= 2;
                rf *= 2;
            } else if !field && other {
                mv[1] = mv[1].wrapping_mul(2);
                rf >>= 1;
            }
            (mv, rf)
        };
        for list in 0..lists {
            let m = &mut self.motion;
            (m.mv[list][0], m.rf[list][0]) = fetch(list, a.has_tl, a.dleft[0].both(), 3);
            for bx in 0..4 {
                (m.mv[list][1 + bx], m.rf[list][1 + bx]) = fetch(list, a.has_top, (a.top, 3), bx);
            }
            (m.mv[list][5], m.rf[list][5]) = fetch(list, a.has_tr, (a.tr, 3), 0);
            for by in 0..4 {
                (m.mv[list][8 * (by + 1)], m.rf[list][8 * (by + 1)]) = fetch(list, a.has_left, a.left[by].both(), 3);
                if by > 0 {
                    (m.corner_mv[list][by], m.corner_rf[list][by]) = fetch(list, a.has_left, a.dleft[by].both(), 3);
                }
            }
        }
    }

    /// Bara de fyra grannar som ett helt makroblock frågar: till vänster om
    /// dess översta rad, ovanför dess första kolumn och de två hörnen.
    fn fill_corners(&mut self, canvas: &Canvas<P>, lists: usize) {
        if !self.cur.around.alike {
            return self.fill_motion(canvas, lists);
        }
        let a = &self.cur.around;
        let m = &mut self.motion;
        let has = |has: bool, n: usize| if has { canvas.mb(n) } else { &ABSENT };
        let (top, left) = (has(a.has_top, a.top), has(a.has_left, a.left[0].mb()));
        let (tl, tr) = (has(a.has_tl, a.dleft[0].mb()), has(a.has_tr, a.tr));
        for list in 0..lists {
            let (mv, rf) = (&mut m.mv[list], &mut m.rf[list]);
            (mv[0], rf[0]) = (tl.mv[list][15], tl.ref_idx[list][3]);
            (mv[1], rf[1]) = (top.mv[list][12], top.ref_idx[list][2]);
            (mv[5], rf[5]) = (tr.mv[list][12], tr.ref_idx[list][2]);
            (mv[8], rf[8]) = (left.mv[list][3], left.ref_idx[list][1]);
        }
    }

    /// En enda rörelse för hela makroblocket. Den står bara i det första
    /// blocket: ingen läser de andra när `shape` är 0.
    #[inline(always)]
    fn set_whole(&mut self, list: usize, mv: [i16; 2], rf: i8) {
        const AT: usize = cell(0, 0);
        (self.motion.mv[list][AT], self.motion.rf[list][AT]) = (mv, rf);
    }

    /// Grannarnas |mvd| för CABAC (9.3.3.1.1.7).
    fn fill_mvd(&mut self, lists: usize) {
        let a = &self.cur.around;
        let (field, mixed) = (self.cur.at.field, !a.alike);
        for list in 0..lists {
            let fetch = |has: bool, n: usize, at: usize| -> [u8; 2] {
                if !has {
                    return [0; 2];
                }
                let other = &self.ctx[n];
                let mut value = other.mvd[list][at];
                if mixed {
                    let other = other.flags & FIELD != 0;
                    if field && !other {
                        value[1] >>= 1;
                    } else if !field && other {
                        value[1] <<= 1;
                    }
                }
                value
            };
            let mut top = [[0u8; 2]; 4];
            let mut left = [[0u8; 2]; 4];
            for i in 0..4 {
                top[i] = fetch(a.has_top, a.top, i);
                left[i] = fetch(a.has_left, a.left[i].mb(), 4 + a.left[i].both().1);
            }
            let m = &mut self.motion;
            for i in 0..4 {
                m.mvd[list][1 + i] = top[i];
                m.mvd[list][8 * (i + 1)] = left[i];
            }
        }
    }

    /// Makroblockets egna block är inte avkodade än (6.4.11.7).
    fn clear_cells(&mut self, list: usize) {
        let m = &mut self.motion;
        for by in 0..4 {
            let at = cell(0, by);
            m.rf[list][at..at + 4].fill(NONE);
            m.mv[list][at..at + 4].fill([0; 2]);
            m.mvd[list][at..at + 4].fill([0; 2]);
        }
    }

    #[inline]
    fn set_cells(&mut self, list: usize, (bx, by, w, h): (usize, usize, usize, usize), mv: [i16; 2], rf: i8, mvd: [u8; 2]) {
        let m = &mut self.motion;
        for y in by..by + h {
            let at = cell(bx, y);
            m.rf[list][at..at + w].fill(rf);
            m.mv[list][at..at + w].fill(mv);
            m.mvd[list][at..at + w].fill(mvd);
        }
    }

    /// mvpLX för en del med övre vänstra hörnet i (`bx`, `by`) som är
    /// `w` block bred (8.4.1.3).
    fn predict(&self, list: usize, bx: usize, by: usize, w: usize, rf: i8, rule: Rule) -> [i16; 2] {
        let m = &self.motion;
        let at = cell(bx, by);
        let (mv_a, rf_a) = (m.mv[list][at - 1], m.rf[list][at - 1]);
        let (mv_b, rf_b) = (m.mv[list][at - 8], m.rf[list][at - 8]);
        let (mut mv_c, mut rf_c) = (m.mv[list][at - 8 + w], m.rf[list][at - 8 + w]);
        if rf_c == NONE {
            // Utan C gäller D (8-214 till 8-216).
            (mv_c, rf_c) = if bx == 0 && by > 0 { (m.corner_mv[list][by], m.corner_rf[list][by]) } else { (m.mv[list][at - 9], m.rf[list][at - 9]) };
        }
        match rule {
            Rule::Above if rf_b == rf => return mv_b,
            Rule::Left if rf_a == rf => return mv_a,
            Rule::Right if rf_c == rf => return mv_c,
            _ => {}
        }
        if rf_b == NONE && rf_c == NONE && rf_a != NONE {
            return mv_a;
        }
        match (rf_a == rf, rf_b == rf, rf_c == rf) {
            (true, false, false) => mv_a,
            (false, true, false) => mv_b,
            (false, false, true) => mv_c,
            _ => [median(mv_a[0], mv_b[0], mv_c[0]), median(mv_a[1], mv_b[1], mv_c[1])],
        }
    }

    /// ctxIdxInc för ref_idx (9.3.3.1.1.6). `inner` har en bit för varje
    /// 8x8-block i makroblocket där indexet redan är läst och över noll.
    fn ref_inc(&self, list: usize, bx: usize, by: usize, inner: u8) -> usize {
        let a = &self.cur.around;
        let term = |has: bool, n: usize, block: usize| -> usize {
            if !has {
                return 0;
            }
            let n = &self.ctx[n];
            // En helbild räknar grannfältets index som hälften.
            let shift = if !self.cur.at.field && n.flags & FIELD != 0 { 4 } else { 0 };
            usize::from(n.refs[list] >> (block + shift) & 1)
        };
        let left = if bx > 0 {
            usize::from(inner >> (by * 2) & 1)
        } else {
            let (n, row) = a.left[2 * by].both();
            term(a.has_left, n, (row >> 1) * 2 + 1)
        };
        let above = if by > 0 { usize::from(inner >> bx & 1) } else { term(a.has_top, a.top, 2 + bx) };
        left + 2 * above
    }

    /// Så långt får en vektor gå, i kvarts prov: vågrätt 2048 prov åt
    /// vardera hållet, och lodrätt det nivån medger, eller hälften i ett
    /// fält (bilaga A.3.1 g och h).
    fn reach(&self, vertical: bool) -> i32 {
        if !vertical {
            return 8192;
        }
        let whole = match self.frame.picture.sps.level_idc {
            ..=10 => 256,
            11..=20 => 512,
            21..=30 => 1024,
            _ => 2048,
        };
        if self.cur.at.interlaced { whole / 2 } else { whole }
    }

    /// Läser mvd för en del och lägger den till förutsägelsen.
    fn vector<S: Source>(&mut self, src: &mut S, list: usize, bx: usize, by: usize, predicted: [i16; 2]) -> Res<([i16; 2], [u8; 2])> {
        let at = cell(bx, by);
        let (left, top) = (self.motion.mvd[list][at - 1], self.motion.mvd[list][at - 8]);
        let mut mv = [0i16; 2];
        let mut mvd = [0u8; 2];
        for i in 0..2 {
            if S::WRITES {
                let limit = self.reach(i == 1);
                src.hint(Hint::Motion { predicted: i32::from(predicted[i]), low: 4 - limit, high: limit - 4 });
            }
            let delta = src.mvd(i == 1, u32::from(left[i]) + u32::from(top[i]))?;
            mv[i] = i32::from(predicted[i]).wrapping_add(delta) as i16;
            mvd[i] = delta.unsigned_abs().min(127) as u8;
        }
        Ok((mv, mvd))
    }

    /// P_Skip och B_Skip: inget står i strömmen.
    pub(super) fn skipped(&mut self, s: &SliceCtx, canvas: &mut Canvas<P>) {
        self.cur.flags = SKIP | if self.cur.at.field { FIELD } else { 0 };
        self.cur.cbp = 0;
        self.cur.refs = [0; 2];
        self.cur.chroma_mode = 0;
        self.no_residual();
        self.last_dqp = false;
        if s.kind == 1 {
            self.cur.flags |= DIRECT;
            self.fill_corners(canvas, 2);
            self.direct_whole(s, canvas);
            self.seen.counts[seen::B_SKIP] += 1;
        } else {
            self.fill_corners(canvas, 1);
            // 8.4.1.1: stilla om en granne saknas eller står stilla.
            let (a, m) = (&self.cur.around, &self.motion);
            let still = |at: usize| m.rf[0][at] == 0 && m.mv[0][at] == [0; 2];
            let mv = if !a.has_left || !a.has_top || still(cell(0, 0) - 1) || still(cell(0, 0) - 8) {
                [0; 2]
            } else {
                self.predict(0, 0, 0, 4, 0, Rule::Median)
            };
            self.set_whole(0, mv, 0);
            self.cur.shape = 0;
            self.cur.direct = 0;
            self.seen.counts[seen::P_SKIP] += 1;
        }
        self.reconstruct_inter(s, canvas);
        self.store(s, canvas, self.qp);
    }

    /// Direkt förutsägelse för hela makroblocket, på plats bland dess block.
    /// Grannarna ska redan ligga i ramen.
    fn direct_whole(&mut self, s: &SliceCtx, canvas: &Canvas<P>) {
        if !s.direct_spatial {
            self.direct(s, canvas, 15);
            return self.place_direct(15);
        }
        let (rf, mv) = self.spatial();
        let mut still = 0;
        if spatial_asks(s, rf, mv) {
            let info = if self.frame.picture.sps.direct_8x8_inference { self.same_place(s, canvas) } else { None };
            let Some(info) = info else {
                self.direct(s, canvas, 15);
                return self.place_direct(15);
            };
            still = still_blocks(info);
        }
        self.seen.counts[seen::SPATIAL] += 1;
        self.cur.direct = 15;
        let calm = std::array::from_fn::<_, 2, _>(|list| if rf[list] == 0 { [0; 2] } else { mv[list] });
        if still == 0 || still == 15 {
            self.cur.shape = 0;
            for list in 0..2 {
                self.set_whole(list, if still == 0 { mv[list] } else { calm[list] }, rf[list]);
            }
            return;
        }
        // Två halvor som är lika tas ihop.
        (self.cur.shape, self.cur.sub) = (match still {
            0b0011 | 0b1100 => 1,
            0b0101 | 0b1010 => 2,
            _ => 3,
        }, [0; 4]);
        for list in 0..2 {
            for by in 0..4 {
                let at = cell(0, by);
                let two = still >> (by & 2);
                let (a, b) = (if two & 1 != 0 { calm[list] } else { mv[list] }, if two & 2 != 0 { calm[list] } else { mv[list] });
                self.motion.mv[list][at..at + 4].copy_from_slice(&[a, a, b, b]);
                self.motion.rf[list][at..at + 4].fill(rf[list]);
            }
        }
    }

    /// Referenserna och vektorerna för direkt förutsägelse i rummet, innan
    /// det är känt vilka block som står stilla (8.4.1.2.2).
    #[inline(always)]
    fn spatial(&self) -> ([i8; 2], [[i16; 2]; 2]) {
        // Referenserna är de minsta hos grannarna (8-184 och 8-185).
        let m = &self.motion;
        let min_positive = |a: i8, b: i8| if a >= 0 && b >= 0 { a.min(b) } else { a.max(b) };
        let mut rf = [UNUSED; 2];
        for (list, out) in rf.iter_mut().enumerate() {
            let c = if m.rf[list][5] == NONE { m.rf[list][0] } else { m.rf[list][5] };
            *out = min_positive(m.rf[list][8], min_positive(m.rf[list][1], c)).max(UNUSED);
        }
        let mut mv = [[0i16; 2]; 2];
        if rf[0] < 0 && rf[1] < 0 {
            rf = [0, 0];
        } else {
            for list in 0..2 {
                if rf[list] >= 0 {
                    mv[list] = self.predict(list, 0, 0, 4, rf[list], Rule::Median);
                }
            }
        }
        (rf, mv)
    }

    /// Lägger den direkta förutsägelsen för 8x8-blocken i `mask` på
    /// plats bland makroblockets block, för båda listorna.
    fn place_direct(&mut self, mask: u8) {
        let fine = !self.frame.picture.sps.direct_8x8_inference;
        if mask == 15 {
            // Hela makroblocket: en del om allt är lika, annars fyra.
            let mut same = true;
            for list in 0..2 {
                let (m, mv, rf) = (&mut self.motion, &self.direct_mv[list], &self.direct_rf[list]);
                same &= *mv == [mv[0]; 16] && *rf == [rf[0]; 4];
                for y in 0..4 {
                    let at = cell(0, y);
                    let (left, right) = (rf[y & 2], rf[(y & 2) + 1]);
                    m.rf[list][at..at + 4].copy_from_slice(&[left, left, right, right]);
                    m.mv[list][at..at + 4].copy_from_slice(&mv[4 * y..4 * y + 4]);
                    m.mvd[list][at..at + 4].fill([0; 2]);
                }
            }
            self.cur.shape = if same { 0 } else { 3 };
            self.cur.sub = [if fine { 3 } else { 0 }; 4];
            self.cur.direct = mask;
            return;
        }
        for list in 0..2 {
            for block in 0..4 {
                if mask >> block & 1 == 0 {
                    continue;
                }
                let (bx, by) = (2 * (block % 2), 2 * (block / 2));
                let rf = self.direct_rf[list][block];
                for y in by..by + 2 {
                    for x in bx..bx + 2 {
                        let at = cell(x, y);
                        self.motion.rf[list][at] = rf;
                        self.motion.mv[list][at] = self.direct_mv[list][y * 4 + x];
                        self.motion.mvd[list][at] = [0; 2];
                    }
                }
            }
        }
        for block in 0..4 {
            if mask >> block & 1 != 0 {
                self.cur.sub[block] = if fine { 3 } else { 0 };
            }
        }
        self.cur.direct = mask;
    }

    /// Ett makroblock som förutsägs från andra bilder och står i strömmen.
    pub(super) fn inter<S: Source>(&mut self, src: &mut S, s: &SliceCtx, canvas: &mut Canvas<P>, kind: u32) -> Res<()> {
        let frame = self.frame;
        let (sps, pps) = (&frame.picture.sps, &frame.picture.pps);
        let b = s.kind == 1;
        let lists = 1 + usize::from(b);
        // Direkt eller 16x16: då räcker de närmaste grannarna.
        let large = if b { kind <= 3 } else { kind == 0 };
        if large {
            self.fill_corners(canvas, lists);
        } else {
            self.fill_motion(canvas, lists);
        }
        if S::CABAC && !(b && kind == 0) {
            self.fill_mvd(lists);
        }
        // Ett fält i en helbild väljer bland dubbelt så många.
        let double = u32::from(self.cur.at.field);
        let count = [s.count[0] << double, s.count[1] << double];
        // Platserna i en lista där det står en bild som finns.
        let usable = |list: usize| -> u32 {
            let found = |index: u32| s.lists[list].get((index >> double) as usize).is_some_and(|entry| !entry.missing);
            (0..count[list].min(32)).filter(|&index| found(index)).fold(0, |mask, index| mask | 1 << index)
        };
        // 8x8-block där ref_idx är över 0, och över 1, per lista.
        let mut over = [[0u8; 2]; 2];
        let note = |over: &mut [[u8; 2]; 2], list: usize, mask: u8, value: u32| {
            if value > 0 {
                over[list][0] |= mask;
            }
            if value > 1 {
                over[list][1] |= mask;
            }
        };
        self.cur.direct = 0;
        self.cur.sub = [0; 4];
        let mut whole_direct = false;
        let mut no_small = true;
        if b && kind == 0 {
            self.cur.flags |= DIRECT;
            whole_direct = true;
            self.direct_whole(s, canvas);
            self.seen.counts[seen::B_DIRECT] += 1;
        } else if kind < if b { 22 } else { 3 } {
            let (shape, modes) = match (b, kind) {
                (false, 0) => (0, [1, 0]),
                (false, kind) => (kind as u8, [1, 1]),
                (true, 1..=3) => (0, [kind as u8, 0]),
                (true, kind) => (if kind & 1 == 0 { 1 } else { 2 }, B_PAIRS[(kind as usize - 4) / 2]),
            };
            self.cur.shape = shape;
            let parts: &[(usize, usize, usize, usize)] = match shape {
                0 => &[(0, 0, 4, 4)],
                1 => &[(0, 0, 4, 2), (0, 2, 4, 2)],
                _ => &[(0, 0, 2, 4), (2, 0, 2, 4)],
            };
            // 8x8-blocken som varje del täcker.
            let masks: [u8; 2] = match shape {
                0 => [15, 0],
                1 => [3, 12],
                _ => [5, 10],
            };
            let mut refs = [[UNUSED; 2]; 2];
            for list in 0..lists {
                for (part, &(bx, by, _, _)) in parts.iter().enumerate() {
                    if modes[part] >> list & 1 == 0 {
                        continue;
                    }
                    if S::WRITES {
                        src.hint(Hint::Refs(usable(list)));
                    }
                    let value = if count[list] > 1 { src.ref_idx(self.ref_inc(list, bx / 2, by / 2, over[list][0]), count[list])? } else { 0 };
                    refs[list][part] = value as i8;
                    note(&mut over, list, masks[part], value);
                }
            }
            for list in 0..lists {
                if shape == 0 {
                    let rf = refs[list][0];
                    let (mut mv, mut mvd) = ([0; 2], [0; 2]);
                    if rf >= 0 {
                        let predicted = self.predict(list, 0, 0, 4, rf, Rule::Median);
                        (mv, mvd) = self.vector(src, list, 0, 0, predicted)?;
                    }
                    self.set_whole(list, mv, rf);
                    self.motion.mvd[list][cell(0, 0)] = mvd;
                    continue;
                }
                for (part, &place) in parts.iter().enumerate() {
                    let rf = refs[list][part];
                    if rf < 0 {
                        self.set_cells(list, place, [0; 2], UNUSED, [0; 2]);
                        continue;
                    }
                    let rule = match (shape, part) {
                        (1, 0) => Rule::Above,
                        (1, 1) | (2, 0) => Rule::Left,
                        _ => Rule::Right,
                    };
                    let predicted = self.predict(list, place.0, place.1, place.2, rf, rule);
                    let (mv, mvd) = self.vector(src, list, place.0, place.1, predicted)?;
                    self.set_cells(list, place, mv, rf, mvd);
                }
            }
            let at = if b { [seen::B_16X16, seen::B_16X8, seen::B_8X16] } else { [seen::P_16X16, seen::P_16X8, seen::P_8X16] };
            self.seen.counts[at[usize::from(shape)]] += 1;
            if modes.contains(&3) {
                self.seen.counts[seen::BI] += 1;
            }
        } else {
            self.cur.shape = 3;
            let mut modes = [1u8; 4];
            let mut direct = 0u8;
            for block in 0..4 {
                let value = src.sub_type(b)? as usize;
                if b {
                    (modes[block], self.cur.sub[block]) = (B_SUB_MODE[value], B_SUB_SHAPE[value]);
                    if value == 0 {
                        direct |= 1 << block;
                        no_small &= sps.direct_8x8_inference;
                    }
                } else {
                    self.cur.sub[block] = value as u8;
                }
                no_small &= self.cur.sub[block] == 0;
                let at = [seen::SUB_8X4, seen::SUB_4X8, seen::SUB_4X4];
                if self.cur.sub[block] > 0 {
                    self.seen.counts[at[usize::from(self.cur.sub[block]) - 1]] += 1;
                }
            }
            if direct != 0 {
                self.direct(s, canvas, direct);
                self.seen.counts[seen::SUB_DIRECT] += 1;
            }
            let mut refs = [[UNUSED; 4]; 2];
            for list in 0..lists {
                for block in 0..4 {
                    if modes[block] >> list & 1 == 0 {
                        continue;
                    }
                    if S::WRITES {
                        src.hint(Hint::Refs(usable(list)));
                    }
                    // P_8x8ref0 har alltid index noll.
                    let value = if count[list] > 1 && (b || kind != 4) {
                        src.ref_idx(self.ref_inc(list, block % 2, block / 2, over[list][0]), count[list])?
                    } else {
                        0
                    };
                    refs[list][block] = value as i8;
                    note(&mut over, list, 1 << block, value);
                }
            }
            for list in 0..lists {
                self.clear_cells(list);
            }
            for list in 0..lists {
                for block in 0..4 {
                    let (bx, by) = (2 * (block % 2), 2 * (block / 2));
                    if direct >> block & 1 != 0 {
                        // Direkta block syns för dem som kommer efter.
                        let rf = self.direct_rf[list][block];
                        for y in by..by + 2 {
                            for x in bx..bx + 2 {
                                let at = cell(x, y);
                                self.motion.rf[list][at] = rf;
                                self.motion.mv[list][at] = self.direct_mv[list][y * 4 + x];
                            }
                        }
                        continue;
                    }
                    let rf = refs[list][block];
                    if rf < 0 {
                        self.set_cells(list, (bx, by, 2, 2), [0; 2], UNUSED, [0; 2]);
                        continue;
                    }
                    for &(ox, oy, w, h) in PIECES[usize::from(self.cur.sub[block])] {
                        let predicted = self.predict(list, bx + ox, by + oy, w, rf, Rule::Median);
                        let (mv, mvd) = self.vector(src, list, bx + ox, by + oy, predicted)?;
                        self.set_cells(list, (bx + ox, by + oy, w, h), mv, rf, mvd);
                    }
                }
            }
            if direct != 0 {
                let fine = !sps.direct_8x8_inference;
                for block in 0..4 {
                    if direct >> block & 1 != 0 {
                        self.cur.sub[block] = if fine { 3 } else { 0 };
                    }
                }
                self.cur.direct = direct;
            }
            if modes.contains(&3) {
                self.seen.counts[seen::BI] += 1;
            }
            self.seen.counts[if b { seen::B_8X8 } else { seen::P_8X8 }] += 1;
        }
        if over[0][0] | over[1][0] != 0 {
            self.seen.counts[seen::MULTI_REF] += 1;
        }
        self.cur.refs = [over[0][0] | over[0][1] << 4, over[1][0] | over[1][1] << 4];
        self.cur.chroma_mode = 0;
        let ctx = self.cbp_ctx();
        self.cur.cbp = src.cbp(false, frame.geometry.sparse(), &ctx)?;
        if self.cur.cbp & 15 != 0
            && pps.transform_8x8_mode
            && no_small
            && (!whole_direct || sps.direct_8x8_inference)
            && src.transform8(self.transform8_inc())?
        {
            self.cur.flags |= T8;
            self.seen.counts[seen::T8X8] += 1;
        }
        if self.cur.cbp != 0 {
            self.qp_delta(src)?;
            self.residual(src)?;
        } else {
            self.last_dqp = false;
            self.no_residual();
        }
        self.reconstruct_inter(s, canvas);
        self.store(s, canvas, self.qp);
        Ok(())
    }

    /// Bilden som direkt förutsägelse lutar sig mot: den första i lista 1.
    fn col_picture<'b>(&'b self, s: &SliceCtx, canvas: &'b Canvas<P>, index: usize) -> Option<ColPicture<'b>> {
        let entry = s.lists[1].first()?;
        let reference = self.frame.references.get(usize::from(entry.frame))?;
        if reference.own {
            // Vårt eget första fält: delvis fryst, delvis i våra händer.
            return Some(ColPicture { frozen: self.own.info(), live: Some((&*canvas.info.data, canvas.info.start)), layout: Layout::Fields });
        }
        let surface = reference.surface.as_ref()?;
        if reference.mbs.get() <= index {
            let progress = surface.wait_mb(index);
            reference.mbs.set(if progress.done { usize::MAX } else { progress.mbs });
            reference.layout.set(progress.layout);
        }
        reference.used.set(true);
        Some(ColPicture { frozen: surface.info(), live: None, layout: reference.layout.get() })
    }

    /// Makroblocket på samma plats, när det är av samma slag som vårt: då är
    /// blocken våra egna. `col` svarar i de andra fallen.
    #[inline]
    fn same_place<'b>(&'b self, s: &SliceCtx, canvas: &'b Canvas<P>) -> Option<&'b MbInfo> {
        let at = &self.cur.at;
        let mbw = self.frame.mbw;
        // Paret, eller raden ur vart fält.
        let row = (at.index as u32 / mbw as u32) as usize;
        let pair = (row & !1) * mbw + at.x;
        let picture = self.col_picture(s, canvas, pair + mbw)?;
        let index = match picture.layout {
            Layout::Frame if !at.interlaced => at.index,
            Layout::Mbaff if self.frame.mbaff => {
                let asked = if at.interlaced { pair } else { at.index };
                if (picture.mb(asked)?.flags & surface::FIELD != 0) != at.interlaced {
                    return None;
                }
                at.index
            }
            // Fältet som listan pekar ut, eller i en helbild det egna.
            Layout::Fields if self.frame.field.is_some() => pair + if s.lists[1][0].part == 2 { mbw } else { 0 },
            Layout::Fields if at.interlaced => at.index,
            _ => return None,
        };
        let info = picture.mb(index)?;
        // De nästa på raden läses strax, och ligger i kallt minne.
        let next = std::ptr::from_ref(info).wrapping_add(3).cast::<u8>();
        for line in 0..3 {
            lanes::fetch(next.wrapping_add(64 * line));
        }
        Some(info)
    }

    /// Blocket på samma plats för 4x4-blocket i (`bx`, `by`), och hur
    /// höjden ska räknas om: 0 för som den är, 1 från helbild till fält
    /// och 2 från fält till helbild (tabell 8-6 och 8-8).
    fn col(&self, s: &SliceCtx, canvas: &Canvas<P>, bx: usize, by: usize) -> (Col, u8) {
        let nothing = (Col { mv: [0; 2], rf: -1, key: surface::NO_REF }, 0);
        let frame = self.frame;
        let at = &self.cur.at;
        let mbw = frame.mbw;
        let (x_col, y_col) = (4 * bx, 4 * by);
        // Raden bland ytans makroblock: paret eller fältraden gånger två.
        let row = at.index / mbw;
        // Det sista makroblocket vi kan behöva i den andra bilden.
        let Some(picture) = self.col_picture(s, canvas, (row | 1) * mbw + at.x) else { return nothing };
        let entry = s.lists[1][0];
        let reference = &frame.references[usize::from(entry.frame)];
        let flag = |row: usize| picture.mb(row * mbw + at.x).is_some_and(|info| info.flags & surface::FIELD != 0);
        let (row, y, scale) = if at.interlaced {
            let pair = row & !1;
            let col_field = match picture.layout {
                Layout::Fields => true,
                Layout::Frame => false,
                Layout::Mbaff => flag(pair),
            };
            if col_field {
                // Samma fält som vi, utom när listan pekar ut ett fält.
                let parity = if frame.field.is_some() && picture.layout == Layout::Fields { usize::from(entry.part == 2) } else { usize::from(at.parity) };
                (pair + parity, y_col, 0)
            } else {
                (pair + y_col / 8, (2 * y_col) % 16, 1)
            }
        } else {
            let col_field = match picture.layout {
                Layout::Fields => true,
                Layout::Frame => false,
                Layout::Mbaff => flag(row),
            };
            if col_field {
                // Det fält som ligger närmast i tid (8-175 och 8-176).
                let current = frame.poc[2];
                let nearer = (reference.poc[0].wrapping_sub(current)).unsigned_abs() < (reference.poc[1].wrapping_sub(current)).unsigned_abs();
                ((row & !1) + usize::from(!nearer), 8 * (row % 2) + 4 * (y_col / 8), 2)
            } else {
                (row, y_col, 0)
            }
        };
        let Some(info) = picture.mb(row * mbw + at.x) else { return nothing };
        if info.flags & surface::INTRA != 0 {
            return (nothing.0, scale);
        }
        let (block, part) = ((y / 4) * 4 + x_col / 4, (y / 8) * 2 + x_col / 8);
        let list = usize::from(info.ref_idx[0][part] < 0);
        (Col { mv: info.mv[list][block], rf: info.ref_idx[list][part], key: info.ref_key[list][part] }, scale)
    }

    /// Direkt förutsägelse för 8x8-blocken i `mask` (8.4.1.2). Grannarnas
    /// rörelse ska redan ligga i ramen.
    fn direct(&mut self, s: &SliceCtx, canvas: &Canvas<P>, mask: u8) {
        let inference = self.frame.picture.sps.direct_8x8_inference;
        self.seen.counts[if s.direct_spatial { seen::SPATIAL } else { seen::TEMPORAL }] += 1;
        if s.direct_spatial {
            let (rf, mv) = self.spatial();
            let wanted = spatial_asks(s, rf, mv);
            let simple = if wanted && inference { self.same_place(s, canvas) } else { None };
            if let Some(info) = simple {
                let still = still_blocks(info);
                for list in 0..2 {
                    for block in 0..4 {
                        if mask >> block & 1 == 0 {
                            continue;
                        }
                        self.direct_rf[list][block] = rf[list];
                        let mv = if rf[list] < 0 || (rf[list] == 0 && still >> block & 1 != 0) { [0; 2] } else { mv[list] };
                        let first = [0, 2, 8, 10][block];
                        self.direct_mv[list][first..first + 2].fill(mv);
                        self.direct_mv[list][first + 4..first + 6].fill(mv);
                    }
                }
                return;
            }
            for block in 0..4 {
                if mask >> block & 1 == 0 {
                    continue;
                }
                let (bx, by) = (2 * (block % 2), 2 * (block / 2));
                self.direct_rf[0][block] = rf[0];
                self.direct_rf[1][block] = rf[1];
                let mut still = false;
                for part in 0..4 {
                    let (x, y) = (bx + part % 2, by + part / 2);
                    // Med direct_8x8_inference frågar alla fyra hörnet.
                    if wanted && (part == 0 || !inference) {
                        let (cx, cy) = if inference { (3 * (block % 2), 3 * (block / 2)) } else { (x, y) };
                        let (col, _) = self.col(s, canvas, cx, cy);
                        still = quiet(col.rf, col.mv);
                    }
                    for list in 0..2 {
                        self.direct_mv[list][y * 4 + x] = if rf[list] < 0 || (rf[list] == 0 && still) { [0; 2] } else { mv[list] };
                    }
                }
            }
            return;
        }
        for block in 0..4 {
            if mask >> block & 1 == 0 {
                continue;
            }
            let (bx, by) = (2 * (block % 2), 2 * (block / 2));
            if inference {
                // Alla fyra frågar hörnet.
                let (rf, _, mv) = self.temporal(s, canvas, 3 * (block % 2), 3 * (block / 2));
                for list in 0..2 {
                    let mv = mv[list].map(|v| v as i16);
                    self.direct_mv[list][4 * by + bx..][..2].fill(mv);
                    self.direct_mv[list][4 * by + bx + 4..][..2].fill(mv);
                    self.direct_rf[list][block] = if list == 0 { rf } else { 0 };
                }
                continue;
            }
            for part in 0..4 {
                let (x, y) = (bx + part % 2, by + part / 2);
                let (rf, _, mv) = self.temporal(s, canvas, x, y);
                self.direct_mv[0][y * 4 + x] = mv[0].map(|v| v as i16);
                self.direct_mv[1][y * 4 + x] = mv[1].map(|v| v as i16);
                if part == 0 {
                    self.direct_rf[0][block] = rf;
                    self.direct_rf[1][block] = 0;
                }
            }
        }
    }

    /// Direkt förutsägelse i tiden (8.4.1.2.3) ur blocket vid (cx, cy) i
    /// bilden på samma plats: platsen i lista 0, om bilden stod där, och
    /// de två vektorerna, delade efter avstånden i bildordning.
    fn temporal(&self, s: &SliceCtx, canvas: &Canvas<P>, cx: usize, cy: usize) -> (i8, bool, [[i32; 2]; 2]) {
        let at = &self.cur.at;
        let way = if at.field { 1 + usize::from(at.bottom) } else { 0 };
        let (col, scale) = self.col(s, canvas, cx, cy);
        let mut mv_col = col.mv.map(i32::from);
        match scale {
            1 => mv_col[1] /= 2,
            2 => mv_col[1] *= 2,
            _ => {}
        }
        let found = if col.rf < 0 { Some(0) } else { self.col_index(s, &col, scale) };
        let rf = found.unwrap_or(0);
        let factor = s.scale[way][usize::from(rf as u8).min(super::picture::LIST - 1)];
        let mv = if factor == UNSCALED {
            [mv_col, [0; 2]]
        } else {
            let mv0 = mv_col.map(|v| (factor * v + 128) >> 8);
            [mv0, [mv0[0] - mv_col[0], mv0[1] - mv_col[1]]]
        };
        (rf, found.is_some(), mv)
    }

    /// Går direkt förutsägelse i tiden att använda här? Bilden som
    /// blocket på samma plats pekade på ska stå i vår lista 0, och
    /// vektorerna får inte bli längre än bilaga A tillåter.
    pub(super) fn direct_fits(&self, s: &SliceCtx, canvas: &Canvas<P>) -> bool {
        let inference = self.frame.picture.sps.direct_8x8_inference;
        let limits = [self.reach(false), self.reach(true)];
        (0..16).all(|block| {
            let (x, y) = (block % 4, block / 4);
            let (cx, cy) = if inference { (3 * (x / 2), 3 * (y / 2)) } else { (x, y) };
            let (_, found, mv) = self.temporal(s, canvas, cx, cy);
            found && mv.iter().all(|mv| (0..2).all(|i| (-limits[i]..limits[i]).contains(&mv[i])))
        })
    }

    /// MapColToList0: platsen i vår lista 0 för den bild som blocket på
    /// samma plats pekade på, eller `None` om bilden inte står där.
    fn col_index(&self, s: &SliceCtx, col: &Col, scale: u8) -> Option<i8> {
        let frame = self.frame;
        let (id, part) = (col.key >> 2, (col.key & 3) as usize);
        let found = frame.references.iter().position(|r| r.id & 0x3fff_ffff == id)?;
        let at = &self.cur.at;
        let index = if at.field {
            // Ett fält i en helbild: listan är helbildernas, två fält var.
            let whole = i32::from(s.map[found]);
            match scale {
                0 if part != 0 => (whole << 1) + i32::from((part == 2) != at.parity),
                _ => whole << 1,
            }
        } else if frame.field.is_some() {
            let parity = if scale == 0 && part != 0 { part - 1 } else { usize::from(at.parity) };
            i32::from(s.field_map[found][parity])
        } else {
            i32::from(s.map[found])
        };
        if index < 0 { None } else { Some(index as i8) }
    }
}
