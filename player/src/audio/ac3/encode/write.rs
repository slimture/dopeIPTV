//! The fields in a frame, in the order the standard has them: 4.3 for AC-3 and E.1.2 for
//! E-AC-3. The values are written last in each block.
use super::super::header::{KBPS, crc};
use super::super::tables::FRAME_STRATEGY;
use super::couple::{Coupling, joined, pairs};
use super::envelope::Envelope;
use super::values::Block;
use super::{BLOCKS, CPL, LFE, Shape};

/// The most significant bits first.
#[derive(Default)]
pub struct Writer {
    data: Vec<u8>,
    hold: u64,
    held: u32,
}

impl Writer {
    /// At most 32 bits.
    pub fn put(&mut self, value: u32, count: u32) {
        self.hold = self.hold << count | u64::from(value);
        self.held += count;
        while self.held >= 8 {
            self.held -= 8;
            self.data.push((self.hold >> self.held) as u8);
        }
    }

    fn flag(&mut self, on: bool) {
        self.put(on.into(), 1);
    }

    pub fn len(&self) -> usize {
        self.data.len() * 8 + self.held as usize
    }

    fn finish(mut self, size: usize) -> Vec<u8> {
        self.put(0, (8 - self.held) % 8);
        self.data.resize(size, 0);
        self.data
    }
}

/// Everything about a frame except the values.
pub struct Frame<'a> {
    pub shape: Shape,
    pub enhanced: bool,
    /// In bytes, and the code for it in AC-3.
    pub size: usize,
    pub size_code: usize,
    pub rate_code: usize,
    pub dialogue: u8,
    pub short: [[bool; BLOCKS]; 5],
    pub dither: [[bool; BLOCKS]; 5],
    pub coupling: Option<&'a Coupling>,
    /// The highest tone reaches this far, as the stream states it.
    pub width: usize,
    pub rematrix: [bool; 4],
    pub envelopes: [Envelope; 7],
    pub model: [u8; 5],
    pub fast_gain: u8,
    pub leak: (u8, u8),
    /// Between 0 and 1023.
    pub snr: usize,
    /// This many bytes in each block are only padding.
    pub fill: [usize; BLOCKS],
}

/// The bit rates that AC-3 can have, in bits per second.
pub fn nearest(bitrate: u32) -> (usize, u32) {
    let (n, kbps) = KBPS.iter().enumerate().min_by_key(|(_, k)| (*k * 1000).abs_diff(bitrate)).unwrap_or((0, &32));
    (2 * n, kbps * 1000)
}

