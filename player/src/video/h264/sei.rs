//! The SEI messages live TV needs (ITU-T H.264, Annex D):
//! recovery point and the timing information of the picture.
use super::bits::{Bits, Res};
use super::sps::Sps;

/// Recovery point (D.2.8): it is possible to start watching here.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RecoveryPoint {
    /// It takes this many steps in frame_num until the pictures are right.
    pub recovery_frame_cnt: u32,
    pub exact_match: bool,
    /// The stream is spliced here: older pictures do not belong here.
    pub broken_link: bool,
    pub changing_slice_group_idc: u8,
}

/// Picture timing (D.2.3).
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct PicTiming {
    /// cpb_removal_delay and dpb_output_delay.
    pub delays: Option<(u32, u32)>,
    /// 0 frame, 1 top field, 2 bottom, 3 top then bottom, 4 bottom
    /// then top, 5 and 6 with the first field repeated, 7 the picture
    /// twice, 8 three times.
    pub pic_struct: Option<u8>,
    pub clock: [Option<ClockTimestamp>; 3],
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct ClockTimestamp {
    pub ct_type: u8,
    pub nuit_field_based: bool,
    pub counting_type: u8,
    pub full_timestamp: bool,
    pub discontinuity: bool,
    pub cnt_dropped: bool,
    pub n_frames: u8,
    pub seconds: Option<u8>,
    pub minutes: Option<u8>,
    pub hours: Option<u8>,
    pub time_offset: i32,
}

/// What we pick out of an SEI unit. The timing information cannot be parsed
/// until the picture's sequence is known.
#[derive(Debug, Default)]
pub(super) struct Sei {
    pub recovery_point: Option<RecoveryPoint>,
    pub pic_timing: Option<Vec<u8>>,
}

/// The largest number of bytes we keep of pic_timing: three clock timestamps fit easily.
const MAX_TIMING: usize = 64;

impl Sei {
    /// Goes through a NAL unit of type 6.
    pub fn parse(nal: &[u8], sei: &mut Sei) {
        let rbsp = unescape(nal.get(1..).unwrap_or(&[]));
        let mut rest = &rbsp[..];
        // The last thing that remains is the ending, a one and zeros.
        while rest.len() > 2 {
            let (Some(kind), Some(size)) = (number(&mut rest), number(&mut rest)) else { return };
            let Some(payload) = rest.get(..size) else { return };
            rest = &rest[size..];
            match kind {
                1 if size <= MAX_TIMING => sei.pic_timing = Some(payload.to_vec()),
                6 => sei.recovery_point = RecoveryPoint::parse(payload).ok().or(sei.recovery_point),
                _ => {}
            }
        }
    }
}

/// payloadType and payloadSize: 0xFF means 255 more.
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

/// Removes 0x03 after two zeros (7.3.1).
pub(super) fn unescape(data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(data.len());
    let mut zeros = 0;
    for &byte in data {
        if zeros >= 2 && byte == 3 {
            zeros = 0;
            continue;
        }
        zeros = if byte == 0 { zeros + 1 } else { 0 };
        out.push(byte);
    }
    out
}

impl RecoveryPoint {
    fn parse(payload: &[u8]) -> Res<Self> {
        let mut b = Bits::plain(payload);
        Ok(RecoveryPoint {
            recovery_frame_cnt: b.ue_max(65535, "recovery_frame_cnt")?,
            exact_match: b.flag()?,
            broken_link: b.flag()?,
            changing_slice_group_idc: b.bits(2)? as u8,
        })
    }
}

impl PicTiming {
    pub(super) fn parse(payload: &[u8], sps: &Sps) -> Res<Self> {
        let mut bits = Bits::plain(payload);
        let b = &mut bits;
        let mut timing = PicTiming::default();
        let vui = sps.vui.as_ref();
        let hrd = vui.and_then(|v| v.hrd());
        if let Some(hrd) = hrd {
            let removal = b.bits(u32::from(hrd.cpb_removal_delay_length))?;
            timing.delays = Some((removal, b.bits(u32::from(hrd.dpb_output_delay_length))?));
        }
        if vui.is_some_and(|v| v.pic_struct_present) {
            let pic_struct = b.bits(4)? as u8;
            timing.pic_struct = Some(pic_struct);
            let count = match pic_struct {
                0..=2 => 1,
                3 | 4 | 7 => 2,
                5 | 6 | 8 => 3,
                _ => 0,
            };
            let offset_length = hrd.map_or(24, |h| u32::from(h.time_offset_length));
            for clock in timing.clock.iter_mut().take(count) {
                if b.flag()? {
                    *clock = Some(ClockTimestamp::parse(b, offset_length)?);
                }
            }
        }
        Ok(timing)
    }
}

impl ClockTimestamp {
    fn parse(b: &mut Bits, offset_length: u32) -> Res<Self> {
        let mut ts = ClockTimestamp {
            ct_type: b.bits(2)? as u8,
            nuit_field_based: b.flag()?,
            counting_type: b.bits(5)? as u8,
            full_timestamp: b.flag()?,
            discontinuity: b.flag()?,
            cnt_dropped: b.flag()?,
            n_frames: b.bits(8)? as u8,
            ..Default::default()
        };
        if ts.full_timestamp {
            ts.seconds = Some(b.bits(6)? as u8);
            ts.minutes = Some(b.bits(6)? as u8);
            ts.hours = Some(b.bits(5)? as u8);
        } else if b.flag()? {
            ts.seconds = Some(b.bits(6)? as u8);
            if b.flag()? {
                ts.minutes = Some(b.bits(6)? as u8);
                if b.flag()? {
                    ts.hours = Some(b.bits(5)? as u8);
                }
            }
        }
        if offset_length > 0 {
            // i(v): two's complement.
            let raw = b.bits(offset_length)?;
            let shift = 32 - offset_length;
            ts.time_offset = (raw << shift) as i32 >> shift;
        }
        Ok(ts)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hittar_aterhamtningspunkt_efter_annat_meddelande() {
        // Type 5 with 300 bytes (0xFF + 45), then type 6: ue 3, exact, not cut.
        let mut nal = vec![6, 5, 0xff, 45];
        nal.extend([0x55; 300]);
        nal.extend([6, 2, 0b0010_0100, 0b0100_0000, 0x80]);
        let mut sei = Sei::default();
        Sei::parse(&nal, &mut sei);
        let point = RecoveryPoint { recovery_frame_cnt: 3, exact_match: true, broken_link: false, changing_slice_group_idc: 0 };
        assert_eq!(sei.recovery_point, Some(point));
        assert_eq!(sei.pic_timing, None);
    }

    #[test]
    fn storlek_utanfor_enheten_ger_inget() {
        let mut sei = Sei::default();
        Sei::parse(&[6, 6, 200, 0x80, 0x80], &mut sei);
        Sei::parse(&[6, 0xff, 0xff, 0xff], &mut sei);
        Sei::parse(&[6], &mut sei);
        Sei::parse(&[], &mut sei);
        assert_eq!(sei.recovery_point, None);
    }

    #[test]
    fn tar_bort_skyddsbyte() {
        assert_eq!(unescape(&[1, 0, 0, 3, 0, 0, 3, 3, 0, 0, 0, 3]), [1, 0, 0, 0, 0, 3, 0, 0, 0]);
    }
}
