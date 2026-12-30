//! What describes the file: tracks, chapters and index (RFC 9559, section 5).
use super::block::Encoding;
use super::ebml::{Elements, float, text, uint};
use super::{Stream, to_ticks};
use crate::demux::order::Order;
use crate::demux::windows::{Bitmap, Wave};
use crate::demux::{AudioInfo, Chapter, Codec, ColourInfo, Track, VideoInfo};

/// A broken file must not make up any number of tracks.
const MAX_TRACKS: usize = 512;

/// WebM had its own way before Matroska: name and positioning on two lines first.
const WEBM_TEXT: &str = "D_WEBVTT/";

pub struct Info {
    /// Nanoseconds per step in the clock of the file.
    pub scale: u64,
    pub duration: Option<u64>,
    pub title: Option<String>,
}

pub fn info(data: &[u8]) -> Info {
    let (mut scale, mut duration, mut title) = (1_000_000, None, None);
    for (id, d) in Elements(data) {
        match id {
            0x2ad7b1 => scale = uint(d).filter(|&s| s > 0).unwrap_or(scale),
            0x4489 => duration = float(d),
            0x7ba9 => title = text(d),
            _ => {}
        }
    }
    let duration = duration.map(|d| d * scale as f64).filter(|d| *d > 0.0 && *d < 1e18);
    Info { scale, duration: duration.map(|d| to_ticks(d as i64) as u64), title }
}

/// A track where the file is so damaged that neither the kind nor the format is left.
pub const NAMELESS: &str = "UNKNOWN";

pub fn tracks(data: &[u8]) -> (Vec<Track>, Vec<Stream>) {
    let (mut tracks, mut streams) = (Vec::<Track>::new(), Vec::new());
    for (id, d) in Elements(data) {
        if id == 0xae
            && tracks.len() < MAX_TRACKS
            && let Some((track, stream)) = track(d)
            && tracks.iter().all(|t| t.id != track.id)
        {
            tracks.push(track);
            streams.push(stream);
        }
    }
    (tracks, streams)
}

