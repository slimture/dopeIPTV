//! Splits a byte stream into NAL units (ITU-T H.264, Annex B).
use std::collections::VecDeque;

/// NAL units larger than this are thrown away.
pub(super) const MAX_NAL: usize = 8 << 20;

/// This many packet boundaries in a row must have fallen between two units before
/// we trust that the next one does too.
const ALIGNED: u32 = 8;

pub(super) struct Nal<'a> {
    /// The unit with its header, without start code.
    pub data: &'a [u8],
    /// The time in the packet where the unit begins, and the packet's sequence number.
    pub pts: Option<u64>,
    pub packet: u64,
}

#[derive(Default)]
pub(super) struct Splitter {
    buf: Vec<u8>,
    /// Where the started unit begins, after its start code.
    start: Option<usize>,
    /// Before this position no start code begins that is not already found.
    scanned: usize,
    /// The packets that have bytes in `buf`: where they begin, time and sequence number.
    packets: VecDeque<(usize, Option<u64>, u64)>,
    serial: u64,
    /// The time and packet of the started unit.
    origin: (Option<u64>, u64),
    aligned: u32,
    /// Some unit has continued from one packet to the next.
    spanned: bool,
    /// Nothing more is coming: what remains is a whole unit.
    ending: bool,
    pub dropped: u64,
}

impl Splitter {
    pub fn push(&mut self, data: &[u8], pts: Option<u64>) {
        if data.is_empty() {
            return;
        }
        // Everything before the started unit has already been passed on.
        let used = self.start.unwrap_or(self.scanned).min(self.buf.len());
        self.buf.drain(..used);
        self.start = self.start.map(|_| 0);
        self.scanned -= used.min(self.scanned);
        self.packets.iter_mut().for_each(|p| p.0 = p.0.saturating_sub(used));
        while self.packets.len() > 1 && self.packets[1].0 <= self.scanned {
            self.packets.pop_front();
        }
        let zeros = data.iter().take_while(|&&b| b == 0).count();
        let aligned = zeros >= 2 && data.get(zeros) == Some(&1);
        self.aligned = if aligned { self.aligned.saturating_add(1) } else { 0 };
        // If the packet begins in the middle of a unit, the unit has continued from the packet before.
        self.spanned |= !aligned && (self.start.is_some() || self.scanned < self.buf.len());
        self.serial += 1;
        self.packets.push_back((self.buf.len(), pts, self.serial));
        self.buf.extend_from_slice(data);
        self.ending = false;
    }

    /// The stream is over: hand out the last unit too.
    pub fn finish(&mut self) {
        self.ending = true;
    }

    /// A gap in the stream. The last unit is whole if the packets have always
    /// ended between two units; otherwise it is thrown away. Answers whether it
    /// is whole.
    pub fn cut(&mut self) -> bool {
        let whole = self.aligned >= ALIGNED && !self.spanned;
        if !whole {
            self.start = None;
            self.scanned = self.buf.len();
        }
        self.ending = true;
        whole
    }

    pub fn next(&mut self) -> Option<Nal<'_>> {
        loop {
            let Some(code) = find(&self.buf, self.scanned) else { break };
            while self.packets.len() > 1 && self.packets[1].0 <= code {
                self.packets.pop_front();
            }
            let origin = self.packets.front().map_or((None, 0), |&(_, pts, serial)| (pts, serial));
            let (pts, packet) = std::mem::replace(&mut self.origin, origin);
            self.scanned = code + 3;
            if let Some(start) = self.start.replace(code + 3) {
                // Zeros before a start code do not belong to the unit.
                let end = start + self.buf[start..code].iter().rposition(|&b| b != 0).map_or(0, |last| last + 1);
                if end > start {
                    return Some(Nal { data: &self.buf[start..end], pts, packet });
                }
            }
        }
        // The last two bytes can be the beginning of a start code.
        self.scanned = self.scanned.max(self.buf.len().saturating_sub(2));
        if std::mem::take(&mut self.ending) {
            self.scanned = self.buf.len();
            if let Some(start) = self.start.take() {
                let end = start + self.buf[start..].iter().rposition(|&b| b != 0).map_or(0, |last| last + 1);
                if end > start {
                    return Some(Nal { data: &self.buf[start..end], pts: self.origin.0, packet: self.origin.1 });
                }
            }
        } else if self.start.is_some_and(|start| self.buf.len() - start > MAX_NAL) {
            self.start = None;
            self.spanned = true;
            self.dropped += 1;
        }
        None
    }
}

