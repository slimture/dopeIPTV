//! In Matroska, H.264 and HEVC are stored with the length before each unit. TV broadcasts and our
//! decoders use start codes (Annex B). Here the one is turned into the other, with the parameter sets
//! in front of each key frame.
use super::Codec;

const START: [u8; 4] = [0, 0, 0, 1];

/// Make a new one after a seek in the file, so that old parameter sets do not come along.
pub struct AnnexB {
    hevc: bool,
    /// Bytes per length. Zero when the picture already has start codes.
    length: usize,
    /// The parameter sets in effect, in the order they are to be sent.
    sets: Vec<Set>,
}

struct Set {
    kind: u8,
    id: u32,
    data: Vec<u8>,
}

impl AnnexB {
    /// `private` is the track's `private`: avcC or hvcC. Gives None when it is broken, or for other
    /// formats.
    pub fn new(codec: Codec, private: &[u8]) -> Option<Self> {
        let hevc = match codec {
            Codec::H264 => false,
            Codec::Hevc => true,
            _ => return None,
        };
        let mut this = Self { hevc, length: 0, sets: Vec::new() };
        if private.is_empty() || private.starts_with(&[0, 0, 1]) || private.starts_with(&START) {
            for unit in units(private) {
                this.keep(unit);
            }
        } else if hevc {
            this.length = usize::from(private.get(21)? & 3) + 1;
            let mut rest = private.get(23..)?;
            for _ in 0..private[22] {
                let count = u16::from_be_bytes([*rest.get(1)?, *rest.get(2)?]);
                rest = &rest[3..];
                for _ in 0..count {
                    this.keep(sized(&mut rest)?);
                }
            }
        } else {
            this.length = usize::from(private.get(4)? & 3) + 1;
            let mut rest = private.get(5..)?;
            for mask in [0x1f, 0xff] {
                let (&count, after) = rest.split_first()?;
                rest = after;
                for _ in 0..count & mask {
                    this.keep(sized(&mut rest)?);
                }
            }
        }
        Some(this)
    }

    /// The whole packet with start codes. Broken lengths: what could be read.
    pub fn convert(&mut self, packet: &[u8], keyframe: bool) -> Vec<u8> {
        let units = if self.length == 0 { units(packet) } else { self.split(packet) };
        let mut out = Vec::with_capacity(packet.len() + 256);
        let mut rest = &units[..];
        // A delimiter must come first of all.
        if let [first, after @ ..] = rest
            && self.kind(first) == if self.hevc { 35 } else { 9 }
        {
            add(&mut out, first);
            rest = after;
        }
        if keyframe || units.iter().any(|u| self.random_access(u)) {
            for set in self.sets.iter().filter(|s| !units.contains(&&s.data[..])) {
                add(&mut out, &set.data);
            }
        }
        for unit in rest {
            add(&mut out, unit);
        }
        // Parameter sets can change in the middle of the file and then also apply to later key frames.
        for unit in &units {
            if !matches!(self.kind(unit), 39 | 40) {
                self.keep(unit);
            }
        }
        out
    }

    fn split<'a>(&self, mut packet: &'a [u8]) -> Vec<&'a [u8]> {
        let mut units = Vec::new();
        while let Some((length, rest)) = packet.split_at_checked(self.length) {
            let length = length.iter().fold(0usize, |v, &b| v << 8 | usize::from(b));
            let Some((unit, rest)) = rest.split_at_checked(length) else { break };
            if !unit.is_empty() {
                units.push(unit);
            }
            packet = rest;
        }
        units
    }

    fn kind(&self, unit: &[u8]) -> u8 {
        if self.hevc { unit[0] >> 1 & 0x3f } else { unit[0] & 0x1f }
    }

    fn random_access(&self, unit: &[u8]) -> bool {
        if self.hevc { (16..=21).contains(&self.kind(unit)) } else { self.kind(unit) == 5 }
    }

    /// Saves a parameter set, in place of the one with the same number.
    fn keep(&mut self, unit: &[u8]) {
        if unit.is_empty() {
            return;
        }
        // Information about for example HDR can be in hvcC.
        let known = if self.hevc && self.kind(unit) == 39 { Some((39, 0)) } else { parameter(self.hevc, unit) };
        let Some((kind, id)) = known else { return };
        let at = self.sets.partition_point(|s| (s.kind, s.id) < (kind, id));
        let known = self.sets.get(at).is_some_and(|s| (s.kind, s.id) == (kind, id));
        if known && kind != 39 {
            self.sets[at].data = unit.to_vec();
        } else if self.sets.len() < 512 {
            self.sets.insert(at, Set { kind, id, data: unit.to_vec() });
        }
    }
}

