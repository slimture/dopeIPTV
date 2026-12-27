//! Gör om ljudet i ett spår: till AAC i stereo, till AC-3 eller E-AC-3 i stereo eller
//! 5.1, eller till rena prov i 16 kHz.
//! Det som kommer in ligger redan på inspelningens tidslinje. Ut kommer ett enda
//! sammanhängande ljud, med tystnad där något fattas.
use super::Unit;
use super::timeline::SECOND;
use crate::audio::aac::Encoder;
use crate::audio::ac3;
use crate::audio::decoder::Decoder;
use crate::audio::mix::{Joint, Settings, fit};
use crate::audio::resample::Resampler;
use crate::demux::{Codec, Track};
use std::collections::VecDeque;

/// Takten som tal läses i.
pub const SPEECH: u32 = 16_000;
/// Mindre fel än så i tiderna är avrundning.
const SLACK: f64 = SECOND as f64 / 500.0;
/// Så mycket tystnad görs på en gång, i prov.
const QUIET: usize = 4096;
/// Så många prov lämnas ut på en gång i 16 kHz.
const SPOKEN: usize = 1600;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Target {
    /// Med så många bitar i sekunden, i ADTS.
    Aac(u32),
    /// AC-3, eller E-AC-3. Utan hastighet blir det den vanliga för så många kanaler.
    Dolby { enhanced: bool, bitrate: Option<u32> },
    Speech,
}

impl Target {
    /// Så som spåret ligger i filen när ljudet har gjorts om.
    pub fn track(self, track: &Track) -> Track {
        let codec = match self {
            Self::Dolby { enhanced: true, .. } => Codec::Eac3,
            Self::Dolby { .. } => Codec::Ac3,
            _ => Codec::Aac,
        };
        Track { codec, private: Vec::new(), audio: None, frame_duration: None, seek_pre_roll: 0, ..track.clone() }
    }
}

enum Made {
    Aac(Box<Encoder>),
    Dolby(Box<ac3::Encoder>),
    Speech(Vec<u8>),
}

pub struct Recoder {
    target: Target,
    known: (Codec, Vec<u8>),
    decoder: Option<Decoder>,
    /// Var i det som matats in varje tid gäller.
    marks: VecDeque<(u64, i64)>,
    fed: u64,
    /// Takten in, och omräkningen till takten ut.
    from: u32,
    resampler: Option<Resampler>,
    joint: Joint,
    /// Så många kanaler ut. I 5.1 avgör det första som kommer.
    channels: usize,
    out: Made,
    rate: u32,
    /// När det första provet hörs, och när nästa prov in borde höras.
    base: Option<f64>,
    next: f64,
    /// Så många prov är lämnade ut, räknat med kodarens egen fördröjning.
    count: i64,
    /// Takten och kanalerna som filen redan har, och när det här tar över i den.
    wish: Option<(u32, usize)>,
    from_here: Option<i64>,
}

/// Takten ut: den som ljudet har om alla spelare klarar den, annars närmast.
fn rate_for(rate: u32) -> u32 {
    match rate {
        32_000 | 44_100 | 48_000 => rate,
        r if r % 11_025 == 0 => 44_100,
        _ => 48_000,
    }
}

impl Recoder {
    pub fn new(track: &Track, target: Target) -> Self {
        let channels = if target == Target::Speech { 1 } else { 2 };
        let mut new = Self {
            target, channels, known: (track.codec, track.private.clone()), decoder: None, marks: VecDeque::new(),
            fed: 0, from: 0, resampler: None, joint: Joint::default(), out: Made::Speech(Vec::new()), rate: SPEECH, base: None, next: 0.0, count: 0, wish: None, from_here: None,
        };
        new.decoder = new.reader(track);
        new
    }

    /// Tar över mitt i ett spår, från en tid. Det som blir ska likna det som redan ligger där.
    pub fn joining(track: &Track, target: Target, wish: Option<(u32, usize)>, from: Option<i64>) -> Self {
        let mut new = Self::new(track, target);
        (new.wish, new.from_here) = (wish.filter(|_| matches!(target, Target::Aac(_))), from);
        new.channels = new.wish.map_or(new.channels, |w| w.1);
        new
    }

    pub fn target(&self) -> Target {
        self.target
    }

    fn reader(&self, track: &Track) -> Option<Decoder> {
        let mut decoder = Decoder::new(track.codec, &track.private).ok()?;
        if let Target::Dolby { .. } = self.target {
            decoder.set(Settings { channels: 6, ..Settings::default() });
        }
        Some(decoder)
    }

    /// Fortsätter med ett annat spår, eller med samma som har ändrats.
    pub fn follow(&mut self, track: &Track, out: &mut Vec<Unit>) {
        if (self.known.0, &self.known.1) != (track.codec, &track.private) {
            self.decode(true, out);
            self.known = (track.codec, track.private.clone());
            self.decoder = self.reader(track);
            (self.fed, self.marks) = (0, VecDeque::new());
        }
    }

    /// Något fattas före nästa paket.
    pub fn broken(&mut self, out: &mut Vec<Unit>) {
        self.decode(true, out);
        self.decoder.iter_mut().for_each(Decoder::reset);
    }

    pub fn push(&mut self, unit: Unit, out: &mut Vec<Unit>) {
        if let Some(pts) = unit.pts {
            self.marks.push_back((self.fed, pts));
        }
        self.fed += unit.data.len() as u64;
        if let Some(decoder) = &mut self.decoder {
            decoder.push(&unit.data);
        }
        self.decode(false, out);
    }

