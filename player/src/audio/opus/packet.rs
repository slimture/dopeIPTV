//! The outer parts of the packet: frames in a packet (RFC 6716, section 3), the description of
//! the channels (RFC 7845) and the header around each packet in TS.

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Mode {
    Silk,
    Hybrid,
    Celt,
}

#[derive(Clone, Copy, Debug)]
pub struct Header {
    pub mode: Mode,
    /// The first CELT band that does not exist.
    pub end: usize,
    /// SILK's numbers per millisecond.
    pub rate: usize,
    /// The length of the frame in numbers at 48 kHz.
    pub size: usize,
    pub stereo: bool,
}

impl Header {
    fn new(byte: u8) -> Self {
        let config = byte as usize >> 3;
        let (mode, end, rate, size) = match config {
            0..12 => (Mode::Silk, [13, 17, 17][config / 4], [8, 12, 16][config / 4], [480, 960, 1920, 2880][config % 4]),
            12..16 => (Mode::Hybrid, [19, 21][config / 2 - 6], 16, [480, 960][config % 2]),
            _ => (Mode::Celt, [13, 17, 19, 21][config / 4 - 4], 16, 120 << (config % 4)),
        };
        Self { mode, end, rate, size, stereo: byte & 4 != 0 }
    }
}

/// This many samples at 48 kHz are in a packet.
pub fn samples(packet: &[u8]) -> usize {
    let Some(&first) = packet.first() else { return 0 };
    let count = match first & 3 {
        0 => 1,
        1 | 2 => 2,
        _ => packet.get(1).map_or(0, |b| usize::from(b & 63)),
    };
    (count * Header::new(first).size).min(5760)
}

fn length(data: &mut &[u8]) -> Option<usize> {
    let first = take(data, 1)?[0] as usize;
    if first < 252 { Some(first) } else { Some(first + 4 * take(data, 1)?[0] as usize) }
}

pub fn take<'a>(data: &mut &'a [u8], count: usize) -> Option<&'a [u8]> {
    let (first, rest) = data.split_at_checked(count)?;
    *data = rest;
    Some(first)
}

/// The frames in the next packet. When several streams are in a row, all except the
/// last have their length written out, and then `last` is false.
pub fn frames<'a>(data: &mut &'a [u8], last: bool) -> Option<(Header, Vec<&'a [u8]>)> {
    let first = take(data, 1)?[0];
    let header = Header::new(first);
    let mut lengths = Vec::new();
    let mut padding = 0;
    let mut same = true;
    let count = match first & 3 {
        0 => 1,
        1 => 2,
        2 => {
            same = false;
            lengths.push(length(data)?);
            2
        }
        _ => {
            let about = take(data, 1)?[0];
            let count = about as usize & 63;
            if count == 0 || count * header.size > 5760 {
                return None;
            }
            while about & 0x40 != 0 {
                let more = take(data, 1)?[0] as usize;
                padding += more.min(254);
                if more < 255 {
                    break;
                }
            }
            same = about & 0x80 == 0;
            if !same {
                for _ in 1..count {
                    lengths.push(length(data)?);
                }
            }
            count
        }
    };
    if !last {
        let each = length(data)?;
        lengths.resize(count, each);
    } else {
        let left = data.len().checked_sub(padding)?;
        if same {
            if left % count != 0 {
                return None;
            }
            lengths.resize(count, left / count);
        } else {
            lengths.push(left.checked_sub(lengths.iter().sum())?);
        }
    }
    if lengths.iter().any(|&l| l > 1275) {
        return None;
    }
    let frames = lengths.iter().map(|&l| take(data, l)).collect::<Option<_>>()?;
    take(data, padding)?;
    Some((header, frames))
}

/// How the streams become channels.
#[derive(Clone, Debug, PartialEq)]
pub struct Layout {
    pub channels: usize,
    pub streams: usize,
    /// This many of the first streams are stereo.
    pub coupled: usize,
    /// The channel's place among the streams' channels, or 255 for silent.
    pub map: Vec<u8>,
    /// Times all values.
    pub gain: f32,
    /// Values to skip at the start of the whole stream. The container has them too.
    pub skip: usize,
    /// Whether the channels are ordered as in Vorbis. Otherwise nobody knows what they are.
    pub known: bool,
}

