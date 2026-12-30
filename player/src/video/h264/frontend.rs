//! From packets to pictures: keeps track of parameters, builds one picture at
//! a time and says how far it can be trusted.
use std::collections::VecDeque;
use std::sync::Arc;

use super::dpb::Dpb;
use super::nal::{MAX_NAL, Splitter};
use super::picture::{Event, Kind, Picture, RefFrame, Shown, Slice, Structure, Trust};
use super::pps::Pps;
use super::sei::{PicTiming, Sei};
use super::slice::{Marking, Mmco, SliceHeader, SliceType};
use super::sps::Sps;
use crate::demux::Packet;
use crate::video::Raw;

/// Parameters larger than this are not kept.
const MAX_PARAMETERS: usize = 8 << 10;
/// A picture may take this much in bytes and in slices.
const MAX_PICTURE: usize = 2 * MAX_NAL;
const MAX_SLICES: usize = 2048;

struct PpsSlot {
    raw: Vec<u8>,
    sps_id: u8,
    /// The parsed form, and the sequence it was parsed against. `None` if it failed.
    parsed: Option<(Arc<Sps>, Option<Arc<Pps>>)>,
}

/// The picture being collected.
struct Building {
    picture: Picture,
    first: SliceHeader,
    /// The packet where the first slice was.
    packet: u64,
    /// Some of the picture has been lost.
    damaged: bool,
    /// The decoded picture buffer was emptied of old content for the picture.
    emptied: bool,
    /// The old content of the decoded picture buffer is behind a marker that the picture set.
    fenced: bool,
    /// The first field of the picture was lost.
    orphan: bool,
}

/// A starting point: pictures from it onwards in display order get
/// the level `level`, regardless of what older pictures are worth.
#[derive(Clone, Copy)]
struct Start {
    /// The mark that the pictures after the starting point carry (`RefField::cover`).
    cover: u32,
    /// Picture order count of the starting point.
    threshold: i32,
    level: Trust,
}

pub struct Frontend {
    splitter: Splitter,
    sps: Vec<Option<Arc<Sps>>>,
    pps: Vec<Option<PpsSlot>>,
    /// The sequence that the pictures belong to right now.
    active: Option<Arc<Sps>>,
    /// All PPSs for the sequence with that number, as long as nothing has changed.
    known: Option<(u8, Arc<[Raw]>)>,
    new_sequence: bool,
    /// SEI that belongs to the next picture.
    sei: Sei,
    /// Where the started access unit began: time and packet.
    unit: Option<(Option<u64>, u64)>,
    /// A slice has come since then, whole or dropped.
    coded: bool,
    /// The packet that `push_nal` is working on: time and sequence number.
    sample: (Option<u64>, u64),
    /// The packet whose time has already gone to a picture.
    timed: Option<u64>,
    /// The first slice of the latest picture, also when the picture is skipped.
    last: Option<(SliceHeader, Arc<Pps>)>,
    building: Option<Building>,
    /// A slice has been dropped since the access unit began.
    spoiled: bool,
    /// The packet being parsed now has a gap.
    tearing: bool,
    /// Some picture has been spread over more than one packet.
    spread: bool,
    dpb: Dpb,
    events: VecDeque<Event>,
    /// `finish` has been called, but the end is not handed out yet.
    finishing: bool,
    /// No starting point has been seen yet: the pictures are skipped.
    waiting: bool,
    waited: u32,
    /// The level for pictures that do not belong to any starting point, and whether everything
    /// they point to is to be counted.
    level: Trust,
    lost: bool,
    /// The decoded picture buffer may hold pictures from before a loss.
    stale: bool,
    /// Something has been lost since the latest picture began.
    torn: bool,
    /// Which kind of field has come last in the pairs.
    second: Option<Structure>,
    start: Option<Start>,
    /// The starting point is a guess at a field waiting for its pair.
    unpaired: bool,
    /// The starting point that the old content of the decoded picture buffer is waiting for: the
    /// pictures before it in display order may need it, but no others.
    owner: Option<u32>,
    covers: u32,
    /// frame_num for the recovery point we are waiting for (recovery_frame_cnt).
    armed: Option<u32>,
    /// We wait this many pictures for a starting point before decoding anyway.
    pub patience: u32,
    /// Pictures skipped while waiting for a starting point.
    pub skipped: u64,
    /// Gaps in the stream: those that the packets have reported and those noticed
    /// by missing pictures.
    pub losses: u64,
    /// NAL units that could not be used.
    pub dropped: u64,
    /// NAL units of kinds we do not support (partitioned slices).
    pub unsupported: u64,
}

