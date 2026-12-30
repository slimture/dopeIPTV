//! The decoded picture buffer: picture order count (ITU-T H.264, 8.2.1), reference lists (8.2.4),
//! marking of references (8.2.5) and the order the pictures are shown in (C.4).
use std::cmp::Reverse;
use std::collections::VecDeque;
use std::ops::Range;

use super::picture::{Event, Mark, RefField, RefFrame, RefPic, Shown, Structure, Trust};
use super::slice::{Marking, Mmco, Modification, SliceHeader, SliceType};
use super::sps::Sps;

#[derive(Clone, Copy)]
struct Field {
    decoded: bool,
    poc: i32,
    mark: Mark,
    trust: Trust,
    cover: u32,
}

const NO_FIELD: Field = Field { decoded: false, poc: 0, mark: Mark::Unused, trust: Trust::Broken, cover: 0 };

/// A frame or a field pair in memory.
struct Frame {
    id: u32,
    frame_num: u32,
    /// FrameNumWrap.
    wrap: i32,
    long_idx: u32,
    /// The top and bottom field.
    fields: [Field; 2],
    non_existing: bool,
    /// Was in memory before the marker set by `fence`.
    old: bool,
    /// How many losses there had been when the picture was decoded.
    epoch: u32,
    /// Is to be shown but has not been shown yet.
    waiting: bool,
    shown: Option<Shown>,
}

impl Frame {
    fn any(&self, mark: Mark) -> bool {
        self.fields.iter().any(|f| f.mark == mark)
    }

    fn both(&self, mark: Mark) -> bool {
        self.fields.iter().all(|f| f.mark == mark)
    }

    fn referenced(&self) -> bool {
        !self.both(Mark::Unused)
    }

    fn unmark(&mut self) {
        self.fields.iter_mut().for_each(|f| f.mark = Mark::Unused);
    }

    /// PicOrderCnt for the fields that exist.
    fn poc(&self) -> i32 {
        self.fields.iter().filter(|f| f.decoded).map(|f| f.poc).min().unwrap_or(0)
    }
}

/// The picture being decoded right now.
struct Current {
    /// Position in `frames`.
    index: usize,
    /// `None` for a frame, otherwise 0 for the top and 1 for the bottom field.
    parity: Option<usize>,
    second: bool,
    reference: bool,
    /// The picture has memory_management_control_operation 5.
    reset: bool,
    frame_num: u32,
    poc: [i32; 2],
    poc_msb: i32,
    frame_num_offset: i32,
    /// Where each picture in `frames` is in `Begun::refs`.
    ref_index: Vec<Option<u8>>,
    /// The lists are built as if memory had been empty at the marker (`fence`).
    fresh: bool,
}

impl Current {
    fn parts(&self) -> Range<usize> {
        self.parity.map_or(0..2, |p| p..p + 1)
    }

    /// PicOrderCnt( CurrPic ).
    fn order(&self) -> i32 {
        self.parity.map_or(self.poc[0].min(self.poc[1]), |p| self.poc[p])
    }

    /// CurrPicNum.
    fn pic_num(&self) -> i32 {
        if self.parity.is_some() { 2 * self.frame_num as i32 + 1 } else { self.frame_num as i32 }
    }
}

/// The first field of a picture waiting for its second.
#[derive(Clone, Copy)]
struct Open {
    id: u32,
    parity: usize,
    reference: bool,
}

/// A position in a list while it is being built.
#[derive(Clone, Copy, PartialEq, Eq)]
struct Entry {
    frame: usize,
    part: Structure,
    long: bool,
}

pub(super) struct Begun {
    pub id: u32,
    pub structure: Structure,
    pub second_field: bool,
    pub poc: [i32; 2],
    pub refs: Vec<RefFrame>,
    /// Pictures that were missing before this one.
    pub gap: u32,
}

#[derive(Default)]
pub(super) struct Dpb {
    frames: Vec<Frame>,
    current: Option<Current>,
    open: Option<Open>,
    next_id: u32,
    /// The size of the decoded picture buffer and how far pictures can be reordered, in frames.
    size: usize,
    reorder: usize,
    /// MaxLongTermFrameIdx.
    max_long_idx: Option<u32>,
    /// PrevRefFrameNum. `None` when we do not know what came before.
    prev_ref_frame_num: Option<u32>,
    prev_poc_msb: i32,
    prev_poc_lsb: i32,
    prev_frame_num: u32,
    prev_frame_num_offset: i32,
    /// References that had to be thrown away because the stream held more than it may.
    pub overflows: u64,
    /// The old part behind the marker is no longer what the encoder still had.
    uneven: bool,
    /// Losses so far.
    epoch: u32,
}

