//! Uncompressed audio in WAV (also RF64 and BW64, EBU Tech 3306) and AIFF. Both are a row of chunks
//! with name and length, in WAV with the least significant first.
use super::{Reel, samples, ticks};
use crate::demux::{AudioInfo, Codec, Demuxer, Packet, Tags, Track};
use std::collections::VecDeque;
use std::sync::Arc;

/// Chunks larger than this are not information about the song.
const MOST_CHUNK: u64 = 32 << 20;
/// One second becomes this many packets.
const PER_SECOND: u32 = 25;

pub fn looks_like(data: &[u8]) -> bool {
    let kind = data.get(8..12);
    matches!(data.get(..4), Some(b"RIFF" | b"RF64" | b"BW64")) && kind == Some(b"WAVE") || is_aiff(data)
}

pub fn is_aiff(data: &[u8]) -> bool {
    data.starts_with(b"FORM") && matches!(data.get(8..12), Some(b"AIFF" | b"AIFC"))
}

/// How the samples are stored in the file, when it is not the way the decoder wants them.
#[derive(Clone, Copy, PartialEq)]
enum Coding {
    Plain,
    /// Eight bits, signed, as in AIFF.
    Signed,
    /// Telephone audio (G.711).
    ALaw,
    MuLaw,
}

impl Coding {
    fn open(self, data: Vec<u8>) -> Vec<u8> {
        match self {
            Self::Plain => data,
            Self::Signed => data.into_iter().map(|b| b ^ 0x80).collect(),
            Self::ALaw => data.into_iter().flat_map(|b| a_law(b).to_le_bytes()).collect(),
            Self::MuLaw => data.into_iter().flat_map(|b| mu_law(b).to_le_bytes()).collect(),
        }
    }
}

fn a_law(byte: u8) -> i16 {
    let byte = byte ^ 0x55;
    let (power, part) = (byte >> 4 & 7, i16::from(byte & 15) << 4 | 8);
    let value = if power == 0 { part } else { (part + 0x100) << (power - 1) };
    if byte & 0x80 != 0 { value } else { -value }
}

fn mu_law(byte: u8) -> i16 {
    let byte = !byte;
    let value = ((i16::from(byte & 15) << 3 | 0x84) << (byte >> 4 & 7)) - 0x84;
    if byte & 0x80 != 0 { -value } else { value }
}

#[derive(Clone, Copy)]
struct Shape {
    rate: u32,
    /// One sample from all channels, in bytes.
    frame: u64,
    coding: Coding,
}

enum State {
    Start,
    Chunks,
    /// Reads what is after the audio, and then goes back here.
    After(u64),
    Sound,
    Done,
}

pub struct PcmDemuxer {
    reel: Reel,
    state: State,
    aiff: bool,
    /// The length of the audio in RF64, where the ordinary one is not enough.
    long: Option<u64>,
    shape: Option<Shape>,
    /// Where the audio starts and ends in the file.
    sound: (u64, u64),
    tracks: Vec<Track>,
    tags: Tags,
    shared: Option<Arc<Tags>>,
    out: VecDeque<Packet>,
    lost: bool,
    error: Option<String>,
}

impl PcmDemuxer {
    pub fn new(length: Option<u64>) -> Self {
        Self {
            reel: Reel::new(length),
            state: State::Start,
            aiff: false,
            long: None,
            shape: None,
            sound: (0, 0),
            tracks: Vec::new(),
            tags: Tags::default(),
            shared: None,
            out: VecDeque::new(),
            lost: false,
            error: None,
        }
    }

    fn process(&mut self, end: bool) {
        loop {
            let more = match self.state {
                State::Start => self.reel.data().len() >= 12 && {
                    let head = self.reel.take(12);
                    self.aiff = is_aiff(&head);
                    self.state = State::Chunks;
                    true
                },
                State::Chunks | State::After(_) => self.chunk(),
                State::Sound => self.packet(end),
                State::Done => false,
            };
            if !more {
                return;
            }
        }
    }

    /// One chunk. False when more is needed, or when there will be no more.
    fn chunk(&mut self) -> bool {
        let data = self.reel.data();
        let Some(&[a, b, c, d, w, x, y, z]) = data.first_chunk() else { return false };
        let name = [a, b, c, d];
        let short = if self.aiff { u32::from_be_bytes([w, x, y, z]) } else { u32::from_le_bytes([w, x, y, z]) };
        if &name == b"data" || &name == b"SSND" {
            return self.begin(short);
        }
        let size = u64::from(short);
        let wanted = matches!(&name, b"fmt " | b"COMM" | b"ds64" | b"LIST" | b"id3 " | b"ID3 " | b"NAME" | b"AUTH" | b"ANNO") && size <= MOST_CHUNK;
        if wanted {
            let Some(body) = data.get(8..8 + size as usize) else { return false };
            match &name {
                b"fmt " => {
                    let shape = wave(body);
                    self.describe(shape);
                }
                b"COMM" => {
                    let shape = common(body);
                    self.describe(shape);
                }
                b"ds64" => self.long = body.get(8..16).map(|d| u64::from_le_bytes(d.try_into().unwrap_or_default())),
                b"LIST" if body.starts_with(b"INFO") => self.list(&body[4..].to_vec()),
                b"id3 " | b"ID3 " => self.tags.id3(body),
                b"NAME" | b"AUTH" | b"ANNO" => self.tags.add(&String::from_utf8_lossy(&name), &text(body)),
                _ => {}
            }
        }
        self.reel.pass(8 + size + (size & 1));
        self.error.is_none()
    }

