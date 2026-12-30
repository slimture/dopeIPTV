//! The way from a finished picture in memory to the surface, without a GPU. If the picture is in the
//! surface's own format it is just a copy, which costs a third of drawing it. But if it has to be
//! converted, or turned upside down as in a window, a copy costs more than the drawing.
//!
//! Nothing is tried out: a test costs pictures that come late, and the clock does not even tell what is
//! cheapest, since Mesa spreads the work over every core. The picture is the same with all the ways.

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
const BYTE: u32 = 0x1401;

impl Way {
    pub fn blue_first(self) -> bool {
        self.order == BGRA
    }
}

/// Always drawn correctly, whatever the surface is.
const DRAWN: Way = Way { order: BGRA, inside: RGBA as i32, copy: false };
/// OpenGL ES does not accept blue first without extensions.
const EMBEDDED: Way = Way { order: RGBA, inside: 0x8058, copy: false };

#[derive(Debug)]
pub struct Outlet {
    es: bool,
    /// The surface that the way applies to: the framebuffer and its size.
    surface: Option<(u32, [i32; 2])>,
    way: Way,
    /// The way has worked, or cannot fail.
    proven: bool,
}

impl Outlet {
    pub fn new(es: bool) -> Self {
        Self { es, surface: None, way: if es { EMBEDDED } else { DRAWN }, proven: true }
    }

    /// The way for the next picture. `ask` tells in which order and in which type OpenGL would rather
    /// hand out the pixels of the surface, and that is how they are stored.
    pub fn next(&mut self, framebuffer: u32, size: [i32; 2], ask: impl FnOnce() -> (u32, u32)) -> Way {
        if self.surface != Some((framebuffer, size)) {
            self.surface = Some((framebuffer, size));
            let drawn = if self.es { EMBEDDED } else { DRAWN };
            // Framebuffer zero is the window, and there the rows are the other way around.
            self.way = match if framebuffer == 0 { (0, 0) } else { ask() } {
                (RGBA, BYTE) => Way { order: RGBA, inside: 0x8058, copy: true },
                (BGRA, BYTE) if !self.es => Way { copy: true, ..DRAWN },
                _ => drawn,
            };
            self.proven = !self.way.copy;
        }
        self.way
    }

    /// Whether the way has never been used on this surface. Then `went` wants to know how it went.
    pub fn untested(&self) -> bool {
        !self.proven
    }

    /// If the copy did not work, everything on this surface is drawn instead.
    pub fn went(&mut self, good: bool) {
        self.proven = true;
        if !good {
            self.way = if self.es { EMBEDDED } else { DRAWN };
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kopia_bara_i_ytans_eget_format() {
        let size = [1920, 1080];
        for (es, drawn) in [(false, DRAWN), (true, EMBEDDED)] {
            let mut outlet = Outlet::new(es);
            assert_eq!(outlet.next(0, size, || unreachable!("fönstret behöver inte frågas")), drawn);
            assert!(!outlet.untested());
            let way = outlet.next(3, size, || (RGBA, BYTE));
            assert!(way.copy && !way.blue_first() && outlet.untested());
            // Asked once for each surface and size.
            assert_eq!(outlet.next(3, size, || unreachable!()), way);
            let way = outlet.next(3, [640, 360], || (BGRA, BYTE));
            assert_eq!((way.copy, way.blue_first()), (!es, !es));
            // Ten bits, floating point, or no answer at all.
            for (n, answer) in [(RGBA, 0x8368), (RGBA, 0x1406), (0, 0)].into_iter().enumerate() {
                assert_eq!(outlet.next(10 + n as u32, size, || answer), drawn);
            }
        }
    }

    #[test]
    fn en_kopia_som_inte_gar_provas_inte_igen() {
        let mut outlet = Outlet::new(false);
        assert!(outlet.next(1, [2, 2], || (RGBA, BYTE)).copy);
        outlet.went(false);
        assert_eq!((outlet.next(1, [2, 2], || unreachable!()), outlet.untested()), (DRAWN, false));
    }
}
