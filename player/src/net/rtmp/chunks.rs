//! Meddelandena i RTMP, som skickas uppdelade och om vartannat (Adobes RTMP 1.0, kapitel 5).
use super::super::error::{Error, Kind};
use std::collections::BTreeMap;

/// Så stor får en bild vara, och så många följder kan pågå samtidigt.
const MOST: usize = 8 << 20;
const FOLLOWED: usize = 64;
/// Halva meddelanden i alla följder tillsammans.
const MOST_ALL: usize = 32 << 20;
const USUAL: usize = 128;
/// Så mycket ryms i de vanliga fälten för tid. Är de fulla står tiden efteråt.
const FAR: u32 = 0xff_ffff;

pub const SIZE: u8 = 1;
const ABORT: u8 = 2;
pub const TAKEN: u8 = 3;
pub const EVENT: u8 = 4;
pub const WINDOW: u8 = 5;
pub const SOUND: u8 = 8;
pub const PICTURE: u8 = 9;
/// Med AMF 3 står en nolla först, och sedan är det detsamma.
pub const DATA3: u8 = 15;
pub const COMMAND3: u8 = 17;
pub const DATA: u8 = 18;
pub const COMMAND: u8 = 20;
/// Flera ljud och bilder i ett.
pub const MANY: u8 = 22;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Message {
    pub kind: u8,
    /// I millisekunder.
    pub time: u32,
    pub stream: u32,
    pub data: Vec<u8>,
}

#[derive(Default)]
struct Follow {
    kind: u8,
    time: u32,
    /// Fältet för tid, som det stod. Nästa kan gälla lika mycket till.
    field: u32,
    far: bool,
    length: usize,
    stream: u32,
    data: Vec<u8>,
}

pub struct Reader {
    follows: BTreeMap<u32, Follow>,
    /// Så långa är delarna.
    size: usize,
}

fn number(d: &[u8]) -> u32 {
    d.iter().fold(0, |sum, b| sum << 8 | u32::from(*b))
}

impl Reader {
    pub fn new() -> Self {
        Self { follows: BTreeMap::new(), size: USUAL }
    }

    /// Nästa del i `d`: hur många bytes den tog, och meddelandet om det blev helt.
    /// `None` när mer behövs.
    pub fn next(&mut self, d: &[u8]) -> Result<Option<(usize, Option<Message>)>, Error> {
        let bad = || Error::from(Kind::Malformed("inte RTMP"));
        let Some((&first, mut rest)) = d.split_first() else { return Ok(None) };
        let mut take = |count: usize| {
            let (this, after) = rest.split_at_checked(count)?;
            rest = after;
            Some(this)
        };
        let id = match first & 63 {
            0 => take(1).map(|b| 64 + u32::from(b[0])),
            1 => take(2).map(|b| 64 + u32::from(b[0]) + 256 * u32::from(b[1])),
            id => Some(id.into()),
        };
        let form = first >> 6;
        let Some((id, head)) = id.and_then(|id| Some((id, take([11, 7, 3, 0][usize::from(form)])?))) else { return Ok(None) };
        let begins = self.follows.get(&id).is_none_or(|f| f.data.is_empty());
        if form > 0 && !self.follows.contains_key(&id) || form < 3 && !begins || self.follows.len() >= FOLLOWED {
            return Err(bad());
        }
        let known = self.follows.get(&id);
        let (length, field) = (
            if form < 2 { number(&head[3..6]) as usize } else { known.map_or(0, |f| f.length) },
            if form < 3 { number(&head[..3]) } else { known.map_or(0, |f| f.field) },
        );
        if length > MOST {
            return Err(Kind::TooLarge("en bild").into());
        }
        let far = if form < 3 { field == FAR } else { known.is_some_and(|f| f.far) };
        let mut long = None;
        if far {
            let Some(next) = rest.get(..4) else { return Ok(None) };
            // Några servrar säger inte om den i delarna efter den första.
            if form < 3 || known.is_some_and(|f| number(next) == f.field) {
                (long, rest) = (Some(number(next)), &rest[4..]);
            }
        }
        let have = known.map_or(0, |f| f.data.len());
        let count = self.size.min(length - have.min(length));
        let Some(body) = rest.get(..count) else { return Ok(None) };
        let used = d.len() - rest.len() + count;

        if self.follows.values().map(|f| f.data.len()).sum::<usize>() + count > MOST_ALL {
            return Err(Kind::TooLarge("det som är halvt framme").into());
        }
        let follow = self.follows.entry(id).or_default();
        if begins {
            let field = long.unwrap_or(field);
            if form < 2 {
                (follow.length, follow.kind) = (length, head[6]);
            }
            if form == 0 {
                follow.stream = u32::from_le_bytes([head[7], head[8], head[9], head[10]]);
            }
            follow.time = if form == 0 { field } else { follow.time.wrapping_add(field) };
            (follow.field, follow.far) = (field, far);
        }
        follow.data.extend_from_slice(body);
        if follow.data.len() < length {
            return Ok(Some((used, None)));
        }
        let message = Message { kind: follow.kind, time: follow.time, stream: follow.stream, data: std::mem::take(&mut follow.data) };
        match (message.kind, message.data.first_chunk()) {
            (SIZE, Some(size)) => self.size = (u32::from_be_bytes(*size) & 0x7fff_ffff).max(1) as usize,
            (ABORT, Some(id)) => drop(self.follows.get_mut(&u32::from_be_bytes(*id)).map(|f| f.data.clear())),
            _ => {}
        }
        Ok(Some((used, Some(message))))
    }
}

