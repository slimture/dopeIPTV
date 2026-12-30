//! Splits what comes into one picture or one frame at a time, the way MP4 and Matroska
//! want it, and finds out what the header of the file is to say about it.
use super::Unit;
use super::sets::Sets;
use super::shape::adts;
use super::timeline::SECOND;
use crate::audio::ac3::header::{Header, Kind};
use crate::audio::bits::Bits;
use crate::audio::decoder::can_play;
use crate::audio::opus::packet::{Layout, unit};
use crate::demux::bare::frame;
use crate::demux::{AudioInfo, Codec, ColourInfo, Track, VideoInfo};

/// What the decoder and whoever shows it need to know in advance.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Setup {
    /// Nothing: that of the track.
    pub codec: Option<Codec>,
    pub private: Vec<u8>,
    pub video: Option<VideoInfo>,
    pub colour: Option<ColourInfo>,
    pub audio: Option<AudioInfo>,
}

impl Setup {
    /// The format the way browsers want it (RFC 6381).
    pub fn format(&self, codec: Codec) -> Option<String> {
        let p = &self.private;
        Some(match codec {
            Codec::H264 => format!("avc1.{:02x}{:02x}{:02x}", p.get(1)?, p.get(2)?, p.get(3)?),
            Codec::Hevc => {
                // ISO 14496-15, annex E: profile, constraints in reverse, level, and the rest without trailing zeros.
                let head = p.get(1..13)?;
                let space = ["", "A", "B", "C"][usize::from(head[0] >> 6)];
                let fits = u32::from_be_bytes([head[1], head[2], head[3], head[4]]).reverse_bits();
                let tier = if head[0] & 0x20 != 0 { 'H' } else { 'L' };
                let mut out = format!("hvc1.{space}{}.{fits:X}.{tier}{}", head[0] & 31, head[11]);
                let last = head[5..11].iter().rposition(|b| *b != 0).map_or(0, |n| n + 1);
                head[5..5 + last].iter().for_each(|b| out += &format!(".{b:X}"));
                out
            }
            Codec::Aac => format!("mp4a.40.{}", p.first()? >> 3),
            Codec::Ac3 => "ac-3".into(),
            Codec::Eac3 => "ec-3".into(),
            _ => return None,
        })
    }
}

/// A picture, a frame of sound or a text.
#[derive(Debug, Clone, Default)]
pub struct Piece {
    /// Nothing: right after the previous one.
    pub pts: Option<i64>,
    pub order: i64,
    /// This many samples of sound, at the rate of `Setup::audio`. Zero when we do not know.
    pub samples: u32,
    pub key: bool,
    pub data: Vec<u8>,
    /// Which of `Media::setups` applies.
    pub setup: usize,
    pub duration: Option<i64>,
    pub settings: Vec<u8>,
}

enum Way {
    Sets(Sets),
    /// Frames that lie in a row, where a frame can continue in the next packet.
    Frames { rest: Vec<u8>, open: Option<Piece> },
    /// Opus the way it lies in TS.
    Opus,
    Mpeg2,
    Same,
}

pub struct Media {
    pub track: Track,
    way: Way,
    /// A picture that may have a continuation.
    held: Option<Unit>,
    pub setups: Vec<Setup>,
    /// When the next frame of sound should come.
    next: Option<f64>,
    /// What applies from the next unit on, when it is something else entirely.
    coming: Option<Track>,
}

/// Does the sound lie without a header before each frame?
pub fn is_bare(track: &Track) -> bool {
    track.codec == Codec::Aac && !track.private.is_empty() && adts(&track.private).is_none()
}

impl Way {
    /// `before` is how many descriptions already exist.
    fn of(track: &Track, before: usize) -> Self {
        match track.codec {
            Codec::H264 | Codec::Hevc => Self::Sets(Sets::new(track.codec, before)),
            Codec::Aac if is_bare(track) => Self::Same,
            Codec::Aac | Codec::MpegAudio | Codec::Ac3 | Codec::Eac3 => Self::Frames { rest: Vec::new(), open: None },
            Codec::Opus if track.private.len() <= 1 => Self::Opus,
            Codec::Mpeg2Video => Self::Mpeg2,
            _ => Self::Same,
        }
    }
}

