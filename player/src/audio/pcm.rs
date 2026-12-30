//! Uncompressed audio: as in Matroska (RFC 9559 with its accompanying list of formats) and as in
//! Blu-ray, where each packet starts with a four-byte header.
use super::aac::Speaker::{self, *};
use super::{layout, mp2::Format};
use crate::demux::AudioInfo;

/// This is how the TS reader marks audio from Blu-ray.
pub const BLURAY: &[u8] = b"HDMV";

#[derive(Debug, Clone, Copy)]
enum Kind {
    Plain { format: Format, bits: u32, big_endian: bool, float: bool },
    Bluray,
}

pub struct Pcm {
    pub format: Format,
    pub speakers: Vec<Speaker>,
    /// The channels interleaved, between -1 and 1. Everything down to 32 bits fits exactly.
    pub samples: Vec<f64>,
}

/// A packet never holds more than one second of the largest there is, and unpacked it gets up to
/// twelve times larger.
const MOST: usize = 8 << 20;

pub struct Decoder {
    kind: Kind,
}

impl Decoder {
    /// `private` is `AudioInfo::to_bytes`, or `BLURAY`.
    pub fn new(private: &[u8], big_endian: bool, float: bool) -> Result<Self, String> {
        if private == BLURAY {
            return Ok(Self { kind: Kind::Bluray });
        }
        let info = AudioInfo::from_bytes(private).ok_or("uncompressed sound without a description")?;
        let known = if float { matches!(info.bits, 32 | 64) } else { matches!(info.bits, 8 | 16 | 24 | 32) };
        if !known || info.rate == 0 || !(1..=64).contains(&info.channels) {
            return Err(format!("uncompressed sound with {} bits, {} channels and {} Hz is not supported",
                info.bits, info.channels, info.rate));
        }
        let format = Format { rate: info.rate, channels: info.channels as usize };
        Ok(Self { kind: Kind::Plain { format, bits: info.bits, big_endian, float } })
    }

    /// A whole packet. None if it is broken or empty.
    pub fn decode(&self, packet: &[u8]) -> Option<Pcm> {
        if packet.len() > MOST {
            return None;
        }
        match self.kind {
            Kind::Plain { format, bits, big_endian, float } => {
                let width = bits as usize / 8;
                let whole = packet.len() / (width * format.channels) * width * format.channels;
                let samples = values(&packet[..whole], width, big_endian, float);
                (whole > 0).then(|| Pcm { format, speakers: layout::wave(format.channels).to_vec(), samples })
            }
            Kind::Bluray => bluray(packet),
        }
    }
}

fn values(data: &[u8], width: usize, big_endian: bool, float: bool) -> Vec<f64> {
    data.chunks_exact(width)
        .map(|bytes| {
            // All of them become a 64-bit number, most significant first.
            let mut full = [0u8; 8];
            for (n, &byte) in bytes.iter().enumerate() {
                full[if big_endian { n } else { width - 1 - n }] = byte;
            }
            match (float, width) {
                (true, 4) => f32::from_be_bytes([full[0], full[1], full[2], full[3]]).into(),
                (true, _) => f64::from_be_bytes(full),
                // Eight bits are unsigned, as in WAV.
                (false, 1) => (f64::from(full[0]) - 128.0) / 128.0,
                (false, _) => i64::from_be_bytes(full) as f64 / 9_223_372_036_854_775_808.0,
            }
        })
        .collect()
}

/// Size, channels, rate and bits, and then the samples, most significant first.
fn bluray(packet: &[u8]) -> Option<Pcm> {
    let (&[a, b, layout, bits], data) = packet.split_first_chunk::<4>()?;
    let speakers: &[Speaker] = match layout >> 4 {
        1 => &[FrontCenter],
        3 => &[FrontLeft, FrontRight],
        4 => &[FrontLeft, FrontRight, FrontCenter],
        5 => &[FrontLeft, FrontRight, BackCenter],
        6 => &[FrontLeft, FrontRight, FrontCenter, BackCenter],
        7 => &[FrontLeft, FrontRight, SideLeft, SideRight],
        8 => &[FrontLeft, FrontRight, FrontCenter, SideLeft, SideRight],
        9 => &[FrontLeft, FrontRight, FrontCenter, SideLeft, SideRight, Lfe],
        10 => &[FrontLeft, FrontRight, FrontCenter, SideLeft, BackLeft, BackRight, SideRight],
        11 => &[FrontLeft, FrontRight, FrontCenter, SideLeft, BackLeft, BackRight, SideRight, Lfe],
        _ => return None,
    };
    let rate = match layout & 15 {
        1 => 48_000,
        4 => 96_000,
        5 => 192_000,
        _ => return None,
    };
    // 20 bits sit at the top of 24.
    let width = match bits >> 6 {
        1 => 2,
        2 | 3 => 3,
        _ => return None,
    };
    // The number of channels is always even: an empty one follows an odd one.
    let stored = speakers.len().next_multiple_of(2);
    let data = &data[..data.len().min(usize::from(a) << 8 | usize::from(b))];
    let whole = data.len() / (stored * width) * stored * width;
    let mut samples = values(&data[..whole], width, true, false);
    let order = layout::order(speakers);
    samples = samples.chunks_exact(stored).flat_map(|frame| order.iter().map(|&n| frame[n])).collect();
    let format = Format { rate, channels: speakers.len() };
    (whole > 0).then(|| Pcm { format, speakers: order.iter().map(|&n| speakers[n]).collect(), samples })
}
