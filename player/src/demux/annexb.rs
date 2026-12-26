//! H.264 och HEVC ligger i Matroska med längden före varje del. TV-sändningar
//! och våra avkodare använder startkoder (Annex B). Här görs det ena till det
//! andra, med parametrarna framför varje nyckelbild.
use super::Codec;

const START: [u8; 4] = [0, 0, 0, 1];

/// Gör en ny efter ett hopp i filen, så att gamla parametrar inte följer med.
pub struct AnnexB {
    hevc: bool,
    /// Bytes per längd. Noll när bilden redan har startkoder.
    length: usize,
    /// Parametrarna som gäller, i den ordning de ska skickas.
    sets: Vec<Set>,
}

struct Set {
    kind: u8,
    id: u32,
    data: Vec<u8>,
}

impl AnnexB {
    /// `private` är spårets `private`: avcC eller hvcC. Ger inget när den är
    /// trasig, eller för andra format.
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

    /// Hela paketet med startkoder. Trasiga längder: det som gick att läsa.
    pub fn convert(&mut self, packet: &[u8], keyframe: bool) -> Vec<u8> {
        let units = if self.length == 0 { units(packet) } else { self.split(packet) };
        let mut out = Vec::with_capacity(packet.len() + 256);
        let mut rest = &units[..];
        // En avgränsare ska ligga först av allt.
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
        // Parametrar kan bytas mitt i filen och gäller då även senare nyckelbilder.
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

    /// Sparar en parameter, i stället för den med samma nummer.
    fn keep(&mut self, unit: &[u8]) {
        if unit.is_empty() {
            return;
        }
        // Upplysningar om till exempel HDR kan ligga i hvcC.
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

/// Vilken sorts parameter det är och dess nummer, om det är en.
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
    // Högsta tillåtna nummer är 255, för PPS i H.264.
    Some((kind, id.filter(|&id| id < 256)?))
}

fn add(out: &mut Vec<u8>, unit: &[u8]) {
    out.extend(START);
    out.extend(unit);
}

/// Två bytes längd och sedan innehållet.
fn sized<'a>(data: &mut &'a [u8]) -> Option<&'a [u8]> {
    let (length, rest) = data.split_at_checked(2)?;
    let (unit, rest) = rest.split_at_checked(usize::from(length[0]) << 8 | usize::from(length[1]))?;
    *data = rest;
    Some(unit)
}

/// Delarna mellan startkoderna.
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
    // Nollor sist hör till nästa startkod.
    for unit in &mut units {
        let end = unit.iter().rposition(|&b| b != 0).map_or(0, |e| e + 1);
        *unit = &unit[..end];
    }
    units.retain(|u| !u.is_empty());
    units
}

/// Början av delen, utan de treor som bara skyddar mot falska startkoder.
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

/// Ett Exp-Golomb-tal som börjar vid biten `at`.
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

/// Numret ligger efter profil och nivå, som är olika långa.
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
