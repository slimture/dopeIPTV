//! The messages in RTMP, which are sent split up and interleaved (Adobe's RTMP 1.0, chapter 5).
use super::super::error::{Error, Kind};
use std::collections::BTreeMap;

/// This is how large a picture may be, and how many sequences may be in progress at the same time.
const MOST: usize = 8 << 20;
const FOLLOWED: usize = 64;
/// Half messages in all sequences together.
const MOST_ALL: usize = 32 << 20;
const USUAL: usize = 128;
/// This much fits in the ordinary time fields. If they are full, the time comes afterwards.
const FAR: u32 = 0xff_ffff;

pub const SIZE: u8 = 1;
const ABORT: u8 = 2;
pub const TAKEN: u8 = 3;
pub const EVENT: u8 = 4;
pub const WINDOW: u8 = 5;
pub const SOUND: u8 = 8;
pub const PICTURE: u8 = 9;
/// With AMF 3 a zero comes first, and after that it is the same.
pub const DATA3: u8 = 15;
pub const COMMAND3: u8 = 17;
pub const DATA: u8 = 18;
pub const COMMAND: u8 = 20;
/// Several sounds and pictures in one.
pub const MANY: u8 = 22;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Message {
    pub kind: u8,
    /// In milliseconds.
    pub time: u32,
    pub stream: u32,
    pub data: Vec<u8>,
}

#[derive(Default)]
struct Follow {
    kind: u8,
    time: u32,
    /// The time field, as it was written. The next one can apply the same amount again.
    field: u32,
    far: bool,
    length: usize,
    stream: u32,
    data: Vec<u8>,
}

pub struct Reader {
    follows: BTreeMap<u32, Follow>,
    /// This is how long the parts are.
    size: usize,
}

fn number(d: &[u8]) -> u32 {
    d.iter().fold(0, |sum, b| sum << 8 | u32::from(*b))
}

impl Reader {
    pub fn new() -> Self {
        Self { follows: BTreeMap::new(), size: USUAL }
    }

    /// The next part in `d`: how many bytes it took, and the message if it became complete. `None` when
    /// more is needed.
    pub fn next(&mut self, d: &[u8]) -> Result<Option<(usize, Option<Message>)>, Error> {
        let bad = || Error::from(Kind::Malformed("not RTMP"));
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
            return Err(Kind::TooLarge("a picture").into());
        }
        let far = if form < 3 { field == FAR } else { known.is_some_and(|f| f.far) };
        let mut long = None;
        if far {
            let Some(next) = rest.get(..4) else { return Ok(None) };
            // Some servers do not repeat it in the parts after the first.
            if form < 3 || known.is_some_and(|f| number(next) == f.field) {
                (long, rest) = (Some(number(next)), &rest[4..]);
            }
        }
        let have = known.map_or(0, |f| f.data.len());
        let count = self.size.min(length - have.min(length));
        let Some(body) = rest.get(..count) else { return Ok(None) };
        let used = d.len() - rest.len() + count;

        if self.follows.values().map(|f| f.data.len()).sum::<usize>() + count > MOST_ALL {
            return Err(Kind::TooLarge("what has half arrived").into());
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

/// A message from us, in parts of the usual size.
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
        // The first part of one, all of the other and then the rest.
        let mixed = [&a[..12 + 128], &b, &a[12 + 128..]].concat();
        assert_eq!(all(&mut Reader::new(), &mixed), [two.clone(), one.clone()]);
        for end in 0..mixed.len() {
            all(&mut Reader::new(), &mixed[..end]);
        }
        // The same header once more: the same length, the same kind, and the same amount later.
        let mut reader = Reader::new();
        let size = write(2, &Message { kind: SIZE, time: 0, stream: 0, data: vec![0, 0, 16, 0] });
        let again = [&size[..], &[4, 0, 0, 10, 0, 0, 1, SOUND, 1, 0, 0, 0, 5], &[0x84, 0, 0, 7, 6], &[0xc4, 8]].concat();
        let got: Vec<_> = all(&mut reader, &again).into_iter().skip(1).map(|m| (m.time, m.data)).collect();
        assert_eq!((got, reader.size), (vec![(10, vec![5]), (17, vec![6]), (24, vec![8])], 4096));
    }

    #[test]
    fn lang_tid_och_nonsens() {
        // Above four hours the time comes afterwards, and in the next part once more, or not.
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
