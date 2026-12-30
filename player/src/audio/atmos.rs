//! Recognizes Atmos: audio where a part comes as objects with positions of their own. We play the
//! channels beneath them, as the formats are made for, but whoever chooses a track should know that
//! they exist.
//!
//! In E-AC-3 it is stated at the end of the frame header (ETSI TS 103 420, 8.3), and in TrueHD the
//! objects are a fourth substream.
use super::ac3::bits::Bits;
use super::ac3::header::{Header, Info, Kind};
use super::mlp::split;
use crate::demux::Codec;

/// What a packet says about itself. `None` when it cannot be seen in it.
pub fn seen(codec: Codec, data: &[u8]) -> Option<bool> {
    match codec {
        Codec::Eac3 => enhanced(data),
        // The header only comes in some frames, and the others say nothing.
        Codec::TrueHd => {
            let at = data.windows(4).position(|w| w == [0xf8, 0x72, 0x6f, 0xba])?;
            split::Header::read(&data[at..]).map(|h| h.objects)
        }
        _ => None,
    }
}

/// The mark may be in any of the substreams.
fn enhanced(mut data: &[u8]) -> Option<bool> {
    let mut known = None;
    while let Some(header) = Header::parse(data) {
        // Ordinary AC-3 cannot have objects.
        if header.kind == Kind::Ac3 {
            known = known.or(Some(false));
        } else if let Some(info) = (header.unsupported.is_none() && data.len() >= 64).then(|| Info::read(&mut Bits::new(data, 16), &header).ok()).flatten() {
            known = Some(known == Some(true) || info.objects.is_some());
        }
        data = data.get(header.size..).unwrap_or(&[]);
    }
    known
}

/// The box `dec3` in MP4 (ETSI TS 103 420, C.3): after the substreams comes the same mark as in the
/// stream.
pub fn told(dec3: &[u8]) -> bool {
    let mut rest = dec3.get(2..).unwrap_or(&[]);
    for _ in 0..dec3.get(1).map_or(0, |b| usize::from(b & 7) + 1) {
        let more = match rest {
            [_, _, third, ..] => third >> 1 & 15 != 0,
            _ => return false,
        };
        rest = rest.get(if more { 4 } else { 3 }..).unwrap_or(&[]);
    }
    matches!(rest, [mark, _, ..] if mark & 1 == 1)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A frame of E-AC-3 with 5.1, only the header. `extra` is the extra data at the end of it.
    fn frame(kind: u32, extra: &[u8]) -> Vec<u8> {
        let mut bits: Vec<bool> = Vec::new();
        let mut put = |value: u32, count: u32| bits.extend((0..count).rev().map(|n| value >> n & 1 == 1));
        // Sync, kind, number, 128 bytes, 48 kHz, six blocks, 5.1, version and the level of speech.
        [(0x0b77, 16), (kind, 2), (0, 3), (63, 11), (0, 2), (3, 2), (7, 3), (1, 1), (16, 5), (31, 5), (0, 1)].into_iter().for_each(|(v, n)| put(v, n));
        if kind == 1 {
            put(0, 1);
        }
        [(0, 2), (u32::from(!extra.is_empty()), 1)].into_iter().for_each(|(v, n)| put(v, n));
        if !extra.is_empty() {
            put(extra.len() as u32 - 1, 6);
            extra.iter().for_each(|&b| put(b.into(), 8));
        }
        let mut out: Vec<u8> = bits.chunks(8).map(|c| c.iter().enumerate().map(|(n, &b)| u8::from(b) << (7 - n)).sum()).collect();
        out.resize(128, 0);
        out
    }

    #[test]
    fn market_i_strommen() {
        let see = |parts: &[Vec<u8>]| seen(Codec::Eac3, &parts.concat());
        assert_eq!(see(&[frame(0, &[])]), Some(false));
        assert_eq!(see(&[frame(0, &[1, 12])]), Some(true));
        // The mark is off, or it is something else that is only one byte.
        assert_eq!(see(&[frame(0, &[0, 12])]), Some(false));
        assert_eq!(see(&[frame(0, &[1])]), Some(false));
        assert_eq!(see(&[frame(0, &[1, 16, 9, 9])]), Some(true));
        // In 7.1 it can be in the second substream, and the next frame changes nothing.
        assert_eq!(see(&[frame(0, &[]), frame(1, &[1, 12]), frame(0, &[])]), Some(true));
        // In the middle of a frame, cut off and garbage say nothing.
        assert_eq!(seen(Codec::Eac3, &frame(0, &[1, 12])[1..]), None);
        assert_eq!(seen(Codec::Eac3, &frame(0, &[1, 12])[..20]), None);
        assert_eq!(seen(Codec::Aac, &frame(0, &[1, 12])), None);
        for size in 0..128 {
            let _ = seen(Codec::Eac3, &frame(0, &[1, 12])[..size]);
        }
    }

    #[test]
    fn market_i_mp4() {
        // A substream without more channels, and one with: then it is one byte longer.
        let alone = [0x0c, 0x00, 0x20, 0x0f, 0x00];
        let more = [0x0c, 0x00, 0x20, 0x0f, 0x02, 0x01];
        assert!(!told(&alone) && !told(&more) && !told(&[]) && !told(&[0, 7]));
        assert!(told(&[&alone[..], &[1, 16]].concat()) && told(&[&more[..], &[1, 12, 0]].concat()));
        assert!(!told(&[&alone[..], &[0, 16]].concat()) && !told(&[&alone[..], &[1]].concat()));
    }
}
