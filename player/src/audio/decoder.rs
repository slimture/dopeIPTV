//! The same interface for all audio formats. Out come as many channels as the device
//! takes, and damaged audio without bangs.
use super::layout::Levels;
use super::mix::{self, Joint, Place, Settings};
use super::mp2::Format;
use super::{aac, ac3, alac, dts, flac, mlp, mp2, opus, pcm, vorbis, wma, wmalossless, wmapro};
use crate::demux::Codec;
use std::collections::VecDeque;

pub struct Sound {
    pub format: Format,
    /// Where in everything fed in the frame started.
    pub position: u64,
    pub pcm: Vec<f32>,
}

pub fn can_play(codec: Codec) -> bool {
    use Codec::*;
    matches!(codec, MpegAudio | Aac | AacLatm | Ac3 | Eac3 | Dts | TrueHd | Flac | Alac | Opus | Vorbis | Wma(1..=4) | Pcm { .. })
}

/// A frame the way the stream has it.
struct Raw {
    rate: u32,
    places: Vec<Place>,
    pcm: Vec<f32>,
    levels: Option<Levels>,
    /// What the broadcaster says about how loud it is to be, in decibels.
    gain: f32,
}

impl Raw {
    fn new(format: Format, speakers: &[aac::Speaker], pcm: Vec<f32>) -> Self {
        let mut places: Vec<Place> = speakers.iter().take(format.channels).map(|&s| Place::Known(s)).collect();
        // Channels without a known place come last.
        places.resize(format.channels, Place::Unknown);
        Self { rate: format.rate, places, pcm, levels: None, gain: 0.0 }
    }
}

/// Formats where each packet is decoded separately.
trait Packets: Send {
    fn decode(&mut self, packet: &[u8]) -> Option<Result<Raw, String>>;
    /// Something was lost.
    fn reset(&mut self) {}
    fn set(&mut self, _settings: Settings) {}
    fn damaged(&self) -> u64 {
        0
    }
}

impl Packets for pcm::Decoder {
    fn decode(&mut self, packet: &[u8]) -> Option<Result<Raw, String>> {
        let sound = pcm::Decoder::decode(self, packet)?;
        let samples: Vec<f32> = sound.samples.iter().map(|&v| v as f32).collect();
        Some(Ok(Raw::new(sound.format, &sound.speakers, samples)))
    }
}

impl Packets for flac::Decoder {
    fn decode(&mut self, packet: &[u8]) -> Option<Result<Raw, String>> {
        let frame = flac::Decoder::decode(self, packet)?;
        let scale = 1.0 / (1u64 << (frame.bits - 1)) as f32;
        let samples = frame.samples.iter().map(|&v| v as f32 * scale).collect();
        Some(Ok(Raw::new(frame.format, &frame.speakers, samples)))
    }

    fn damaged(&self) -> u64 {
        self.damaged
    }
}

impl Packets for alac::Decoder {
    fn decode(&mut self, packet: &[u8]) -> Option<Result<Raw, String>> {
        let frame = alac::Decoder::decode(self, packet)?;
        let scale = 1.0 / (1u64 << (frame.bits - 1)) as f32;
        let samples = frame.samples.iter().map(|&v| v as f32 * scale).collect();
        Some(Ok(Raw::new(frame.format, &self.speakers, samples)))
    }

    fn damaged(&self) -> u64 {
        self.damaged
    }
}

impl Packets for opus::Decoder {
    fn decode(&mut self, packet: &[u8]) -> Option<Result<Raw, String>> {
        let (format, pcm) = opus::Decoder::decode(self, packet);
        Some(Ok(Raw::new(format, self.speakers(), pcm)))
    }

    fn reset(&mut self) {
        opus::Decoder::reset(self);
    }

    fn damaged(&self) -> u64 {
        self.damaged
    }
}

impl Packets for vorbis::Decoder {
    fn decode(&mut self, packet: &[u8]) -> Option<Result<Raw, String>> {
        let (format, pcm) = vorbis::Decoder::decode(self, packet)?;
        Some(Ok(Raw::new(format, self.speakers(), pcm)))
    }

    fn reset(&mut self) {
        vorbis::Decoder::reset(self);
    }

    fn damaged(&self) -> u64 {
        self.damaged
    }
}

impl Packets for wma::Decoder {
    fn decode(&mut self, packet: &[u8]) -> Option<Result<Raw, String>> {
        let pcm = wma::Decoder::decode(self, packet);
        Some(Ok(Raw::new(self.format, super::layout::wave(self.format.channels), pcm)))
    }