/// The description of the frame, and how much of it is only packaging.
fn about(codec: Codec, data: &[u8], samples: u32, rate: u32, private: &[u8]) -> Option<(Setup, usize)> {
    let mut audio = AudioInfo { rate, channels: 2, bits: 16 };
    let (private, strip) = match codec {
        Codec::Aac => {
            let head = data.first_chunk::<4>()?;
            let (profile, index, channels) = (head[2] >> 6, head[2] >> 2 & 15, (head[2] & 1) << 2 | head[3] >> 6);
            audio.channels = if channels == 7 { 8 } else { channels.into() };
            // Without a number the channels are stated inside the frame. Several frames in one cannot be split.
            if channels == 0 || data.get(6)? & 3 != 0 {
                return None;
            }
            let told = if private.is_empty() { vec![(profile + 1) << 3 | index >> 1, index << 7 | channels << 3] } else { private.to_vec() };
            (told, if head[1] & 1 == 0 { 9 } else { 7 })
        }
        Codec::Ac3 => {
            let mut bits = Bits::new(data.get(4..)?);
            let (rate, size, id, service, mode) = (bits.take(2), bits.take(6), bits.take(5), bits.take(3), bits.take(3));
            bits.skip(if mode & 1 != 0 && mode != 1 { 2 } else { 0 } + if mode & 4 != 0 { 2 } else { 0 } + if mode == 2 { 2 } else { 0 });
            let bass = u32::from(bits.flag());
            audio.channels = [2, 1, 2, 3, 3, 4, 4, 5][mode as usize] + bass;
            let all = rate << 22 | id << 17 | service << 14 | mode << 11 | bass << 10 | size >> 1 << 5;
            (all.to_be_bytes()[1..].to_vec(), 0)
        }
        Codec::Eac3 => {
            let (made, channels) = dec3(data, samples, rate)?;
            audio.channels = channels;
            // The file may know more, for example that the sound has height.
            (if private.is_empty() { made } else { private.to_vec() }, 0)
        }
        _ => {
            audio.channels = if *data.get(3)? >> 6 == 3 { 1 } else { 2 };
            // Which layer it is, from 1 to 3. That is all that can be said in advance.
            (vec![4 - (data[1] >> 1 & 3)], 0)
        }
    };
    Some((Setup { codec: Some(codec), private, audio: Some(audio), ..Setup::default() }, strip))
}

/// EC3SpecificBox (ETSI TS 102 366, F.6), and the number of channels.
fn dec3(mut data: &[u8], samples: u32, rate: u32) -> Option<(Vec<u8>, u32)> {
    let kbps = data.len() as u64 * 8 * u64::from(rate) / u64::from(samples.max(1)) / 1000;
    // Independent streams: the header, and which more channels they have with them.
    let mut streams: Vec<(u32, u32, u32)> = Vec::new();
    let mut channels = 0;
    while let Some(h) = Header::parse(data) {
        let mut bits = Bits::new(&data[4..]);
        let (rate, _, mode, bass, id) = (bits.take(2), bits.take(2), bits.take(3), bits.take(1), bits.take(5));
        if h.kind == Kind::Dependent {
            let (count, places) = streams.last_mut().map(|s| (&mut s.1, &mut s.2))?;
            for _ in 0..if mode == 0 { 2 } else { 1 } {
                bits.skip(5);
                if bits.flag() {
                    bits.skip(8);
                }
            }
            if bits.flag() {
                let map = bits.take(16);
                // From Lc/Rc to Cvh, and last the second bass channel.
                let has = |n: u32| map >> (15 - n) & 1;
                *places |= (0..8).fold(0, |all, n| all | has(5 + n) << n) | has(14) << 8;
                channels += [2, 2, 1, 1, 2, 2, 2, 1, 1].iter().enumerate().map(|(n, c)| c * (*places >> n & 1)).sum::<u32>();
            }
            *count += 1;
        } else if h.id as usize == streams.len() {
            if streams.is_empty() {
                channels = [2, 1, 2, 3, 3, 4, 4, 5][mode as usize] + bass;
            }
            streams.push((rate << 14 | id << 9 | mode << 1 | bass, 0, 0));
        }
        data = data.get(h.size..)?;
    }
    let mut out = ((kbps as u16).min(0x1fff) << 3 | streams.len().checked_sub(1)? as u16 & 7).to_be_bytes().to_vec();
    for (head, count, places) in streams {
        out.extend((head as u16).to_be_bytes());
        if count > 0 {
            out.extend([(count as u8) << 1 | (places >> 8) as u8, places as u8]);
        } else {
            out.push(0);
        }
    }
    Some((out, channels))
}