impl Default for Frontend {
    fn default() -> Self {
        Self::new()
    }
}

impl Frontend {
    pub fn new() -> Self {
        Self {
            splitter: Splitter::default(),
            sps: vec![None; 32],
            pps: (0..256).map(|_| None).collect(),
            active: None,
            known: None,
            new_sequence: false,
            sei: Sei::default(),
            unit: None,
            coded: false,
            sample: (None, 0),
            timed: None,
            last: None,
            building: None,
            spoiled: false,
            tearing: false,
            spread: false,
            dpb: Dpb::default(),
            events: VecDeque::new(),
            finishing: false,
            waiting: true,
            waited: 0,
            level: Trust::Broken,
            lost: true,
            stale: false,
            torn: false,
            second: None,
            start: None,
            unpaired: false,
            owner: None,
            covers: 0,
            armed: None,
            patience: 120,
            skipped: 0,
            losses: 0,
            dropped: 0,
            unsupported: 0,
        }
    }

    /// A packet from a byte stream (Annex B), for example from a
    /// transport stream. Then fetch everything with `next`: the packet is parsed
    /// as the pictures are fetched, so that nothing piles up.
    pub fn push(&mut self, packet: &Packet) {
        self.settle();
        if packet.discontinuity {
            let whole = self.splitter.cut();
            self.settle();
            // The picture is whole only if the packets usually hold one whole picture each.
            if let Some(building) = &mut self.building {
                building.damaged |= !whole || self.spread;
            }
            self.hole();
        }
        if packet.torn && !self.spread {
            // The picture before is whole. This one gets what there is of it, and
            // the pictures after it have something to build on.
            let whole = self.splitter.cut();
            self.settle();
            if let Some(building) = &mut self.building {
                building.damaged |= !whole;
            }
            self.finish_picture();
            self.forget_unit();
            self.tearing = true;
            self.splitter.push(&packet.data, packet.pts);
            self.splitter.finish();
            self.settle();
            self.tearing = false;
            return self.hole();
        }
        if packet.torn {
            return self.discontinuity();
        }
        self.splitter.push(&packet.data, packet.pts);
    }

    /// A NAL unit without start code, for formats that store them one by one.
    /// `pts` is the time of the packet that the unit was in.
    pub fn push_nal(&mut self, nal: &[u8], pts: Option<u64>) {
        self.settle();
        if pts != self.sample.0 {
            self.sample = (pts, self.sample.1 + 1);
        }
        // Sequence numbers from the end, separate from those of the byte stream.
        self.nal(nal, pts, u64::MAX - self.sample.1);
    }

    /// The access unit is over: the picture does not need to wait for the next unit.
    /// After `push` this also applies to the last NAL unit of the packet, which otherwise
    /// waits for the next start code.
    pub fn end_of_access_unit(&mut self) {
        self.splitter.finish();
        self.settle();
        self.finish_picture();
        self.forget_unit();
        self.sample = (None, self.sample.1 + 1);
    }

    /// Something is missing before the next NAL unit. `push` does this itself for
    /// packets with `discontinuity`.
    pub fn discontinuity(&mut self) {
        self.settle();
        if let Some(building) = &mut self.building {
            building.damaged = true;
        }
        self.hole();
    }

    fn hole(&mut self) {
        self.finish_picture();
        self.forget_unit();
        self.lose();
    }

    /// The time and SEI that have been collected belonged to a picture that did not come.
    fn forget_unit(&mut self) {
        self.sei = Sei::default();
        if let Some((_, packet)) = self.unit.take() {
            self.timed = Some(packet);
        }
        (self.coded, self.spoiled) = (false, false);
    }

    /// The stream is over: everything waiting must go out, and all surfaces are released.
    /// Fetch the last of it with `next`.
    pub fn finish(&mut self) {
        self.splitter.finish();
        self.finishing = true;
    }

    /// Nothing more belongs with what has been. The next picture must be an
    /// IDR picture, or at least a starting point.
    fn end_of_sequence(&mut self) {
        self.finish_picture();
        self.restart();
        self.forget_unit();
    }

    /// Empties the decoded picture buffer and waits for a new starting point.
    fn restart(&mut self) {
        self.dpb.reset(&mut self.events);
        (self.waiting, self.waited, self.stale) = (true, 0, false);
        (self.owner, self.second, self.torn, self.unpaired) = (None, None, false, false);
    }

