//! The picture out of the GPU's memory, where Cb and Cr are interleaved.
use crate::video::{Pixels, Plane};

/// Each row starts `pitch` bytes after the previous one. Ten bits (`deep`) are
/// at the top of sixteen.
pub fn planes(luma: &[u8], chroma: &[u8], pitch: usize, width: usize, height: usize, deep: bool) -> Pixels {
    let half = width / 2;
    let row = width * if deep { 2 } else { 1 };
    let lumas = luma.chunks(pitch).take(height).map(|line| &line[..row]);
    let chromas = chroma.chunks(pitch).take(height / 2).map(|line| &line[..row]);
    if !deep {
        let mut y = Vec::with_capacity(width * height);
        if pitch == width { y.extend_from_slice(&luma[..width * height]) } else { lumas.for_each(|line| y.extend_from_slice(line)) }
        let split = |n: usize| chromas.clone().flat_map(|line| line.iter().skip(n).step_by(2).copied()).collect();
        return [Plane { data: y, stride: width }, Plane { data: split(0), stride: half }, Plane { data: split(1), stride: half }].into();
    }
    // Both chroma planes at once, row by row: it takes half the time compared with one at a time.
    let read = |pair: &[u8]| u16::from_le_bytes([pair[0], pair[1]]) >> 6;
    let mut y = Vec::with_capacity(width * height);
    lumas.for_each(|line| y.extend(line.chunks_exact(2).map(read)));
    let mut colours = [vec![0; half * (height / 2)], vec![0; half * (height / 2)]];
    let [cb, cr] = &mut colours;
    for ((line, cb), cr) in chromas.zip(cb.chunks_exact_mut(half)).zip(cr.chunks_exact_mut(half)) {
        for ((both, cb), cr) in line.chunks_exact(4).zip(cb).zip(cr) {
            (*cb, *cr) = (read(both), read(&both[2..]));
        }
    }
    let [cb, cr] = colours;
    [Plane { data: y, stride: width }, Plane { data: cb, stride: half }, Plane { data: cr, stride: half }].into()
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
