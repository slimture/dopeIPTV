//! Encrypted files to test against. ffmpeg encrypts with a counter, and the rest is converted here.
#![allow(dead_code)]
use super::common::{Temp, ffmpeg};
use dopeplayer::net::aes::{Aes, Ctr};

pub const KEY: &str = "00112233445566778899aabbccddeeff";
pub const KID: &str = "0123456789abcdef0123456789abcdef";
pub const BITS: &str = "-movflags frag_keyframe+empty_moov+default_base_moof";

pub fn lock(plain: &Temp, name: &str, extra: &str) -> Temp {
    let file = Temp::new(name);
    let args = format!("-c copy -encryption_scheme cenc-aes-ctr -encryption_key {KEY} -encryption_kid {KID} {extra}");
    ffmpeg(&[&["-i", &plain.0, "-map", "0"][..], &args.split_whitespace().collect::<Vec<_>>(), &["-y", &file.0, "-map", "0", "-t", "0.1", "-f", "null"]].concat(), &[]);
    file
}

pub fn number(d: &[u8], at: usize) -> usize {
    u32::from_be_bytes(d[at..at + 4].try_into().unwrap()) as usize
}

/// Where a box starts and ends, inside another one.
pub fn find(d: &[u8], (mut at, end): (usize, usize), kind: &[u8]) -> Vec<(usize, usize)> {
    let mut found = Vec::new();
    while at + 8 <= end {
        let size = number(d, at);
        if &d[at + 4..at + 8] == kind {
            found.push((at, at + size));
        }
        at += size;
    }
    found
}

/// ffmpeg writes the audio's values from all earlier fragments once more in each
/// fragment, and then cannot read its own file. Those that belong to the fragment are kept.
pub fn repair(data: &[u8]) -> Vec<u8> {
    let mut d = data.to_vec();
    for moof in find(data, (0, data.len()), b"moof") {
        for traf in find(data, (moof.0 + 8, moof.1), b"traf") {
            let inside = (traf.0 + 8, traf.1);
            let count: usize = find(data, inside, b"trun").iter().map(|t| number(data, t.0 + 12)).sum();
            let (senc, end) = find(data, inside, b"senc")[0];
            if number(data, senc + 12) == count {
                continue;
            }
            let from = end - 8 * count;
            d.copy_within(from..end, senc + 16);
            d[senc..senc + 4].copy_from_slice(&((16 + 8 * count) as u32).to_be_bytes());
            d[senc + 12..senc + 16].copy_from_slice(&(count as u32).to_be_bytes());
            let empty = senc + 16 + 8 * count;
            d[empty..empty + 4].copy_from_slice(&((end - empty) as u32).to_be_bytes());
            d[empty + 4..empty + 8].copy_from_slice(b"free");
        }
    }
    d
}

/// The chain, as far as whole blocks go.
pub fn chain(aes: &Aes, before: &mut [u8; 16], data: &mut [u8]) {
    for block in data.chunks_exact_mut(16) {
        let mixed: [u8; 16] = std::array::from_fn(|i| block[i] ^ before[i]);
        *before = aes.lock(&mixed);
        block.copy_from_slice(before);
    }
}