    fn reset(&mut self) {
        wma::Decoder::reset(self);
    }

    fn damaged(&self) -> u64 {
        self.damaged
    }
}

impl Packets for wmapro::Decoder {
    fn decode(&mut self, packet: &[u8]) -> Option<Result<Raw, String>> {
        let pcm = wmapro::Decoder::decode(self, packet);
        Some(Ok(Raw::new(self.format, self.speakers(), pcm)))
    }

    fn reset(&mut self) {
        wmapro::Decoder::reset(self);
    }

    fn damaged(&self) -> u64 {
        self.damaged
    }
}

impl Packets for wmalossless::Decoder {
    fn decode(&mut self, packet: &[u8]) -> Option<Result<Raw, String>> {
        let pcm = wmalossless::Decoder::decode(self, packet);
        Some(Ok(Raw::new(self.format, self.speakers(), pcm)))
    }

    fn reset(&mut self) {
        wmalossless::Decoder::reset(self);
    }

    fn damaged(&self) -> u64 {
        self.damaged
    }
}

/// Rates that exist. A made-up one in a file header would otherwise control how much memory
/// everything after the decoder takes, and no output can play it.
const RATES: std::ops::RangeInclusive<u32> = 1_000..=768_000;

/// Packets that are waiting, and where in everything fed in they started.
struct Queue {
    decoder: Box<dyn Packets>,
    waiting: VecDeque<(u64, Vec<u8>)>,
    fed: u64,
}

enum Kind {
    Mpeg(mp2::Decoder),
    Dolby(ac3::Decoder),
    Dts(dts::Decoder),
    TrueHd(Box<mlp::Decoder>),
    /// And whether it has already been said that the stream cannot be played.
    Aac(aac::Decoder, bool),
    Packets(Queue),
    /// Someone else has decoded it.
    Ready(VecDeque<(u64, Raw)>),
}

/// Stronger than this is not real audio, if it comes suddenly.
const BURST: f32 = 1.6;
/// This much stronger than what was just played is sudden.
const SUDDEN: f32 = 2.0;
/// At most this many frames in a row are silenced. If it is stronger for longer than that it is real.
const BURSTS: usize = 10;
/// The speech level that all channels get, EBU R 128: -23 dB.
const TARGET: f32 = 23.0;

pub struct Decoder {
    kind: Kind,
    settings: Settings,
    joint: Joint,
    /// Broken frames so far, and whether the next one does not continue from the previous.
    damaged: u64,
    broken: bool,
    /// The gain at the end of the previous frame.
    gain: Option<f32>,
    /// How strong it has been recently.
    recent: f32,
    /// Only compressed audio can become arbitrarily strong when it is damaged.
    wild: bool,
    /// Frames in a row that were silenced because they were too strong.
    bursts: usize,
}

impl Decoder {
    /// `private` is the description of the track, when the file has one.
    pub fn new(codec: Codec, private: &[u8]) -> Result<Self, String> {
        let packets = |decoder: Box<dyn Packets>| Kind::Packets(Queue { decoder, waiting: VecDeque::new(), fed: 0 });
        let kind = match codec {
            Codec::MpegAudio => Kind::Mpeg(mp2::Decoder::new()),
            Codec::Ac3 | Codec::Eac3 => Kind::Dolby(ac3::Decoder::new()),
            Codec::Dts => Kind::Dts(dts::Decoder::new()),
            Codec::TrueHd => {
                let mut decoder = Box::<mlp::Decoder>::default();
                decoder.strict = true;
                Kind::TrueHd(decoder)
            }
            Codec::Aac if !private.is_empty() => {
                Kind::Aac(aac::Decoder::raw(private).map_err(|e| e.to_string())?, false)
            }
            Codec::Aac => Kind::Aac(aac::Decoder::new(aac::Framing::Adts), false),
            Codec::AacLatm => Kind::Aac(aac::Decoder::new(aac::Framing::Latm), false),
            Codec::Pcm { big_endian, float } => packets(Box::new(pcm::Decoder::new(private, big_endian, float)?)),
            Codec::Opus => packets(Box::new(opus::Decoder::new(private)?)),
            Codec::Vorbis => packets(Box::new(vorbis::Decoder::new(private)?)),
            Codec::Wma(1 | 2) => packets(Box::new(wma::Decoder::new(private)?)),
            Codec::Wma(4) => packets(Box::new(wmalossless::Decoder::new(private)?)),
            Codec::Wma(3) => packets(Box::new(wmapro::Decoder::new(private)?)),
            Codec::Flac => packets(Box::new(flac::Decoder::new(private))),
            Codec::Alac => packets(Box::new(alac::Decoder::new(private)?)),
            _ => return Err(format!("{codec:?} is not supported")),
        };
        let wild = !matches!(codec, Codec::Pcm { .. } | Codec::Flac | Codec::Alac | Codec::TrueHd);
        let mut decoder = Self {
            kind, settings: Settings::default(), joint: Joint::default(), damaged: 0, broken: false, gain: None, recent: 0.0, wild, bursts: 0,
        };
        decoder.set(Settings::default());
        Ok(decoder)
    }

