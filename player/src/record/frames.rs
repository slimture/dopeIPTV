//! Ett paket med ljud rymmer ofta flera ramar. När något fogas ihop räknas de var
//! för sig, så att inget ljud hamnar över ett annat och så lite som möjligt saknas.
use super::timeline::SECOND;
use crate::demux::bare::frame;

/// Så mycket får avrundningen vara.
const SLACK: i64 = SECOND / 1000;

/// Var varje ram börjar, i bytes och i tid, och sist hela längden. Tomt när det
/// inte är hela ramar av ett ljud som går att läsa så.
fn frames(data: &[u8]) -> Vec<(usize, i64)> {
    let (mut at, mut time, mut out) = (0, 0.0, vec![(0, 0)]);
    while at < data.len() {
        let Some(f) = frame(&data[at..]).filter(|f| at + f.size <= data.len()) else { return Vec::new() };
        (at, time) = (at + f.size, time + f64::from(f.samples) / f64::from(f.rate) * SECOND as f64);
        out.push((at, time.round() as i64));
    }
    out
}

/// Så länge låter paketet. Noll när det inte går att veta.
pub fn length(data: &[u8]) -> i64 {
    frames(data).last().map_or(0, |f| f.1)
}

/// Tar bort ramarna som börjar inom de första `ticks`. Svarar hur lång tid som
/// försvann, eller inget när det inte blev något kvar.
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
        // Tre ramar AAC på 100 bytes i 48 kHz: 1920 var.
        let one = [&[0xff, 0xf1, 0x4c, 0x80, 12, 0x9f, 0xfc][..], &[1; 93]].concat();
        let all = [&one[..], &one, &one].concat();
        assert_eq!((length(&all), length(&all[1..]), length(&all[..250])), (5760, 0, 0));
        for (ticks, right) in [(0, Some((0, 300))), (50, Some((0, 300))), (100, Some((1920, 200))), (1920, Some((1920, 200))), (2100, Some((3840, 100))), (5000, None)] {
            let mut data = all.clone();
            assert_eq!(cut(&mut data, ticks).map(|t| (t, data.len())), right, "{ticks}");
        }
    }
}
