//! The same thing as `slump`, for VP8. The header is arithmetically coded, so here there is also a
//! small encoder.
use crate::slump::{Random, against_libvpx};
use dopeplayer::video::vp8::Decoder;

/// Arithmetic encoder: the number `low` in base 256, with carry digits.
struct Coder {
    out: Vec<u8>,
    low: u64,
    range: u64,
    /// Bits in `low` beyond the eight that are counted.
    bits: u32,
}

impl Coder {
    fn new() -> Self {
        Self { out: Vec::new(), low: 0, range: 255, bits: 0 }
    }
    fn put(&mut self, value: bool, prob: u8) -> bool {
        let split = 1 + (((self.range - 1) * u64::from(prob)) >> 8);
        if value {
            self.low += split;
            self.range -= split;
        } else {
            self.range = split;
        }
        while self.range < 128 {
            self.range *= 2;
            self.low *= 2;
            self.bits += 1;
            if self.bits == 8 {
                self.bits = 0;
                // Eight bits are ready, plus a carry digit.
                let ready = self.low >> 8;
                if ready > 255 {
                    for byte in self.out.iter_mut().rev() {
                        *byte = byte.wrapping_add(1);
                        if *byte != 0 {
                            break;
                        }
                    }
                }
                self.out.push(ready as u8);
                self.low &= 0xff;
            }
        }
        value
    }
    fn flag(&mut self, value: bool) -> bool {
        self.put(value, 128)
    }
    fn number(&mut self, value: u64, bits: u32) {
        for i in (0..bits).rev() {
            self.flag(value >> i & 1 != 0);
        }
    }
    fn maybe(&mut self, r: &mut Random, often: u64, bits: u32) {
        if self.flag(r.one_in(often)) {
            self.number(r.below(1 << bits), bits);
            self.flag(r.one_in(2));
        }
    }
}

/// Pictures with a random header, and random data as content.
pub fn stream(seed: u64, frames: usize) -> Vec<Vec<u8>> {
    let r = &mut Random(seed.wrapping_mul(0x9e37_79b9_7f4a_7c15) | 1);
    let mut size = (0, 0);
    let version = if r.one_in(2) { 0 } else { r.below(4) };
    let quant = [4, 20, 60, 127][r.below(4) as usize];
    let mut out = Vec::new();
    for n in 0..frames {
        let key = n == 0 || r.one_in(12);
        if key && (n == 0 || r.one_in(2)) {
            size = (1 + r.below(150), 1 + r.below(150));
        }
        let mut c = Coder::new();
        if key {
            c.number(0, 2);
        }
        if c.flag(r.one_in(2)) {
            let map = c.flag(r.one_in(2));
            if c.flag(r.one_in(2)) {
                c.flag(r.one_in(2));
                (0..4).for_each(|_| if c.flag(r.one_in(2)) { c.number(r.below(quant + 1), 7); c.flag(r.one_in(3)); });
                (0..4).for_each(|_| c.maybe(r, 2, 6));
            }
            if map {
                (0..3).for_each(|_| if c.flag(!r.one_in(4)) { c.number(r.below(256), 8) });
            }
        }
        c.flag(r.one_in(3));
        c.number(if r.one_in(6) { 0 } else { r.below(64) }, 6);
        c.number(if r.one_in(2) { 0 } else { r.below(8) }, 3);
        if c.flag(r.one_in(2)) && c.flag(r.one_in(2)) {
            (0..8).for_each(|_| c.maybe(r, 2, 6));
        }
        let parts = r.below(4);
        c.number(parts, 2);
        c.number(r.below(quant + 1), 7);
        (0..5).for_each(|_| c.maybe(r, 4, 4));
        if !key {
            let golden = c.flag(r.one_in(4));
            let alt = c.flag(r.one_in(4));
            (0..2 - usize::from(golden) - usize::from(alt)).for_each(|_| c.number(r.below(3), 2));
            c.flag(r.one_in(3));
            c.flag(r.one_in(3));
        }
        c.flag(!r.one_in(3));
        if !key {
            c.flag(!r.one_in(6));
        }
        // From here on everything is random: the decoder reads it with its own probabilities, so the changes
        // of tables, modes and vectors come as they come.
        let blocks = size.0.div_ceil(16) * size.1.div_ceil(16);
        for _ in 0..2000 + blocks * 200 {
            c.flag(r.one_in(2));
        }
        let first = c.out;
        let tag = u32::from(!key) | (version as u32) << 1 | u32::from(!r.one_in(8)) << 4 | (first.len() as u32) << 5;
        let mut packet = tag.to_le_bytes()[..3].to_vec();
        if key {
            packet.extend([0x9d, 0x01, 0x2a]);
            packet.extend((size.0 as u16).to_le_bytes());
            packet.extend((size.1 as u16).to_le_bytes());
        }
        packet.extend(first);
        let each = (blocks * 1600 + 64) as usize;
        for _ in 1..1 << parts {
            packet.extend(&(each as u32).to_le_bytes()[..3]);
        }
        (0..1 << parts).for_each(|_| packet.extend(r.bytes(each)));
        out.push(packet);
    }
    out
}

// Skipped seeds are of two kinds, and neither comes from a real encoder. 34, 164 and 1139 have
// coefficients that do not fit in sixteen bits. The others are version 3, where libvpx refrains from
// writing the chroma when the rounded vector ends up just outside the edge.
#[test]
fn slumpade_vp8_blir_som_libvpx() {
    against_libvpx::<Decoder>(b"VP80", |seed| stream(seed, 12), 1..200, &[6, 34, 74, 96, 134, 164, 166], 0x3d1e9f6c95c5b004);
}

#[test]
fn slumpade_vp8_blir_som_libvpx_forts() {
    against_libvpx::<Decoder>(b"VP80", |seed| stream(seed, 12), 1000..1200, &[1123, 1139, 1142, 1192], 0xfb9f17f42e21661c);
}