    /// For audio that the system decodes. It is delivered with `ready`.
    pub fn finished() -> Self {
        let mut decoder = Self {
            kind: Kind::Ready(VecDeque::new()), settings: Settings::default(), joint: Joint::default(), damaged: 0, broken: false, gain: None, recent: 0.0, wild: false, bursts: 0,
        };
        decoder.set(Settings::default());
        decoder
    }

    /// Finished audio, with the channels in the same order as in a WAV file. `position` is where the
    /// packet started.
    pub fn ready(&mut self, position: u64, format: Format, pcm: Vec<f32>) {
        if let Kind::Ready(queue) = &mut self.kind {
            queue.push_back((position, Raw::new(format, super::layout::wave(format.channels), pcm)));
        }
    }

    /// Applies from the next frame.
    pub fn set(&mut self, settings: Settings) {
        self.settings = settings;
        match &mut self.kind {
            Kind::Dolby(d) => {
                // The broadcaster's own 5.1 is better than ours made from its 7.1.
                d.extensions = settings.channels != 6;
                d.compression = if settings.compression == Some(false) { 0.0 } else { 1.0 };
            }
            Kind::TrueHd(d) => d.six = settings.channels == 6,
            Kind::Aac(d, _) => d.compression = settings.compression.unwrap_or(settings.loudness),
            Kind::Packets(q) => q.decoder.set(settings),
            _ => {}
        }
    }

    /// A whole packet. Some formats have nothing else that separates them.
    pub fn push(&mut self, data: &[u8]) {
        match &mut self.kind {
            Kind::Mpeg(d) => d.push(data),
            Kind::Dolby(d) => d.push(data),
            Kind::Dts(d) => d.push(data),
            Kind::TrueHd(d) => d.push(data),
            Kind::Aac(d, _) => d.push(data),
            Kind::Packets(q) => {
                q.waiting.push_back((q.fed, data.to_vec()));
                q.fed += data.len() as u64;
            }
            Kind::Ready(_) => {}
        }
    }

    pub fn reset(&mut self) {
        self.broken = true;
        match &mut self.kind {
            Kind::Mpeg(d) => d.reset(),
            Kind::Dolby(d) => d.reset(),
            Kind::Dts(d) => d.reset(),
            Kind::TrueHd(d) => d.reset(),
            Kind::Aac(d, _) => d.reset(),
            Kind::Packets(q) => {
                q.waiting.clear();
                q.decoder.reset();
            }
            Kind::Ready(queue) => queue.clear(),
        }
    }

    /// Speech is this many decibels below full scale in the latest frame, when the broadcaster says so.
    pub fn dialogue(&self) -> Option<u8> {
        match &self.kind {
            Kind::Dolby(d) => d.dialogue,
            Kind::Dts(d) => d.dialogue,
            _ => None,
        }
    }

    /// The next frame, or why it could not be played.
    pub fn next_frame(&mut self, end: bool) -> Option<Result<Sound, String>> {
        Some(match self.next_raw(end)? {
            Ok((_, raw)) if !RATES.contains(&raw.rate) => {
                self.broken = true;
                Err(format!("sound at {} Hz is not supported", raw.rate))
            }
            Ok((position, raw)) => {
                let (format, pcm) = self.finish(raw);
                Ok(Sound { format, position, pcm })
            }
            Err(error) => {
                self.broken = true;
                Err(error)
            }
        })
    }

