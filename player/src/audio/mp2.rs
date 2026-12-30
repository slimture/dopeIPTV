//! MPEG audio (ISO 11172-3 and 13818-3): the frames for all three layers, and layers 1
//! and 2, the usual ones in older TV. Layer 3 is MP3 and is separate.
//! Written from the standard; the tables are the standard's own.
use super::mp3::{Layer3, Padding};
use super::bits::Bits;
use std::f32::consts::PI;

const BANDS: usize = 32;
pub const FRAME_SAMPLES: usize = 1152;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Format {
    pub rate: u32,
    pub channels: usize,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct Header {
    pub format: Format,
    layer: u8,
    kbps: u32,
    size: usize,
    crc: bool,
    /// MPEG-2 and 2.5, at half the rate or lower.
    pub half_rate: bool,
    /// From this band on the channels share values.
    bound: usize,
    /// Layer 3: mid and side, and one channel with a position.
    pub middle: bool,
    pub intensity: bool,
}

impl Header {
    fn parse(d: &[u8]) -> Option<Self> {
        if d.len() < 4 || d[0] != 0xff || d[1] & 0xe0 != 0xe0 {
            return None;
        }
        let shift = match d[1] >> 3 & 3 {
            3 => 0,
            2 => 1,
            // MPEG 2.5 only exists for layer 3.
            0 if d[1] >> 1 & 3 == 1 => 2,
            _ => return None,
        };
        let layer = 4 - (d[1] >> 1 & 3);
        let half_rate = shift > 0;
        let index = usize::from(d[2] >> 4);
        let kbps = match (layer, half_rate) {
            (1, false) => 32 * index as u32 % 480,
            (1, true) => [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256, 0][index],
            (2, false) => [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 0][index],
            (3, false) => [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0][index],
            (2 | 3, true) => [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0][index],
            _ => return None,
        };
        let rate = [44_100, 48_000, 32_000, 0][usize::from(d[2] >> 2 & 3)] >> shift;
        if kbps == 0 || rate == 0 {
            return None;
        }
        let mode = d[3] >> 6;
        let padding = u32::from(d[2] >> 1 & 1);
        let joint = mode == 1 && layer == 3;
        Some(Self {
            format: Format { rate, channels: if mode == 3 { 1 } else { 2 } },
            layer,
            kbps,
            size: match (layer, half_rate) {
                (1, _) => (12_000 * kbps / rate + padding) * 4,
                (3, true) => 72_000 * kbps / rate + padding,
                _ => 144_000 * kbps / rate + padding,
            } as usize,
            crc: d[1] & 1 == 0,
            half_rate,
            bound: if mode == 1 { 4 * (usize::from(d[3] >> 4 & 3) + 1) } else { BANDS },
            middle: joint && d[3] & 0x20 != 0,
            intensity: joint && d[3] & 0x10 != 0,
        })
    }

    /// Where the content starts.
    pub fn body(&self) -> usize {
        if self.crc { 6 } else { 4 }
    }

    /// Do the frames belong to the same stream?
    fn follows(&self, other: &Self) -> bool {
        (self.format, self.layer) == (other.format, other.layer)
    }

    fn samples(&self) -> usize {
        match (self.layer, self.half_rate) {
            (1, _) => 384,
            (3, true) => 576,
            _ => FRAME_SAMPLES,
        }
    }
}

// Number of steps a value can have, for each choice in the frame's bit allocation.
const LOW: &[u32] = &[0, 3, 7, 15, 31, 63, 127, 255, 511, 1023, 2047, 4095, 8191, 16383, 32767, 65535];
const MID: &[u32] = &[0, 3, 5, 7, 9, 15, 31, 63, 127, 255, 511, 1023, 2047, 4095, 8191, 65535];
const HIGH: &[u32] = &[0, 3, 5, 7, 9, 15, 31, 65535];
const TOP: &[u32] = &[0, 3, 5, 65535];
const SMALL_LOW: &[u32] = &[0, 3, 5, 9, 15, 31, 63, 127, 255, 511, 1023, 2047, 4095, 8191, 16383, 32767];
const SMALL_HIGH: &[u32] = &[0, 3, 5, 9, 15, 31, 63, 127];
const HALF_LOW: &[u32] = &[0, 3, 5, 7, 9, 15, 31, 63, 127, 255, 511, 1023, 2047, 4095, 8191, 16383];
const HALF_TOP: &[u32] = &[0, 3, 5, 9];

fn band_limit(h: &Header) -> usize {
    let each = h.kbps / h.format.channels as u32;
    match h.format.rate {
        _ if h.half_rate => 30,
        32_000 if each <= 48 => 12,
        _ if each <= 48 => 8,
        48_000 => 27,
        _ if each <= 80 => 27,
        _ => 30,
    }
}

fn steps(h: &Header, limit: usize, band: usize) -> &'static [u32] {
    if h.half_rate {
        return match band {
            0..=3 => HALF_LOW,
            4..=10 => SMALL_HIGH,
            _ => HALF_TOP,
        };
    }
    match (limit, band) {
        (8 | 12, 0..=1) => SMALL_LOW,
        (8 | 12, _) => SMALL_HIGH,
        (_, 0..=2) => LOW,
        (_, 3..=10) => MID,
        (_, 11..=22) => HIGH,
        _ => TOP,
    }
}

