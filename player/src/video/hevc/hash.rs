//! The picture's checksum (ITU-T H.265, D.3.20): MD5 (RFC 1321), CRC
//! or a simple sum, computed for each color plane separately.
use super::frame::{Frame, FrameBuf, Samples};
use super::sei::PictureHash;

/// The table in RFC 1321: the integer part of 2^32 * abs( sin( i + 1 ) ).
static SINES: [u32; 64] = [
    0xd76aa478, 0xe8c7b756, 0x242070db, 0xc1bdceee, 0xf57c0faf, 0x4787c62a, 0xa8304613, 0xfd469501,
    0x698098d8, 0x8b44f7af, 0xffff5bb1, 0x895cd7be, 0x6b901122, 0xfd987193, 0xa679438e, 0x49b40821,
    0xf61e2562, 0xc040b340, 0x265e5a51, 0xe9b6c7aa, 0xd62f105d, 0x02441453, 0xd8a1e681, 0xe7d3fbc8,
    0x21e1cde6, 0xc33707d6, 0xf4d50d87, 0x455a14ed, 0xa9e3e905, 0xfcefa3f8, 0x676f02d9, 0x8d2a4c8a,
    0xfffa3942, 0x8771f681, 0x6d9d6122, 0xfde5380c, 0xa4beea44, 0x4bdecfa9, 0xf6bb4b60, 0xbebfbc70,
    0x289b7ec6, 0xeaa127fa, 0xd4ef3085, 0x04881d05, 0xd9d4d039, 0xe6db99e5, 0x1fa27cf8, 0xc4ac5665,
    0xf4292244, 0x432aff97, 0xab9423a7, 0xfc93a039, 0x655b59c3, 0x8f0ccc92, 0xffeff47d, 0x85845dd1,
    0x6fa87e4f, 0xfe2ce6e0, 0xa3014314, 0x4e0811a1, 0xf7537e82, 0xbd3af235, 0x2ad7d2bb, 0xeb86d391,
];

static TURNS: [u32; 16] = [7, 12, 17, 22, 5, 9, 14, 20, 4, 11, 16, 23, 6, 10, 15, 21];

pub struct Md5 {
    state: [u32; 4],
    block: [u8; 64],
    filled: usize,
    length: u64,
}

impl Default for Md5 {
    fn default() -> Self {
        Self::new()
    }
}

impl Md5 {
    pub fn new() -> Self {
        Self { state: [0x6745_2301, 0xefcd_ab89, 0x98ba_dcfe, 0x1032_5476], block: [0; 64], filled: 0, length: 0 }
    }

    fn round(state: &mut [u32; 4], block: &[u8]) {
        let mut words = [0u32; 16];
        for (word, bytes) in words.iter_mut().zip(block.chunks_exact(4)) {
            *word = u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
        }
        let [mut a, mut b, mut c, mut d] = *state;
        for i in 0..64 {
            let (mix, word) = match i >> 4 {
                0 => ((b & c) | (!b & d), i),
                1 => ((d & b) | (!d & c), (5 * i + 1) & 15),
                2 => (b ^ c ^ d, (3 * i + 5) & 15),
                _ => (c ^ (b | !d), (7 * i) & 15),
            };
            let sum = a.wrapping_add(mix).wrapping_add(SINES[i]).wrapping_add(words[word]);
            (a, d, c) = (d, c, b);
            b = b.wrapping_add(sum.rotate_left(TURNS[(i >> 4) * 4 + (i & 3)]));
        }
        for (state, value) in state.iter_mut().zip([a, b, c, d]) {
            *state = state.wrapping_add(value);
        }
    }

    pub fn update(&mut self, mut data: &[u8]) {
        self.length += data.len() as u64;
        if self.filled > 0 {
            let take = data.len().min(64 - self.filled);
            self.block[self.filled..self.filled + take].copy_from_slice(&data[..take]);
            self.filled += take;
            data = &data[take..];
            if self.filled < 64 {
                return;
            }
            Self::round(&mut self.state, &self.block);
            self.filled = 0;
        }
        let mut blocks = data.chunks_exact(64);
        for block in &mut blocks {
            Self::round(&mut self.state, block);
        }
        let rest = blocks.remainder();
        self.block[..rest.len()].copy_from_slice(rest);
        self.filled = rest.len();
    }