    fn list(&mut self, mut rest: &[u8]) {
        while let Some((head, after)) = rest.split_first_chunk::<8>() {
            let size = u32::from_le_bytes([head[4], head[5], head[6], head[7]]) as usize;
            let Some(value) = after.get(..size) else { return };
            self.tags.add(&String::from_utf8_lossy(&head[..4]), &text(value));
            rest = after.get(size + (size & 1)..).unwrap_or(&[]);
        }
    }

    fn describe(&mut self, shape: Result<(Shape, Codec, AudioInfo), String>) {
        match shape {
            Ok((shape, codec, info)) => {
                self.shape = Some(shape);
                self.tracks = vec![Track { audio: Some(info), default: true, private: info.to_bytes(), ..Track::new(1, codec) }];
            }
            Err(error) => self.error = Some(error),
        }
    }

    /// Here the audio itself starts.
    fn begin(&mut self, short: u32) -> bool {
        if matches!(self.state, State::After(_)) {
            self.reel.pass(8 + u64::from(short) + u64::from(short & 1));
            return true;
        }
        if self.shape.is_none() {
            self.error = Some("the file does not say what kind of sound it is".into());
            return false;
        }
        // AIFF has one more offset, which is almost always zero.
        let (head, before) = if self.aiff {
            let Some(d) = self.reel.data().get(8..12) else { return false };
            (16, 8 + u64::from(u32::from_be_bytes([d[0], d[1], d[2], d[3]])))
        } else {
            (8, 0)
        };
        let from = self.reel.at + head + before.saturating_sub(8);
        // Whoever wrote to a pipe did not know how long it would be.
        let size = match (short, self.long) {
            (u32::MAX, Some(long)) => Some(long),
            (0 | u32::MAX, _) => None,
            (size, _) => Some(u64::from(size).saturating_sub(before)),
        };
        let end = size.and_then(|s| from.checked_add(s)).unwrap_or(u64::MAX).min(self.reel.length.unwrap_or(u64::MAX)).max(from);
        self.sound = (from, end);
        self.reel.pass(from - self.reel.at);
        self.state = State::Sound;
        let after = end.saturating_add(end - from & 1);
        if self.reel.length.is_some_and(|length| after < length.saturating_sub(8)) {
            self.state = State::After(from);
            self.reel.pass(after - self.reel.at);
        } else {
            self.tell();
        }
        true
    }

    fn tell(&mut self) {
        self.shared = Some(Arc::new(std::mem::take(&mut self.tags))).filter(|t| !t.is_empty());
    }

    fn packet(&mut self, end: bool) -> bool {
        let Some(Shape { rate, frame, coding }) = self.shape else { return false };
        let left = self.sound.1.saturating_sub(self.reel.at) / frame;
        let want = u64::from(rate / PER_SECOND).clamp(256, 8192).min(left);
        let here = self.reel.data().len() as u64 / frame;
        if want == 0 {
            self.state = State::Done;
            return false;
        }
        if here < want && !(end && here > 0) {
            return false;
        }
        let count = here.min(want);
        let first = (self.reel.at - self.sound.0) / frame;
        let pts = ticks(first, rate);
        let data = coding.open(self.reel.take((count * frame) as usize));
        self.out.push_back(Packet {
            track: 1,
            pts: Some(pts),
            duration: Some(ticks(first + count, rate) - pts),
            keyframe: true,
            discontinuity: std::mem::take(&mut self.lost),
            data,
            ..Packet::default()
        });
        true
    }
}

impl Demuxer for PcmDemuxer {
    fn push(&mut self, data: &[u8]) {
        self.reel.push(data);
        self.process(false);
    }

    fn finish(&mut self) {
        self.process(true);
        if let State::After(back) = self.state {
            self.tell();
            self.state = State::Sound;
            self.reel.go(back);
        }
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.out.pop_front()
    }

    fn tracks(&self) -> &[Track] {
        &self.tracks
    }

    fn discontinuity(&mut self) {
        self.reel.clear();
        // Continue at a whole frame.
        if let (State::Sound, Some(shape)) = (&self.state, self.shape) {
            let into = (self.reel.at - self.sound.0) % shape.frame;
            self.reel.pass((shape.frame - into) % shape.frame);
        }
        self.lost = true;
    }

    fn duration(&self) -> Option<u64> {
        let shape = self.shape?;
        (self.sound.1 != u64::MAX && self.sound.0 > 0).then(|| ticks((self.sound.1 - self.sound.0) / shape.frame, shape.rate))
    }

