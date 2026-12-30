//! A packet of sound often holds several frames. When something is joined they are counted
//! separately, so that no sound ends up on top of another and as little as possible is missing.
use super::timeline::SECOND;
use crate::demux::bare::frame;

/// The rounding may be this much.
const SLACK: i64 = SECOND / 1000;

/// Where each frame starts, in bytes and in time, and last the whole length. Empty when it
/// is not whole frames of a sound that can be read that way.
fn frames(data: &[u8]) -> Vec<(usize, i64)> {
    let (mut at, mut time, mut out) = (0, 0.0, vec![(0, 0)]);
    while at < data.len() {
        let Some(f) = frame(&data[at..]).filter(|f| at + f.size <= data.len()) else { return Vec::new() };
        (at, time) = (at + f.size, time + f64::from(f.samples) / f64::from(f.rate) * SECOND as f64);
        out.push((at, time.round() as i64));
    }
    out
}

/// The packet sounds for this long. Zero when it cannot be known.
pub fn length(data: &[u8]) -> i64 {
    frames(data).last().map_or(0, |f| f.1)
}

/// Removes the frames that start within the first `ticks`. Returns how much time
/// disappeared, or nothing when nothing was left.
pub fn cut(data: &mut Vec<u8>, ticks: i64) -> Option<i64> {
    if ticks <= SLACK {
        return Some(0);
    }
    let frames = frames(data);
    let &(at, time) = frames.iter().find(|f| f.1 >= ticks - SLACK).filter(|f| f.0 < data.len())?;
    data.drain(..at);
    Some(time)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn delar_mellan_ramar() {
        // Three AAC frames of 100 bytes in 48 kHz: 1920 each.
        let one = [&[0xff, 0xf1, 0x4c, 0x80, 12, 0x9f, 0xfc][..], &[1; 93]].concat();
        let all = [&one[..], &one, &one].concat();
        assert_eq!((length(&all), length(&all[1..]), length(&all[..250])), (5760, 0, 0));
        for (ticks, right) in [(0, Some((0, 300))), (50, Some((0, 300))), (100, Some((1920, 200))), (1920, Some((1920, 200))), (2100, Some((3840, 100))), (5000, None)] {
            let mut data = all.clone();
            assert_eq!(cut(&mut data, ticks).map(|t| (t, data.len())), right, "{ticks}");
        }
    }
}
