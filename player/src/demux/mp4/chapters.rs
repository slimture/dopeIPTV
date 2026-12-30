//! Chapters in MP4: Nero's list in the header, or a text track that another track points to, as in
//! QuickTime.
use super::{NEAR, Stream};
use crate::demux::chapters::{Chapter, MOST};
use crate::text::to_text;

/// `chpl`: times in hundreds of nanoseconds and names with the length first.
pub fn listed(data: &[u8]) -> Vec<Chapter> {
    let head = if data.first() == Some(&0) { 4 } else { 8 };
    let Some((&count, mut rest)) = data.get(head..).and_then(<[u8]>::split_first) else { return Vec::new() };
    let mut out = Vec::new();
    for _ in 0..count {
        let Some((head, more)) = rest.split_first_chunk::<9>() else { break };
        let time = u64::from_be_bytes([head[0], head[1], head[2], head[3], head[4], head[5], head[6], head[7]]);
        let Some((name, more)) = more.split_at_checked(head[8].into()) else { break };
        rest = more;
        out.push(Chapter { start: (u128::from(time) * 9 / 1000).min(1 << 62) as u64, end: None, title: title(name) });
    }
    out
}

/// The times in a text track, and whether all the names are close enough to each other to be fetched
/// at once.
pub fn tracked(stream: &Stream) -> (Vec<Chapter>, bool) {
    let mut out = Vec::new();
    let (mut from, mut to) = (u64::MAX, 0);
    for edit in &stream.edits {
        let mut place = stream.table.find(edit.first);
        while place.sample < edit.last && out.len() < MOST {
            let Some((sample, after)) = stream.table.read(&place) else { break };
            place = after;
            let Some(ready) = stream.ready(sample, edit).filter(|r| r.trim_start == 0) else { continue };
            from = from.min(ready.sample.offset);
            to = to.max(ready.sample.offset.saturating_add(ready.sample.size.into()));
            let start = ready.pts as u64;
            out.push(Chapter { start, end: Some(start.saturating_add(ready.duration)), title: None });
        }
    }
    (out, to.saturating_sub(from) <= NEAR)
}

/// A sample from the text track: the length in two bytes and then the name.
pub fn sample(data: &[u8]) -> Option<String> {
    let (size, rest) = data.split_first_chunk()?;
    title(&rest[..rest.len().min(u16::from_be_bytes(*size).into())])
}

fn title(data: &[u8]) -> Option<String> {
    let text = to_text(data);
    let text = text.trim();
    (!text.is_empty()).then(|| text.to_string())
}