    fn next_raw(&mut self, end: bool) -> Option<Result<(u64, Raw), String>> {
        match &mut self.kind {
            Kind::Mpeg(d) => {
                let (format, pcm) = d.next_frame(end)?;
                Some(Ok((d.position, Raw::new(format, super::layout::wave(format.channels), pcm))))
            }
            Kind::Dolby(d) => Some(match d.next_frame(end)? {
                Ok((format, pcm)) => {
                    let places = format.speakers().map(Place::Dolby).collect();
                    let gain = level(d.dialogue);
                    Ok((d.position, Raw { rate: format.rate, places, pcm, levels: Some(d.mix), gain }))
                }
                Err(error) => Err(error.to_string()),
            }),
            Kind::Dts(d) => Some(d.next_frame(end)?.map(|(format, pcm)| {
                let mut raw = Raw::new(format, d.speakers(), pcm);
                raw.gain = level(d.dialogue);
                (d.position, raw)
            })),
            Kind::TrueHd(d) => {
                let frame = d.next_frame(end)?;
                let mut places: Vec<Place> = frame.speakers.into_iter().map(Place::Dolby).collect();
                places.resize(frame.channels, Place::Unknown);
                let pcm = frame.samples.iter().map(|&v| v as f32 / (1 << 23) as f32).collect();
                Some(Ok((d.position, Raw { rate: frame.rate, places, pcm, levels: None, gain: 0.0 })))
            }
            Kind::Aac(d, told) => {
                let Some((format, pcm)) = d.next_frame(end) else {
                    let error = d.unsupported()?;
                    return (!std::mem::replace(told, true)).then(|| Err(error.to_string()));
                };
                *told = false;
                let mut raw = Raw::new(format, &d.speakers(), pcm);
                raw.levels = d.levels();
                // Unless stated, -23 dB is assumed (ETSI TS 101 154, 6.4.3).
                raw.gain = d.program_level().map_or(0.0, |level| level - TARGET);
                Some(Ok((d.position, raw)))
            }
            Kind::Packets(q) => loop {
                let (position, packet) = q.waiting.pop_front()?;
                let Some(decoded) = q.decoder.decode(&packet) else {
                    // The first packet in Vorbis never gives anything.
                    self.broken |= self.gain.is_some();
                    continue;
                };
                return Some(decoded.map(|raw| (position, raw)));
            },
            Kind::Ready(queue) => queue.pop_front().map(Ok),
        }
    }

    /// This many frames have been broken.
    pub fn damaged(&self) -> u64 {
        match &self.kind {
            Kind::Mpeg(d) => d.damaged + d.skipped,
            Kind::Dolby(d) => d.damaged + d.skipped,
            Kind::Dts(d) => d.damaged,
            Kind::TrueHd(d) => d.damaged(),
            Kind::Aac(d, _) => d.damaged + d.skipped,
            Kind::Packets(q) => q.decoder.damaged(),
            Kind::Ready(_) => 0,
        }
    }

    /// Repairs what is damaged, and gives it the channels and the strength that are wanted.
    fn finish(&mut self, mut raw: Raw) -> (Format, Vec<f32>) {
        let damaged = self.damaged();
        let hurt = damaged != std::mem::replace(&mut self.damaged, damaged);
        let mut broken = std::mem::replace(&mut self.broken, hurt) || hurt;
        if self.wild {
            raw.pcm.iter_mut().filter(|v| !v.is_finite()).for_each(|v| *v = 0.0);
            let peak = raw.pcm.iter().fold(0.0f32, |m, v| m.max(v.abs()));
            if peak > BURST && peak > SUDDEN * self.recent && self.bursts < BURSTS {
                // Damage that the decoder could not see.
                raw.pcm.fill(0.0);
                self.bursts += 1;
                (broken, self.broken) = (true, true);
            } else {
                self.bursts = 0;
                self.recent = peak.max(0.95 * self.recent);
            }
        }
        let mut gain = if self.settings.loudness { raw.gain } else { 0.0 };
        if let Kind::Aac(d, _) = &self.kind {
            gain += d.dynamics();
        }
        let (channels, mut pcm) =
            mix::render(&raw.places, raw.levels, self.settings.channels, self.settings.loudness, raw.pcm);
        let gain = 10f32.powf(gain / 20.0);
        let from = self.gain.replace(gain).unwrap_or(gain);
        if from != 1.0 || gain != 1.0 {
            let count = (pcm.len() / channels) as f32;
            for (n, frame) in pcm.chunks_mut(channels).enumerate() {
                let now = from + (gain - from) * n as f32 / count;
                frame.iter_mut().for_each(|v| *v *= now);
            }
        }
        self.joint.run(channels, raw.rate, broken, &mut pcm);
        (Format { rate: raw.rate, channels }, pcm)
    }
}

/// The gain for speech at this many decibels below full scale. 31 is written by
/// encoders that nobody has set up, and therefore means nothing.
fn level(dialogue: Option<u8>) -> f32 {
    dialogue.filter(|d| (1..31).contains(d)).map_or(0.0, |d| f32::from(d) - TARGET)
}