/// Converts a fragmented file from ffmpeg to another encryption scheme. With `fixed` all
/// samples have the same initialization vector, which is in the header.
pub fn convert(data: &[u8], scheme: &[u8; 4], fixed: bool) -> Vec<u8> {
    let key: [u8; 16] = std::array::from_fn(|i| u8::from_str_radix(&KEY[2 * i..2 * i + 2], 16).unwrap());
    let same = [7; 16];
    let aes = Aes::new(&key);
    let mut d = data.to_vec();
    let all = (0, d.len());
    for moof in find(&d, all, b"moof") {
        for traf in find(&d, (moof.0 + 8, moof.1), b"traf") {
            let inside = (traf.0 + 8, traf.1);
            let video = number(&d, find(&d, inside, b"tfhd")[0].0 + 12) == 1;
            let usual = number(&d, find(&d, inside, b"tfhd")[0].0 + 8) & 0xff_ffff;
            assert_eq!(usual & 0x2_0003, 0x2_0000);
            let size_at = find(&d, inside, b"tfhd")[0].0 + 16 + if usual & 8 != 0 { 4 } else { 0 };
            let (senc, end) = find(&d, inside, b"senc")[0];
            let split = d[senc + 11] & 2 != 0;
            let mut entry = senc + 16;
            let mut kept = Vec::new();
            for (trun, _) in find(&d, inside, b"trun") {
                let flags = number(&d, trun + 8) & 0xff_ffff;
                let count = number(&d, trun + 12);
                let mut sample = moof.0 + number(&d, trun + 16);
                let width = [0x100, 0x200, 0x400, 0x800].iter().filter(|&f| flags & f != 0).count() * 4;
                let first = trun + 20 + if flags & 4 != 0 { 4 } else { 0 };
                for n in 0..count {
                    let size = match flags & 0x200 {
                        0 => number(&d, size_at),
                        _ => number(&d, first + n * width + if flags & 0x100 != 0 { 4 } else { 0 }),
                    };
                    let mut iv = [0; 16];
                    iv[..8].copy_from_slice(&d[entry..entry + 8]);
                    let mut ctr = Ctr::new(&key, iv);
                    let parts = if split { usize::from(d[entry + 9]) | usize::from(d[entry + 8]) << 8 } else { 0 };
                    let table = entry + 10;
                    let mut parts: Vec<(usize, usize)> = (0..parts)
                        .map(|p| (usize::from(d[table + 6 * p]) << 8 | usize::from(d[table + 6 * p + 1]), number(&d, table + 6 * p + 2)))
                        .collect();
                    let whole = parts.is_empty();
                    if whole {
                        parts.push((0, size));
                    }
                    let mut at = sample;
                    for (clear, locked) in &parts {
                        ctr.apply(&mut d[at + clear..at + clear + locked]);
                        at += clear + locked;
                    }
                    if !whole && matches!(scheme, b"cbc1" | b"cens") {
                        // There the parts must be whole blocks.
                        for (clear, locked) in &mut parts {
                            (*clear, *locked) = (*clear + *locked % 16, *locked / 16 * 16);
                        }
                    }
                    let start = if fixed { same } else { iv };
                    let (mut before, mut at) = (start, sample);
                    let mut again = Ctr::new(&key, start);
                    for (p, (clear, locked)) in parts.iter().enumerate() {
                        if !whole {
                            d[table + 6 * p..table + 6 * p + 2].copy_from_slice(&(*clear as u16).to_be_bytes());
                            d[table + 6 * p + 2..table + 6 * p + 6].copy_from_slice(&(*locked as u32).to_be_bytes());
                        }
                        let region = &mut d[at + clear..at + clear + locked];
                        let step = if video && scheme[3] == b's' { 160 } else { usize::MAX };
                        before = if scheme == b"cbcs" { start } else { before };
                        for part in region.chunks_mut(step) {
                            let length = if step == 160 { part.len().min(16) } else { part.len() } / 16 * 16;
                            match scheme {
                                b"cens" => again.apply(&mut part[..length]),
                                _ => chain(&aes, &mut before, &mut part[..length]),
                            }
                        }
                        at += clear + locked;
                    }
                    let length = 8 + if split { 2 + 6 * if whole { 0 } else { parts.len() } } else { 0 };
                    kept.extend_from_slice(&d[entry + 8..entry + length]);
                    entry += length;
                    sample += size;
                }
            }
            if fixed {
                // The initialization vector is not here, and the place it had becomes an empty box.
                let left = end - (senc + 16 + kept.len());
                d[senc + 16..senc + 16 + kept.len()].copy_from_slice(&kept);
                d[senc..senc + 4].copy_from_slice(&((16 + kept.len()) as u32).to_be_bytes());
                let empty = senc + 16 + kept.len();
                d[empty..empty + 4].copy_from_slice(&(left as u32).to_be_bytes());
                d[empty + 4..empty + 8].copy_from_slice(b"free");
            }
            if fixed {
                for kind in [b"saiz", b"saio"] {
                    for (at, _) in find(&d, inside, kind) {
                        d[at + 4..at + 8].copy_from_slice(b"free");
                    }
                }
            }
        }
    }
    // Which scheme and pattern it is, in the header.
    let places = |d: &[u8], kind: &[u8]| (0..d.len() - 4).filter(|&at| &d[at..at + 4] == kind).collect::<Vec<_>>();
    let moov = find(&d, all, b"moov")[0];
    for at in places(&d[..moov.1], b"schm") {
        d[at + 8..at + 12].copy_from_slice(scheme);
    }
    for (n, at) in places(&d[..moov.1], b"tenc").into_iter().enumerate().rev() {
        (d[at + 4], d[at + 9]) = (1, if n == 0 && scheme[3] == b's' { 0x19 } else { 0 });
        if fixed {
            d[at + 11] = 0;
            let extra: Vec<u8> = std::iter::once(16).chain(same).collect();
            d.splice(at + 28..at + 28, extra);
            // All boxes that it is in get just as much larger.
            for outside in 0..at - 4 {
                let size = number(&d, outside);
                let name = &d[outside + 4..outside + 8];
                let holds = [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", b"encv", b"enca", b"sinf", b"schi"].contains(&&name.try_into().unwrap());
                if (holds || outside == at - 4) && size < d.len() && outside + size > at {
                    d[outside..outside + 4].copy_from_slice(&((size + 17) as u32).to_be_bytes());
                }
            }
            let own = number(&d, at - 4);
            d[at - 4..at].copy_from_slice(&((own + 17) as u32).to_be_bytes());
        }
    }
    d
}

/// The length of the header, and where each fragment is with its length in bytes.
pub fn pieces(d: &[u8]) -> (usize, Vec<(usize, usize)>) {
    let (mut at, mut found) = (0, Vec::new());
    while at + 8 <= d.len() {
        let size = number(d, at);
        match &d[at + 4..at + 8] {
            b"moof" => found.push((at, size)),
            b"mdat" => found.last_mut().unwrap().1 += size,
            _ => {}
        }
        at += size;
    }
    (found[0].0, found)
}

/// Another key than `KID`.
pub const OTHER: &str = "ffeeddccbbaa99887766554433221100";

/// Inserts something into a `traf`. The boxes around it grow, and the samples are further away.
fn insert(d: &mut Vec<u8>, moof: usize, traf: usize, at: usize, bytes: &[u8]) {
    let moof_end = moof + number(d, moof);
    for (one, end) in find(d, (moof + 8, moof_end), b"traf") {
        for (trun, _) in find(d, (one + 8, end), b"trun") {
            let place = number(d, trun + 16) + bytes.len();
            d[trun + 16..trun + 20].copy_from_slice(&(place as u32).to_be_bytes());
        }
    }
    for outside in [moof, traf] {
        let size = number(d, outside) + bytes.len();
        d[outside..outside + 4].copy_from_slice(&(size as u32).to_be_bytes());
    }
    d.splice(at..at, bytes.iter().copied());
}

/// Where a `traf` for the track is in each fragment, with its `moof`.
fn trafs(d: &[u8], track: usize) -> Vec<(usize, usize)> {
    let mut found = Vec::new();
    for moof in find(d, (0, d.len()), b"moof") {
        for traf in find(d, (moof.0 + 8, moof.1), b"traf") {
            if number(d, find(d, (traf.0 + 8, traf.1), b"tfhd")[0].0 + 12) == track {
                found.push((moof.0, traf.0));
            }
        }
    }
    found
}

/// The video is encrypted in VP9 as ffmpeg does it, with everything encrypted. The correct way is that
/// the start of each picture is clear, so that it can be read without a key. The rest is whole blocks.
pub fn open_starts(data: &[u8]) -> Vec<u8> {
    const LEAST: usize = 24;
    let key: [u8; 16] = std::array::from_fn(|i| u8::from_str_radix(&KEY[2 * i..2 * i + 2], 16).unwrap());
    let mut d = data.to_vec();
    for n in 0..trafs(data, 1).len() {
        let (moof, traf) = trafs(&d, 1)[n];
        let inside = (traf + 8, traf + number(&d, traf));
        let (trun, _) = find(&d, inside, b"trun")[0];
        let (senc, _) = find(&d, inside, b"senc")[0];
        let flags = number(&d, trun + 8) & 0xff_ffff;
        assert_eq!((flags & 0xe05, number(&d, senc + 8) & 2), (0x205, 0));
        // Before each length there can be how long the picture is shown.
        let (first, width) = if flags & 0x100 != 0 { (28, 8) } else { (24, 4) };
        let mut at = moof + number(&d, trun + 16);
        let mut entries = Vec::new();
        for s in 0..number(&d, trun + 12) {
            let size = number(&d, trun + first + width * s);
            let mut iv = [0; 16];
            iv[..8].copy_from_slice(&d[senc + 16 + 8 * s..][..8]);
            let clear = if size < LEAST + 16 { size } else { LEAST + (size - LEAST) % 16 };
            Ctr::new(&key, iv).apply(&mut d[at..at + size]);
            Ctr::new(&key, iv).apply(&mut d[at + clear..at + size]);
            entries.extend_from_slice(&iv[..8]);
            entries.extend_from_slice(&[0, 1]);
            entries.extend_from_slice(&(clear as u16).to_be_bytes());
            entries.extend_from_slice(&((size - clear) as u32).to_be_bytes());
            at += size;
        }
        let old = entries.len() / 2;
        d[senc + 11] |= 2;
        d[senc..senc + 4].copy_from_slice(&((16 + entries.len()) as u32).to_be_bytes());
        d[senc + 16..senc + 16 + old].copy_from_slice(&entries[..old]);
        insert(&mut d, moof, traf, senc + 16 + old, &entries[old..]);
    }
    d
}

/// The encryption of one track in the header says another key.
pub fn rename(data: &[u8], nth: usize, kid: &str) -> Vec<u8> {
    let mut d = data.to_vec();
    let at = (0..d.len() - 4).filter(|&at| &d[at..at + 4] == b"tenc").nth(nth).unwrap();
    d[at + 12..at + 28].copy_from_slice(&bytes(kid));
    d
}

/// Puts boxes last in the file's header, such as `pssh`. Only for fragmented files, where nothing
/// points to positions after the header.
pub fn within_head(data: &[u8], boxes: &[u8]) -> Vec<u8> {
    let mut d = data.to_vec();
    let (at, end) = find(&d, (0, d.len()), b"moov")[0];
    d[at..at + 4].copy_from_slice(&((end - at + boxes.len()) as u32).to_be_bytes());
    d.splice(end..end, boxes.iter().copied());
    d
}

pub const WIDEVINE: &str = "edef8ba979d64acea3c827dcd51d21ed";
pub const PLAYREADY: &str = "9a04f07998404286ab92e65be0885f95";

/// A `pssh` for a system, with three made-up bytes in it.
pub fn pssh(system: &str) -> Vec<u8> {
    [&[0, 0, 0, 35][..], b"pssh\0\0\0\0", &bytes(system), &[0, 0, 0, 3], b"abc"].concat()
}

pub fn bytes(kid: &str) -> [u8; 16] {
    std::array::from_fn(|i| u8::from_str_radix(&kid[2 * i..2 * i + 2], 16).unwrap())
}

/// The fragments in `which` say themselves that they have another key (`seig`).
pub fn turn(data: &[u8], track: usize, which: std::ops::Range<usize>, kid: &str) -> Vec<u8> {
    let mut d = data.to_vec();
    for n in which {
        let (moof, traf) = trafs(&d, track)[n];
        let inside = (traf + 8, traf + number(&d, traf));
        let count: usize = find(&d, inside, b"trun").iter().map(|t| number(&d, t.0 + 12)).sum();
        let mut add = [&[0, 0, 0, 44][..], b"sgpd", &[1, 0, 0, 0], b"seig", &[0, 0, 0, 20, 0, 0, 0, 1, 0, 0, 1, 8], &bytes(kid)].concat();
        add.extend([&[0, 0, 0, 28][..], b"sbgp", &[0, 0, 0, 0], b"seig", &[0, 0, 0, 1], &(count as u32).to_be_bytes(), &[0, 1, 0, 1]].concat());
        insert(&mut d, moof, traf, inside.1, &add);
    }
    d
}
