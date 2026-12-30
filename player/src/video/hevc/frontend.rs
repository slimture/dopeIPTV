//! From packets to pictures: keeps track of parameters, builds one picture at
//! a time and says how far it can be trusted.
use std::collections::VecDeque;
use std::sync::Arc;

use super::dpb::{Dpb, ref_lists};
use super::nal::{MAX_NAL, Splitter};
use super::picture::{Colour, Event, Kind, Picture, Shown, Slice, Trust};
use super::pps::Pps;
use super::sei::{ContentLight, MasteringDisplay, PicTiming, Sei};
use super::slice::{SliceHeader, SliceType};
use super::sps::Sps;
use super::vps::Vps;
use crate::demux::Packet;
use crate::video::Raw;
use crate::video::dolby::Follower;

/// Parameters larger than this are not kept.
const MAX_PARAMETERS: usize = 16 << 10;
/// A picture may take this much in bytes and in slice segments.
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
    /// The packet where the first segment was.
    packet: u64,
    /// Some of the picture has been lost.
    damaged: bool,
    /// The address of the latest segment, in the order the CTUs are decoded.
    address: u32,
    /// The slice that dependent segments continue: position in `picture.slices`.
    independent: Option<usize>,
    /// The picture begins a new sequence.
    sequence_start: bool,
}

/// A starting point: pictures from it onwards in display order get
/// the level `level`, regardless of what older pictures are worth.
#[derive(Clone, Copy)]
struct Start {
    /// The mark that the pictures after the starting point carry (`RefPic::cover`).
    cover: u32,
    /// Picture order count of the starting point.
    threshold: i32,
    level: Trust,
    /// The stream has promised that the pictures become right (recovery point), whatever
    /// they point to from before the starting point.
    promised: bool,
}

pub struct Frontend {
    splitter: Splitter,
    vps: Vec<Option<Arc<Vps>>>,
    sps: Vec<Option<Arc<Sps>>>,
    pps: Vec<Option<PpsSlot>>,
    /// The sequence that the pictures belong to right now.
    active: Option<Arc<Sps>>,
    /// All PPSs for the sequence with that number, as long as nothing has changed.
    known: Option<(u8, Arc<[Raw]>)>,
    new_sequence: bool,
    /// SEI that belongs to the next picture.
    sei: Sei,
    /// What describes HDR applies until the next sequence begins.
    mastering_display: Option<MasteringDisplay>,
    content_light: Option<ContentLight>,
    preferred_transfer: Option<u8>,
    dolby: Follower,
    /// Where the started access unit began: time and packet.
    unit: Option<(Option<u64>, u64)>,
    /// A slice segment has come since then, whole or dropped.
    coded: bool,
    /// The packet that `push_nal` is working on: time and sequence number.
    sample: (Option<u64>, u64),
    /// The packet whose time has already gone to a picture.
    timed: Option<u64>,
    building: Option<Building>,
    /// A slice segment has been dropped since the access unit began.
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
    /// The level for pictures that do not belong to any starting point.
    level: Trust,
    start: Option<Start>,
    covers: u32,
    /// The RASL pictures belong to an IRAP picture that began a sequence, and
    /// cannot be decoded (8.1.3).
    skip_rasl: bool,
    /// The sequence is over (end of sequence): the next picture begins a new one.
    ended: bool,
    /// Bytes per length in `push_sample`.
    length_size: usize,
    /// We wait this many pictures for a starting point before decoding anyway.
    pub patience: u32,
    /// Pictures skipped: while waiting for a starting point, and RASL pictures
    /// after a start.
    pub skipped: u64,
    /// Gaps in the stream that the packets have reported, and changes of sequence in the
    /// middle of a run of pictures.
    pub losses: u64,
    /// NAL units that could not be used.
    pub dropped: u64,
    /// Parameters for something we do not support (3D, screen content).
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
            vps: vec![None; 16],
            sps: vec![None; 16],
            pps: (0..64).map(|_| None).collect(),
            active: None,
            known: None,
            new_sequence: false,
            sei: Sei::default(),
            mastering_display: None,
            content_light: None,
            preferred_transfer: None,
            dolby: Follower::default(),
            unit: None,
            coded: false,
            sample: (None, 0),
            timed: None,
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
            start: None,
            covers: 0,
            skip_rasl: false,
            ended: false,
            length_size: 4,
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

