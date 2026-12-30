//! A decoded surface: the luma in one plane and the two chroma components interleaved in
//! another, the way Apple's hardware lays them out.
use super::Shape;
use crate::video::{Card, Memory, Samples, View};
use std::any::Any;
use std::sync::OnceLock;

/// The memory behind the surface.
pub trait Buffer: Send + Sync + 'static {
    /// Width and height of the luma.
    fn size(&self) -> (usize, usize);
    /// Runs `f` with the plane's bytes and the distance between the rows, or returns false.
    fn read(&self, plane: usize, f: &mut dyn FnMut(&[u8], usize)) -> bool;
}

pub struct Surface<B> {
    /// Drawing with Metal uses it as it is.
    pub buffer: B,
    pub shape: Shape,
    /// Where in the coded picture the buffer begins. The hardware may have cropped away
    /// what is not to be shown.
    pub from: (usize, usize),
    /// OpenGL may take it as it is, without it passing through the computer's memory.
    pub direct: bool,
    /// Fetched to ordinary memory, the first time someone reads them.
    light: OnceLock<Vec<Plain>>,
    tint: OnceLock<Vec<Plain>>,
}

enum Plain {
    Eight(Vec<u8>),
    Deep(Vec<u16>),
}

impl<B: Buffer> Surface<B> {
    /// None when the size is neither the whole coded picture nor the visible one.
    pub fn new(buffer: B, shape: Shape) -> Option<Self> {
        let (x, y, width, height) = shape.visible;
        let from = match buffer.size() {
            size if size == shape.coded => (0, 0),
            size if size == (width, height) => (x, y),
            _ => return None,
        };
        Some(Self { buffer, shape, from, direct: false, light: OnceLock::new(), tint: OnceLock::new() })
    }

    /// All values in one of the buffer's planes, `parts` interleaved, at their
    /// places in the coded picture. What the buffer lacks becomes gray.
    fn fetch(&self, plane: usize, parts: usize) -> Vec<Plain> {
        let (sx, sy) = if plane == 0 { (0, 0) } else { self.shape.sampling.shift() };
        let (width, height) = (self.shape.coded.0 >> sx, self.shape.coded.1 >> sy);
        let (left, top) = (self.from.0 >> sx, self.from.1 >> sy);
        let (inside, rows) = self.buffer.size();
        let columns = inside.div_ceil(1 << sx).min(width - left);
        let rows = rows.div_ceil(1 << sy).min(height - top);
        let depth = self.shape.depth;
        let deep = depth > 8;
        let mut eight = vec![vec![128u8; if deep { 0 } else { width * height }]; parts];
        let mut more = vec![vec![1u16 << (depth - 1); if deep { width * height } else { 0 }]; parts];
        self.buffer.read(plane, &mut |data, stride| {
            for (y, row) in data.chunks(stride.max(1)).take(rows).enumerate() {
                let to = (top + y) * width + left;
                for part in 0..parts {
                    if deep {
                        // The bits are at the top of each word.
                        let points = row.chunks_exact(2 * parts).take(columns);
                        more[part][to..].iter_mut().zip(points).for_each(|(o, p)| *o = u16::from_le_bytes([p[2 * part], p[2 * part + 1]]) >> (16 - depth));
                    } else {
                        eight[part][to..].iter_mut().zip(row.chunks_exact(parts).take(columns)).for_each(|(o, p)| *o = p[part]);
                    }
                }
            }
        });
        if deep { more.into_iter().map(Plain::Deep).collect() } else { eight.into_iter().map(Plain::Eight).collect() }
    }
}

impl<B: Buffer> Memory for Surface<B> {
    fn plane(&self, index: usize) -> View<'_> {
        let (samples, (sx, sy)) = match index {
            0 => (&self.light.get_or_init(|| self.fetch(0, 1))[0], (0, 0)),
            _ => (&self.tint.get_or_init(|| self.fetch(1, 2))[index - 1], self.shape.sampling.shift()),
        };
        let (width, height) = (self.shape.coded.0 >> sx, self.shape.coded.1 >> sy);
        let samples = match samples {
            Plain::Eight(data) => Samples::U8(data),
            Plain::Deep(data) => Samples::U16(data),
        };
        View { samples, stride: width, width, height }
    }
}

impl<B: Buffer> Card for Surface<B> {
    fn any(&self) -> &dyn Any {
        self
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::Sampling;

    struct Block {
        size: (usize, usize),
        planes: [(Vec<u8>, usize); 2],
    }

    impl Buffer for Block {
        fn size(&self) -> (usize, usize) {
            self.size
        }

        fn read(&self, plane: usize, f: &mut dyn FnMut(&[u8], usize)) -> bool {
            f(&self.planes[plane].0, self.planes[plane].1);
            true
        }
    }

    fn numbers(view: View) -> Vec<u16> {
        match view.samples {
            Samples::U8(s) => s.iter().map(|&v| v.into()).collect(),
            Samples::U16(s) => s.to_vec(),
        }
    }

    #[test]
    fn tio_bitar_ligger_hogst_upp_och_fargerna_om_vartannat() {
        let shape = Shape { coded: (4, 2), visible: (0, 0, 4, 2), sampling: Sampling::C420, depth: 10, full: false };
        let words = |v: &[u16]| v.iter().flat_map(|v| (v << 6).to_le_bytes()).collect::<Vec<u8>>();
        // The rows are longer than the picture.
        let planes = [(words(&[1, 2, 3, 1023, 9, 9, 5, 6, 7, 8]), 12), (words(&[500, 600, 501, 601]), 12)];
        let surface = Surface::new(Block { size: (4, 2), planes }, shape).unwrap();
        assert_eq!(numbers(surface.plane(0)), [1, 2, 3, 1023, 5, 6, 7, 8]);
        assert_eq!((numbers(surface.plane(1)), numbers(surface.plane(2))), (vec![500, 501], vec![600, 601]));
    }

    #[test]
    fn klippt_yta_hamnar_ratt_i_den_kodade_bilden() {
        let shape = Shape { coded: (8, 4), visible: (2, 2, 4, 2), sampling: Sampling::C420, depth: 8, full: false };
        let block = |size: (usize, usize)| Block { size, planes: [((1..=8).collect(), 4), (vec![10, 20, 11, 21], 4)] };
        let surface = Surface::new(block((4, 2)), shape).unwrap();
        let light = numbers(surface.plane(0));
        assert_eq!((light.len(), &light[18..22], &light[26..30], light[17]), (32, &[1, 2, 3, 4][..], &[5, 6, 7, 8][..], 128));
        assert_eq!(numbers(surface.plane(1)), [128, 128, 128, 128, 128, 10, 11, 128]);
        assert_eq!(numbers(surface.plane(2)), [128, 128, 128, 128, 128, 20, 21, 128]);
        assert!(Surface::new(block((6, 2)), shape).is_none());
    }
}