/// Width, height and shape in the sequence header (ISO 13818-2, 6.2.2.1).
fn mpeg2(data: &[u8]) -> Option<Setup> {
    let at = data.windows(4).position(|w| w == [0, 0, 1, 0xb3])?;
    let head = data.get(at + 4..at + 8)?;
    let (width, height) = (u32::from(head[0]) << 4 | u32::from(head[1] >> 4), u32::from(head[1] & 15) << 8 | u32::from(head[2]));
    let display = match head[3] >> 4 {
        2 => (4, 3),
        3 => (16, 9),
        4 => (221, 100),
        _ => (width, height),
    };
    // The whole header, with what belongs to it, up to the first picture.
    let end = data[at..].windows(4).position(|w| w[..3] == [0, 0, 1] && matches!(w[3], 0 | 0xb8)).map_or(data.len(), |e| at + e);
    let video = Some(VideoInfo { width, height, display }).filter(|v| v.width > 0 && v.height > 0)?;
    Some(Setup { codec: Some(Codec::Mpeg2Video), private: data[at..end].to_vec(), video: Some(video), ..Setup::default() })
}

/// The description Matroska wants (RFC 7845, 5.1), from the code in TS.
fn opus_head(code: &[u8]) -> Option<(Vec<u8>, u32)> {
    let layout = Layout::read(code).ok()?;
    let family = u8::from(layout.channels > 2);
    let mut out = b"OpusHead\x01".to_vec();
    out.push(layout.channels as u8);
    out.extend([0, 0, 0x80, 0xbb, 0, 0, 0, 0, family]);
    if family > 0 {
        out.extend([layout.streams as u8, layout.coupled as u8]);
        out.extend_from_slice(&layout.map);
    }
    Some((out, layout.channels as u32))
}

/// The way the source itself states it.
fn told(track: &Track) -> Setup {
    Setup { codec: Some(track.codec), private: track.private.clone(), video: track.video, colour: track.colour, audio: track.audio }
}

/// The packet is this many samples in 48 kHz (RFC 6716, 3.1).
fn opus_length(data: &[u8]) -> u32 {
    let Some(&first) = data.first() else { return 0 };
    let size = match first >> 3 {
        n @ 0..=11 => [480, 960, 1920, 2880][usize::from(n & 3)],
        n @ 12..=15 => [480, 960][usize::from(n & 1)],
        n => 120 << (n & 3),
    };
    size * match first & 3 {
        0 => 1,
        1 | 2 => 2,
        _ => u32::from(data.get(1).map_or(0, |b| b & 63)),
    }
}

impl Media {
    pub fn new(track: &Track) -> Self {
        let private = &track.private;
        let way = Way::of(track, 0);
        let mut setups = Vec::new();
        match way {
            Way::Opus => setups.extend(opus_head(private).map(|(private, channels)| Setup {
                private,
                audio: Some(AudioInfo { rate: 48_000, channels, bits: 0 }),
                ..Setup::default()
            })),
            Way::Same => setups.push(told(track)),
            _ => {}
        }
        Self { track: track.clone(), way, held: None, setups, next: None, coming: None }
    }

    /// What the decoder needs to know is something else from now on. The track keeps the name
    /// it had when it started.
    pub fn describe(&mut self, track: &Track) {
        let old = &self.track;
        let (language, name) = (old.language.clone().or(track.language.clone()), old.name.clone().or(track.name.clone()));
        let new = Track { language, name, default: old.default, forced: old.forced, described: old.described, ..track.clone() };
        let bare = matches!(self.way, Way::Same);
        if track.codec != old.codec || !track.codec.is_video() && bare != matches!(Way::of(track, 0), Way::Same) {
            self.coming = Some(new);
            return;
        }
        (self.track, self.coming) = (new, None);
        if bare && self.setups.last() != Some(&told(track)) {
            self.setups.push(told(track));
        }
    }

    pub fn take(&mut self, unit: Unit, out: &mut Vec<Piece>) {
        if let Some(track) = self.coming.take() {
            self.finish(out);
            (self.way, self.next) = (Way::of(&track, self.setups.len()), None);
            if matches!(self.way, Way::Same) {
                self.setups.push(told(&track));
            }
            self.track = track;
        }
        if !self.track.codec.is_video() {
            return self.split(unit, out);
        }
        // A picture can come in several parts, and only the first has a time.
        match &mut self.held {
            Some(held) if unit.pts.is_none() => held.data.extend(unit.data),
            held => {
                if let Some(whole) = held.replace(unit) {
                    self.split(whole, out);
                }
            }
        }
    }

    /// Nothing more comes.
    pub fn finish(&mut self, out: &mut Vec<Piece>) {
        if let Some(held) = self.held.take() {
            self.split(held, out);
        }
        if let Way::Frames { open, .. } = &mut self.way {
            let mut last: Vec<Piece> = open.take().into_iter().collect();
            self.name(&mut last);
            out.extend(last);
        }
    }

