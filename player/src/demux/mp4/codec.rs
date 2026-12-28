//! Vad ett spår innehåller: `stsd` med sina beskrivningar. Beskrivningen till
//! avkodaren görs om till samma form som den har i Matroska.
use super::boxes::{Boxes, Fields, Kind, find};
use super::crypt::Guard;
use crate::demux::keys::Keys;
use crate::demux::{AudioInfo, Codec, ColourInfo, Track, VideoInfo};

/// Det som bara läsaren behöver veta.
#[derive(Default)]
pub struct Notes {
    /// Låst utan att vi har nyckeln.
    pub encrypted: bool,
    pub guard: Option<Guard>,
    /// Bytes per prov, för ljud utan packning.
    pub raw: Option<u32>,
    /// Åtta bitar med tecken.
    pub signed: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Medium {
    Video,
    Audio,
    Text,
    Other,
}

/// Lådorna i en beskrivning. QuickTime lägger en del i `wave`.
struct Inside<'a>(&'a [u8]);

impl<'a> Inside<'a> {
    fn get(&self, kind: &Kind) -> Option<&'a [u8]> {
        find(self.0, kind).or_else(|| find(find(self.0, b"wave")?, kind))
    }
}

/// Så många beskrivningar finns det. Fler än så här många är en trasig fil.
pub fn count(stsd: &[u8]) -> usize {
    Fields::full(stsd).map_or(0, |(_, _, f)| Boxes(f.0.get(4..).unwrap_or(&[])).take(256).count())
}

/// Läser en av beskrivningarna.
pub fn describe(track: &mut Track, medium: Medium, (stsd, which): (&[u8], usize), timescale: u32, (keys, going): (&Keys, bool)) -> Option<Notes> {
    let (version, _, mut fields) = Fields::full(stsd)?;
    fields.u32()?;
    let (mut kind, entry) = Boxes(fields.0).nth(which)?;
    let body = entry.get(8..)?;
    let mut notes = Notes::default();
    let mut locked = None;
    let inside = match medium {
        Medium::Video => {
            let inside = Inside(body.get(70..).unwrap_or(&[]));
            track.video = video(body, &inside);
            track.colour = ColourInfo::from_mp4(|kind| inside.get(kind));
            inside
        }
        Medium::Audio => {
            let (info, length, bytes) = sound(body, version == 0, timescale)?;
            let inside = Inside(body.get(length..).unwrap_or(&[]));
            // Höga takter får inte plats i fältet, och står då i en egen låda.
            let exact = inside.get(b"srat").and_then(Fields::full).and_then(|(_, _, mut f)| f.u32()).filter(|&r| r > 0);
            track.audio = Some(AudioInfo { rate: exact.unwrap_or(info.rate), ..info });
            notes.raw = bytes;
            inside
        }
        _ => Inside(body),
    };
    if matches!(&kind, b"encv" | b"enca" | b"enct" | b"encs" | b"drmi" | b"drms") {
        let sinf = inside.get(b"sinf");
        let original = sinf.and_then(|s| find(s, b"frma")).and_then(|f| f.first_chunk());
        notes.guard = sinf.and_then(Guard::new).filter(|g| going || g.can_open(keys));
        // Ljud utan packning delas upp på ett annat sätt.
        notes.encrypted = notes.guard.is_none() || notes.raw.is_some();
        locked = notes.encrypted.then_some(kind);
        kind = original.copied().unwrap_or(kind);
    }
    // Till exempel "avc1". Tecken utanför ASCII finns bara i gamla QuickTime.
    let letters = |kind: [u8; 4]| kind.map(char::from).iter().collect::<String>();
    track.codec_id = locked.map_or(String::new(), |outer| letters(outer) + "/") + &letters(kind);
    if notes.encrypted {
        return Some(notes);
    }
    let copy = |kind| inside.get(kind).map(<[u8]>::to_vec).unwrap_or_default();
    match medium {
        Medium::Video => (track.codec, track.private) = match &kind {
            b"avc1" | b"avc2" | b"avc3" | b"avc4" | b"dva1" | b"dvav" => (Codec::H264, copy(b"avcC")),
            b"hvc1" | b"hev1" | b"hvc2" | b"hev2" | b"dvh1" | b"dvhe" => (Codec::Hevc, copy(b"hvcC")),
            b"av01" | b"dav1" => (Codec::Av1, copy(b"av1C")),
            // `vpcC` upprepar det som står i bilden, utom färgerna: se `Track::colour`.
            b"vp08" => (Codec::Vp8, Vec::new()),
            b"vp09" => (Codec::Vp9, Vec::new()),
            b"jpeg" | b"mjpa" | b"AVDJ" | b"dmb1" => (Codec::Mjpeg, Vec::new()),
            b"mp4v" => stream(inside.get(b"esds")).unwrap_or((Codec::Mpeg4, Vec::new())),
            b"m1v " | b"m1v1" | b"mpg1" | b"mp1v" | b"m2v1" | b"mpg2" | b"mp2v" | b"mpeg" | b"MPEG" => {
                (Codec::Mpeg2Video, Vec::new())
            }
            // Kameror med MPEG-2: HDV, XDCAM och IMX.
            [b'h', b'd', b'v', b'1'..=b'9' | b'a'..=b'c'] | [b'x', b'd', b'v' | b'5', _] | [b'm', b'x', b'3' | b'4' | b'5', b'n' | b'p'] => {
                (Codec::Mpeg2Video, Vec::new())
            }
            _ => (Codec::Unknown(0), Vec::new()),
        },
        Medium::Audio => audio(track, &kind, &inside, body, &mut notes),
        Medium::Text => (track.codec, track.private) = match &kind {
            b"tx3g" => {
                // Flaggan säger att alla rutor alltid ska synas.
                track.forced = body.first().is_some_and(|b| b & 0x80 != 0);
                (Codec::Tx3g, body.to_vec())
            }
            // QuickTimes egna texter börjar likadant, men beskrivs på ett annat sätt.
            b"text" => (Codec::Tx3g, Vec::new()),
            b"wvtt" => (Codec::WebVtt, copy(b"vttC")),
            b"stpp" => (Codec::Ttml, Vec::new()),
            _ => (Codec::Unknown(0), Vec::new()),
        },
        Medium::Other => {}
    }
    if medium == Medium::Video && [b"dvcC", b"dvvC"].into_iter().filter_map(|k| inside.get(k)).any(crate::demux::only_enhances) {
        track.enhance();
    }
    if &kind == b"mp4s"
        && let Some((Codec::VobSub, palette)) = stream(inside.get(b"esds"))
    {
        (track.codec, track.private) = (Codec::VobSub, vobsub(&palette));
    }
    Some(notes)
}

