//! The names and descriptions of the formats in Windows. AVI has them in the header, and Matroska in
//! tracks that come from there.
use super::{AudioInfo, Codec};
use crate::video::mpeg2::bits::Bits;

/// The description of a picture is this long without what the decoder is to have.
const PICTURE: usize = 40;
/// And that of audio, with the length of the rest last.
const SOUND: usize = 18;

pub(crate) fn u16_at(d: &[u8], at: usize) -> Option<u32> {
    Some(u16::from_le_bytes(*d.get(at..)?.first_chunk()?).into())
}

pub(crate) fn u32_at(d: &[u8], at: usize) -> Option<u32> {
    Some(u32::from_le_bytes(*d.get(at..)?.first_chunk()?))
}

/// A BITMAPINFOHEADER.
pub struct Bitmap {
    pub width: u32,
    pub height: u32,
    pub name: [u8; 4],
    pub codec: Codec,
    /// For the formats where the stream does not state the size of the picture, it comes first, as two
    /// numbers of four bytes. See `sized`.
    pub private: Vec<u8>,
}

impl Bitmap {
    pub fn parse(d: &[u8]) -> Option<Self> {
        let name = *d.get(16..)?.first_chunk()?;
        // The height is below zero when the rows are stored top to bottom.
        let height = u32_at(d, 8)?.cast_signed().unsigned_abs();
        let (width, codec) = (u32_at(d, 4)?, fourcc(&name));
        let own = d.get(PICTURE..).unwrap_or(&[]);
        let private = if is_sized(codec) { [&width.to_le_bytes()[..], &height.to_le_bytes(), own].concat() } else { own.to_vec() };
        Some(Self { width, height, name, codec, private })
    }
}

fn fourcc(name: &[u8; 4]) -> Codec {
    match &name.to_ascii_uppercase()[..] {
        b"XVID" | b"DIVX" | b"DX50" | b"MP4V" | b"FMP4" | b"XVIX" | b"M4S2" | b"MP4S" | b"3IV2" | b"3IVX" | b"BLZ0" | b"DXGM" | b"RMP4"
        | b"SEDG" | b"UMP4" | b"WV1F" | b"HDX4" | b"DM4V" | b"FVFW" | b"SMP4" | b"NDIG" => Codec::Mpeg4,
        b"H264" | b"X264" | b"AVC1" | b"DAVC" | b"VSSH" => Codec::H264,
        b"HEVC" | b"H265" | b"HVC1" | b"HEV1" | b"X265" => Codec::Hevc,
        b"MPG1" | b"MPG2" | b"MPEG" | b"EM2V" | b"MP2V" | b"M2V1" | b"\x01\0\0\x10" | b"\x02\0\0\x10" => Codec::Mpeg2Video,
        b"DIV3" | b"DIV4" | b"DIV5" | b"DIV6" | b"MP43" | b"MPG3" | b"AP41" | b"COL0" | b"COL1" | b"DVX3" => Codec::MsMpeg4(3),
        b"MP42" | b"DIV2" => Codec::MsMpeg4(2),
        b"MPG4" | b"MP41" | b"DIV1" => Codec::MsMpeg4(1),
        b"WMV1" => Codec::Wmv(1),
        b"WMV2" | b"GXVE" => Codec::Wmv(2),
        b"WMV3" => Codec::Wmv3,
        b"WVC1" | b"WMVA" | b"VC-1" => Codec::Vc1,
        b"MJPG" | b"AVDJ" | b"DMB1" | b"JPEG" | b"JPGL" | b"IJPG" => Codec::Mjpeg,
        b"VP80" => Codec::Vp8,
        b"VP90" => Codec::Vp9,
        b"AV01" => Codec::Av1,
        _ => Codec::Unknown(0),
    }
}

/// Is the size of the picture first in the track's description?
fn is_sized(codec: Codec) -> bool {
    matches!(codec, Codec::MsMpeg4(_) | Codec::Wmv(_) | Codec::Wmv3 | Codec::Vc1)
}

/// Splits a description from `Bitmap` into the picture's width, height and the rest.
pub(crate) fn sized(private: &[u8]) -> Option<(usize, usize, &[u8])> {
    Some((u32_at(private, 0)? as usize, u32_at(private, 4)? as usize, &private[8..]))
}

/// The kind of picture in Microsoft's formats, with the same numbers as in `order`: zero is whole,
/// one builds on an earlier one and two also on a later one.
pub(crate) fn kind(codec: Codec, private: &[u8], data: &[u8]) -> Option<u8> {
    let mut bits = Bits::new(data);
    match codec {
        Codec::MsMpeg4(1) => (bits.take(32) == 0x100).then(|| bits.skip(5))?,
        Codec::MsMpeg4(_) | Codec::Wmv(1) => {}
        Codec::Wmv(_) => return Some(bits.take(1) as u8),
        Codec::Wmv3 | Codec::Vc1 => return crate::video::vc1::kind(private, data),
        _ => return None,
    }
    Some(if bits.take(2) == 0 { 0 } else { 1 })
}

/// A WAVEFORMATEX.
pub struct Wave {
    pub tag: u16,
    pub codec: Codec,
    pub info: AudioInfo,
    /// Bytes per block. For audio with an uneven rate, as many as fit in a frame.
    pub block: u32,
    pub private: Vec<u8>,
}

impl Wave {
    pub fn parse(d: &[u8]) -> Option<Self> {
        let info = AudioInfo { channels: u16_at(d, 2)?, rate: u32_at(d, 4)?, bits: u16_at(d, 14).unwrap_or(0) };
        let mut tag = u16_at(d, 0)? as u16;
        let mut private = d.get(SOUND..).unwrap_or(&[]);
        if tag == 0xfffe {
            // The extended form: the right number comes first in a GUID.
            tag = u16_at(d, SOUND + 6)? as u16;
            private = d.get(SOUND + 22..).unwrap_or(&[]);
        }
        let codec = match tag {
            1 => Codec::Pcm { big_endian: false, float: false },
            3 => Codec::Pcm { big_endian: false, float: true },
            0x50 | 0x55 => Codec::MpegAudio,
            0xff | 0x706d | 0x1600 | 0x4143 | 0xa106 => Codec::Aac,
            0x1602 => Codec::AacLatm,
            0x2000 => Codec::Ac3,
            0x2001 => Codec::Dts,
            0xf1ac => Codec::Flac,
            0x160 => Codec::Wma(1),
            0x161 => Codec::Wma(2),
            0x162 => Codec::Wma(3),
            0x163 => Codec::Wma(4),
            0x0a => Codec::Wma(5),
            _ => Codec::Unknown(0),
        };
        let private = match codec {
            Codec::Pcm { .. } => info.to_bytes(),
            // If the audio is in ADTS no description is needed, and then it is something else.
            Codec::Aac if tag != 0x1600 && private.len() >= 2 => private.to_vec(),
            Codec::Flac => private.to_vec(),
            // The decoder needs the whole description.
            Codec::Wma(_) => d.to_vec(),
            _ => Vec::new(),
        };
        Some(Self { tag, codec, info, block: u16_at(d, 12)?, private })
    }
}
