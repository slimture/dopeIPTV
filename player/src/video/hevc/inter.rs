//! The motion for a prediction block (ITU-T H.265, 8.5.3.2): merging
//! with neighbors, prediction of the motion vector and motion from another picture.
use super::bits::{Fault, Res};
use super::ctu::{CU_INTRA, Dec, MvField, PART_2NXN, PART_2NXND, PART_2NXNU, PART_NLX2N, PART_NRX2N, PART_NX2N, PuSyntax};
use super::frame::Pixel;
use super::step::{self, Step};
use super::slice::{MAX_REFS, SliceType};

/// The slice's reference lists, looked up once.
#[derive(Clone, Copy, Default)]
pub(super) struct SliceRefs {
    /// Number of positions in each list.
    pub count: [usize; 2],
    /// The position in `Picture::refs` for each position in the list.
    pub pic: [[u8; MAX_REFS]; 2],
    pub poc: [[i32; MAX_REFS]; 2],
    pub long: [[bool; MAX_REFS]; 2],
    pub no_backward: bool,
    /// ColPic as a position in `Picture::refs` (8.3.5).
    pub col: Option<usize>,
    /// The weights in the slice header apply (8.5.3.3.4.1).
    pub weighted: bool,
}

/// Table 8-7: l0CandIdx and l1CandIdx.
static COMBINED: [(usize, usize); 12] = [(0, 1), (1, 0), (0, 2), (2, 0), (1, 2), (2, 1), (0, 3), (3, 0), (1, 3), (3, 1), (2, 3), (3, 2)];

/// (8-179) to (8-183): the vector scaled by the distance in picture order count.
fn scale(mv: [i16; 2], td: i32, tb: i32) -> [i16; 2] {
    let (td, tb) = (td.clamp(-128, 127), tb.clamp(-128, 127));
    if td == 0 {
        return mv;
    }
    let tx = (16384 + (td.abs() >> 1)) / td;
    let factor = ((tb * tx + 32) >> 6).clamp(-4096, 4095);
    mv.map(|part| {
        let product = factor * i32::from(part);
        (product.signum() * ((product.abs() + 127) >> 8)).clamp(-32768, 32767) as i16
    })
}

/// A prediction block and the coding block it lies in.
#[derive(Clone, Copy)]
struct Pb {
    x_cb: usize,
    y_cb: usize,
    n_cb: usize,
    x: usize,
    y: usize,
    w: usize,
    h: usize,
    part: usize,
}