/// Three values in a row, between -1 and 1.
fn triplet(bits: &mut Bits, steps: u32) -> [f32; 3] {
    let level = |v: u32| (2.0 * v as f32 - (steps - 1) as f32) / steps as f32;
    // The smallest are packed three to a number.
    if let Some(size) = match steps {
        3 => Some(5),
        5 => Some(7),
        9 => Some(10),
        _ => None,
    } {
        let code = bits.take(size);
        return [code % steps, code / steps % steps, code / steps / steps % steps].map(level);
    }
    let size = 32 - steps.leading_zeros();
    [0; 3].map(|_| level(bits.take(size)))
}

/// Half of the window in the standard's table 3-B.3, times 65536.
const HALF_WINDOW: [i32; 257] = [
    0, -1, -1, -1, -1, -1, -1, -2, -2, -2, -2, -3, -3, -4, -4, -5,
    -5, -6, -7, -7, -8, -9, -10, -11, -13, -14, -16, -17, -19, -21, -24, -26,
    -29, -31, -35, -38, -41, -45, -49, -53, -58, -63, -68, -73, -79, -85, -91, -97,
    -104, -111, -117, -125, -132, -139, -147, -154, -161, -169, -176, -183, -190, -196, -202, -208,
    213, 218, 222, 225, 227, 228, 228, 227, 224, 221, 215, 208, 200, 189, 177, 163,
    146, 127, 106, 83, 57, 29, -2, -36, -72, -111, -153, -197, -244, -294, -347, -401,
    -459, -519, -581, -645, -711, -779, -848, -919, -991, -1064, -1137, -1210, -1283, -1356, -1428, -1498,
    -1567, -1634, -1698, -1759, -1817, -1870, -1919, -1962, -2001, -2032, -2057, -2075, -2085, -2087, -2080, -2063,
    2037, 2000, 1952, 1893, 1822, 1739, 1644, 1535, 1414, 1280, 1131, 970, 794, 605, 402, 185,
    -45, -288, -545, -814, -1095, -1388, -1692, -2006, -2330, -2663, -3004, -3351, -3705, -4063, -4425, -4788,
    -5153, -5517, -5879, -6237, -6589, -6935, -7271, -7597, -7910, -8209, -8491, -8755, -8998, -9219, -9416, -9585,
    -9727, -9838, -9916, -9959, -9966, -9935, -9863, -9750, -9592, -9389, -9139, -8840, -8492, -8092, -7640, -7134,
    6574, 5959, 5288, 4561, 3776, 2935, 2037, 1082, 70, -998, -2122, -3300, -4533, -5818, -7154, -8540,
    -9975, -11455, -12980, -14548, -16155, -17799, -19478, -21189, -22929, -24694, -26482, -28289, -30112, -31947, -33791, -35640,
    -37489, -39336, -41176, -43006, -44821, -46617, -48390, -50137, -51853, -53534, -55178, -56778, -58333, -59838, -61289, -62684,
    -64019, -65290, -66494, -67629, -68692, -69679, -70590, -71420, -72169, -72835, -73415, -73908, -74313, -74630, -74856, -74992,
    75038,
];

/// Turns 32 frequency bands into audio.
struct Synthesis {
    window: [f32; 512],
    cosines: Vec<[f32; BANDS]>,
    history: [[f32; 1024]; 2],
    /// Where the newest row of 64 is in `history`.
    head: [usize; 2],
}

impl Synthesis {
    fn new() -> Self {
        let window = std::array::from_fn(|i| {
            let v = HALF_WINDOW[i.min(512 - i)] as f32 / 65536.0;
            if i > 256 && i % 64 != 0 { -v } else { v }
        });
        let cosines = (0..64)
            .map(|i| std::array::from_fn(|k| (((16 + i) * (2 * k + 1) % 128) as f32 * PI / 64.0).cos()))
            .collect();
        Self { window, cosines, history: [[0.0; 1024]; 2], head: [0; 2] }
    }

