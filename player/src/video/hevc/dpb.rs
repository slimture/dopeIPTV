//! The decoded picture buffer: picture order count (ITU-T H.265, 8.3.1), reference picture sets
//! (8.3.2), reference lists (8.3.4) and the order the pictures are shown in (C.5.2).
use std::collections::VecDeque;

use super::picture::{Event, RefPic, Shown, Trust};
use super::slice::SliceHeader;
use super::sps::Sps;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Mark {
    Unused,
    /// "used for short-term reference"
    Short,
    /// "used for long-term reference"
    Long,
}

struct Stored {
    id: u32,
    poc: i32,
    mark: Mark,
    /// "needed for output", and PicLatencyCount.
    output: bool,
    latency: u32,
    /// What the picture is worth as a reference.
    trust: Trust,
    cover: u32,
    /// The picture being decoded right now.
    current: bool,
    shown: Option<Shown>,
}

/// What the decoded picture buffer decides when a picture begins.
pub(super) struct Begun {
    pub id: u32,
    pub poc: i32,
    pub refs: Vec<RefPic>,
    pub st_curr_before: Vec<u8>,
    pub st_curr_after: Vec<u8>,
    pub lt_curr: Vec<u8>,
}

#[derive(Default)]
pub(super) struct Dpb {
    frames: Vec<Stored>,
    next_id: u32,
    /// slice_pic_order_cnt_lsb and PicOrderCntMsb for prevTid0Pic.
    prev_tid0: (u32, i32),
    /// The same thing before the started picture, in case it is undone.
    saved: (u32, i32),
    /// The picture order count of the most recently shown picture in the sequence.
    last_output: Option<i32>,
    /// Times memory was full without anything being possible to show.
    pub overflows: u64,
}

impl Dpb {
    /// The first slice of a new picture: computes the picture order count, selects
    /// the references and shows what must go out before the picture (C.5.2.2).
    /// `start` is NoRaslOutputFlag for an IRAP picture, and `discard` is
    /// NoOutputOfPriorPicsFlag.
    pub fn begin(&mut self, h: &SliceHeader, sps: &Sps, start: bool, discard: bool, events: &mut VecDeque<Event>) -> Begun {
        // (8-1) and (8-2).
        let max = 1i32 << sps.log2_max_poc_lsb;
        let lsb = h.pic_order_cnt_lsb as i32;
        let msb = if start {
            0
        } else {
            let (prev_lsb, prev_msb) = (self.prev_tid0.0 as i32, self.prev_tid0.1);
            if lsb < prev_lsb && prev_lsb - lsb >= max / 2 {
                prev_msb.wrapping_add(max)
            } else if lsb > prev_lsb && lsb - prev_lsb > max / 2 {
                prev_msb.wrapping_sub(max)
            } else {
                prev_msb
            }
        };
        let poc = msb.wrapping_add(lsb);
        self.saved = self.prev_tid0;
        if h.temporal_id == 0 && !h.rasl() && !h.radl() && !h.sub_layer_non_reference() {
            self.prev_tid0 = (h.pic_order_cnt_lsb, msb);
        }
        if start {
            for frame in &mut self.frames {
                frame.mark = Mark::Unused;
            }
        }
        // (8-5): the long-term references are selected first, and only they may
        // be pointed out with the lowest bits of the picture order count.
        let mut keep = vec![false; self.frames.len()];
        let mut long = Vec::with_capacity(h.long_term.len());
        for entry in &h.long_term {
            let mut target = entry.poc_lsb as i32;
            if let Some(cycle) = entry.msb_cycle {
                target = target.wrapping_add(poc).wrapping_sub((cycle as i32).wrapping_mul(max)).wrapping_sub(poc & (max - 1));
            }
            let full = entry.msb_cycle.is_some();
            let matches = |f: &Stored| f.mark != Mark::Unused && if full { f.poc == target } else { f.poc & (max - 1) == target };
            long.push((target, entry.used, self.frames.iter().position(matches)));
        }
        for &(_, _, found) in &long {
            if let Some(found) = found {
                self.frames[found].mark = Mark::Long;
                keep[found] = true;
            }
        }
        let rps = h.rps(sps);
        let mut short = Vec::with_capacity(rps.delta_poc.len());
        for (&delta, &used) in rps.delta_poc.iter().zip(&rps.used) {
            let target = poc.wrapping_add(delta);
            let found = self.frames.iter().position(|f| f.mark == Mark::Short && f.poc == target);
            if let Some(found) = found {
                keep[found] = true;
            }
            short.push((target, used, found));
        }
        for (frame, keep) in self.frames.iter_mut().zip(keep) {
            if !keep {
                frame.mark = Mark::Unused;
            }
        }
        let mut begun =
            Begun { id: self.next_id, poc, refs: Vec::new(), st_curr_before: Vec::new(), st_curr_after: Vec::new(), lt_curr: Vec::new() };
        let frames = &self.frames;
        let add = |refs: &mut Vec<RefPic>, (target, _, found): (i32, bool, Option<usize>), long_term: bool| {
            let stored = found.map(|found| &frames[found]);
            refs.push(RefPic {
                id: stored.map(|s| s.id),
                poc: stored.map_or(target, |s| s.poc),
                long_term,
                trust: stored.map_or(Trust::Broken, |s| s.trust),
                cover: stored.map_or(0, |s| s.cover),
            });
            (refs.len() - 1) as u8
        };
        // First those the picture may point to: before, after and long-term. Then the rest.
        let negative = rps.num_negative;
        for &entry in short[..negative].iter().filter(|e| e.1) {
            let index = add(&mut begun.refs, entry, false);
            begun.st_curr_before.push(index);
        }
        for &entry in short[negative..].iter().filter(|e| e.1) {
            let index = add(&mut begun.refs, entry, false);
            begun.st_curr_after.push(index);
        }
        for &entry in long.iter().filter(|e| e.1) {
            let index = add(&mut begun.refs, entry, true);
            begun.lt_curr.push(index);
        }
        for &entry in short.iter().filter(|e| !e.1) {
            add(&mut begun.refs, entry, false);
        }
        for &entry in long.iter().filter(|e| !e.1) {
            add(&mut begun.refs, entry, true);
        }
        if start {
            if discard {
                for frame in self.frames.drain(..) {
                    events.push_back(Event::Free(frame.id));
                }
            } else {
                self.bump_all(events);
            }
            self.last_output = None;
        } else {
            // A picture that should have been shown before something already shown:
            // the picture order count has started over without the stream saying so.
            if h.pic_output && self.last_output.is_some_and(|last| poc <= last) {
                self.bump_all(events);
                self.last_output = None;
            }
            self.sweep(events);
            while self.crowded(sps, true) {
                if !self.bump(events) {
                    self.overflows += 1;
                    break;
                }
            }
        }
        self.next_id = self.next_id.wrapping_add(1);
        self.frames.push(Stored {
            id: begun.id,
            poc,
            mark: Mark::Short,
            output: false,
            latency: 0,
            trust: Trust::Broken,
            cover: 0,
            current: true,
            shown: None,
        });
        begun
    }

