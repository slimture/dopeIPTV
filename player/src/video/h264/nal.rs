//! Delar en byteström i NAL-enheter (ITU-T H.264, bilaga B).
use std::collections::VecDeque;

/// Större NAL-enheter än så här kastas.
pub(super) const MAX_NAL: usize = 8 << 20;

/// Så många paketgränser i rad ska ha fallit mellan två enheter innan
/// vi litar på att nästa också gör det.
const ALIGNED: u32 = 8;

pub(super) struct Nal<'a> {
    /// Enheten med sitt huvud, utan startkod.
    pub data: &'a [u8],
    /// Tiden i paketet där enheten börjar, och paketets löpnummer.
    pub pts: Option<u64>,
    pub packet: u64,
}

#[derive(Default)]
pub(super) struct Splitter {
    buf: Vec<u8>,
    /// Var den påbörjade enheten börjar, efter sin startkod.
    start: Option<usize>,
    /// Före den här platsen börjar ingen startkod som inte redan är funnen.
    scanned: usize,
    /// Paketen som har byte i `buf`: var de börjar, tid och löpnummer.
    packets: VecDeque<(usize, Option<u64>, u64)>,
    serial: u64,
    /// Den påbörjade enhetens tid och paket.
    origin: (Option<u64>, u64),
    aligned: u32,
    /// Någon enhet har fortsatt från ett paket till nästa.
    spanned: bool,
    /// Inget mer kommer: det som ligger kvar är en hel enhet.
    ending: bool,
    pub dropped: u64,
}

impl Splitter {
    pub fn push(&mut self, data: &[u8], pts: Option<u64>) {
        if data.is_empty() {
            return;
        }
        // Allt före den påbörjade enheten är redan lämnat vidare.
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
        // Börjar paketet mitt i en enhet har den fortsatt från paketet före.
        self.spanned |= !aligned && (self.start.is_some() || self.scanned < self.buf.len());
        self.serial += 1;
        self.packets.push_back((self.buf.len(), pts, self.serial));
        self.buf.extend_from_slice(data);
        self.ending = false;
    }

    /// Strömmen är slut: lämna ut den sista enheten också.
    pub fn finish(&mut self) {
        self.ending = true;
    }

    /// Ett hål i strömmen. Den sista enheten är hel om paketen alltid
    /// har slutat mellan två enheter; annars kastas den. Svarar om den
    /// är hel.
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
                // Nollor före en startkod hör inte till enheten.
                let end = start + self.buf[start..code].iter().rposition(|&b| b != 0).map_or(0, |last| last + 1);
                if end > start {
                    return Some(Nal { data: &self.buf[start..end], pts, packet });
                }
            }
        }
        // De två sista byten kan vara början på en startkod.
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

/// Nästa startkod 00 00 01 som börjar på plats `from` eller senare.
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
        // Samma enheter hur strömmen än styckas.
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
        // Enheten fortsätter i nästa paket, där en ny också börjar.
        splitter.push(&[2, 3, 0, 0, 1, 0x41, 4, 0, 0], Some(20));
        // Startkoden börjar i paketet före.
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
        // Paket som inte slutar vid enhetsgränser: den sista enheten kastas.
        let mut splitter = Splitter::default();
        splitter.push(&[0, 0, 1, 0x41, 1, 2], None);
        assert!(!splitter.cut());
        assert!(all(&mut splitter).is_empty());
        // Tvåan och ettan här får inte bli en startkod ihop med nollorna före hålet.
        splitter.push(&[0, 0, 1, 0x41, 3, 0, 0], None);
        splitter.cut();
        splitter.push(&[1, 0x41, 4, 0, 0, 1, 0x41, 5], None);
        splitter.finish();
        assert_eq!(all(&mut splitter), [(vec![0x41, 5], None)]);
        // Paket som alltid börjar med en startkod: den sista enheten är hel.
        let mut splitter = Splitter::default();
        for n in 0..10 {
            splitter.push(&[0, 0, 0, 1, 0x41, n], None);
        }
        assert!(splitter.cut());
        assert_eq!(all(&mut splitter).len(), 10);
        // Har en enhet någon gång fortsatt i nästa paket gäller det inte.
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