    fn split(&mut self, unit: Unit, all: &mut Vec<Piece>) {
        let mut out = Vec::new();
        let Unit { pts, order, key, mut data, duration, settings, .. } = unit;
        let last = self.setups.len().saturating_sub(1);
        match &mut self.way {
            Way::Sets(sets) => {
                let known = self.setups.len();
                let Some((data, setup)) = sets.convert(&data, key, &mut self.setups) else { return };
                for new in &mut self.setups[known..] {
                    // What the file itself said goes first.
                    new.colour = self.track.colour.map(|c| c.or(new.colour)).or(new.colour);
                    if let (Some(video), Some(told)) = (&mut new.video, self.track.video) && (video.width, video.height) == (told.width, told.height) {
                        video.display = told.display;
                    }
                }
                out.push(Piece { pts, order, key, data, setup, ..Piece::default() });
            }
            Way::Mpeg2 => {
                if key && let Some(new) = mpeg2(&data) {
                    // The file has only one description. If another comes it is in the picture.
                    if self.setups.last().is_none_or(|s| (s.codec, s.video) != (new.codec, new.video)) {
                        self.setups.push(new);
                    }
                }
                if !self.setups.is_empty() {
                    out.push(Piece { pts, order, key, data, setup: self.setups.len() - 1, ..Piece::default() });
                }
            }
            Way::Opus => {
                let mut left = &data[..];
                let mut done = 0;
                while let Some(one) = unit_of(&mut left) {
                    let samples = opus_length(one);
                    let after = done * SECOND / 48_000;
                    out.push(Piece { pts: pts.map(|t| t + after), order: order + after, samples, key: true, data: one.to_vec(), setup: last, ..Piece::default() });
                    done += i64::from(samples);
                }
            }
            Way::Same => {
                let samples = match self.track.codec {
                    Codec::Aac => 1024,
                    Codec::Opus => opus_length(&data),
                    _ => 0,
                };
                // Subtitles in MP4 have the length first and the styles last.
                if self.track.codec == Codec::Tx3g {
                    let size = data.first_chunk().map_or(0, |s| usize::from(u16::from_be_bytes(*s)));
                    data = data.get(2..2 + size).unwrap_or(&[]).to_vec();
                }
                if !data.is_empty() {
                    let key = key || !self.track.codec.is_video();
                    let text = !self.track.codec.is_video() && !can_play(self.track.codec);
                    let duration = duration.filter(|_| text);
                    out.push(Piece { pts, order, samples, key, data, setup: last, duration, settings });
                }
            }
            Way::Frames { rest, open } => {
                // The time applies to the first frame that starts in this packet.
                let (from, mut time) = (rest.len(), pts);
                rest.append(&mut data);
                // Did the previous frame end exactly here?
                let (mut at, mut sure) = (0, from == 0);
                while rest.len() - at >= 8 {
                    let Some(f) = frame(&rest[at..]).filter(|f| f.codec == self.track.codec) else {
                        (at, sure) = (at + 1, false);
                        continue;
                    };
                    let Some(data) = rest.get(at..at + f.size) else { break }; // The rest is coming.
                    // Something that resembles a frame inside another, or half a frame before a gap.
                    let next = rest.get(at + f.size..at + f.size + 2);
                    if !sure && next.is_some_and(|n| n != &rest[at..at + 2] && !(n[0] == 0xff && data[0] == 0xff && n[1] & 0xe0 == 0xe0)) {
                        at += 1;
                        continue;
                    }
                    let own = if at >= from { time.take() } else { None };
                    at += f.size;
                    sure = at >= from;
                    // More channels, another program or short frames belong to the previous one.
                    let more = Header::parse(data).is_some_and(|h| h.kind == Kind::Dependent || h.id > 0);
                    let short = self.track.codec == Codec::Eac3 && open.as_ref().is_some_and(|o| o.samples < 1536);
                    if more || short {
                        if let Some(open) = open {
                            open.data.extend_from_slice(data);
                            open.samples += if more { 0 } else { f.samples };
                        }
                        continue;
                    }
                    out.extend(open.take());
                    *open = Some(Piece { pts: own, order, samples: f.samples, key: true, data: data.to_vec(), ..Piece::default() });
                    if self.track.codec != Codec::Eac3 {
                        out.extend(open.take());
                    }
                }
                rest.drain(..at);
            }
        }
        if let Way::Frames { .. } = self.way {
            self.name(&mut out);
        }
        all.append(&mut out);
    }