/// Ett meddelande från oss, i delar av den vanliga storleken.
pub fn write(id: u8, message: &Message) -> Vec<u8> {
    let mut out = vec![id];
    out.extend(&message.time.min(FAR - 1).to_be_bytes()[1..]);
    out.extend(&(message.data.len() as u32).to_be_bytes()[1..]);
    out.push(message.kind);
    out.extend(message.stream.to_le_bytes());
    for (at, part) in message.data.chunks(USUAL).enumerate() {
        out.extend((at > 0).then_some(0xc0 | id));
        out.extend_from_slice(part);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn all(reader: &mut Reader, d: &[u8]) -> Vec<Message> {
        let (mut at, mut out) = (0, Vec::new());
        while let Some((used, message)) = reader.next(&d[at..]).unwrap() {
            at += used;
            out.extend(message);
        }
        out
    }

    #[test]
    fn delar_om_vartannat() {
        let one = Message { kind: PICTURE, time: 70, stream: 1, data: (0..300).map(|n| n as u8).collect() };
        let two = Message { kind: SOUND, time: 71, stream: 1, data: vec![9; 130] };
        let (a, b) = (write(6, &one), write(4, &two));
        // Första delen av den ena, hela den andra och sedan resten.
        let mixed = [&a[..12 + 128], &b, &a[12 + 128..]].concat();
        assert_eq!(all(&mut Reader::new(), &mixed), [two.clone(), one.clone()]);
        for end in 0..mixed.len() {
            all(&mut Reader::new(), &mixed[..end]);
        }
        // Samma huvud en gång till: lika långt, lika sort, och lika mycket senare.
        let mut reader = Reader::new();
        let size = write(2, &Message { kind: SIZE, time: 0, stream: 0, data: vec![0, 0, 16, 0] });
        let again = [&size[..], &[4, 0, 0, 10, 0, 0, 1, SOUND, 1, 0, 0, 0, 5], &[0x84, 0, 0, 7, 6], &[0xc4, 8]].concat();
        let got: Vec<_> = all(&mut reader, &again).into_iter().skip(1).map(|m| (m.time, m.data)).collect();
        assert_eq!((got, reader.size), (vec![(10, vec![5]), (17, vec![6]), (24, vec![8])], 4096));
    }

    #[test]
    fn lang_tid_och_nonsens() {
        // Över fyra timmar står tiden efteråt, och i nästa del en gång till, eller inte.
        for repeated in [true, false] {
            let mut d = vec![4, 255, 255, 255, 0, 0, 200, SOUND, 1, 0, 0, 0, 1, 2, 3, 4];
            d.extend([7; 128]);
            d.push(0xc4);
            d.extend(if repeated { &[1, 2, 3, 4][..] } else { &[] });
            d.extend([8; 72]);
            let got = all(&mut Reader::new(), &d);
            assert_eq!((got.len(), got[0].time, got[0].data.len(), got[0].data[199]), (1, 0x0102_0304, 200, 8));
        }
        assert!(Reader::new().next(&[0xc4, 1, 2]).is_err());
        assert!(Reader::new().next(&[4, 0, 0, 0, 255, 0, 0, 9, 0, 0, 0, 0]).is_err());
    }
}
