//! Känner igen Atmos: ljud där en del ligger som objekt med egna platser. Vi spelar kanalerna under dem,
//! så som formaten är gjorda för, men den som väljer spår ska få veta att de finns.
//!
//! I E-AC-3 står det i slutet av ramens huvud (ETSI TS 103 420, 8.3), och i TrueHD är objekten en
//! fjärde delström.
use super::ac3::bits::Bits;
use super::ac3::header::{Header, Info, Kind};
use super::mlp::split;
use crate::demux::Codec;

/// Vad ett paket säger om sig självt. `None` när det inte går att se i det.
pub fn seen(codec: Codec, data: &[u8]) -> Option<bool> {
    match codec {
        Codec::Eac3 => enhanced(data),
        // Huvudet kommer bara i vissa ramar, och de andra säger inget.
        Codec::TrueHd => {
            let at = data.windows(4).position(|w| w == [0xf8, 0x72, 0x6f, 0xba])?;
            split::Header::read(&data[at..]).map(|h| h.objects)
        }
        _ => None,
    }
}

/// Märket får stå i vilken som helst av delströmmarna.
fn enhanced(mut data: &[u8]) -> Option<bool> {
    let mut known = None;
    while let Some(header) = Header::parse(data) {
        // Vanlig AC-3 kan inte ha objekt.
        if header.kind == Kind::Ac3 {
            known = known.or(Some(false));
        } else if let Some(info) = (header.unsupported.is_none() && data.len() >= 64).then(|| Info::read(&mut Bits::new(data, 16), &header).ok()).flatten() {
            known = Some(known == Some(true) || info.objects.is_some());
        }
        data = data.get(header.size..).unwrap_or(&[]);
    }
    known
}

/// Lådan `dec3` i MP4 (ETSI TS 103 420, C.3): efter delströmmarna kommer samma märke som i strömmen.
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

    /// En ram i E-AC-3 med 5.1, bara huvudet. `extra` är de extra uppgifterna sist i det.
    fn frame(kind: u32, extra: &[u8]) -> Vec<u8> {
        let mut bits: Vec<bool> = Vec::new();
        let mut put = |value: u32, count: u32| bits.extend((0..count).rev().map(|n| value >> n & 1 == 1));
        // Synk, sort, nummer, 128 byte, 48 kHz, sex block, 5.1, version och talets styrka.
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
        // Märket är släckt, eller så är det något annat som bara är en byte.
        assert_eq!(see(&[frame(0, &[0, 12])]), Some(false));
        assert_eq!(see(&[frame(0, &[1])]), Some(false));
        assert_eq!(see(&[frame(0, &[1, 16, 9, 9])]), Some(true));
        // I 7.1 kan det stå i den andra delströmmen, och nästa ram ändrar inget.
        assert_eq!(see(&[frame(0, &[]), frame(1, &[1, 12]), frame(0, &[])]), Some(true));
        // Mitt i en ram, avhugget och skräp säger inget.
        assert_eq!(seen(Codec::Eac3, &frame(0, &[1, 12])[1..]), None);
        assert_eq!(seen(Codec::Eac3, &frame(0, &[1, 12])[..20]), None);
        assert_eq!(seen(Codec::Aac, &frame(0, &[1, 12])), None);
        for size in 0..128 {
            let _ = seen(Codec::Eac3, &frame(0, &[1, 12])[..size]);
        }
    }

    #[test]
    fn market_i_mp4() {
        // En delström utan fler kanaler, och en med: då är den en byte längre.
        let alone = [0x0c, 0x00, 0x20, 0x0f, 0x00];
        let more = [0x0c, 0x00, 0x20, 0x0f, 0x02, 0x01];
        assert!(!told(&alone) && !told(&more) && !told(&[]) && !told(&[0, 7]));
        assert!(told(&[&alone[..], &[1, 16]].concat()) && told(&[&more[..], &[1, 12, 0]].concat()));
        assert!(!told(&[&alone[..], &[0, 16]].concat()) && !told(&[&alone[..], &[1]].concat()));
    }
}