    /// Finds out what the frames are, and removes what is only packaging.
    fn name(&mut self, out: &mut Vec<Piece>) {
        let codec = self.track.codec;
        let private = &self.track.private;
        let setups = &mut self.setups;
        out.retain_mut(|piece| {
            let Some(f) = frame(&piece.data) else { return false };
            let Some((setup, strip)) = about(codec, &piece.data, piece.samples, f.rate, private) else { return false };
            // Only the rate in kbit/s differs between frames that are otherwise alike.
            let expected = self.next.unwrap_or(piece.order as f64);
            let pts = piece.pts.unwrap_or(expected.round() as i64);
            // Small errors in the times are rounding, and must not grow.
            let from = if (pts as f64 - expected).abs() < SECOND as f64 / 1000.0 { expected } else { pts as f64 };
            self.next = Some(from + f64::from(piece.samples) * SECOND as f64 / f64::from(f.rate));
            (piece.pts, piece.order) = (Some(pts), pts);
            let same = |s: &Setup| s.codec == setup.codec && s.audio == setup.audio && (codec == Codec::Eac3 && s.private.get(2..) == setup.private.get(2..) || s.private == setup.private);
            piece.setup = match setups.iter().rposition(same) {
                Some(at) => at,
                None if setups.len() < 200 => {
                    setups.push(setup);
                    setups.len() - 1
                }
                None => return false,
            };
            piece.data.drain(..strip);
            true
        });
    }
}

fn unit_of<'a>(data: &mut &'a [u8]) -> Option<&'a [u8]> {
    unit(data).map(|u| u.data)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn take(media: &mut Media, data: &[u8], pts: i64) -> Vec<Piece> {
        let mut out = Vec::new();
        media.take(Unit { pts: Some(pts), order: pts, data: data.to_vec(), ..Unit::default() }, &mut out);
        out
    }

    /// Broadcasts split the sound anywhere. The time applies to the frame that starts in the packet.
    #[test]
    fn ramar_som_delas_mellan_paket() {
        // MPEG sound of 576 bytes and 24 ms, 2160 ticks.
        let all: Vec<u8> = (0..10u8).flat_map(|n| [&[0xff, 0xfd, 0xa4, 0][..], &[n; 572]].concat()).collect();
        let mut media = Media::new(&Track::new(1, Codec::MpegAudio));
        let mut got = Vec::new();
        for (n, part) in all.chunks(1000).enumerate() {
            // The first frame that starts in each piece.
            let first = (n as i64 * 1000 + 575) / 576;
            got.extend(take(&mut media, part, first * 2160));
        }
        assert_eq!(got.iter().map(|p| (p.data[4], p.pts.unwrap())).collect::<Vec<_>>(), (0..10).map(|n| (n as u8, n * 2160)).collect::<Vec<_>>());
        assert_eq!((media.setups.len(), &media.setups[0].private), (1, &vec![2]));
        // A gap in the middle of a frame: the half one disappears, and the rest is right.
        take(&mut media, &all[..700], 90_000);
        let after = take(&mut media, &all[576 * 4 + 100..576 * 8], 180_000);
        assert_eq!(after.iter().map(|p| p.data[4]).collect::<Vec<_>>(), [5, 6, 7]);
        assert_eq!(after[0].pts, Some(180_000));
    }

    #[test]
    fn beskriver_dolby_med_fler_kanaler() {
        // Eight channels: 5.1, and a substream with two more at the back.
        let frame = |kind: u8, tail: &[u8]| {
            let size = 64usize;
            let mut f = vec![0x0b, 0x77, kind << 6 | (size / 2 - 1 >> 8) as u8, (size / 2 - 1) as u8, 0x3f, 0x80];
            f.extend(tail);
            f.resize(size, 0);
            f
        };
        // After id and sound level: no compression, a map with Lrs/Rrs.
        let more = frame(1, &[0b0001_0000, 0b0010_0000]);
        let whole = [frame(0, &[0]), more].concat();
        let (private, channels) = dec3(&whole, 1536, 48_000).unwrap();
        // 32 kbit/s and one independent stream, which has one more with position 1.
        assert_eq!((&private[..], channels), (&[1, 0, 0x20, 0x0f, 2, 2][..], 8));
    }

    #[test]
    fn opus_paketens_langd() {
        assert_eq!([0x08, 0x78, 0xf8, 0xfc].map(|b| opus_length(&[b])), [960, 960, 960, 960]);
        assert_eq!((opus_length(&[0xfb, 3]), opus_length(&[0xe0]), opus_length(&[])), (2880, 120, 0));
    }
}
