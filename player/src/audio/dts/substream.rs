//! The extension stream after the core (clause 7), and where each part in it is.
use super::super::bits::Bits;
use super::crc;

pub const SYNC: u32 = 0x6458_2025;

/// Where the extension stream in `data` ends, stated by its first ten bytes.
pub fn size(data: &[u8]) -> Option<usize> {
    let mut bits = Bits::new(data.get(..10)?);
    bits.skip(42);
    let long = bits.flag();
    bits.skip(if long { 12 } else { 8 });
    Some(bits.take(if long { 20 } else { 16 }) as usize + 1)
}

/// The parts of the audio in the stream, as places in it.
#[derive(Default)]
pub struct Parts<'a> {
    pub core: Option<&'a [u8]>,
    pub finer: Option<&'a [u8]>,
    pub channels: Option<&'a [u8]>,
    pub wide: Option<&'a [u8]>,
    /// DTS Express.
    pub small: bool,
    pub lossless: Option<&'a [u8]>,
    /// Frames to wait, and where the first mark is in `lossless`.
    pub sync: Option<(u32, usize)>,
    /// The channels are speakers, and not for example audio for headphones.
    pub speakers: Option<bool>,
}

/// Only the first audio in the stream. Further ones are there to be mixed in.
pub fn parts(data: &[u8]) -> Option<Parts<'_>> {
    let mut bits = Bits::new(data);
    bits.skip(40);
    let index = bits.take(2);
    let long = bits.flag();
    let head = bits.take(if long { 12 } else { 8 }) as usize + 1;
    let field = if long { 20 } else { 16 };
    bits.skip(field as usize);
    if head < 12 || crc(data.get(5..head)?) != 0 {
        return None;
    }
    let mut assets = 1;
    let mut mixes = Vec::new();
    let mut mixed = false;
    let mut duration = 0;
    let fixed = bits.flag();
    if fixed {
        bits.skip(2);
        duration = 512 * (bits.take(3) + 1);
        if bits.flag() {
            bits.skip(36);
        }
        let presentations = bits.take(3) + 1;
        assets = bits.take(3) + 1;
        let masks: Vec<u32> = (0..presentations).map(|_| bits.take(index + 1)).collect();
        masks.iter().for_each(|m| bits.skip(8 * m.count_ones() as usize));
        mixed = bits.flag();
        if mixed {
            bits.skip(2);
            let size = (bits.take(2) + 1) * 4;
            let count = bits.take(2) + 1;
            mixes = (0..count).map(|_| pairs(bits.take(size))).collect();
        }
    }
    let size = bits.take(field) as usize + 1;
    bits.skip((assets as usize - 1) * field as usize);
    let body = data.get(head..head + size)?;
    describe(&mut bits, body, field, fixed.then_some(duration), mixed, &mixes).filter(|_| bits.at <= 8 * head)
}

/// How many channels a speaker mask stands for. Some bits are pairs (table 7-10).
fn pairs(mask: u32) -> u32 {
    mask.count_ones() + (mask & 0xae66).count_ones()
}

fn describe<'a>(
    bits: &mut Bits, body: &'a [u8], field: u32, fixed: Option<u32>, mixed: bool, mixes: &[u32],
) -> Option<Parts<'a>> {
    let mut found = Parts::default();
    bits.skip(12);
    let (mut stereo, mut six, mut total) = (false, false, 0);
    if fixed.is_some() {
        if bits.flag() {
            bits.skip(4);
        }
        if bits.flag() {
            bits.skip(24);
        }
        if bits.flag() {
            let size = bits.take(10) as usize + 1;
            bits.skip(8 * size);
        }
        bits.skip(9);
        total = bits.take(8) + 1;
        let speakers = bits.flag();
        found.speakers = Some(speakers);
        if speakers {
            stereo = total > 2 && bits.flag();
            six = total > 6 && bits.flag();
            let mut size = 0;
            if bits.flag() {
                size = (bits.take(2) + 1) * 4;
                bits.skip(size as usize);
            }
            let sets = bits.take(3);
            let masks: Vec<u32> = (0..sets).map(|_| bits.take(size)).collect();
            for mask in masks {
                let from = bits.take(5) + 1;
                for _ in 0..pairs(mask) {
                    let used = bits.take(from).count_ones();
                    bits.skip(5 * used as usize);
                }
            }
        } else {
            bits.skip(3);
        }
    }
    let quieter = bits.flag();
    if quieter {
        bits.skip(8);
    }
    if bits.flag() {
        bits.skip(5);
    }
    if quieter && stereo {
        bits.skip(8);
    }
    let main = |bits: &mut Bits| {
        let each = bits.flag();
        mixes.iter().for_each(|&m| bits.skip(6 * if each { m as usize } else { 1 }));
    };
    if mixed && bits.flag() {
        bits.skip(7);
        let control = bits.take(2);
        bits.skip(if control == 3 { 8 } else { 3 });
        main(bits);
        let from = total + if six { 6 } else { 0 } + if stereo { 2 } else { 0 };
        for &to in mixes {
            for _ in 0..from {
                let used = bits.take(to).count_ones();
                bits.skip(6 * used as usize);
            }
        }
    }
    let mut at = 0;
    let mut part = |size: usize| {
        let part = body.get(at..at + size);
        at += size;
        part
    };
    let mode = bits.take(2);
    let mask = match mode {
        0 => bits.take(12),
        1 => 0x200,
        2 => 0x100,
        _ => 0,
    };
    if mask & 0x10 != 0 {
        found.core = Some(part(bits.take(14) as usize + 1)?);
        if bits.flag() {
            bits.skip(2);
        }
    }
    if mask & 0x20 != 0 {
        found.finer = Some(part(bits.take(14) as usize + 1)?);
    }
    if mask & 0x40 != 0 {
        found.channels = Some(part(bits.take(14) as usize + 1)?);
    }
    if mask & 0x80 != 0 {
        found.wide = Some(part(bits.take(12) as usize + 1)?);
    }
    if mask & 0x100 != 0 {
        found.small = true;
        part(bits.take(14) as usize + 1)?;
        if bits.flag() {
            bits.skip(2);
        }
    }
    if mask & 0x200 != 0 {
        found.lossless = Some(part(bits.take(field) as usize + 1)?);
        if bits.flag() {
            bits.skip(4);
            let size = bits.take(5) + 1;
            let delay = bits.take(size);
            found.sync = Some((delay, bits.take(field) as usize));
        }
    }
    Some(found)
}