    pub fn finish(mut self) -> [u8; 16] {
        let bits = self.length.wrapping_mul(8);
        self.update(&[0x80]);
        while self.filled != 56 {
            self.update(&[0]);
        }
        self.update(&bits.to_le_bytes());
        let mut out = [0; 16];
        for (bytes, word) in out.chunks_exact_mut(4).zip(self.state) {
            bytes.copy_from_slice(&word.to_le_bytes());
        }
        out
    }
}

impl FrameBuf {
    /// Goes through a plane row by row like pictureData (D-22): one byte per
    /// pixel, or two with the low one first when the plane has more than eight bits.
    fn plane_bytes(&self, index: usize, mut each: impl FnMut(&[u8])) {
        let plane = self.samples(index);
        let wide = if index == 0 { self.format.depth_luma } else { self.format.depth_chroma } > 8;
        let mut line = Vec::new();
        for y in 0..plane.height {
            let at = y * plane.stride;
            match plane.samples {
                Samples::U8(samples) => each(&samples[at..at + plane.width]),
                Samples::U16(samples) => {
                    line.clear();
                    let row = &samples[at..at + plane.width];
                    if wide {
                        line.extend(row.iter().flat_map(|sample| sample.to_le_bytes()));
                    } else {
                        line.extend(row.iter().map(|&sample| sample as u8));
                    }
                    each(&line);
                }
            }
        }
    }

    fn planes(&self) -> usize {
        if self.format.chroma == 0 { 1 } else { 3 }
    }

    pub(super) fn md5(&self) -> Vec<[u8; 16]> {
        (0..self.planes())
            .map(|index| {
                let mut md5 = Md5::new();
                self.plane_bytes(index, |bytes| md5.update(bytes));
                md5.finish()
            })
            .collect()
    }

    /// (D-24)
    pub(super) fn crc(&self) -> Vec<u16> {
        (0..self.planes())
            .map(|index| {
                let mut crc = 0xffffu32;
                let mut feed = |byte: u8| {
                    for bit in (0..8).rev() {
                        let top = crc >> 15 & 1;
                        crc = ((crc << 1 | u32::from(byte >> bit & 1)) & 0xffff) ^ (top * 0x1021);
                    }
                };
                self.plane_bytes(index, |bytes| bytes.iter().for_each(|&byte| feed(byte)));
                feed(0);
                feed(0);
                crc as u16
            })
            .collect()
    }

    /// (D-25)
    pub(super) fn checksum(&self) -> Vec<u32> {
        (0..self.planes())
            .map(|index| {
                let wide = if index == 0 { self.format.depth_luma } else { self.format.depth_chroma } > 8;
                let step = if wide { 2 } else { 1 };
                let (mut sum, mut y) = (0u32, 0u32);
                self.plane_bytes(index, |bytes| {
                    for (x, sample) in bytes.chunks_exact(step).enumerate() {
                        let x = x as u32;
                        let mask = (x & 0xff) ^ (y & 0xff) ^ (x >> 8) ^ (y >> 8);
                        for &byte in sample {
                            sum = sum.wrapping_add(u32::from(byte) ^ mask);
                        }
                    }
                    y += 1;
                });
                sum
            })
            .collect()
    }

    /// Does the picture match the checksum that the stream sent along?
    pub(super) fn matches(&self, hash: &PictureHash) -> bool {
        match hash {
            PictureHash::Md5(sums) => *sums == self.md5(),
            PictureHash::Crc(sums) => *sums == self.crc(),
            PictureHash::Checksum(sums) => *sums == self.checksum(),
        }
    }
}

impl Frame {
    /// MD5 for each plane of the whole coded picture, as in the picture's
    /// checksum (D.3.20).
    pub fn md5(&self) -> Vec<[u8; 16]> {
        self.buf().md5()
    }

    pub fn crc(&self) -> Vec<u16> {
        self.buf().crc()
    }

    pub fn checksum(&self) -> Vec<u32> {
        self.buf().checksum()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hex(sum: [u8; 16]) -> String {
        sum.iter().map(|byte| format!("{byte:02x}")).collect()
    }

    #[test]
    fn md5_ger_provvardena_i_rfc_1321() {
        assert_eq!(hex(Md5::new().finish()), "d41d8cd98f00b204e9800998ecf8427e");
        let mut md5 = Md5::new();
        md5.update(b"abc");
        assert_eq!(hex(md5.finish()), "900150983cd24fb0d6963f7d28e17f72");
        let mut md5 = Md5::new();
        md5.update(b"1234567890123456789012345678901234567890");
        md5.update(b"1234567890123456789012345678901234567890");
        assert_eq!(hex(md5.finish()), "57edf4a22be3c955ac49da2e2107b67a");
    }
}
