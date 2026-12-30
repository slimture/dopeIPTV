//! AES (FIPS 197 and SP 800-38A) chained and as a counter. HLS, DASH and SRT encrypt
//! their segments this way. The tables are computed when the code is built.

const fn times(a: u8, b: u8) -> u8 {
    let (mut a, mut b, mut sum) = (a, b, 0);
    while b != 0 {
        if b & 1 != 0 {
            sum ^= a;
        }
        a = a << 1 ^ if a & 0x80 != 0 { 0x1b } else { 0 };
        b >>= 1;
    }
    sum
}

const fn substitution() -> [u8; 256] {
    let mut out = [0; 256];
    let mut i = 0;
    while i < 256 {
        // The inverse in the field is the number raised to 254.
        let (mut inverse, mut n) = (1, 0);
        while n < 254 {
            inverse = times(inverse, i as u8);
            n += 1;
        }
        let b = inverse;
        out[i] = b ^ b.rotate_left(1) ^ b.rotate_left(2) ^ b.rotate_left(3) ^ b.rotate_left(4) ^ 0x63;
        i += 1;
    }
    out
}

const fn inverted(forward: &[u8; 256]) -> [u8; 256] {
    let mut out = [0; 256];
    let mut i = 0;
    while i < 256 {
        out[forward[i] as usize] = i as u8;
        i += 1;
    }
    out
}

/// InvMixColumns for a byte at the top of the column.
const fn mixing() -> [u32; 256] {
    let mut out = [0; 256];
    let mut i = 0;
    while i < 256 {
        let b = i as u8;
        out[i] = u32::from_be_bytes([times(b, 14), times(b, 9), times(b, 13), times(b, 11)]);
        i += 1;
    }
    out
}

#[allow(long_running_const_eval)]
static SBOX: [u8; 256] = substitution();
#[allow(long_running_const_eval)]
static INVERSE: [u8; 256] = inverted(&substitution());
static MIX: [u32; 256] = mixing();

fn mix(column: u32) -> u32 {
    let [a, b, c, d] = column.to_be_bytes().map(|b| MIX[usize::from(b)]);
    a ^ b.rotate_right(8) ^ c.rotate_right(16) ^ d.rotate_right(24)
}

/// The key expanded to one per round (FIPS 197, 5.2).
fn expand(key: &[u8]) -> Keys {
    let size = key.len() / 4;
    assert!(matches!(key.len(), 16 | 24 | 32), "there are no keys of that length");
    let mut words = [0u32; 4 * MOST];
    for (word, bytes) in words.iter_mut().zip(key.chunks_exact(4)) {
        *word = u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
    }
    let mut round = 1;
    for i in size..words.len() {
        let mut word = words[i - 1];
        if i % size == 0 {
            let bytes = word.rotate_left(8).to_be_bytes().map(|b| SBOX[usize::from(b)]);
            word = u32::from_be_bytes(bytes) ^ u32::from(round) << 24;
            round = times(round, 2);
        } else if size == 8 && i % 8 == 4 {
            word = u32::from_be_bytes(word.to_be_bytes().map(|b| SBOX[usize::from(b)]));
        }
        words[i] = words[i - size] ^ word;
    }
    Keys { each: std::array::from_fn(|round| std::array::from_fn(|i| words[4 * round + i])), last: size + 6 }
}

/// The most rounds there can be, plus one.
const MOST: usize = 15;

/// One key for each round. `last` is the last one used.
struct Keys {
    each: [[u32; 4]; MOST],
    last: usize,
}

fn words(block: &[u8; 16]) -> [u32; 4] {
    std::array::from_fn(|i| u32::from_be_bytes([block[4 * i], block[4 * i + 1], block[4 * i + 2], block[4 * i + 3]]))
}

fn bytes(words: [u32; 4]) -> [u8; 16] {
    std::array::from_fn(|i| words[i / 4].to_be_bytes()[i % 4])
}

/// Encrypts a block (FIPS 197, 5.1).
pub struct Aes {
    keys: Keys,
}

impl Aes {
    /// The key is 16, 24 or 32 bytes.
    pub fn new(key: &[u8]) -> Self {
        Self { keys: expand(key) }
    }

    pub fn lock(&self, block: &[u8; 16]) -> [u8; 16] {
        let start = words(block);
        let mut state: [u32; 4] = std::array::from_fn(|i| start[i] ^ self.keys.each[0][i]);
        for (round, key) in self.keys.each[..=self.keys.last].iter().enumerate().skip(1) {
            state = std::array::from_fn(|i| {
                // The rows are shifted to the left.
                let byte = |row: usize| SBOX[(state[(i + row) % 4] >> (24 - 8 * row) & 0xff) as usize];
                let column = u32::from_be_bytes([byte(0), byte(1), byte(2), byte(3)]);
                // MixColumns: 2, 3, 1 and 1, computed on four bytes at once.
                let double = (column & 0x7f7f_7f7f) << 1 ^ (column >> 7 & 0x0101_0101) * 0x1b;
                let mixed = double ^ (double ^ column).rotate_left(8) ^ column.rotate_left(16) ^ column.rotate_left(24);
                (if round < self.keys.last { mixed } else { column }) ^ key[i]
            });
        }
        bytes(state)
    }
}