    /// The next event. `None` when everything fed in has been handed out.
    pub fn next(&mut self) -> Option<Event> {
        loop {
            if let Some(event) = self.events.pop_front() {
                return Some(event);
            }
            if !self.step() {
                if !std::mem::take(&mut self.finishing) {
                    return None;
                }
                self.end_of_sequence();
            }
        }
    }

    /// References that had to be thrown away because the stream held more than it may.
    pub fn overflows(&self) -> u64 {
        self.dpb.overflows
    }

    /// Finishes what has already been fed in, if `next` has not got to it.
    fn settle(&mut self) {
        while self.step() {}
        if std::mem::take(&mut self.finishing) {
            self.end_of_sequence();
        }
    }

    /// Handles the next NAL unit in the byte stream. False if there is no whole
    /// unit there.
    fn step(&mut self) -> bool {
        let mut splitter = std::mem::take(&mut self.splitter);
        let unit = splitter.next();
        let found = unit.is_some();
        if let Some(nal) = unit {
            self.nal(nal.data, nal.pts, nal.packet);
        }
        self.dropped += std::mem::take(&mut splitter.dropped);
        self.splitter = splitter;
        found
    }

    fn nal(&mut self, nal: &[u8], pts: Option<u64>, packet: u64) {
        let Some(&head) = nal.first() else { return };
        if head & 0x80 != 0 || nal.len() > MAX_NAL {
            self.dropped += 1;
            return self.spoil();
        }
        match head & 31 {
            1 | 5 => {
                self.slice(nal, pts, packet);
                self.coded = true;
            }
            // Partitioned slices (data partitioning) are not supported by any GPU.
            2..=4 => {
                self.unsupported += 1;
                self.spoil();
            }
            // These begin a new access unit when they follow a slice
            // (7.4.1.2.3), and a delimiter always does.
            kind @ (6..=9 | 14..=18) => {
                self.finish_picture();
                if self.coded || kind == 9 {
                    self.forget_unit();
                }
                self.unit.get_or_insert((pts, packet));
                match kind {
                    6 => Sei::parse(nal, &mut self.sei),
                    7 => self.sequence_parameters(nal),
                    8 => self.picture_parameters(nal),
                    _ => {}
                }
            }
            // End of the sequence or the stream.
            10 | 11 => self.end_of_sequence(),
            _ => {}
        }
    }

    fn sequence_parameters(&mut self, nal: &[u8]) {
        match Sps::parse(nal) {
            Ok(sps) if nal.len() <= MAX_PARAMETERS => {
                let slot = &mut self.sps[usize::from(sps.id)];
                // The same content again changes nothing.
                if slot.as_deref() != Some(&sps) {
                    *slot = Some(Arc::new(sps));
                }
            }
            _ => self.dropped += 1,
        }
    }

    fn picture_parameters(&mut self, nal: &[u8]) {
        match Pps::ids(nal) {
            Ok((id, sps_id)) if nal.len() <= MAX_PARAMETERS => {
                let slot = &mut self.pps[usize::from(id)];
                if slot.as_ref().is_none_or(|slot| slot.raw != nal) {
                    self.known = None;
                    *slot = Some(PpsSlot { raw: nal.to_vec(), sps_id, parsed: None });
                }
            }
            _ => self.dropped += 1,
        }
    }

    /// The parameters a slice points to. A PPS cannot be parsed until
    /// its sequence is known.
    fn parameters(&mut self, nal: &[u8]) -> Option<(Arc<Sps>, Arc<Pps>)> {
        let slot = self.pps[usize::from(SliceHeader::pps_id(nal).ok()?)].as_mut()?;
        let sps = self.sps[usize::from(slot.sps_id)].clone()?;
        if !slot.parsed.as_ref().is_some_and(|(used, _)| Arc::ptr_eq(used, &sps)) {
            slot.parsed = Some((sps.clone(), Pps::parse(&slot.raw, &sps).ok().map(Arc::new)));
        }
        let pps = slot.parsed.as_ref()?.1.clone()?;
        Some((sps, pps))
    }

    /// All PPSs that point to the sequence, as they were in the stream.
    fn known(&mut self, sps: u8) -> Arc<[Raw]> {
        if let Some((id, known)) = &self.known
            && *id == sps
        {
            return known.clone();
        }
        let known: Arc<[Raw]> = self.pps.iter().flatten().filter(|slot| slot.sps_id == sps).map(|slot| Raw::from(&slot.raw[..])).collect();
        self.known = Some((sps, known.clone()));
        known
    }

