//! The way from a finished picture in memory to the surface, without a GPU. If the picture is in the
//! surface's own format it is just a copy, but otherwise OpenGL converts every pixel, and there is no
//! way to ask for the format. Therefore the ways are tried on the first pictures, and the one that was
//! fastest is used. The picture is the same with all of them.
use std::time::Duration;

/// How many times each way is tried. The fastest counts.
const TRIES: usize = 2;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Way {
    /// The order in which the colors are sent: BGRA or RGBA.
    pub order: u32,
    /// How the texture should be stored.
    pub inside: i32,
    /// Copied straight, instead of being drawn.
    pub copy: bool,
}

const BGRA: u32 = 0x80e1;
const RGBA: u32 = 0x1908;

impl Way {
    pub fn blue_first(self) -> bool {
        self.order == BGRA
    }
}

/// Always drawn correctly, whatever the surface is. Comes last.
const DRAWN: Way = Way { order: BGRA, inside: RGBA as i32, copy: false };
const PLAIN: [Way; 5] = [
    Way { copy: true, ..DRAWN },
    Way { order: RGBA, inside: 0x8058, copy: true },
    Way { order: BGRA, inside: 0x1907, copy: true },
    Way { order: RGBA, inside: 0x8051, copy: true },
    DRAWN,
];
/// OpenGL ES does not accept blue first without extensions.
const EMBEDDED: [Way; 2] = [Way { order: RGBA, inside: 0x8058, copy: true }, Way { order: RGBA, inside: 0x8058, copy: false }];

#[derive(Debug)]
pub struct Outlet {
    /// The surface that the test applies to.
    framebuffer: u32,
    ways: Vec<(Way, Duration)>,
    /// How many pictures have been tried.
    tried: usize,
}

impl Outlet {
    pub fn new(es: bool) -> Self {
        let ways = if es { &EMBEDDED[..] } else { &PLAIN };
        Self { framebuffer: 0, ways: ways.iter().map(|&way| (way, Duration::MAX)).collect(), tried: 0 }
    }

    /// The way for the next picture, and whether it should be measured.
    pub fn next(&mut self, framebuffer: u32) -> (Way, bool) {
        if self.framebuffer != framebuffer {
            (self.framebuffer, self.tried) = (framebuffer, 0);
            self.ways.iter_mut().for_each(|w| w.1 = Duration::MAX);
        }
        if self.tried < TRIES * self.ways.len() {
            return (self.ways[self.tried % self.ways.len()].0, true);
        }
        (self.ways.iter().min_by_key(|w| w.1).expect("at least one").0, false)
    }

    /// How long the measured one took. `None` when it did not work at all.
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
                // A busy computer makes one of the times slow.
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
