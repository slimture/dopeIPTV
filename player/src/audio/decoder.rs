//! Samma gränssnitt för alla ljudformat. Ut kommer så många kanaler som kortet
//! tar, och skadat ljud utan smällar.
use super::layout::Levels;
use super::mix::{self, Joint, Place, Settings};
use super::mp2::Format;
use super::{aac, ac3, alac, dts, flac, mlp, mp2, opus, pcm, vorbis, wma, wmalossless, wmapro};
use crate::demux::Codec;
use std::collections::VecDeque;

pub struct Sound {
    pub format: Format,
    /// Var i allt som matats in ramen började.
    pub position: u64,
    pub pcm: Vec<f32>,
}

pub fn can_play(codec: Codec) -> bool {
    use Codec::*;
    matches!(codec, MpegAudio | Aac | AacLatm | Ac3 | Eac3 | Dts | TrueHd | Flac | Alac | Opus | Vorbis | Wma(1..=4) | Pcm { .. })
}

/// En ram så som strömmen har den.
struct Raw {
    rate: u32,
    places: Vec<Place>,
    pcm: Vec<f32>,
    levels: Option<Levels>,
    /// Vad sändaren säger om hur starkt det ska vara, i decibel.
    gain: f32,
}

impl Raw {
    fn new(format: Format, speakers: &[aac::Speaker], pcm: Vec<f32>) -> Self {
        let mut places: Vec<Place> = speakers.iter().take(format.channels).map(|&s| Place::Known(s)).collect();
        // Kanaler utan känd plats kommer sist.
        places.resize(format.channels, Place::Unknown);
        Self { rate: format.rate, places, pcm, levels: None, gain: 0.0 }
    }
}

/// Format där varje paket avkodas för sig.
trait Packets: Send {
    fn decode(&mut self, packet: &[u8]) -> Option<Result<Raw, String>>;
    /// Något gick förlorat.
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

/// Takter som finns. En påhittad i ett filhuvud skulle annars styra hur mycket minne
/// allt efter avkodaren tar, och ingen utgång kan spela den.
const RATES: std::ops::RangeInclusive<u32> = 1_000..=768_000;

/// Paket som väntar, och var i allt som matats in de började.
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
    /// Och om det redan är sagt att strömmen inte går att spela.
    Aac(aac::Decoder, bool),
    Packets(Queue),
    /// Någon annan har avkodat det.
    Ready(VecDeque<(u64, Raw)>),
}

/// Starkare än så är inget riktigt ljud, om det kommer plötsligt.
const BURST: f32 = 1.6;
/// Så mycket starkare än det som nyss spelades är plötsligt.
const SUDDEN: f32 = 2.0;
/// Så många ramar i rad tystas som mest. Är det starkare än så är det äkta.
const BURSTS: usize = 10;
/// Den styrka på tal som alla kanaler får, EBU R 128: -23 dB.
const TARGET: f32 = 23.0;

pub struct Decoder {
    kind: Kind,
    settings: Settings,
    joint: Joint,
    /// Trasiga ramar hittills, och om nästa inte hänger ihop med den förra.
    damaged: u64,
    broken: bool,
    /// Förstärkningen i slutet av förra ramen.
    gain: Option<f32>,
    /// Hur starkt det har varit på sista tiden.
    recent: f32,
    /// Bara komprimerat ljud kan bli hur starkt som helst när det är skadat.
    wild: bool,
    /// Ramar i rad som tystats för att de var för starka.
    bursts: usize,
}

