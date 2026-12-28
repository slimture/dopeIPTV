//! Det som kommer ut: bilder att avkoda och bilder att visa.
use std::ops::Range;
use std::sync::Arc;

use super::pps::Pps;
use super::sei::{PicTiming, RecoveryPoint};
use super::slice::SliceHeader;
use super::sps::Sps;
use crate::video::Raw;

/// En helbild eller ett av dess två fält.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Structure {
    Frame,
    Top,
    Bottom,
}

/// Hur ett fält i bildminnet är märkt (8.2.5).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Mark {
    #[default]
    Unused,
    /// "used for short-term reference"
    Short,
    /// "used for long-term reference"
    Long,
}

/// Hur säker en bild är att visa, sämst först.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Trust {
    /// Bilden är ofullständig, eller bygger på bilder som saknas eller
    /// är trasiga. Visa den inte.
    Broken,
    /// Avkodad efter en förlust i strömmen. Inget som den bygger på
    /// saknas vad vi vet, men den kan vara fel.
    Uncertain,
    /// Efter en start på en helt intrakodad bild som strömmen inte har
    /// lovat något om. Troligen rätt.
    Probable,
    /// Följer en IDR-bild eller en återhämtningspunkt, och inget har
    /// gått förlorat sedan dess.
    Safe,
}

/// Bildens typ: den mest krävande av dess skivor.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Kind {
    I,
    P,
    B,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RefField {
    /// Falskt för ett fält som aldrig kom, till exempel i ett ensamt fält.
    pub decoded: bool,
    /// TopFieldOrderCnt eller BottomFieldOrderCnt.
    pub poc: i32,
    pub mark: Mark,
    pub trust: Trust,
    /// Vilken startpunkt fältet räknas till.
    pub(super) cover: u32,
}

impl RefField {
    /// Ett helt fält, för den som bara har det ett grafikkort får.
    #[doc(hidden)]
    pub fn whole(poc: i32, mark: Mark) -> Self {
        Self { decoded: true, poc, mark, trust: Trust::Safe, cover: 0 }
    }
}

/// En bild i bildminnet som något fält kan hämta från.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RefFrame {
    /// Ytan, samma nummer som i `Picture::id`.
    pub id: u32,
    pub frame_num: u32,
    /// LongTermFrameIdx, när något fält är märkt `Long`.
    pub long_term_frame_idx: u32,
    /// Övre och nedre fältet.
    pub fields: [RefField; 2],
    /// Bilden har aldrig funnits: den fyller en lucka i frame_num
    /// (8.2.5.2) och har ingen yta.
    pub non_existing: bool,
}

/// En plats i en referenslista.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RefPic {
    /// Plats i `Picture::refs`.
    pub index: u8,
    /// Hela bilden, eller ett fält när ett fält avkodas.
    pub part: Structure,
    pub long_term: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Slice {
    /// NAL-enheten i `Picture::data`, utan startkod.
    pub nal: Range<usize>,
    pub header: SliceHeader,
    /// RefPicList0 och RefPicList1 efter alla ändringar, så långa som
    /// `num_ref_idx_active` säger. `None` är "no reference picture".
    pub ref_lists: [Vec<Option<RefPic>>; 2],
}