fn video(body: &[u8], inside: &Inside) -> Option<VideoInfo> {
    let mut fields = Fields(body.get(16..)?);
    let (width, height) = (u32::from(fields.u16()?), u32::from(fields.u16()?));
    let mut display = (width, height);
    let shape = inside.get(b"pasp").and_then(|p| {
        let mut p = Fields(p);
        Some((p.u32()?, p.u32()?))
    });
    if let Some((h, v)) = shape.filter(|&(h, v)| h > 0 && v > 0) {
        display = shorten(u64::from(width) * u64::from(h), u64::from(height) * u64::from(v))?;
    }
    (width > 0 && height > 0).then_some(VideoInfo { width, height, display })
}

/// Samma form med mindre tal, men inte mindre än bilden om det går.
pub fn shorten(width: u64, height: u64) -> Option<(u32, u32)> {
    let (mut a, mut b) = (width, height);
    while b > 0 {
        (a, b) = (b, a % b);
    }
    let a = a.max(1);
    Some((u32::try_from(width / a).ok()?, u32::try_from(height / a).ok()?))
}

/// Formatet, hur lång beskrivningen är före lådorna, och bytes per prov.
fn sound(body: &[u8], quicktime: bool, timescale: u32) -> Option<(AudioInfo, usize, Option<u32>)> {
    let mut fields = Fields(body);
    let version = fields.u16()?;
    fields.take(6)?;
    let (mut channels, mut bits) = (u32::from(fields.u16()?), u32::from(fields.u16()?));
    fields.take(4)?;
    let mut rate = fields.u32()? >> 16;
    let mut length = 20;
    let mut frame = None;
    if quicktime && version == 1 {
        fields.take(8)?;
        frame = Some(fields.u32()?);
        fields.take(4)?;
        length += 16;
    } else if quicktime && version == 2 {
        fields.take(4)?;
        let exact = f64::from_bits(fields.u64()?);
        rate = if exact.is_finite() && (1.0..1e7).contains(&exact) { exact.round() as u32 } else { rate };
        channels = fields.u32()?;
        fields.take(4)?;
        bits = fields.u32()?;
        fields.take(4)?;
        frame = Some(fields.u32()?);
        length += 36;
    }
    if rate == 0 {
        // Takter över 65535 får inte plats, men spårets klocka är densamma.
        rate = timescale;
    }
    let frame = frame.filter(|&f| (1..=1 << 12).contains(&f));
    Some((AudioInfo { rate, channels, bits }, length, frame))
}