fn track(data: &[u8]) -> Option<(Track, Stream)> {
    let mut track = Track::new(0, Codec::Unknown(0));
    // RFC 9559 says this is how it is when the file says nothing.
    track.default = true;
    let mut language = Some("eng".to_string());
    let mut bcp47 = None;
    let (mut kind, mut enabled, mut delay, mut scale) = (0, true, 0, 1.0);
    let mut encodings = Vec::new();
    let (mut readable, mut enhances) = (true, false);
    for (id, d) in Elements(data) {
        match id {
            0xd7 => track.id = uint(d)?.try_into().ok()?,
            0x83 => kind = uint(d).unwrap_or(0),
            0xb9 => enabled = uint(d) != Some(0),
            0x88 => track.default = uint(d) != Some(0),
            // BlockAdditionMapping, where Dolby Vision's description is.
            0x41e4 => enhances |= enhancement(d),
            0x55aa => track.forced = uint(d) == Some(1),
            0x23e383 => track.frame_duration = uint(d).filter(|&n| n > 0),
            0x23314f => scale = float(d).filter(|&s| s > 0.0).unwrap_or(1.0),
            0x536e => track.name = text(d),
            0x22b59c => language = text(d).or(language),
            0x22b59d => bcp47 = text(d),
            0x86 => track.codec_id = text(d).unwrap_or_default(),
            0x63a2 => track.private = d.to_vec(),
            0x56aa => delay = uint(d).unwrap_or(0),
            0x56bb => track.seek_pre_roll = uint(d).unwrap_or(0),
            0xe0 => {
                track.video = video(d);
                track.turn = turn(d);
                track.colour = Elements(d).find(|e| e.0 == 0x55b0).and_then(|e| ColourInfo::from_mkv(e.1));
            }
            0xe1 => track.audio = Some(audio(d)),
            0x6d80 => match Encoding::list(d) {
                Some(list) => encodings = list,
                None => readable = false,
            },
            _ => {}
        }
    }
    if track.id == 0 || !enabled {
        return None;
    }
    track.language = bcp47.or(language).filter(|l| l != "und");
    let (private, encodings): (Vec<_>, Vec<_>) =
        (encodings.iter().filter(|e| e.private).cloned().collect(), encodings.into_iter().filter(|e| e.frames).collect());
    if !private.is_empty() {
        match Encoding::undo(&private, &track.private, super::MAX_HEADER) {
            Some(data) => track.private = data,
            None => readable = false,
        }
    }
    // Encrypted or packed in a way we do not support: nobody should select the track.
    if readable {
        track.codec = codec(&track.codec_id);
        if let (Codec::Pcm { .. }, Some(audio), true) = (track.codec, track.audio, track.private.is_empty()) {
            track.private = audio.to_bytes();
        }
    }
    if enhances && track.codec == Codec::Hevc {
        track.enhance();
    }
    // If the name of the format is gone or damaged it should still show that it was a picture.
    if matches!(track.codec, Codec::Unknown(_)) && kind == 1 && !enhances && !track.codec_id.starts_with("V_") {
        track.codec_id = if track.codec_id.is_empty() { "V_UNKNOWN".into() } else { format!("V_ {}", track.codec_id) };
    }
    if kind == 0 && track.codec_id.is_empty() {
        track.codec_id = NAMELESS.into(); // The kind is gone too.
    }
    // Formats from Windows have their own descriptions. The picture there has the time it is to be
    // decoded, not when it is to be shown.
    let mut order = None;
    match &track.codec_id[..] {
        "V_MS/VFW/FOURCC" if let Some(b) = Bitmap::parse(&track.private) => {
            track.codec_id += &format!(" {}", b.name.escape_ascii());
            if readable {
                (track.codec, track.private) = (b.codec, b.private);
                order = Some(Order::new(track.codec, &track.private));
            }
        }
        "A_MS/ACM" if let Some(w) = Wave::parse(&track.private) => {
            track.codec_id += &format!(" 0x{:04x}", w.tag);
            if readable {
                (track.codec, track.private, track.audio) = (w.codec, w.private, Some(w.info));
            }
        }
        _ => {}
    }
    let stream = Stream {
        id: track.id,
        order,
        kind,
        default: track.default,
        readable,
        encodings,
        extra_lines: if track.codec_id.starts_with(WEBM_TEXT) { 2 } else { 0 },
        webvtt: track.codec == Codec::WebVtt,
        frame_duration: track.frame_duration,
        delay: delay.min(i64::MAX as u64) as i64,
        scale,
        lost: false,
        started: false,
        gate: None,
    };
    if !readable {
        track.codec_id += " (encrypted or packed)";
    }
    Some((track, stream))
}

/// Does the track belong on top of another one? BlockAddIDType is then "dvcC" or "dvvC".
fn enhancement(data: &[u8]) -> bool {
    let find = |id| Elements(data).find(|e| e.0 == id).map(|e| e.1);
    let kind = find(0x41e7).and_then(uint).and_then(|k| u32::try_from(k).ok()).map(u32::to_be_bytes);
    kind.is_some_and(|k| matches!(&k, b"dvcC" | b"dvvC")) && find(0x41ed).is_some_and(crate::demux::only_enhances)
}

fn video(data: &[u8]) -> Option<VideoInfo> {
    let (mut width, mut height, mut display) = (0, 0, (0, 0));
    for (id, d) in Elements(data) {
        let value = uint(d).and_then(|v| u32::try_from(v).ok()).unwrap_or(0);
        match id {
            0xb0 => width = value,
            0xba => height = value,
            0x54b0 => display.0 = value,
            0x54ba => display.1 = value,
            _ => {}
        }
    }
    if display.0 == 0 || display.1 == 0 {
        display = (width, height);
    }
    (width > 0 && height > 0).then_some(VideoInfo { width, height, display })
}

