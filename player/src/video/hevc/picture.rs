//! Det som kommer ut ur tolkningen: bilder att avkoda och bilder att visa.
use std::ops::Range;
use std::sync::Arc;
use super::super::dolby::Told;

use super::pps::Pps;
use super::sei::{ContentLight, MasteringDisplay, PicTiming, PictureHash, RecoveryPoint};
use super::slice::SliceHeader;
use super::sps::Sps;
use super::vps::Vps;
use crate::video::Raw;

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
    /// Följer en IRAP-bild eller en återhämtningspunkt, och inget har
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

/// Färgerna så som strömmen beskriver dem (bilaga E och D). Siffrorna
/// är de i ITU-T H.273; 2 betyder att inget är sagt.
#[derive(Debug, Clone, PartialEq)]
pub struct Colour {
    pub primaries: u8,
    pub transfer: u8,
    pub matrix: u8,
    pub full_range: bool,
    /// chroma_sample_loc_type för övre och nedre fältet.
    pub chroma_loc: Option<(u8, u8)>,
    /// Överföringen som bilden egentligen är gjord för, till exempel HLG
    /// i en ström som också går att visa som vanlig (alternative
    /// transfer characteristics).
    pub preferred_transfer: Option<u8>,
    pub mastering_display: Option<MasteringDisplay>,
    pub content_light: Option<ContentLight>,
    pub dolby: Option<Told>,
}

impl Default for Colour {
    fn default() -> Self {
        Self {
            primaries: 2,
            transfer: 2,
            matrix: 2,
            full_range: false,
            chroma_loc: None,
            preferred_transfer: None,
            mastering_display: None,
            content_light: None,
            dolby: None,
        }
    }
}

impl Colour {
    /// Överföringen att visa med.
    pub fn transfer(&self) -> u8 {
        self.preferred_transfer.unwrap_or(self.transfer)
    }

    /// PQ (SMPTE ST 2084), som i HDR10.
    pub fn pq(&self) -> bool {
        self.transfer() == 16
    }

    /// Hybrid log-gamma (ARIB STD-B67).
    pub fn hlg(&self) -> bool {
        self.transfer() == 18
    }
}

/// En bild i referensuppsättningen (8.3.2).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RefPic {
    /// Ytan, samma nummer som i `Picture::id`. `None` för en bild som
    /// saknas: den har gått förlorad eller aldrig sänts.
    pub id: Option<u32>,
    pub poc: i32,
    pub long_term: bool,
    pub trust: Trust,
    /// Vilken startpunkt bilden räknas till.
    pub(super) cover: u32,
}

impl RefPic {
    /// En hel bild, för den som bara har det ett grafikkort får.
    #[doc(hidden)]
    pub fn whole(id: u32, poc: i32, long_term: bool) -> Self {
        Self { id: Some(id), poc, long_term, trust: Trust::Safe, cover: 0 }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Slice {
    /// NAL-enheten i `Picture::data`, utan startkod.
    pub nal: Range<usize>,
    pub header: SliceHeader,
    /// RefPicList0 och RefPicList1 efter alla ändringar, så långa som
    /// `num_ref_idx_active` säger: platser i `Picture::refs`.
    pub ref_lists: [Vec<u8>; 2],
}

/// En kodad bild med allt som behövs för att avkoda den.
#[derive(Debug, Clone)]
pub struct Picture {
    /// Ytan bilden ska avkodas till.
    pub id: u32,
    pub nal_unit_type: u8,
    pub temporal_id: u8,
    pub irap: bool,
    pub idr: bool,
    /// NoRaslOutputFlag: bilden börjar en ny sekvens (8.1.3).
    pub no_rasl_output: bool,
    pub kind: Kind,
    pub vps: Option<Arc<Vps>>,
    pub sps: Arc<Sps>,
    pub pps: Arc<Pps>,
    /// Alla PPS som hör till samma SPS, så som de låg i strömmen. För kretsar
    /// som vill veta allt på en gång.
    pub known: Arc<[Raw]>,
    /// Första bilden med en ny SPS: storlek och format kan ha ändrats.
    /// Alla äldre bilder är då redan visade och släppta.
    pub new_sequence: bool,
    /// PicOrderCntVal.
    pub poc: i32,
    /// Från paketet där bilden börjar, i 90 kHz.
    pub pts: Option<u64>,
    pub trust: Trust,
    /// PicOutputFlag: bilden ska visas.
    pub output: bool,
    pub recovery_point: Option<RecoveryPoint>,
    pub pic_timing: Option<PicTiming>,
    /// Summan som strömmen säger att den avkodade bilden ska ha.
    pub hash: Option<PictureHash>,
    pub colour: Colour,
    /// Referensuppsättningen: först de bilden själv får peka på, sedan
    /// de som bara ska ligga kvar åt senare bilder.
    pub refs: Vec<RefPic>,
    /// RefPicSetStCurrBefore, RefPicSetStCurrAfter och RefPicSetLtCurr:
    /// platser i `refs`.
    pub st_curr_before: Vec<u8>,
    pub st_curr_after: Vec<u8>,
    pub lt_curr: Vec<u8>,
    pub slices: Vec<Slice>,
    /// Alla skivsegment i följd, vart och ett med startkoden 00 00 01 före.
    pub data: Vec<u8>,
}

impl Picture {
    /// Antalet bilder som bilden själv får peka på (NumPicTotalCurr).
    pub fn curr_refs(&self) -> usize {
        self.st_curr_before.len() + self.st_curr_after.len() + self.lt_curr.len()
    }

    /// Ingen annan bild får bygga på den: jämna tal under 16 behövs inte av andra
    /// i samma lager (7.4.2.2), och lagret är det översta som strömmen säger att
    /// den har.
    pub fn is_alone(&self) -> bool {
        self.nal_unit_type < 16 && self.nal_unit_type % 2 == 0 && self.temporal_id + 1 >= self.sps.max_sub_layers
    }
}

/// En bild som är färdig att visa.
#[derive(Debug, Clone)]
pub struct Shown {
    pub id: u32,
    /// I 90 kHz.
    pub pts: Option<u64>,
    pub poc: i32,
    pub trust: Trust,
    pub irap: bool,
    /// IRAP-bild eller återhämtningspunkt: här går det att börja.
    pub key: bool,
    pub kind: Kind,
    pub pic_timing: Option<PicTiming>,
    pub colour: Colour,
    pub sps: Arc<Sps>,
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