fn audio(track: &mut Track, kind: &Kind, inside: &Inside, body: &[u8], notes: &mut Notes) {
    let copy = |kind| inside.get(kind).map(<[u8]>::to_vec).unwrap_or_default();
    let info = track.audio.get_or_insert(AudioInfo { rate: 0, channels: 0, bits: 0 });
    let frame = notes.raw.take();
    let said = info.bits;
    // Fältet i `lpcm` säger det själv, och `raw ` är alltid utan.
    let signed = match kind {
        b"raw " | b"NONE" => false,
        b"lpcm" => Fields(body.get(44..).unwrap_or(&[])).u32().unwrap_or(0) & 4 != 0,
        _ => true,
    };
    let mut pcm = |bits: u32, big_endian: bool, float: bool| {
        info.bits = bits;
        notes.signed = bits == 8 && signed;
        // En del gamla filer säger en byte per prov i `stsz`, vad det än är.
        notes.raw = Some(frame.unwrap_or(info.channels * bits.div_ceil(8))).filter(|&b| (1..=1 << 12).contains(&b));
        (Codec::Pcm { big_endian, float }, info.to_bytes())
    };
    // `enda` säger att bytes ligger i omvänd ordning.
    let little = inside.get(b"enda").and_then(|e| e.get(1)) == Some(&1);
    let (codec, private) = match kind {
        b"mp4a" => stream(inside.get(b"esds")).unwrap_or((Codec::Aac, Vec::new())),
        b".mp3" | b"mp3 " | b".mp2" | b".mp1" => (Codec::MpegAudio, Vec::new()),
        [b'm', b's', 0, 0x50 | 0x55] => (Codec::MpegAudio, Vec::new()),
        b"ac-3" | b"sac3" => (Codec::Ac3, copy(b"dac3")),
        b"ec-3" => {
            track.atmos = inside.get(b"dec3").is_some_and(crate::audio::atmos::told);
            (Codec::Eac3, copy(b"dec3"))
        }
        b"dtsc" | b"dtse" | b"dtsh" | b"dtsl" | b"dtsx" => (Codec::Dts, copy(b"ddts")),
        b"mlpa" => (Codec::TrueHd, copy(b"dmlp")),
        b"Opus" => {
            track.seek_pre_roll = 80_000_000;
            (Codec::Opus, inside.get(b"dOps").and_then(opus).unwrap_or_default())
        }
        b"fLaC" => {
            let blocks = inside.get(b"dfLa").and_then(|d| d.get(4..)).unwrap_or(&[]);
            (Codec::Flac, [b"fLaC", blocks].concat())
        }
        // Fyra byte version, och sedan samma som i Matroska.
        b"alac" => (Codec::Alac, inside.get(b"alac").and_then(|a| a.get(4..)).unwrap_or(&[]).to_vec()),
        // Åtta bitar är med tecken här, och utan i `raw `.
        b"twos" => pcm(said.max(8), true, false),
        b"sowt" => pcm(said.max(8), false, false),
        b"raw " | b"NONE" => pcm(said.max(8), said > 8, false),
        b"in24" => pcm(24, !little, false),
        b"in32" => pcm(32, !little, false),
        b"fl32" => pcm(32, !little, true),
        b"fl64" => pcm(64, !little, true),
        b"lpcm" => {
            let flags = Fields(body.get(44..).unwrap_or(&[])).u32().unwrap_or(0);
            pcm(said, flags & 2 != 0, flags & 1 != 0)
        }
        b"ipcm" | b"fpcm" => {
            let (little, bits) = match inside.get(b"pcmC") {
                Some([_, _, _, _, flags, bits, ..]) => (flags & 1 != 0, u32::from(*bits)),
                _ => (false, said),
            };
            pcm(bits, !little, kind == b"fpcm")
        }
        _ => (Codec::Unknown(0), Vec::new()),
    };
    (track.codec, track.private) = (codec, private);
    if codec == Codec::Aac && let Some((rate, channels)) = aac(&track.private) {
        // Takten kan stå dubblad för HE-AAC. Annars gäller avkodarens uppgift,
        // för filens får inte alltid plats, och kanalerna står ofta som två.
        if info.rate != rate && Some(info.rate) != rate.checked_mul(2) {
            info.rate = rate;
        }
        info.channels = channels.filter(|&c| c > 2).unwrap_or(info.channels);
    }
}

/// Takt och kanaler i AudioSpecificConfig (ISO 14496-3, 1.6.2.1).
fn aac(private: &[u8]) -> Option<(u32, Option<u32>)> {
    if private.len() < 2 {
        return None;
    }
    let word = private.iter().chain(&[0; 16]).take(16).fold(0u128, |v, &b| v << 8 | u128::from(b));
    let mut at = 0;
    let mut bits = |count: u32| {
        at += count;
        (word >> (128 - at)) as u32 & ((1 << count) - 1)
    };
    let mut kind = bits(5);
    if kind == 31 {
        kind = 32 + bits(6);
    }
    let mut rate = rate(&mut bits)?;
    let channels = match bits(4) {
        config @ 1..=6 => Some(config),
        7 | 12 | 14 => Some(8),
        11 => Some(7),
        _ => None,
    };
    if matches!(kind, 5 | 29) {
        rate = self::rate(&mut bits)?;
    }
    Some((rate, channels))
}

