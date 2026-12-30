//! How SBR divides the high frequencies, computed from the header in the stream.
use super::Broken;
use super::huffman::Bits;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Header {
    pub coarse: bool,
    start: u32,
    stop: u32,
    cross: u32,
    scale: u32,
    alter: bool,
    noise: u32,
    limiter_bands: u32,
    pub limiter_gain: usize,
    pub interpolate: bool,
    pub smooth: bool,
}

impl Header {
    pub fn read(bits: &mut Bits) -> Self {
        let coarse = bits.flag();
        let (start, stop, cross) = (bits.take(4), bits.take(4), bits.take(3));
        bits.skip(2);
        let (first, second) = (bits.flag(), bits.flag());
        let (scale, alter, noise) = if first { (bits.take(2), bits.flag(), bits.take(2)) } else { (2, true, 2) };
        let (limiter_bands, limiter_gain, interpolate, sharp) =
            if second { (bits.take(2), bits.take(2) as usize, bits.flag(), bits.flag()) } else { (2, 2, true, true) };
        Self { coarse, start, stop, cross, scale, alter, noise, limiter_bands, limiter_gain, interpolate, smooth: !sharp }
    }

    /// What gives another division, so that everything starts over.
    pub fn same_bands(&self, other: &Self) -> bool {
        let key = |h: &Self| (h.start, h.stop, h.cross, h.scale, h.alter, h.noise);
        key(self) == key(other)
    }
}

/// A piece of the low frequencies that is copied up.
#[derive(Debug, Clone, Copy)]
pub struct Patch {
    pub from: usize,
    pub count: usize,
}

#[derive(Debug, Clone)]
pub struct Bands {
    /// The borders of coarse and fine bands.
    pub edges: [Vec<usize>; 2],
    pub noise: Vec<usize>,
    pub patches: Vec<Patch>,
    /// Counted from the first band.
    pub limiter: Vec<usize>,
}

fn round(value: f64) -> usize {
    (value + 0.5) as usize
}

/// Divides from `low` to `high` in `count` steps with the same ratio.
fn steps(low: usize, high: usize, count: usize) -> Vec<usize> {
    let edge = |k: usize| round(low as f64 * (high as f64 / low as f64).powf(k as f64 / count as f64));
    let mut steps: Vec<usize> = (0..count).map(|k| edge(k + 1).saturating_sub(edge(k))).collect();
    steps.sort_unstable();
    steps
}

fn master(h: &Header, k0: usize, k2: usize) -> Result<Vec<usize>, Broken> {
    let (low, high) = (k0 as f64, k2 as f64);
    let mut sizes;
    if h.scale == 0 {
        let step = if h.alter { 2 } else { 1 };
        let count = if h.alter { 2 * round((high - low) / 4.0) } else { (k2 - k0) / 2 * 2 };
        if count == 0 {
            return Err(Broken);
        }
        sizes = vec![step; count];
        let mut rest = k2 as i32 - (k0 + count * step) as i32;
        // What does not divide evenly is taken from the start or added at the end.
        let mut at = if rest < 0 { 0 } else { count - 1 };
        while rest != 0 {
            if rest < 0 {
                sizes[at] -= 1;
                at += 1;
                rest += 1;
            } else {
                sizes[at] += 1;
                at = at.wrapping_sub(1);
                rest -= 1;
            }
            if at >= count && rest != 0 {
                return Err(Broken);
            }
        }
    } else {
        let per_octave = [12.0, 10.0, 8.0][h.scale as usize - 1];
        let warp = if h.alter { 1.3 } else { 1.0 };
        let two = high / low > 2.2449;
        let k1 = if two { 2 * k0 } else { k2 };
        let count = 2 * round(per_octave * (k1 as f64 / low).log2() / 2.0);
        if count == 0 {
            return Err(Broken);
        }
        sizes = steps(k0, k1, count);
        if sizes[0] == 0 {
            return Err(Broken);
        }
        if two {
            let count = 2 * round(per_octave * (high / k1 as f64).log2() / (2.0 * warp));
            if count == 0 {
                return Err(Broken);
            }
            let mut upper = steps(k1, k2, count);
            let largest = *sizes.last().unwrap();
            if upper[0] < largest {
                let last = count - 1;
                let change = (largest - upper[0]).min((upper[last] - upper[0]) / 2);
                upper[0] += change;
                upper[last] -= change;
                upper.sort_unstable();
            }
            if upper[0] == 0 {
                return Err(Broken);
            }
            sizes.extend(upper);
        }
    }
    let mut at = k0;
    let mut edges = vec![k0];
    edges.extend(sizes.iter().map(|s| {
        at += s;
        at
    }));
    Ok(edges)
}