impl Decoder {
    /// `private` är spårets beskrivning, när filen har en.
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
            _ => return Err(format!("{codec:?} stöds inte")),
        };
        let wild = !matches!(codec, Codec::Pcm { .. } | Codec::Flac | Codec::Alac | Codec::TrueHd);
        let mut decoder = Self {
            kind, settings: Settings::default(), joint: Joint::default(), damaged: 0, broken: false, gain: None, recent: 0.0, wild, bursts: 0,
        };
        decoder.set(Settings::default());
        Ok(decoder)
    }

    /// För ljud som systemet avkodar. Det lämnas med `ready`.
    pub fn finished() -> Self {
        let mut decoder = Self {
            kind: Kind::Ready(VecDeque::new()), settings: Settings::default(), joint: Joint::default(), damaged: 0, broken: false, gain: None, recent: 0.0, wild: false, bursts: 0,
        };
        decoder.set(Settings::default());
        decoder
    }

    /// Färdigt ljud, med kanalerna i samma ordning som i en WAV-fil. `position` är var paketet började.
    pub fn ready(&mut self, position: u64, format: Format, pcm: Vec<f32>) {
        if let Kind::Ready(queue) = &mut self.kind {
            queue.push_back((position, Raw::new(format, super::layout::wave(format.channels), pcm)));
        }
    }

    /// Gäller från nästa ram.
    pub fn set(&mut self, settings: Settings) {
        self.settings = settings;
        match &mut self.kind {
            Kind::Dolby(d) => {
                // Sändarens egen 5.1 är bättre än vår av dess 7.1.
                d.extensions = settings.channels != 6;
                d.compression = if settings.compression == Some(false) { 0.0 } else { 1.0 };
            }
            Kind::TrueHd(d) => d.six = settings.channels == 6,
            Kind::Aac(d, _) => d.compression = settings.compression.unwrap_or(settings.loudness),
            Kind::Packets(q) => q.decoder.set(settings),
            _ => {}
        }
    }

    /// Ett helt paket. En del format har inget annat som skiljer dem åt.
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

    /// Så många decibel under fullt ligger talet i den senaste ramen, när sändaren säger det.
    pub fn dialogue(&self) -> Option<u8> {
        match &self.kind {
            Kind::Dolby(d) => d.dialogue,
            Kind::Dts(d) => d.dialogue,
            _ => None,
        }
    }

    /// Nästa ram, eller varför den inte gick att spela.
    pub fn next_frame(&mut self, end: bool) -> Option<Result<Sound, String>> {
        Some(match self.next_raw(end)? {
            Ok((_, raw)) if !RATES.contains(&raw.rate) => {
                self.broken = true;
                Err(format!("ljud i {} Hz stöds inte", raw.rate))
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
                // Utan besked antas -23 dB (ETSI TS 101 154, 6.4.3).
                raw.gain = d.program_level().map_or(0.0, |level| level - TARGET);
                Some(Ok((d.position, raw)))
            }
            Kind::Packets(q) => loop {
                let (position, packet) = q.waiting.pop_front()?;
                let Some(decoded) = q.decoder.decode(&packet) else {
                    // Det första paketet i Vorbis ger aldrig något.
                    self.broken |= self.gain.is_some();
                    continue;
                };
                return Some(decoded.map(|raw| (position, raw)));
            },
            Kind::Ready(queue) => queue.pop_front().map(Ok),
        }
    }

    /// Så många ramar har varit trasiga.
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

    /// Lagar det som är skadat, och ger det kanalerna och styrkan som önskas.
    fn finish(&mut self, mut raw: Raw) -> (Format, Vec<f32>) {
        let damaged = self.damaged();
        let hurt = damaged != std::mem::replace(&mut self.damaged, damaged);
        let mut broken = std::mem::replace(&mut self.broken, hurt) || hurt;
        if self.wild {
            raw.pcm.iter_mut().filter(|v| !v.is_finite()).for_each(|v| *v = 0.0);
            let peak = raw.pcm.iter().fold(0.0f32, |m, v| m.max(v.abs()));
            if peak > BURST && peak > SUDDEN * self.recent && self.bursts < BURSTS {
                // Skada som avkodaren inte kunde se.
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

/// Förstärkningen för tal vid så många decibel under fullt. 31 skrivs av
/// kodare som ingen har ställt in, och betyder därför inget.
fn level(dialogue: Option<u8>) -> f32 {
    dialogue.filter(|d| (1..31).contains(d)).map_or(0.0, |d| f32::from(d) - TARGET)
}
