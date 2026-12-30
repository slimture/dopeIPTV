//! Streams of our own: real headers with random choices, and random data. Arithmetic coding means that
//! any bytes at all become blocks, vectors and coefficients, including ones that no encoder writes.
use crate::tools::{Decoder, vpxdec, compare, decode, ivf};
use dopeplayer::video::vp9::{self, Frame, Simd};

pub struct Random(pub u64);

impl Random {
    pub fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0.wrapping_mul(0x2545_f491_4f6c_dd1d) >> 16
    }
    pub fn below(&mut self, n: u64) -> u64 {
        self.next() % n
    }
    pub fn one_in(&mut self, n: u64) -> bool {
        self.below(n) == 0
    }
    pub fn bytes(&mut self, n: usize) -> Vec<u8> {
        (0..n).map(|_| self.next() as u8).collect()
    }
}

#[derive(Default)]
pub struct Bits {
    pub data: Vec<u8>,
    count: usize,
}

impl Bits {
    pub fn put(&mut self, value: u64, bits: u32) {
        for i in (0..bits).rev() {
            if self.count % 8 == 0 {
                self.data.push(0);
            }
            *self.data.last_mut().unwrap() |= ((value >> i & 1) as u8) << (7 - self.count % 8);
            self.count += 1;
        }
    }
    pub fn flag(&mut self, value: bool) -> bool {
        self.put(value.into(), 1);
        value
    }
    fn signed(&mut self, value: i64, bits: u32) {
        self.put(value.unsigned_abs(), bits);
        self.put(u64::from(value < 0), 1);
    }
}

/// The form of the stream.
#[derive(Clone, Copy)]
pub struct Kind {
    pub profile: u8,
    /// 8, 10 or 12.
    pub depth: u8,
    pub sub: (bool, bool),
    pub max: (u64, u64),
    /// References may have another size than the picture.
    pub resize: bool,
    /// The highest quantization: large numbers can overflow in libvpx.
    pub quant: u64,
}

fn colour(b: &mut Bits, k: &Kind) {
    if k.profile >= 2 {
        b.flag(k.depth == 12);
    }
    b.put(2, 3);
    b.put(0, 1);
    if k.profile & 1 != 0 {
        b.flag(k.sub.0);
        b.flag(k.sub.1);
        b.put(0, 1);
    }
}

