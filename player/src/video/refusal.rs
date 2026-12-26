//! Vad i strömmen som ingen av avkodarna klarar. Det står i huvudena, så det går att säga
//! utan att avkoda något. Avkodarna själva hoppar bara över sådana bilder.
use super::{av1, budget, h264, hevc, mpeg4, vp9};
use crate::demux::{Codec, annexb::AnnexB};

/// Det ett huvud säger: att det går att avkoda, eller varför inte.
pub type Verdict = Result<(), &'static str>;

/// Så många byte in i ett paket kan parametrarna börja. De ligger före bilden.
const NEAR: usize = 16 << 10;

/// Formatets namn, för den som tittar.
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
        _ => "formatet",
    }
}

/// Varför bilden inte går att visa. Utan `why` är det minnet som inte räcker.
pub fn sentence(codec: Codec, why: Option<&str>) -> String {
    match why {
        Some(why) => format!("{} med {why} stöds inte", name(codec)),
        None => format!("{} i den här storleken kräver mer minne än spelaren får ta", name(codec)),
    }
}

/// Delarna efter varje startkod, utan den.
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

/// Parametrarna slutar aldrig på noll, men mellan delarna får det ligga nollor.
fn trimmed(unit: &[u8]) -> &[u8] {
    &unit[..unit.iter().rposition(|b| *b != 0).map_or(0, |at| at + 1)]
}

