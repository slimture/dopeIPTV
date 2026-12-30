//! How the system's decoder wants the stream: the name of the format, what must be known before
//! the first sample (`csd-0` and on), and start codes instead of lengths in H.264 and HEVC.
//! After Android's description of MediaCodec, ISO/IEC 14496-15 and for Opus RFC 7845.
use crate::demux::{AudioInfo, Codec, VideoInfo};
use crate::video::{h264, hevc};
use std::ffi::CStr;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Form {
    pub mime: &'static CStr,
    pub numbers: Vec<(&'static CStr, i32)>,
    pub private: Vec<Vec<u8>>,
    /// Each length takes this many bytes. Zero when it is not NAL units.
    pub nal: usize,
    /// The visible picture, and the shape of the picture. Zero for sound.
    pub size: (usize, usize),
    pub aspect: (u32, u32),
}

const CODE: [u8; 4] = [0, 0, 0, 1];
/// Room for an encrypted sample is at least this large.
const LEAST: usize = 1 << 20;

/// Lists of NAL units where each has its length in two bytes.
fn sets(data: &mut &[u8], count: usize) -> Option<Vec<Vec<u8>>> {
    (0..count).map(|_| {
        let (size, rest) = data.split_first_chunk()?;
        let (nal, rest) = rest.split_at_checked(usize::from(u16::from_be_bytes(*size)))?;
        *data = rest;
        Some(nal.to_vec())
    }).collect()
}

fn coded(sets: &[Vec<u8>]) -> Vec<u8> {
    sets.iter().flat_map(|nal| CODE.iter().chain(nal)).copied().collect()
}

type Head = (usize, Vec<Vec<u8>>, Option<((u32, u32), (u16, u16))>);

fn avc(private: &[u8]) -> Option<Head> {
    let nal = usize::from(private.get(4)? & 3) + 1;
    let mut rest = private.get(6..)?;
    let sps = sets(&mut rest, usize::from(private[5] & 31))?;
    let (&count, mut rest) = rest.split_first()?;
    let pps = sets(&mut rest, usize::from(count))?;
    let seen = sps.first().and_then(|nal| h264::sps::Sps::parse(nal).ok());
    let seen = seen.map(|s| { let (_, _, w, h) = s.visible(); ((w, h), s.vui.map_or((0, 0), |v| v.sar)) });
    // Without parameters here (avc3) they are in the stream.
    let private = [&sps, &pps].into_iter().filter(|s| !s.is_empty()).map(|s| coded(s)).collect();
    Some((nal, private, seen))
}

fn hvc(private: &[u8]) -> Option<Head> {
    let nal = usize::from(private.get(21)? & 3) + 1;
    let mut rest = private.get(23..)?;
    let (mut all, mut seen) = (Vec::new(), None);
    for _ in 0..private[22] {
        let (&[kind, high, low], after) = rest.split_first_chunk()?;
        rest = after;
        let some = sets(&mut rest, usize::from(u16::from_be_bytes([high, low])))?;
        if kind & 63 == 33 {
            let sps = some.first().and_then(|nal| hevc::sps::Sps::parse(nal).ok());
            seen = sps.map(|s| { let (_, _, w, h) = s.visible(); ((w, h), s.vui.map_or((0, 0), |v| v.sar)) });
        }
        all.extend(some);
    }
    Some((nal, if all.is_empty() { Vec::new() } else { vec![coded(&all)] }, seen))
}

/// The picture, or why it does not work.
pub fn video(codec: Codec, private: &[u8], info: Option<VideoInfo>) -> Result<Form, String> {
    let broken = || "the description of the picture is broken".to_owned();
    let (mime, (nal, private, seen)) = match codec {
        Codec::H264 => (c"video/avc", avc(private).ok_or_else(broken)?),
        Codec::Hevc => (c"video/hevc", hvc(private).ok_or_else(broken)?),
        Codec::Av1 => (c"video/av01", (0, Some(private.to_vec()).filter(|p| !p.is_empty()).into_iter().collect(), None)),
        Codec::Vp9 => (c"video/x-vnd.on2.vp9", (0, Vec::new(), None)),
        _ => return Err(format!("locked picture in {codec:?} is not supported")),
    };
    let size = seen.map(|s| s.0).or(info.map(|i| (i.width, i.height))).filter(|&(w, h)| w > 0 && h > 0 && w <= 16384 && h <= 16384);
    let (width, height) = size.ok_or("the size of the picture is unknown")?;
    // The shape from the file goes before that of the stream, as in the rest of the player.
    let filed = info.filter(|i| i.width > 0 && i.height > 0 && i.display != (i.width, i.height));
    let aspect = match (filed, seen.map(|s| s.1).filter(|s| s.0 > 0 && s.1 > 0)) {
        (Some(info), _) => info.display,
        (None, Some((x, y))) => (width * u32::from(x), height * u32::from(y)),
        _ => (width, height),
    };
    let most = (width as usize * height as usize).max(LEAST) as i32;
    let numbers = vec![
        (c"width", width as i32),
        (c"height", height as i32),
        (c"max-input-size", most),
        // Real time, and we choose ourselves which pictures are skipped.
        (c"priority", 0),
        (c"allow-frame-drop", 0),
    ];
    Ok(Form { mime, numbers, private, nal, size: (width as usize, height as usize), aspect })
}

/// The sound, or why it does not work.
pub fn audio(codec: Codec, private: &[u8], info: Option<AudioInfo>) -> Result<Form, String> {
    let nanos = |n: u64| n.to_ne_bytes().to_vec();
    let (mime, private) = match codec {
        Codec::Aac if private.len() >= 2 => (c"audio/mp4a-latm", vec![private.to_vec()]),
        Codec::Ac3 => (c"audio/ac3", Vec::new()),
        Codec::Eac3 => (c"audio/eac3", Vec::new()),
        Codec::Opus if private.len() >= 19 => {
            let skip = u64::from(u16::from_le_bytes([private[10], private[11]])) * 1_000_000_000 / 48_000;
            (c"audio/opus", vec![private.to_vec(), nanos(skip), nanos(80_000_000)])
        }
        _ => return Err(format!("locked sound in {codec:?} is not supported")),
    };
    let info = info.filter(|i| i.rate > 0 && i.channels > 0).unwrap_or(AudioInfo { rate: 48_000, channels: 2, bits: 0 });
    let numbers = vec![(c"sample-rate", info.rate as i32), (c"channel-count", info.channels as i32), (c"max-input-size", 64 << 10)];
    Ok(Form { mime, numbers, private, nal: 0, size: (0, 0), aspect: (0, 0) })
}

/// The sample the way the decoder wants it, and what in it is clear and encrypted. `None` when it is
/// broken, or when a length lies in the encrypted part so that it cannot be read.
pub fn sample(mut data: Vec<u8>, parts: &[(u32, u32)], nal: usize) -> Option<(Vec<u8>, Vec<(usize, usize)>)> {
    let mut all: Vec<(usize, usize)> = Vec::with_capacity(parts.len());
    for &(open, locked) in parts {
        match all.last_mut() {
            Some(last) if last.1 == 0 => *last = (last.0 + open as usize, locked as usize),
            _ => all.push((open as usize, locked as usize)),
        }
    }
    if all.iter().map(|p| p.0 + p.1).sum::<usize>() != data.len() {
        return None;
    }
    if nal == 0 {
        return Some((data, all));
    }
    // Where the units start, and how far this part reaches.
    let (mut at, mut part, mut from) = (0, 0, 0);
    let mut starts = Vec::new();
    while at < data.len() {
        while from + all[part].0 + all[part].1 <= at {
            from += all[part].0 + all[part].1;
            part += 1;
        }
        if at + nal > from + all[part].0 {
            return None;
        }
        let size = data[at..at + nal].iter().fold(0usize, |n, &b| n << 8 | usize::from(b));
        starts.push((at, part));
        at = (at + nal).checked_add(size)?;
    }
    if at != data.len() {
        return None;
    }
    if nal == CODE.len() {
        starts.iter().for_each(|&(at, _)| data[at..at + nal].copy_from_slice(&CODE));
        return Some((data, all));
    }
    let mut out = Vec::with_capacity(data.len() + starts.len() * CODE.len());
    for (n, &(at, part)) in starts.iter().enumerate() {
        out.extend_from_slice(&CODE);
        out.extend_from_slice(&data[at + nal..starts.get(n + 1).map_or(data.len(), |s| s.0)]);
        all[part].0 += CODE.len() - nal;
    }
    Some((out, all))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn langder_blir_startkoder_och_delarna_foljer_med() {
        let data = [&[0, 0, 0, 5, 1, 2, 3, 4, 5][..], &[0, 0, 0, 3, 7, 8, 9]].concat();
        let (out, parts) = sample(data, &[(6, 3), (5, 2)], 4).unwrap();
        assert_eq!((out, parts), (vec![0, 0, 0, 1, 1, 2, 3, 4, 5, 0, 0, 0, 1, 7, 8, 9], vec![(6, 3), (5, 2)]));
        // Short lengths make the clear part longer.
        let data = vec![0, 5, 1, 2, 3, 4, 5, 0, 3, 7, 8, 9];
        let (out, parts) = sample(data, &[(3, 0), (0, 4), (3, 2)], 2).unwrap();
        assert_eq!((out, parts), (vec![0, 0, 0, 1, 1, 2, 3, 4, 5, 0, 0, 0, 1, 7, 8, 9], vec![(5, 4), (5, 2)]));
        // Two units in the same clear part.
        let (out, parts) = sample(vec![1, 9, 2, 8, 7], &[(4, 1)], 1).unwrap();
        assert_eq!((out, parts), (vec![0, 0, 0, 1, 9, 0, 0, 0, 1, 8, 7], vec![(10, 1)]));
        // The length is encrypted, the parts are not enough, and the unit is longer than the sample.
        assert_eq!(sample(vec![0, 0, 0, 1, 5], &[(0, 5)], 4), None);
        assert_eq!(sample(vec![0, 0, 0, 1, 5], &[(4, 0)], 4), None);
        assert_eq!(sample(vec![0, 0, 0, 9, 5], &[(5, 0)], 4), None);
        assert_eq!(sample(vec![0, 0], &[(2, 0)], 4), None);
        assert_eq!(sample(Vec::new(), &[], 4), Some((Vec::new(), Vec::new())));
        assert_eq!(sample(vec![1, 2, 3], &[(0, 3)], 0), Some((vec![1, 2, 3], vec![(0, 3)])));
    }

    #[test]
    fn trasiga_beskrivningar_nekas() {
        for codec in [Codec::H264, Codec::Hevc] {
            assert!(video(codec, &[], None).is_err() && video(codec, &[0xff; 30], None).is_err());
        }
        assert!(video(Codec::Vp8, &[], None).is_err() && video(Codec::Vp9, &[], None).is_err());
        assert!(audio(Codec::Aac, &[], None).is_err() && audio(Codec::Opus, &[0; 10], None).is_err() && audio(Codec::Dts, &[], None).is_err());
        let info = VideoInfo { width: 1440, height: 1080, display: (1920, 1080) };
        let form = video(Codec::Vp9, &[], Some(info)).unwrap();
        assert_eq!((form.size, form.aspect, form.nal, form.private.len()), ((1440, 1080), (1920, 1080), 0, 0));
        let head = [&b"OpusHead\x01\x02"[..], &312u16.to_le_bytes(), &[0; 7]].concat();
        let form = audio(Codec::Opus, &head, None).unwrap();
        assert_eq!((form.private.len(), &form.private[1]), (3, &6_500_000u64.to_ne_bytes().to_vec()));
    }
}
