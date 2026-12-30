//! What the broadcaster says about how loud the audio is and how it is to be mixed: DVB's
//! data (ETSI TS 101 154, C.5.2) and `dynamic_range_info` in AAC (ISO
//! 14496-3, 4.5.2.7). The latter is written without access to the standard.
use super::channel::Channel;
use super::filterbank::Sequence;
use super::huffman::Bits;
use crate::audio::layout::Levels;

/// Leveling that is not repeated applies for this many frames, about one second.
const PATIENCE: usize = 50;

#[derive(Default)]
pub struct Notes {
    /// Speech is this many decibels below full scale.
    pub program: Option<f32>,
    pub levels: Option<Levels>,
    /// DVB's leveling, in decibels, and whether it takes precedence over the one in AAC.
    heavy: Option<f32>,
    prefer_heavy: bool,
    /// Up to and including which line of 1024, and how many decibels.
    bands: Vec<(usize, f32)>,
    /// Channels that are not to be leveled, in the order they are sent.
    excluded: Vec<bool>,
    age: usize,
}

impl Notes {
    /// A new frame starts.
    pub fn next(&mut self) {
        self.age += 1;
        if self.age > PATIENCE {
            self.bands.clear();
        }
    }

    /// Free data in the stream (element 4). Only DVB's has the mark first.
    pub fn read_data(&mut self, data: &[u8]) {
        let mut bits = Bits::new(data);
        if bits.take(8) != 0xbc {
            return;
        }
        bits.skip(4);
        let mode = bits.take(2);
        bits.skip(2 + 3);
        let levels = bits.flag();
        bits.skip(1);
        let compression = bits.flag();
        bits.skip(2);
        let mut new = None;
        if levels {
            let mut level = || {
                let (sent, value) = (bits.flag(), bits.take(3));
                let value = if sent { value } else { 2 };
                [1.0, 0.841, std::f32::consts::FRAC_1_SQRT_2, 0.596, 0.5, 0.422, 0.355, 0.0][value as usize]
            };
            new = Some(Levels { center: level(), surround: level(), lfe: 0.0 });
        }
        let mut heavy = None;
        if compression {
            bits.skip(7);
            let on = bits.flag();
            let (x, y) = (bits.take(4) as f32, bits.take(4) as f32);
            heavy = Some(if on { 48.164 - 6.0206 * x - 0.4014 * y } else { 0.0 });
        }
        if bits.overrun() {
            return;
        }
        self.prefer_heavy = mode == 1;
        self.levels = new.or(self.levels);
        self.heavy = heavy.or(self.heavy);
    }

    /// `dynamic_range_info`, in a fill element of type 11.
    pub fn read_range(&mut self, bits: &mut Bits) {
        if bits.flag() {
            bits.skip(8); // Which program it applies to. We only play one.
        }
        let mut excluded = Vec::new();
        if bits.flag() {
            loop {
                excluded.extend((0..7).map(|_| bits.flag()));
                if bits.overrun() || !bits.flag() {
                    break;
                }
            }
        }
        let mut tops = vec![1023];
        if bits.flag() {
            let count = bits.take(4) + 1;
            bits.skip(4);
            tops = (0..count).map(|_| 4 * bits.take(8) as usize + 3).collect();
        }
        let program = bits.flag().then(|| {
            let level = bits.take(7) as f32 / 4.0;
            bits.skip(1);
            level
        });
        let bands = tops.into_iter().map(|top| {
            let down = bits.flag();
            let step = bits.take(7) as f32 * 6.0206 / 24.0;
            (top, if down { -step } else { step })
        });
        let bands: Vec<_> = bands.collect();
        if !bits.overrun() {
            (self.bands, self.excluded, self.age) = (bands, excluded, 0);
            self.program = program.or(self.program);
        }
    }

    /// The leveling for the whole audio, when it cannot be done band by band.
    pub fn whole(&self, by_band: bool) -> f32 {
        match self.heavy {
            Some(gain) if self.prefer_heavy || self.bands.is_empty() => gain,
            _ if by_band || self.bands.is_empty() => 0.0,
            _ => self.bands.iter().map(|b| b.1).sum::<f32>() / self.bands.len() as f32,
        }
    }

    /// The leveling band by band, before the filterbank. `number` is the channel's in the stream.
    pub fn shape(&self, number: usize, channel: &mut Channel) {
        let heavy = self.prefer_heavy && self.heavy.is_some();
        if heavy || self.excluded.get(number) == Some(&true) || self.bands.iter().all(|b| b.1 == 0.0) {
            return;
        }
        // Short windows have an eighth as many lines each.
        let (size, part) = if channel.info.sequence == Sequence::Short { (128, 8) } else { (1024, 1) };
        for window in channel.spectrum.chunks_mut(size) {
            let mut from = 0;
            for &(top, gain) in &self.bands {
                let to = ((top + 1) / part).clamp(from, size);
                let gain = 10f32.powf(gain / 20.0);
                window[from..to].iter_mut().for_each(|v| *v *= gain);
                from = to;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dvb_uppgifter_lases_och_galler_tills_nya_kommer() {
        let mut notes = Notes::default();
        // Mode 1, center -4.5 dB and back -6 dB, X = 9 and Y = 5.
        notes.read_data(&[0xbc, 0b1100_0100, 0b0001_0100, 0b1011_1100, 0b0000_0001, 0x95]);
        let levels = notes.levels.unwrap();
        assert_eq!((levels.center, levels.surround), (0.596, 0.5));
        assert!((notes.whole(true) - (48.164 - 54.1854 - 2.007)).abs() < 1e-3, "{}", notes.whole(true));
        // Wrong mark, cut off, and one without anything new.
        for data in [&[0xbd, 0xff, 0xff, 0xff, 0xff, 0xff][..], &[0xbc, 0xc4, 0x14, 0xff], &[0xbc, 0xc4, 0]] {
            notes.read_data(data);
        }
        assert_eq!(notes.levels.unwrap().center, 0.596);
        assert!(notes.whole(true) < -8.0);
        notes.read_data(&[0xbc, 0xc4, 0x04, 0, 0]);
        assert_eq!(notes.whole(true), 0.0, "avstängd");
    }

    #[test]
    fn utjamningen_i_aac() {
        let mut notes = Notes::default();
        // Two bands, up to line 403 and 1023, speech at -23 dB, -6 dB and +3 dB.
        let data = [0b0010_0010, 0b0000_1100, 0b1001_1111, 0b1111_1011, 0b1000_1001, 0b1000_0000, 0b1100_0000];
        notes.read_range(&mut Bits::new(&data));
        assert_eq!(notes.program, Some(23.0));
        assert_eq!(notes.bands.iter().map(|b| b.0).collect::<Vec<_>>(), [403, 1023]);
        assert!((notes.bands[0].1 + 6.0206).abs() < 1e-3 && (notes.bands[1].1 - 3.0103).abs() < 1e-3, "{:?}", notes.bands);
        assert_eq!(notes.whole(true), 0.0);
        assert!((notes.whole(false) + 1.505).abs() < 1e-3);
        notes.read_range(&mut Bits::new(&data[..3]));
        assert_eq!(notes.bands.len(), 2, "en avhuggen ändrar inget");
        (0..=PATIENCE).for_each(|_| notes.next());
        assert_eq!((notes.whole(false), notes.program), (0.0, Some(23.0)));
    }
}
