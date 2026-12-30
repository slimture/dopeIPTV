//! Protection against errors (EN 300 706, chapter 8). Bytes have their first bit lowest.

/// Seven bits, or nothing when a bit is wrong.
pub fn parity(byte: u8) -> Option<u8> {
    (byte.count_ones() % 2 == 1).then_some(byte & 0x7f)
}

/// Four bits. One error is corrected, two are detected.
pub fn four(byte: u8) -> Option<u8> {
    let odd = |mask: u8| (byte & mask).count_ones() % 2 == 1;
    // P1 D1 P2 D2 P3 D3 P4 D4, with P1 lowest.
    let checks = [odd(0b1010_0011), odd(0b1000_1110), odd(0b0011_1010)];
    let mut fixed = byte;
    if checks.contains(&false) {
        if odd(0xff) {
            return None;
        }
        fixed ^= match checks {
            [false, false, false] => 0x02,
            [false, false, true] => 0x80,
            [false, true, false] => 0x20,
            [true, false, false] => 0x08,
            // Only a protection bit is wrong.
            _ => 0,
        };
    }
    Some(fixed >> 1 & 1 | fixed >> 2 & 2 | fixed >> 3 & 4 | fixed >> 4 & 8)
}

/// Two groups of four, the lowest first.
pub fn eight(d: &[u8]) -> Option<u8> {
    Some(four(d[0])? | four(d[1])? << 4)
}

/// Eighteen bits from three bytes. One error is corrected, two are detected.
pub fn triplet(d: &[u8]) -> Option<u32> {
    let mut word = u32::from(d[0]) | u32::from(d[1]) << 8 | u32::from(d[2]) << 16;
    // Tests A to E: the bits whose number, counted from one, has that bit set.
    let wrong = (0..5).fold(0, |wrong, test| {
        let ones = (1..=23).filter(|n| n >> test & 1 == 1 && word >> (n - 1) & 1 == 1).count();
        if ones % 2 == 1 { wrong } else { wrong | 1 << test }
    });
    if wrong != 0 {
        if word.count_ones() % 2 == 1 || wrong > 23 {
            return None;
        }
        word ^= 1 << (wrong - 1);
    }
    Some(word >> 2 & 1 | word >> 3 & 0xe | word >> 4 & 0x7f0 | word >> 5 & 0x3f800)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// According to 8.2, written separately so that the reader does not check itself.
    fn protect_four(value: u8) -> u8 {
        let d = |n: u8| value >> (n - 1) & 1;
        let p1 = 1 ^ d(1) ^ d(3) ^ d(4);
        let p2 = 1 ^ d(1) ^ d(2) ^ d(4);
        let p3 = 1 ^ d(1) ^ d(2) ^ d(3);
        let p4 = 1 ^ p1 ^ d(1) ^ p2 ^ d(2) ^ p3 ^ d(3) ^ d(4);
        [p1, d(1), p2, d(2), p3, d(3), p4, d(4)].iter().rev().fold(0, |v, b| v << 1 | b)
    }

    /// According to 8.3.
    fn protect_triplet(value: u32) -> [u8; 3] {
        let sum = |list: &[u32]| list.iter().fold(1, |v, n| v ^ value >> (n - 1) & 1);
        let d = |n: u32| value >> (n - 1) & 1;
        let p1 = sum(&[1, 2, 4, 5, 7, 9, 11, 12, 14, 16, 18]);
        let p2 = sum(&[1, 3, 4, 6, 7, 10, 11, 13, 14, 17, 18]);
        let p3 = sum(&[2, 3, 4, 8, 9, 10, 11, 15, 16, 17, 18]);
        let p4 = sum(&[5, 6, 7, 8, 9, 10, 11]);
        let p5 = sum(&[12, 13, 14, 15, 16, 17, 18]);
        let mut bits = vec![p1, p2, d(1), p3, d(2), d(3), d(4), p4];
        bits.extend((5..=11).map(d));
        bits.push(p5);
        bits.extend((12..=18).map(d));
        bits.push(bits.iter().fold(1, |v, b| v ^ b));
        let word = bits.iter().rev().fold(0, |v, b| v << 1 | b);
        [word as u8, (word >> 8) as u8, (word >> 16) as u8]
    }

    #[test]
    fn fyra_bitar_med_alla_enkla_och_dubbla_fel() {
        for value in 0..16 {
            let good = protect_four(value);
            assert_eq!(four(good), Some(value));
            for a in 0..8 {
                assert_eq!(four(good ^ 1 << a), Some(value), "{value} {a}");
                for b in 0..a {
                    assert_eq!(four(good ^ 1 << a ^ 1 << b), None, "{value} {a} {b}");
                }
            }
        }
    }

    #[test]
    fn arton_bitar_med_alla_enkla_och_dubbla_fel() {
        for value in (0..1 << 18).step_by(97) {
            let good = protect_triplet(value);
            assert_eq!(triplet(&good), Some(value));
            let flip = |mut d: [u8; 3], n: usize| {
                d[n / 8] ^= 1 << (n % 8);
                d
            };
            for a in 0..24 {
                assert_eq!(triplet(&flip(good, a)), Some(value), "{value} {a}");
                for b in 0..a {
                    assert_eq!(triplet(&flip(flip(good, a), b)), None, "{value} {a} {b}");
                }
            }
        }
    }
}
