//! Rebuilds an ordinary AVI: the chunks in another order, and text files in streams of their own.
//! FFmpeg can read such files but not write them.

fn u32_at(data: &[u8], at: usize) -> usize {
    u32::from_le_bytes(data[at..at + 4].try_into().unwrap()) as usize
}

pub fn sized(name: &[u8], body: &[u8]) -> Vec<u8> {
    let mut out = [name, &(body.len() as u32).to_le_bytes(), body].concat();
    out.extend(vec![0; body.len() % 2]);
    out
}

/// A text file as it is stored in an AVI.
pub fn gab2(name: &str, file: &[u8]) -> Vec<u8> {
    let name: Vec<u8> = name.encode_utf16().chain([0]).flat_map(u16::to_le_bytes).collect();
    let part = |kind: u16, body: &[u8]| [&kind.to_le_bytes()[..], &(body.len() as u32).to_le_bytes(), body].concat();
    [&b"GAB2\0"[..], &part(2, &name), &part(4, file)].concat()
}

/// The number of the stream and the whole chunk, for each one in "movi".
type Chunks = Vec<(usize, Vec<u8>)>;

/// `order` may rearrange the chunks. The texts are put first of all.
pub fn rebuild(data: &[u8], texts: &[Vec<u8>], order: impl FnOnce(&mut Chunks)) -> Vec<u8> {
    let movi = data.windows(4).position(|w| w == b"movi").unwrap();
    let mut chunks = Chunks::new();
    let mut at = movi + 4;
    while at < movi + u32_at(data, movi - 4) {
        let size = u32_at(data, at + 4);
        chunks.push((usize::from(data[at + 1] - b'0'), sized(&data[at..at + 4], &data[at + 8..at + 8 + size])));
        at += 8 + size + size % 2;
    }
    order(&mut chunks);
    let mut header = data[20..20 + u32_at(data, 16)].to_vec();
    let streams = header.windows(4).filter(|w| w == b"strl").count();
    for (n, text) in texts.iter().enumerate() {
        let mut strh = b"txts".to_vec();
        strh.extend([0; 16]);
        [1u32, 1, 0, 1].iter().for_each(|v| strh.extend(v.to_le_bytes()));
        strh.extend([0; 20]);
        header.extend(sized(b"LIST", &[b"strl".to_vec(), sized(b"strh", &strh), sized(b"strf", &[])].concat()));
        chunks.insert(n, (streams + n, sized(format!("{:02}tx", streams + n).as_bytes(), text)));
    }
    let (mut body, mut index) = (b"movi".to_vec(), Vec::new());
    for (stream, chunk) in &chunks {
        // The key frame flag is in the old index, but also in the picture.
        let key = chunk[..].windows(5).any(|w| w[..4] == [0, 0, 1, 0xb6] && w[4] >> 6 == 0) || *stream > 0;
        index.extend_from_slice(&chunk[..4]);
        for value in [u32::from(key) << 4, body.len() as u32, u32_at(chunk, 4) as u32] {
            index.extend(value.to_le_bytes());
        }
        body.extend(chunk);
    }
    let all = [b"AVI ".to_vec(), sized(b"LIST", &header), sized(b"LIST", &body), sized(b"idx1", &index)].concat();
    sized(b"RIFF", &all)
}

/// First all video and then all audio, or the other way around.
pub fn unmixed(data: &[u8], sound_first: bool) -> Vec<u8> {
    rebuild(data, &[], |chunks| chunks.sort_by_key(|c| if sound_first { std::cmp::Reverse(c.0) } else { std::cmp::Reverse(100 - c.0) }))
}