impl Layout {
    pub fn read(private: &[u8]) -> Result<Self, String> {
        match private {
            [] => Self::family(2, 0, &[]),
            [b'O', b'p', b'u', b's', b'H', b'e', b'a', b'd', version, channels, rest @ ..]
                if *version < 16 && rest.len() >= 9 =>
            {
                let mut layout = Self::family(*channels as usize, rest[8], &rest[9..])?;
                layout.skip = u16::from_le_bytes([rest[0], rest[1]]) as usize;
                let gain = i16::from_le_bytes([rest[6], rest[7]]);
                layout.gain = 10f32.powf(gain as f32 / 5120.0);
                Ok(layout)
            }
            &[code, ref rest @ ..] => Self::broadcast(code, rest),
        }
        .and_then(Self::check)
    }

    fn family(channels: usize, family: u8, rest: &[u8]) -> Result<Self, String> {
        let known = family <= 1;
        if family == 0 && (1..=2).contains(&channels) {
            let map = (0..channels as u8).collect();
            return Ok(Self { channels, streams: 1, coupled: channels - 1, map, gain: 1.0, skip: 0, known });
        }
        match rest {
            [streams, coupled, map @ ..]
                if matches!(family, 1 | 255) && map.len() >= channels && (family == 255 || channels <= 8) =>
            {
                let map = map[..channels].to_vec();
                Ok(Self { channels, streams: *streams as usize, coupled: *coupled as usize, map, gain: 1.0, skip: 0, known })
            }
            _ => Err(format!("Opus with channel family {family} is not supported")),
        }
    }

    /// The code in TS: 1 to 8 are ordinary channels, and from 0x82 all are mono.
    fn broadcast(code: u8, rest: &[u8]) -> Result<Self, String> {
        let layout = |channels: usize, streams: usize, map: &[u8], known: bool| Self {
            channels,
            streams,
            coupled: map.iter().filter(|m| **m != 255).count() - streams,
            map: map.to_vec(),
            gain: 1.0,
            skip: 0,
            known,
        };
        Ok(match code {
            0 => layout(2, 2, &[0, 1], true),
            1 => layout(1, 1, &[0], true),
            2 => layout(2, 1, &[0, 1], true),
            3 => layout(3, 2, &[0, 2, 1], true),
            4 => layout(4, 2, &[0, 1, 2, 3], true),
            5 => layout(5, 3, &[0, 4, 1, 2, 3], true),
            6 => layout(6, 4, &[0, 4, 1, 2, 3, 5], true),
            7 => layout(7, 4, &[0, 4, 1, 2, 3, 5, 6], true),
            8 => layout(8, 5, &[0, 6, 1, 2, 3, 4, 5, 7], true),
            0x82..=0x88 => {
                let count = code & 15;
                layout(count as usize, count as usize, &(0..count).collect::<Vec<_>>(), true)
            }
            _ => return Err(format!("Opus in TS with channel code {code:#x} ({} bytes) is not supported", rest.len())),
        })
    }

    fn check(self) -> Result<Self, String> {
        let all = self.streams + self.coupled;
        let sound = self.channels > 0 && self.streams > 0 && self.coupled <= self.streams && all <= 255;
        if !sound || self.map.iter().any(|&m| m != 255 && m as usize >= all) {
            return Err("The channels in Opus are described wrongly".into());
        }
        Ok(self)
    }
}

/// A packet in TS, and how many values are to be removed at the start and the end.
pub struct Unit<'a> {
    pub data: &'a [u8],
    pub start: usize,
    pub end: usize,
}

pub fn unit<'a>(data: &mut &'a [u8]) -> Option<Unit<'a>> {
    let head = take(data, 2)?;
    if head[0] != 0x7f || head[1] & 0xe0 != 0xe0 {
        return None;
    }
    let mut size = 0;
    loop {
        let more = take(data, 1)?[0] as usize;
        size += more;
        if more < 255 {
            break;
        }
    }
    let mut trim = |bit: u8| {
        if head[1] & bit == 0 {
            return Some(0);
        }
        take(data, 2).map(|t| u16::from_be_bytes([t[0], t[1]]) as usize & 0x1fff)
    };
    let (start, end) = (trim(0x10)?, trim(0x08)?);
    if head[1] & 0x04 != 0 {
        let more = take(data, 1)?[0] as usize;
        take(data, more)?;
    }
    Some(Unit { data: take(data, size)?, start, end })
}
