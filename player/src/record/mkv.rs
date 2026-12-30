//! Matroska (RFC 9559). The file is a header and then clusters of half a second, which
//! can be played as soon as they are written. The header has room to spare. When everything is
//! finished an index is written last, and the header once more with the length, where the index
//! is and tracks that came later.
use super::Unit;
use super::container::Container;
use super::disk::Patch;
use super::media::{Media, Piece, Setup};
use super::shape::language;
use super::timeline::SECOND;
use crate::demux::{Codec, ColourInfo, Track, VideoInfo};

/// At most this much is lost when the program dies.
const PIECE: i64 = SECOND / 2;
/// The clock of the file runs in milliseconds.
const STEP: i64 = SECOND / 1000;
/// The spare room in the header.
const ROOM: usize = 4096;
/// How often index entries come without picture.
const SPARSE: i64 = 5000;

struct Line {
    media: Media,
    /// Add this to all times, in 90 kHz.
    delay: i64,
    begun: bool,
    last: i64,
}

/// Something waiting for its cluster.
struct Block {
    /// In milliseconds.
    time: i64,
    stream: usize,
    piece: Piece,
}

#[derive(Default)]
pub struct MkvFile {
    lines: Vec<Line>,
    at: u64,
    /// The header is this long, with room to spare. Zero until it is written.
    head: usize,
    blocks: Vec<Block>,
    begun: i64,
    end: i64,
    /// The time, the track and where the cluster is.
    cues: Vec<(i64, u64, u64)>,
    /// Tracks whose start is to go into the index when the cluster is written.
    keys: Vec<(i64, u64)>,
    /// Tracks that did not fit in the header.
    late: Vec<String>,
}

fn name(out: &mut Vec<u8>, id: u32) {
    let bytes = id.to_be_bytes();
    out.extend_from_slice(&bytes[bytes.iter().take_while(|b| **b == 0).count()..]);
}

fn element(out: &mut Vec<u8>, id: u32, body: &[u8]) {
    name(out, id);
    let size = body.len() as u64;
    // Only ones means that the length is unknown.
    let length = (1..8).find(|n| size < (1 << (7 * n)) - 1).unwrap_or(8);
    let marked = size | 1 << (7 * length);
    out.extend_from_slice(&marked.to_be_bytes()[8 - length..]);
    out.extend_from_slice(body);
}

fn uint(out: &mut Vec<u8>, id: u32, value: u64) {
    let bytes = value.to_be_bytes();
    element(out, id, &bytes[bytes.iter().take(7).take_while(|b| **b == 0).count()..]);
}

fn float(out: &mut Vec<u8>, id: u32, value: f64) {
    element(out, id, &value.to_be_bytes());
}

fn nest(out: &mut Vec<u8>, id: u32, fill: impl FnOnce(&mut Vec<u8>)) {
    let mut body = Vec::new();
    fill(&mut body);
    element(out, id, &body);
}

/// Empty space of exactly this many bytes, at least two.
fn empty(out: &mut Vec<u8>, size: usize) {
    out.push(0xec);
    if size < 128 {
        out.push(0x80 | (size - 2) as u8);
        out.resize(out.len() + size - 2, 0);
    } else {
        out.extend((size as u64 - 9 | 1 << 56).to_be_bytes());
        out.resize(out.len() + size - 9, 0);
    }
}

/// The content of the segment starts here: after the file's own header and that of the segment.
const INSIDE: usize = 40 + 12;
const SEEK: usize = 96;

fn front(size: Option<u64>) -> Vec<u8> {
    let mut out = Vec::new();
    nest(&mut out, 0x1a45_dfa3, |out| {
        for (id, value) in [(0x4286, 1), (0x42f7, 1), (0x42f2, 4), (0x42f3, 8)] {
            uint(out, id, value);
        }
        element(out, 0x4282, b"matroska");
        uint(out, 0x4287, 4);
        uint(out, 0x4285, 2);
    });
    name(&mut out, 0x1853_8067);
    // Unknown length until the file is finished.
    out.extend((size.unwrap_or((1 << 56) - 1) | 1 << 56).to_be_bytes());
    out
}

