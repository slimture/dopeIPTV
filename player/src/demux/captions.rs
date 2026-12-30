//! Closed captions from the compressed picture (ATSC A/53, part 4), before anyone decodes it. Then it
//! does not matter whether the processor, the GPU or the phone does it.
use super::Codec;

/// Where the captions can be in a picture.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Carrier {
    /// Bytes per length before each unit, or zero when there are start codes.
    H264(usize),
    Hevc(usize),
    Mpeg2,
}

impl Carrier {
    /// `private` is the track's `private`. Gives None for formats without captions.
    pub fn new(codec: Codec, private: &[u8]) -> Option<Self> {
        // The same rule as in `annexb`: anything other than start codes is avcC or hvcC.
        let sized = !private.is_empty() && !private.starts_with(&[0, 0, 1]) && !private.starts_with(&[0, 0, 0, 1]);
        let length = |at: usize| if sized { private.get(at).map_or(0, |b| usize::from(b & 3) + 1) } else { 0 };
        match codec {
            Codec::H264 => Some(Self::H264(length(4))),
            Codec::Hevc => Some(Self::Hevc(length(21))),
            Codec::Mpeg2Video => Some(Self::Mpeg2),
            _ => None,
        }
    }

    /// The captions in a picture, three bytes at a time: the kind (0 and 1 are line 21, 3 and 2 the start
    /// and the continuation of a packet in CEA-708) and two bytes of content.
    pub fn read(self, data: &[u8]) -> Vec<u8> {
        let mut out = Vec::new();
        match self {
            Self::H264(0) => units(data, |unit| if unit[0] & 0x1f == 6 { sei(&unit[1..], &mut out) }),
            Self::Hevc(0) => units(data, |unit| if is_hevc_sei(unit) { sei(&unit[2..], &mut out) }),
            Self::H264(size) => sized(data, size, |unit| if unit[0] & 0x1f == 6 { sei(&unit[1..], &mut out) }),
            Self::Hevc(size) => sized(data, size, |unit| if is_hevc_sei(unit) { sei(&unit[2..], &mut out) }),
            Self::Mpeg2 => units(data, |unit| if unit[0] == 0xb2 { atsc(&unit[1..], &mut out) }),
        }
        out
    }
}

fn is_hevc_sei(unit: &[u8]) -> bool {
    unit.len() > 2 && matches!(unit[0] >> 1 & 0x3f, 39 | 40)
}

fn sized(mut data: &[u8], size: usize, mut each: impl FnMut(&[u8])) {
    while let Some((length, rest)) = data.split_at_checked(size) {
        let length = length.iter().fold(0usize, |v, &b| v << 8 | usize::from(b));
        let (unit, after) = rest.split_at_checked(length).unwrap_or((rest, &[]));
        if !unit.is_empty() {
            each(unit);
        }
        data = after;
    }
}

/// The units after each start code. Only one byte in three needs to be read, because most are larger
/// than one and then cannot belong to any.
fn units(data: &[u8], mut each: impl FnMut(&[u8])) {
    let (mut at, mut from) = (2, None);
    while let Some(&byte) = data.get(at) {
        if byte > 1 {
            at += 3;
        } else if byte == 0 {
            at += 1;
        } else {
            if data[at - 1] == 0 && data[at - 2] == 0 {
                if let Some(from) = from.filter(|&f| f < at - 2) {
                    each(&data[from..at - 2]);
                }
                from = Some(at + 1);
            }
            at += 3;
        }
    }
    if let Some(unit) = from.and_then(|f| data.get(f..)).filter(|u| !u.is_empty()) {
        each(unit);
    }
}

/// The messages in an SEI unit, without the header of the unit. It is the same in H.264 and HEVC.
fn sei(unit: &[u8], out: &mut Vec<u8>) {
    let (mut plain, mut zeros) = (Vec::with_capacity(unit.len()), 0);
    for &byte in unit {
        if zeros >= 2 && byte == 3 {
            zeros = 0;
            continue;
        }
        zeros = if byte == 0 { zeros + 1 } else { 0 };
        plain.push(byte);
    }
    let mut rest = &plain[..];
    let number = |rest: &mut &[u8]| -> Option<usize> {
        let mut value = 0;
        loop {
            let (&byte, after) = rest.split_first()?;
            *rest = after;
            value += usize::from(byte);
            if byte != 0xff {
                return Some(value);
            }
        }
    };
    // The last thing left is the trailing bits, a one and zeros.
    while rest.len() > 2 {
        let Some((kind, size)) = number(&mut rest).zip(number(&mut rest)) else { return };
        // A broken length: what is there has to do.
        let (body, after) = rest.split_at_checked(size).unwrap_or((rest, &[]));
        // The country is the USA and the sender ATSC.
        if let (4, [0xb5, 0, 0x31, body @ ..]) = (kind, body) {
            atsc(body, out);
        }
        rest = after;
    }
}

