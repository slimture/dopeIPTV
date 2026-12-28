//! Bilden ur kortets minne, där Cb och Cr ligger om vartannat.
use crate::video::{Pixels, Plane};

/// Var rad börjar `pitch` byte efter den förra. Tio bitar (`deep`) ligger
/// överst i sexton.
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
    // Båda färgerna på en gång, rad för rad: det går på halva tiden mot en i taget.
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

/// En svart bild, när kortet är borta och bilden med det.
pub fn black(width: usize, height: usize, deep: bool) -> Pixels {
    let plane = |n: usize, value: u16| (vec![value << if deep { 2 } else { 0 }; (width >> n) * (height >> n)], width >> n);
    let all = [plane(0, 16), plane(1, 128), plane(1, 128)];
    if deep {
        return all.map(|(data, stride)| Plane { data, stride }).into();
    }
    all.map(|(data, stride)| Plane { data: data.into_iter().map(|v| v as u8).collect::<Vec<u8>>(), stride }).into()
}