impl Frame<'_> {
    fn full(&self) -> usize {
        self.shape.full
    }

    /// The coupling channel, the ordinary ones and the bass: the order for almost all fields.
    fn active(&self) -> impl Iterator<Item = usize> {
        self.coupling.map(|_| CPL).into_iter().chain(0..self.full()).chain(self.shape.lfe.then_some(LFE))
    }

    fn is_coupled(&self, c: usize) -> bool {
        self.coupling.is_some_and(|k| c < 5 && k.members[c])
    }

    /// The whole frame, and where each block ended. Without values only the rest is written.
    pub fn write(&self, values: Option<&[Block]>) -> (Vec<u8>, [usize; BLOCKS]) {
        let mut w = Writer::default();
        w.put(0x0b77, 16);
        if self.enhanced { self.enhanced_head(&mut w) } else { self.head(&mut w) }
        let mut ends = [0; BLOCKS];
        for (n, end) in ends.iter_mut().enumerate() {
            self.block(&mut w, n);
            if let Some(values) = values {
                values[n].write(&mut w);
            }
            *end = w.len();
        }
        let mut data = w.finish(self.size);
        seal(&mut data, self.enhanced);
        (data, ends)
    }

    fn head(&self, w: &mut Writer) {
        let mode = self.shape.mode;
        w.put(0, 16);
        w.put(self.rate_code as u32, 2);
        w.put(self.size_code as u32, 6);
        w.put(8, 5);
        w.put(0, 3);
        w.put(mode.into(), 3);
        // Center and sides 3 dB weaker in stereo.
        if mode & 1 == 1 && mode != 1 {
            w.put(0, 2);
        }
        if mode & 4 != 0 {
            w.put(0, 2);
        }
        if mode == 2 {
            w.put(0, 2);
        }
        w.flag(self.shape.lfe);
        w.put(self.dialogue.into(), 5);
        // Nothing about compression, language and room, but the original.
        w.put(0b00001, 5);
        w.put(0, 3);
    }

    fn enhanced_head(&self, w: &mut Writer) {
        let mode = self.shape.mode;
        let (center, sides) = (mode & 1 == 1 && mode > 2, mode & 4 != 0);
        w.put(0, 2 + 3);
        w.put(self.size as u32 / 2 - 1, 11);
        w.put(self.rate_code as u32, 2);
        w.put(3, 2);
        w.put(mode.into(), 3);
        w.flag(self.shape.lfe);
        w.put(16, 5);
        w.put(self.dialogue.into(), 5);
        w.flag(false);
        // The same levels in stereo as in AC-3. Otherwise others apply.
        w.flag(mode > 2);
        if mode > 2 {
            w.put(0, 2);
            if center {
                w.put(4 << 3 | 4, 6);
            }
            if sides {
                w.put(4 << 3 | 4, 6);
            }
            if self.shape.lfe {
                w.flag(false);
            }
            w.put(0, 2 + 2 + 1);
        }
        w.put(0, 2);
        // audfrm: strategies for each block, one quality for the whole frame.
        w.put(0b10, 2);
        w.put(0, 2);
        w.flag(false);
        w.put(0b1111, 4);
        w.flag(false);
        w.flag(self.fill != [0; BLOCKS]);
        w.flag(false);
        if mode > 1 {
            w.flag(self.coupling.is_some());
            w.put(0, 5);
        }
        for block in 0..BLOCKS {
            for c in self.active().filter(|&c| c != LFE) {
                w.put(self.strategy(c, block).into(), 2);
            }
        }
        if self.shape.lfe {
            (0..BLOCKS).for_each(|block| w.put(self.strategy(LFE, block).into(), 1));
        }
        // The strategy that is closest, for anyone converting to AC-3.
        for c in 0..self.full() {
            let same = |row: &[u8; BLOCKS]| (0..BLOCKS).all(|b| (row[b] > 0) == (self.strategy(c, b) > 0));
            w.put(FRAME_STRATEGY.iter().position(same).unwrap_or(0) as u32, 5);
        }
        w.put(self.snr as u32, 10);
        w.flag(false);
    }

    fn strategy(&self, c: usize, block: usize) -> u8 {
        self.envelopes[c].starting(block).map_or(0, |s| s.strategy)
    }

    fn block(&self, w: &mut Writer, block: usize) {
        let (full, mode, first) = (self.full(), self.shape.mode, block == 0);
        (0..full).for_each(|c| w.flag(self.short[c][block]));
        (0..full).for_each(|c| w.flag(self.dither[c][block]));
        w.flag(false);
        if self.enhanced {
            // No spectral extension.
            w.flag(false);
        }
        self.write_coupling(w, block);
        if mode == 2 {
            if !(self.enhanced && first) {
                w.flag(first);
            }
            if first {
                self.rematrix[..pairs(self.coupling.map(|k| k.subs.0))].iter().for_each(|&on| w.flag(on));
            }
        }
        if !self.enhanced {
            self.active().for_each(|c| w.put(self.strategy(c, block).into(), if c == LFE { 1 } else { 2 }));
        }
        for c in 0..full {
            if self.strategy(c, block) > 0 && !self.is_coupled(c) {
                w.put(self.width as u32, 6);
            }
        }
        for c in self.active() {
            let Some(set) = self.envelopes[c].starting(block) else { continue };
            w.put(set.absolute.into(), 4);
            set.groups.iter().for_each(|&g| w.put(g.into(), 7));
            if c < LFE {
                w.put(0, 2);
            }
        }
        w.flag(first);
        if first {
            self.model.iter().zip([2, 2, 2, 2, 3]).for_each(|(&code, size)| w.put(code.into(), size));
        }
        if !self.enhanced {
            w.flag(first);
            if first {
                w.put(self.snr as u32 >> 4, 6);
                for _ in self.active() {
                    w.put(self.snr as u32 & 15, 4);
                    w.put(self.fast_gain.into(), 3);
                }
            }
        } else {
            // Unless stated, the standard's own value applies again.
            w.flag(true);
            self.active().for_each(|_| w.put(self.fast_gain.into(), 3));
            w.flag(false);
        }
        if self.coupling.is_some() {
            if !(self.enhanced && first) {
                w.flag(first);
            }
            if first {
                w.put(self.leak.0.into(), 3);
                w.put(self.leak.1.into(), 3);
            }
        }
        if !self.enhanced {
            w.flag(false);
        }
        let fill = self.fill[block];
        if !self.enhanced || self.fill != [0; BLOCKS] {
            w.flag(fill > 0);
            if fill > 0 {
                w.put(fill as u32, 9);
                (0..fill).for_each(|_| w.put(0, 8));
            }
        }
    }

    fn write_coupling(&self, w: &mut Writer, block: usize) {
        let (mode, first) = (self.shape.mode, block == 0);
        if !self.enhanced {
            w.flag(first);
            if first {
                w.flag(self.coupling.is_some());
            }
        }
        let Some(k) = self.coupling else { return };
        if first {
            if self.enhanced {
                w.flag(false);
            }
            if !(self.enhanced && mode == 2) {
                (0..self.full()).for_each(|c| w.flag(k.members[c]));
            }
            if mode == 2 {
                w.flag(true);
            }
            w.put(k.subs.0 as u32, 4);
            w.put(k.subs.1 as u32 - 3, 4);
            if self.enhanced {
                w.flag(true);
            }
            (k.subs.0 + 1..k.subs.1).for_each(|sub| w.flag(joined(sub)));
        }
        let mut news = false;
        for c in (0..self.full()).filter(|&c| k.members[c]) {
            let gains = &k.gains[block][c];
            if !(self.enhanced && first) {
                w.flag(gains.is_some());
            }
            if let Some(gains) = gains {
                news = true;
                w.put(gains.master.into(), 2);
                gains.parts.iter().for_each(|&(place, rest)| w.put(u32::from(place) << 4 | u32::from(rest), 8));
            }
        }
        if mode == 2 && news {
            k.phases.iter().for_each(|&on| w.flag(on));
        }
    }
}

/// Bits last in the frame: no extra data, one bit to flip, and the checksum.
pub const TAIL: usize = 18;

/// The first checksum in AC-3 covers this many bytes (6.10.1).
pub fn front(size: usize) -> usize {
    let words = size / 2;
    2 * ((words >> 1) + (words >> 3))
}

/// Writes the checksums.
fn seal(data: &mut [u8], enhanced: bool) {
    if !enhanced {
        // The first one is before what it covers, so it is computed backwards.
        let end = front(data.len());
        let mut sum = u32::from(crc(&data[4..end]));
        for _ in 0..16 + 8 * (end - 4) {
            sum = if sum & 1 == 1 { (sum ^ 0x18005) >> 1 } else { sum >> 1 };
        }
        data[2..4].copy_from_slice(&(sum as u16).to_be_bytes());
    }
    let end = data.len() - 2;
    let mut sum = crc(&data[2..end]);
    if sum == 0x0b77 {
        // It must not look like the start of the next frame.
        data[end - 1] ^= 1;
        sum = crc(&data[2..end]);
    }
    data[end..].copy_from_slice(&sum.to_be_bytes());
}
