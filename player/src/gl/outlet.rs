//! Vägen från en färdig bild i minnet till ytan, utan grafikkort. Ligger bilden i ytans eget
//! format är det bara en kopia, men annars räknar OpenGL om varje punkt, och det finns inget
//! sätt att fråga efter formatet. Därför provas vägarna på de första bilderna, och den som gick
//! fortast gäller. Bilden blir densamma på alla.
use std::time::Duration;

/// Så många gånger provas varje väg. Den snabbaste räknas.
const TRIES: usize = 2;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Way {
    /// I vilken ordning färgerna skickas: BGRA eller RGBA.
    pub order: u32,
    /// Så här ska texturen ligga.
    pub inside: i32,
    /// Kopieras rakt av, i stället för att ritas.
    pub copy: bool,
}

const BGRA: u32 = 0x80e1;
const RGBA: u32 = 0x1908;

impl Way {
    pub fn blue_first(self) -> bool {
        self.order == BGRA
    }
}

/// Ritas alltid rätt, vad ytan än är. Ligger sist.
const DRAWN: Way = Way { order: BGRA, inside: RGBA as i32, copy: false };
const PLAIN: [Way; 5] = [
    Way { copy: true, ..DRAWN },
    Way { order: RGBA, inside: 0x8058, copy: true },
    Way { order: BGRA, inside: 0x1907, copy: true },
    Way { order: RGBA, inside: 0x8051, copy: true },
    DRAWN,
];
/// OpenGL ES tar inte emot blått först utan tillägg.
const EMBEDDED: [Way; 2] = [Way { order: RGBA, inside: 0x8058, copy: true }, Way { order: RGBA, inside: 0x8058, copy: false }];

#[derive(Debug)]
pub struct Outlet {
    /// Ytan som provet gäller.
    framebuffer: u32,
    ways: Vec<(Way, Duration)>,
    /// Så många bilder har provats.
    tried: usize,
}

impl Outlet {
    pub fn new(es: bool) -> Self {
        let ways = if es { &EMBEDDED[..] } else { &PLAIN };
        Self { framebuffer: 0, ways: ways.iter().map(|&way| (way, Duration::MAX)).collect(), tried: 0 }
    }

    /// Vägen för nästa bild, och om den ska mätas.
    pub fn next(&mut self, framebuffer: u32) -> (Way, bool) {
        if self.framebuffer != framebuffer {
            (self.framebuffer, self.tried) = (framebuffer, 0);
            self.ways.iter_mut().for_each(|w| w.1 = Duration::MAX);
        }
        if self.tried < TRIES * self.ways.len() {
            return (self.ways[self.tried % self.ways.len()].0, true);
        }
        (self.ways.iter().min_by_key(|w| w.1).expect("minst en").0, false)
    }

    /// Så lång tid tog den som mättes. `None` när den inte gick alls.
    pub fn took(&mut self, time: Option<Duration>) {
        let at = self.tried % self.ways.len();
        self.tried += 1;
        match time {
            Some(time) => self.ways[at].1 = self.ways[at].1.min(time),
            None if self.ways.len() > 1 => {
                self.ways.remove(at);
                self.tried = 0;
            }
            None => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn den_snabbaste_vagen_galler() {
        let mut outlet = Outlet::new(false);
        for framebuffer in [3, 4] {
            let mut seen = Vec::new();
            loop {
                let (way, measured) = outlet.next(framebuffer);
                if !measured {
                    assert_eq!(way, PLAIN[1]);
                    break;
                }
                seen.push(way);
                // En upptagen dator gör en av gångerna långsam.
                let slow = seen.len() <= PLAIN.len();
                outlet.took(Some(Duration::from_millis(if way == PLAIN[1] && !slow { 1 } else { 9 })));
            }
            assert!(PLAIN.iter().all(|way| seen.iter().filter(|s| *s == way).count() == TRIES));
        }
    }

    #[test]
    fn en_vag_som_inte_gar_provas_inte_igen() {
        let mut outlet = Outlet::new(true);
        while let (way, true) = outlet.next(1) {
            outlet.took((!way.copy).then_some(Duration::from_millis(5)));
        }
        assert_eq!(outlet.next(1), (EMBEDDED[1], false));
    }
}