    fn clear(&mut self) {
        self.history = [[0.0; 1024]; 2];
    }

    fn run(&mut self, channel: usize, bands: &[f32; BANDS], mut out: impl FnMut(usize, f32)) {
        self.head[channel] = (self.head[channel] + 1024 - 64) % 1024;
        let head = self.head[channel];
        let history = &mut self.history[channel];
        for (slot, row) in history[head..head + 64].iter_mut().zip(&self.cosines) {
            *slot = row.iter().zip(bands).map(|(c, b)| c * b).sum();
        }
        for j in 0..BANDS {
            let mut sum = 0.0;
            for i in 0..8 {
                sum += history[(head + 128 * i + j) % 1024] * self.window[64 * i + j];
                sum += history[(head + 128 * i + 96 + j) % 1024] * self.window[64 * i + 32 + j];
            }
            out(j, sum);
        }
    }
}

pub struct Decoder {
    buffer: Vec<u8>,
    /// The frame before, when we know where the next one starts.
    last: Option<Header>,
    synthesis: Synthesis,
    layer3: Layer3,
    pub frames: u64,
    /// Where in everything fed in the latest frame started.
    pub position: u64,
    taken: u64,
    /// Bytes that were not a whole frame.
    pub skipped: u64,
    /// Frames that became silence: broken, or in MP3 what came before is missing.
    pub damaged: u64,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

impl Decoder {
    pub fn new() -> Self {
        Self {
            buffer: Vec::new(),
            last: None,
            synthesis: Synthesis::new(),
            layer3: Layer3::new(),
            frames: 0,
            position: 0,
            taken: 0,
            skipped: 0,
            damaged: 0,
        }
    }

    /// The silence at the start and the end, if the MP3 encoder has written it.
    pub fn padding(&self) -> Option<Padding> {
        self.layer3.padding
    }

    /// Something was lost: start over at the next whole frame.
    pub fn reset(&mut self) {
        self.skipped += self.buffer.len() as u64;
        self.taken += self.buffer.len() as u64;
        self.buffer.clear();
        self.last = None;
        self.synthesis.clear();
        self.layer3.reset();
    }

    pub fn push(&mut self, data: &[u8]) {
        self.buffer.extend_from_slice(data);
    }

    /// The next frame, with the channels interleaved. `end` when nothing more is coming.
    pub fn next_frame(&mut self, end: bool) -> Option<(Format, Vec<f32>)> {
        loop {
            let (header, frame, whole) = self.next_data(end)?;
            let first = self.last.replace(header).is_none();
            if header.layer == 3 && first && self.layer3.note(&header, &frame) {
                continue;
            }
            self.frames += 1;
            let pcm = match header.layer {
                1 | 2 if !whole => {
                    self.damaged += 1;
                    self.synthesis.clear();
                    vec![0.0; header.samples() * header.format.channels]
                }
                1 => self.layer1(&header, &frame),
                2 => self.layer2(&header, &frame),
                _ => self.layer3(&header, &frame),
            };
            return Some((header.format, pcm));
        }
    }

    /// The next frame, and whether what has already come after it is right. Otherwise
    /// the frame is cut off and the rest of it is something else.
    fn next_data(&mut self, end: bool) -> Option<(Header, Vec<u8>, bool)> {
        let mut at = 0;
        let mut found = None;
        while at + 4 <= self.buffer.len() {
            let Some(header) = Header::parse(&self.buffer[at..]) else {
                at += 1;
                continue;
            };
            let next = at + header.size;
            if next > self.buffer.len() {
                if end {
                    at += 1;
                    continue;
                }
                break;
            }
            // Without sync one header is not enough: the next frame must follow directly.
            if !self.last.is_some_and(|last| header.follows(&last)) {
                match self.buffer.get(next..next + 4) {
                    Some(d) if Header::parse(d).is_some_and(|h| h.follows(&header)) => {}
                    None if end && next == self.buffer.len() => {}
                    None if !end => break,
                    _ => {
                        at += 1;
                        continue;
                    }
                }
            }
            found = Some((header, next));
            break;
        }
        self.skipped += at as u64;
        let Some((header, next)) = found else {
            self.buffer.drain(..at);
            self.taken += at as u64;
            return None;
        };
        let whole = self.buffer.get(next..next + 4).is_none_or(|d| Header::parse(d).is_some());
        let frame: Vec<u8> = self.buffer.drain(..next).skip(at).collect();
        self.position = self.taken + at as u64;
        self.taken += next as u64;
        Some((header, frame, whole))
    }

