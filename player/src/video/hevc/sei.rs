//! De SEI-meddelanden spelaren behöver (ITU-T H.265, bilaga D):
//! återhämtningspunkt, bildens tidsuppgifter, bildens kontrollsumma och
//! det som beskriver HDR.
use super::bits::{Bits, Res, unescape};
use super::sps::Sps;

/// Recovery point (D.2.8): här går det att börja titta.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RecoveryPoint {
    /// Så många steg i bildordningen dröjer det tills bilderna blir rätt.
    pub recovery_poc_cnt: i32,
    pub exact_match: bool,
    /// Strömmen är hopklippt här: äldre bilder hör inte hit.
    pub broken_link: bool,
}

/// Picture timing (D.2.3), den del som säger hur bilden ska visas.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PicTiming {
    /// 0 helbild, 1 övre fält, 2 nedre, 3 övre sedan nedre, 4 nedre sedan
    /// övre, 5 och 6 med det första fältet upprepat, 7 bilden två gånger,
    /// 8 tre gånger, 9 till 12 ett fält som hör ihop med ett grannfält
    /// (tabell D.2).
    pub pic_struct: u8,
    /// 0 radsprång, 1 hela bilder, 2 okänt.
    pub source_scan_type: u8,
    pub duplicate: bool,
}

/// Decoded picture hash (D.2.19): en summa för varje färgplan.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PictureHash {
    Md5(Vec<[u8; 16]>),
    Crc(Vec<u16>),
    Checksum(Vec<u32>),
}

/// Mastering display colour volume (D.2.28). Färgerna står i ordningen
/// grön, blå, röd i HDR10, i steg om 0,00002; ljuset i 0,0001 cd/m².
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MasteringDisplay {
    pub primaries: [(u16, u16); 3],
    pub white_point: (u16, u16),
    pub max_luminance: u32,
    pub min_luminance: u32,
}

/// Content light level (D.2.35), i cd/m².
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ContentLight {
    pub max_content_light_level: u16,
    pub max_pic_average_light_level: u16,
}

/// Det vi plockar ur SEI-enheterna kring en bild. Tidsuppgifterna går
/// inte att tolka förrän bildens sekvens är känd.
#[derive(Debug, Default)]
pub(super) struct Sei {
    pub recovery_point: Option<RecoveryPoint>,
    pub pic_timing: Option<Vec<u8>>,
    pub mastering_display: Option<MasteringDisplay>,
    pub content_light: Option<ContentLight>,
    /// preferred_transfer_characteristics (D.2.38).
    pub preferred_transfer: Option<u8>,
    pub hash: Option<PictureHash>,
}

/// Störst antal byte vi sparar av pic_timing.
const MAX_TIMING: usize = 64;

impl Sei {
    /// Går igenom en NAL-enhet av typ 39 eller 40.
    pub fn parse(nal: &[u8], sei: &mut Sei) {
        let mut rbsp = Vec::new();
        unescape(nal.get(2..).unwrap_or(&[]), &mut rbsp, None);
        let suffix = nal.first().is_some_and(|head| head >> 1 & 63 == 40);
        let mut rest = &rbsp[..];
        // Det sista som står kvar är avslutningen, en etta och nollor.
        while rest.len() > 2 {
            let (Some(kind), Some(size)) = (number(&mut rest), number(&mut rest)) else { return };
            let Some(payload) = rest.get(..size) else { return };
            rest = &rest[size..];
            match (suffix, kind) {
                (false, 1) if size <= MAX_TIMING => sei.pic_timing = Some(payload.to_vec()),
                (false, 6) => sei.recovery_point = RecoveryPoint::parse(payload).ok().or(sei.recovery_point),
                (false, 137) => sei.mastering_display = MasteringDisplay::parse(payload).ok().or(sei.mastering_display),
                (false, 144) => sei.content_light = ContentLight::parse(payload).ok().or(sei.content_light),
                (false, 147) => sei.preferred_transfer = payload.first().copied().or(sei.preferred_transfer),
                (true, 132) => sei.hash = PictureHash::parse(payload).or(sei.hash.take()),
                _ => {}
            }
        }
    }
}

/// payloadType och payloadSize: 0xFF betyder 255 till.
fn number(rest: &mut &[u8]) -> Option<usize> {
    let mut value = 0;
    loop {
        let (&byte, tail) = rest.split_first()?;
        *rest = tail;
        value += usize::from(byte);
        if byte != 0xff {
            return Some(value);
        }
    }
}

