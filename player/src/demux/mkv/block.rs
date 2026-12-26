//! Innehållet i ett block: flera ramar i samma, och packade ramar.
use super::ebml::{Elements, uint, vint};
use crate::demux::inflate;

/// Några bytes till 256 ramar per block: det får inte växa hur mycket som helst.
const MAX_STRIPPED: usize = 1024;

/// Var varje ram ligger, enligt RFC 9559 kapitel 10.3. Inget om det inte går ihop.
pub fn frames(data: &[u8], lacing: u8) -> Option<Vec<&[u8]>> {
    if lacing == 0 {
        return Some(vec![data]);
    }
    let (&count, mut data) = data.split_first()?;
    let count = usize::from(count) + 1;
    let mut sizes = Vec::with_capacity(count);
    match lacing {
        1 => {
            for _ in 1..count {
                let mut size = 0;
                loop {
                    let (&byte, rest) = data.split_first()?;
                    data = rest;
                    size += usize::from(byte);
                    if byte != 255 {
                        break;
                    }
                }
                sizes.push(size);
            }
        }
        2 => {
            if !data.len().is_multiple_of(count) {
                return None;
            }
            sizes.resize(count - 1, data.len() / count);
        }
        _ => {
            let mut size = 0i64;
            for n in 1..count {
                // Alla ettor är ett vanligt tal här, inte "okänd längd".
                let (value, length) = vint(data).ok()??;
                let bits = 7 * length as u32;
                let value = value.unwrap_or((1 << bits) - 1) as i64;
                size = if n == 1 { value } else { size + value - ((1 << (bits - 1)) - 1) };
                sizes.push(usize::try_from(size).ok().filter(|&s| s <= data.len())?);
                data = &data[length..];
            }
        }
    }
    let mut frames = Vec::with_capacity(count);
    for size in sizes {
        let (frame, rest) = data.split_at_checked(size)?;
        frames.push(frame);
        data = rest;
    }
    frames.push(data);
    Some(frames)
}

/// Det första tillägget bredvid ett block. WebVTT lägger placeringen där.
pub fn addition(data: &[u8]) -> &[u8] {
    for (_, more) in Elements(data).filter(|e| e.0 == 0xa6) {
        let find = |wanted| Elements(more).find(|e| e.0 == wanted).map(|e| e.1);
        if find(0xee).and_then(uint).unwrap_or(1) == 1 {
            return find(0xa5).unwrap_or(&[]);
        }
    }
    &[]
}

#[derive(Clone)]
pub struct Encoding {
    pub frames: bool,
    pub private: bool,
    method: Method,
}

#[derive(Clone)]
enum Method {
    Zlib,
    /// Samma bytes har tagits bort från början av varje ram.
    Stripped(Vec<u8>),
}

impl Encoding {
    /// I den ordning de ska göras ogjorda. Inget om någon av dem inte går.
    pub fn list(data: &[u8]) -> Option<Vec<Self>> {
        let mut list = Vec::new();
        for (_, encoding) in Elements(data).filter(|e| e.0 == 0x6240) {
            let (mut order, mut scope, mut kind) = (0, 1, 0);
            let mut compression: &[u8] = &[];
            for (id, d) in Elements(encoding) {
                match id {
                    0x5031 => order = uint(d).unwrap_or(0),
                    0x5032 => scope = uint(d).unwrap_or(1),
                    0x5033 => kind = uint(d).unwrap_or(0),
                    0x5034 => compression = d,
                    _ => {}
                }
            }
            let (mut algorithm, mut settings) = (0, Vec::new());
            for (id, d) in Elements(compression) {
                match id {
                    0x4254 => algorithm = uint(d).unwrap_or(0),
                    0x4255 => settings = d.to_vec(),
                    _ => {}
                }
            }
            let method = match (kind, algorithm) {
                (0, 0) => Method::Zlib,
                (0, 3) if settings.len() <= MAX_STRIPPED => Method::Stripped(settings),
                _ => return None,
            };
            if list.len() == 4 {
                return None;
            }
            // Packat två gånger blir inget mindre, men en liten bit kan bli hur stor som helst.
            if matches!(method, Method::Zlib) && list.iter().any(|e: &(u64, Self)| matches!(e.1.method, Method::Zlib)) {
                return None;
            }
            list.push((order, Self { frames: scope & 1 != 0, private: scope & 2 != 0, method }));
        }
        list.sort_by_key(|e| std::cmp::Reverse(e.0));
        Some(list.into_iter().map(|e| e.1).collect())
    }

    pub fn undo(list: &[Self], data: &[u8], limit: usize) -> Option<Vec<u8>> {
        let mut data = data.to_vec();
        for encoding in list {
            data = match &encoding.method {
                Method::Zlib => inflate::zlib(&data, limit)?,
                Method::Stripped(start) => [start, &data[..]].concat(),
            };
        }
        Some(data)
    }
}
