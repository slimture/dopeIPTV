//! SHA-1 and SHA-256 (FIPS 180-4), HMAC (RFC 2104) and PBKDF2 (RFC 8018). For passwords in HTTP and
//! SRT, never to protect anything on their own.

/// Pads `data` to whole blocks, with the length last.
fn blocks(data: &[u8]) -> Vec<u8> {
    let mut all = data.to_vec();
    all.push(0x80);
    all.resize((all.len() + 8).next_multiple_of(64) - 8, 0);
    all.extend((data.len() as u64 * 8).to_be_bytes());
    all
}

fn word(block: &[u8], at: usize) -> u32 {
    u32::from_be_bytes([block[4 * at], block[4 * at + 1], block[4 * at + 2], block[4 * at + 3]])
}

pub fn sha1(data: &[u8]) -> [u8; 20] {
    let mut state = [0x6745_2301u32, 0xefcd_ab89, 0x98ba_dcfe, 0x1032_5476, 0xc3d2_e1f0];
    for block in blocks(data).chunks_exact(64) {
        let mut w = [0u32; 80];
        for i in 0..80 {
            w[i] = if i < 16 { word(block, i) } else { (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1) };
        }
        let [mut a, mut b, mut c, mut d, mut e] = state;
        for (i, w) in w.iter().enumerate() {
            let (mixed, add) = match i / 20 {
                0 => (b & c | !b & d, 0x5a82_7999),
                1 => (b ^ c ^ d, 0x6ed9_eba1),
                2 => (b & c | b & d | c & d, 0x8f1b_bcdc),
                _ => (b ^ c ^ d, 0xca62_c1d6u32),
            };
            let next = a.rotate_left(5).wrapping_add(mixed).wrapping_add(e).wrapping_add(add).wrapping_add(*w);
            (e, d, c, b, a) = (d, c, b.rotate_left(30), a, next);
        }
        state = std::array::from_fn(|i| state[i].wrapping_add([a, b, c, d, e][i]));
    }
    std::array::from_fn(|i| state[i / 4].to_be_bytes()[i % 4])
}

/// The first 32 bits of the fraction in the root of the first primes, square or cube.
const fn roots<const N: usize>(cube: bool) -> [u32; N] {
    let (mut out, mut found, mut n) = ([0; N], 0, 2u128);
    while found < N {
        let (mut prime, mut d) = (true, 2);
        while d * d <= n {
            prime &= !n.is_multiple_of(d);
            d += 1;
        }
        if prime {
            // The integer root of n times 2^64 (2^96) is the root of n with 32 bits of fraction.
            let wanted = n << if cube { 96 } else { 64 };
            let (mut low, mut high) = (0u128, 1u128 << 40);
            while high - low > 1 {
                let middle = (low + high) / 2;
                let power = middle * middle * if cube { middle } else { 1 };
                if power <= wanted { low = middle } else { high = middle }
            }
            out[found] = low as u32;
            found += 1;
        }
        n += 1;
    }
    out
}

#[allow(long_running_const_eval)]
static ADDED: [u32; 64] = roots(true);
static START: [u32; 8] = roots(false);

pub fn sha256(data: &[u8]) -> [u8; 32] {
    let mut state = START;
    for block in blocks(data).chunks_exact(64) {
        let mut w = [0u32; 64];
        for i in 0..64 {
            w[i] = if i < 16 {
                word(block, i)
            } else {
                let (a, b) = (w[i - 15], w[i - 2]);
                let a = a.rotate_right(7) ^ a.rotate_right(18) ^ a >> 3;
                let b = b.rotate_right(17) ^ b.rotate_right(19) ^ b >> 10;
                w[i - 16].wrapping_add(a).wrapping_add(w[i - 7]).wrapping_add(b)
            };
        }
        let mut s = state;
        for i in 0..64 {
            let [a, b, c, d, e, f, g, h] = s;
            let one = h
                .wrapping_add(e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25))
                .wrapping_add(e & f ^ !e & g)
                .wrapping_add(ADDED[i])
                .wrapping_add(w[i]);
            let two = (a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22)).wrapping_add(a & b ^ a & c ^ b & c);
            s = [one.wrapping_add(two), a, b, c, d.wrapping_add(one), e, f, g];
        }
        state = std::array::from_fn(|i| state[i].wrapping_add(s[i]));
    }
    std::array::from_fn(|i| state[i / 4].to_be_bytes()[i % 4])
}

fn hmac(key: &[u8], data: &[u8]) -> [u8; 20] {
    let mut block = [0; 64];
    if key.len() > 64 { block[..20].copy_from_slice(&sha1(key)) } else { block[..key.len()].copy_from_slice(key) }
    let inner = sha1(&[&block.map(|b| b ^ 0x36)[..], data].concat());
    sha1(&[&block.map(|b| b ^ 0x5c)[..], &inner].concat())
}

/// A key from a password, with HMAC-SHA-1.
pub fn pbkdf2(password: &[u8], salt: &[u8], rounds: usize, length: usize) -> Vec<u8> {
    let mut out = Vec::new();
    for part in 1u32.. {
        let mut last = hmac(password, &[salt, &part.to_be_bytes()].concat());
        let mut sum = last;
        for _ in 1..rounds {
            last = hmac(password, &last);
            sum.iter_mut().zip(last).for_each(|(s, l)| *s ^= l);
        }
        out.extend(sum);
        if out.len() >= length {
            break;
        }
    }
    out.truncate(length);
    out
}

pub fn hex(data: &[u8]) -> String {
    data.iter().map(|b| format!("{b:02x}")).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exemplen_i_standarderna() {
        let long = b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq";
        assert_eq!(hex(&sha1(b"abc")), "a9993e364706816aba3e25717850c26c9cd0d89d");
        assert_eq!(hex(&sha1(long)), "84983e441c3bd26ebaae4aa1f95129e5e54670f1");
        assert_eq!(hex(&sha256(b"abc")), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        assert_eq!(hex(&sha256(long)), "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1");
        assert_eq!(hex(&sha256(b"")), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
        for length in 0..200 {
            assert_eq!(blocks(&vec![1; length]).len(), (length + 9).next_multiple_of(64), "{length}");
        }
        // RFC 2202, 1, 2 and 6, and RFC 6070.
        assert_eq!(hex(&hmac(&[0x0b; 20], b"Hi There")), "b617318655057264e28bc0b6fb378c8ef146be00");
        assert_eq!(hex(&hmac(b"Jefe", b"what do ya want for nothing?")), "effcdf6ae5eb2fa2d27416d5f184df9c259a7c79");
        assert_eq!(hex(&hmac(&[0xaa; 80], b"Test Using Larger Than Block-Size Key - Hash Key First")), "aa4ae5e15272d00e95705637ce8a3b55ed402112");
        assert_eq!(hex(&pbkdf2(b"password", b"salt", 1, 20)), "0c60c80f961f0e71f3a9b524af6012062fe037a6");
        assert_eq!(hex(&pbkdf2(b"password", b"salt", 4096, 20)), "4b007901b765489abead49d926f721d065a429c1");
        assert_eq!(hex(&pbkdf2(b"passwordPASSWORDpassword", b"saltSALTsaltSALTsaltSALTsaltSALTsalt", 4096, 25)), "3d2eec4fe41c849b80c8d83662c0e44a8b291a964cf2f07038");
    }
}
