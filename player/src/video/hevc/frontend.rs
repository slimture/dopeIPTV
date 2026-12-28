//! Från paket till bilder: håller reda på parametrar, bygger en bild i
//! taget och säger hur mycket den går att lita på.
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

/// Större parametrar än så här sparas inte.
const MAX_PARAMETERS: usize = 16 << 10;
/// Så mycket får en bild ta i byte och i skivsegment.
const MAX_PICTURE: usize = 2 * MAX_NAL;
const MAX_SLICES: usize = 2048;

struct PpsSlot {
    raw: Vec<u8>,
    sps_id: u8,
    /// Tolkningen, och sekvensen den gjordes mot. `None` om den inte gick.
    parsed: Option<(Arc<Sps>, Option<Arc<Pps>>)>,
}

/// Bilden som håller på att samlas ihop.
struct Building {
    picture: Picture,
    /// Paketet där första segmentet låg.
    packet: u64,
    /// Något av bilden har gått förlorat.
    damaged: bool,
    /// Adressen för det senaste segmentet, i den ordning träden avkodas.
    address: u32,
    /// Skivan som beroende segment fortsätter på: plats i `picture.slices`.
    independent: Option<usize>,
    /// Bilden börjar en ny sekvens.
    sequence_start: bool,
}

/// En startpunkt: bilder från den och framåt i visningsordning får
/// nivån `level`, oavsett vad äldre bilder är värda.
#[derive(Clone, Copy)]
struct Start {
    /// Märket som bilderna efter startpunkten bär (`RefPic::cover`).
    cover: u32,
    /// Bildordning för startpunkten.
    threshold: i32,
    level: Trust,
    /// Strömmen har lovat att bilderna blir rätt (recovery point), vad
    /// de än pekar på från före startpunkten.
    promised: bool,
}

pub struct Frontend {
    splitter: Splitter,
    vps: Vec<Option<Arc<Vps>>>,
    sps: Vec<Option<Arc<Sps>>>,
    pps: Vec<Option<PpsSlot>>,
    /// Sekvensen som bilderna hör till just nu.
    active: Option<Arc<Sps>>,
    /// Alla PPS till sekvensen med det numret, så länge inget har ändrats.
    known: Option<(u8, Arc<[Raw]>)>,
    new_sequence: bool,
    /// SEI som hör till nästa bild.
    sei: Sei,
    /// Det som beskriver HDR gäller tills nästa sekvens börjar.
    mastering_display: Option<MasteringDisplay>,
    content_light: Option<ContentLight>,
    preferred_transfer: Option<u8>,
    dolby: Follower,
    /// Var den påbörjade åtkomstenheten började: tid och paket.
    unit: Option<(Option<u64>, u64)>,
    /// Ett skivsegment har kommit sedan dess, helt eller tappat.
    coded: bool,
    /// Paketet som `push_nal` håller på med: tid och löpnummer.
    sample: (Option<u64>, u64),
    /// Paketet vars tid redan har gått till en bild.
    timed: Option<u64>,
    building: Option<Building>,
    /// Ett skivsegment har tappats sedan åtkomstenheten började.
    spoiled: bool,
    /// Paketet som tolkas nu har en lucka.
    tearing: bool,
    /// Någon bild har legat i mer än ett paket.
    spread: bool,
    dpb: Dpb,
    events: VecDeque<Event>,
    /// `finish` är anropad, men slutet är inte utlämnat än.
    finishing: bool,
    /// Ingen startpunkt har setts än: bilderna hoppas över.
    waiting: bool,
    waited: u32,
    /// Nivån för bilder som inte hör till någon startpunkt.
    level: Trust,
    start: Option<Start>,
    covers: u32,
    /// RASL-bilderna hör till en IRAP-bild som började en sekvens, och
    /// går inte att avkoda (8.1.3).
    skip_rasl: bool,
    /// Sekvensen är slut (end of sequence): nästa bild börjar en ny.
    ended: bool,
    /// Byte per längd i `push_sample`.
    length_size: usize,
    /// Så många bilder väntar vi på en startpunkt innan vi avkodar ändå.
    pub patience: u32,
    /// Bilder som hoppats över: i väntan på en startpunkt, och RASL-bilder
    /// efter en start.
    pub skipped: u64,
    /// Hål i strömmen som paketen har anmält, och byten av sekvens mitt
    /// i en följd av bilder.
    pub losses: u64,
    /// NAL-enheter som inte gick att använda.
    pub dropped: u64,
    /// Parametrar för något vi inte stöder (3D, skärminnehåll).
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