/// Which kind of parameter set it is and its number, if it is one.
pub(crate) fn parameter(hevc: bool, unit: &[u8]) -> Option<(u8, u32)> {
    let first = *unit.first()?;
    let kind = if hevc { first >> 1 & 0x3f } else { first & 0x1f };
    let id = match (hevc, kind) {
        (false, 7) => ue(unit, 32),
        (false, 8) => ue(unit, 8),
        (true, 32) => unit.get(2).map(|b| u32::from(b >> 4)),
        (true, 33) => hevc_sps(unit),
        (true, 34) => ue(unit, 16),
        _ => None,
    };
    // The highest number allowed is 255, for PPS in H.264.
    Some((kind, id.filter(|&id| id < 256)?))
}

fn add(out: &mut Vec<u8>, unit: &[u8]) {
    out.extend(START);
    out.extend(unit);
}

/// Two bytes of length and then the content.
fn sized<'a>(data: &mut &'a [u8]) -> Option<&'a [u8]> {
    let (length, rest) = data.split_at_checked(2)?;
    let (unit, rest) = rest.split_at_checked(usize::from(length[0]) << 8 | usize::from(length[1]))?;
    *data = rest;
    Some(unit)
}

/// The units between the start codes.
pub(crate) fn units(data: &[u8]) -> Vec<&[u8]> {
    let mut units = Vec::new();
    let mut from = None;
    let mut at = 0;
    while at + 3 <= data.len() {
        if data[at..at + 3] == [0, 0, 1] {
            units.extend(from.map(|f| &data[f..at]));
            at += 3;
            from = Some(at);
        } else {
            at += 1;
        }
    }
    units.extend(from.map(|f| &data[f..]));
    // Trailing zeros belong to the next start code.
    for unit in &mut units {
        let end = unit.iter().rposition(|&b| b != 0).map_or(0, |e| e + 1);
        *unit = &unit[..end];
    }
    units.retain(|u| !u.is_empty());
    units
}

/// The beginning of the unit, without the threes that only protect against false start codes.
fn plain(unit: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut zeros = 0;
    for &byte in unit.iter().take(200) {
        if zeros >= 2 && byte == 3 {
            zeros = 0;
            continue;
        }
        zeros = if byte == 0 { zeros + 1 } else { 0 };
        out.push(byte);
    }
    out
}

/// An Exp-Golomb number that starts at bit `at`.
fn ue(unit: &[u8], at: usize) -> Option<u32> {
    let data = plain(unit);
    let bit = |n: usize| data.get(n / 8).map(|b| u32::from(b >> (7 - n % 8) & 1));
    let mut zeros = 0;
    while bit(at + zeros)? == 0 {
        zeros += 1;
        if zeros > 16 {
            return None;
        }
    }
    let mut value = 0;
    for n in 0..=zeros {
        value = value << 1 | bit(at + zeros + n)?;
    }
    Some(value - 1)
}

/// The number comes after profile and level, which vary in length.
fn hevc_sps(unit: &[u8]) -> Option<u32> {
    let data = plain(unit);
    let layers = usize::from(data.get(2)? >> 1 & 7);
    let mut at = 16 + 8 + 96;
    if layers > 0 {
        let flags = u16::from_be_bytes([*data.get(15)?, *data.get(16)?]);
        for layer in 0..layers {
            let flag = |n: usize| usize::from(flags >> (15 - 2 * layer - n) & 1);
            at += 88 * flag(0) + 8 * flag(1);
        }
        at += 16;
    }
    ue(unit, at)
}
