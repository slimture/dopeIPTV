//! What in the stream none of the decoders can handle. It is in the headers, so it can be told
//! without decoding anything. The decoders themselves just skip such pictures.
use super::{av1, budget, h264, hevc, mpeg4, vp9};
use crate::demux::{Codec, annexb::AnnexB};

/// What a header says: that it can be decoded, or why not.
pub type Verdict = Result<(), &'static str>;

/// The parameters can start this many bytes into a packet. They come before the picture.
const NEAR: usize = 16 << 10;

/// The name of the format, for the viewer.
pub fn name(codec: Codec) -> &'static str {
    match codec {
        Codec::H264 => "H.264",
        Codec::Hevc => "HEVC",
        Codec::Mpeg2Video => "MPEG-2",
        Codec::Mpeg4 => "MPEG-4",
        Codec::Mjpeg => "Motion JPEG",
        Codec::Vp8 => "VP8",
        Codec::Vp9 => "VP9",
        Codec::Av1 => "AV1",
        Codec::Wmv3 | Codec::Vc1 => "VC-1",
        _ => "the format",
    }
}

/// Why the picture cannot be shown. Without `why` it is the memory that is not enough.
pub fn sentence(codec: Codec, why: Option<&str>) -> String {
    match why {
        Some(why) => format!("{} with {why} is not supported", name(codec)),
        None => format!("{} in this size needs more memory than the player may take", name(codec)),
    }
}

/// The parts after each start code, without it.
fn units(data: &[u8]) -> impl Iterator<Item = &[u8]> {
    let near = &data[..data.len().min(NEAR)];
    let next = |from: usize| near[from..].windows(3).position(|w| w == [0, 0, 1]).map(|at| from + at + 3);
    let mut at = next(0);
    std::iter::from_fn(move || {
        let from = at?;
        at = next(from);
        let end = at.map_or(data.len(), |at| at - 3);
        Some(&data[from..end])
    })
}

/// The parameters never end in zero, but there may be zeros between the parts.
fn trimmed(unit: &[u8]) -> &[u8] {
    &unit[..unit.iter().rposition(|b| *b != 0).map_or(0, |at| at + 1)]
}

fn h264(data: &[u8]) -> Option<Verdict> {
    use h264::{Pps, Sps, bits::Fault};
    let (mut verdict, mut sequence) = (None, None);
    for unit in units(data) {
        match unit.first()? & 31 {
            1 | 5 => break,
            2..=4 => return Some(Err("partitioned slices")),
            7 => match Sps::parse(trimmed(unit)) {
                Ok(sps) => {
                    verdict = Some(sps.unsupported().map_or(Ok(()), Err));
                    sequence = Some(sps);
                }
                Err(Fault::Unsupported(why)) => verdict = Some(Err(why)),
                Err(_) => {}
            },
            8 if verdict == Some(Ok(())) => {
                let pps = sequence.as_ref().and_then(|sps| Pps::parse(trimmed(unit), sps).ok());
                if pps.is_some_and(|pps| pps.slice_groups.is_some()) {
                    verdict = Some(Err("skivgrupper (FMO)"));
                }
            }
            _ => {}
        }
    }
    verdict
}

fn hevc(data: &[u8]) -> Option<Verdict> {
    use hevc::{Pps, Sps, bits::Fault};
    let (mut verdict, mut sequence) = (None, None);
    for unit in units(data).filter(|u| u.len() > 2 && u[0] & 1 == 0 && u[1] >> 3 == 0) {
        match unit[0] >> 1 & 63 {
            0..=31 => break,
            33 => match Sps::parse(trimmed(unit)) {
                Ok(sps) => {
                    verdict = Some(sps.unsupported().map_or(Ok(()), Err));
                    sequence = Some(sps);
                }
                Err(Fault::Unsupported(why)) => verdict = Some(Err(why)),
                Err(_) => {}
            },
            34 if verdict == Some(Ok(())) => {
                if let Some(Err(Fault::Unsupported(why))) = sequence.as_ref().map(|sps| Pps::parse(trimmed(unit), sps)) {
                    verdict = Some(Err(why));
                }
            }
            _ => {}
        }
    }
    verdict
}