fn codec_id(track: &Track, setup: &Setup) -> String {
    let mpeg2 = setup.private.windows(4).any(|w| w == [0, 0, 1, 0xb5]);
    match track.codec {
        Codec::Mpeg2Video => if mpeg2 { "V_MPEG2" } else { "V_MPEG1" },
        Codec::H264 => "V_MPEG4/ISO/AVC",
        Codec::Hevc => "V_MPEGH/ISO/HEVC",
        Codec::Mpeg4 => "V_MPEG4/ISO/ASP",
        Codec::Vp8 => "V_VP8",
        Codec::Vp9 => "V_VP9",
        Codec::Av1 => "V_AV1",
        Codec::MpegAudio => return format!("A_MPEG/L{}", setup.private.first().unwrap_or(&2)),
        Codec::Aac => "A_AAC",
        Codec::Ac3 => "A_AC3",
        Codec::Eac3 => "A_EAC3",
        Codec::Dts => "A_DTS",
        Codec::TrueHd => "A_TRUEHD",
        Codec::Opus => "A_OPUS",
        Codec::Vorbis => "A_VORBIS",
        Codec::Flac => "A_FLAC",
        Codec::Alac => "A_ALAC",
        Codec::Pcm { float: true, .. } => "A_PCM/FLOAT/IEEE",
        Codec::Pcm { big_endian: true, .. } => "A_PCM/INT/BIG",
        Codec::Pcm { .. } => "A_PCM/INT/LIT",
        Codec::Ass => "S_TEXT/ASS",
        Codec::WebVtt => "S_TEXT/WEBVTT",
        Codec::Pgs => "S_HDMV/PGS",
        Codec::VobSub => "S_VOBSUB",
        Codec::DvbSubtitle => "S_DVBSUB",
        _ => "S_TEXT/UTF8",
    }
    .into()
}

fn private(track: &Track, setup: &Setup) -> Vec<u8> {
    match track.codec {
        // The first page in the track, and which kind of subtitle it is.
        Codec::DvbSubtitle if track.private.is_empty() => match track.pages.first().map(|p| p.kind) {
            Some(crate::demux::PageKind::Dvb { composition, ancillary }) => {
                [&composition.to_be_bytes()[..], &ancillary.to_be_bytes(), &[0x10]].concat()
            }
            _ => Vec::new(),
        },
        Codec::MpegAudio | Codec::Ac3 | Codec::Eac3 | Codec::Pcm { .. } | Codec::Tx3g => Vec::new(),
        _ => setup.private.clone(),
    }
}

fn entry(number: usize, line: &Line, first: bool, out: &mut Vec<u8>) {
    let track = &line.media.track;
    let Some(setup) = line.media.setups.first() else { return };
    nest(out, 0xae, |out| {
        uint(out, 0xd7, number as u64);
        uint(out, 0x73c5, number as u64);
        let kind = if track.codec.is_video() { 1 } else if crate::audio::decoder::can_play(track.codec) || setup.audio.is_some() { 2 } else { 17 };
        uint(out, 0x83, kind);
        uint(out, 0x9c, 0);
        uint(out, 0x88, (track.default || first && kind != 17).into());
        uint(out, 0x55aa, track.forced.into());
        if track.described {
            uint(out, 0x55ac, 1);
        }
        let told = track.language.as_deref().or(track.pages.first().and_then(|p| p.language.as_deref()));
        element(out, 0x22b59c, &language(told));
        if let Some(whole) = told.filter(|l| l.contains('-')) {
            element(out, 0x22b59d, whole.as_bytes());
        }
        if let Some(name) = &track.name {
            element(out, 0x536e, name.as_bytes());
        }
        element(out, 0x86, codec_id(track, setup).as_bytes());
        let private = private(track, setup);
        if !private.is_empty() {
            element(out, 0x63a2, &private);
        }
        if track.codec == Codec::Opus {
            uint(out, 0x56aa, (line.delay * 1_000_000_000 / SECOND) as u64);
            uint(out, 0x56bb, 80_000_000);
        }
        if let Some(video) = setup.video {
            nest(out, 0xe0, |out| looks(video, setup.colour, track.turn, out));
        }
        if let Some(audio) = setup.audio {
            nest(out, 0xe1, |out| {
                float(out, 0xb5, audio.rate.into());
                uint(out, 0x9f, audio.channels.into());
                if matches!(track.codec, Codec::Pcm { .. } | Codec::Flac | Codec::Alac) && audio.bits > 0 {
                    uint(out, 0x6264, audio.bits.into());
                }
            });
        }
    });
}

