//! Från paket till bilder: håller reda på parametrar, bygger en bild i
//! taget och säger hur mycket den går att lita på.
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

/// Större parametrar än så här sparas inte.
const MAX_PARAMETERS: usize = 8 << 10;
/// Så mycket får en bild ta i byte och i skivor.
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
    first: SliceHeader,
    /// Paketet där första skivan låg.
    packet: u64,
    /// Något av bilden har gått förlorat.
    damaged: bool,
    /// Bildminnet tömdes på gammalt inför bilden.
    emptied: bool,
    /// Det gamla i bildminnet står bakom ett märke som bilden satte.
    fenced: bool,
    /// Första fältet i bilden gick förlorat.
    orphan: bool,
}

/// En startpunkt: bilder från den och framåt i visningsordning får
/// nivån `level`, oavsett vad äldre bilder är värda.
#[derive(Clone, Copy)]
struct Start {
    /// Märket som bilderna efter startpunkten bär (`RefField::cover`).
    cover: u32,
    /// Bildordning för startpunkten.
    threshold: i32,
    level: Trust,
}

pub struct Frontend {
    splitter: Splitter,
    sps: Vec<Option<Arc<Sps>>>,
    pps: Vec<Option<PpsSlot>>,
    /// Sekvensen som bilderna hör till just nu.
    active: Option<Arc<Sps>>,
    /// Alla PPS till sekvensen med det numret, så länge inget har ändrats.
    known: Option<(u8, Arc<[Raw]>)>,
    new_sequence: bool,
    /// SEI som hör till nästa bild.
    sei: Sei,
    /// Var den påbörjade åtkomstenheten började: tid och paket.
    unit: Option<(Option<u64>, u64)>,
    /// En skiva har kommit sedan dess, hel eller tappad.
    coded: bool,
    /// Paketet som `push_nal` håller på med: tid och löpnummer.
    sample: (Option<u64>, u64),
    /// Paketet vars tid redan har gått till en bild.
    timed: Option<u64>,
    /// Första skivan i den senaste bilden, också när bilden hoppas över.
    last: Option<(SliceHeader, Arc<Pps>)>,
    building: Option<Building>,
    /// En skiva har tappats sedan åtkomstenheten började.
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
    /// Nivån för bilder som inte hör till någon startpunkt, och om allt
    /// de pekar på ska räknas.
    level: Trust,
    lost: bool,
    /// Bildminnet kan hålla bilder från före en förlust.
    stale: bool,
    /// Något har gått förlorat sedan den senaste bilden började.
    torn: bool,
    /// Vilket slags fält som har kommit sist i paren.
    second: Option<Structure>,
    start: Option<Start>,
    /// Startpunkten är en gissning på ett fält som väntar på sitt par.
    unpaired: bool,
    /// Startpunkten som det gamla i bildminnet väntar på: bilderna före
    /// den i visningsordning kan behöva det, men ingen annan.
    owner: Option<u32>,
    covers: u32,
    /// frame_num för återhämtningspunkten vi väntar på (recovery_frame_cnt).
    armed: Option<u32>,
    /// Så många bilder väntar vi på en startpunkt innan vi avkodar ändå.
    pub patience: u32,
    /// Bilder som hoppats över i väntan på en startpunkt.
    pub skipped: u64,
    /// Hål i strömmen: de som paketen har anmält och de som har märkts
    /// på att bilder saknas.
    pub losses: u64,
    /// NAL-enheter som inte gick att använda.
    pub dropped: u64,
    /// NAL-enheter av slag vi inte stöder (uppdelade skivor).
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

    /// Åtkomstenheten är slut: bilden behöver inte vänta på nästa enhet.
    /// Efter `push` gäller det också paketets sista NAL-enhet, som annars
    /// väntar på nästa startkod.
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

    /// Inget mer hör ihop med det som har varit. Nästa bild ska vara en
    /// IDR-bild, eller åtminstone en startpunkt.
    fn end_of_sequence(&mut self) {
        self.finish_picture();
        self.restart();
        self.forget_unit();
    }

