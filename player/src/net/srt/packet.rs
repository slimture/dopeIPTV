//! Paketen i SRT (draft-sharabayko-srt-01, kapitel 3).

/// Numren på innehållet slår runt efter 31 bitar.
pub const NUMBERS: u32 = 0x7fff_ffff;
pub const HEAD: usize = 16;
/// Så stort får ett paket vara, och så mycket av det är IP, UDP och vårt huvud.
pub const LARGEST: u32 = 1500;

pub fn word(d: &[u8], at: usize) -> Option<u32> {
    Some(u32::from_be_bytes(*d.get(4 * at..)?.first_chunk()?))
}

pub fn words(all: &[u32]) -> Vec<u8> {
    all.iter().flat_map(|w| w.to_be_bytes()).collect()
}

/// Sorterna av styrpaket. `More` är tillägg som skickas när strömmen är i gång.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Sort {
    Handshake = 0,
    Alive = 1,
    Ack = 2,
    Missing = 3,
    Shutdown = 5,
    AckAck = 6,
    Drop = 7,
    More = 0x7fff,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Packet<'a> {
    /// `lock`: 0 är öppet, 1 den jämna nyckeln och 2 den udda.
    Data { number: u32, lock: u8, time: u32, data: &'a [u8] },
    /// `extra` är tilläggets sort, och `info` hör till sorten.
    Control { sort: Sort, extra: u16, info: u32, time: u32, body: &'a [u8] },
}

/// Paketet, och numret på den det är till.
pub fn parse(d: &[u8]) -> Option<(Packet<'_>, u32)> {
    let (first, info, time, to) = (word(d, 0)?, word(d, 1)?, word(d, 2)?, word(d, 3)?);
    let body = &d[HEAD..];
    if first >> 31 == 0 {
        return Some((Packet::Data { number: first, lock: (info >> 27 & 3) as u8, time, data: body }, to));
    }
    let sort = match first >> 16 & 0x7fff {
        0 => Sort::Handshake,
        1 => Sort::Alive,
        2 => Sort::Ack,
        3 => Sort::Missing,
        5 => Sort::Shutdown,
        6 => Sort::AckAck,
        7 => Sort::Drop,
        0x7fff => Sort::More,
        _ => return None,
    };
    Some((Packet::Control { sort, extra: first as u16, info, time, body }, to))
}

pub fn control(sort: Sort, extra: u16, info: u32, time: u32, to: u32, body: &[u8]) -> Vec<u8> {
    let mut out = words(&[1 << 31 | (sort as u32) << 16 | u32::from(extra), info, time, to]);
    // Några läsare vill att det alltid finns en kropp.
    out.extend_from_slice(if body.is_empty() { &[0; 4] } else { body });
    out
}

/// Hälsningens slag: första och andra varvet. Från tusen är det ett nej.
pub const INDUCTION: u32 = 1;
pub const CONCLUSION: u32 = u32::MAX;
pub const REFUSED: u32 = 1000;
/// Så säger en server att den kan den nyare hälsningen.
pub const MAGIC: u16 = 0x4a17;

/// Tilläggen i en hälsning.
pub const ASK: u16 = 1;
pub const ANSWER: u16 = 2;
pub const KEY: u16 = 3;
pub const KEY_ANSWER: u16 = 4;
pub const STREAM: u16 = 5;

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Hello {
    pub version: u32,
    /// Nyckelns längd genom åtta, eller noll.
    pub lock: u16,
    pub flags: u16,
    pub number: u32,
    pub largest: u32,
    pub window: u32,
    pub kind: u32,
    pub id: u32,
    pub cookie: u32,
    pub more: Vec<(u16, Vec<u8>)>,
}

impl Hello {
    pub fn parse(d: &[u8]) -> Option<Self> {
        let field = |at| word(d, at);
        let mut rest = d.get(48..)?;
        let mut hello = Self {
            version: field(0)?, lock: (field(1)? >> 16) as u16, flags: field(1)? as u16, number: field(2)? & NUMBERS, largest: field(3)?,
            window: field(4)?, kind: field(5)?, id: field(6)?, cookie: field(7)?, more: Vec::new(),
        };
        while hello.version >= 5 && hello.more.len() < 16 && let Some(head) = word(rest, 0) {
            let Some((body, after)) = rest[4..].split_at_checked(4 * (head as usize & 0xffff)) else { break };
            hello.more.push(((head >> 16) as u16, body.to_vec()));
            rest = after;
        }
        Some(hello)
    }

    pub fn bytes(&self) -> Vec<u8> {
        let mut out = words(&[
            self.version, u32::from(self.lock) << 16 | u32::from(self.flags), self.number, self.largest, self.window, self.kind, self.id, self.cookie,
            0, 0, 0, 0,
        ]);
        for (sort, body) in &self.more {
            out.extend(words(&[u32::from(*sort) << 16 | (body.len() / 4) as u32]));
            out.extend_from_slice(body);
        }
        out
    }

    pub fn get(&self, sort: u16) -> Option<&[u8]> {
        self.more.iter().find(|m| m.0 == sort).map(|m| &m.1[..])
    }
}

/// Texter står med varje ord baklänges.
pub fn text(text: &str) -> Vec<u8> {
    let mut all = text.as_bytes().to_vec();
    all.resize(all.len().next_multiple_of(4), 0);
    all.chunks_exact_mut(4).for_each(<[u8]>::reverse);
    all
}

/// Listan över paket som fattas: ett nummer, eller från och till.
pub fn missing(ranges: &[(u32, u32)]) -> Vec<u8> {
    let each = ranges.iter().flat_map(|&(from, to)| if from == to { vec![from] } else { vec![from | 1 << 31, to] });
    words(&each.collect::<Vec<_>>())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fram_och_tillbaka() {
        let hello = Hello {
            version: 5, lock: 2, flags: 5, number: 7, largest: 1500, window: 8192, kind: CONCLUSION, id: 9, cookie: 11,
            more: vec![(ASK, words(&[1, 2, 3])), (STREAM, text("abcde"))],
        };
        assert_eq!(Hello::parse(&hello.bytes()), Some(hello.clone()));
        assert_eq!(hello.get(STREAM), Some(&b"dcba\0\0\0e"[..]));
        let all = control(Sort::Handshake, 0, 3, 4, 5, &hello.bytes());
        for length in 0..all.len() {
            if let Some((Packet::Control { body, .. }, 5)) = parse(&all[..length]) {
                Hello::parse(body);
            }
        }
        assert_eq!(missing(&[(5, 5), (7, 9)]), words(&[5, 0x8000_0007, 9]));
        let data = [words(&[3, 0xe000_0001 | 2 << 27, 5, 6]), vec![1, 2]].concat();
        assert_eq!(parse(&data), Some((Packet::Data { number: 3, lock: 2, time: 5, data: &[1, 2] }, 6)));
        assert!(parse(&words(&[0x8009_0000, 0, 0, 0])).is_none());
    }
}