/// Table 6-5: the chroma, in the extension to the sequence. The size is in both.
fn mpeg2(data: &[u8]) -> Option<Verdict> {
    let mut size = None;
    for unit in units(data) {
        match unit {
            [0xb3, a, b, c, ..] => size = Some((usize::from(*a) << 4 | usize::from(b >> 4), usize::from(b & 15) << 8 | usize::from(*c))),
            [0xb5, a, b, c, ..] if a >> 4 == 1 => {
                let (width, height) = size?;
                let wide = usize::from(b & 1) << 13 | usize::from(c >> 7) << 12;
                return Some(match b >> 1 & 3 {
                    2 => Err("4:2:2 color"),
                    3 => Err("4:4:4 color"),
                    _ if width | wide > 4096 || height | usize::from(c >> 5 & 3) << 12 > 2304 => Err("so large a picture"),
                    _ => Ok(()),
                });
            }
            [0 | 0xb8, ..] => break,
            _ => {}
        }
    }
    None
}

/// It is the size in pixels that decides, in formats that have only that to say.
fn sized(width: usize, height: usize) -> Verdict {
    if budget::is_size(width, height) { Ok(()) } else { Err("so large a picture") }
}

fn vp8(data: &[u8]) -> Option<Verdict> {
    let &[tag, _, _, 0x9d, 0x01, 0x2a, a, b, c, d, ..] = data else { return None };
    let size = |low, high| usize::from(u16::from_le_bytes([low, high]) & 0x3fff);
    (tag & 1 == 0 && size(a, b) > 0 && size(c, d) > 0).then(|| sized(size(a, b), size(c, d)))
}

fn av1(data: &[u8]) -> Option<Verdict> {
    use av1::obu::{Error, Obu, Parser, split};
    let (mut parser, mut verdict) = (Parser::new(), None);
    for unit in split(data) {
        // Without the sequence header nothing else can be read.
        if verdict.is_none() && unit[0] >> 3 & 15 != 1 {
            continue;
        }
        match parser.obu_whole(unit) {
            Ok(Obu::SequenceHeader(..)) => verdict = Some(Ok(())),
            Ok(Obu::FrameHeader(_) | Obu::Frame(..)) => break,
            Err(Error::Unsupported(_)) => return Some(Err("so large a picture")),
            Err(Error::Invalid("seq_profile")) => return Some(Err("unknown profile")),
            _ => {}
        }
    }
    verdict
}

/// The first part of the picture says which kind of JPEG it is, and the bits.
fn mjpeg(data: &[u8]) -> Option<Verdict> {
    let mut at = 2;
    while let [0xff, kind, a, b, rest @ ..] = data.get(at..)? {
        match kind {
            0xc0 | 0xc1 => {
                let &[bits, a, b, c, d, ..] = rest else { return None };
                let size = |high, low| usize::from(u16::from_be_bytes([high, low]));
                return Some(if bits == 8 { sized(size(c, d), size(a, b)) } else { Err("more than 8 bits") });
            }
            0xc2 => return Some(Err("progressive JPEG pictures")),
            0xc3 | 0xc5..=0xc7 | 0xc9..=0xcb | 0xcd..=0xcf => return Some(Err("an unusual kind of JPEG")),
            0xda => break,
            _ => at += 2 + usize::from(u16::from_be_bytes([*a, *b])),
        }
    }
    None
}

/// What the headers in a packet say. None when there are none there.
pub fn look(codec: Codec, data: &[u8]) -> Option<Verdict> {
    match codec {
        Codec::H264 => h264(data),
        Codec::Hevc => hevc(data),
        Codec::Mpeg2Video => mpeg2(data),
        Codec::Mpeg4 => mpeg4::is_known(units(data)).map(|known| if known { Ok(()) } else { Err("an unusual variant") }),
        Codec::Mjpeg => mjpeg(data),
        Codec::Vp8 => vp8(data),
        Codec::Vp9 => vp9::verdict(data),
        Codec::Av1 => av1(data),
        _ => None,
    }
}