fn h264(data: &[u8]) -> Option<Verdict> {
    use h264::{Pps, Sps, bits::Fault};
    let (mut verdict, mut sequence) = (None, None);
    for unit in units(data) {
        match unit.first()? & 31 {
            1 | 5 => break,
            2..=4 => return Some(Err("uppdelade skivor")),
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

/// Tabell 6-5: färgen, i tillägget till sekvensen. Storleken står i båda.
fn mpeg2(data: &[u8]) -> Option<Verdict> {
    let mut size = None;
    for unit in units(data) {
        match unit {
            [0xb3, a, b, c, ..] => size = Some((usize::from(*a) << 4 | usize::from(b >> 4), usize::from(b & 15) << 8 | usize::from(*c))),
            [0xb5, a, b, c, ..] if a >> 4 == 1 => {
                let (width, height) = size?;
                let wide = usize::from(b & 1) << 13 | usize::from(c >> 7) << 12;
                return Some(match b >> 1 & 3 {
                    2 => Err("4:2:2-färg"),
                    3 => Err("4:4:4-färg"),
                    _ if width | wide > 4096 || height | usize::from(c >> 5 & 3) << 12 > 2304 => Err("så stor bild"),
                    _ => Ok(()),
                });
            }
            [0 | 0xb8, ..] => break,
            _ => {}
        }
    }
    None
}

/// Det är storleken i pixlar som avgör, i format som bara har det att säga.
fn sized(width: usize, height: usize) -> Verdict {
    if budget::is_size(width, height) { Ok(()) } else { Err("så stor bild") }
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
        // Utan sekvenshuvudet går inget annat att läsa.
        if verdict.is_none() && unit[0] >> 3 & 15 != 1 {
            continue;
        }
        match parser.obu_whole(unit) {
            Ok(Obu::SequenceHeader(..)) => verdict = Some(Ok(())),
            Ok(Obu::FrameHeader(_) | Obu::Frame(..)) => break,
            Err(Error::Unsupported(_)) => return Some(Err("så stor bild")),
            Err(Error::Invalid("seq_profile")) => return Some(Err("okänd profil")),
            _ => {}
        }
    }
    verdict
}

/// Den första delen av bilden säger vilken sorts JPEG det är, och bitarna.
fn mjpeg(data: &[u8]) -> Option<Verdict> {
    let mut at = 2;
    while let [0xff, kind, a, b, rest @ ..] = data.get(at..)? {
        match kind {
            0xc0 | 0xc1 => {
                let &[bits, a, b, c, d, ..] = rest else { return None };
                let size = |high, low| usize::from(u16::from_be_bytes([high, low]));
                return Some(if bits == 8 { sized(size(c, d), size(a, b)) } else { Err("fler än 8 bitar") });
            }
            0xc2 => return Some(Err("stegvisa bilder")),
            0xc3 | 0xc5..=0xc7 | 0xc9..=0xcb | 0xcd..=0xcf => return Some(Err("en ovanlig sorts JPEG")),
            0xda => break,
            _ => at += 2 + usize::from(u16::from_be_bytes([*a, *b])),
        }
    }
    None
}

/// Vad huvudena i ett paket säger. Inget när där inte finns några.
pub fn look(codec: Codec, data: &[u8]) -> Option<Verdict> {
    match codec {
        Codec::H264 => h264(data),
        Codec::Hevc => hevc(data),
        Codec::Mpeg2Video => mpeg2(data),
        Codec::Mpeg4 => mpeg4::is_known(units(data)).map(|known| if known { Ok(()) } else { Err("en ovanlig variant") }),
        Codec::Mjpeg => mjpeg(data),
        Codec::Vp8 => vp8(data),
        Codec::Vp9 => vp9::verdict(data),
        Codec::Av1 => av1(data),
        _ => None,
    }
}

/// Detsamma i spårets beskrivning, i Matroska och MP4.
pub fn described(codec: Codec, private: &[u8]) -> Option<Verdict> {
    match codec {
        _ if private.is_empty() => None,
        Codec::H264 | Codec::Hevc => look(codec, &AnnexB::new(codec, private)?.convert(&[], true)),
        // Windows Media säger storleken utanför strömmen.
        Codec::MsMpeg4(_) | Codec::Wmv(_) | Codec::Wmv3 | Codec::Vc1 => crate::demux::windows::sized(private).filter(|s| s.0 > 0 && s.1 > 0).map(|s| sized(s.0, s.1)),
        Codec::Av1 => look(codec, av1::obu::av1c(private).ok()?.config_obus),
        _ => look(codec, private),
    }
}

/// Ett paket med de delar av bilden som paketen i spåret har: startkod eller längd.
pub fn plain(codec: Codec, private: &[u8], data: &[u8]) -> Option<Verdict> {
    if matches!(codec, Codec::H264 | Codec::Hevc) && !private.is_empty() {
        let head = data.len().min(NEAR);
        // Delen som blir avhuggen är bilden, som ändå inte läses.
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
        // Sekvensen, med profilen, 4:2:0 och storleken i tillägget.
        let mpeg2 = |chroma: u8, more: u8| vec![0, 0, 1, 0xb3, 0x2d, 0x02, 0x40, 0x33, 0, 0, 1, 0xb5, 0x14, 0x88 | chroma << 1, more, 0, 0, 0, 1, 0];
        for (codec, data, right) in [
            (Codec::Mjpeg, jpeg(0xc0, 8), Some(Ok(()))), (Codec::Mjpeg, jpeg(0xc1, 12), Some(Err("fler än 8 bitar"))), (Codec::Mjpeg, jpeg(0xc2, 8), Some(Err("stegvisa bilder"))),
            (Codec::Mjpeg, jpeg(0xc3, 8), Some(Err("en ovanlig sorts JPEG"))), (Codec::Mjpeg, vec![0xff, 0xd8], None),
            (Codec::Mjpeg, [&jpeg(0xc0, 8)[..13], &[0xff, 0xff, 0xff, 0xff, 1, 1, 0x11, 0]].concat(), Some(Err("så stor bild"))),
            (Codec::Vp8, vec![0, 0, 0, 0x9d, 1, 0x2a, 0xff, 0x3f, 0xff, 0x3f], Some(Err("så stor bild"))), (Codec::Vp8, vec![0, 0, 0, 0x9d, 1, 0x2a, 0, 5, 0xd0, 2], Some(Ok(()))),
            (Codec::Mpeg2Video, mpeg2(1, 0), Some(Ok(()))), (Codec::Mpeg2Video, mpeg2(2, 0), Some(Err("4:2:2-färg"))), (Codec::Mpeg2Video, mpeg2(3, 0), Some(Err("4:4:4-färg"))),
            (Codec::Mpeg2Video, mpeg2(1, 0x80), Some(Err("så stor bild"))), (Codec::H264, vec![0, 0, 1, 2, 1], Some(Err("uppdelade skivor"))), (Codec::H264, vec![0, 0, 1, 0x65, 1], None),
        ] {
            assert_eq!(look(codec, &data), right, "{codec:?} {data:x?}");
        }
        // Skrap gör ingen skada, och avhuggna huvuden säger inget säkert.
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
