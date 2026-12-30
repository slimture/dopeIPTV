//! How the frame's bits are divided between the bands (RFC 6716, section 4.3.3). Must be
//! exactly as in the encoder, otherwise the rest of the frame is read wrong.
use super::celt_tables::*;
use super::range::Range;

const BANDS: usize = 21;

pub struct Allocation {
    /// Eighths of a bit for the shape.
    pub shape: [i32; BANDS],
    /// Bits for the energy, per channel.
    pub fine: [i32; BANDS],
    /// Bands that have to wait when bits are left over at the end.
    pub later: [bool; BANDS],
    /// The bands from here on have no shape.
    pub coded: usize,
    pub intensity: usize,
    pub separate: bool,
    pub balance: i32,
}

pub fn read(
    range: &mut Range, start: usize, end: usize, channels: usize, log: usize, spread_blocks: bool,
) -> (Allocation, bool) {
    let wide = channels as i32;
    let width = |band: usize| (EDGES[band + 1] - EDGES[band]) as i32;
    let size = |band: usize| wide * (width(band) << log);
    let caps: [i32; BANDS] = std::array::from_fn(|band| {
        let cap = CAPS[BANDS * (2 * log + channels - 1) + band] as i32;
        (cap + 64) * size(band) >> 2
    });

    // Extra for individual bands.
    let mut boosts = [0; BANDS];
    let (mut total, mut first_cost) = (range.total() * 8, 6);
    for band in start..end {
        let quantum = (8 * size(band)).min(size(band).max(48));
        let mut cost = first_cost;
        while range.used_eighths() + cost * 8 < total && boosts[band] < caps[band] {
            if !range.flag(cost as u32) {
                break;
            }
            boosts[band] += quantum;
            total -= quantum;
            cost = 1;
        }
        if boosts[band] > 0 {
            first_cost = (first_cost - 1).max(2);
        }
    }
    let mut tilt = 5;
    if range.used_eighths() + 48 <= total {
        tilt = range.symbol_of(&[2, 2, 5, 10, 22, 46, 22, 10, 5, 2, 2], 128) as i32;
    }

    let mut total = range.total() * 8 - range.used_eighths() - 1;
    let repair = spread_blocks && log > 1 && total >= (log as i32 + 2) * 8;
    if repair {
        total -= 8;
    }
    let mut total = total.max(0);
    let mut take = |want: i32| {
        let taken = if total >= want { want } else { 0 };
        total -= taken;
        taken
    };
    let skip_bit = take(8);
    let (mut intensity_bits, mut separate_bit) = (0, 0);
    if channels == 2 {
        intensity_bits = take(BAND_COUNT_LOG[end - start]);
        separate_bit = take(8);
    }

    let least: [i32; BANDS] = std::array::from_fn(|band| (wide * 8).max((3 * (width(band) << log) << 3) >> 4));
    let tilts: [i32; BANDS] = std::array::from_fn(|band| {
        let ahead = end as i32 - band as i32 - 1;
        let tilt = (wide * width(band) * (tilt - 5 - log as i32) * ahead * (1 << (log + 3))) >> 6;
        if width(band) << log == 1 { tilt - wide * 8 } else { tilt }
    });
    // What the quality in the table gives, without extra.
    let table = |quality: usize, band: usize| {
        let bits = if quality < 11 { (size(band) * ALLOCATION[band][quality]) >> 2 } else { caps[band] };
        if bits > 0 { (bits + tilts[band]).max(0) } else { bits }
    };
    let floor = wide * 8;
    // What is used when bands below their minimum only get a floor.
    let sum = |bits: &dyn Fn(usize) -> i32| {
        let (mut sum, mut above) = (0, false);
        for band in (start..end).rev() {
            let bits = bits(band);
            above |= bits >= least[band];
            if above {
                sum += bits.min(caps[band]);
            } else if bits >= floor {
                sum += floor;
            }
        }
        sum
    };
    let (mut low, mut high) = (1, 10);
    while low <= high {
        let middle = (low + high) / 2;
        if sum(&|band| table(middle, band) + boosts[band]) > total {
            high = middle - 1;
        } else {
            low = middle + 1;
        }
    }
    let (upper, lower) = (low, low - 1);
    let mut never_skip = start;
    let mut base = [0; BANDS];
    let mut step = [0; BANDS];
    for band in start..end {
        base[band] = table(lower, band) + if lower > 0 { boosts[band] } else { 0 };
        step[band] = (table(upper, band) + boosts[band] - base[band]).max(0);
        if boosts[band] > 0 {
            never_skip = band;
        }
    }
    let between = |part: i32, band: usize| base[band] + (part * step[band] >> 6);
    let (mut low, mut high) = (0, 64);
    for _ in 0..6 {
        let middle = (low + high) / 2;
        if sum(&|band| between(middle, band)) > total { high = middle } else { low = middle }
    }
    let mut bits = [0; BANDS];
    let (mut spent, mut above) = (0, false);
    for band in (start..end).rev() {
        let want = between(low, band);
        above |= want >= least[band];
        let given = if above {
            want
        } else if want >= floor {
            floor
        } else {
            0
        };
        bits[band] = given.min(caps[band]);
        spent += bits[band];
    }

    // The highest bands can be skipped, one at a time.
    let mut coded = end;
    loop {
        let band = coded - 1;
        if band <= never_skip {
            total += skip_bit;
            break;
        }
        let left = total - spent;
        let share = left / (EDGES[coded] - EDGES[start]) as i32;
        let left = left - (EDGES[coded] - EDGES[start]) as i32 * share;
        let rest = (left - (EDGES[band] - EDGES[start]) as i32).max(0);
        let mut has = bits[band] + share * width(band) + rest;
        if has >= least[band].max(floor + 8) {
            if range.flag(1) {
                break;
            }
            spent += 8;
            has -= 8;
        }
        spent -= bits[band] + intensity_bits;
        if intensity_bits > 0 {
            intensity_bits = BAND_COUNT_LOG[band - start];
        }
        spent += intensity_bits;
        bits[band] = if has >= floor { floor } else { 0 };
        spent += bits[band];
        coded = band;
    }
    let intensity =
        if intensity_bits > 0 { start + range.uniform((coded + 1 - start) as u32) as usize } else { 0 };
    if intensity <= start {
        total += separate_bit;
        separate_bit = 0;
    }
    let separate = separate_bit > 0 && range.flag(1);

    let left = total - spent;
    let share = left / (EDGES[coded] - EDGES[start]) as i32;
    let mut left = left - (EDGES[coded] - EDGES[start]) as i32 * share;
    for band in start..coded {
        let more = left.min(width(band));
        bits[band] += share * width(band) + more;
        left -= more;
    }

    let mut out = Allocation {
        shape: [0; BANDS],
        fine: [0; BANDS],
        later: [false; BANDS],
        coded,
        intensity,
        separate,
        balance: 0,
    };
    for band in start..coded {
        let n = width(band) << log;
        let has = bits[band] + out.balance;
        let (shape, mut fine, mut later, mut excess);
        if n > 1 {
            excess = (has - caps[band]).max(0);
            let available = has - excess;
            let joint = channels == 2 && n > 2 && !separate && band < intensity;
            let numbers = wide * n + joint as i32;
            let logs = numbers * (WIDTH_LOG[band] + log as i32 * 8);
            let mut offset = (logs >> 1) - numbers * 21;
            if n == 2 {
                offset += numbers * 8 >> 2;
            }
            if available + offset < numbers * 16 {
                offset += logs >> 2;
            } else if available + offset < numbers * 24 {
                offset += logs >> 3;
            }
            fine = ((available + offset + numbers * 4) / (numbers * 8)).max(0);
            if wide * fine > available >> 3 {
                fine = available >> (channels - 1) >> 3;
            }
            fine = fine.min(8);
            later = fine * numbers * 8 >= available + offset;
            shape = available - wide * fine * 8;
        } else {
            excess = (has - wide * 8).max(0);
            shape = has - excess;
            fine = 0;
            later = true;
        }
        if excess > 0 {
            let extra = (excess >> (channels + 2)).min(8 - fine);
            fine += extra;
            later = extra * wide * 8 >= excess - out.balance;
            excess -= extra * wide * 8;
        }
        out.balance = excess;
        (out.shape[band], out.fine[band], out.later[band]) = (shape, fine, later);
    }
    for band in coded..end {
        out.fine[band] = bits[band] >> (channels - 1) >> 3;
        out.later[band] = out.fine[band] < 1;
    }
    (out, repair)
}