/// The same in the track's description, in Matroska and MP4.
pub fn described(codec: Codec, private: &[u8]) -> Option<Verdict> {
    match codec {
        _ if private.is_empty() => None,
        Codec::H264 | Codec::Hevc => look(codec, &AnnexB::new(codec, private)?.convert(&[], true)),
        // Windows Media says the size outside the stream.
        Codec::MsMpeg4(_) | Codec::Wmv(_) | Codec::Wmv3 | Codec::Vc1 => crate::demux::windows::sized(private).filter(|s| s.0 > 0 && s.1 > 0).map(|s| sized(s.0, s.1)),
        Codec::Av1 => look(codec, av1::obu::av1c(private).ok()?.config_obus),
        _ => look(codec, private),
    }
}

/// A packet with the parts of the picture as the packets in the track have them: start code or
/// length.
pub fn plain(codec: Codec, private: &[u8], data: &[u8]) -> Option<Verdict> {
    if matches!(codec, Codec::H264 | Codec::Hevc) && !private.is_empty() {
        let head = data.len().min(NEAR);
        // The part that is cut off is the picture, which is not read anyway.
        return look(codec, &AnnexB::new(codec, private)?.convert(&data[..head], false));
    }
    look(codec, data)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn huvuden_som_inte_gar() {
        let jpeg = |kind: u8, bits: u8| [&[0xff, 0xd8, 0xff, 0xdb, 0, 4, 1, 2, 0xff, kind, 0, 11, bits, 0, 16, 0, 16, 1, 1, 0x11, 0][..]].concat();
        // The sequence, with the profile, 4:2:0 and the size in the extension.
        let mpeg2 = |chroma: u8, more: u8| vec![0, 0, 1, 0xb3, 0x2d, 0x02, 0x40, 0x33, 0, 0, 1, 0xb5, 0x14, 0x88 | chroma << 1, more, 0, 0, 0, 1, 0];
        for (codec, data, right) in [
            (Codec::Mjpeg, jpeg(0xc0, 8), Some(Ok(()))), (Codec::Mjpeg, jpeg(0xc1, 12), Some(Err("more than 8 bits"))), (Codec::Mjpeg, jpeg(0xc2, 8), Some(Err("progressive JPEG pictures"))),
            (Codec::Mjpeg, jpeg(0xc3, 8), Some(Err("an unusual kind of JPEG"))), (Codec::Mjpeg, vec![0xff, 0xd8], None),
            (Codec::Mjpeg, [&jpeg(0xc0, 8)[..13], &[0xff, 0xff, 0xff, 0xff, 1, 1, 0x11, 0]].concat(), Some(Err("so large a picture"))),
            (Codec::Vp8, vec![0, 0, 0, 0x9d, 1, 0x2a, 0xff, 0x3f, 0xff, 0x3f], Some(Err("so large a picture"))), (Codec::Vp8, vec![0, 0, 0, 0x9d, 1, 0x2a, 0, 5, 0xd0, 2], Some(Ok(()))),
            (Codec::Mpeg2Video, mpeg2(1, 0), Some(Ok(()))), (Codec::Mpeg2Video, mpeg2(2, 0), Some(Err("4:2:2 color"))), (Codec::Mpeg2Video, mpeg2(3, 0), Some(Err("4:4:4 color"))),
            (Codec::Mpeg2Video, mpeg2(1, 0x80), Some(Err("so large a picture"))), (Codec::H264, vec![0, 0, 1, 2, 1], Some(Err("partitioned slices"))), (Codec::H264, vec![0, 0, 1, 0x65, 1], None),
        ] {
            assert_eq!(look(codec, &data), right, "{codec:?} {data:x?}");
        }
        // Garbage does no harm, and cut off headers say nothing for certain.
        let mut seed = 5u32;
        for codec in [Codec::H264, Codec::Hevc, Codec::Mpeg2Video, Codec::Mpeg4, Codec::Mjpeg, Codec::Vp9, Codec::Av1, Codec::Vp8] {
            for _ in 0..20_000 {
                let mut data = vec![0, 0, 1];
                for _ in 0..seed % 60 {
                    seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12_345);
                    data.push((seed >> 16) as u8);
                }
                seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12_345);
                let from = (seed >> 24) as usize & 3;
                let _ = (look(codec, &data[from.min(data.len())..]), described(codec, &data), plain(codec, &data, &data));
            }
        }
    }
}
