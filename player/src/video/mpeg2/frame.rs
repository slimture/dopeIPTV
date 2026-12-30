//! The picture being decoded, and what never reached it.
use super::Plane;
use crate::video::stock;

pub type Stock = stock::Stock<u8>;
pub type Frame = stock::Frame<u8>;

pub type Planes = [Plane; 3];

/// The planes while they are being filled, and which macroblocks have come.
pub struct Canvas {
    pub planes: Planes,
    /// Row by row. In fields, all rows of the top one come first.
    pub arrived: Vec<bool>,
    /// The size in macroblocks.
    mb: (usize, usize),
}

impl Canvas {
    pub fn new(stock: &Stock, mb: (usize, usize)) -> Self {
        Self { planes: stock.take(sizes(mb)), arrived: vec![false; mb.0 * mb.1], mb }
    }

    /// What never came shows what was there before, or gray if there was nothing. `fields` says
    /// that the picture comes in two fields, and `only` that only the top (false) or bottom one of
    /// them is to be filled.
    pub fn fill(&mut self, before: Option<&Frame>, fields: bool, only: Option<bool>) {
        let (width, height) = self.mb;
        let rows = if fields { height / 2 } else { height };
        for (index, arrived) in self.arrived.chunks_exact(width).take(if fields { 2 * rows } else { rows }).enumerate() {
            let (row, bottom) = (index % rows, index >= rows);
            if only.is_some_and(|only| only != bottom) {
                continue;
            }
            for x in (0..width).filter(|&x| !arrived[x]) {
                patch(&mut self.planes, before, x, |size, y| {
                    if fields { (row * size + y) * 2 + usize::from(bottom) } else { row * size + y }
                });
            }
        }
        // With an odd height the fields never get a last row.
        if fields && height % 2 == 1 {
            (0..width).for_each(|x| patch(&mut self.planes, before, x, |size, y| (height - 1) * size + y));
        }
    }
}

/// The sizes of the planes for this many macroblocks.
fn sizes((width, height): (usize, usize)) -> [(usize, usize); 3] {
    [16, 8, 8].map(|size| (width * size, height * size))
}

/// Fills a macroblock. `line` gives the row in a plane from the macroblock's size there and the
/// row within it.
fn patch(planes: &mut Planes, before: Option<&Frame>, x: usize, line: impl Fn(usize, usize) -> usize) {
    for (index, size) in [16, 8, 8].into_iter().enumerate() {
        let plane = &mut planes[index];
        for y in 0..size {
            let at = line(size, y) * plane.stride + x * size;
            let to = &mut plane.data[at..at + size];
            match before {
                Some(before) => to.copy_from_slice(&before.planes[index].data[at..at + size]),
                None => to.fill(if index == 0 { 16 } else { 128 }),
            }
        }
    }
}

#[cfg(test)]
mod prov {
    use super::*;

    fn full(stock: &Stock, mb: (usize, usize), value: u8) -> Planes {
        let mut planes = stock.take(sizes(mb));
        planes.iter_mut().for_each(|p| p.data.fill(value));
        planes
    }

    #[test]
    fn det_som_saknas_tas_fran_bilden_fore() {
        let (stock, mb) = (Stock::default(), (3, 5));
        let before = Frame::new(full(&stock, mb, 7), stock.clone());
        for fields in [false, true] {
            let mut canvas = Canvas { planes: full(&stock, mb, 9), arrived: vec![true; 15], mb };
            // Row 1 in the picture, or in the top field. Row 3 is row 1 in the bottom one.
            (canvas.arrived[4], canvas.arrived[11]) = (false, false);
            canvas.fill(Some(&before), fields, None);
            for (plane, size) in canvas.planes.iter().zip([16, 8, 8]) {
                for (i, &dot) in plane.data.iter().enumerate() {
                    let (x, y) = (i % plane.stride / size, i / plane.stride);
                    let missing = match fields {
                        false => (x, y / size) == (1, 1) || (x, y / size) == (2, 3),
                        true => y >= 4 * size || y >= 2 * size && [(1, 0), (2, 1)].contains(&(x, y % 2)),
                    };
                    assert_eq!(dot, if missing { 7 } else { 9 }, "{fields} {x} {y}");
                }
            }
        }
    }
}