impl<P: Pixel> Dec<'_, P> {
    /// 8.3.5 and what decoding looks up from the lists.
    pub(super) fn prepare_slice(&mut self) -> Res<()> {
        let mut refs = SliceRefs::default();
        let header = self.header;
        if header.slice_type == SliceType::I {
            self.slice_refs = refs;
            return Ok(());
        }
        let lists = &self.pic.slices[self.segment].ref_lists;
        let wanted = if header.slice_type == SliceType::B { 2 } else { 1 };
        refs.no_backward = true;
        for list in 0..wanted {
            let entries = &lists[list];
            if entries.is_empty() || entries.len() > MAX_REFS || entries.len() != usize::from(header.num_ref_idx_active[list]) {
                return Err(Fault::Invalid("the reference list"));
            }
            refs.count[list] = entries.len();
            for (i, &entry) in entries.iter().enumerate() {
                let reference = self.pic.refs.get(usize::from(entry)).ok_or(Fault::Invalid("the reference list"))?;
                refs.pic[list][i] = entry;
                refs.poc[list][i] = reference.poc;
                refs.long[list][i] = reference.long_term;
                refs.no_backward &= reference.poc <= self.pic.poc;
            }
        }
        if header.temporal_mvp_enabled {
            let list = usize::from(header.slice_type == SliceType::B && !header.collocated_from_l0);
            let index = usize::from(header.collocated_ref_idx);
            if index >= refs.count[list] {
                return Err(Fault::Invalid("collocated_ref_idx"));
            }
            refs.col = Some(usize::from(refs.pic[list][index]));
        }
        refs.weighted = header.weights.is_some()
            && if header.slice_type == SliceType::P { self.pps.weighted_pred } else { self.pps.weighted_bipred };
        self.slice_refs = refs;
        Ok(())
    }

    #[inline]
    fn motion_at(&self, x: usize, y: usize) -> MvField {
        self.info.mvf[self.info.motion_row(y >> 2) + (x >> 2)]
    }

    /// 6.4.2: can motion be fetched from the neighbor at ( xn, yn )?
    fn pb_available(&self, pb: &Pb, xn: isize, yn: isize) -> bool {
        let inside = |v: isize, from: usize| v >= from as isize && v < (from + pb.n_cb) as isize;
        let available = if inside(xn, pb.x_cb) && inside(yn, pb.y_cb) {
            // Same coding block: only parts that are already decoded.
            !(pb.w << 1 == pb.n_cb
                && pb.h << 1 == pb.n_cb
                && pb.part == 1
                && (pb.y_cb + pb.h) as isize <= yn
                && (pb.x_cb + pb.w) as isize > xn)
        } else {
            self.available(pb.x, pb.y, xn, yn)
        };
        available && self.cu_at(xn as usize, yn as usize) & CU_INTRA == 0
    }

    /// 8.5.3.2.8 and 8.5.3.2.9: the motion at the same position in ColPic.
    fn temporal(&self, pb: &Pb, list: usize, ref_idx: usize) -> Option<[i16; 2]> {
        let refs = &self.slice_refs;
        let col = &self.refs[refs.col?];
        let col_poc = self.pic.refs[refs.col?].poc;
        let (target_poc, target_long) = (refs.poc[list][ref_idx], refs.long[list][ref_idx]);
        let fetch = |x: usize, y: usize| {
            col.frame.wait(((y | 15) + 1).min(self.height));
            let stored = col.frame.col((y >> 4) * col.frame.col_width + (x >> 4));
            if stored.flags & 3 == 0 {
                return None;
            }
            let from = match stored.flags & 3 {
                1 => 0,
                2 => 1,
                _ if refs.no_backward => list,
                _ => usize::from(self.header.collocated_from_l0),
            };
            if (stored.flags >> (2 + from) & 1 != 0) != target_long {
                return None;
            }
            let (col_diff, curr_diff) = (col_poc.wrapping_sub(stored.poc[from]), self.pic.poc.wrapping_sub(target_poc));
            Some(if target_long || col_diff == curr_diff { stored.mv[from] } else { scale(stored.mv[from], col_diff, curr_diff) })
        };
        let (x_br, y_br) = (pb.x + pb.w, pb.y + pb.h);
        let mut found = None;
        if pb.y >> self.log2_ctb == y_br >> self.log2_ctb && y_br < self.height && x_br < self.width {
            found = fetch(x_br, y_br);
        }
        found.or_else(|| fetch(pb.x + (pb.w >> 1), pb.y + (pb.h >> 1)))
    }

    /// 8.5.3.2.2 to 8.5.3.2.5: the candidate at position `merge_idx`.
    fn merge(&self, mut pb: Pb, merge_idx: usize) -> MvField {
        let refs = &self.slice_refs;
        let level = usize::from(self.pps.log2_parallel_merge_level);
        let (orig_w, orig_h) = (pb.w, pb.h);
        let part_mode = self.cu.part;
        let mut second = pb.part == 1;
        if level > 2 && pb.n_cb == 8 {
            pb = Pb { x: pb.x_cb, y: pb.y_cb, w: 8, h: 8, part: 0, ..pb };
            second = false;
        }
        let (x, y, w, h) = (pb.x as isize, pb.y as isize, pb.w as isize, pb.h as isize);
        let usable = |xn: isize, yn: isize| {
            self.pb_available(&pb, xn, yn) && !(pb.x >> level == xn as usize >> level && pb.y >> level == yn as usize >> level)
        };
        let motion = |xn: isize, yn: isize| self.motion_at(xn as usize, yn as usize);
        let same = |a: &MvField, b: &MvField| a.mv == b.mv && a.ref_idx == b.ref_idx;
        let bi = self.header.slice_type == SliceType::B;
        let most = usize::from(self.header.max_num_merge_cand).max(1);
        let mut list = [MvField::default(); 6];
        let mut count = 0;

        let a1 = (x - 1, y + h - 1);
        let b1 = (x + w - 1, y - 1);
        let available_a1 = usable(a1.0, a1.1) && !(second && matches!(part_mode, PART_NX2N | PART_NLX2N | PART_NRX2N));
        let motion_a1 = if available_a1 { motion(a1.0, a1.1) } else { MvField::default() };
        if available_a1 {
            list[count] = motion_a1;
            count += 1;
        }
        let available_b1 = usable(b1.0, b1.1) && !(second && matches!(part_mode, PART_2NXN | PART_2NXNU | PART_2NXND));
        let motion_b1 = if available_b1 { motion(b1.0, b1.1) } else { MvField::default() };
        if available_b1 && !(available_a1 && same(&motion_a1, &motion_b1)) {
            list[count] = motion_b1;
            count += 1;
        }
        if count <= merge_idx {
            let b0 = (x + w, y - 1);
            if usable(b0.0, b0.1) {
                let candidate = motion(b0.0, b0.1);
                if !(available_b1 && same(&motion_b1, &candidate)) {
                    list[count] = candidate;
                    count += 1;
                }
            }
        }
        if count <= merge_idx {
            let a0 = (x - 1, y + h);
            if usable(a0.0, a0.1) {
                let candidate = motion(a0.0, a0.1);
                if !(available_a1 && same(&motion_a1, &candidate)) {
                    list[count] = candidate;
                    count += 1;
                }
            }
        }
        if count <= merge_idx && count < 4 && usable(x - 1, y - 1) {
            let candidate = motion(x - 1, y - 1);
            if !(available_a1 && same(&motion_a1, &candidate)) && !(available_b1 && same(&motion_b1, &candidate)) {
                list[count] = candidate;
                count += 1;
            }
        }
        if count <= merge_idx && self.header.temporal_mvp_enabled {
            let mut candidate = MvField::default();
            for l in 0..if bi { 2 } else { 1 } {
                if let Some(mv) = self.temporal(&pb, l, 0) {
                    candidate.mv[l] = mv;
                    candidate.ref_idx[l] = 0;
                    candidate.pic[l] = refs.pic[l][0];
                }
            }
            if candidate.ref_idx != [-1; 2] {
                list[count] = candidate;
                count += 1;
            }
        }
        // 8.5.3.2.4: two candidates are combined into one with two lists.
        if count <= merge_idx && bi && count > 1 && count < most {
            let original = count;
            for &(first, last) in &COMBINED[..original * (original - 1)] {
                let (l0, l1) = (list[first], list[last]);
                if l0.ref_idx[0] >= 0
                    && l1.ref_idx[1] >= 0
                    && (refs.poc[0][l0.ref_idx[0] as usize] != refs.poc[1][l1.ref_idx[1] as usize] || l0.mv[0] != l1.mv[1])
                {
                    list[count] =
                        MvField { mv: [l0.mv[0], l1.mv[1]], ref_idx: [l0.ref_idx[0], l1.ref_idx[1]], pic: [l0.pic[0], l1.pic[1]] };
                    count += 1;
                    if count == most || count > merge_idx {
                        break;
                    }
                }
            }
        }
        let mut chosen = if count > merge_idx {
            list[merge_idx]
        } else {
            // 8.5.3.2.5: zero vectors to a picture each.
            let total = if bi { refs.count[0].min(refs.count[1]) } else { refs.count[0] };
            let zero = merge_idx - count;
            let index = if zero < total { zero } else { 0 };
            let mut candidate = MvField { ref_idx: [index as i8, -1], pic: [refs.pic[0][index], 255], ..MvField::default() };
            if bi {
                candidate.ref_idx[1] = index as i8;
                candidate.pic[1] = refs.pic[1][index];
            }
            candidate
        };
        if chosen.ref_idx[0] >= 0 && chosen.ref_idx[1] >= 0 && orig_w + orig_h == 12 {
            (chosen.mv[1], chosen.ref_idx[1], chosen.pic[1]) = ([0; 2], -1, 255);
        }
        chosen
    }

    /// 8.5.3.2.6 and 8.5.3.2.7: the prediction of the vector for one list.
    fn predict_mv(&self, pb: &Pb, list: usize, ref_idx: usize, second: bool) -> [i16; 2] {
        let refs = &self.slice_refs;
        let (target_poc, target_long) = (refs.poc[list][ref_idx], refs.long[list][ref_idx]);
        let poc_of = |pic: u8| self.pic.refs[usize::from(pic)].poc;
        let long_of = |pic: u8| self.pic.refs[usize::from(pic)].long_term;
        // Same picture: the vector as it is, from its own list first.
        let exact = |n: &MvField| {
            [list, 1 - list].into_iter().find(|&l| n.ref_idx[l] >= 0 && poc_of(n.pic[l]) == target_poc).map(|l| n.mv[l])
        };
        // Another picture of the same kind: the vector scaled by the distance.
        let scaled = |n: &MvField| {
            let l = [list, 1 - list].into_iter().find(|&l| n.ref_idx[l] >= 0 && long_of(n.pic[l]) == target_long)?;
            let poc = poc_of(n.pic[l]);
            Some(if poc != target_poc && !target_long {
                scale(n.mv[l], self.pic.poc.wrapping_sub(poc), self.pic.poc.wrapping_sub(target_poc))
            } else {
                n.mv[l]
            })
        };
        let (x, y, w, h) = (pb.x as isize, pb.y as isize, pb.w as isize, pb.h as isize);
        let neighbour = |xn: isize, yn: isize| self.pb_available(pb, xn, yn).then(|| self.motion_at(xn as usize, yn as usize));

        let left = [neighbour(x - 1, y + h), neighbour(x - 1, y + h - 1)];
        let is_scaled = left.iter().any(Option::is_some);
        let mut a = left.iter().flatten().find_map(exact);
        if a.is_none() {
            a = left.iter().flatten().find_map(scaled);
        }
        let above = [neighbour(x + w, y - 1), neighbour(x + w - 1, y - 1), neighbour(x - 1, y - 1)];
        let mut b = above.iter().flatten().find_map(exact);
        if !is_scaled {
            if b.is_some() {
                a = b;
            }
            b = above.iter().flatten().find_map(scaled);
        }
        let mut candidates = [[0i16; 2]; 2];
        let mut count = 0;
        if let Some(a) = a {
            candidates[count] = a;
            count += 1;
        }
        if let Some(b) = b.filter(|&b| a != Some(b)) {
            candidates[count] = b;
            count += 1;
        }
        let wanted = usize::from(second);
        if count <= wanted
            && count < 2
            && let Some(col) = self.temporal(pb, list, ref_idx)
        {
            candidates[count] = col;
        }
        candidates[wanted]
    }

    /// The motion for a prediction block, and the prediction from it.
    #[allow(clippy::too_many_arguments)]
    pub(super) fn inter_pu(&mut self, x: usize, y: usize, w: usize, h: usize, part: usize, pu: &PuSyntax) -> Res<()> {
        let _step = step::enter(Step::Vectors);
        if self.slice_refs.count[0] == 0 {
            return Err(Fault::Invalid("no picture to build on"));
        }
        let cu = self.cu;
        let pb = Pb { x_cb: cu.x, y_cb: cu.y, n_cb: 1 << cu.log2, x, y, w, h, part };
        let motion = if pu.merge {
            self.merge(pb, pu.merge_idx)
        } else {
            let mut motion = MvField::default();
            for list in 0..2 {
                if pu.lists & 1 << list == 0 {
                    continue;
                }
                let ref_idx = pu.ref_idx[list];
                if ref_idx >= self.slice_refs.count[list] {
                    return Err(Fault::Invalid("ref_idx"));
                }
                let predicted = self.predict_mv(&pb, list, ref_idx, pu.mvp[list]);
                // (8-94) to (8-97): the sum wraps around at 16 bits.
                motion.mv[list] = [0, 1].map(|i| (i32::from(predicted[i]) + pu.mvd[list][i]) as i16);
                motion.ref_idx[list] = ref_idx as i8;
                motion.pic[list] = self.slice_refs.pic[list][ref_idx];
            }
            motion
        };
        let first = self.info.motion_row(y >> 2) + (x >> 2);
        Self::fill_motion(&mut self.info.mvf, self.info.w4, first, w, h, motion);
        self.predict(x, y, w, h, &motion);
        Ok(())
    }

    /// `first` is the top left square. A coding block never goes past its CTU row, so the rows below
    /// follow in `field`.
    fn fill_motion(field: &mut [MvField], stride: usize, first: usize, w: usize, h: usize, value: MvField) {
        let count = w >> 2;
        field[first..first + count].fill(value);
        for row in 1..h >> 2 {
            let at = first + row * stride;
            if count > 2 {
                // Copying whole rows is faster than writing them separately.
                field.copy_within(first..first + count, at);
            } else {
                field[at..at + count].fill(value);
            }
        }
    }
}