/// The lists in a slice the way a GPU builds them: only from what
/// is in `refs`. `id` and `poc` are the picture's own, as in `Picture`.
#[doc(hidden)]
pub fn lists_from(h: &SliceHeader, sps: &Sps, id: u32, poc: [i32; 2], refs: &[RefFrame]) -> [Vec<Option<RefPic>>; 2] {
    let blank = |id, frame_num| Frame {
        id,
        frame_num,
        wrap: 0,
        long_idx: 0,
        fields: [NO_FIELD; 2],
        non_existing: false,
        old: false,
        epoch: 0,
        waiting: false,
        shown: None,
    };
    let mut dpb = Dpb::default();
    for r in refs {
        let fields = r.fields.map(|f| Field { decoded: f.decoded, poc: f.poc, mark: f.mark, trust: f.trust, cover: f.cover });
        dpb.frames.push(Frame { long_idx: r.long_term_frame_idx, fields, non_existing: r.non_existing, ..blank(r.id, r.frame_num) });
    }
    let index = refs.iter().position(|r| r.id == id).unwrap_or_else(|| {
        dpb.frames.push(blank(id, h.frame_num));
        refs.len()
    });
    dpb.set_wrap(h.frame_num, sps.max_frame_num());
    dpb.current = Some(Current {
        index,
        parity: h.field_pic.then_some(usize::from(h.bottom_field)),
        second: index < refs.len(),
        reference: h.nal_ref_idc != 0,
        reset: false,
        frame_num: h.frame_num,
        poc,
        poc_msb: 0,
        frame_num_offset: 0,
        ref_index: (0..refs.len()).map(|i| Some(i as u8)).collect(),
        fresh: false,
    });
    dpb.lists(h, sps)
}

const PARTS: [Structure; 2] = [Structure::Top, Structure::Bottom];

/// expectedPicOrderCnt for picture order count type 1 (8-7 to 8-9), where
/// `abs` is absFrameNum.
fn expected_order(sps: &Sps, abs: i64) -> i64 {
    let cycle = &sps.offset_for_ref_frame;
    if cycle.is_empty() || abs <= 0 {
        return 0;
    }
    let sum = |part: &[i32]| part.iter().map(|&o| i64::from(o)).sum::<i64>();
    let count = (abs - 1) / cycle.len() as i64;
    let within = ((abs - 1) % cycle.len() as i64) as usize;
    count.wrapping_mul(sum(cycle)).wrapping_add(sum(&cycle[..=within]))
}

/// `count` pictures in a row from frame_num `first`, when the picture before them
/// had `prev`: the frame_num of the last one, and how many times the numbers wrapped
/// on the way (8-6 and 8-11 for each picture).
fn pass(prev: u32, first: u32, count: u32, max: u32) -> (u32, u32) {
    let last = first + count - 1;
    (last % max, u32::from(prev > first) + u32::from(last >= max))
}

impl Dpb {
    /// A new picture begins: prepares the decoded picture buffer for it and computes
    /// its picture order count.
    pub fn begin(&mut self, h: &SliceHeader, sps: &Sps, events: &mut VecDeque<Event>) -> Begun {
        let parity = h.field_pic.then_some(usize::from(h.bottom_field));
        let reference = h.nal_ref_idc != 0;
        let reset = matches!(&h.marking, Marking::Adaptive(ops) if ops.contains(&Mmco::Reset));
        // Second field of the same picture (complementary field pair)?
        let second = self.open.and_then(|open| {
            let pair = parity == Some(1 - open.parity) && !h.idr && open.reference == reference && !reset;
            self.frames.iter().position(|f| pair && f.id == open.id && f.frame_num == h.frame_num)
        });
        if second.is_none() {
            self.close(events);
        }
        self.open = None;
        self.size = sps.dpb_frames() as usize;
        self.reorder = sps.reorder_frames() as usize;
        let max = sps.max_frame_num();
        let mut gap = 0;
        if h.idr {
            // Everything before an IDR picture must go out (C.4.4), unless it says otherwise.
            self.frames.iter_mut().for_each(Frame::unmark);
            if matches!(h.marking, Marking::Idr { no_output_of_prior_pics: true, .. }) {
                self.frames.iter_mut().for_each(|f| f.waiting = false);
            }
            self.bump_all(None, events);
            self.sweep(events);
        } else if second.is_none()
            && let Some(prev) = self.prev_ref_frame_num.filter(|&prev| prev < max)
            && h.frame_num != prev
            && h.frame_num != (prev + 1) % max
        {
            gap = self.fill_gap(prev, h.frame_num, sps, events);
        }
        let (poc, poc_msb, frame_num_offset) = self.order(h, sps);
        let index = second.unwrap_or_else(|| {
            let id = self.next_id;
            self.next_id = self.next_id.wrapping_add(1);
            self.frames.push(Frame {
                id,
                frame_num: h.frame_num,
                wrap: 0,
                long_idx: 0,
                fields: [NO_FIELD; 2],
                non_existing: false,
                old: false,
                epoch: self.epoch,
                waiting: false,
                shown: None,
            });
            self.frames.len() - 1
        });
        self.set_wrap(h.frame_num, max);
        let mut ref_index = vec![None; self.frames.len()];
        let mut refs = Vec::new();
        for (i, frame) in self.frames.iter().enumerate().filter(|(_, f)| f.referenced()) {
            ref_index[i] = Some(refs.len() as u8);
            refs.push(RefFrame {
                id: frame.id,
                frame_num: frame.frame_num,
                long_term_frame_idx: frame.long_idx,
                fields: frame.fields.map(|f| {
                    let Field { decoded, poc, mark, trust, cover } = f;
                    RefField { decoded, poc, mark, trust, cover }
                }),
                non_existing: frame.non_existing,
            });
        }
        let frame = &self.frames[index];
        let mut shown_poc = poc;
        if let (Some(p), true) = (parity, second.is_some()) {
            shown_poc[1 - p] = frame.fields[1 - p].poc;
        } else if let Some(p) = parity {
            shown_poc[1 - p] = 0;
        }
        let begun = Begun {
            id: frame.id,
            structure: parity.map_or(Structure::Frame, |p| PARTS[p]),
            second_field: second.is_some(),
            poc: shown_poc,
            refs,
            gap,
        };
        self.current = Some(Current {
            index,
            parity,
            second: second.is_some(),
            reference,
            reset,
            frame_num: h.frame_num,
            poc,
            poc_msb,
            frame_num_offset,
            ref_index,
            fresh: false,
        });
        begun
    }

