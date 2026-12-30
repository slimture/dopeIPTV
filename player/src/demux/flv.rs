//! FLV (Adobe's "Video File Format" 10.1, and the extension "Enhanced RTMP"), which live streams over
//! HTTP and older web videos use.
use super::annexb::AnnexB;
use super::ts_file::Unindexed;
use super::{AudioInfo, Codec, Demuxer, Packet, Track};
use std::collections::VecDeque;

const SOUND: u8 = 8;
const PICTURE: u8 = 9;
const SCRIPT: u8 = 18;
/// The header before each tag.
const HEAD: usize = 11;
/// Larger than this is a broken length.
const MOST: usize = 8 << 20;
/// This much is read before the tracks count as known, when the header says that more will come.
const PROBE_TIME: u64 = 90_000;
const PROBE_BYTES: usize = 768 << 10;

pub fn looks_like(data: &[u8]) -> bool {
    matches!(data, [b'F', b'L', b'V', 1, flags, 0, 0, 0, (9..), ..] if flags & 0xfa == 0)
}

/// The description of the picture: the format and what the decoder needs to know.
type Setup = Option<(Codec, Vec<u8>)>;

#[derive(Default)]
pub struct FlvDemuxer {
    buffer: Vec<u8>,
    begun: bool,
    /// Searching for the next tag, after an error or a seek.
    searching: bool,
    /// The tracks have the numbers of the tags.
    tracks: Vec<Track>,
    /// What the header says there is: audio, and picture.
    told: [bool; 2],
    ready: bool,
    read: usize,
    times: Option<(u64, u64)>,
    setup: Setup,
    converter: Option<AnnexB>,
    lost: [bool; 2],
    out: VecDeque<Packet>,
    pub losses: u64,
}

impl Unindexed for FlvDemuxer {
    fn fork(&self) -> Self {
        let mut new = Self { begun: true, tracks: self.tracks.clone(), ready: self.ready, ..Self::default() };
        if let Some((codec, private)) = &self.setup {
            new.describe(*codec, private);
        }
        new
    }
}

/// Three bytes with the largest first.
fn u24(d: &[u8]) -> usize {
    usize::from(d[0]) << 16 | usize::from(d[1]) << 8 | usize::from(d[2])
}

/// Can a tag start like this? The number of the stream is always zero.
fn starts(d: &[u8]) -> bool {
    matches!(d[0], SOUND | PICTURE | SCRIPT) && u24(&d[8..]) == 0 && (1..MOST).contains(&u24(&d[1..]))
}

fn fourcc(name: &[u8]) -> Codec {
    match name {
        b"avc1" => Codec::H264,
        b"hvc1" => Codec::Hevc,
        b"av01" => Codec::Av1,
        b"vp09" => Codec::Vp9,
        b"vp08" => Codec::Vp8,
        b"ac-3" => Codec::Ac3,
        b"ec-3" => Codec::Eac3,
        b"Opus" => Codec::Opus,
        b"fLaC" => Codec::Flac,
        b"mp4a" => Codec::Aac,
        b".mp3" => Codec::MpegAudio,
        _ => Codec::Unknown(0),
    }
}

impl FlvDemuxer {
    pub fn new() -> Self {
        Self::default()
    }