    /// A slice was lost: the picture it belonged to is not whole.
    fn spoil(&mut self) {
        (self.coded, self.spoiled) = (true, true);
        if let Some(building) = &mut self.building {
            building.damaged = true;
        }
    }

    fn slice(&mut self, nal: &[u8], pts: Option<u64>, packet: u64) {
        let Some((sps, pps)) = self.parameters(nal) else {
            self.dropped += 1;
            return self.spoil();
        };
        let Ok(header) = SliceHeader::parse(nal, &sps, &pps) else {
            self.dropped += 1;
            return self.spoil();
        };
        // Extra copies of the picture (redundant pictures) are not needed.
        if header.redundant_pic_cnt > 0 {
            return;
        }
        // A new picture begins when the header differs (7.4.1.2.4), or
        // when the slices start over from the first macroblock.
        let same = self.last.as_ref().is_some_and(|(first, used)| {
            Arc::ptr_eq(used, &pps) && header.same_picture(first, &sps) && header.first_mb_in_slice != 0
        });
        if !same {
            self.finish_picture();
            // If the picture begins from the start, the slices that were dropped belonged to
            // another picture, and the time and SEI with them.
            if self.spoiled && header.first_mb_in_slice == 0 {
                self.forget_unit();
            }
            self.spoiled = false;
            let (unit_pts, unit_packet) = self.unit.take().unwrap_or((pts, packet));
            let pts = unit_pts.filter(|_| self.timed != Some(unit_packet));
            self.timed = Some(unit_packet);
            self.last = Some((header.clone(), pps.clone()));
            self.begin_picture(&header, sps, pps, pts, packet);
        }
        let Some(building) = &mut self.building else { return };
        self.spread |= packet != building.packet;
        let picture = &mut building.picture;
        if picture.slices.len() == MAX_SLICES || picture.data.len() + nal.len() > MAX_PICTURE {
            self.dropped += 1;
            building.damaged = true;
            return;
        }
        picture.data.extend([0, 0, 1]);
        let start = picture.data.len();
        picture.data.extend(nal);
        let ref_lists = self.dpb.lists(&header, &picture.sps);
        picture.slices.push(Slice { nal: start..picture.data.len(), header, ref_lists });
    }

    fn begin_picture(&mut self, header: &SliceHeader, sps: Arc<Sps>, pps: Arc<Pps>, pts: Option<u64>, packet: u64) {
        let sei = std::mem::take(&mut self.sei);
        if !self.active.as_ref().is_some_and(|active| Arc::ptr_eq(active, &sps) || **active == *sps) {
            // A new sequence must begin with an IDR picture. Otherwise something has
            // been lost, and the old content cannot be built upon.
            if !header.idr {
                self.losses += u64::from(self.active.is_some());
                self.restart();
            }
            self.new_sequence = true;
        }
        self.active = Some(sps.clone());
        if self.waiting && !(header.idr || sei.recovery_point.is_some() || header.slice_type.intra()) {
            if self.waited < self.patience {
                self.waited += 1;
                self.skipped += 1;
                return;
            }
            // No starting point came. Decode anyway, but promise nothing.
            self.run(Trust::Broken);
        }
        let mut begun = self.dpb.begin(header, &sps, &mut self.events);
        let gap = begun.gap;
        // A guessed start on a field only holds if the field gets its pair.
        // Otherwise half the picture that everything then builds on is missing.
        let alone = std::mem::take(&mut self.unpaired) && !begun.second_field;
        if gap > 0 && !sps.gaps_in_frame_num_value_allowed || alone {
            self.lose();
        }
        // A field of the kind that usually comes last in its pair, but
        // alone directly after a loss: the first field is gone,
        // and it was in the lists.
        let lone = !begun.second_field && header.nal_ref_idc != 0 && Some(begun.structure) == self.second;
        let orphan = std::mem::take(&mut self.torn) && lone;
        if header.idr {
            (self.stale, self.owner) = (false, None);
        }
        // A promised starting point after a loss must apply as if
        // decoding began there. The old content in memory does not belong to it,
        // and can be in the way in the lists and in the display order. But
        // the pictures before it in display order may need the old content: it
        // may stay behind a marker until they have come.
        let count = sei.recovery_point.map(|r| r.recovery_frame_cnt);
        let reached = self.armed == Some(header.frame_num) && header.nal_ref_idc != 0;
        let order = order(begun.structure, begun.poc);
        let promised = self.start.is_some_and(|start| self.owner == Some(start.cover) && order >= start.threshold);
        let emptied = self.stale && reached || promised && !begun.second_field;
        let fenced = !emptied && self.stale && count.is_some();
        if emptied {
            self.dpb.drop_old(&mut self.events);
            begun = self.dpb.begin(header, &sps, &mut self.events);
            if self.owner.take().is_some() {
                // What now comes from before the starting point has nothing
                // to fetch from.
                (self.level, self.lost) = (Trust::Broken, true);
            } else {
                self.stale = false;
            }
        } else if fenced {
            self.dpb.fence();
            self.stale = count != Some(0);
        }
        // The starting point and what it promises do not see the old content.
        self.dpb.view(!emptied && (promised || fenced && count == Some(0)));
        let picture = Picture {
            id: begun.id,
            structure: begun.structure,
            second_field: begun.second_field,
            idr: header.idr,
            nal_ref_idc: header.nal_ref_idc,
            kind: Kind::I,
            pic_timing: sei.pic_timing.and_then(|raw| PicTiming::parse(&raw, &sps).ok()),
            recovery_point: sei.recovery_point,
            known: self.known(sps.id),
            sps,
            pps,
            new_sequence: false,
            frame_num: header.frame_num,
            poc: begun.poc,
            pts,
            trust: Trust::Broken,
            gap,
            refs: begun.refs,
            slices: Vec::new(),
            data: Vec::new(),
        };
        let fenced = fenced && count == Some(0);
        self.building = Some(Building { picture, first: header.clone(), packet, damaged: self.tearing, emptied, fenced, orphan });
    }