/// The counter mode in ISO 23001-7: only the last eight bytes are counted up. Encrypts and decrypts.
pub struct Ctr {
    aes: Aes,
    counter: [u8; 16],
    stream: [u8; 16],
    used: usize,
}

impl Ctr {
    pub fn new(key: &[u8], iv: [u8; 16]) -> Self {
        Self { aes: Aes::new(key), counter: iv, stream: [0; 16], used: 16 }
    }

    pub fn apply(&mut self, data: &mut [u8]) {
        for byte in data {
            if self.used == 16 {
                self.stream = self.aes.lock(&self.counter);
                let count = u64::from_be_bytes(self.counter[8..].try_into().unwrap()).wrapping_add(1);
                self.counter[8..].copy_from_slice(&count.to_be_bytes());
                self.used = 0;
            }
            *byte ^= self.stream[self.used];
            self.used += 1;
        }
    }
}

/// Decrypts a stream, 16 bytes at a time.
pub struct Cbc {
    /// The keys in the order they are used, for the reverse direction (FIPS 197, 5.3.5).
    keys: Keys,
    before: [u8; 16],
}

impl Cbc {
    pub fn new(key: &[u8], iv: [u8; 16]) -> Self {
        let forward = expand(key);
        let last = forward.last;
        let each = std::array::from_fn(|round| {
            let key = forward.each[last.saturating_sub(round)];
            if round == 0 || round >= last { key } else { key.map(mix) }
        });
        Self { keys: Keys { each, last }, before: iv }
    }

    /// Starts over with the same key.
    pub fn restart(&mut self, iv: [u8; 16]) {
        self.before = iv;
    }

    fn block(&self, block: &[u8; 16]) -> [u8; 16] {
        let start = words(block);
        let mut state: [u32; 4] = std::array::from_fn(|i| start[i] ^ self.keys.each[0][i]);
        for (round, key) in self.keys.each[..=self.keys.last].iter().enumerate().skip(1) {
            state = std::array::from_fn(|i| {
                // The rows are shifted to the right, hence different columns.
                let byte = |row: usize| INVERSE[(state[(i + 4 - row) % 4] >> (24 - 8 * row) & 0xff) as usize];
                let column = u32::from_be_bytes([byte(0), byte(1), byte(2), byte(3)]);
                (if round < self.keys.last { mix(column) } else { column }) ^ key[i]
            });
        }
        bytes(state)
    }

    /// `data` must be whole blocks.
    pub fn decrypt(&mut self, data: &mut [u8]) {
        for part in data.chunks_exact_mut(16) {
            let locked: [u8; 16] = part.try_into().unwrap();
            let plain = self.block(&locked);
            for ((out, plain), before) in part.iter_mut().zip(plain).zip(self.before) {
                *out = plain ^ before;
            }
            self.before = locked;
        }
    }
}

/// What must come first when a wrapped key can be opened (RFC 3394, 2.2.3.1).
const WRAPPED: u64 = 0xa6a6_a6a6_a6a6_a6a6;

fn half(data: &[u8]) -> u64 {
    data.iter().take(8).fold(0, |sum, b| sum << 8 | u64::from(*b))
}

/// Wraps a key with another (RFC 3394). `data` is a multiple of eight bytes, at least 16.
pub fn wrap(key: &[u8], data: &[u8]) -> Vec<u8> {
    let (aes, count) = (Aes::new(key), data.len() / 8);
    let (mut check, mut parts) = (WRAPPED, data.chunks_exact(8).map(half).collect::<Vec<_>>());
    for step in 0..6 * count {
        let at = step % count;
        let out = aes.lock(&(u128::from(check) << 64 | u128::from(parts[at])).to_be_bytes());
        (check, parts[at]) = (half(&out) ^ (step as u64 + 1), half(&out[8..]));
    }
    [&[check][..], &parts].concat().iter().flat_map(|p| p.to_be_bytes()).collect()
}

/// Opens it again. `None` when the key is wrong or something is damaged.
pub fn unwrap(key: &[u8], data: &[u8]) -> Option<Vec<u8>> {
    let (check, parts) = data.split_at_checked(8).filter(|d| d.1.len() >= 16 && d.1.len() % 8 == 0)?;
    let (cbc, count) = (Cbc::new(key, [0; 16]), parts.len() / 8);
    let (mut check, mut parts) = (half(check), parts.chunks_exact(8).map(half).collect::<Vec<_>>());
    for step in (0..6 * count).rev() {
        let at = step % count;
        let out = cbc.block(&(u128::from(check ^ (step as u64 + 1)) << 64 | u128::from(parts[at])).to_be_bytes());
        (check, parts[at]) = (half(&out), half(&out[8..]));
    }
    (check == WRAPPED).then(|| parts.iter().flat_map(|p| p.to_be_bytes()).collect())
}

