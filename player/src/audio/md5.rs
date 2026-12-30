//! The sum that FLAC has over all audio (RFC 1321).

pub struct Md5 {
    state: [u32; 4],
    waiting: Vec<u8>,
    length: u64,
}

const TURNS: [[u32; 4]; 4] = [[7, 12, 17, 22], [5, 9, 14, 20], [4, 11, 16, 23], [6, 10, 15, 21]];

impl Md5 {
    pub fn new() -> Self {
        Self { state: [0x6745_2301, 0xefcd_ab89, 0x98ba_dcfe, 0x1032_5476], waiting: Vec::new(), length: 0 }
    }

    pub fn push(&mut self, data: &[u8]) {
        self.length += data.len() as u64;
        self.waiting.extend_from_slice(data);
        let waiting = std::mem::take(&mut self.waiting);
        let mut blocks = waiting.chunks_exact(64);
        blocks.by_ref().for_each(|b| self.block(b));
        self.waiting = blocks.remainder().to_vec();
    }

    pub fn finish(mut self) -> [u8; 16] {
        let length = self.length * 8;
        let zeros = (119 - self.waiting.len()) % 64;
        self.push(&[&[0x80], &vec![0; zeros][..], &length.to_le_bytes()].concat());
        let mut out = [0; 16];
        for (bytes, word) in out.chunks_exact_mut(4).zip(self.state) {
            bytes.copy_from_slice(&word.to_le_bytes());
        }
        out
    }

    fn block(&mut self, block: &[u8]) {
        let word = |n: usize| u32::from_le_bytes([block[4 * n], block[4 * n + 1], block[4 * n + 2], block[4 * n + 3]]);
        let [mut a, mut b, mut c, mut d] = self.state;
        for n in 0..64 {
            let (mixed, from) = match n / 16 {
                0 => (b & c | !b & d, n),
                1 => (d & b | !d & c, (5 * n + 1) % 16),
                2 => (b ^ c ^ d, (3 * n + 5) % 16),
                _ => (c ^ (b | !d), 7 * n % 16),
            };
            let sine = SINES[n];
            let sum = a.wrapping_add(mixed).wrapping_add(sine).wrapping_add(word(from));
            (a, d, c) = (d, c, b);
            b = b.wrapping_add(sum.rotate_left(TURNS[n / 16][n % 4]));
        }
        for (slot, value) in self.state.iter_mut().zip([a, b, c, d]) {
            *slot = slot.wrapping_add(value);
        }
    }
}

static SINES: std::sync::LazyLock<[u32; 64]> =
    std::sync::LazyLock::new(|| std::array::from_fn(|n| ((n as f64 + 1.0).sin().abs() * 4_294_967_296.0) as u32));

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exemplen_i_standarden() {
        for (text, sum) in [
            ("", 0xd41d_8cd9_8f00_b204_e980_0998_ecf8_427eu128),
            ("abc", 0x9001_5098_3cd2_4fb0_d696_3f7d_28e1_7f72),
            (
                "12345678901234567890123456789012345678901234567890123456789012345678901234567890",
                0x57ed_f4a2_2be3_c955_ac49_da2e_2107_b67a,
            ),
        ] {
            let mut md5 = Md5::new();
            text.as_bytes().chunks(7).for_each(|part| md5.push(part));
            assert_eq!(md5.finish(), sum.to_be_bytes());
        }
    }
}
