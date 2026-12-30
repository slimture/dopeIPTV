//! The bit allocation (6.2): the decoder computes the same answer as the encoder.
use super::tables::{BAND_START, BAP, HEARING, HEBAP, LOG_ADD};

#[derive(Clone, Copy, Default)]
pub struct Params {
    pub slow_decay: i32,
    pub fast_decay: i32,
    pub slow_gain: i32,
    pub knee: i32,
    pub floor: i32,
}

impl Params {
    pub fn new(codes: [u32; 5]) -> Self {
        let [slow_decay, fast_decay, slow_gain, knee, floor] = codes.map(|c| c as usize);
        Self {
            slow_decay: [0x0f, 0x11, 0x13, 0x15][slow_decay],
            fast_decay: [0x3f, 0x53, 0x67, 0x7b][fast_decay],
            slow_gain: [0x540, 0x4d8, 0x478, 0x410][slow_gain],
            knee: [0, 0x700, 0x900, 0xb00][knee],
            floor: [0x2f0, 0x2b0, 0x270, 0x230, 0x1f0, 0x170, 0xf0, -0x800][floor],
        }
    }
}

/// The encoder's change of the threshold: band, length and how much.
#[derive(Clone, Copy, Default)]
pub struct Delta {
    pub segments: [(usize, usize, i32); 8],
    pub count: usize,
}

pub struct Request<'a> {
    pub exponents: &'a [u8; 256],
    pub start: usize,
    pub end: usize,
    /// The rate: 0 is 48 kHz, 1 is 44.1 and 2 is 32.
    pub rate: usize,
    pub params: Params,
    pub fast_gain: i32,
    /// Only for the coupling channel, which starts in the middle of the spectrum.
    pub leak: Option<(i32, i32)>,
    pub delta: &'a Delta,
}

/// How strong each value is, and how much noise each band tolerates.
pub struct Levels {
    start: usize,
    end: usize,
    floor: i32,
    pub psd: [i32; 256],
    pub mask: [i32; 50],
}

impl Levels {
    /// Each of the bands with its values, and the level that the noise may have in it.
    pub fn bands(&self, snr_offset: i32) -> impl Iterator<Item = (std::ops::Range<usize>, i32)> {
        (band_of(self.start)..band_of(self.end - 1) + 1).map(move |band| {
            let level = ((self.mask[band] - snr_offset - self.floor).max(0) & 0x1fe0) + self.floor;
            (BAND_START[band].max(self.start)..BAND_START[band + 1].min(self.end), level)
        })
    }

    pub fn spend(&self, snr_offset: i32, hybrid: bool, bap: &mut [u8; 256]) {
        let table = if hybrid { &HEBAP } else { &BAP };
        for (bins, level) in self.bands(snr_offset) {
            for bin in bins {
                bap[bin] = table[place(self.psd[bin], level)];
            }
        }
    }
}

/// The position in the table of how precisely a value is to be stored.
pub fn place(psd: i32, level: i32) -> usize {
    ((psd - level) >> 5).clamp(0, 63) as usize
}

pub fn band_of(bin: usize) -> usize {
    BAND_START.partition_point(|&s| s <= bin) - 1
}

fn low_compensation(a: i32, now: i32, next: i32, band: usize) -> i32 {
    if band >= 20 {
        (a - 128).max(0)
    } else if now + 256 == next {
        if band < 7 { 384 } else { 320 }
    } else if now > next {
        (a - 64).max(0)
    } else {
        a
    }
}

pub fn levels(r: &Request) -> Levels {
    let p = &r.params;
    let mut psd = [0i32; 256];
    for bin in r.start..r.end {
        psd[bin] = 3072 - (i32::from(r.exponents[bin]) << 7);
    }

    let (first, last) = (band_of(r.start), band_of(r.end - 1) + 1);
    let range = |band: usize| BAND_START[band].max(r.start)..BAND_START[band + 1].min(r.end);
    let mut power = [0i32; 51];
    for band in first..last {
        let bins = range(band);
        power[band] = psd[bins.start + 1..bins.end].iter().fold(psd[bins.start], |a, &b| {
            a.max(b) + LOG_ADD[((a - b).unsigned_abs() as usize >> 1).min(255)]
        });
    }

    let mut excite = [0i32; 50];
    let (mut fast, mut slow) = r.leak.unwrap_or((0, 0));
    let mut begin = first;
    if first == 0 {
        // The last band in the bass channel has nothing after it to compare with.
        let has_next = |band: usize| last != 7 || band != 6;
        let mut low = 0;
        for band in 0..2 {
            low = low_compensation(low, power[band], power[band + 1], band);
            excite[band] = power[band] - r.fast_gain - low;
        }
        begin = 7;
        for band in 2..7 {
            if has_next(band) {
                low = low_compensation(low, power[band], power[band + 1], band);
            }
            fast = power[band] - r.fast_gain;
            slow = power[band] - p.slow_gain;
            excite[band] = fast - low;
            if has_next(band) && power[band] <= power[band + 1] {
                begin = band + 1;
                break;
            }
        }
        for band in begin..last.min(22) {
            if has_next(band) {
                low = low_compensation(low, power[band], power[band + 1], band);
            }
            fast = (fast - p.fast_decay).max(power[band] - r.fast_gain);
            slow = (slow - p.slow_decay).max(power[band] - p.slow_gain);
            excite[band] = (fast - low).max(slow);
        }
        begin = 22;
    }
    for band in begin..last {
        fast = (fast - p.fast_decay).max(power[band] - r.fast_gain);
        slow = (slow - p.slow_decay).max(power[band] - p.slow_gain);
        excite[band] = fast.max(slow);
    }

    let mut mask = [0i32; 50];
    for band in first..last {
        let raised = excite[band] + ((p.knee - power[band]).max(0) >> 2);
        mask[band] = raised.max(HEARING[r.rate][band]);
    }
    for &(band, length, change) in &r.delta.segments[..r.delta.count] {
        mask[band..band + length].iter_mut().for_each(|m| *m += change);
    }

    Levels { start: r.start, end: r.end, floor: p.floor, psd, mask }
}
