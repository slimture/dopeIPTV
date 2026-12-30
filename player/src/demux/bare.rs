//! Audio without a container: frames of AAC (ADTS), MPEG audio or Dolby one after another, as in web
//! radio and in audio-only HLS. There an ID3 tag at the start of each segment says when it is to be
//! played (RFC 8216, 3.4).
use super::keys::{Keys, Secret};
use super::music::{Reel, guide::Guide, samples, ticks};
use super::{sample_aes, AudioInfo, Codec, Demuxer, Packet, Tags, Track};
use crate::audio::ac3::header::Header as Dolby;
use std::collections::VecDeque;
use std::sync::Arc;

/// Larger than this is not a tag. Cover art can be large.
pub(crate) const MOST_TAG: usize = 32 << 20;
const OWNER: &[u8] = b"com.apple.streaming.transportStreamTimestamp\0";
const RATES: [u32; 13] = [96_000, 88_200, 64_000, 48_000, 44_100, 32_000, 24_000, 22_050, 16_000, 12_000, 11_025, 8000, 7350];

pub(crate) struct Frame {
    pub codec: Codec,
    pub size: usize,
    pub samples: u32,
    pub rate: u32,
    channels: u32,
    /// Bytes per frame on average, when the header states it exactly.
    pace: f64,
}

/// The layer in MPEG audio, 1 to 3, from the frame's own header. If the packet does not start with a
/// frame the next frame must also match, because otherwise it can be the content of the audio that
/// resembles one.
pub(crate) fn layer(data: &[u8]) -> Option<u8> {
    let size = |at: usize| frame(data.get(at..)?).filter(|f| f.codec == Codec::MpegAudio).map(|f| f.size);
    let found = |at: &usize| size(*at).is_some_and(|size_here| *at == 0 || size(at + size_here).is_some());
    let at = (0..data.len().saturating_sub(7)).find(found)?;
    Some(4 - (data[at + 1] >> 1 & 3))
}

