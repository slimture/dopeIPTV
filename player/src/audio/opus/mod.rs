//! Opus, written from RFC 6716 with the corrections in RFC 8251. Always 48 kHz out.
//! SILK takes speech and low frequencies, CELT the rest, and each packet chooses for itself.
mod allocation;
mod celt;
mod celt_tables;
pub(crate) mod packet;
mod range;
mod resample;
mod shape;
mod silk;
mod silk_tables;

use super::layout;
use super::mp2::Format;
use crate::audio::aac::Speaker;
use celt::Celt;
use packet::{Header, Layout, Mode};
use range::Range;
use resample::Resampler;
use silk::Silk;

/// One of the streams, in mono or stereo.
struct Stream {
    channels: usize,
    silk: Silk,
    celt: Celt,
    resamplers: [Resampler; 3],
    last: Option<Header>,
    /// The previous frame ended with an extra CELT frame, so the switch is already done.
    bridged: bool,
    /// The state of the decoder after the frame, which the encoder has too.
    state: u32,
}

/// Cross-fades `from` into `to` with a short overlap.
fn fade(window: &[f32; 120], from: &[f32], to: &mut [f32], channels: usize) {
    for ((from, to), w) in from.chunks_exact(channels).zip(to.chunks_exact_mut(channels)).zip(window) {
        from.iter().zip(to).for_each(|(from, to)| *to = from + w * w * (*to - from));
    }
}

impl Stream {
    fn new(channels: usize) -> Self {
        Self {
            channels,
            silk: Silk::new(),
            celt: Celt::new(channels),
            resamplers: [8, 12, 16].map(Resampler::new),
            last: None,
            bridged: false,
            state: 0,
        }
    }

    fn reset(&mut self) {
        self.silk.reset();
        self.celt.reset();
        self.resamplers.iter_mut().for_each(Resampler::reset);
        (self.last, self.bridged) = (None, false);
    }

    fn resampler(&mut self, rate: usize) -> &mut Resampler {
        &mut self.resamplers[rate / 4 - 2]
    }

    /// Audible sound in place of a frame that is missing, at most 20 ms.
    fn conceal(&mut self, size: usize) -> Vec<f32> {
        let mut out = vec![0.0; size * self.channels];
        let Some(last) = self.last else { return out };
        if last.mode != Mode::Celt {
            let sound = self.silk.conceal(size * last.rate / 48, 1);
            let channels = self.channels;
            self.resampler(last.rate).add(&sound, &mut out, channels);
        }
        if last.mode != Mode::Silk {
            self.celt.conceal(size, &mut out);
        }
        out
    }

    fn decode(&mut self, header: Header, data: &[u8], out: &mut Vec<f32>) {
        let mut size = header.size;
        if data.len() <= 1 {
            while size > 0 {
                let part = size.min(960);
                out.extend(self.conceal(part));
                size -= part;
            }
            self.bridged = false;
            return;
        }
        let channels = self.channels;
        let coded = 1 + header.stereo as usize;
        let mode = header.mode;
        let before = self.last.map(|l| l.mode);
        let from_celt = before == Some(Mode::Celt) && mode != Mode::Celt;
        let to_celt = matches!(before, Some(Mode::Silk | Mode::Hybrid)) && mode == Mode::Celt;
        // Switches without an extra frame sound better if the old audio gets to fade out.
        let mut bridge = (to_celt && !self.bridged).then(|| self.conceal(size.min(240)));

        let mut range = Range::new(data);
        let mut sound = Vec::new();
        if mode != Mode::Celt {
            if from_celt {
                self.silk.reset();
            }
            if self.last.is_none_or(|l| l.rate != header.rate || l.mode == Mode::Celt) {
                self.resampler(header.rate).reset();
            }
            let parts = size.div_ceil(960);
            sound = self.silk.decode(&mut range, header.rate, size / parts * header.rate / 48, parts, header.stereo);
        }

        // An extra CELT frame of 5 ms can be last in the packet.
        let hybrid = mode == Mode::Hybrid;
        let (mut extra, mut extra_first) = (None, false);
        let room = range.used() + if hybrid { 37 } else { 17 } <= range.total();
        if mode != Mode::Celt && room && (!hybrid || range.flag(12)) {
            extra_first = range.flag(1);
            let count = if hybrid { range.uniform(256) as usize + 2 } else { data.len() - (range.used() as usize + 7) / 8 };
            if count * 8 + range.used() as usize <= data.len() * 8 {
                range.shorten(count);
                extra = Some(&data[data.len() - count..]);
            }
        }
        if from_celt && extra.is_none() {
            bridge = Some(self.conceal(size.min(240)));
        }
        let second = |celt: &mut Celt| {
            let data = extra?;
            let mut range = Range::new(data);
            let mut sound = vec![0.0; 240 * channels];
            celt.decode(&mut range, coded, 1, 0..header.end, &mut sound);
            Some((sound, range.state()))
        };
        let early = if extra_first { second(&mut self.celt) } else { None };

        let start = out.len();
        out.resize(start + size * channels, 0.0);
        let out = &mut out[start..];
        if mode == Mode::Silk {
            if before == Some(Mode::Hybrid) && !(early.is_some() && self.bridged) {
                // The overlap from the previous frame remains, and a silent frame releases it.
                self.celt.decode(&mut Range::new(&[0xff, 0xff]), coded, 0, 0..header.end, &mut out[..120 * channels]);
            }
        } else {
            if before.is_some_and(|b| b != mode) && !self.bridged {
                self.celt.reset();
            }
            let bands = if hybrid { 17 } else { 0 }..header.end;
            self.celt.decode(&mut range, coded, (size / 120).ilog2() as usize, bands, out);
        }
        if mode != Mode::Celt {
            self.resampler(header.rate).add(&sound, out, channels);
        }
        self.state = range.state();

        self.bridged = false;
        if extra.is_some() && !extra_first {
            self.celt.reset();
            if let Some((late, state)) = second(&mut self.celt) {
                let mut late = late[120 * channels..].to_vec();
                let end = &mut out[(size - 120) * channels..];
                fade(self.celt.window(), end, &mut late, channels);
                end.copy_from_slice(&late);
                self.state ^= state;
                self.bridged = true;
            }
        }
        if let Some((sound, state)) = early {
            self.state ^= state;
            bridge = Some(sound);
        }
        if let Some(old) = bridge {
            let plain = if old.len() >= 240 * channels { 120 * channels } else { 0 };
            out[..plain].copy_from_slice(&old[..plain]);
            fade(self.celt.window(), &old[plain..], &mut out[plain..], channels);
        }
        self.last = Some(header);
    }
}