    fn tags(&self) -> Option<&Arc<Tags>> {
        self.shared.as_ref()
    }

    fn error(&self) -> Option<&str> {
        self.error.as_deref()
    }

    fn can_seek(&self) -> bool {
        self.reel.length.is_some() && matches!(self.state, State::Sound | State::Done)
    }

    fn seek(&mut self, time: u64, _: Option<u64>) {
        let Some(shape) = self.shape.filter(|_| self.can_seek()) else { return };
        self.out.clear();
        let first = samples(time, shape.rate).min(self.sound.1.saturating_sub(self.sound.0) / shape.frame);
        self.state = State::Sound;
        self.reel.go(self.sound.0 + first * shape.frame);
    }

    fn jump(&mut self) -> Option<u64> {
        self.reel.jump.take()
    }
}

/// Texts in WAV and AIFF do not say which encoding they are in.
fn text(data: &[u8]) -> String {
    match std::str::from_utf8(data) {
        Ok(text) => text.into(),
        Err(_) => data.iter().map(|&b| char::from(b)).collect(),
    }
}

fn shape(rate: u32, channels: u32, bits: u32, coding: Coding, codec: Codec) -> Result<(Shape, Codec, AudioInfo), String> {
    if rate == 0 || rate > 1 << 22 || !(1..=64).contains(&channels) || !matches!(bits, 8 | 16 | 24 | 32 | 64) {
        return Err(format!("sound with {bits} bits, {channels} channels and {rate} Hz is not supported"));
    }
    let frame = u64::from(channels * bits / 8);
    let telephone = matches!(coding, Coding::ALaw | Coding::MuLaw);
    Ok((Shape { rate, frame, coding }, codec, AudioInfo { rate, channels, bits: if telephone { 16 } else { bits } }))
}

/// `fmt ` in WAV.
fn wave(d: &[u8]) -> Result<(Shape, Codec, AudioInfo), String> {
    let short = |at: usize| d.get(at..at + 2).map_or(0, |b| u32::from(u16::from_le_bytes([b[0], b[1]])));
    let (channels, rate, block) = (short(2), short(4) | short(6) << 16, short(12));
    // The longer description has the same number first in a longer code.
    let kind = if short(0) == 0xfffe { short(24) } else { short(0) };
    // 20 bits sit at the top of 24, so it is the space that counts.
    let bits = block * 8 / channels.max(1);
    let plain = Codec::Pcm { big_endian: false, float: false };
    match kind {
        1 => shape(rate, channels, bits, Coding::Plain, plain),
        3 => shape(rate, channels, bits, Coding::Plain, Codec::Pcm { big_endian: false, float: true }),
        6 | 7 if bits == 8 => shape(rate, channels, bits, if kind == 6 { Coding::ALaw } else { Coding::MuLaw }, plain),
        _ => Err(format!("sound of kind 0x{kind:04x} in WAV is not supported")),
    }
}

/// `COMM` in AIFF.
fn common(d: &[u8]) -> Result<(Shape, Codec, AudioInfo), String> {
    let Some(head) = d.first_chunk::<18>() else { return Err("the file does not say what kind of sound it is".into()) };
    let short = |at: usize| u32::from(u16::from_be_bytes([head[at], head[at + 1]]));
    // The rate is an 80-bit floating-point number: exponent and 64 digits.
    let power = 16_383 + 63 - (short(8) & 0x7fff) as i32;
    let digits = u64::from_be_bytes([head[10], head[11], head[12], head[13], head[14], head[15], head[16], head[17]]);
    let rate = digits.checked_shr(u32::try_from(power).unwrap_or(u32::MAX)).unwrap_or(0) as u32;
    let (channels, bits) = (short(0), short(6).next_multiple_of(8));
    let pcm = |bits: u32, big_endian: bool, float: bool| {
        let coding = if bits == 8 { Coding::Signed } else { Coding::Plain };
        shape(rate, channels, bits, coding, Codec::Pcm { big_endian, float })
    };
    let kind = d.get(18..22).unwrap_or(b"NONE");
    match kind {
        b"NONE" | b"twos" => pcm(bits, true, false),
        b"sowt" => pcm(bits, false, false),
        b"in24" => pcm(24, true, false),
        b"in32" => pcm(32, true, false),
        b"fl32" | b"FL32" => pcm(32, true, true),
        b"fl64" | b"FL64" => pcm(64, true, true),
        b"raw " => shape(rate, channels, 8, Coding::Plain, Codec::Pcm { big_endian: true, float: false }),
        b"alaw" | b"ALAW" => shape(rate, channels, 8, Coding::ALaw, Codec::Pcm { big_endian: false, float: false }),
        b"ulaw" | b"ULAW" => shape(rate, channels, 8, Coding::MuLaw, Codec::Pcm { big_endian: false, float: false }),
        _ => Err(format!("sound of kind {} in AIFF is not supported", String::from_utf8_lossy(kind))),
    }
}