    /// With `fresh` the picture's lists are built without the old part behind the marker.
    pub fn view(&mut self, fresh: bool) {
        if let Some(cur) = &mut self.current {
            cur.fresh = fresh;
        }
    }

    /// Picture order count (8.2.1): TopFieldOrderCnt and BottomFieldOrderCnt,
    /// PicOrderCntMsb and FrameNumOffset.
    fn order(&self, h: &SliceHeader, sps: &Sps) -> ([i32; 2], i32, i32) {
        let reference = h.nal_ref_idc != 0;
        if sps.pic_order_cnt_type == 0 {
            let max_lsb = 1i32 << sps.log2_max_pic_order_cnt_lsb;
            let (prev_msb, prev_lsb) = if h.idr { (0, 0) } else { (self.prev_poc_msb, self.prev_poc_lsb) };
            let lsb = h.pic_order_cnt_lsb as i32;
            let msb = if lsb < prev_lsb && prev_lsb - lsb >= max_lsb / 2 {
                prev_msb.wrapping_add(max_lsb)
            } else if lsb > prev_lsb && lsb - prev_lsb > max_lsb / 2 {
                prev_msb.wrapping_sub(max_lsb)
            } else {
                prev_msb
            };
            let own = msb.wrapping_add(lsb);
            let bottom = if h.field_pic { own } else { own.wrapping_add(h.delta_pic_order_cnt_bottom) };
            return ([own, bottom], msb, 0);
        }
        let offset = if h.idr {
            0
        } else if self.prev_frame_num > h.frame_num {
            self.prev_frame_num_offset.wrapping_add(sps.max_frame_num() as i32)
        } else {
            self.prev_frame_num_offset
        };
        let number = i64::from(offset) + i64::from(h.frame_num);
        if sps.pic_order_cnt_type == 2 {
            let temp = if h.idr { 0 } else { 2 * number - i64::from(!reference) };
            return ([temp as i32; 2], 0, offset);
        }
        let mut abs = if sps.offset_for_ref_frame.is_empty() { 0 } else { number };
        if !reference && abs > 0 {
            abs -= 1;
        }
        let mut expected = expected_order(sps, abs);
        if !reference {
            expected = expected.wrapping_add(i64::from(sps.offset_for_non_ref_pic));
        }
        let to_bottom = i64::from(sps.offset_for_top_to_bottom_field);
        let [first, second] = h.delta_pic_order_cnt.map(i64::from);
        let top = expected.wrapping_add(first);
        let bottom = if h.field_pic { top.wrapping_add(to_bottom) } else { top.wrapping_add(to_bottom).wrapping_add(second) };
        ([top as i32, bottom as i32], 0, offset)
    }