    /// Start decoding. Pictures that do not belong to any starting point get `level`.
    fn run(&mut self, level: Trust) {
        (self.waiting, self.waited) = (false, 0);
        (self.level, self.lost, self.start, self.armed) = (level, true, None, None);
    }

    /// Something has been lost: no starting point applies any longer.
    fn lose(&mut self) {
        self.losses += 1;
        if !self.waiting {
            self.level = self.start.map_or(self.level, |start| start.level).min(Trust::Uncertain);
            (self.lost, self.stale, self.start, self.armed) = (true, true, None, None);
            (self.torn, self.owner, self.unpaired) = (true, None, false);
            self.dpb.tear();
        }
    }

    /// The picture is over: decide how far it can be trusted, hand it
    /// out and let the decoded picture buffer do its part.
    fn finish_picture(&mut self) {
        self.last = None;
        let Some(Building { mut picture, first, damaged, emptied, fenced, orphan, .. }) = self.building.take() else { return };
        let kinds = picture.slices.iter().map(|s| match s.header.slice_type {
            SliceType::B => Kind::B,
            SliceType::P | SliceType::Sp => Kind::P,
            SliceType::I | SliceType::Si => Kind::I,
        });
        picture.kind = kinds.max().unwrap_or(Kind::I);
        let intra = picture.kind == Kind::I;
        // The picture is whole if nothing has been dropped and it begins from the start.
        let whole = !damaged && picture.slices.first().is_some_and(|s| s.header.first_mb_in_slice == 0);
        let order = order(picture.structure, picture.poc);
        if picture.second_field {
            self.second = Some(picture.structure);
        }
        // A recovery point further ahead only applies if everything up
        // to it is whole.
        if !whole {
            self.armed = None;
        }
        // Is this a starting point, and if so, what does it promise?
        let recovery = picture.recovery_point;
        let reached = self.armed == Some(picture.frame_num) && picture.nal_ref_idc != 0;
        let promise = picture.idr || recovery.is_some_and(|r| r.recovery_frame_cnt == 0) || reached;
        // A field without its first field is nothing to start on.
        let guess = intra && whole && !orphan;
        let begins = if promise { Some(Trust::Safe) } else if guess { Some(Trust::Probable) } else { None };
        let later = recovery.filter(|r| r.recovery_frame_cnt > 0 && whole);
        if self.waiting {
            if begins.is_none() && later.is_none() && self.waited < self.patience {
                // It was not a starting point: the picture had more than I slices.
                self.dpb.abort();
                self.waited += 1;
                self.skipped += 1;
                return;
            }
            self.run(Trust::Broken);
        }
        let now = self.start.map_or(self.level, |start| start.level);
        let cut = recovery.is_some_and(|r| r.broken_link);
        if let Some(later) = later.filter(|_| now < Trust::Safe || cut) {
            self.armed = Some((picture.frame_num + later.recovery_frame_cnt) % picture.sps.max_frame_num());
        }
        if let Some(level) = begins.filter(|&level| picture.idr || cut || level > now) {
            // Older pictures keep the level they had, unless they belong to
            // another stream.
            if cut || emptied {
                (self.level, self.lost) = (Trust::Broken, true);
            } else if self.start.is_some() {
                (self.level, self.lost) = (now, fenced);
            }
            self.covers = self.covers.wrapping_add(1).max(1);
            let threshold = if picture.idr { i32::MIN } else { order };
            self.start = Some(Start { cover: self.covers, threshold, level });
            self.armed = None;
            self.owner = fenced.then_some(self.covers);
            self.unpaired = level < Trust::Safe && picture.structure != Structure::Frame && !picture.second_field;
        } else if fenced {
            self.dpb.unfence();
        }
        let start = self.start.filter(|start| order >= start.threshold);
        let own = match start {
            _ if intra => Trust::Safe,
            _ if orphan => Trust::Broken,
            Some(start) => start.level.min(taint(&picture, Some(start.cover), false)),
            // Without what the encoder still had behind the marker, the lists are wrong.
            None if self.owner.is_some() && !self.dpb.even() => Trust::Broken,
            None => self.level.min(taint(&picture, None, self.lost)),
        };
        picture.trust = if whole { own } else { Trust::Broken };
        picture.new_sequence = std::mem::take(&mut self.new_sequence);
        let shown = Shown {
            id: picture.id,
            pts: picture.pts,
            poc: [None; 2],
            trust: picture.trust,
            idr: picture.idr,
            key: picture.idr || recovery.is_some_and(|r| r.recovery_frame_cnt == 0),
            kind: picture.kind,
            field_coded: picture.structure != Structure::Frame,
            pic_struct: picture.pic_timing.as_ref().and_then(|t| t.pic_struct),
            sps: picture.sps.clone(),
        };
        let (sps, trust) = (picture.sps.clone(), picture.trust);
        self.events.push_back(Event::Decode(Box::new(picture)));
        self.dpb.end(&first, &sps, trust, start.map_or(0, |start| start.cover), shown, &mut self.events);
        // After a reset (MMCO 5) everything comes later in display order.
        if let (Marking::Adaptive(ops), Some(start)) = (&first.marking, &mut self.start)
            && ops.contains(&Mmco::Reset)
        {
            start.threshold = i32::MIN;
        }
    }
}