impl RecoveryPoint {
    fn parse(payload: &[u8]) -> Res<Self> {
        let mut b = Bits::plain(payload);
        Ok(RecoveryPoint { recovery_poc_cnt: b.se_range(-32768, 32767, "recovery_poc_cnt")?, exact_match: b.flag()?, broken_link: b.flag()? })
    }
}

impl PicTiming {
    /// frame_field_info_present_flag, också när den inte står i strömmen (E.3.1).
    fn present(sps: &Sps) -> bool {
        match &sps.vui {
            Some(vui) => vui.frame_field_info_present,
            None => sps.ptl.progressive_source && sps.ptl.interlaced_source,
        }
    }

    pub(super) fn parse(payload: &[u8], sps: &Sps) -> Option<Self> {
        if !Self::present(sps) {
            return None;
        }
        let mut b = Bits::plain(payload);
        Some(PicTiming { pic_struct: b.bits(4).ok()? as u8, source_scan_type: b.bits(2).ok()? as u8, duplicate: b.flag().ok()? })
    }
}

impl PictureHash {
    fn parse(payload: &[u8]) -> Option<Self> {
        let (&kind, sums) = payload.split_first()?;
        let size = match kind {
            0 => 16,
            1 => 2,
            2 => 4,
            _ => return None,
        };
        // En summa för svartvitt, annars tre.
        if sums.len() != size && sums.len() != 3 * size {
            return None;
        }
        let parts = sums.chunks_exact(size);
        Some(match kind {
            0 => PictureHash::Md5(parts.map(|p| p.try_into().unwrap()).collect()),
            1 => PictureHash::Crc(parts.map(|p| u16::from_be_bytes([p[0], p[1]])).collect()),
            _ => PictureHash::Checksum(parts.map(|p| u32::from_be_bytes([p[0], p[1], p[2], p[3]])).collect()),
        })
    }
}

impl MasteringDisplay {
    fn parse(payload: &[u8]) -> Res<Self> {
        let mut b = Bits::plain(payload);
        let mut pair = || Ok((b.bits(16)? as u16, b.bits(16)? as u16));
        let primaries = [pair()?, pair()?, pair()?];
        let white_point = pair()?;
        Ok(MasteringDisplay { primaries, white_point, max_luminance: b.bits(32)?, min_luminance: b.bits(32)? })
    }
}

impl ContentLight {
    fn parse(payload: &[u8]) -> Res<Self> {
        let mut b = Bits::plain(payload);
        Ok(ContentLight { max_content_light_level: b.bits(16)? as u16, max_pic_average_light_level: b.bits(16)? as u16 })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plockar_ut_meddelandena() {
        // Återhämtningspunkt med recovery_poc_cnt −1 (011), exakt och inte klippt.
        let mut nal = vec![39 << 1, 1, 6, 1, 0b0111_0000];
        // Ljusnivåer: 1000 och 400.
        nal.extend([144, 4, 0x03, 0xe8, 0x01, 0x90]);
        // Ett okänt meddelande med lång typ: 255 + 5.
        nal.extend([255, 5, 2, 0xaa, 0xbb]);
        nal.extend([147, 1, 18, 0x80]);
        let mut sei = Sei::default();
        Sei::parse(&nal, &mut sei);
        assert_eq!(sei.recovery_point, Some(RecoveryPoint { recovery_poc_cnt: -1, exact_match: true, broken_link: false }));
        assert_eq!(sei.content_light, Some(ContentLight { max_content_light_level: 1000, max_pic_average_light_level: 400 }));
        assert_eq!(sei.preferred_transfer, Some(18));
        assert_eq!(sei.hash, None);
    }

    #[test]
    fn summan_star_bara_efter_bilden() {
        let mut payload = vec![132, 13, 2];
        payload.extend([0, 0, 1, 2, 0, 0, 3, 4, 0, 0, 5, 6]);
        payload.push(0x80);
        // Skyddsbyte där två nollor följs av något litet.
        let mut body = Vec::new();
        let mut zeros = 0;
        for byte in payload {
            if zeros >= 2 && byte <= 3 {
                body.push(3);
                zeros = 0;
            }
            zeros = if byte == 0 { zeros + 1 } else { 0 };
            body.push(byte);
        }
        let mut sei = Sei::default();
        Sei::parse(&[&[39 << 1, 1][..], &body].concat(), &mut sei);
        assert_eq!(sei.hash, None);
        Sei::parse(&[&[40 << 1, 1][..], &body].concat(), &mut sei);
        assert_eq!(sei.hash, Some(PictureHash::Checksum(vec![0x102, 0x304, 0x506])));
    }
}