    /// Gap in frame_num (8.2.5.2): the pictures that are missing are inserted as
    /// "non-existing" so that the numbering matches the encoder's.
    fn fill_gap(&mut self, prev: u32, frame_num: u32, sps: &Sps, events: &mut VecDeque<Event>) -> u32 {
        let max = sps.max_frame_num();
        let limit = usize::from(sps.max_num_ref_frames).max(1);
        let count = (frame_num + max - prev - 1) % max;
        let mut unused = (prev + 1) % max;
        // Only the last ones fit in the decoded picture buffer; those before them would have
        // fallen out anyway, and are passed over in one step.
        let passed = count.saturating_sub(limit as u32);
        if passed > 0 {
            let (last, turns) = pass(self.prev_frame_num, unused, passed, max);
            self.prev_frame_num_offset = self.prev_frame_num_offset.wrapping_add((turns * max) as i32);
            self.prev_frame_num = last;
            unused = (last + 1) % max;
        }
        for _ in passed..count {
            if self.prev_frame_num > unused {
                self.prev_frame_num_offset = self.prev_frame_num_offset.wrapping_add(max as i32);
            }
            self.prev_frame_num = unused;
            self.set_wrap(unused, max);
            self.slide(limit);
            // Full of long-term references: then there is no room for the picture.
            if self.frames.iter().filter(|f| f.referenced()).count() < limit {
                let poc = if sps.pic_order_cnt_type == 0 { [0; 2] } else { self.gap_order(unused, sps) };
                let id = self.next_id;
                self.next_id = self.next_id.wrapping_add(1);
                self.frames.push(Frame {
                    id,
                    frame_num: unused,
                    wrap: unused as i32,
                    long_idx: 0,
                    fields: poc.map(|poc| Field { decoded: true, poc, mark: Mark::Short, ..NO_FIELD }),
                    non_existing: true,
                    old: false,
                    epoch: self.epoch,
                    waiting: false,
                    shown: None,
                });
            }
            unused = (unused + 1) % max;
        }
        self.prev_ref_frame_num = Some((frame_num + max - 1) % max);
        self.sweep(events);
        count
    }

    /// Picture order count for a missing picture, when it can be computed.
    fn gap_order(&self, frame_num: u32, sps: &Sps) -> [i32; 2] {
        let number = i64::from(self.prev_frame_num_offset) + i64::from(frame_num);
        if sps.pic_order_cnt_type == 2 {
            return [(2 * number) as i32; 2];
        }
        let expected = expected_order(sps, number);
        [expected as i32, expected.wrapping_add(i64::from(sps.offset_for_top_to_bottom_field)) as i32]
    }

    /// FrameNumWrap for all pictures, seen from a picture with `frame_num` (8-27).
    fn set_wrap(&mut self, frame_num: u32, max: u32) {
        for frame in &mut self.frames {
            frame.wrap = if frame.frame_num > frame_num { frame.frame_num as i32 - max as i32 } else { frame.frame_num as i32 };
        }
    }

    /// RefPicList0 and RefPicList1 for a slice in the picture (8.2.4).
    pub fn lists(&self, h: &SliceHeader, sps: &Sps) -> [Vec<Option<RefPic>>; 2] {
        let mut lists = [Vec::new(), Vec::new()];
        let Some(cur) = self.current.as_ref().filter(|_| !h.slice_type.intra()) else { return lists };
        let two = h.slice_type == SliceType::B;
        let initial = self.initial(cur, two, sps.pic_order_cnt_type == 0);
        let max_pic_num = (sps.max_frame_num() << u32::from(cur.parity.is_some())) as i32;
        for (x, initial) in initial.into_iter().enumerate().take(if two { 2 } else { 1 }) {
            let mut list: Vec<Option<Entry>> = initial.into_iter().map(Some).collect();
            list.resize(usize::from(h.num_ref_idx_active[x]), None);
            self.modify(cur, &mut list, &h.modifications[x], max_pic_num);
            let public = |e: Entry| {
                let index = cur.ref_index.get(e.frame).copied().flatten()?;
                Some(RefPic { index, part: e.part, long_term: e.long })
            };
            lists[x] = list.into_iter().map(|e| e.and_then(public)).collect();
        }
        lists
    }