fn looks(video: VideoInfo, colour: Option<ColourInfo>, turn: u8, out: &mut Vec<u8>) {
    uint(out, 0xb0, video.width.into());
    uint(out, 0xba, video.height.into());
    if video.display != (video.width, video.height) {
        let (a, b) = (u64::from(video.display.0), u64::from(video.display.1.max(1)));
        let wide = u64::from(video.height) * a;
        if wide % b == 0 {
            uint(out, 0x54b0, wide / b);
            uint(out, 0x54ba, video.height.into());
        } else {
            // Does not come out even in pixels: then only the ratio is given.
            uint(out, 0x54b0, a);
            uint(out, 0x54ba, b);
            uint(out, 0x54b2, 3);
        }
    }
    if turn & 3 > 0 {
        nest(out, 0x7670, |out| {
            uint(out, 0x7671, 0);
            float(out, 0x7675, [0.0, -90.0, 180.0, 90.0][usize::from(turn & 3)]);
        });
    }
    let Some(colour) = colour else { return };
    nest(out, 0x55b0, |out| {
        uint(out, 0x55b1, colour.matrix.into());
        uint(out, 0x55b9, colour.full_range.map_or(0, |full| if full { 2 } else { 1 }));
        uint(out, 0x55ba, colour.transfer.into());
        uint(out, 0x55bb, colour.primaries.into());
        if let Some((most, average)) = colour.light {
            uint(out, 0x55bc, most.into());
            uint(out, 0x55bd, average.into());
        }
        if let Some(m) = colour.mastering {
            nest(out, 0x55d0, |out| {
                let places = m.primaries.into_iter().chain([m.white]).flat_map(|(x, y)| [x, y]);
                let light = [m.brightest, m.darkest].map(|v| f64::from(v) / 10_000.0);
                for (n, value) in places.map(|v| f64::from(v) / 50_000.0).chain(light).enumerate() {
                    float(out, 0x55d1 + n as u32, value);
                }
            });
        }
    });
}

impl MkvFile {
    /// Everything before the first cluster. With `done`, that is where the index is, from
    /// the start of the segment.
    fn header(&self, lines: &[usize], done: Option<u64>) -> Vec<u8> {
        let out = front(done.map(|_| self.at - INSIDE as u64));
        debug_assert_eq!(out.len(), INSIDE);
        let mut info = Vec::new();
        nest(&mut info, 0x1549_a966, |out| {
            uint(out, 0x2ad7b1, 1_000_000); // Nanoseconds per tick.
            element(out, 0x4d80, b"dopeplayer");
            element(out, 0x5741, b"dopeplayer");
            if done.is_some() {
                float(out, 0x4489, self.end as f64);
            }
        });
        let mut tracks = Vec::new();
        nest(&mut tracks, 0x1654_ae6b, |out| {
            let mut kinds = Vec::new();
            for &at in lines {
                let kind = self.lines[at].media.track.codec.is_video();
                entry(at + 1, &self.lines[at], !kinds.contains(&kind), out);
                kinds.push(kind);
            }
        });
        let mut seek = Vec::new();
        if let Some(cues) = done {
            nest(&mut seek, 0x114d_9b74, |out| {
                let places = [(0x1549_a966u32, SEEK as u64), (0x1654_ae6b, (SEEK + info.len()) as u64), (0x1c53_bb6b, cues)];
                for (id, place) in places.into_iter().filter(|p| p.1 > 0) {
                    nest(out, 0x4dbb, |out| {
                        element(out, 0x53ab, &id.to_be_bytes());
                        uint(out, 0x53ac, place);
                    });
                }
            });
        }
        let left = SEEK - seek.len();
        empty(&mut seek, left);
        [out, seek, info, tracks].concat()
    }

    fn flush(&mut self, out: &mut Vec<u8>) {
        let Some(from) = self.blocks.iter().map(|b| b.time).min() else { return };
        let before = out.len();
        if self.head == 0 {
            let there: Vec<usize> = (0..self.lines.len()).filter(|&n| self.lines[n].begun).collect();
            let mut head = self.header(&there, None);
            self.head = head.len() + ROOM;
            empty(&mut head, ROOM);
            out.append(&mut head);
        }
        let place = self.at + (out.len() - before) as u64 - INSIDE as u64;
        nest(out, 0x1f43_b675, |out| {
            uint(out, 0xe7, from as u64);
            self.blocks.drain(..).for_each(|b| b.write(from, out));
        });
        self.cues.extend(self.keys.drain(..).map(|(time, track)| (time, track, place)));
        self.at += (out.len() - before) as u64;
    }