/// PicOrderCnt for the picture (8.2.1).
fn order(structure: Structure, poc: [i32; 2]) -> i32 {
    match structure {
        Structure::Frame => poc[0].min(poc[1]),
        Structure::Top => poc[0],
        Structure::Bottom => poc[1],
    }
}

/// The worst among the pictures that the slices' lists point to. With `cover`
/// only pictures that belong to that starting point are counted, and with `missing`
/// empty positions and pictures that never came are counted as broken.
fn taint(picture: &Picture, cover: Option<u32>, missing: bool) -> Trust {
    // A missing picture is not in the lists of B pictures when the picture order count
    // is of type 0, and a field that never came is not in any list.
    // The positions after them have then shifted, without it being visible which ones.
    let hidden = |f: &RefFrame| f.non_existing && picture.kind == Kind::B && picture.sps.pic_order_cnt_type == 0;
    let half = |f: &RefFrame| f.id != picture.id && f.fields.iter().any(|field| !field.decoded);
    if missing && picture.refs.iter().any(|f| hidden(f) || half(f)) {
        return Trust::Broken;
    }
    let mut trust = Trust::Safe;
    for entry in picture.slices.iter().flat_map(|s| s.ref_lists.iter().flatten()) {
        let frame = entry.and_then(|e| Some((e, picture.refs.get(usize::from(e.index))?))).filter(|(_, f)| !f.non_existing);
        let Some((entry, frame)) = frame else {
            if missing {
                return Trust::Broken;
            }
            continue;
        };
        let fields = match entry.part {
            Structure::Frame => &frame.fields[..],
            Structure::Top => &frame.fields[..1],
            Structure::Bottom => &frame.fields[1..],
        };
        for field in fields.iter().filter(|f| cover.is_none_or(|cover| f.cover == cover)) {
            trust = trust.min(field.trust);
        }
    }
    trust
}