    /// The lists before the stream modifies them (8.2.4.2).
    fn initial(&self, cur: &Current, two: bool, hide_missing: bool) -> [Vec<Entry>; 2] {
        let frames = &self.frames;
        let field = cur.parity.is_some();
        // When a field is being decoded it is enough that one field of the picture is marked.
        let marked = |mark: Mark| {
            move |&i: &usize| !(cur.fresh && frames[i].old) && if field { frames[i].any(mark) } else { frames[i].both(mark) }
        };
        let mut long: Vec<usize> = (0..frames.len()).filter(marked(Mark::Long)).collect();
        long.sort_by_key(|&i| frames[i].long_idx);
        let mut short: Vec<usize> = (0..frames.len()).filter(marked(Mark::Short)).collect();
        let entries = |order: &[usize], mark: Mark| -> Vec<Entry> {
            let long = mark == Mark::Long;
            let Some(parity) = cur.parity else {
                return order.iter().map(|&frame| Entry { frame, part: Structure::Frame, long }).collect();
            };
            // 8.2.4.2.5: alternating fields of each kind, the same parity first.
            let pick = |p: usize| {
                let fields = order.iter().filter(move |&&i| frames[i].fields[p].mark == mark);
                fields.map(move |&frame| Entry { frame, part: PARTS[p], long })
            };
            let (mut same, mut other) = (pick(parity), pick(1 - parity));
            let mut list = Vec::new();
            loop {
                let pair = (same.next(), other.next());
                if pair == (None, None) {
                    return list;
                }
                list.extend(pair.0);
                list.extend(pair.1);
            }
        };
        if !two {
            short.sort_by_key(|&i| Reverse(frames[i].wrap));
            let mut list = entries(&short, Mark::Short);
            list.extend(entries(&long, Mark::Long));
            return [list, Vec::new()];
        }
        short.retain(|&i| !(hide_missing && frames[i].non_existing));
        let now = cur.order();
        let earlier = |&i: &usize| if field { frames[i].poc() <= now } else { frames[i].poc() < now };
        let later = |&i: &usize| frames[i].poc() > now;
        let ordered = |first: &dyn Fn(&usize) -> bool, descending: bool| -> Vec<usize> {
            let (mut head, mut tail): (Vec<usize>, Vec<usize>) = short.iter().partition(|&i| first(i));
            head.sort_by_key(|&i| frames[i].poc());
            tail.sort_by_key(|&i| frames[i].poc());
            if descending { head.reverse() } else { tail.reverse() }
            head.extend(tail);
            head
        };
        let mut lists = [ordered(&earlier, true), ordered(&later, false)].map(|order| {
            let mut list = entries(&order, Mark::Short);
            list.extend(entries(&long, Mark::Long));
            list
        });
        if lists[1].len() > 1 && lists[1] == lists[0] {
            lists[1].swap(0, 1);
        }
        lists
    }

    /// The stream's modifications of a list (8.2.4.3).
    fn modify(&self, cur: &Current, list: &mut Vec<Option<Entry>>, ops: &[Modification], max_pic_num: i32) {
        let active = list.len();
        let mut pred = cur.pic_num();
        for (index, op) in ops.iter().enumerate().take(active) {
            let target = match *op {
                Modification::Subtract(diff) => {
                    pred -= diff as i32 + 1;
                    if pred < 0 {
                        pred += max_pic_num;
                    }
                    self.short(cur, if pred > cur.pic_num() { pred - max_pic_num } else { pred }, cur.fresh)
                }
                Modification::Add(diff) => {
                    pred += diff as i32 + 1;
                    if pred >= max_pic_num {
                        pred -= max_pic_num;
                    }
                    self.short(cur, if pred > cur.pic_num() { pred - max_pic_num } else { pred }, cur.fresh)
                }
                Modification::LongTerm(number) => self.long(cur, number, cur.fresh),
            };
            list.insert(index, target);
            if target.is_some() {
                let mut place = 0;
                list.retain(|&e| {
                    place += 1;
                    place <= index + 1 || e != target
                });
            }
            list.truncate(active);
        }
    }

    /// The picture that `test` points out: preferably a new one, and with `fresh`
    /// none of the old ones behind the marker.
    fn find(&self, fresh: bool, test: impl Fn(&Frame) -> bool) -> Option<usize> {
        let of = |old: bool| self.frames.iter().position(|f| f.old == old && test(f));
        of(false).or_else(|| of(true).filter(|_| !fresh))
    }

    /// The short-term reference that has picture number PicNum.
    fn short(&self, cur: &Current, pic_num: i32, fresh: bool) -> Option<Entry> {
        let Some(parity) = cur.parity else {
            let frame = self.find(fresh, |f| f.both(Mark::Short) && f.wrap == pic_num)?;
            return Some(Entry { frame, part: Structure::Frame, long: false });
        };
        // Odd numbers are fields of the same parity as the one being decoded.
        let p = if pic_num.rem_euclid(2) == 1 { parity } else { 1 - parity };
        let frame = self.find(fresh, |f| f.fields[p].mark == Mark::Short && f.wrap == pic_num.div_euclid(2))?;
        Some(Entry { frame, part: PARTS[p], long: false })
    }

    /// The long-term reference that has number LongTermPicNum.
    fn long(&self, cur: &Current, number: u32, fresh: bool) -> Option<Entry> {
        let Some(parity) = cur.parity else {
            let frame = self.find(fresh, |f| f.both(Mark::Long) && f.long_idx == number)?;
            return Some(Entry { frame, part: Structure::Frame, long: true });
        };
        let p = if number % 2 == 1 { parity } else { 1 - parity };
        let frame = self.find(fresh, |f| f.fields[p].mark == Mark::Long && f.long_idx == number / 2)?;
        Some(Entry { frame, part: PARTS[p], long: true })
    }