    fn process(&mut self, end: bool) {
        let buffer = std::mem::take(&mut self.buffer);
        let mut at = 0;
        loop {
            let left = &buffer[at..];
            // A live stream can start over with a new header in the middle.
            if left.len() >= 13 && looks_like(left) {
                let size = u24(&left[6..]).min(1 << 16);
                if left.len() < size + 4 {
                    break;
                }
                self.told = [left[4] & 4 != 0, left[4] & 1 != 0];
                (self.begun, self.searching) = (true, false);
                at += size + 4;
                continue;
            }
            if left.len() < HEAD + 4 {
                break;
            }
            if self.searching || !starts(left) {
                if !std::mem::replace(&mut self.searching, true) {
                    self.lose();
                }
                let sure = |w: &[u8]| starts(w) && {
                    // After the tag its length is repeated.
                    let size = HEAD + u24(&w[1..]);
                    w.get(size..size + 4).map_or(!end, |s| s[0] == 0 && u24(&s[1..]) == size)
                };
                match (0..left.len() - HEAD).find(|&n| sure(&left[n..])) {
                    Some(n) if left.len() >= n + HEAD + u24(&left[n + 1..]) + 4 => (at, self.searching) = (at + n, false),
                    Some(n) => {
                        at += n;
                        break;
                    }
                    None => {
                        at += left.len() - HEAD;
                        break;
                    }
                }
                continue;
            }
            let size = HEAD + u24(&left[1..]);
            // The length of the last tag can be missing at the end of the file.
            if left.len() < size + if end { 0 } else { 4 } {
                break;
            }
            // The time is 32 bits, with the top ones last.
            let time = u32::from_be_bytes([left[7], left[4], left[5], left[6]]);
            self.tag(left[0], u64::from(time) * 90, &left[HEAD..size]);
            at += (size + 4).min(left.len());
        }
        self.buffer = buffer[at..].to_vec();
        let known = |kind: u8| self.tracks.iter().any(|t| t.id == u32::from(kind));
        let all = (!self.told[0] || known(SOUND)) && (!self.told[1] || known(PICTURE)) && !self.tracks.is_empty();
        let far = self.times.is_some_and(|(first, last)| last.saturating_sub(first) >= PROBE_TIME);
        self.ready |= all || end || far || self.read >= PROBE_BYTES;
    }

    fn lose(&mut self) {
        self.losses += 1;
        self.lost = [true; 2];
    }

    fn tag(&mut self, kind: u8, time: u64, d: &[u8]) {
        if kind != SCRIPT {
            self.times.get_or_insert((time, time)).1 = time;
        }
        match kind {
            SOUND => self.sound(time, d),
            PICTURE => self.picture(time, d),
            _ => {}
        }
    }

    /// Adds or changes the track. The name is for the formats we do not support.
    fn track(&mut self, kind: u8, codec: Codec, name: &str) -> &mut Track {
        let at = self.tracks.iter().position(|t| t.id == u32::from(kind)).unwrap_or_else(|| {
            // The picture first.
            let at = if kind == PICTURE { 0 } else { self.tracks.len() };
            self.tracks.insert(at, Track::new(kind.into(), codec));
            at
        });
        let track = &mut self.tracks[at];
        track.codec = codec;
        if matches!(codec, Codec::Unknown(_)) && track.codec_id.is_empty() {
            track.codec_id = name.to_owned();
        }
        track
    }

    fn give(&mut self, kind: u8, pts: u64, ahead: Option<u64>, keyframe: bool, data: Vec<u8>) {
        let discontinuity = std::mem::take(&mut self.lost[usize::from(kind == PICTURE)]);
        if !data.is_empty() {
            self.out.push_back(Packet { track: kind.into(), pts: Some(pts), ahead, keyframe, discontinuity, data, ..Packet::default() });
        }
    }

    fn sound(&mut self, time: u64, d: &[u8]) {
        let Some((&head, body)) = d.split_first() else { return };
        let format = head >> 4;
        let (codec, config, body) = match (format, body) {
            // The extended form: the kind of packet, and the four letters of the format.
            (9, [a, b, c, e, body @ ..]) => match (fourcc(&[*a, *b, *c, *e]), head & 15) {
                (codec, kind @ (0 | 1)) => (codec, kind == 0, body),
                _ => return,
            },
            (10, [kind, body @ ..]) => (Codec::Aac, *kind == 0, body),
            (2 | 14, _) => (Codec::MpegAudio, false, body),
            (0 | 3, _) => (Codec::Pcm { big_endian: false, float: false }, false, body),
            _ => (Codec::Unknown(0), false, body),
        };
        let name = ["", "ADPCM", "", "", "Nellymoser", "Nellymoser", "Nellymoser", "G.711 A", "G.711 u", "", "", "Speex"];
        let name = name.get(usize::from(format)).copied().unwrap_or("");
        let track = self.track(SOUND, codec, &format!("FLV {name}"));
        if config {
            if !body.is_empty() {
                track.private = body.to_vec();
            }
            return;
        }
        if let Codec::Pcm { .. } = codec {
            let rate = [5512, 11_025, 22_050, 44_100][usize::from(head >> 2 & 3)];
            let info = AudioInfo { rate, channels: u32::from(head & 1) + 1, bits: 8 << (head >> 1 & 1) };
            (track.audio, track.private) = (Some(info), info.to_bytes());
        }
        self.give(SOUND, time, None, false, body.to_vec());
    }