    fn put(&mut self, stream: usize, mut piece: Piece, out: &mut Vec<u8>) {
        let line = &mut self.lines[stream];
        let track = &line.media.track;
        let Some(pts) = piece.pts else { return };
        let time = ((pts + line.delay + STEP / 2).div_euclid(STEP)).max(0);
        let video = track.codec.is_video();
        // A cluster preferably starts at a key frame, but never takes in too much.
        if piece.order - self.begun >= PIECE || video && piece.key {
            self.begun = piece.order;
            self.flush(out);
        }
        let line = &mut self.lines[stream];
        line.begun = true;
        if line.media.track.codec == Codec::DvbSubtitle && piece.data.starts_with(&[0x20, 0]) {
            // This exists only in TS.
            piece.data.drain(..2);
            piece.data.pop_if(|last| *last == 0xff);
        }
        let audio = line.media.setups.get(piece.setup).and_then(|s| s.audio);
        let step = (piece.order - std::mem::replace(&mut line.last, piece.order)).clamp(0, SECOND) / STEP;
        let long = Some(step).filter(|_| video).or(audio.map(|a| i64::from(piece.samples) * 1000 / i64::from(a.rate.max(1)))).or(piece.duration.map(|d| d / STEP));
        self.end = self.end.max(time + long.unwrap_or(0));
        let last = self.keys.last().map(|k| k.0).or(self.cues.last().map(|c| c.0));
        let sound = !video && self.lines.iter().all(|l| !l.media.track.codec.is_video());
        if video && piece.key || sound && last.is_none_or(|t| time - t >= SPARSE) {
            self.keys.push((time, stream as u64 + 1));
        }
        self.blocks.push(Block { time, stream, piece });
    }
}

impl Block {
    /// `from` is the time of the cluster.
    fn write(self, from: i64, out: &mut Vec<u8>) {
        let Piece { key, data, duration, settings, .. } = self.piece;
        // Only what has more to say than its time needs a group.
        let group = duration.is_some() || !settings.is_empty();
        let mut block = Vec::with_capacity(data.len() + 5);
        block.extend((self.stream as u16 + 1 | 0x4000).to_be_bytes());
        block.extend(((self.time - from).min(i16::MAX.into()) as i16).to_be_bytes());
        block.push(if key && !group { 0x80 } else { 0 });
        block.extend(data);
        if !group {
            return element(out, 0xa3, &block);
        }
        nest(out, 0xa0, |out| {
            element(out, 0xa1, &block);
            if let Some(duration) = duration {
                uint(out, 0x9b, ((duration + STEP / 2) / STEP).max(0) as u64);
            }
            if !settings.is_empty() {
                nest(out, 0x75a1, |out| {
                    nest(out, 0xa6, |out| {
                        uint(out, 0xee, 1);
                        element(out, 0xa5, &settings);
                    });
                });
            }
        });
    }
}

impl Container for MkvFile {
    fn add(&mut self, track: &Track) -> usize {
        let media = Media::new(track);
        // The decoder is to discard this much of the beginning, and it is included in the times.
        let skip = media.setups.first().filter(|_| track.codec == Codec::Opus).and_then(|s| s.private.get(10..12)).map_or(0, |b| u16::from_le_bytes([b[0], b[1]]));
        self.lines.push(Line { media, delay: i64::from(skip) * SECOND / 48_000, begun: false, last: 0 });
        self.lines.len() - 1
    }

    fn describe(&mut self, stream: usize, track: &Track) {
        self.lines[stream].media.describe(track);
    }

    fn write(&mut self, stream: usize, unit: Unit, out: &mut Vec<u8>) {
        let mut pieces = Vec::new();
        self.lines[stream].media.take(unit, &mut pieces);
        pieces.into_iter().for_each(|p| self.put(stream, p, out));
    }

    fn omitted(&self) -> Vec<String> {
        self.late.clone()
    }

    fn finish(&mut self, out: &mut Vec<u8>) -> Vec<Patch> {
        for stream in 0..self.lines.len() {
            let mut pieces = Vec::new();
            self.lines[stream].media.finish(&mut pieces);
            pieces.into_iter().for_each(|p| self.put(stream, p, out));
        }
        self.flush(out);
        if self.head == 0 {
            return Vec::new();
        }
        let place = self.at - INSIDE as u64;
        let before = out.len();
        if !self.cues.is_empty() {
            nest(out, 0x1c53_bb6b, |out| {
                for &(time, track, place) in &self.cues {
                    nest(out, 0xbb, |out| {
                        uint(out, 0xb3, time as u64);
                        nest(out, 0xb7, |out| {
                            uint(out, 0xf7, track);
                            uint(out, 0xf1, place);
                        });
                    });
                }
            });
        }
        self.at += (out.len() - before) as u64;
        let mut there: Vec<usize> = (0..self.lines.len()).filter(|&n| self.lines[n].begun).collect();
        let cues = if self.cues.is_empty() { 0 } else { place };
        let mut head = self.header(&there, Some(cues));
        // If not everything fits, it is the last tracks that are too many.
        while head.len() + 2 > self.head && let Some(at) = there.pop() {
            self.late.push(format!("{:?} arrived too late to be saved in MKV", self.lines[at].media.track.codec));
            head = self.header(&there, Some(cues));
        }
        let left = self.head - head.len();
        empty(&mut head, left);
        vec![(0, head)]
    }
}