    /// The picture is finished: re-mark the references, put it in memory and
    /// release what is next in turn to be shown.
    pub fn end(&mut self, h: &SliceHeader, sps: &Sps, trust: Trust, cover: u32, mut shown: Shown, events: &mut VecDeque<Event>) {
        let Some(cur) = self.current.take() else { return };
        let me = cur.index;
        for p in cur.parts() {
            self.frames[me].fields[p] = Field { decoded: true, poc: cur.poc[p], mark: Mark::Unused, trust, cover };
        }
        if cur.reference {
            self.mark(&cur, h, usize::from(sps.max_num_ref_frames).max(1));
        }
        if cur.reset {
            // Everything before the picture is shown first, and then both its
            // picture order count and its frame_num are recounted from zero (8.2.1, 7.4.3).
            self.bump_all(Some(me), events);
            let frame = &mut self.frames[me];
            let first = cur.order();
            for p in cur.parts() {
                frame.fields[p].poc = cur.poc[p].wrapping_sub(first);
            }
            (frame.frame_num, frame.wrap) = (0, 0);
            self.prev_ref_frame_num = Some(0);
            self.prev_poc_msb = 0;
            self.prev_poc_lsb = if cur.parity == Some(1) { 0 } else { frame.fields[0].poc };
            (self.prev_frame_num, self.prev_frame_num_offset) = (0, 0);
        } else {
            if cur.reference {
                self.prev_ref_frame_num = Some(cur.frame_num);
                (self.prev_poc_msb, self.prev_poc_lsb) = (cur.poc_msb, h.pic_order_cnt_lsb as i32);
            }
            (self.prev_frame_num, self.prev_frame_num_offset) = (cur.frame_num, cur.frame_num_offset);
        }
        let frame = &mut self.frames[me];
        if !cur.second {
            shown.id = frame.id;
            shown.poc = [None; 2];
            shown.trust = trust;
            frame.shown = Some(shown);
            frame.waiting = true;
        }
        if let Some(shown) = &mut frame.shown {
            shown.trust = shown.trust.min(trust);
            for p in cur.parts() {
                shown.poc[p] = Some(frame.fields[p].poc);
            }
        }
        match cur.parity {
            // The first field: wait with showing until the second has come.
            Some(parity) if !cur.second => {
                self.open = Some(Open { id: frame.id, parity, reference: cur.reference });
                self.sweep(events);
            }
            _ => self.output(events),
        }
    }

    /// Marking of references when the picture is decoded (8.2.5).
    fn mark(&mut self, cur: &Current, h: &SliceHeader, limit: usize) {
        let me = cur.index;
        let mut mine = Mark::Short;
        match &h.marking {
            Marking::None => return,
            Marking::Idr { long_term_reference, .. } => {
                self.max_long_idx = long_term_reference.then_some(0);
                if *long_term_reference {
                    mine = Mark::Long;
                    self.frames[me].long_idx = 0;
                }
            }
            Marking::SlidingWindow => {
                // The second field of a pair simply follows the first.
                let paired = cur.second && cur.parity.is_some_and(|p| self.frames[me].fields[1 - p].mark == Mark::Short);
                if !paired {
                    self.slide(limit);
                }
            }
            Marking::Adaptive(ops) => {
                for op in ops {
                    if self.control(cur, *op) {
                        mine = Mark::Long;
                    }
                }
            }
        }
        for p in cur.parts() {
            self.frames[me].fields[p].mark = mine;
        }
        self.enforce(limit, me);
    }

    /// Sliding window (8.2.5.3): the oldest short-term reference drops out.
    /// Behind a marker the old part drops first, and the new part is kept as if
    /// memory had been empty at the marker.
    fn slide(&mut self, limit: usize) {
        loop {
            // A picture with one short-term and one long-term field is counted twice.
            let count = |old: bool| {
                let of = |mark: Mark| self.frames.iter().filter(|f| f.old == old && f.any(mark)).count();
                of(Mark::Short) + of(Mark::Long)
            };
            let (old, new) = (count(true), count(false));
            let oldest = |old: bool| {
                let short = self.frames.iter().enumerate().filter(|(_, f)| f.old == old && f.any(Mark::Short));
                short.min_by_key(|(_, f)| f.wrap).map(|(i, _)| i)
            };
            let victim = if old > 0 && old + new >= limit {
                // The encoder takes the oldest short-term one of all. If that is none of the
                // old ones, we take a different path from the encoder.
                let same = oldest(true).filter(|&o| oldest(false).is_none_or(|n| self.frames[o].wrap <= self.frames[n].wrap));
                if same.is_none() {
                    self.uneven = true;
                }
                same.or_else(|| self.frames.iter().position(|f| f.old && f.referenced()))
            } else if new >= limit {
                oldest(false)
            } else {
                None
            };
            let Some(victim) = victim else { return };
            self.frames[victim].unmark();
        }
    }