    /// The picture never became anything: it was not a starting point.
    pub fn abort(&mut self) {
        self.frames.retain(|f| !f.current);
        self.prev_tid0 = self.saved;
    }

    /// The picture is decoded (C.5.2.3). `shown` is `None` for a picture that
    /// is not to be shown.
    pub fn end(&mut self, sps: &Sps, trust: Trust, cover: u32, shown: Option<Shown>, events: &mut VecDeque<Event>) {
        let Some(current) = self.frames.iter().position(|f| f.current) else { return };
        let poc = self.frames[current].poc;
        if shown.is_some() {
            for frame in self.frames.iter_mut().filter(|f| f.output && f.poc > poc) {
                frame.latency += 1;
            }
        }
        let frame = &mut self.frames[current];
        (frame.current, frame.output, frame.latency) = (false, shown.is_some(), 0);
        (frame.trust, frame.cover, frame.shown) = (trust, cover, shown);
        while self.crowded(sps, false) && self.bump(events) {}
    }

    /// Should something be shown now? `full` also takes into account that memory is full.
    fn crowded(&self, sps: &Sps, full: bool) -> bool {
        let waiting = self.frames.iter().filter(|f| f.output).count();
        waiting > sps.reorder_pics()
            || sps.max_latency_pics().is_some_and(|most| self.frames.iter().any(|f| f.output && f.latency >= most))
            || full && self.frames.len() >= sps.dpb_size()
    }

    /// Shows the first picture in display order (C.5.2.4). False if
    /// none is waiting to be shown.
    fn bump(&mut self, events: &mut VecDeque<Event>) -> bool {
        let first = self.frames.iter().enumerate().filter(|(_, f)| f.output).min_by_key(|(_, f)| f.poc);
        let Some((index, _)) = first else { return false };
        let frame = &mut self.frames[index];
        frame.output = false;
        self.last_output = Some(frame.poc);
        if let Some(shown) = frame.shown.take() {
            events.push_back(Event::Show(shown));
        }
        if frame.mark == Mark::Unused && !frame.current {
            events.push_back(Event::Free(frame.id));
            self.frames.remove(index);
        }
        true
    }

    fn bump_all(&mut self, events: &mut VecDeque<Event>) {
        while self.bump(events) {}
        self.sweep(events);
    }

    /// Releases pictures that are neither to be shown nor references.
    fn sweep(&mut self, events: &mut VecDeque<Event>) {
        self.frames.retain(|frame| {
            let keep = frame.output || frame.mark != Mark::Unused || frame.current;
            if !keep {
                events.push_back(Event::Free(frame.id));
            }
            keep
        });
    }

    /// Shows everything that is waiting and releases all surfaces. The next picture must begin
    /// a new sequence.
    pub fn reset(&mut self, events: &mut VecDeque<Event>) {
        while self.bump(events) {}
        for frame in self.frames.drain(..) {
            events.push_back(Event::Free(frame.id));
        }
        (self.prev_tid0, self.last_output) = ((0, 0), None);
    }

    /// Something has been lost: what remains may be the wrong pictures.
    pub fn tear(&mut self) {
        for frame in &mut self.frames {
            frame.trust = frame.trust.min(Trust::Uncertain);
        }
    }
}

/// RefPicList0 and RefPicList1 for a slice (8.3.4), as positions in
/// the picture's reference picture set.
#[doc(hidden)]
pub fn ref_lists(h: &SliceHeader, before: &[u8], after: &[u8], long: &[u8]) -> [Vec<u8>; 2] {
    let total = before.len() + after.len() + long.len();
    let mut lists = [Vec::new(), Vec::new()];
    for (x, list) in lists.iter_mut().enumerate() {
        let count = usize::from(h.num_ref_idx_active[x]);
        if count == 0 || total == 0 {
            continue;
        }
        // (8-8) and (8-10): the three parts over and over again.
        let parts = if x == 0 { [before, after, long] } else { [after, before, long] };
        let temp: Vec<u8> = parts.iter().flat_map(|part| part.iter().copied()).cycle().take(count.max(total)).collect();
        *list = match &h.list_entries[x] {
            Some(entries) => entries.iter().map(|&entry| temp[usize::from(entry)]).collect(),
            None => temp[..count].to_vec(),
        };
    }
    lists
}
