//! Det som strömtolkningen har lämnat ut sedan den senaste bilden som går att
//! börja om på. Slutar kortet fungera avkodar programvaran det igen, så att
//! inga bilder fattas.
use std::collections::VecDeque;

pub struct Backlog<E> {
    events: VecDeque<(E, Mark)>,
    bytes: usize,
}

/// Vad en händelse betyder för minnet.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Mark {
    /// En bild: numret, storleken, och om det går att börja där.
    Decode(u32, usize, Start),
    Show(u32),
    Free,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Start {
    No,
    /// En I-bild som strömmen inte har lovat något om.
    Perhaps,
    Yes,
}

/// Så mycket ström sparas som mest.
const LIMIT: usize = 48 << 20;

impl<E> Default for Backlog<E> {
    fn default() -> Self {
        Self { events: VecDeque::new(), bytes: 0 }
    }
}

impl<E> Backlog<E> {
    pub fn push(&mut self, event: E, mark: Mark) {
        if let Mark::Decode(_, size, _) = mark {
            self.bytes += size;
        }
        self.events.push_back((event, mark));
        if self.bytes > LIMIT {
            // Hellre en skarv än slut på minne.
            let last = self.events.iter().rposition(|(_, m)| matches!(m, Mark::Decode(_, _, start) if *start != Start::No));
            self.cut(last.filter(|&at| at > 0).unwrap_or(self.events.len() / 2));
        }
    }

    fn cut(&mut self, count: usize) {
        for (_, mark) in self.events.drain(..count) {
            if let Mark::Decode(_, size, _) = mark {
                self.bytes -= size;
            }
        }
    }

    /// Bilden är utlämnad och ska inte visas igen. Går det att börja på den
    /// behövs inget äldre: allt som visas före är då redan visat.
    pub fn delivered(&mut self, id: u32) {
        if let Some(at) = self.events.iter().position(|(_, m)| *m == Mark::Show(id)) {
            self.events.remove(at);
        }
        if let Some(at) = self.events.iter().position(|(_, m)| matches!(m, Mark::Decode(other, _, Start::Yes) if *other == id)) {
            self.cut(at);
        }
    }

    /// Allt, i ordning, för programvaran.
    pub fn take(&mut self) -> VecDeque<E> {
        self.bytes = 0;
        std::mem::take(&mut self.events).into_iter().map(|(event, _)| event).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inget_aldre_an_startpunkten_som_visades() {
        let mut log = Backlog::default();
        for (n, mark) in [Mark::Decode(1, 10, Start::Yes), Mark::Show(1), Mark::Decode(2, 10, Start::No), Mark::Show(2), Mark::Decode(3, 10, Start::Yes), Mark::Show(3)].into_iter().enumerate() {
            log.push(n, mark);
        }
        log.delivered(1);
        log.delivered(2);
        assert_eq!((log.events.len(), log.bytes), (4, 30), "bild 1 och 2 kan ännu behövas");
        log.delivered(3);
        assert_eq!(log.take(), [4]);
    }

    #[test]
    fn minnet_vaxer_inte_utan_grans() {
        let mut log = Backlog::default();
        for n in 0..200 {
            log.push(n, Mark::Decode(n, 1 << 20, if n % 30 == 0 { Start::Perhaps } else { Start::No }));
        }
        assert!(log.bytes <= LIMIT && log.events.len() > 10);
        assert_eq!(log.take()[0] % 30, 0, "börjar på en I-bild");
    }
}