/// The header of the frame. Eight bytes are enough.
pub(crate) fn frame(d: &[u8]) -> Option<Frame> {
    if let Some(h) = Dolby::parse(d) {
        let codec = if h.version > 10 { Codec::Eac3 } else { Codec::Ac3 };
        // A substream with more channels belongs to the previous one.
        let samples = if h.kind == crate::audio::ac3::header::Kind::Dependent { 0 } else { h.blocks as u32 * 256 };
        return (h.rate > 0).then_some(Frame { codec, size: h.size, samples, rate: h.rate, channels: 0, pace: 0.0 });
    }
    let &[0xff, b, c, d, e, f, g, ..] = d else { return None };
    if b & 0xf6 == 0xf0 {
        let size = usize::from(d & 3) << 11 | usize::from(e) << 3 | usize::from(f >> 5);
        let rate = *RATES.get(usize::from(c >> 2 & 15))?;
        let samples = 1024 * (u32::from(g & 3) + 1);
        let channels = u32::from(c & 1) << 2 | u32::from(d >> 6);
        return (size > 7).then_some(Frame { codec: Codec::Aac, size, samples, rate, channels, pace: 0.0 });
    }
    if b & 0xe0 != 0xe0 {
        return None;
    }
    // ISO 11172-3, 2.4.2.3 and 13818-3: version, layer, bit rate and sample rate.
    const KBPS: [[u32; 14]; 5] = [
        [32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448],
        [32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384],
        [32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
        [32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
        [8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
    ];
    let (version, layer) = (b >> 3 & 3, 4 - usize::from(b >> 1 & 3));
    if version == 1 || layer == 4 {
        return None;
    }
    let first = version == 3;
    let row = match (first, layer) {
        (true, n) => n - 1,
        (false, 1) => 3,
        _ => 4,
    };
    let kbps = *KBPS[row].get(usize::from(c >> 4).checked_sub(1)?)?;
    let rate = *[44_100, 48_000, 32_000].get(usize::from(c >> 2 & 3))? >> [2, 0, 1, 0][usize::from(version)];
    let samples = match (layer, first) {
        (1, _) => 384,
        (3, false) => 576,
        _ => 1152,
    };
    let slot = if layer == 1 { 4 } else { 1 };
    let size = (samples / 8 / slot * kbps * 1000 / rate + u32::from(c >> 1 & 1)) * slot;
    let pace = f64::from(samples / 8 * kbps * 1000) / f64::from(rate);
    Some(Frame { codec: Codec::MpegAudio, size: size as usize, samples, rate, channels: if d >> 6 == 3 { 1 } else { 2 }, pace })
}

/// The length of the whole tag, if one starts here.
pub(crate) fn tag(d: &[u8]) -> Option<usize> {
    let &[b'I', b'D', b'3', _, _, flags, a, b, c, d, ..] = d else { return None };
    let size = [a, b, c, d].iter().try_fold(0usize, |v, &b| (b < 128).then_some(v << 7 | usize::from(b)))?;
    Some(10 + size + if flags & 0x10 != 0 { 10 } else { 0 })
}

/// The time that Apple puts in the tag, in 90 kHz.
fn time(tag: &[u8]) -> Option<u64> {
    let at = tag.windows(OWNER.len()).position(|w| w == OWNER)? + OWNER.len();
    let bytes = tag.get(at..at + 8)?;
    Some(u64::from_be_bytes(bytes.try_into().ok()?) & ((1 << 33) - 1))
}

/// Can this be the start of audio? Eight bytes are enough.
pub fn looks_like(data: &[u8]) -> bool {
    data.starts_with(b"ID3") || frame(data).is_some()
}

/// Is the frame followed by another, somewhere near the beginning?
pub fn is_sure(data: &[u8]) -> bool {
    let data = &data[tag(data).unwrap_or(0).min(data.len())..];
    data.is_empty() || (0..data.len().min(4096)).any(|at| {
        let next = |at: usize| data.get(at..).and_then(frame).map(|f| (f.codec, at + f.size));
        next(at).is_some_and(|(codec, after)| next(after).is_some_and(|n| n.0 == codec))
    })
}

/// This much of the end can be information about the song.
const TAIL: u64 = 64 << 10;

#[derive(Default)]
pub struct BareDemuxer {
    reel: Reel,
    tracks: Vec<Track>,
    out: VecDeque<Packet>,
    /// The time of the next frame, and what was left over in the rounding.
    pts: u64,
    rest: u64,
    lost: bool,
    secret: Option<Secret>,
    /// In a file: where the times are, and the number of the next frame.
    guide: Option<Guide>,
    number: u64,
    /// We jumped to a position where only the position says which frame it is, and nobody has counted
    /// them up to there.
    guess: bool,
    astray: bool,
    /// The silence at the start has been stated.
    begun: bool,
    /// The end is being read, and then it continues from here.
    tail: Option<u64>,
    tags: Option<Arc<Tags>>,
}

impl BareDemuxer {
    /// `length` is the length of the file in bytes, when it can be read anywhere.
    pub fn new(length: Option<u64>) -> Self {
        Self { reel: Reel::new(length), ..Self::default() }
    }

    fn process(&mut self, end: bool) {
        let mut at = 0;
        while self.tail.is_none() {
            let data = &self.reel.data()[at..];
            // At the end there is no next frame to compare with.
            if data.len() < 10 && !(end && data.len() >= 7) {
                break;
            }
            if let Some(size) = tag(data).filter(|&s| s <= MOST_TAG) {
                if data.len() < size {
                    break;
                }
                if let Some(time) = time(&data[..size]) {
                    (self.pts, self.rest) = (time, 0);
                }
                let mut tags = Tags::default();
                tags.id3(&data[..size]);
                if !tags.is_empty() {
                    self.tags = Some(Arc::new(tags));
                }
                at += size;
                continue;
            }
            let Some(f) = frame(data) else {
                (at, self.lost) = (at + 1, true);
                continue;
            };
            if data.len() < f.size + if end { 0 } else { 3 } {
                break;
            }
            // A sync word can occur inside the data: the next frame must also match.
            let after = &data[f.size..];
            let follows = after.len() < 3 || after.starts_with(b"ID3") || after[..2] == data[..2] || after[0] == 0xff && data[0] == 0xff && after[1] & 0xf6 == data[1] & 0xf6;
            if !follows && self.lost {
                at += 1;
                continue;
            }
            if let (None, Some(length)) = (&self.guide, self.reel.length)
                && !matches!(f.codec, Codec::Eac3)
                && self.tracks.is_empty()
            {
                let first = self.reel.at + at as u64;
                self.guide = Some(Guide::new(f.samples, f.pace, first, length));
                if self.tags.is_none() && length > first + 128 {
                    self.tail = Some(first);
                    return self.reel.go(length.saturating_sub(TAIL).max(first));
                }
            }
            self.emit(&f, at);
            at += f.size;
        }
        if self.tail.is_some() {
            return;
        }
        if end && at < self.reel.data().len() {
            self.lost = true;
            at = self.reel.data().len();
        }
        self.reel.pass(at as u64);
    }

    fn emit(&mut self, f: &Frame, at: usize) {
        let offset = self.reel.at + at as u64;
        let mut data = self.reel.data()[at..at + f.size].to_vec();
        if f.codec == Codec::MpegAudio && self.guide.as_mut().is_some_and(|g| g.note(offset, &data)) {
            return;
        }
        if self.tracks.first().is_none_or(|t| t.codec != f.codec) {
            let audio = Some(AudioInfo { rate: f.rate, channels: f.channels, bits: 0 });
            self.tracks = vec![Track { audio, default: true, ..Track::new(1, f.codec) }];
        }
        if let Some(secret) = &self.secret {
            sample_aes::open(f.codec, secret, &mut data);
        }
        let mut packet = Packet { track: 1, keyframe: true, discontinuity: std::mem::take(&mut self.lost), data, ..Packet::default() };
        if let Some(guide) = &mut self.guide {
            if std::mem::take(&mut self.guess) {
                self.number = guide.frame_at(offset);
            } else if !self.astray {
                guide.count(offset, f.size as u64);
            }
            // The samples that the encoder added are not heard.
            let (from, to) = guide.heard();
            let per = u64::from(f.samples);
            let (start, stop) = (self.number * per, (self.number + 1) * per);
            self.number += 1;
            let nanos = |samples: u64| (u128::from(samples) * 1_000_000_000 / u128::from(f.rate)) as u64;
            let trim = if self.begun { 0 } else { from.saturating_sub(start) };
            packet.pts = (!self.begun || start >= from).then(|| ticks((start + trim).saturating_sub(from), f.rate));
            packet.duration = Some(ticks(stop, f.rate) - ticks(start, f.rate));
            packet.trim_start = nanos(trim);
            packet.trim_end = nanos(stop.saturating_sub(to).min(per));
            self.begun = true;
        } else {
            let steps = u64::from(f.samples) * 90_000 + self.rest;
            let (length, rest) = (steps / u64::from(f.rate), steps % u64::from(f.rate));
            (packet.pts, packet.duration) = (Some(self.pts), Some(length));
            (self.pts, self.rest) = (self.pts + length, rest);
        }
        self.out.push_back(packet);
    }

    /// The information at the end of the file, from the back: ID3v1 and before it APE.
    fn end_tags(&mut self) {
        let mut data = self.reel.data();
        let mut tags = Tags::default();
        let old = data.len().checked_sub(128).map(|at| &data[at..]).filter(|d| d.starts_with(b"TAG"));
        data = &data[..data.len() - old.map_or(0, <[u8]>::len)];
        let size = tags.ape(data).unwrap_or(0) + old.map_or(0, <[u8]>::len);
        if let Some(old) = old {
            tags.id3v1(old);
        }
        if let (Some(guide), Some(length)) = (&mut self.guide, self.reel.length) {
            guide.end = length.saturating_sub(size as u64);
        }
        self.tags = Some(Arc::new(tags)).filter(|t| !t.is_empty());
    }

    fn rate(&self) -> Option<u32> {
        self.tracks.first()?.audio.map(|a| a.rate)
    }
}

impl Demuxer for BareDemuxer {
    fn push(&mut self, data: &[u8]) {
        self.reel.push(data);
        self.process(false);
    }

    fn finish(&mut self) {
        if let Some(back) = self.tail {
            self.end_tags();
            self.tail = None;
            return self.reel.go(back);
        }
        self.process(true);
    }

    fn boundary(&mut self) {
        self.process(true);
    }

    fn discontinuity(&mut self) {
        self.reel.clear();
        self.lost = true;
    }

    fn keys(&mut self, _: &Keys, listed: Option<Secret>) {
        self.secret = listed;
    }

    fn key(&self, video: bool) -> Option<[u8; 16]> {
        self.secret.filter(|_| !video).map(|s| s.key)
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.out.pop_front()
    }

    fn tracks(&self) -> &[Track] {
        &self.tracks
    }

    fn tags(&self) -> Option<&Arc<Tags>> {
        self.tags.as_ref()
    }

    fn duration(&self) -> Option<u64> {
        Some(ticks(self.guide.as_ref()?.length()?, self.rate()?))
    }

    fn can_seek(&self) -> bool {
        self.duration().is_some()
    }

    fn seek(&mut self, time: u64, _: Option<u64>) {
        let (Some(rate), Some(guide)) = (self.rate(), &self.guide) else { return };
        let (at, number) = guide.place(samples(time, rate) + guide.heard().0);
        (self.guess, self.astray) = (number.is_none(), number.is_none());
        (self.number, self.begun) = (number.unwrap_or(0), false);
        self.out.clear();
        self.reel.go(at);
        // Where we do not know where the frames start, the first must be followed by another.
        self.lost = number.is_none();
    }

    fn jump(&mut self) -> Option<u64> {
        self.reel.jump.take()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lagret_star_i_ramen() {
        let of = |second: u8| [vec![0xff, second, 0x90, 0], vec![0; frame(&[0xff, second, 0x90, 0, 0, 0, 0, 0]).unwrap().size - 4]].concat();
        let (one, two, three) = (of(0xff), of(0xfd), of(0xfb));
        assert_eq!([&one, &two, &three].map(|d| layer(d)), [Some(1), Some(2), Some(3)]);
        // In the middle of a packet, after something that resembles a frame but is not one.
        assert_eq!(layer(&[&[7, 0xff, 0xfd, 0x90, 0][..], &three, &three].concat()), Some(3));
        assert_eq!((layer(&[&[7][..], &three].concat()), layer(&[]), layer(&[0xff; 100])), (None, None, None));
    }

    #[test]
    fn ramarnas_langd() {
        let get = |d: &[u8]| frame(d).map(|f| (f.codec, f.size, f.samples, f.rate, f.channels));
        // 128 kbit/s at 44.1 kHz: the classic 417 or 418.
        assert_eq!(get(&[0xff, 0xfb, 0x90, 0, 0, 0, 0, 0]), Some((Codec::MpegAudio, 417, 1152, 44_100, 2)));
        assert_eq!(get(&[0xff, 0xfb, 0x92, 0xc0, 0, 0, 0, 0]), Some((Codec::MpegAudio, 418, 1152, 44_100, 1)));
        // Layer 2 at 48 kHz and 192 kbit/s, and layer 3 at 24 kHz.
        assert_eq!(get(&[0xff, 0xfd, 0xa4, 0, 0, 0, 0, 0]), Some((Codec::MpegAudio, 576, 1152, 48_000, 2)));
        assert_eq!(get(&[0xff, 0xf3, 0x84, 0, 0, 0, 0, 0]), Some((Codec::MpegAudio, 192, 576, 24_000, 2)));
        for bad in [&[0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff][..], &[0xff, 0xfb], &[0; 8], &[0xff, 0xfb, 0, 0, 0, 0, 0, 0]] {
            assert_eq!(get(bad), None);
        }
        assert_eq!(tag(b"ID3\x04\0\0\0\0\x02\x01...."), Some(10 + 257));
    }
}