    /// Tömmer bildminnet och väntar på en ny startpunkt.
    fn restart(&mut self) {
        self.dpb.reset(&mut self.events);
        (self.waiting, self.waited, self.stale) = (true, 0, false);
        (self.owner, self.second, self.torn, self.unpaired) = (None, None, false, false);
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
                self.end_of_sequence();
            }
        }
    }

    /// Referenser som fick kastas för att strömmen höll fler än den får.
    pub fn overflows(&self) -> u64 {
        self.dpb.overflows
    }

    /// Gör färdigt det som redan är inmatat, om `next` inte har hunnit.
    fn settle(&mut self) {
        while self.step() {}
        if std::mem::take(&mut self.finishing) {
            self.end_of_sequence();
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
            // Uppdelade skivor (data partitioning) klarar ingen grafikkrets.
            2..=4 => {
                self.unsupported += 1;
                self.spoil();
            }
            // De här börjar en ny åtkomstenhet när de följer på en skiva
            // (7.4.1.2.3), och en avgränsare gör det alltid.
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
            // Slut på sekvensen eller strömmen.
            10 | 11 => self.end_of_sequence(),
            _ => {}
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

    /// Parametrarna en skiva pekar på. En PPS går inte att tolka förrän
    /// dess sekvens är känd.
    fn parameters(&mut self, nal: &[u8]) -> Option<(Arc<Sps>, Arc<Pps>)> {
        let slot = self.pps[usize::from(SliceHeader::pps_id(nal).ok()?)].as_mut()?;
        let sps = self.sps[usize::from(slot.sps_id)].clone()?;
        if !slot.parsed.as_ref().is_some_and(|(used, _)| Arc::ptr_eq(used, &sps)) {
            slot.parsed = Some((sps.clone(), Pps::parse(&slot.raw, &sps).ok().map(Arc::new)));
        }
        let pps = slot.parsed.as_ref()?.1.clone()?;
        Some((sps, pps))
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

    /// En skiva gick förlorad: bilden den hörde till är inte hel.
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
        // Extra kopior av bilden (redundant pictures) behövs inte.
        if header.redundant_pic_cnt > 0 {
            return;
        }
        // En ny bild börjar när huvudet skiljer sig (7.4.1.2.4), eller
        // när skivorna börjar om från första makroblocket.
        let same = self.last.as_ref().is_some_and(|(first, used)| {
            Arc::ptr_eq(used, &pps) && header.same_picture(first, &sps) && header.first_mb_in_slice != 0
        });
        if !same {
            self.finish_picture();
            // Börjar bilden från början hörde skivorna som tappades till
            // en annan bild, och tiden och SEI med dem.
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
            // En ny sekvens ska börja med en IDR-bild. Annars har något
            // gått förlorat, och det gamla går inte att bygga vidare på.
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
            // Ingen startpunkt kom. Avkoda ändå, men lova ingenting.
            self.run(Trust::Broken);
        }
        let mut begun = self.dpb.begin(header, &sps, &mut self.events);
        let gap = begun.gap;
        // En gissad start på ett fält håller bara om fältet får sitt par.
        // Annars saknas halva bilden som allt sedan bygger på.
        let alone = std::mem::take(&mut self.unpaired) && !begun.second_field;
        if gap > 0 && !sps.gaps_in_frame_num_value_allowed || alone {
            self.lose();
        }
        // Ett fält av det slag som brukar komma sist i sitt par, men
        // ensamt direkt efter en förlust: det första fältet är borta,
        // och det stod i listorna.
        let lone = !begun.second_field && header.nal_ref_idc != 0 && Some(begun.structure) == self.second;
        let orphan = std::mem::take(&mut self.torn) && lone;
        if header.idr {
            (self.stale, self.owner) = (false, None);
        }
        // En utlovad startpunkt efter en förlust ska gälla som om
        // avkodningen började där. Det gamla i minnet hör inte till den,
        // och kan stå i vägen i listorna och i visningsordningen. Men
        // bilderna före den i visningsordning kan behöva det gamla: det
        // får ligga kvar bakom ett märke tills de har kommit.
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
                // Det som nu kommer från före startpunkten har ingenting
                // att hämta ur.
                (self.level, self.lost) = (Trust::Broken, true);
            } else {
                self.stale = false;
            }
        } else if fenced {
            self.dpb.fence();
            self.stale = count != Some(0);
        }
        // Startpunkten och det den lovar ser inte det gamla.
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

    /// Börja avkoda. Bilder som inte hör till någon startpunkt får `level`.
    fn run(&mut self, level: Trust) {
        (self.waiting, self.waited) = (false, 0);
        (self.level, self.lost, self.start, self.armed) = (level, true, None, None);
    }

    /// Något har gått förlorat: ingen startpunkt gäller längre.
    fn lose(&mut self) {
        self.losses += 1;
        if !self.waiting {
            self.level = self.start.map_or(self.level, |start| start.level).min(Trust::Uncertain);
            (self.lost, self.stale, self.start, self.armed) = (true, true, None, None);
            (self.torn, self.owner, self.unpaired) = (true, None, false);
            self.dpb.tear();
        }
    }

    /// Bilden är slut: bestäm hur mycket den går att lita på, lämna ut
    /// den och låt bildminnet göra sitt.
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
        // Hel är bilden om inget har tappats och den börjar från början.
        let whole = !damaged && picture.slices.first().is_some_and(|s| s.header.first_mb_in_slice == 0);
        let order = order(picture.structure, picture.poc);
        if picture.second_field {
            self.second = Some(picture.structure);
        }
        // En återhämtningspunkt längre fram gäller bara om allt fram
        // till den är helt.
        if !whole {
            self.armed = None;
        }
        // Är det här en startpunkt, och vad lovar den i så fall?
        let recovery = picture.recovery_point;
        let reached = self.armed == Some(picture.frame_num) && picture.nal_ref_idc != 0;
        let promise = picture.idr || recovery.is_some_and(|r| r.recovery_frame_cnt == 0) || reached;
        // Ett fält utan sitt första fält är ingenting att börja på.
        let guess = intra && whole && !orphan;
        let begins = if promise { Some(Trust::Safe) } else if guess { Some(Trust::Probable) } else { None };
        let later = recovery.filter(|r| r.recovery_frame_cnt > 0 && whole);
        if self.waiting {
            if begins.is_none() && later.is_none() && self.waited < self.patience {
                // Det var ingen startpunkt: bilden hade annat än I-skivor.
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
            // Äldre bilder behåller nivån de hade, om de inte hör till
            // en annan ström.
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
            // Utan det kodaren hade kvar bakom märket stämmer inte listorna.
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
        // Efter en nollställning (MMCO 5) kommer allt senare i visningsordning.
        if let (Marking::Adaptive(ops), Some(start)) = (&first.marking, &mut self.start)
            && ops.contains(&Mmco::Reset)
        {
            start.threshold = i32::MIN;
        }
    }
}

/// PicOrderCnt för bilden (8.2.1).
fn order(structure: Structure, poc: [i32; 2]) -> i32 {
    match structure {
        Structure::Frame => poc[0].min(poc[1]),
        Structure::Top => poc[0],
        Structure::Bottom => poc[1],
    }
}

/// Det sämsta bland bilderna som skivornas listor pekar på. Med `cover`
/// räknas bara bilder som hör till den startpunkten, och med `missing`
/// räknas tomma platser och bilder som aldrig kom som trasiga.
fn taint(picture: &Picture, cover: Option<u32>, missing: bool) -> Trust {
    // En bild som saknas står inte i B-bildernas listor när bildordningen
    // är av typ 0, och ett fält som aldrig kom står inte i någon lista.
    // Då har platserna efter dem flyttat sig, utan att det syns vilka.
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