pub struct Decoder {
    layout: Layout,
    streams: Vec<Stream>,
    /// In TS each packet has a header of its own.
    wrapped: bool,
    /// The length of the previous packet, in case the next is damaged.
    size: usize,
    pub damaged: u64,
}

impl Decoder {
    /// `private` is OpusHead, or the channel code in TS.
    pub fn new(private: &[u8]) -> Result<Self, String> {
        let layout = Layout::read(private)?;
        let streams = (0..layout.streams).map(|i| Stream::new(1 + (i < layout.coupled) as usize)).collect();
        let wrapped = !private.is_empty() && !private.starts_with(b"OpusHead");
        Ok(Self { layout, streams, wrapped, size: 960, damaged: 0 })
    }

    /// This many values at the start of the stream are not to be heard.
    pub fn skip(&self) -> usize {
        self.layout.skip
    }

    pub fn reset(&mut self) {
        self.streams.iter_mut().for_each(Stream::reset);
    }

    /// Combined state after the packet. The encoder should have got the same.
    pub fn state(&self) -> u32 {
        self.streams.iter().fold(0, |all, s| all ^ s.state)
    }

    pub fn speakers(&self) -> &'static [Speaker] {
        if self.layout.known { layout::vorbis(self.layout.channels) } else { layout::wave(self.layout.channels) }
    }

    /// An empty packet means that something was lost.
    pub fn decode(&mut self, mut packet: &[u8]) -> (Format, Vec<f32>) {
        let format = Format { rate: 48_000, channels: self.layout.channels };
        if !self.wrapped {
            return (format, self.unit(packet));
        }
        let mut out = Vec::new();
        while !packet.is_empty() {
            let Some(unit) = packet::unit(&mut packet) else {
                self.damaged += 1;
                break;
            };
            let sound = self.unit(unit.data);
            let count = sound.len() / format.channels;
            let start = unit.start.min(count);
            let end = count - unit.end.min(count - start);
            out.extend_from_slice(&sound[start * format.channels..end * format.channels]);
        }
        (format, out)
    }

    fn unit(&mut self, mut data: &[u8]) -> Vec<f32> {
        let count = self.streams.len();
        let empty = data.is_empty();
        let mut parts = Vec::with_capacity(count);
        for i in 0..count {
            parts.extend(packet::frames(&mut data, i + 1 == count));
        }
        let size = |part: &(Header, Vec<&[u8]>)| part.0.size * part.1.len();
        let whole = parts.len() == count && parts.iter().all(|p| size(p) == size(&parts[0]));
        let mut sounds = Vec::with_capacity(count);
        if whole {
            self.size = size(&parts[0]);
            for (stream, (header, frames)) in self.streams.iter_mut().zip(parts) {
                let mut sound = Vec::with_capacity(self.size * stream.channels);
                frames.iter().for_each(|frame| stream.decode(header, frame, &mut sound));
                sounds.push(sound);
            }
        } else {
            self.damaged += !empty as u64;
            for stream in &mut self.streams {
                let mut sound = Vec::new();
                let mut left = self.size;
                while left > 0 {
                    let part = left.min(960);
                    sound.extend(stream.conceal(part));
                    left -= part;
                }
                sounds.push(sound);
            }
        }
        let (channels, coupled) = (self.layout.channels, self.layout.coupled);
        let mut out = vec![0.0; self.size * channels];
        for (c, &from) in self.layout.map.iter().enumerate().filter(|(_, from)| **from != 255) {
            let from = from as usize;
            let (stream, step, at) =
                if from < 2 * coupled { (from / 2, 2, from % 2) } else { (from - coupled, 1, 0) };
            let sound = sounds[stream].iter().skip(at).step_by(step);
            out.iter_mut().skip(c).step_by(channels).zip(sound).for_each(|(out, x)| *out = x * self.layout.gain);
        }
        out
    }
}