/// A stream with `frames` pictures.
pub fn stream(k: &Kind, seed: u64, frames: usize) -> Vec<Vec<u8>> {
    let r = &mut Random(seed.wrapping_mul(0x9e37_79b9_7f4a_7c15) | 1);
    let mut slots = [(0u64, 0u64); 8];
    let mut size = (1 + r.below(k.max.0), 1 + r.below(k.max.1));
    let mut out = Vec::new();
    for n in 0..frames {
        let b = &mut Bits::default();
        b.put(2, 2);
        b.put(u64::from(k.profile & 1), 1);
        b.put(u64::from(k.profile >> 1), 1);
        if k.profile == 3 {
            b.put(0, 1);
        }
        if b.flag(n > 0 && r.one_in(12)) {
            b.put(r.below(8), 3);
            out.push(std::mem::take(&mut b.data));
            continue;
        }
        let key = n == 0 || r.one_in(15);
        b.flag(!key);
        let show = b.flag(!r.one_in(5));
        let resilient = b.flag(r.one_in(6));
        let mut intra = key;
        let mut refresh = 0xff;
        if k.resize && r.one_in(4) {
            size = (1 + r.below(k.max.0), 1 + r.below(k.max.1));
        }
        let explicit = |b: &mut Bits, r: &mut Random, size: (u64, u64)| {
            b.put(size.0 - 1, 16);
            b.put(size.1 - 1, 16);
            if b.flag(r.one_in(9)) {
                b.put(r.below(500), 16);
                b.put(r.below(500), 16);
            }
        };
        if key {
            b.put(0x49_83_42, 24);
            colour(b, k);
            explicit(b, r, size);
        } else {
            if !show {
                intra = b.flag(r.one_in(3));
            }
            if !resilient {
                b.put(r.below(4), 2);
            }
            refresh = r.below(256);
            if intra {
                b.put(0x49_83_42, 24);
                if k.profile > 0 {
                    colour(b, k);
                }
                b.put(refresh, 8);
                explicit(b, r, size);
            } else {
                b.put(refresh, 8);
                let fits = |a: (u64, u64), s: (u64, u64)| {
                    2 * a.0 >= s.0 && 2 * a.1 >= s.1 && a.0 <= 16 * s.0 && a.1 <= 16 * s.1
                };
                let mut refs = [0; 3];
                loop {
                    refs.fill_with(|| r.below(8) as usize);
                    if refs.iter().all(|&i| fits(size, slots[i])) {
                        break;
                    }
                    size = slots[refs[0]];
                }
                for i in refs {
                    b.put(i as u64, 3);
                    b.flag(r.one_in(2));
                }
                match refs.iter().position(|&i| slots[i] == size) {
                    Some(at) => {
                        (0..at).for_each(|_| b.put(0, 1));
                        b.put(1, 1);
                        b.put(0, 1);
                    }
                    None => {
                        b.put(0, 3);
                        explicit(b, r, size);
                    }
                }
                b.flag(r.one_in(2));
                if !b.flag(r.one_in(2)) {
                    b.put(r.below(4), 2);
                }
            }
        }
        if !resilient {
            b.flag(!r.one_in(4));
            b.flag(r.one_in(4));
        }
        b.put(r.below(4), 2);
        // The deblocking filter.
        b.put(if r.one_in(6) { 0 } else { r.below(64) }, 6);
        b.put(if r.one_in(2) { 0 } else { r.below(8) }, 3);
        if b.flag(!r.one_in(3)) && b.flag(r.one_in(2)) {
            for _ in 0..6 {
                if b.flag(r.one_in(3)) {
                    b.signed(r.below(127) as i64 - 63, 6);
                }
            }
        }
        // The quantization, sometimes lossless.
        let lossless = r.one_in(10);
        b.put(if lossless { 0 } else { r.below(k.quant + 1) }, 8);
        for _ in 0..3 {
            if b.flag(!lossless && r.one_in(4)) {
                b.signed(r.below(31) as i64 - 15, 4);
            }
        }
        // Segments.
        if b.flag(r.one_in(3)) {
            if b.flag(key || intra || resilient || r.one_in(2)) {
                for _ in 0..7 {
                    if b.flag(!r.one_in(4)) {
                        b.put(1 + r.below(255), 8);
                    }
                }
                if b.flag(!intra && !resilient && r.one_in(2)) {
                    for _ in 0..3 {
                        if b.flag(!r.one_in(4)) {
                            b.put(1 + r.below(255), 8);
                        }
                    }
                }
            }
            if b.flag(!r.one_in(3)) {
                let absolute = b.flag(r.one_in(2));
                for _ in 0..8 {
                    if b.flag(r.one_in(3)) {
                        let value = r.below(k.quant + 1) as i64;
                        b.signed(if absolute { value } else { value / 2 - k.quant as i64 / 4 }, 8);
                    }
                    if b.flag(r.one_in(3)) {
                        let value = r.below(64) as i64;
                        b.signed(if absolute { value } else { value - 32 }, 6);
                    }
                    if b.flag(r.one_in(8)) {
                        b.put(r.below(4), 2);
                    }
                    // Skipped blocks must not be smaller than 8x8, and that cannot be promised with random data.
                    b.put(0, 1);
                }
            }
        }
        let columns = size.0.div_ceil(64);
        let mut log2 = 0;
        while columns >> (log2 + 1) >= 4 && b.flag(r.one_in(2)) {
            log2 += 1;
        }
        let rows = r.below(3);
        if b.flag(rows > 0) {
            b.put(rows - 1, 1);
        }
        let mut compressed = r.bytes(300);
        compressed[0] &= 0x7f;
        b.put(compressed.len() as u64, 16);
        let mut packet = std::mem::take(&mut b.data);
        packet.extend(&compressed);
        let tiles = 1usize << (log2 + rows);
        let area = (size.0.next_multiple_of(64) * size.1.next_multiple_of(64)) as usize;
        for tile in 0..tiles {
            // Always enough, so that no one reads past the end.
            let mut data = r.bytes(area * 4 / tiles.min(4) + 64);
            data[0] &= 0x7f;
            if tile + 1 < tiles {
                packet.extend((data.len() as u32).to_be_bytes());
            }
            packet.extend(data);
        }
        for (i, slot) in slots.iter_mut().enumerate() {
            if refresh >> i & 1 != 0 {
                *slot = size;
            }
        }
        // An index, otherwise libvpx looks for one more picture in the random data.
        let size = (packet.len() as u32).to_le_bytes();
        packet.push(0xd8);
        packet.extend(size);
        packet.push(0xd8);
        out.push(packet);
    }
    out
}