    /// A memory_management_control_operation (8.2.5.4). True if it
    /// made the picture itself a long-term reference.
    fn control(&mut self, cur: &Current, op: Mmco) -> bool {
        let me = cur.index;
        let pic_num = |difference: u32| cur.pic_num() - (difference as i32 + 1);
        match op {
            Mmco::ForgetShort(difference) => {
                if let Some(entry) = self.short(cur, pic_num(difference), false) {
                    self.forget(entry);
                }
            }
            Mmco::ForgetLong(number) => {
                if let Some(entry) = self.long(cur, number, false) {
                    self.forget(entry);
                }
            }
            Mmco::ShortToLong(difference, idx) => {
                if let Some(entry) = self.short(cur, pic_num(difference), false).filter(|e| !self.frames[e.frame].non_existing) {
                    self.take_long_idx(idx, entry.frame);
                    let frame = &mut self.frames[entry.frame];
                    frame.long_idx = idx;
                    match entry.part {
                        Structure::Frame => frame.fields.iter_mut().for_each(|f| f.mark = Mark::Long),
                        part => frame.fields[usize::from(part == Structure::Bottom)].mark = Mark::Long,
                    }
                }
            }
            Mmco::MaxLongIndex(count) => {
                for frame in self.frames.iter_mut().filter(|f| f.long_idx >= count) {
                    frame.fields.iter_mut().filter(|f| f.mark == Mark::Long).for_each(|f| f.mark = Mark::Unused);
                }
                self.max_long_idx = count.checked_sub(1);
            }
            Mmco::Reset => {
                self.frames.iter_mut().for_each(Frame::unmark);
                self.max_long_idx = None;
            }
            Mmco::CurrentToLong(idx) => {
                self.take_long_idx(idx, me);
                self.frames[me].long_idx = idx;
                return true;
            }
        }
        false
    }

    fn forget(&mut self, entry: Entry) {
        let frame = &mut self.frames[entry.frame];
        match entry.part {
            Structure::Frame => frame.unmark(),
            part => frame.fields[usize::from(part == Structure::Bottom)].mark = Mark::Unused,
        }
    }

    /// Frees LongTermFrameIdx `idx` for the picture at position `keep`.
    fn take_long_idx(&mut self, idx: u32, keep: usize) {
        for (i, frame) in self.frames.iter_mut().enumerate() {
            if frame.any(Mark::Long) && (frame.long_idx == idx) != (i == keep) {
                frame.fields.iter_mut().filter(|f| f.mark == Mark::Long).for_each(|f| f.mark = Mark::Unused);
            }
        }
    }

    /// Keeps the number of references within the stream's own limit, even when
    /// the stream itself does not.
    fn enforce(&mut self, limit: usize, me: usize) {
        while self.frames.iter().filter(|f| f.referenced()).count() > limit {
            let others = || self.frames.iter().enumerate().filter(|&(i, _)| i != me);
            let old = others().find(|(_, f)| f.old && f.referenced());
            let short = others().filter(|(_, f)| f.any(Mark::Short)).min_by_key(|(_, f)| f.wrap);
            let long = others().filter(|(_, f)| f.any(Mark::Long)).max_by_key(|(_, f)| f.long_idx);
            let Some((victim, _)) = old.or(short).or(long) else { return };
            self.frames[victim].unmark();
            self.overflows += 1;
            self.uneven = true;
        }
    }

    /// A first field that never got its second is shown alone.
    fn close(&mut self, events: &mut VecDeque<Event>) {
        if self.open.take().is_some() {
            self.output(events);
        }
    }

    /// Shows pictures as long as more are waiting than may need to be
    /// reordered, or the decoded picture buffer is full (C.4.5.3).
    fn output(&mut self, events: &mut VecDeque<Event>) {
        loop {
            let waiting = self.frames.iter().filter(|f| f.waiting).count();
            let held = self.frames.iter().filter(|f| f.waiting || f.referenced()).count();
            if waiting == 0 || (waiting <= self.reorder && held <= self.size) {
                break;
            }
            self.bump(None, events);
        }
        self.sweep(events);
    }