fn rate(bits: &mut impl FnMut(u32) -> u32) -> Option<u32> {
    const RATES: [u32; 13] =
        [96_000, 88_200, 64_000, 48_000, 44_100, 32_000, 24_000, 22_050, 16_000, 12_000, 11_025, 8000, 7350];
    match bits(4) {
        15 => Some(bits(24)).filter(|&r| r > 0),
        index => RATES.get(index as usize).copied(),
    }
}

/// `esds` (ISO 14496-1 och 14496-14): vad `mp4a`, `mp4v` och `mp4s` egentligen är.
fn stream(esds: Option<&[u8]>) -> Option<(Codec, Vec<u8>)> {
    let (_, _, mut fields) = Fields::full(esds?)?;
    let (mut tag, mut data) = descriptor(&mut fields)?;
    if tag == 3 {
        data.take(2)?;
        let flags = data.u8()?;
        if flags & 0x80 != 0 {
            data.take(2)?;
        }
        if flags & 0x40 != 0 {
            let length = data.u8()?;
            data.take(length.into())?;
        }
        if flags & 0x20 != 0 {
            data.take(2)?;
        }
        (tag, data) = descriptor(&mut data)?;
    }
    if tag != 4 {
        return None;
    }
    let kind = data.u8()?;
    data.take(12)?;
    let private = descriptor(&mut data).filter(|d| d.0 == 5).map_or(Vec::new(), |d| d.1.0.to_vec());
    let codec = match kind {
        0x20 => Codec::Mpeg4,
        0x60..=0x65 | 0x6a => Codec::Mpeg2Video,
        // Lager 1 till 3 kan också beskrivas som en sorts AAC.
        0x40 if mpeg_layers(&private) => Codec::MpegAudio,
        0x40 | 0x66..=0x68 => Codec::Aac,
        0x6c => Codec::Mjpeg,
        0x69 | 0x6b => Codec::MpegAudio,
        0xa5 => Codec::Ac3,
        0xa6 => Codec::Eac3,
        0xa9..=0xac => Codec::Dts,
        0xad => Codec::Opus,
        0xdd => Codec::Vorbis,
        0xe0 => Codec::VobSub,
        _ => Codec::Unknown(kind),
    };
    Some((codec, private))
}

fn mpeg_layers(private: &[u8]) -> bool {
    matches!(private, [a, b, ..] if a >> 3 == 31 && matches!((a & 7) << 3 | b >> 5, 0..=2))
}

/// Längden ligger i sju bitar i taget. Räcker den för långt gäller det som finns.
fn descriptor<'a>(fields: &mut Fields<'a>) -> Option<(u8, Fields<'a>)> {
    let tag = fields.u8()?;
    let mut length = 0;
    for _ in 0..4 {
        let byte = fields.u8()?;
        length = length << 7 | usize::from(byte & 0x7f);
        if byte & 0x80 == 0 {
            break;
        }
    }
    let data = fields.take(length.min(fields.0.len()))?;
    Some((tag, Fields(data)))
}

/// Samma uppgifter som i Matroska, men där ligger de som i Ogg: med ett namn
/// först och minsta byten först (RFC 7845, 5.1).
fn opus(data: &[u8]) -> Option<Vec<u8>> {
    let mut f = Fields(data);
    f.u8()?;
    let (channels, skip, rate, gain, family) = (f.u8()?, f.u16()?, f.u32()?, f.u16()?, f.u8()?);
    let mut out = b"OpusHead\x01".to_vec();
    out.push(channels);
    out.extend(skip.to_le_bytes());
    out.extend(rate.to_le_bytes());
    out.extend(gain.to_le_bytes());
    out.push(family);
    if family > 0 {
        out.extend(f.take(2 + usize::from(channels))?);
    }
    Some(out)
}

/// Sexton färger i YCrCb blir samma text som i en `.idx`-fil.
fn vobsub(palette: &[u8]) -> Vec<u8> {
    let colors: Vec<String> = palette
        .chunks_exact(4)
        .take(16)
        .map(|c| {
            let (y, cr, cb) = (f64::from(c[1]) - 16.0, f64::from(c[2]) - 128.0, f64::from(c[3]) - 128.0);
            let y = y * 255.0 / 219.0;
            let rgb = [y + 1.596 * cr, y - 0.813 * cr - 0.392 * cb, y + 2.017 * cb];
            rgb.iter().map(|v| format!("{:02x}", v.round().clamp(0.0, 255.0) as u8)).collect()
        })
        .collect();
    format!("palette: {}\n", colors.join(", ")).into_bytes()
}