    fn picture(&mut self, time: u64, d: &[u8]) {
        let Some((&head, body)) = d.split_first() else { return };
        let extended = head & 0x80 != 0;
        let frame = head >> 4 & 7;
        // Five is a message to the player and not a picture.
        if frame == 5 {
            return;
        }
        let (codec, kind, body) = match (extended, head & 15, body) {
            (true, kind, [a, b, c, e, body @ ..]) => (fourcc(&[*a, *b, *c, *e]), kind, body),
            // HEVC as twelve is a private invention that many servers use.
            (false, id @ (7 | 12), [kind, body @ ..]) => (if id == 7 { Codec::H264 } else { Codec::Hevc }, *kind, body),
            (false, id, _) => {
                let name = ["", "", "Sorenson", "Screen", "VP6", "VP6 with transparency", "Screen 2"];
                let name = name.get(usize::from(id)).copied().unwrap_or("");
                self.track(PICTURE, Codec::Unknown(0), &format!("FLV {name}"));
                return self.give(PICTURE, time, None, frame == 1, body.to_vec());
            }
            _ => return,
        };
        let nal = matches!(codec, Codec::H264 | Codec::Hevc);
        // With three, the difference between when the picture is decoded and shown is left out, because it
        // is zero.
        let later = match (kind, extended) {
            (0, _) => {
                let body = if extended || !nal { body } else { body.get(3..).unwrap_or(&[]) };
                self.track(PICTURE, codec, "");
                return self.describe(codec, body);
            }
            (1, _) if nal && body.len() > 3 => (u24(body) as i64) << 40 >> 40,
            (1, _) if !nal => 0,
            (3, true) => 0,
            _ => return,
        };
        let body = if kind == 1 && nal { &body[3..] } else { body };
        self.track(PICTURE, codec, "FLV");
        let data = match &mut self.converter {
            Some(converter) if nal => converter.convert(body, frame == 1),
            // Without a description it is impossible to know how the units are measured.
            None if nal => return,
            _ => body.to_vec(),
        };
        let (pts, ahead) = (time.saturating_add_signed(later * 90), u64::try_from(later * 90).ok());
        self.give(PICTURE, pts, ahead, frame == 1, data);
    }

    /// The parameter sets are put in the stream with start codes, so that they can change in the middle.
    fn describe(&mut self, codec: Codec, private: &[u8]) {
        self.setup = Some((codec, private.to_vec()));
        self.converter = AnnexB::new(codec, private);
        if self.converter.is_none() && let Some(track) = self.tracks.iter_mut().find(|t| t.id == u32::from(PICTURE)) {
            track.private = private.to_vec();
        }
    }
}

impl Demuxer for FlvDemuxer {
    fn push(&mut self, data: &[u8]) {
        self.read = self.read.saturating_add(data.len());
        self.buffer.extend_from_slice(data);
        self.process(false);
    }

    fn finish(&mut self) {
        self.process(true);
    }

    fn next_packet(&mut self) -> Option<Packet> {
        if self.ready { self.out.pop_front() } else { None }
    }

    fn tracks(&self) -> &[Track] {
        if self.ready { &self.tracks } else { &[] }
    }

    fn discontinuity(&mut self) {
        self.buffer.clear();
        self.searching = self.begun;
        self.lost = [true; 2];
    }
}