    /// Det sista, när inget mer kommer.
    pub fn finish(&mut self, out: &mut Vec<Unit>) {
        self.decode(true, out);
        if self.base.is_some() {
            let tail = self.resampler.as_mut().map(Resampler::finish).unwrap_or_default();
            self.encode(&tail, true, out);
        }
    }

    fn decode(&mut self, end: bool, out: &mut Vec<Unit>) {
        while let Some(result) = self.decoder.as_mut().and_then(|d| d.next_frame(end)) {
            // Det som inte gick att avkoda blir tyst när nästa kommer.
            let Ok(sound) = result else { continue };
            let mut time = None;
            while let Some((_, pts)) = self.marks.pop_front_if(|m| m.0 <= sound.position) {
                time = Some(pts as f64);
            }
            let rate = sound.format.rate;
            if rate == 0 || sound.pcm.is_empty() {
                continue;
            }
            if self.base.is_none() && sound.format.channels > 2 && matches!(self.target, Target::Dolby { .. }) {
                self.channels = 6;
            }
            let channels = self.channels;
            let mut pcm = fit(sound.format.channels, channels, false, &sound.pcm);
            self.start(rate, time, out);
            if let (Made::Dolby(encoder), Some(decoder)) = (&mut self.out, &self.decoder) {
                // Mottagaren får samma besked om nivån som källan gav.
                encoder.dialogue = decoder.dialogue().filter(|d| (1..=31).contains(d)).unwrap_or(31);
            }
            let away = time.map_or(0.0, |t| t - self.next);
            let step = SECOND as f64 / f64::from(rate);
            let mut joined = false;
            if away > SLACK {
                self.silence((away / step).round() as usize, out);
                joined = true;
            } else if away < -SLACK {
                let extra = ((-away / step).round() as usize * channels).min(pcm.len());
                pcm.drain(..extra);
                joined = true;
            }
            self.joint.run(channels, rate, joined, &mut pcm);
            self.pass(&pcm, out);
        }
    }

    /// Gör allt klart för den här takten in.
    fn start(&mut self, rate: u32, time: Option<f64>, out: &mut Vec<Unit>) {
        if self.base.is_none() {
            self.base = Some(time.unwrap_or(0.0));
            self.next = time.unwrap_or(0.0);
            let usual = self.wish.map_or(rate_for(rate), |w| w.0);
            let out = match self.target {
                Target::Aac(bitrate) => {
                    self.count = -(Encoder::DELAY as i64);
                    Encoder::new(usual, self.channels, bitrate).map(|e| Made::Aac(Box::new(e)))
                }
                Target::Dolby { enhanced, bitrate } => {
                    self.count = -(ac3::Encoder::DELAY as i64);
                    let pace = match (self.channels, enhanced) {
                        (6, false) => 448_000,
                        (6, true) => 384_000,
                        _ => 192_000,
                    };
                    ac3::Encoder::new(usual, self.channels, bitrate.unwrap_or(pace), enhanced).map(|e| Made::Dolby(Box::new(e)))
                }
                Target::Speech => None,
            };
            if let Some(out) = out {
                (self.out, self.rate) = (out, usual);
            }
        }
        if self.from != rate {
            if let Some(mut old) = self.resampler.take() {
                let tail = old.finish();
                self.encode(&tail, false, out);
            }
            self.from = rate;
            self.resampler = Some(Resampler::new(self.channels, rate, self.rate));
        }
    }

    fn silence(&mut self, mut count: usize, out: &mut Vec<Unit>) {
        let mut broken = true;
        while count > 0 {
            let some = count.min(QUIET);
            let mut quiet = vec![0.0; some * self.channels];
            self.joint.run(self.channels, self.from, std::mem::take(&mut broken), &mut quiet);
            self.pass(&quiet, out);
            count -= some;
        }
    }

    fn pass(&mut self, pcm: &[f32], out: &mut Vec<Unit>) {
        self.next += (pcm.len() / self.channels) as f64 * SECOND as f64 / f64::from(self.from);
        let pcm = self.resampler.as_mut().map(|r| r.push(pcm)).unwrap_or_default();
        self.encode(&pcm, false, out);
    }

    fn encode(&mut self, pcm: &[f32], end: bool, out: &mut Vec<Unit>) {
        let (base, rate) = (self.base.unwrap_or(0.0), f64::from(self.rate));
        let (count, from) = (&mut self.count, self.from_here);
        let mut add = |data: Vec<u8>, samples: usize| {
            let pts = (base + *count as f64 * SECOND as f64 / rate).round() as i64;
            *count += samples as i64;
            // Den första ramen är bara till för den andra, och hörs inte.
            let first = from.map_or(0, |from| from - (samples as f64 * SECOND as f64 / rate / 2.0) as i64);
            if pts >= first {
                out.push(Unit { pts: Some(pts), order: pts, data, ..Unit::default() });
            }
        };
        match &mut self.out {
            Made::Aac(encoder) => {
                encoder.push(pcm);
                while let Some(frame) = encoder.next_frame(end) {
                    add([&encoder.header(&frame)[..], &frame].concat(), 1024);
                }
            }
            Made::Dolby(encoder) => {
                encoder.push(pcm);
                while let Some(frame) = encoder.next_frame(end) {
                    add(frame, ac3::Encoder::SAMPLES);
                }
            }
            Made::Speech(held) => {
                held.extend(pcm.iter().flat_map(|v| ((v * 32_768.0).round() as i16).to_le_bytes()));
                while held.len() >= 2 * SPOKEN || end && !held.is_empty() {
                    let rest = held.split_off(held.len().min(2 * SPOKEN));
                    let part = std::mem::replace(held, rest);
                    let samples = part.len() / 2;
                    add(part, samples);
                }
            }
        }
    }
}