/// En kodad bild, en helbild eller ett fält, med allt som behövs för
/// att avkoda den.
#[derive(Debug, Clone)]
pub struct Picture {
    /// Ytan bilden ska avkodas till. Båda fälten i en bild har samma.
    pub id: u32,
    pub structure: Structure,
    /// Andra fältet i en bild vars första fält redan är avkodat.
    pub second_field: bool,
    pub idr: bool,
    pub nal_ref_idc: u8,
    pub kind: Kind,
    pub sps: Arc<Sps>,
    pub pps: Arc<Pps>,
    /// Alla PPS som hör till samma SPS, så som de låg i strömmen. För kretsar
    /// som vill veta allt på en gång.
    pub known: Arc<[Raw]>,
    /// Första bilden i en ny sekvens: storlek och format kan ha ändrats.
    /// Alla äldre bilder är då redan visade och släppta.
    pub new_sequence: bool,
    pub frame_num: u32,
    /// TopFieldOrderCnt och BottomFieldOrderCnt. För ett fält gäller
    /// bara dess eget; det andra är första fältets, eller 0.
    pub poc: [i32; 2],
    /// Från paketet där bilden börjar, i 90 kHz.
    pub pts: Option<u64>,
    pub trust: Trust,
    /// Bilder som saknades före den här (lucka i frame_num).
    pub gap: u32,
    pub recovery_point: Option<RecoveryPoint>,
    pub pic_timing: Option<PicTiming>,
    /// Bildminnets referenser innan bilden avkodas.
    pub refs: Vec<RefFrame>,
    pub slices: Vec<Slice>,
    /// Alla skivor i följd, var och en med startkoden 00 00 01 före.
    pub data: Vec<u8>,
}

/// En bild som är färdig att visa.
#[derive(Debug, Clone)]
pub struct Shown {
    pub id: u32,
    /// Första fältets tid, i 90 kHz.
    pub pts: Option<u64>,
    /// Bildordning för övre och nedre fältet. `None` för ett fält som
    /// aldrig kom.
    pub poc: [Option<i32>; 2],
    /// Det sämsta av fältens.
    pub trust: Trust,
    pub idr: bool,
    /// IDR-bild eller återhämtningspunkt: här går det att börja.
    pub key: bool,
    /// Första fältets typ.
    pub kind: Kind,
    /// Kodad som två fält (eller ett), inte som en helbild.
    pub field_coded: bool,
    /// pic_struct ur första fältets pic_timing.
    pub pic_struct: Option<u8>,
    pub sps: Arc<Sps>,
}

impl Shown {
    /// Om det nedre fältet ska visas före det övre. Bildordningen avgör;
    /// står fälten lika där gäller pic_struct (tabell D-1).
    pub fn bottom_field_first(&self) -> bool {
        match self.poc {
            [Some(top), Some(bottom)] if top != bottom => bottom < top,
            [None, Some(_)] => true,
            _ => matches!(self.pic_struct, Some(2 | 4 | 6)),
        }
    }
}

#[derive(Debug, Clone)]
pub enum Event {
    /// Avkoda bilden till ytan `Picture::id`.
    Decode(Box<Picture>),
    /// Visa den här bilden härnäst.
    Show(Shown),
    /// Ytan behövs inte mer, varken för visning eller som referens.
    Free(u32),
}

impl Picture {
    /// Går det att börja avkoda här, så att allt som visas från och med den
    /// här bilden blir helt? Ett andra fält räknas till sitt första.
    pub fn is_start(&self) -> bool {
        let promised = self.recovery_point.is_some_and(|point| point.recovery_frame_cnt == 0 && !point.broken_link);
        !self.second_field && (self.idr || promised && self.kind == Kind::I)
    }

    /// Ingen annan bild bygger på den (7.4.1).
    pub fn is_alone(&self) -> bool {
        self.nal_ref_idc == 0
    }

    /// Bildordningen börjar om efter den här bilden (MMCO 5).
    pub fn resets(&self) -> bool {
        self.slices.first().is_some_and(|slice| matches!(&slice.header.marking, super::slice::Marking::Adaptive(ops) if ops.contains(&super::slice::Mmco::Reset)))
    }

    /// Bilderna som skivorna hämtar ur, var och en för sig.
    pub fn used_refs(&self) -> Vec<u32> {
        let mut used: Vec<u32> = self.slices.iter().flat_map(|slice| slice.ref_lists.iter().flatten().flatten()).map(|r| self.refs[usize::from(r.index)].id).collect();
        used.sort_unstable();
        used.dedup();
        used
    }
}