/// The next start code 00 00 01 that begins at position `from` or later.
fn find(buf: &[u8], from: usize) -> Option<usize> {
    let mut i = from;
    while i + 2 < buf.len() {
        match buf[i + 2] {
            0 => i += 1,
            1 if buf[i] == 0 && buf[i + 1] == 0 => return Some(i),
            _ => i += 3,
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn all(splitter: &mut Splitter) -> Vec<(Vec<u8>, Option<u64>)> {
        let mut units = Vec::new();
        while let Some(nal) = splitter.next() {
            units.push((nal.data.to_vec(), nal.pts));
        }
        units
    }

    #[test]
    fn delar_vid_startkoder() {
        let stream = [
            9, 9, 0, 0, 0, 1, 0x67, 1, 2, 0, 0, 1, 0x68, 0, 0, 3, 0, 0, 0, 0, 1, 0x65, 0x80, 0, 0, 1, 0, 0, 1, 0x41, 7, 0,
        ];
        let expected: Vec<Vec<u8>> = vec![vec![0x67, 1, 2], vec![0x68, 0, 0, 3], vec![0x65, 0x80], vec![0x41, 7]];
        // The same units however the stream is cut up.
        for size in 1..stream.len() {
            let mut splitter = Splitter::default();
            let mut units = Vec::new();
            for chunk in stream.chunks(size) {
                splitter.push(chunk, None);
                units.extend(all(&mut splitter));
            }
            splitter.finish();
            units.extend(all(&mut splitter));
            assert_eq!(units.into_iter().map(|u| u.0).collect::<Vec<_>>(), expected, "bitar om {size}");
        }
    }

    #[test]
    fn tiden_foljer_paketet_dar_enheten_borjar() {
        let mut splitter = Splitter::default();
        splitter.push(&[0, 0, 1, 0x09, 0xf0, 0, 0, 1, 0x41, 1], Some(10));
        // The unit continues in the next packet, where a new one also begins.
        splitter.push(&[2, 3, 0, 0, 1, 0x41, 4, 0, 0], Some(20));
        // The start code begins in the packet before.
        splitter.push(&[1, 0x41, 5], Some(30));
        splitter.finish();
        let units = all(&mut splitter);
        let expected =
            [(vec![0x09, 0xf0], Some(10)), (vec![0x41, 1, 2, 3], Some(10)), (vec![0x41, 4], Some(20)), (vec![0x41, 5], Some(20))];
        assert_eq!(units, expected);
    }

    #[test]
    fn for_stor_enhet_kastas() {
        let mut splitter = Splitter::default();
        splitter.push(&[0, 0, 1, 0x41], None);
        for _ in 0..=MAX_NAL >> 16 {
            splitter.push(&[0xff; 1 << 16], None);
            assert!(splitter.next().is_none());
        }
        assert_eq!(splitter.dropped, 1);
        assert!(splitter.buf.len() <= 1 << 17, "bufferten växer inte");
        splitter.push(&[0, 0, 1, 0x41, 9, 0, 0, 1], None);
        assert_eq!(all(&mut splitter), [(vec![0x41, 9], None)]);
    }

    #[test]
    fn hal_kastar_halv_enhet_men_inte_hel() {
        // Packets that do not end at unit boundaries: the last unit is thrown away.
        let mut splitter = Splitter::default();
        splitter.push(&[0, 0, 1, 0x41, 1, 2], None);
        assert!(!splitter.cut());
        assert!(all(&mut splitter).is_empty());
        // The two and the one here must not become a start code together with the zeros before the gap.
        splitter.push(&[0, 0, 1, 0x41, 3, 0, 0], None);
        splitter.cut();
        splitter.push(&[1, 0x41, 4, 0, 0, 1, 0x41, 5], None);
        splitter.finish();
        assert_eq!(all(&mut splitter), [(vec![0x41, 5], None)]);
        // Packets that always begin with a start code: the last unit is whole.
        let mut splitter = Splitter::default();
        for n in 0..10 {
            splitter.push(&[0, 0, 0, 1, 0x41, n], None);
        }
        assert!(splitter.cut());
        assert_eq!(all(&mut splitter).len(), 10);
        // If a unit has ever continued in the next packet, that does not apply.
        let mut splitter = Splitter::default();
        splitter.push(&[0, 0, 1, 0x41, 1], None);
        splitter.push(&[2, 3], None);
        for n in 0..10 {
            splitter.push(&[0, 0, 0, 1, 0x41, n], None);
        }
        let mut units = all(&mut splitter);
        assert!(!splitter.cut());
        units.extend(all(&mut splitter));
        assert_eq!(units.len(), 10, "den sista av de elva kastas");
    }
}