    /// The track's settings from Matroska or MP4 (hvcC, ISO/IEC
    /// 14496-15): the parameters, and how many bytes each length takes in
    /// `push_sample`. False if they could not be read.
    pub fn configure(&mut self, private: &[u8]) -> bool {
        if private.starts_with(&[0, 0, 1]) || private.starts_with(&[0, 0, 0, 1]) {
            self.settle();
            self.splitter.push(private, None);
            self.splitter.finish();
            self.settle();
            self.splitter = Splitter::default();
            self.loose_parameters();
            return true;
        }
        let Some(&[sizes, arrays]) = private.get(21..23) else { return false };
        self.length_size = usize::from(sizes & 3) + 1;
        let mut rest = &private[23..];
        for _ in 0..arrays {
            let Some(&[_, high, low]) = rest.get(..3) else { return false };
            rest = &rest[3..];
            for _ in 0..u16::from_be_bytes([high, low]) {
                let Some(&[high, low]) = rest.get(..2) else { return false };
                let Some(nal) = rest.get(2..2 + usize::from(u16::from_be_bytes([high, low]))) else { return false };
                rest = &rest[2 + nal.len()..];
                self.push_nal(nal, None);
            }
        }
        self.loose_parameters();
        true
    }

    /// The parameters in the track's settings do not belong to any picture, but
    /// what was said about HDR applies to the first one.
    fn loose_parameters(&mut self) {
        (self.unit, self.coded, self.spoiled) = (None, false, false);
    }

    /// A whole access unit where each NAL unit is preceded by its length,
    /// as in Matroska and MP4.
    pub fn push_sample(&mut self, data: &[u8], pts: Option<u64>) {
        let mut rest = data;
        while !rest.is_empty() {
            let unit = rest.split_at_checked(self.length_size).and_then(|(length, tail)| {
                tail.split_at_checked(length.iter().fold(0usize, |value, &byte| value << 8 | usize::from(byte)))
            });
            let Some((nal, tail)) = unit else {
                // The length reaches further than the packet: the rest is lost.
                self.settle();
                self.dropped += 1;
                self.spoil();
                break;
            };
            self.push_nal(nal, pts);
            rest = tail;
        }
        self.end_of_access_unit();
    }

    /// The access unit is over: the picture does not need to wait for the next unit.
    /// In a byte stream the last thing that came in is then a whole unit.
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

    /// Nothing more is coming: show what is waiting and start over from the beginning.
    fn end_of_stream(&mut self) {
        self.finish_picture();
        self.restart();
        self.forget_unit();
    }

