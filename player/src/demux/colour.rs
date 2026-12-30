//! Colors and brightness, the way the file describes them.
use super::mkv::ebml::{Elements, float, uint};
use super::mp4::boxes::Fields;

/// The numbers for colors are those in ITU-T H.273; 2 means unknown.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ColourInfo {
    pub primaries: u8,
    /// For example 16 for PQ (HDR10) and 18 for HLG.
    pub transfer: u8,
    pub matrix: u8,
    /// The full range is used. Missing when the file says nothing.
    pub full_range: Option<bool>,
    pub mastering: Option<Mastering>,
    /// The brightest pixel, and the brightest picture on average, in cd/m².
    pub light: Option<(u16, u16)>,
}

/// The display the picture was made on (SMPTE ST 2086).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Mastering {
    /// Red, green and blue as x and y, in steps of 0.00002.
    pub primaries: [(u16, u16); 3],
    pub white: (u16, u16),
    /// In steps of 0.0001 cd/m².
    pub brightest: u32,
    pub darkest: u32,
}

impl Default for ColourInfo {
    fn default() -> Self {
        Self { primaries: 2, transfer: 2, matrix: 2, full_range: None, mastering: None, light: None }
    }
}

fn steps(value: f64, per: f64) -> u32 {
    (value * per).round() as u32
}

fn place(x: f64, y: f64) -> (u16, u16) {
    let one = |v| steps(v, 50_000.0).min(u16::MAX.into()) as u16;
    (one(x), one(y))
}

impl ColourInfo {
    /// Is anything stated at all?
    pub fn known(self) -> Option<Self> {
        (self != Self::default()).then_some(self)
    }

    /// With what is missing here taken from there.
    pub fn or(self, other: Option<Self>) -> Self {
        let Some(other) = other else { return self };
        let said = |a, b| if a == 2 { b } else { a };
        Self {
            primaries: said(self.primaries, other.primaries),
            transfer: said(self.transfer, other.transfer),
            matrix: said(self.matrix, other.matrix),
            full_range: self.full_range.or(other.full_range),
            mastering: self.mastering.or(other.mastering),
            light: self.light.or(other.light),
        }
    }

    /// `Colour` in Matroska (RFC 9559, 5.1.4.1.28.16).
    pub fn from_mkv(data: &[u8]) -> Option<Self> {
        let mut info = Self::default();
        let (mut most, mut average) = (None, None);
        for (id, d) in Elements(data) {
            let small = uint(d).and_then(|v| u8::try_from(v).ok()).unwrap_or(2);
            let level = uint(d).map(|v| v.min(u16::MAX.into()) as u16);
            match id {
                0x55b1 => info.matrix = small,
                0x55b9 => info.full_range = [None, Some(false), Some(true)].get(usize::from(small)).copied().flatten(),
                0x55ba => info.transfer = small,
                0x55bb => info.primaries = small,
                0x55bc => most = level,
                0x55bd => average = level,
                0x55d0 => info.mastering = mastering(d),
                _ => {}
            }
        }
        if most.is_some() || average.is_some() {
            info.light = Some((most.unwrap_or(0), average.unwrap_or(0)));
        }
        info.known()
    }

    /// The boxes in an MP4 description. `get` finds a box.
    pub fn from_mp4<'a>(get: impl Fn(&[u8; 4]) -> Option<&'a [u8]>) -> Option<Self> {
        let mut info = Self::default();
        let small = |v: Option<u16>| v.and_then(|v| u8::try_from(v).ok()).unwrap_or(2);
        if let Some(colr) = get(b"colr") {
            let mut fields = Fields(colr);
            let kind = fields.take(4);
            if matches!(kind, Some(b"nclx" | b"nclc")) {
                info.primaries = small(fields.u16());
                info.transfer = small(fields.u16());
                info.matrix = small(fields.u16());
                info.full_range = fields.u8().filter(|_| kind == Some(b"nclx")).map(|b| b & 0x80 != 0);
            }
        } else if let Some([1, _, _, _, _, _, layout, primaries, transfer, matrix, ..]) = get(b"vpcC") {
            (info.primaries, info.transfer, info.matrix) = (*primaries, *transfer, *matrix);
            info.full_range = Some(layout & 1 != 0);
        }
        info.mastering = get(b"mdcv").and_then(|d| {
            let mut fields = Fields(d);
            let mut pair = || Some((fields.u16()?, fields.u16()?));
            // Green, blue, red, as in H.265.
            let (green, blue, red, white) = (pair()?, pair()?, pair()?, pair()?);
            Some(Mastering { primaries: [red, green, blue], white, brightest: fields.u32()?, darkest: fields.u32()? })
        });
        info.light = get(b"clli").and_then(|d| {
            let mut fields = Fields(d);
            Some((fields.u16()?, fields.u16()?))
        });
        // VP9 has its own boxes ("VP Codec ISO Media File Format Binding").
        info.mastering = info.mastering.or_else(|| {
            let (_, _, mut fields) = Fields::full(get(b"SmDm")?)?;
            let mut pair = || Some(place(f64::from(fields.u16()?) / 65536.0, f64::from(fields.u16()?) / 65536.0));
            let (red, green, blue, white) = (pair()?, pair()?, pair()?, pair()?);
            let brightest = steps(f64::from(fields.u32()?) / 256.0, 10_000.0);
            let darkest = steps(f64::from(fields.u32()?) / 16384.0, 10_000.0);
            Some(Mastering { primaries: [red, green, blue], white, brightest, darkest })
        });
        info.light = info.light.or_else(|| {
            let (_, _, mut fields) = Fields::full(get(b"CoLL")?)?;
            Some((fields.u16()?, fields.u16()?))
        });
        info.known()
    }
}

fn mastering(data: &[u8]) -> Option<Mastering> {
    let mut values = [None; 10];
    for (id, d) in Elements(data) {
        if let Some(value) = usize::try_from(id).ok().and_then(|id| values.get_mut(id.wrapping_sub(0x55d1))) {
            *value = float(d).filter(|v| (0.0..=1e5).contains(v));
        }
    }
    let at = |i: usize| Some(place(values[i]?, values[i + 1]?));
    Some(Mastering {
        primaries: [at(0)?, at(2)?, at(4)?],
        white: at(6)?,
        brightest: steps(values[8]?, 10_000.0),
        darkest: steps(values[9]?, 10_000.0),
    })
}