/// Runs `seeds` against libvpx, except `skip`: there some coefficient becomes larger than a real stream
/// may have, and the result is undefined.
fn check(k: Kind, seeds: std::ops::Range<u64>, skip: &[u64], sum: u64) {
    against_libvpx::<vp9::Decoder>(b"VP90", |seed| stream(&k, seed, 12), seeds, skip, sum);
}

/// `sum` is the checksum of all pixels as libvpx gives them on x86. For ARM libvpx has shortcuts of its
/// own, which give something else when a coefficient gets too large. There it is therefore enough that
/// our pictures are the same as libvpx on x86 (seen on an M1 Pro).
pub fn against_libvpx<D: Decoder>(fourcc: &[u8; 4], stream: impl Fn(u64) -> Vec<Vec<u8>>, seeds: std::ops::Range<u64>, skip: &[u64], sum: u64) {
    let every = std::env::var_os("VPX_FRO").is_none();
    let seeds = match std::env::var("VPX_FRO") {
        Ok(seed) => {
            let seed = seed.parse().unwrap();
            seed..seed + std::env::var("VPX_ANTAL").map_or(1, |n| n.parse().unwrap())
        }
        _ => seeds,
    };
    let simds = Simd::available();
    let (mut wrong, mut compared, mut seen) = (0, 0, 0xcbf2_9ce4_8422_2325u64);
    for seed in seeds.filter(|seed| !skip.contains(seed)) {
        let packets = stream(seed);
        let file = ivf(fourcc, &packets);
        let (truth, error) = vpxdec(&file);
        let mut frames = decode::<D>(&packets, 1 + seed as usize % 4, simds[seed as usize % simds.len()]);
        if let Some(error) = error {
            // The random data can give vectors that are too long. Then libvpx stops.
            assert!(error.contains("Corrupt frame"), "frö {seed}: {error}");
            let mut size = 0;
            let bytes = |f: &Frame| (0..3).map(|i| f.format().plane(i)).map(|(w, h)| w * h * f.format().bytes()).sum::<usize>();
            let count = frames.iter().take_while(|f| { size += bytes(f); size <= truth.len() }).count();
            frames.truncate(count);
        }
        compared += frames.len();
        let mut ours = Vec::new();
        frames.iter().for_each(|f| f.write(&mut ours).unwrap());
        seen = ours.iter().fold(seen, |sum, &b| (sum ^ u64::from(b)).wrapping_mul(0x100_0000_01b3));
        let damaged = frames.iter().filter(|f| f.damaged).count();
        if let Ok(folder) = std::env::var("VPX_SPARA") {
            std::fs::write(format!("{folder}/{seed}.ivf"), &file).unwrap();
            std::fs::write(format!("{folder}/{seed}.vi"), &ours).unwrap();
            std::fs::write(format!("{folder}/{seed}.vpx"), &truth).unwrap();
        }
        if let Err(error) = compare(&frames, &truth) {
            println!("frö {seed}: {error}");
            wrong += 1;
        } else if damaged > 0 {
            println!("frö {seed}: {damaged} märkta som skadade");
            wrong += 1;
        }
    }
    println!("{compared} bilder jämförda, {wrong} strömmar skiljer, summa {seen:#x}");
    assert!(!every || seen == sum, "våra bilder är inte som på x86: {seen:#x}");
    assert!(wrong == 0 || every && cfg!(target_arch = "aarch64"), "{wrong} fel");
}

pub const BASE: Kind = Kind { profile: 0, depth: 8, sub: (true, true), max: (200, 200), resize: false, quant: 20 };

#[test]
fn slumpade_strommar_blir_som_libvpx() {
    check(BASE, 1..400, &[14, 52, 56, 66, 217, 222, 323, 367], 0xb28ff87aac1be377);
}

#[test]
fn referenser_med_andra_storlekar() {
    check(Kind { resize: true, ..BASE }, 1..400, &[26, 184, 228, 234, 285], 0xc20931a9712737df);
}

// With 4:2:2 and 4:4:0 some of the blocks are not allowed, and the random data hits them at once.
// Those formats are tested with encoded streams.
#[test]
fn full_farg() {
    check(Kind { profile: 1, sub: (false, false), ..BASE }, 1..200, &[56, 68, 113], 0x260c6b3e130188a6);
    check(Kind { profile: 3, depth: 10, sub: (false, false), resize: true, ..BASE }, 1..100, &[], 0xeed1ad75446850f2);
}

#[test]
fn fler_bitar() {
    check(Kind { profile: 2, depth: 10, ..BASE }, 1..200, &[], 0xa8e323aebbafe314);
    check(Kind { profile: 2, depth: 12, resize: true, ..BASE }, 1..200, &[26, 131], 0xc1e06af89d0458ec);
}