    /// Empties the decoded picture buffer and waits for a new starting point.
    fn restart(&mut self) {
        self.dpb.reset(&mut self.events);
        (self.waiting, self.waited, self.ended) = (true, 0, false);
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
                self.end_of_stream();
            }
        }
    }

    /// Times the decoded picture buffer was full of references, more than the stream may have.
    pub fn overflows(&self) -> u64 {
        self.dpb.overflows
    }

    /// Finishes what has already been fed in, if `next` has not got to it.
    fn settle(&mut self) {
        while self.step() {}
        if std::mem::take(&mut self.finishing) {
            self.end_of_stream();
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
        let &[head, second, ..] = nal else { return };
        // forbidden_zero_bit, or a temporal layer that does not exist.
        if head & 0x80 != 0 || second & 7 == 0 || nal.len() > MAX_NAL {
            self.dropped += 1;
            return self.spoil();
        }
        // Layers other than the first (more views, scalability) are not decoded.
        if head & 1 != 0 || second >> 3 != 0 {
            return;
        }
        match head >> 1 {
            0..=9 | 16..=21 => {
                self.slice(nal, pts, packet);
                self.coded = true;
            }
            // A delimiter always begins a new access unit. The others do
            // so when they follow the last slice segment of the picture (7.4.2.4.4),
            // but they may also be in the middle of a picture: the next segment decides.
            kind @ (32..=35 | 39 | 41..=44 | 48..=55) => {
                if kind == 35 {
                    self.finish_picture();
                }
                if self.coded || kind == 35 {
                    self.forget_unit();
                }
                self.unit.get_or_insert((pts, packet));
                match kind {
                    32 => self.video_parameters(nal),
                    33 => self.sequence_parameters(nal),
                    34 => self.picture_parameters(nal),
                    39 => Sei::parse(nal, &mut self.sei),
                    _ => {}
                }
            }
            // End of the sequence or the stream: the next picture begins a new one.
            36 | 37 => {
                self.finish_picture();
                self.forget_unit();
                self.ended = true;
            }
            // SEI after the picture: the checksum that the decoded picture must have.
            40 => {
                let mut sei = Sei::default();
                Sei::parse(nal, &mut sei);
                if let (Some(building), Some(hash)) = (&mut self.building, sei.hash) {
                    building.picture.hash = Some(hash);
                }
            }
            // Dolby Vision's information about the picture, which comes after it.
            62 => {
                if let Some(Building { picture, .. }) = &mut self.building {
                    let (sps, colour) = (&picture.sps, &mut picture.colour);
                    let ten = (sps.bit_depth_luma, sps.bit_depth_chroma) == (10, 10)
                        && (colour.primaries, colour.transfer(), colour.matrix, colour.full_range) == (9, 16, 9, false);
                    colour.dolby = self.dolby.next(nal, ten);
                }
            }
            // Reserved types must be skipped (7.4.2.2).
            _ => {}
        }
    }

    fn video_parameters(&mut self, nal: &[u8]) {
        match Vps::parse(nal) {
            Ok(vps) if nal.len() <= MAX_PARAMETERS => {
                let slot = &mut self.vps[usize::from(vps.id)];
                if slot.as_deref() != Some(&vps) {
                    *slot = Some(Arc::new(vps));
                }
            }
            _ => self.dropped += 1,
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
            Err(super::bits::Fault::Unsupported(_)) => self.unsupported += 1,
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

    /// The parameters a slice segment points to. A PPS cannot be parsed
    /// until its sequence is known.
    fn parameters(&mut self, nal: &[u8]) -> Option<(Arc<Sps>, Arc<Pps>)> {
        let slot = self.pps[usize::from(SliceHeader::pps_id(nal).ok()?)].as_mut()?;
        let sps = self.sps[usize::from(slot.sps_id)].clone()?;
        if !slot.parsed.as_ref().is_some_and(|(used, _)| Arc::ptr_eq(used, &sps)) {
            let parsed = Pps::parse(&slot.raw, &sps);
            if matches!(parsed, Err(super::bits::Fault::Unsupported(_))) {
                self.unsupported += 1;
            }
            slot.parsed = Some((sps.clone(), parsed.ok().map(Arc::new)));
        }
        let pps = slot.parsed.as_ref()?.1.clone()?;
        Some((sps, pps))
    }

    /// A slice segment was lost: the picture it belonged to is not whole,
    /// and segments that continue it cannot be parsed.
    fn spoil(&mut self) {
        (self.coded, self.spoiled) = (true, true);
        if let Some(building) = &mut self.building {
            (building.damaged, building.independent) = (true, None);
        }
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

    fn slice(&mut self, nal: &[u8], pts: Option<u64>, packet: u64) {
        let Some((sps, pps)) = self.parameters(nal) else {
            self.dropped += 1;
            return self.spoil();
        };
        // A dependent segment belongs to the slice before it in the same picture.
        let building = self.building.as_ref().filter(|b| Arc::ptr_eq(&b.picture.pps, &pps));
        let previous = building.and_then(|b| Some(&b.picture.slices[b.independent?].header));
        let Ok(header) = SliceHeader::parse(nal, &sps, &pps, previous) else {
            self.dropped += 1;
            return self.spoil();
        };
        // A new picture begins with its first segment. If that has been
        // lost, it shows in the addresses starting over.
        let address = pps.tiles.rs_to_ts[header.slice_segment_address as usize];
        let same = !header.first_slice_segment_in_pic
            && building.is_some_and(|b| {
                let first = &b.picture.slices[0].header;
                first.pic_order_cnt_lsb == header.pic_order_cnt_lsb
                    && first.nal_unit_type == header.nal_unit_type
                    && address > b.address
            });
        if same {
            // What came before the segment was in the middle of the picture.
            self.sei = Sei::default();
            if let Some((_, packet)) = self.unit.take() {
                self.timed = Some(packet);
            }
        } else {
            self.finish_picture();
            // If the picture begins from the start, the segments that were dropped belonged to
            // another picture, and the time and SEI with them.
            if self.spoiled && header.first_slice_segment_in_pic {
                self.forget_unit();
            }
            self.spoiled = false;
            let (unit_pts, unit_packet) = self.unit.take().unwrap_or((pts, packet));
            let pts = unit_pts.filter(|_| self.timed != Some(unit_packet));
            self.timed = Some(unit_packet);
            self.begin_picture(&header, sps, pps, pts, packet);
        }
        let Some(building) = &mut self.building else { return };
        self.spread |= packet != building.packet;
        let picture = &mut building.picture;
        if picture.slices.len() == MAX_SLICES || picture.data.len() + nal.len() > MAX_PICTURE {
            self.dropped += 1;
            (building.damaged, building.independent) = (true, None);
            return;
        }
        picture.data.extend([0, 0, 1]);
        let start = picture.data.len();
        picture.data.extend(nal);
        let ref_lists = ref_lists(&header, &picture.st_curr_before, &picture.st_curr_after, &picture.lt_curr);
        building.address = address;
        if !header.dependent_slice_segment {
            building.independent = Some(picture.slices.len());
        }
        picture.slices.push(Slice { nal: start..picture.data.len(), header, ref_lists });
    }

    fn begin_picture(&mut self, header: &SliceHeader, sps: Arc<Sps>, pps: Arc<Pps>, pts: Option<u64>, packet: u64) {
        let sei = std::mem::take(&mut self.sei);
        let irap = header.irap();
        let ended = std::mem::take(&mut self.ended);
        let changed = !self.active.as_ref().is_some_and(|active| Arc::ptr_eq(active, &sps) || **active == *sps);
        // A new sequence must begin with an IRAP picture. Otherwise something has been
        // lost, and the old content cannot be built upon.
        if !irap && (changed || ended) && !self.waiting {
            self.losses += 1;
            self.restart();
        }
        self.new_sequence |= changed;
        self.active = Some(sps.clone());
        if self.waiting && !(irap || sei.recovery_point.is_some() || header.slice_type == SliceType::I) {
            if self.waited < self.patience {
                self.waited += 1;
                self.skipped += 1;
                return;
            }
            // No starting point came. Decode anyway, but promise nothing.
            self.run();
        }
        // NoRaslOutputFlag (8.1.3): IDR and BLA always begin a sequence,
        // and CRA does so first in the stream and after an end.
        let cra = header.nal_unit_type == 21;
        let sequence_start = irap && (!cra || self.waiting || ended || changed);
        if irap {
            self.skip_rasl = sequence_start;
        } else if header.rasl() && self.skip_rasl {
            self.skipped += 1;
            return;
        }
        // NoOutputOfPriorPicsFlag (C.5.2.2). For a CRA picture that starts over
        // without the sequence having ended nothing is said: show what is waiting.
        let discard = if cra { ended } else { header.no_output_of_prior_pics };
        let begun = self.dpb.begin(header, &sps, sequence_start, discard, &mut self.events);
        if sequence_start {
            (self.mastering_display, self.content_light, self.preferred_transfer) = (None, None, None);
            self.dolby = Follower::default();
        }
        self.mastering_display = sei.mastering_display.or(self.mastering_display);
        self.content_light = sei.content_light.or(self.content_light);
        self.preferred_transfer = sei.preferred_transfer.or(self.preferred_transfer);
        let mut colour = Colour {
            mastering_display: self.mastering_display,
            content_light: self.content_light,
            preferred_transfer: self.preferred_transfer,
            dolby: self.dolby.before(),
            ..Colour::default()
        };
        if let Some(vui) = &sps.vui {
            (colour.primaries, colour.transfer, colour.matrix) = (vui.colour_primaries, vui.transfer_characteristics, vui.matrix_coeffs);
            (colour.full_range, colour.chroma_loc) = (vui.full_range, vui.chroma_loc);
        }
        let picture = Picture {
            id: begun.id,
            nal_unit_type: header.nal_unit_type,
            temporal_id: header.temporal_id,
            irap,
            idr: header.idr(),
            no_rasl_output: sequence_start,
            kind: Kind::I,
            known: self.known(sps.id),
            vps: self.vps[usize::from(sps.vps_id)].clone(),
            pic_timing: sei.pic_timing.and_then(|raw| PicTiming::parse(&raw, &sps)),
            recovery_point: sei.recovery_point,
            sps,
            pps,
            new_sequence: false,
            poc: begun.poc,
            pts,
            trust: Trust::Broken,
            output: header.pic_output,
            hash: None,
            colour,
            refs: begun.refs,
            st_curr_before: begun.st_curr_before,
            st_curr_after: begun.st_curr_after,
            lt_curr: begun.lt_curr,
            slices: Vec::new(),
            data: Vec::new(),
        };
        let damaged = self.tearing || !header.first_slice_segment_in_pic;
        self.building = Some(Building { picture, packet, damaged, address: 0, independent: None, sequence_start });
    }

    /// Start decoding. Pictures that do not belong to any starting point are broken.
    fn run(&mut self) {
        (self.waiting, self.waited) = (false, 0);
        (self.level, self.start) = (Trust::Broken, None);
    }

    /// Something has been lost: no starting point applies any longer.
    fn lose(&mut self) {
        self.losses += 1;
        if !self.waiting {
            self.level = self.start.map_or(self.level, |start| start.level).min(Trust::Uncertain);
            self.start = None;
            self.dpb.tear();
        }
    }

    /// The picture is over: decide how far it can be trusted, hand it
    /// out and let the decoded picture buffer do its part.
    fn finish_picture(&mut self) {
        let Some(Building { mut picture, damaged, sequence_start, .. }) = self.building.take() else { return };
        let kinds = picture.slices.iter().map(|s| match s.header.slice_type {
            SliceType::B => Kind::B,
            SliceType::P => Kind::P,
            SliceType::I => Kind::I,
        });
        picture.kind = kinds.max().unwrap_or(Kind::I);
        let intra = picture.kind == Kind::I;
        let whole = !damaged && !picture.slices.is_empty();
        // Is this a starting point, and if so, what does it promise?
        let recovery = picture.recovery_point;
        let level = if picture.irap || recovery.is_some() {
            Some(Trust::Safe)
        } else if intra && whole {
            Some(Trust::Probable)
        } else {
            None
        };
        if self.waiting {
            if level.is_none() && self.waited < self.patience {
                // It was not a starting point: the picture had more than I slices.
                self.dpb.abort();
                self.waited += 1;
                self.skipped += 1;
                return;
            }
            self.run();
        }
        let now = self.start.map_or(self.level, |start| start.level);
        let cut = recovery.is_some_and(|r| r.broken_link);
        if let Some(level) = level.filter(|&level| sequence_start || cut || level > now) {
            // Older pictures keep the level they had, unless they belong to
            // another stream.
            self.level = if cut || sequence_start { Trust::Broken } else { now };
            self.covers = self.covers.wrapping_add(1).max(1);
            let threshold = match recovery {
                _ if sequence_start => i32::MIN,
                Some(recovery) if !picture.irap => picture.poc.saturating_add(recovery.recovery_poc_cnt),
                _ => picture.poc,
            };
            let promised = recovery.is_some() && !picture.irap;
            self.start = Some(Start { cover: self.covers, threshold, level, promised });
        }
        let start = self.start.filter(|start| picture.poc >= start.threshold);
        let own = match start {
            _ if intra => Trust::Safe,
            Some(start) => start.level.min(taint(&picture, start.promised.then_some(start.cover))),
            None => self.level.min(taint(&picture, None)),
        };
        picture.trust = if whole { own } else { Trust::Broken };
        picture.new_sequence = std::mem::take(&mut self.new_sequence);
        let shown = picture.output.then(|| Shown {
            id: picture.id,
            pts: picture.pts,
            poc: picture.poc,
            trust: picture.trust,
            irap: picture.irap,
            key: picture.irap || recovery.is_some_and(|r| r.recovery_poc_cnt == 0),
            kind: picture.kind,
            pic_timing: picture.pic_timing,
            colour: picture.colour.clone(),
            sps: picture.sps.clone(),
        });
        let (sps, trust) = (picture.sps.clone(), picture.trust);
        self.events.push_back(Event::Decode(Box::new(picture)));
        self.dpb.end(&sps, trust, start.map_or(0, |start| start.cover), shown, &mut self.events);
    }
}

/// The worst among the pictures that the picture may point to. With `cover` only
/// pictures that belong to that starting point are counted; otherwise a missing
/// picture is the same as a broken one.
fn taint(picture: &Picture, cover: Option<u32>) -> Trust {
    let lists = [&picture.st_curr_before, &picture.st_curr_after, &picture.lt_curr];
    let mut trust = Trust::Safe;
    for &index in lists.into_iter().flatten() {
        let entry = &picture.refs[usize::from(index)];
        match cover {
            Some(cover) if entry.id.is_none() || entry.cover != cover => {}
            _ => trust = trust.min(entry.trust),
        }
    }
    trust
}