    /// Ett paket ur en byteström (bilaga B), till exempel från en
    /// transportström. Hämta sedan allt med `next`: paketet tolkas efter
    /// hand som bilderna hämtas, så att inget hinner samlas på hög.
    pub fn push(&mut self, packet: &Packet) {
        self.settle();
        if packet.discontinuity {
            let whole = self.splitter.cut();
            self.settle();
            // Bilden är hel bara om paketen brukar hålla en hel bild var.
            if let Some(building) = &mut self.building {
                building.damaged |= !whole || self.spread;
            }
            self.hole();
        }
        if packet.torn && !self.spread {
            // Bilden före är hel. Den här får det som finns av den, och
            // bilderna efter den har något att bygga på.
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

    /// En NAL-enhet utan startkod, för format som lagrar dem en och en.
    /// `pts` är tiden för paketet som enheten låg i.
    pub fn push_nal(&mut self, nal: &[u8], pts: Option<u64>) {
        self.settle();
        if pts != self.sample.0 {
            self.sample = (pts, self.sample.1 + 1);
        }
        // Löpnummer bakifrån, skilda från byteströmmens.
        self.nal(nal, pts, u64::MAX - self.sample.1);
    }

    /// Spårets inställningar ur Matroska eller MP4 (hvcC, ISO/IEC
    /// 14496-15): parametrarna, och hur många byte varje längd tar i
    /// `push_sample`. Falskt om de inte gick att läsa.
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

    /// Parametrarna i spårets inställningar hör inte till någon bild, men
    /// det som stod om HDR gäller den första.
    fn loose_parameters(&mut self) {
        (self.unit, self.coded, self.spoiled) = (None, false, false);
    }

    /// En hel åtkomstenhet där varje NAL-enhet har sin längd före sig,
    /// som i Matroska och MP4.
    pub fn push_sample(&mut self, data: &[u8], pts: Option<u64>) {
        let mut rest = data;
        while !rest.is_empty() {
            let unit = rest.split_at_checked(self.length_size).and_then(|(length, tail)| {
                tail.split_at_checked(length.iter().fold(0usize, |value, &byte| value << 8 | usize::from(byte)))
            });
            let Some((nal, tail)) = unit else {
                // Längden räcker längre än paketet: resten är förlorat.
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

    /// Åtkomstenheten är slut: bilden behöver inte vänta på nästa enhet.
    /// I en byteström är det sista som kom in då en hel enhet.
    pub fn end_of_access_unit(&mut self) {
        self.splitter.finish();
        self.settle();
        self.finish_picture();
        self.forget_unit();
        self.sample = (None, self.sample.1 + 1);
    }

    /// Något saknas före nästa NAL-enhet. `push` gör det här själv för
    /// paket med `discontinuity`.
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

    /// Tiden och SEI som har samlats hörde till en bild som inte kom.
    fn forget_unit(&mut self) {
        self.sei = Sei::default();
        if let Some((_, packet)) = self.unit.take() {
            self.timed = Some(packet);
        }
        (self.coded, self.spoiled) = (false, false);
    }

    /// Strömmen är slut: allt som väntar ska ut, och alla ytor släpps.
    /// Hämta det sista med `next`.
    pub fn finish(&mut self) {
        self.splitter.finish();
        self.finishing = true;
    }

    /// Inget mer kommer: visa det som väntar och börja om från början.
    fn end_of_stream(&mut self) {
        self.finish_picture();
        self.restart();
        self.forget_unit();
    }

    /// Tömmer bildminnet och väntar på en ny startpunkt.
    fn restart(&mut self) {
        self.dpb.reset(&mut self.events);
        (self.waiting, self.waited, self.ended) = (true, 0, false);
    }

    /// Nästa händelse. `None` när allt som är inmatat är utlämnat.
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

    /// Gånger bildminnet var fullt av referenser, fler än strömmen får ha.
    pub fn overflows(&self) -> u64 {
        self.dpb.overflows
    }

    /// Gör färdigt det som redan är inmatat, om `next` inte har hunnit.
    fn settle(&mut self) {
        while self.step() {}
        if std::mem::take(&mut self.finishing) {
            self.end_of_stream();
        }
    }

    /// Tar hand om nästa NAL-enhet i byteströmmen. Falskt om ingen hel
    /// enhet finns där.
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
        // forbidden_zero_bit, eller ett tidslager som inte finns.
        if head & 0x80 != 0 || second & 7 == 0 || nal.len() > MAX_NAL {
            self.dropped += 1;
            return self.spoil();
        }
        // Andra lager än det första (fler vyer, skalbarhet) avkodas inte.
        if head & 1 != 0 || second >> 3 != 0 {
            return;
        }
        match head >> 1 {
            0..=9 | 16..=21 => {
                self.slice(nal, pts, packet);
                self.coded = true;
            }
            // En avgränsare börjar alltid en ny åtkomstenhet. De andra gör
            // det när de följer på bildens sista skivsegment (7.4.2.4.4),
            // men de får också stå mitt i en bild: nästa segment avgör.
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
            // Slut på sekvensen eller strömmen: nästa bild börjar en ny.
            36 | 37 => {
                self.finish_picture();
                self.forget_unit();
                self.ended = true;
            }
            // SEI efter bilden: summan som den avkodade bilden ska ha.
            40 => {
                let mut sei = Sei::default();
                Sei::parse(nal, &mut sei);
                if let (Some(building), Some(hash)) = (&mut self.building, sei.hash) {
                    building.picture.hash = Some(hash);
                }
            }
            // Dolby Visions uppgifter om bilden, som ligger efter den.
            62 => {
                if let Some(Building { picture, .. }) = &mut self.building {
                    let (sps, colour) = (&picture.sps, &mut picture.colour);
                    let ten = (sps.bit_depth_luma, sps.bit_depth_chroma) == (10, 10)
                        && (colour.primaries, colour.transfer(), colour.matrix, colour.full_range) == (9, 16, 9, false);
                    colour.dolby = self.dolby.next(nal, ten);
                }
            }
            // Reserverade typer ska hoppas över (7.4.2.2).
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
                // Samma innehåll igen ändrar ingenting.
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

    /// Parametrarna ett skivsegment pekar på. En PPS går inte att tolka
    /// förrän dess sekvens är känd.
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

    /// Ett skivsegment gick förlorat: bilden det hörde till är inte hel,
    /// och segment som fortsätter på det går inte att tolka.
    fn spoil(&mut self) {
        (self.coded, self.spoiled) = (true, true);
        if let Some(building) = &mut self.building {
            (building.damaged, building.independent) = (true, None);
        }
    }

    /// Alla PPS som pekar på sekvensen, så som de låg i strömmen.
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
        // Ett beroende segment hör till skivan före det i samma bild.
        let building = self.building.as_ref().filter(|b| Arc::ptr_eq(&b.picture.pps, &pps));
        let previous = building.and_then(|b| Some(&b.picture.slices[b.independent?].header));
        let Ok(header) = SliceHeader::parse(nal, &sps, &pps, previous) else {
            self.dropped += 1;
            return self.spoil();
        };
        // En ny bild börjar med sitt första segment. Har det gått
        // förlorat syns det på att adresserna börjar om.
        let address = pps.tiles.rs_to_ts[header.slice_segment_address as usize];
        let same = !header.first_slice_segment_in_pic
            && building.is_some_and(|b| {
                let first = &b.picture.slices[0].header;
                first.pic_order_cnt_lsb == header.pic_order_cnt_lsb
                    && first.nal_unit_type == header.nal_unit_type
                    && address > b.address
            });
        if same {
            // Det som kom före segmentet stod mitt i bilden.
            self.sei = Sei::default();
            if let Some((_, packet)) = self.unit.take() {
                self.timed = Some(packet);
            }
        } else {
            self.finish_picture();
            // Börjar bilden från början hörde segmenten som tappades till
            // en annan bild, och tiden och SEI med dem.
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
        // En ny sekvens ska börja med en IRAP-bild. Annars har något gått
        // förlorat, och det gamla går inte att bygga vidare på.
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
            // Ingen startpunkt kom. Avkoda ändå, men lova ingenting.
            self.run();
        }
        // NoRaslOutputFlag (8.1.3): IDR och BLA börjar alltid en sekvens,
        // och CRA gör det först i strömmen och efter ett slut.
        let cra = header.nal_unit_type == 21;
        let sequence_start = irap && (!cra || self.waiting || ended || changed);
        if irap {
            self.skip_rasl = sequence_start;
        } else if header.rasl() && self.skip_rasl {
            self.skipped += 1;
            return;
        }
        // NoOutputOfPriorPicsFlag (C.5.2.2). För en CRA-bild som börjar om
        // utan att sekvensen tog slut finns inget sagt: visa det som väntar.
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

    /// Börja avkoda. Bilder som inte hör till någon startpunkt är trasiga.
    fn run(&mut self) {
        (self.waiting, self.waited) = (false, 0);
        (self.level, self.start) = (Trust::Broken, None);
    }

    /// Något har gått förlorat: ingen startpunkt gäller längre.
    fn lose(&mut self) {
        self.losses += 1;
        if !self.waiting {
            self.level = self.start.map_or(self.level, |start| start.level).min(Trust::Uncertain);
            self.start = None;
            self.dpb.tear();
        }
    }

    /// Bilden är slut: bestäm hur mycket den går att lita på, lämna ut
    /// den och låt bildminnet göra sitt.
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
        // Är det här en startpunkt, och vad lovar den i så fall?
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
                // Det var ingen startpunkt: bilden hade annat än I-skivor.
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
            // Äldre bilder behåller nivån de hade, om de inte hör till
            // en annan ström.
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

/// Det sämsta bland bilderna som bilden får peka på. Med `cover` räknas
/// bara bilder som hör till den startpunkten; annars är en bild som
/// saknas detsamma som en trasig.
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