/// How much padding (PKCS #7) there is at the end, if it is valid.
pub fn padding(last: &[u8]) -> Option<usize> {
    let count = usize::from(*last.last()?);
    let ok = (1..=16).contains(&count) && last.len() >= count && last[last.len() - count..].iter().all(|b| usize::from(*b) == count);
    ok.then_some(count)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hex(text: &str) -> Vec<u8> {
        (0..text.len() / 2).map(|i| u8::from_str_radix(&text[2 * i..2 * i + 2], 16).unwrap()).collect()
    }

    fn decrypt(key: &str, iv: &str, data: &str) -> Vec<u8> {
        let mut data = hex(data);
        Cbc::new(&hex(key), hex(iv).try_into().unwrap()).decrypt(&mut data);
        data
    }

    #[test]
    fn nists_exempel() {
        let zero = "00000000000000000000000000000000";
        // FIPS 197, appendix B and C.1.
        assert_eq!(
            decrypt("2b7e151628aed2a6abf7158809cf4f3c", zero, "3925841d02dc09fbdc118597196a0b32"),
            hex("3243f6a8885a308d313198a2e0370734")
        );
        assert_eq!(
            decrypt("000102030405060708090a0b0c0d0e0f", zero, "69c4e0d86a7b0430d8cdb78070b4c55a"),
            hex("00112233445566778899aabbccddeeff")
        );
        // SP 800-38A, F.2.2.
        assert_eq!(
            decrypt(
                "2b7e151628aed2a6abf7158809cf4f3c",
                "000102030405060708090a0b0c0d0e0f",
                "7649abac8119b246cee98e9b12e9197d5086cb9b507219ee95db113a917678b2\
                 73bed6b8e3c1743b7116e69e222295163ff1caa1681fac09120eca307586e1a7"
            ),
            hex(
                "6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51\
                 30c81c46a35ce411e5fbc1191a0a52eff69f2445df4f9b17ad2b417be66c3710"
            )
        );
    }

    #[test]
    fn laser_och_raknar() {
        let key = hex("2b7e151628aed2a6abf7158809cf4f3c");
        let plain: [u8; 16] = hex("3243f6a8885a308d313198a2e0370734").try_into().unwrap();
        assert_eq!(Aes::new(&key).lock(&plain).to_vec(), hex("3925841d02dc09fbdc118597196a0b32"));
        // SP 800-38A, F.5.1.
        let mut data = hex("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51");
        let mut ctr = Ctr::new(&key, hex("f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff").try_into().unwrap());
        let (a, b) = data.split_at_mut(5);
        ctr.apply(a);
        ctr.apply(b);
        assert_eq!(data, hex("874d6191b620e3261bef6864990db6ce9806f66b7970fdff8617187bb9fffdff"));
    }

    /// FIPS 197, C.2 and C.3, and RFC 3394, 4.1, 4.2, 4.3 and 4.6.
    #[test]
    fn langre_nycklar_och_lasta_nycklar() {
        let all = hex("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f");
        let plain = hex("00112233445566778899aabbccddeeff");
        for (length, locked) in [(24, "dda97ca4864cdfe06eaf70a0ec0d7191"), (32, "8ea2b7ca516745bfeafc49904b496089")] {
            let out = Aes::new(&all[..length]).lock(&plain[..].try_into().unwrap());
            assert_eq!(out.to_vec(), hex(locked));
            let mut back = out;
            Cbc::new(&all[..length], [0; 16]).decrypt(&mut back);
            assert_eq!(back.to_vec(), plain);
        }
        let long = [&plain[..], &all[..16]].concat();
        for (length, data, locked) in [
            (16, &plain, "1fa68b0a8112b447aef34bd8fb5a7b829d3e862371d2cfe5"),
            (24, &plain, "96778b25ae6ca435f92b5b97c050aed2468ab8a17ad84e5d"),
            (32, &plain, "64e8c3f9ce0f5ba263e9777905818a2a93c8191e7d6e8ae7"),
            (32, &long, "28c9f404c4b810f4cbccb35cfb87f8263f5786e2d80ed326cbc7f0e71a99f43bfb988b9b7a02dd21"),
        ] {
            let ours = wrap(&all[..length], data);
            assert_eq!(ours, hex(locked), "{length}");
            assert_eq!(unwrap(&all[..length], &ours).as_ref(), Some(data));
            let mut broken = ours;
            broken[9] ^= 1;
            assert_eq!(unwrap(&all[..length], &broken), None);
        }
        assert_eq!((unwrap(&all, &[]), unwrap(&all, &[0; 16]), unwrap(&all, &[0; 25])), (None, None, None));
    }

    #[test]
    fn utfyllnaden() {
        assert_eq!(padding(&[1, 2, 3, 1]), Some(1));
        assert_eq!(padding(&[16; 16]), Some(16));
        for wrong in [&[][..], &[0], &[1, 3, 3], &[2, 1, 2], &[17; 17]] {
            assert_eq!(padding(wrong), None, "{wrong:?}");
        }
    }
}