/// The rotation counterclockwise in degrees, among what otherwise describes 360-degree pictures.
fn turn(data: &[u8]) -> u8 {
    let projection = Elements(data).find(|e| e.0 == 0x7670).map_or(&[][..], |e| e.1);
    let roll = Elements(projection).find(|e| e.0 == 0x7675).and_then(|e| float(e.1)).filter(|r| r.is_finite());
    roll.map_or(0, |roll| (-roll / 90.0).round().rem_euclid(4.0) as u8)
}

fn audio(data: &[u8]) -> AudioInfo {
    let mut info = AudioInfo { rate: 8000, channels: 1, bits: 0 };
    let mut played = None;
    for (id, d) in Elements(data) {
        let value = uint(d).and_then(|v| u32::try_from(v).ok());
        match id {
            0xb5 => info.rate = float(d).map_or(info.rate, |r| r.round() as u32),
            // AAC with SBR is played at double the rate that the base says.
            0x78b5 => played = float(d).map(|r| r.round() as u32),
            0x9f => info.channels = value.unwrap_or(info.channels),
            0x6264 => info.bits = value.unwrap_or(0),
            _ => {}
        }
    }
    info.rate = played.filter(|&r| r > 0).unwrap_or(info.rate);
    info
}

fn codec(id: &str) -> Codec {
    let starts = |prefix: &str| id.starts_with(prefix);
    match id {
        "V_MPEG1" | "V_MPEG2" => Codec::Mpeg2Video,
        "V_MPEG4/ISO/AVC" => Codec::H264,
        "V_MPEGH/ISO/HEVC" => Codec::Hevc,
        "V_MJPEG" => Codec::Mjpeg,
        "V_VP8" => Codec::Vp8,
        "V_VP9" => Codec::Vp9,
        "V_AV1" => Codec::Av1,
        "A_EAC3" => Codec::Eac3,
        "A_TRUEHD" => Codec::TrueHd,
        "A_VORBIS" => Codec::Vorbis,
        "A_FLAC" => Codec::Flac,
        "A_ALAC" => Codec::Alac,
        "A_PCM/INT/LIT" => Codec::Pcm { big_endian: false, float: false },
        "A_PCM/INT/BIG" => Codec::Pcm { big_endian: true, float: false },
        "A_PCM/FLOAT/IEEE" => Codec::Pcm { big_endian: false, float: true },
        "S_TEXT/UTF8" | "S_TEXT/ASCII" => Codec::Text,
        "S_TEXT/ASS" | "S_TEXT/SSA" | "S_ASS" | "S_SSA" => Codec::Ass,
        "S_TEXT/WEBVTT" => Codec::WebVtt,
        _ if starts(WEBM_TEXT) => Codec::WebVtt,
        "S_HDMV/PGS" => Codec::Pgs,
        "S_VOBSUB" => Codec::VobSub,
        "S_DVBSUB" => Codec::DvbSubtitle,
        _ if starts("V_MPEG4/ISO/") => Codec::Mpeg4,
        _ if starts("A_MPEG/L") => Codec::MpegAudio,
        _ if starts("A_AAC") => Codec::Aac,
        _ if starts("A_AC3") => Codec::Ac3,
        _ if starts("A_DTS") => Codec::Dts,
        _ if starts("A_OPUS") => Codec::Opus,
        _ => Codec::Unknown(0),
    }
}

/// Where the indexes point, counted from the start of the segment.
pub fn seek_head(data: &[u8]) -> Vec<(u32, u64)> {
    let mut entries = Vec::new();
    for (_, seek) in Elements(data).filter(|e| e.0 == 0x4dbb) {
        let (mut target, mut position) = (0, None);
        for (id, d) in Elements(seek) {
            match id {
                0x53ab => target = uint(d).unwrap_or(0),
                0x53ac => position = Some(uint(d).unwrap_or(0)),
                _ => {}
            }
        }
        if let (Ok(target), Some(position)) = (target.try_into(), position) {
            entries.push((target, position));
        }
    }
    entries
}

