//! Det sändaren säger om hur starkt ljudet är och hur det ska blandas: DVB:s
//! uppgifter (ETSI TS 101 154, C.5.2) och `dynamic_range_info` i AAC (ISO
//! 14496-3, 4.5.2.7). Den senare är skriven utan tillgång till standarden.
use super::channel::Channel;
use super::filterbank::Sequence;
use super::huffman::Bits;
use crate::audio::layout::Levels;

/// Så många ramar gäller en utjämning som inte upprepas, ungefär en sekund.
const PATIENCE: usize = 50;

#[derive(Default)]
pub struct Notes {
    /// Så många decibel under fullt ligger talet.
    pub program: Option<f32>,
    pub levels: Option<Levels>,
    /// DVB:s utjämning, i decibel, och om den går före den i AAC.
    heavy: Option<f32>,
    prefer_heavy: bool,
    /// Till och med vilken linje av 1024, och hur många decibel.
    bands: Vec<(usize, f32)>,
    /// Kanaler som inte ska jämnas ut, i den ordning de sänds.
    excluded: Vec<bool>,
    age: usize,
}

impl Notes {
    /// En ny ram börjar.
    pub fn next(&mut self) {
        self.age += 1;
        if self.age > PATIENCE {
            self.bands.clear();
        }
    }

    /// Fri data i strömmen (element 4). Bara DVB:s har märket först.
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

    /// `dynamic_range_info`, i ett utfyllnadselement av typ 11.
    pub fn read_range(&mut self, bits: &mut Bits) {
        if bits.flag() {
            bits.skip(8); // Vilket program det gäller. Vi spelar bara ett.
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

    /// Utjämningen för hela ljudet, när den inte kan göras band för band.
    pub fn whole(&self, by_band: bool) -> f32 {
        match self.heavy {
            Some(gain) if self.prefer_heavy || self.bands.is_empty() => gain,
            _ if by_band || self.bands.is_empty() => 0.0,
            _ => self.bands.iter().map(|b| b.1).sum::<f32>() / self.bands.len() as f32,
        }
    }

    /// Utjämningen band för band, före filterbanken. `number` är kanalens i strömmen.
    pub fn shape(&self, number: usize, channel: &mut Channel) {
        let heavy = self.prefer_heavy && self.heavy.is_some();
        if heavy || self.excluded.get(number) == Some(&true) || self.bands.iter().all(|b| b.1 == 0.0) {
            return;
        }
        // Korta fönster har en åttondel så många linjer var.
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
        // Läge 1, mitten -4,5 dB och bakre -6 dB, X = 9 och Y = 5.
        notes.read_data(&[0xbc, 0b1100_0100, 0b0001_0100, 0b1011_1100, 0b0000_0001, 0x95]);
        let levels = notes.levels.unwrap();
        assert_eq!((levels.center, levels.surround), (0.596, 0.5));
        assert!((notes.whole(true) - (48.164 - 54.1854 - 2.007)).abs() < 1e-3, "{}", notes.whole(true));
        // Fel märke, avhuggen, och en utan något nytt.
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
        // Två band, till linje 403 och 1023, talet på -23 dB, -6 dB och +3 dB.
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
