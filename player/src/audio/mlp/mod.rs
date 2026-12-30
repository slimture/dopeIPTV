//! TrueHD and MLP: lossless audio from Blu-ray and DVD-Audio. Written from the
//! format, and tested against FFmpeg as reference. The objects in Atmos are in a
//! substream of their own that is skipped; they are already mixed into the other channels.
pub(crate) mod split;
mod stream;

use super::ac3::Speaker::{self, *};
use split::{Header, Splitter, Unit};
use stream::{Planes, Stream};

/// The substreams build on each other: stereo, 5.1 and 7.1. The fourth only has the objects.
const LAYERS: usize = 3;

/// The bit for each group of speakers, in the order the channels are counted.
const GROUPS: [&[Speaker]; 13] = [
    &[FrontLeft, FrontRight],
    &[FrontCenter],
    &[LowFrequency],
    &[SideLeft, SideRight],
    &[TopFrontLeft, TopFrontRight],
    &[FrontLeftOfCenter, FrontRightOfCenter],
    &[BackLeft, BackRight],
    &[BackCenter],
    &[TopCenter],
    &[SurroundDirectLeft, SurroundDirectRight],
    &[WideLeft, WideRight],
    &[TopFrontCenter],
    &[LowFrequency2],
];

/// MLP has a number instead, the same as in DVD-Audio.
fn arrangement(number: u16) -> Vec<Speaker> {
    const FRONT: [Speaker; 2] = [FrontLeft, FrontRight];
    const SIDES: [Speaker; 2] = [SideLeft, SideRight];
    let tail: &[Speaker] = match number {
        0 => return vec![FrontCenter],
        1 => &[],
        2 => &[BackCenter],
        3 => &SIDES,
        4 => &[LowFrequency],
        5 => &[LowFrequency, BackCenter],
        6 => &[LowFrequency, SideLeft, SideRight],
        7 => &[FrontCenter],
        8 | 13 => &[FrontCenter, BackCenter],
        9 | 14 => &[FrontCenter, SideLeft, SideRight],
        10 | 15 => &[FrontCenter, LowFrequency],
        11 | 16 => &[FrontCenter, LowFrequency, BackCenter],
        12 | 17 => &[FrontCenter, LowFrequency, SideLeft, SideRight],
        18 => &[SideLeft, SideRight, LowFrequency],
        19 => &[SideLeft, SideRight, FrontCenter],
        20 => &[SideLeft, SideRight, FrontCenter, LowFrequency],
        _ => return Vec::new(),
    };
    [&FRONT, tail].concat()
}

/// The speakers for `count` channels. Empty if the stream does not say.
fn speakers(header: &Header, count: usize) -> Vec<Speaker> {
    let group = |bits: u16| -> Vec<Speaker> {
        GROUPS.iter().enumerate().filter(|(n, _)| bits >> n & 1 != 0).flat_map(|(_, g)| g.iter().copied()).collect()
    };
    let [six, eight] = header.places;
    let choices = if header.truehd { [group(six), group(eight), group(1)] } else { [arrangement(six), Vec::new(), Vec::new()] };
    choices.into_iter().find(|c| c.len() == count).unwrap_or_default()
}

/// A frame, in 24-bit integers.
pub struct Frame {
    pub rate: u32,
    pub channels: usize,
    /// Empty if the stream does not say where the channels belong.
    pub speakers: Vec<Speaker>,
    pub samples: Vec<i32>,
}

pub struct Decoder {
    input: Splitter,
    /// Where the latest frame started.
    pub position: u64,
    streams: [Stream; LAYERS],
    planes: Box<Planes>,
    /// This many substreams are decoded, from the previous major header.
    used: usize,
    /// Only 5.1, even when 7.1 exists.
    pub six: bool,
    /// Audio that does not fit in 24 bits is damaged, since nobody can have encoded it.
    pub strict: bool,
    speakers: Vec<Speaker>,
    channels: usize,
    broken: u64,
    /// Times that the stream's own sum over the audio was not right.
    pub unequal: u64,
}

impl Default for Decoder {
    fn default() -> Self {
        Self {
            input: Splitter::default(), position: 0, streams: Default::default(), planes: Box::new([[0; _]; _]), used: 0,
            six: false, strict: false, speakers: Vec::new(), channels: 0, broken: 0, unequal: 0,
        }
    }
}

impl Decoder {
    pub fn push(&mut self, data: &[u8]) {
        self.input.push(data);
    }

    pub fn reset(&mut self) {
        self.input.reset();
        self.stop();
    }

    /// Wait for the next major header.
    fn stop(&mut self) {
        self.used = 0;
        self.streams.iter_mut().for_each(Stream::forget);
    }

    pub fn damaged(&self) -> u64 {
        self.input.damaged + self.broken
    }

    /// The next frame. A broken one is silent, as are those after it until the stream starts over,
    /// at most a few hundredths of a second away.
    pub fn next_frame(&mut self, end: bool) -> Option<Frame> {
        loop {
            let unit = self.input.next(end)?;
            self.position = unit.position;
            let Header { rate, samples, .. } = unit.header;
            let decoded = self.decode(&unit);
            if decoded.is_none() {
                self.broken += u64::from(self.used > 0);
                self.stop();
            }
            if self.channels == 0 {
                continue; // Nothing has been possible to decode yet.
            }
            let count = decoded.unwrap_or(samples);
            let mut out = vec![0; count * self.channels];
            if decoded.is_some() {
                self.streams[self.used - 1].output(&self.planes, &mut out);
            }
            return Some(Frame { rate, channels: self.channels, speakers: self.speakers.clone(), samples: out });
        }
    }

    /// The resulting number of samples per channel. Nothing if the frame is broken.
    fn decode(&mut self, unit: &Unit) -> Option<usize> {
        if unit.begins {
            self.used = unit.header.streams.min(if self.six { 2 } else { LAYERS });
        }
        let mut count = None;
        for (stream, part) in self.streams.iter_mut().zip(&unit.parts).take(self.used) {
            let length = stream.decode(&unit.data[part.range.clone()], part.checked, unit, &mut self.planes)?;
            if count.replace(length).is_some_and(|c| c != length) {
                return None;
            }
        }
        let last = self.streams.get_mut(self.used.checked_sub(1)?)?;
        if unit.begins {
            self.channels = last.channels();
            self.speakers = speakers(&unit.header, self.channels);
        }
        self.unequal += u64::from(std::mem::take(&mut last.unequal));
        last.mix(&mut self.planes, count?);
        count.filter(|&c| !self.strict || last.fits(&self.planes, c))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alla_uppstallningar_i_dvd_audio() {
        let counts: Vec<usize> = (0..22).map(|n| arrangement(n).len()).collect();
        assert_eq!(counts, [1, 2, 3, 4, 3, 4, 5, 3, 4, 5, 4, 5, 6, 4, 5, 4, 5, 6, 5, 5, 6, 0]);
    }
}