    /// Shows the waiting picture that is first in turn. False if none is waiting.
    fn bump(&mut self, except: Option<usize>, events: &mut VecDeque<Event>) -> bool {
        let first = |old: bool| {
            let waiting = self.frames.iter().enumerate().filter(|(i, f)| f.waiting && Some(*i) != except && (f.old || !old));
            waiting.min_by_key(|(_, f)| f.poc()).map(|(i, _)| i)
        };
        let Some(mut next) = first(false) else { return false };
        // The old part behind the marker is shown before what the starting point promises.
        if !self.frames[next].old && self.frames[next].fields.iter().any(|f| f.cover != 0) {
            next = first(true).unwrap_or(next);
        }
        // After a loss the picture order count may have started over somewhere
        // else. Then the time applies: what was decoded before the loss and
        // is older is shown first.
        let time = |frame: &Frame| frame.shown.as_ref().and_then(|shown| shown.pts);
        let than = &self.frames[next];
        let earlier = |f: &Frame| f.epoch < than.epoch && time(f).zip(time(than)).is_some_and(|(a, b)| a < b);
        let stale = self.frames.iter().enumerate().filter(|(i, f)| f.waiting && Some(*i) != except && earlier(f));
        next = stale.min_by_key(|(_, f)| (f.epoch, f.poc())).map_or(next, |(i, _)| i);
        let frame = &mut self.frames[next];
        frame.waiting = false;
        events.extend(frame.shown.take().map(Event::Show));
        true
    }

    fn bump_all(&mut self, except: Option<usize>, events: &mut VecDeque<Event>) {
        while self.bump(except, events) {}
    }

    /// Releases pictures that are neither to be shown nor references.
    fn sweep(&mut self, events: &mut VecDeque<Event>) {
        let open = self.open.map(|open| open.id);
        self.frames.retain(|frame| {
            let keep = frame.waiting || frame.referenced() || Some(frame.id) == open;
            if !keep && !frame.non_existing {
                events.push_back(Event::Free(frame.id));
            }
            keep
        });
    }

    /// Shows everything that is waiting, releases all surfaces and starts over from
    /// empty memory.
    pub fn reset(&mut self, events: &mut VecDeque<Event>) {
        self.abort();
        self.open = None;
        self.frames.iter_mut().for_each(Frame::unmark);
        self.bump_all(None, events);
        self.sweep(events);
        *self = Dpb { next_id: self.next_id, overflows: self.overflows, ..Dpb::default() };
    }

    /// Sets a marker: everything in memory now, except the picture
    /// being decoded, is old.
    pub fn fence(&mut self) {
        let me = self.current.as_ref().map(|cur| cur.index);
        for (i, frame) in self.frames.iter_mut().enumerate() {
            frame.old = Some(i) != me;
        }
        self.uneven = false;
    }

    /// Removes the marker: nothing in memory is older than anything else.
    pub fn unfence(&mut self) {
        self.frames.iter_mut().for_each(|f| f.old = false);
    }

    /// Something has been lost before the picture being decoded now, or before
    /// the next one if none is started.
    pub fn tear(&mut self) {
        self.epoch = self.epoch.wrapping_add(1);
        if let Some(cur) = &self.current {
            self.frames[cur.index].epoch = self.epoch;
        }
        self.unfence();
    }

    /// False when the old part behind the marker is no longer what the encoder still
    /// had: the lists are then wrong for pictures that fetch from it.
    pub fn even(&self) -> bool {
        !self.uneven
    }

    /// Shows the old pictures that are waiting and forgets them. Memory is then as
    /// if decoding had started at the marker.
    pub fn drop_old(&mut self, events: &mut VecDeque<Event>) {
        self.abort();
        while let Some(frame) = self.frames.iter_mut().filter(|f| f.old && f.waiting).min_by_key(|f| f.poc()) {
            frame.waiting = false;
            events.extend(frame.shown.take().map(Event::Show));
        }
        self.frames.iter_mut().filter(|f| f.old).for_each(Frame::unmark);
        if self.open.is_some_and(|open| self.frames.iter().any(|f| f.old && f.id == open.id)) {
            self.open = None;
        }
        self.sweep(events);
    }

    /// Undoes `begin` for a picture that is not to be decoded.
    pub fn abort(&mut self) {
        if let Some(cur) = self.current.take().filter(|cur| !cur.second) {
            self.frames.remove(cur.index);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn manga_bilder_i_ett_steg() {
        // Same answer as taking the pictures one by one.
        let max = 16;
        for prev in 0..40 {
            for first in 0..max {
                for count in 1..max {
                    let (mut last, mut turns) = (prev, 0);
                    for n in 0..count {
                        let frame_num = (first + n) % max;
                        turns += u32::from(last > frame_num);
                        last = frame_num;
                    }
                    assert_eq!(pass(prev, first, count, max), (last, turns), "{count} bilder från {first} efter {prev}");
                }
            }
        }
    }
}
