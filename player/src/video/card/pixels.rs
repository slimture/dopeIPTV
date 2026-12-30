//! The picture out of the GPU's memory, where Cb and Cr are interleaved.
use crate::video::stock::{Frame, Stock};
use crate::video::{Memory, Pixels, Plane};
use std::sync::Arc;

/// Memory that the fetched pictures of a stream take turns with.
#[derive(Default)]
pub struct Shelves(Stock<u8>, Stock<u16>);

impl Shelves {
    /// Each row starts `pitch` bytes after the previous one. Ten bits (`deep`) are
    /// at the top of sixteen.
    pub fn planes(&self, luma: &[u8], chroma: &[u8], pitch: usize, width: usize, height: usize, deep: bool) -> Pixels {
        let ten = |pair: &[u8; 2]| u16::from_le_bytes(*pair) >> 6;
        if deep { fill(&self.1, luma, chroma, pitch, (width, height), ten) } else { fill(&self.0, luma, chroma, pitch, (width, height), |byte: &[u8; 1]| byte[0]) }
    }
}

/// `read` makes a sample of its `SIZE` bytes.
fn fill<T: Copy + Default + Send + Sync + 'static, const SIZE: usize>(
    stock: &Stock<T>,
    luma: &[u8],
    chroma: &[u8],
    pitch: usize,
    (width, height): (usize, usize),
    read: impl Fn(&[u8; SIZE]) -> T,
) -> Pixels
where
    [Plane<T>; 3]: Memory,
{
    let (half, low) = (width / 2, height / 2);
    let mut planes = stock.take([(width, height), (half, low), (half, low)]);
    let [y, cb, cr] = &mut planes;
    // The memory may have an old picture in it, so every row must come from this one.
    assert!(luma.len() >= pitch * height.saturating_sub(1) + width * SIZE && chroma.len() >= pitch * low.saturating_sub(1) + half * 2 * SIZE);
    for (line, y) in luma.chunks(pitch.max(1)).zip(y.data.chunks_exact_mut(width.max(1))) {
        line.as_chunks().0.iter().zip(y).for_each(|(from, to)| *to = read(from));
    }
    // Both chroma planes at once, row by row: it takes half the time compared with one at a time.
    let colours = cb.data.chunks_exact_mut(half.max(1)).zip(cr.data.chunks_exact_mut(half.max(1)));
    for (line, (cb, cr)) in chroma.chunks(pitch.max(1)).zip(colours) {
        for ((both, cb), cr) in line.as_chunks::<SIZE>().0.as_chunks::<2>().0.iter().zip(cb).zip(cr) {
            (*cb, *cr) = (read(&both[0]), read(&both[1]));
        }
    }
    Arc::new(Frame::new(planes, stock.clone())).pixels()
}

/// A black picture, when the GPU is gone and the picture with it.
pub fn black(width: usize, height: usize, deep: bool) -> Pixels {
    let plane = |n: usize, value: u16| (vec![value << if deep { 2 } else { 0 }; (width >> n) * (height >> n)], width >> n);
    let all = [plane(0, 16), plane(1, 128), plane(1, 128)];
    if deep {
        return all.map(|(data, stride)| Plane { data, stride }).into();
    }
    all.map(|(data, stride)| Plane { data: data.into_iter().map(|v| v as u8).collect::<Vec<u8>>(), stride }).into()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::Samples;

    /// Two pictures after each other in the same memory, with room after each row.
    #[test]
    fn varje_punkt_kommer_ratt_ur_kortets_minne() {
        for deep in [false, true] {
            let shelves = Shelves::default();
            let (width, height, size) = (34, 6, if deep { 2 } else { 1 });
            let pitch = width * size + 12;
            for turn in 0..3 {
                let value = |plane: usize, x: usize, y: usize| (turn * 71 + plane * 53 + y * 37 + x * 3) % 251;
                let row = |samples: Vec<usize>| {
                    let mut row: Vec<u8> = samples.iter().flat_map(|&v| if deep { ((v as u16) << 6).to_le_bytes().to_vec() } else { vec![v as u8] }).collect();
                    row.resize(pitch, 0xee);
                    row
                };
                let luma: Vec<u8> = (0..height).flat_map(|y| row((0..width).map(|x| value(0, x, y)).collect())).collect();
                let chroma: Vec<u8> = (0..height / 2).flat_map(|y| row((0..width).map(|x| value(1 + x % 2, x / 2, y)).collect())).collect();
                let Pixels::Memory { owner, .. } = shelves.planes(&luma, &chroma, pitch, width, height, deep) else { panic!() };
                for plane in 0..3 {
                    let (w, h) = if plane == 0 { (width, height) } else { (width / 2, height / 2) };
                    for (x, y) in (0..h).flat_map(|y| (0..w).map(move |x| (x, y))) {
                        let view = owner.plane(plane);
                        let got = match view.samples {
                            Samples::U8(data) => usize::from(data[y * view.stride + x]),
                            Samples::U16(data) => usize::from(data[y * view.stride + x]),
                        };
                        assert_eq!(got, value(plane, x, y), "plan {plane}, {x},{y}, omgång {turn}, tio bitar: {deep}");
                    }
                }
            }
        }
    }
}