/// A/53, 6.2.3: "GA94", kind 3 and then cc_data.
fn atsc(body: &[u8], out: &mut Vec<u8>) {
    let [b'G', b'A', b'9', b'4', 3, flags, _, rest @ ..] = body else { return };
    if flags & 0x40 == 0 {
        return;
    }
    let all = rest.chunks_exact(3).take(usize::from(flags & 0x1f));
    // What is not marked as valid is only padding.
    out.extend(all.filter(|c| c[0] & 4 != 0).flat_map(|c| [c[0] & 3, c[1], c[2]]));
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cc() -> Vec<u8> {
        let mut data = b"\xb5\x00\x31GA94\x03\x44\xff".to_vec();
        // The third is padding, and the zeros need protection in a picture.
        data.extend([0xfc, 0x94, 0x20, 0xfd, 0x80, 0x80, 0xf8, 0, 0, 0xff, 0, 0, 0xff]);
        data
    }

    const RIGHT: [u8; 9] = [0, 0x94, 0x20, 1, 0x80, 0x80, 3, 0, 0];

    fn escaped(data: &[u8]) -> Vec<u8> {
        let (mut out, mut zeros) = (Vec::new(), 0);
        for &b in data {
            if zeros >= 2 && b <= 3 {
                out.push(3);
                zeros = 0;
            }
            zeros = if b == 0 { zeros + 1 } else { 0 };
            out.push(b);
        }
        out
    }

    #[test]
    fn ur_alla_tre_formaten() {
        let mut message = vec![1, 2, 9, 9, 4, cc().len() as u8];
        message.extend(cc());
        message.push(0x80);
        let coded = escaped(&message);
        let h264 = [&[6][..], &coded].concat();
        let hevc = [&[39 << 1, 1][..], &coded].concat();
        let slice = [0x65, 1, 2, 3, 0, 0, 3, 1, 9];
        let marked = |unit: &[u8]| [&[0, 0, 0, 1, 9, 0xf0, 0, 0, 1][..], unit, &[0, 0, 0, 1], &slice].concat();
        let counted = |unit: &[u8]| [&(unit.len() as u32).to_be_bytes()[..], unit, &9u32.to_be_bytes(), &slice].concat();
        let read = |codec, private: &[u8], data: &[u8]| Carrier::new(codec, private).unwrap().read(data);
        assert_eq!(read(Codec::H264, &[], &marked(&h264)), RIGHT);
        assert_eq!(read(Codec::Hevc, &[], &marked(&hevc)), RIGHT);
        assert_eq!(read(Codec::H264, &[1, 100, 0, 40, 0xff], &counted(&h264)), RIGHT);
        let hvcc: Vec<u8> = [1].into_iter().chain([0; 20]).chain([0xff, 0]).collect();
        assert_eq!(read(Codec::Hevc, &hvcc, &counted(&hevc)), RIGHT);
        let picture = [&[0, 0, 1, 0, 1, 2, 0, 0, 1, 0xb2][..], &cc()[3..], &[0, 0, 1, 1, 5, 5]].concat();
        assert_eq!(read(Codec::Mpeg2Video, &[], &picture), RIGHT);
        assert!(Carrier::new(Codec::Av1, &[]).is_none());
        // Other things in the same kind of message are not captions.
        assert!(read(Codec::H264, &[], &marked(&[6, 4, 9, 0xb5, 0, 0x3c, 0, 1, 4, 0, 0, 0, 0x80])).is_empty());
        for end in 0..picture.len() {
            read(Codec::Mpeg2Video, &[], &picture[..end]);
            read(Codec::H264, &[], &marked(&h264)[..end.min(h264.len())]);
        }
    }

    #[test]
    fn delarna_ar_desamma_som_nar_varje_byte_lases() {
        let mut seed = 1u32;
        for _ in 0..3000 {
            let mut next = || {
                seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                seed >> 24
            };
            let size = next() as usize % 60;
            let data: Vec<u8> = (0..size).map(|_| [0, 0, 1, 7][next() as usize % 4]).collect();
            let starts: Vec<usize> = (0..data.len().saturating_sub(2)).filter(|&n| data[n..n + 3] == [0, 0, 1]).collect();
            let ends = starts.iter().skip(1).copied().chain([data.len()]);
            let right: Vec<&[u8]> = starts.iter().zip(ends).map(|(&a, b)| &data[a + 3..b]).filter(|u| !u.is_empty()).collect();
            let mut got = Vec::new();
            units(&data, |u| got.push(u.to_vec()));
            assert_eq!(got, right, "{data:?}");
        }
    }

    #[test]
    fn skadade_bilder_ger_aldrig_mer_an_de_innehaller() {
        let mut seed = 5u32;
        let mut next = move || {
            seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            (seed >> 16) as usize
        };
        let message = [&[4, cc().len() as u8][..], &cc(), &[0x80]].concat();
        let h264 = [&[0, 0, 1, 6][..], &escaped(&message), &[0, 0, 1, 0x65, 9, 9, 9]].concat();
        let hevc = [&[0, 0, 1, 39 << 1, 1][..], &escaped(&message), &[0, 0, 1, 2, 1, 9, 9]].concat();
        let mpeg2 = [&[0, 0, 1, 0xb2][..], &cc()[3..], &[0, 0, 1, 1, 9, 9]].concat();
        let avc = [&[0, 0, 0, message.len() as u8 + 1, 6][..], &message].concat();
        for _ in 0..50_000 {
            for data in [&h264, &hevc, &mpeg2, &avc] {
                let mut data = data.clone();
                for _ in 0..next() % 4 {
                    let at = next() % data.len();
                    data[at] = [next() as u8, 0, 1, 0xff][next() % 4];
                }
                data.truncate(if next() % 3 == 0 { next() % (data.len() + 1) } else { data.len() });
                for size in 0..5 {
                    for carrier in [Carrier::H264(size), Carrier::Hevc(size), Carrier::Mpeg2] {
                        let got = carrier.read(&data);
                        assert!(got.len() <= data.len() && got.len() % 3 == 0 && got.chunks(3).all(|c| c[0] < 4));
                    }
                }
            }
        }
    }
}