impl Bands {
    /// `rate` is the output rate.
    pub fn new(h: &Header, rate: u32) -> Result<Self, Broken> {
        let grid = |hz: f64| round(hz * 128.0 / f64::from(rate));
        let offsets: [i32; 16] = match rate {
            ..=16_000 => [-8, -7, -6, -5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7],
            ..=22_050 => [-5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13],
            ..=24_000 => [-5, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13, 16],
            ..=32_000 => [-6, -4, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13, 16],
            ..=64_000 => [-4, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13, 16, 20],
            _ => [-2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13, 16, 20, 24],
        };
        let lowest = match rate {
            ..32_000 => 3000.0,
            ..64_000 => 4000.0,
            _ => 5000.0,
        };
        let k0 = (grid(lowest) as i32 + offsets[h.start as usize]).max(1) as usize;
        let k2 = match h.stop {
            14 => 2 * k0,
            15 => 3 * k0,
            stop => {
                let low = grid(2.0 * lowest);
                low + steps(low, 64, 13)[..stop as usize].iter().sum::<usize>()
            }
        }
        .min(64);
        let most = match rate {
            ..=32_000 => 48,
            ..=44_100 => 35,
            _ => 32,
        };
        if k2 <= k0 || k2 - k0 > most {
            return Err(Broken);
        }
        let master = master(h, k0, k2)?;
        let high = master.get(h.cross as usize..).filter(|h| h.len() > 1).ok_or(Broken)?.to_vec();
        let count = high.len() - 1;
        let mut low = vec![high[0]];
        low.extend((1..=count.div_ceil(2)).map(|k| high[2 * k - count % 2]));
        let (first, last) = (high[0], high[count]);
        if first > 32 || last > 64 {
            return Err(Broken);
        }

        let noise_count = round(f64::from(h.noise) * (k2 as f64 / first as f64).log2()).max(1);
        if noise_count > 5 {
            return Err(Broken);
        }
        let mut at = 0;
        let mut noise = vec![low[0]];
        for k in 1..=noise_count {
            at += (low.len() - 1 - at) / (noise_count + 1 - k);
            noise.push(low[at]);
        }

        let patches = patches(&master, k0, first, last, rate)?;
        let limiter = limiter(h.limiter_bands, &low, &patches);
        Ok(Self { edges: [low, high], noise, patches, limiter })
    }

    pub fn first(&self) -> usize {
        self.edges[1][0]
    }

    pub fn count(&self) -> usize {
        self.edges[1][self.edges[1].len() - 1] - self.first()
    }
}

fn patches(master: &[usize], k0: usize, first: usize, last: usize, rate: u32) -> Result<Vec<Patch>, Broken> {
    let mut patches = Vec::new();
    let (mut msb, mut usb) = (k0, first);
    let goal = round(2.048e6 / f64::from(rate));
    let end = master.len() - 1;
    let mut k = if goal < last { master.iter().position(|&m| m >= goal).unwrap_or(end) } else { end };
    loop {
        let mut j = k;
        let (mut sb, mut odd);
        loop {
            sb = master[j];
            odd = (sb + k0) % 2;
            if sb + odd < k0 + msb || j == 0 {
                break;
            }
            j -= 1;
        }
        let count = sb.saturating_sub(usb);
        if count > 0 {
            patches.push(Patch { from: k0.checked_sub(odd + count).ok_or(Broken)?, count });
            usb = sb;
            msb = sb;
        } else {
            msb = first;
        }
        if patches.len() > 5 {
            return Err(Broken);
        }
        if sb == last {
            break;
        }
        // If it gets no further with the whole table it never will.
        if count == 0 && k == end && msb == usb {
            return Err(Broken);
        }
        if master[k] - sb.min(master[k]) < 3 {
            k = end;
        }
    }
    if patches.len() > 1 && patches[patches.len() - 1].count < 3 {
        patches.pop();
    }
    if patches.is_empty() { Err(Broken) } else { Ok(patches) }
}

fn limiter(choice: u32, low: &[usize], patches: &[Patch]) -> Vec<usize> {
    let first = low[0];
    if choice == 0 {
        return vec![0, low[low.len() - 1] - first];
    }
    let per_octave = [1.2, 2.0, 3.0][choice as usize - 1];
    let mut borders = vec![first];
    for patch in patches {
        borders.push(borders[borders.len() - 1] + patch.count);
    }
    let mut edges = [low, &borders[1..borders.len() - 1]].concat();
    edges.sort_unstable();
    let mut k = 1;
    while k < edges.len() {
        let octaves = (edges[k] as f64 / edges[k - 1] as f64).log2();
        if octaves * per_octave >= 0.49 {
            k += 1;
        } else if edges[k] == edges[k - 1] || !borders.contains(&edges[k]) {
            edges.remove(k);
        } else if !borders.contains(&edges[k - 1]) {
            edges.remove(k - 1);
        } else {
            k += 1;
        }
    }
    edges.iter().map(|e| e - first).collect()
}