    fn layer3(&mut self, h: &Header, frame: &[u8]) -> Vec<f32> {
        let channels = h.format.channels;
        let mut pcm = vec![0.0; h.samples() * channels];
        let Self { synthesis, layer3, .. } = self;
        let whole = layer3.decode(h, frame, |ch, slot, bands| {
            synthesis.run(ch, bands, |j, v| pcm[(slot * BANDS + j) * channels + ch] = v);
        });
        self.damaged += u64::from(!whole);
        pcm
    }

    fn layer1(&mut self, h: &Header, frame: &[u8]) -> Vec<f32> {
        let channels = h.format.channels;
        let mut pcm = vec![0.0; h.samples() * channels];
        let mut bits = Bits::new(frame);
        bits.at = 8 * h.body();
        let mut sizes = [[0u32; BANDS]; 2];
        for band in 0..BANDS {
            for ch in 0..channels {
                sizes[ch][band] = if ch == 1 && band >= h.bound { sizes[0][band] } else { bits.take(4) };
            }
        }
        let mut scales = [[0.0f32; BANDS]; 2];
        for band in 0..BANDS {
            for ch in 0..channels {
                if sizes[ch][band] != 0 {
                    scales[ch][band] = 2f32.powf(1.0 - bits.take(6) as f32 / 3.0);
                }
            }
        }
        for slot in 0..12 {
            let mut values = [[0.0f32; BANDS]; 2];
            for band in 0..BANDS {
                let mut shared = 0.0;
                for ch in 0..channels {
                    let size = sizes[ch][band];
                    if size == 0 {
                        continue;
                    }
                    if ch == 0 || band < h.bound {
                        let steps = (1u32 << (size + 1)) - 1;
                        shared = (2.0 * bits.take(size + 1) as f32 - (steps - 1) as f32) / steps as f32;
                    }
                    values[ch][band] = shared * scales[ch][band];
                }
            }
            if bits.overrun() {
                self.damaged += 1;
                break;
            }
            for (ch, bands) in values.iter().enumerate().take(channels) {
                self.synthesis.run(ch, bands, |j, v| pcm[(slot * BANDS + j) * channels + ch] = v);
            }
        }
        pcm
    }

    fn layer2(&mut self, h: &Header, frame: &[u8]) -> Vec<f32> {
        let channels = h.format.channels;
        let mut pcm = vec![0.0; FRAME_SAMPLES * channels];
        let limit = band_limit(h);
        let bound = h.bound.min(limit);
        let mut bits = Bits::new(frame);
        bits.at = 8 * h.body();

        let mut levels = [[0u32; BANDS]; 2];
        for band in 0..limit {
            let choices = steps(h, limit, band);
            let size = choices.len().trailing_zeros();
            for ch in 0..channels {
                levels[ch][band] = if ch == 1 && band >= bound {
                    levels[0][band]
                } else {
                    choices[bits.take(size) as usize]
                };
            }
        }
        let mut sharing = [[0u32; BANDS]; 2];
        for band in 0..limit {
            for ch in 0..channels {
                if levels[ch][band] != 0 {
                    sharing[ch][band] = bits.take(2);
                }
            }
        }
        let mut scales = [[[0.0f32; 3]; BANDS]; 2];
        for band in 0..limit {
            for ch in 0..channels {
                if levels[ch][band] == 0 {
                    continue;
                }
                let mut read = || 2f32.powf(1.0 - bits.take(6) as f32 / 3.0);
                let a = read();
                scales[ch][band] = match sharing[ch][band] {
                    0 => [a, read(), read()],
                    1 => [a, a, read()],
                    2 => [a; 3],
                    _ => {
                        let b = read();
                        [a, b, b]
                    }
                };
            }
        }

        for granule in 0..12 {
            let mut values = [[[0.0f32; BANDS]; 3]; 2];
            for band in 0..limit {
                let mut shared = [0.0; 3];
                for ch in 0..channels {
                    if levels[ch][band] == 0 {
                        continue;
                    }
                    if ch == 0 || band < bound {
                        shared = triplet(&mut bits, levels[ch][band]);
                    }
                    for (row, value) in values[ch].iter_mut().zip(shared) {
                        row[band] = value * scales[ch][band][granule / 4];
                    }
                }
            }
            if bits.overrun() {
                self.damaged += 1;
                break; // Broken frame: silence instead of garbage.
            }
            for (ch, rows) in values.iter().enumerate().take(channels) {
                for (part, bands) in rows.iter().enumerate() {
                    let base = (granule * 3 + part) * BANDS;
                    self.synthesis.run(ch, bands, |j, v| pcm[(base + j) * channels + ch] = v);
                }
            }
        }
        pcm
    }
}