/// Time in the steps of the file and the position of the cluster, for one track.
pub fn cues(data: &[u8], track: u32) -> Vec<(u64, u64)> {
    let mut points = Vec::new();
    for (_, point) in Elements(data).filter(|e| e.0 == 0xbb) {
        let time = Elements(point).find(|e| e.0 == 0xb3).map_or(0, |e| uint(e.1).unwrap_or(0));
        for (_, place) in Elements(point).filter(|e| e.0 == 0xb7) {
            let get = |wanted| Elements(place).find(|e| e.0 == wanted).and_then(|e| uint(e.1));
            if get(0xf7) == Some(track.into())
                && let Some(position) = get(0xf1)
            {
                points.push((time, position));
            }
        }
    }
    points
}

/// When the texts start, how long they show and the position of the cluster, for the tracks in
/// `tracks`. Only those that say how long.
pub fn texts(data: &[u8], tracks: &[u32]) -> Vec<(u64, u64, u64)> {
    let mut texts = Vec::new();
    for (_, point) in Elements(data).filter(|e| e.0 == 0xbb) {
        let time = Elements(point).find(|e| e.0 == 0xb3).map_or(0, |e| uint(e.1).unwrap_or(0));
        for (_, place) in Elements(point).filter(|e| e.0 == 0xb7) {
            let get = |wanted| Elements(place).find(|e| e.0 == wanted).and_then(|e| uint(e.1));
            if get(0xf7).is_some_and(|n| tracks.iter().any(|&t| u64::from(t) == n))
                && let (Some(position), Some(long)) = (get(0xf1), get(0xb2))
            {
                texts.push((time, long, position));
            }
        }
    }
    texts
}

/// Only the top level, in the first edition.
pub fn chapters(data: &[u8]) -> Vec<Chapter> {
    let Some((_, edition)) = Elements(data).find(|e| e.0 == 0x45b9) else { return Vec::new() };
    let mut chapters = Vec::new();
    for (_, atom) in Elements(edition).filter(|e| e.0 == 0xb6).take(crate::demux::chapters::MOST) {
        let mut chapter = Chapter { start: 0, end: None, title: None };
        let mut hidden = false;
        let ticks = |d| uint(d).map(|ns| to_ticks(ns.min(i64::MAX as u64) as i64) as u64);
        for (id, d) in Elements(atom) {
            match id {
                0x91 => chapter.start = ticks(d).unwrap_or(0),
                0x92 => chapter.end = ticks(d),
                0x98 => hidden = uint(d) == Some(1),
                0x80 if chapter.title.is_none() => {
                    chapter.title = Elements(d).find(|e| e.0 == 0x85).and_then(|e| text(e.1));
                }
                _ => {}
            }
        }
        if !hidden {
            chapters.push(chapter);
        }
    }
    chapters
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lagret_ovanpa_i_ett_eget_spar() {
        let about = |name: &[u8; 4], flags: u8| {
            let inside = [&[0x41, 0xe7, 0x84][..], name, &[0x41, 0xed, 0x85, 1, 0, 14, 6 << 3 | flags, 0x60]].concat();
            [&[0x41, 0xe4, 0x80 | inside.len() as u8][..], &inside].concat()
        };
        let get = |more: &[u8]| {
            let entry = [&[0xd7, 0x81, 1, 0x83, 0x81, 1, 0x86, 0x90][..], b"V_MPEGH/ISO/HEVC", more].concat();
            let (track, _) = super::track(&entry).unwrap();
            (track.codec, track.codec_id == crate::demux::ENHANCEMENT)
        };
        assert_eq!(get(&[]), (Codec::Hevc, false));
        assert_eq!(get(&about(b"dvcC", 7)), (Codec::Hevc, false));
        assert_eq!(get(&about(b"dvcC", 6)), (Codec::Unknown(0), true));
        assert_eq!(get(&about(b"hvcE", 6)), (Codec::Hevc, false));
    }
}
