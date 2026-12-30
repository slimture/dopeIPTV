//! Film grain (7.18.3) against the reference.
//!
//! dav1d and libaom decode the same stream with and without grain: our grain on
//! the picture without must give the picture with, bit by bit. The parameters are in each
//! frame header, and FFmpeg reads them out. To reach everything that the encoders never
//! choose they are also swapped for random ones before the stream is decoded. Everything is also
//! compared with the pseudocode of the standard, copied as it stands.
//!
//! The streams are made here, with aomenc and FFmpeg, and are small. The programs
//! needed are aomenc, aomdec, dav1d and ffmpeg (with libaom and SVT-AV1).
use dopeplayer::video::av1::consts::{MC_IDENTITY, MC_UNSPECIFIED};
use dopeplayer::video::av1::grain::{GrainScratch, apply_film_grain};
use dopeplayer::video::av1::plane::{Pixel, PlaneMut, PlaneRef};
use dopeplayer::video::av1::tables::GAUSSIAN_SEQUENCE;
use dopeplayer::video::av1::types::FilmGrainParams;
use std::collections::HashMap;
use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Condvar, Mutex};

/// The shape of the picture. Monochrome pictures only have the first plane.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Format {
    pub width: usize,
    pub height: usize,
    pub sub_x: u8,
    pub sub_y: u8,
    pub mono: bool,
    pub bit_depth: u8,
}

impl Format {
    pub const fn new(width: usize, height: usize, layout: u16, bit_depth: u8) -> Self {
        let (sub_x, sub_y) = match layout {
            444 => (0, 0),
            422 => (1, 0),
            _ => (1, 1),
        };
        Self { width, height, sub_x, sub_y, mono: layout == 400, bit_depth }
    }

    fn planes(&self) -> usize {
        if self.mono { 1 } else { 3 }
    }

    fn size(&self, plane: usize) -> (usize, usize) {
        if plane == 0 {
            (self.width, self.height)
        } else {
            ((self.width + usize::from(self.sub_x)) >> self.sub_x, (self.height + usize::from(self.sub_y)) >> self.sub_y)
        }
    }

    fn max(&self) -> u16 {
        (1 << self.bit_depth) - 1
    }
}

/// A picture: the planes separately, row after row without gaps.
pub type Picture = [Vec<u16>; 3];

/// What is put around the visible picture in `ours`: to the right and below.
const MARGIN: (usize, usize) = (5, 3);

/// Our grain on a picture. The planes are in larger fields with junk around them: what
/// is outside the visible picture must neither show in the result nor
/// be overwritten.
pub fn ours(format: Format, params: &FilmGrainParams, picture: &Picture, matrix: u8, scratch: &mut GrainScratch) -> Picture {
    if format.bit_depth == 8 {
        padded::<u8>(format, params, picture, matrix, scratch)
    } else {
        padded::<u16>(format, params, picture, matrix, scratch)
    }
}

fn padded<P: Pixel>(format: Format, params: &FilmGrainParams, picture: &Picture, matrix: u8, scratch: &mut GrainScratch) -> Picture {
    let untouched = P::from_i32(77);
    let mut sizes = [(0, 0); 3];
    let mut source: [Vec<P>; 3] = Default::default();
    let mut target: [Vec<P>; 3] = Default::default();
    for plane in 0..format.planes() {
        let (width, height) = format.size(plane);
        let (stride, rows) = (width + MARGIN.0, height + MARGIN.1);
        sizes[plane] = (stride, rows);
        source[plane] = (0..stride * rows).map(|i| P::from_i32((i * 7919 + plane * 31) as i32 & i32::from(format.max()))).collect();
        for y in 0..height {
            for x in 0..width {
                source[plane][y * stride + x] = P::from_i32(i32::from(picture[plane][y * width + x]));
            }
        }
        target[plane] = vec![untouched; stride * rows];
    }
    let src: [PlaneRef<P>; 3] = std::array::from_fn(|plane| PlaneRef::from_slice(&source[plane], sizes[plane].0, sizes[plane].0, sizes[plane].1));
    let [t0, t1, t2] = &mut target;
    let mut dst = [
        PlaneMut::from_slice(t0, sizes[0].0, sizes[0].0, sizes[0].1),
        PlaneMut::from_slice(t1, sizes[1].0, sizes[1].0, sizes[1].1),
        PlaneMut::from_slice(t2, sizes[2].0, sizes[2].0, sizes[2].1),
    ];
    apply_film_grain(
        params,
        &src,
        &mut dst,
        format.width,
        format.height,
        format.sub_x,
        format.sub_y,
        format.bit_depth,
        format.mono,
        matrix,
        scratch,
    );

    let mut result: Picture = Default::default();
    for plane in 0..format.planes() {
        let (width, height) = format.size(plane);
        let (stride, rows) = sizes[plane];
        for y in 0..rows {
            for x in 0..stride {
                let value = target[plane][y * stride + x];
                if x < width && y < height {
                    result[plane].push(value.to_i32() as u16);
                } else {
                    assert!(value == untouched, "plan {plane}: skrivet utanför bilden vid ({x}, {y})");
                }
            }
        }
    }
    result
}

/// 7.18.3 of the standard copied as it stands, with whole fields and without
/// shortcuts. `out` is OutY, OutU and OutV.
#[allow(clippy::too_many_arguments, clippy::needless_range_loop, clippy::collapsible_else_if)]
fn model(p: &FilmGrainParams, out: &mut [Vec<Vec<i32>>; 3], w: usize, h: usize, sub_x: usize, sub_y: usize, bit_depth: u32, mono_chrome: bool, matrix_coefficients: u8) {
    fn round2(x: i32, n: u32) -> i32 {
        if n == 0 { x } else { (x + (1 << (n - 1))) >> n }
    }
    fn clip3(low: i32, high: i32, x: i32) -> i32 {
        if x < low {
            low
        } else if x > high {
            high
        } else {
            x
        }
    }
    // 7.18.3.2
    fn get_random_number(random_register: &mut u32, bits: u32) -> usize {
        let mut r = *random_register;
        let bit = (r ^ (r >> 1) ^ (r >> 3) ^ (r >> 12)) & 1;
        r = (r >> 1) | (bit << 15);
        let result = (r >> (16 - bits)) & ((1 << bits) - 1);
        *random_register = r;
        result as usize
    }

    // 7.18.3.1
    let num_planes = if mono_chrome { 1 } else { 3 };
    let mut random_register = u32::from(p.grain_seed);
    let grain_center = 128 << (bit_depth - 8);
    let grain_min = -grain_center;
    let grain_max = (256 << (bit_depth - 8)) - 1 - grain_center;

    // 7.18.3.3
    let mut luma_grain = [[0i32; 82]; 73];
    let shift = 12 - bit_depth + u32::from(p.grain_scale_shift);
    for y in 0..73 {
        for x in 0..82 {
            let g = if p.num_y_points > 0 { i32::from(GAUSSIAN_SEQUENCE[get_random_number(&mut random_register, 11)]) } else { 0 };
            luma_grain[y][x] = round2(g, shift);
        }
    }
    let shift = u32::from(p.ar_coeff_shift_minus_6) + 6;
    let lag = i32::from(p.ar_coeff_lag);
    for y in 3..73 {
        for x in 3..82 - 3 {
            let mut s = 0;
            let mut pos = 0;
            'taps: for delta_row in -lag..=0 {
                for delta_col in -lag..=lag {
                    if delta_row == 0 && delta_col == 0 {
                        break 'taps;
                    }
                    let c = i32::from(p.ar_coeffs_y_plus_128[pos]) - 128;
                    s += luma_grain[(y + delta_row) as usize][(x + delta_col) as usize] * c;
                    pos += 1;
                }
            }
            let (y, x) = (y as usize, x as usize);
            luma_grain[y][x] = clip3(grain_min, grain_max, luma_grain[y][x] + round2(s, shift));
        }
    }

    let chroma_w = if sub_x != 0 { 44 } else { 82 };
    let chroma_h = if sub_y != 0 { 38 } else { 73 };
    let mut cb_grain = [[0i32; 82]; 73];
    let mut cr_grain = [[0i32; 82]; 73];
    if !mono_chrome {
        let shift = 12 - bit_depth + u32::from(p.grain_scale_shift);
        random_register = u32::from(p.grain_seed ^ 0xb524);
        for y in 0..chroma_h {
            for x in 0..chroma_w {
                let g = if p.num_cb_points > 0 || p.chroma_scaling_from_luma {
                    i32::from(GAUSSIAN_SEQUENCE[get_random_number(&mut random_register, 11)])
                } else {
                    0
                };
                cb_grain[y][x] = round2(g, shift);
            }
        }
        random_register = u32::from(p.grain_seed ^ 0x49d8);
        for y in 0..chroma_h {
            for x in 0..chroma_w {
                let g = if p.num_cr_points > 0 || p.chroma_scaling_from_luma {
                    i32::from(GAUSSIAN_SEQUENCE[get_random_number(&mut random_register, 11)])
                } else {
                    0
                };
                cr_grain[y][x] = round2(g, shift);
            }
        }
        let shift = u32::from(p.ar_coeff_shift_minus_6) + 6;
        for y in 3..chroma_h as i32 {
            for x in 3..chroma_w as i32 - 3 {
                let mut s0 = 0;
                let mut s1 = 0;
                let mut pos = 0;
                'taps: for delta_row in -lag..=0 {
                    for delta_col in -lag..=lag {
                        let c0 = i32::from(p.ar_coeffs_cb_plus_128[pos]) - 128;
                        let c1 = i32::from(p.ar_coeffs_cr_plus_128[pos]) - 128;
                        if delta_row == 0 && delta_col == 0 {
                            if p.num_y_points > 0 {
                                let mut luma = 0;
                                let luma_x = ((x as usize - 3) << sub_x) + 3;
                                let luma_y = ((y as usize - 3) << sub_y) + 3;
                                for i in 0..=sub_y {
                                    for j in 0..=sub_x {
                                        luma += luma_grain[luma_y + i][luma_x + j];
                                    }
                                }
                                luma = round2(luma, (sub_x + sub_y) as u32);
                                s0 += luma * c0;
                                s1 += luma * c1;
                            }
                            break 'taps;
                        }
                        s0 += cb_grain[(y + delta_row) as usize][(x + delta_col) as usize] * c0;
                        s1 += cr_grain[(y + delta_row) as usize][(x + delta_col) as usize] * c1;
                        pos += 1;
                    }
                }
                let (y, x) = (y as usize, x as usize);
                cb_grain[y][x] = clip3(grain_min, grain_max, cb_grain[y][x] + round2(s0, shift));
                cr_grain[y][x] = clip3(grain_min, grain_max, cr_grain[y][x] + round2(s1, shift));
            }
        }
    }

    // 7.18.3.4
    let from_luma = |plane: usize| plane == 0 || p.chroma_scaling_from_luma;
    let get_x = |plane: usize, i: usize| {
        i32::from(if from_luma(plane) {
            p.point_y_value[i]
        } else if plane == 1 {
            p.point_cb_value[i]
        } else {
            p.point_cr_value[i]
        })
    };
    let get_y = |plane: usize, i: usize| {
        i32::from(if from_luma(plane) {
            p.point_y_scaling[i]
        } else if plane == 1 {
            p.point_cb_scaling[i]
        } else {
            p.point_cr_scaling[i]
        })
    };
    let mut scaling_lut = [[0i32; 256]; 3];
    for plane in 0..num_planes {
        let num_points = usize::from(if from_luma(plane) {
            p.num_y_points
        } else if plane == 1 {
            p.num_cb_points
        } else {
            p.num_cr_points
        });
        if num_points == 0 {
            for x in 0..256 {
                scaling_lut[plane][x] = 0;
            }
        } else {
            for x in 0..get_x(plane, 0) {
                scaling_lut[plane][x as usize] = get_y(plane, 0);
            }
            for i in 0..num_points - 1 {
                let delta_y = get_y(plane, i + 1) - get_y(plane, i);
                let delta_x = get_x(plane, i + 1) - get_x(plane, i);
                let delta = delta_y * ((65536 + (delta_x >> 1)) / delta_x);
                for x in 0..delta_x {
                    let v = get_y(plane, i) + ((x * delta + 32768) >> 16);
                    scaling_lut[plane][(get_x(plane, i) + x) as usize] = v;
                }
            }
            for x in get_x(plane, num_points - 1)..256 {
                scaling_lut[plane][x as usize] = get_y(plane, num_points - 1);
            }
        }
    }

    // 7.18.3.5
    let stripes = h.div_ceil(32);
    let mut noise_stripe = vec![vec![vec![vec![0i32; w + 64]; 34]; 3]; stripes];
    let mut luma_num = 0;
    let mut y = 0;
    while y < h.div_ceil(2) {
        random_register = u32::from(p.grain_seed);
        random_register ^= (((luma_num * 37 + 178) & 255) << 8) as u32;
        random_register ^= ((luma_num * 173 + 105) & 255) as u32;
        let mut x = 0;
        while x < w.div_ceil(2) {
            let rand = get_random_number(&mut random_register, 8);
            let offset_x = rand >> 4;
            let offset_y = rand & 15;
            for plane in 0..num_planes {
                let plane_sub_x = if plane > 0 { sub_x } else { 0 };
                let plane_sub_y = if plane > 0 { sub_y } else { 0 };
                let plane_offset_x = if plane_sub_x != 0 { 6 + offset_x } else { 9 + offset_x * 2 };
                let plane_offset_y = if plane_sub_y != 0 { 6 + offset_y } else { 9 + offset_y * 2 };
                for i in 0..34 >> plane_sub_y {
                    for j in 0..34 >> plane_sub_x {
                        let mut g = if plane == 0 {
                            luma_grain[plane_offset_y + i][plane_offset_x + j]
                        } else if plane == 1 {
                            cb_grain[plane_offset_y + i][plane_offset_x + j]
                        } else {
                            cr_grain[plane_offset_y + i][plane_offset_x + j]
                        };
                        if plane_sub_x == 0 {
                            if j < 2 && p.overlap_flag && x > 0 {
                                let old = noise_stripe[luma_num][plane][i][x * 2 + j];
                                if j == 0 {
                                    g = old * 27 + g * 17;
                                } else {
                                    g = old * 17 + g * 27;
                                }
                                g = clip3(grain_min, grain_max, round2(g, 5));
                            }
                            noise_stripe[luma_num][plane][i][x * 2 + j] = g;
                        } else {
                            if j == 0 && p.overlap_flag && x > 0 {
                                let old = noise_stripe[luma_num][plane][i][x + j];
                                g = old * 23 + g * 22;
                                g = clip3(grain_min, grain_max, round2(g, 5));
                            }
                            noise_stripe[luma_num][plane][i][x + j] = g;
                        }
                    }
                }
            }
            x += 16;
        }
        luma_num += 1;
        y += 16;
    }

    let mut noise_image = vec![vec![vec![0i32; w]; h]; 3];
    for plane in 0..num_planes {
        let plane_sub_x = if plane > 0 { sub_x } else { 0 };
        let plane_sub_y = if plane > 0 { sub_y } else { 0 };
        for y in 0..(h + plane_sub_y) >> plane_sub_y {
            let luma_num = y >> (5 - plane_sub_y);
            let i = y - (luma_num << (5 - plane_sub_y));
            for x in 0..(w + plane_sub_x) >> plane_sub_x {
                let mut g = noise_stripe[luma_num][plane][i][x];
                if plane_sub_y == 0 {
                    if i < 2 && luma_num > 0 && p.overlap_flag {
                        let old = noise_stripe[luma_num - 1][plane][i + 32][x];
                        if i == 0 {
                            g = old * 27 + g * 17;
                        } else {
                            g = old * 17 + g * 27;
                        }
                        g = clip3(grain_min, grain_max, round2(g, 5));
                    }
                } else {
                    if i < 1 && luma_num > 0 && p.overlap_flag {
                        let old = noise_stripe[luma_num - 1][plane][i + 16][x];
                        g = old * 23 + g * 22;
                        g = clip3(grain_min, grain_max, round2(g, 5));
                    }
                }
                noise_image[plane][y][x] = g;
            }
        }
    }

    let scale_lut = |plane: usize, index: i32| {
        let shift = bit_depth - 8;
        let x = (index >> shift) as usize;
        let rem = index - ((x as i32) << shift);
        if bit_depth == 8 || x == 255 {
            scaling_lut[plane][x]
        } else {
            let start = scaling_lut[plane][x];
            let end = scaling_lut[plane][x + 1];
            start + round2((end - start) * rem, shift)
        }
    };
    let clip1 = |x: i32| clip3(0, (1 << bit_depth) - 1, x);
    let (min_value, max_luma, max_chroma);
    if p.clip_to_restricted_range {
        min_value = 16 << (bit_depth - 8);
        max_luma = 235 << (bit_depth - 8);
        if matrix_coefficients == MC_IDENTITY {
            max_chroma = max_luma;
        } else {
            max_chroma = 240 << (bit_depth - 8);
        }
    } else {
        min_value = 0;
        max_luma = (256 << (bit_depth - 8)) - 1;
        max_chroma = max_luma;
    }
    let scaling_shift = u32::from(p.grain_scaling_minus_8) + 8;
    if !mono_chrome {
        for y in 0..(h + sub_y) >> sub_y {
            for x in 0..(w + sub_x) >> sub_x {
                let luma_x = x << sub_x;
                let luma_y = y << sub_y;
                let luma_next_x = (luma_x + 1).min(w - 1);
                let average_luma = if sub_x != 0 { round2(out[0][luma_y][luma_x] + out[0][luma_y][luma_next_x], 1) } else { out[0][luma_y][luma_x] };
                if p.num_cb_points > 0 || p.chroma_scaling_from_luma {
                    let orig = out[1][y][x];
                    let merged = if p.chroma_scaling_from_luma {
                        average_luma
                    } else {
                        let combined = average_luma * (i32::from(p.cb_luma_mult) - 128) + orig * (i32::from(p.cb_mult) - 128);
                        clip1((combined >> 6) + ((i32::from(p.cb_offset) - 256) << (bit_depth - 8)))
                    };
                    let mut noise = noise_image[1][y][x];
                    noise = round2(scale_lut(1, merged) * noise, scaling_shift);
                    out[1][y][x] = clip3(min_value, max_chroma, orig + noise);
                }
                if p.num_cr_points > 0 || p.chroma_scaling_from_luma {
                    let orig = out[2][y][x];
                    let merged = if p.chroma_scaling_from_luma {
                        average_luma
                    } else {
                        let combined = average_luma * (i32::from(p.cr_luma_mult) - 128) + orig * (i32::from(p.cr_mult) - 128);
                        clip1((combined >> 6) + ((i32::from(p.cr_offset) - 256) << (bit_depth - 8)))
                    };
                    let mut noise = noise_image[2][y][x];
                    noise = round2(scale_lut(2, merged) * noise, scaling_shift);
                    out[2][y][x] = clip3(min_value, max_chroma, orig + noise);
                }
            }
        }
    }
    for y in 0..h {
        for x in 0..w {
            let orig = out[0][y][x];
            let mut noise = noise_image[0][y][x];
            noise = round2(scale_lut(0, orig) * noise, scaling_shift);
            if p.num_y_points > 0 {
                out[0][y][x] = clip3(min_value, max_luma, orig + noise);
            }
        }
    }
}

/// `model` on a picture.
pub fn by_the_book(format: Format, params: &FilmGrainParams, picture: &Picture, matrix: u8) -> Picture {
    let mut out: [Vec<Vec<i32>>; 3] = Default::default();
    for plane in 0..format.planes() {
        let (width, _) = format.size(plane);
        out[plane] = picture[plane].chunks(width).map(|row| row.iter().map(|&v| i32::from(v)).collect()).collect();
    }
    model(
        params,
        &mut out,
        format.width,
        format.height,
        usize::from(format.sub_x),
        usize::from(format.sub_y),
        u32::from(format.bit_depth),
        format.mono,
        matrix,
    );
    out.map(|plane| plane.concat().into_iter().map(|v| v as u16).collect())
}

/// Random numbers that are the same every time.
pub struct Random(pub u64);

impl Random {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }

    /// A number from 0 up to but not including `limit`.
    fn below(&mut self, limit: usize) -> usize {
        (self.next() >> 20) as usize % limit
    }

    fn flag(&mut self) -> bool {
        self.below(2) == 1
    }

    fn byte(&mut self) -> u8 {
        self.below(256) as u8
    }
}

/// Seeds that make one of the registers in 7.18.3.2 start at zero, and then it
/// stands still: that of luma, those of the two chroma planes, and the one that chooses tiles in the
/// first and in the second row of 32. Last one with all bits set.
const ZERO_SEEDS: [u16; 6] = [0, 0xb524, 0x49d8, 0xb269, 0xd716, 0xffff];

/// Parameters that can be in a stream for a picture of this shape, chosen
/// so that the extremes are often included. Fields that would not be in the stream
/// get junk: they must not matter.
pub fn random_params(random: &mut Random, format: Format) -> FilmGrainParams {
    fn points(random: &mut Random, values: &mut [u8], scalings: &mut [u8], count: usize) {
        let mut chosen = [false; 256];
        if random.below(3) == 0 {
            chosen[if random.flag() { 0 } else { 255 }] = true;
        }
        while chosen.iter().filter(|&&c| c).count() < count {
            chosen[random.below(256)] = true;
        }
        for (i, value) in (0..256).filter(|&v| chosen[v]).take(count).enumerate() {
            values[i] = value as u8;
        }
        let style = random.below(4);
        for scaling in scalings.iter_mut() {
            *scaling = match style {
                0 => random.byte() / 4,
                1 => [0, 255][random.below(2)],
                _ => random.byte(),
            };
        }
    }
    fn coefficients(random: &mut Random, coeffs: &mut [u8]) {
        let style = random.below(5);
        for c in coeffs {
            *c = match style {
                0 => 128,
                1 => random.byte(),
                2 => [0, 128, 255][random.below(3)],
                _ => (118 + random.below(21)) as u8,
            };
        }
    }

    let mut p = FilmGrainParams { apply_grain: true, update_grain: true, ..Default::default() };
    for bytes in [&mut p.point_y_value[..], &mut p.point_y_scaling, &mut p.point_cb_value, &mut p.point_cb_scaling] {
        bytes.fill_with(|| random.byte());
    }
    for bytes in [&mut p.point_cr_value[..], &mut p.point_cr_scaling] {
        bytes.fill_with(|| random.byte());
    }
    p.grain_seed = match random.below(8) {
        0 => ZERO_SEEDS[random.below(ZERO_SEEDS.len())],
        _ => random.below(65536) as u16,
    };
    let both = format.sub_x == 1 && format.sub_y == 1;
    p.num_y_points = if random.below(5) == 0 { 0 } else { 1 + random.below(14) as u8 };
    points(random, &mut p.point_y_value, &mut p.point_y_scaling, usize::from(p.num_y_points));
    p.chroma_scaling_from_luma = !format.mono && random.below(4) == 0;
    if !(format.mono || p.chroma_scaling_from_luma || both && p.num_y_points == 0) {
        p.num_cb_points = if random.below(4) == 0 { 0 } else { 1 + random.below(10) as u8 };
        p.num_cr_points = if random.below(4) == 0 { 0 } else { 1 + random.below(10) as u8 };
        // With 4:2:0 both chroma planes must have points, or neither of them.
        if both && (p.num_cb_points == 0) != (p.num_cr_points == 0) {
            p.num_cb_points = p.num_cb_points.max(1);
            p.num_cr_points = p.num_cr_points.max(1);
        }
        points(random, &mut p.point_cb_value, &mut p.point_cb_scaling, usize::from(p.num_cb_points));
        points(random, &mut p.point_cr_value, &mut p.point_cr_scaling, usize::from(p.num_cr_points));
    }
    p.grain_scaling_minus_8 = random.below(4) as u8;
    p.ar_coeff_lag = random.below(4) as u8;
    coefficients(random, &mut p.ar_coeffs_y_plus_128);
    coefficients(random, &mut p.ar_coeffs_cb_plus_128);
    coefficients(random, &mut p.ar_coeffs_cr_plus_128);
    p.ar_coeff_shift_minus_6 = random.below(4) as u8;
    p.grain_scale_shift = random.below(4) as u8;
    // With the weights 128, 192 and 256 the chroma grain is scaled directly by luma.
    // That is what the encoders usually choose, so each of them is common here.
    let plain = random.below(3) == 0;
    for (mult, luma_mult, offset) in [(&mut p.cb_mult, &mut p.cb_luma_mult, &mut p.cb_offset), (&mut p.cr_mult, &mut p.cr_luma_mult, &mut p.cr_offset)] {
        *mult = if plain || random.below(3) == 0 { 128 } else { random.byte() };
        *luma_mult = if plain || random.below(3) == 0 { 192 } else { random.byte() };
        *offset = if plain || random.below(3) == 0 { 256 } else { random.below(512) as u16 };
    }
    p.overlap_flag = random.flag();
    p.clip_to_restricted_range = random.flag();
    p
}

/// A picture with random values, where the extremes are common.
pub fn random_picture(random: &mut Random, format: Format) -> Picture {
    let mut picture: Picture = Default::default();
    for plane in 0..format.planes() {
        let (width, height) = format.size(plane);
        let style = random.below(3);
        picture[plane] = (0..width * height)
            .map(|i| match (style, random.below(8)) {
                (0, _) | (1, 0..4) => random.below(usize::from(format.max()) + 1) as u16,
                (1, 4..6) | (2, 0) => 0,
                (1, _) | (2, 1) => format.max(),
                _ => ((i % width) * usize::from(format.max()) / width.max(2)) as u16,
            })
            .collect();
    }
    picture
}

/// The first place where two pictures differ, in words.
pub fn difference(format: Format, ours: &Picture, theirs: &Picture) -> Option<String> {
    for plane in 0..format.planes() {
        let (width, _) = format.size(plane);
        assert_eq!(ours[plane].len(), theirs[plane].len(), "plan {plane} har fel storlek");
        let wrong = ours[plane].iter().zip(&theirs[plane]).filter(|(a, b)| a != b).count();
        if let Some(i) = ours[plane].iter().zip(&theirs[plane]).position(|(a, b)| a != b) {
            return Some(format!(
                "plan {plane}: {wrong} av {} punkter skiljer sig, först ({}, {}) där vi har {} och facit {}",
                ours[plane].len(),
                i % width,
                i / width,
                ours[plane][i],
                theirs[plane][i]
            ));
        }
    }
    None
}

/// At most two tests work at a time, however many threads the tests are run
/// with: this must not take more than two cores.
static FREE: Mutex<usize> = Mutex::new(2);
static FREED: Condvar = Condvar::new();

/// The right to work. It is handed back when the value disappears.
pub struct Slot;

impl Slot {
    pub fn take() -> Self {
        let mut free = FREE.lock().unwrap_or_else(|e| e.into_inner());
        while *free == 0 {
            free = FREED.wait(free).unwrap_or_else(|e| e.into_inner());
        }
        *free -= 1;
        Self
    }
}

impl Drop for Slot {
    fn drop(&mut self) {
        *FREE.lock().unwrap_or_else(|e| e.into_inner()) += 1;
        FREED.notify_one();
    }
}

/// A folder of its own for the files to the external programs, and the right to run
/// them. The folder is removed afterwards.
pub struct Tools {
    dir: PathBuf,
    _slot: Slot,
}

impl Tools {
    pub fn new() -> Self {
        static COUNT: AtomicUsize = AtomicUsize::new(0);
        let slot = Slot::take();
        let root = option_env!("CARGO_TARGET_TMPDIR").map_or_else(std::env::temp_dir, PathBuf::from);
        let dir = root.join(format!("korn-{}-{}", std::process::id(), COUNT.fetch_add(1, Ordering::Relaxed)));
        std::fs::create_dir_all(&dir).unwrap();
        Self { dir, _slot: slot }
    }

    fn file(&self, name: &str) -> String {
        self.dir.join(name).to_str().unwrap().to_owned()
    }

    fn run(&self, program: &str, args: &[&str]) -> String {
        let output = Command::new(program).args(args).output().unwrap_or_else(|e| panic!("testerna behöver {program}: {e}"));
        let errors = String::from_utf8_lossy(&output.stderr).into_owned();
        assert!(output.status.success(), "{program} misslyckades: {args:?}\n{errors}");
        errors
    }

    /// A stream where every picture is a key frame, encoded with libaom from the raw
    /// pictures `input` (see `varied`). `options` is aomenc's own, without the
    /// leading dashes.
    pub fn encode(&self, format: Format, input: &[u8], options: &[&str]) -> Vec<u8> {
        let (raw, output) = (self.file("in.yuv"), self.file("in.ivf"));
        std::fs::write(&raw, input).unwrap();
        let (width, height, limit) = (format.width.to_string(), format.height.to_string(), frames(format, input).to_string());
        let layout = match (format.sub_x, format.sub_y) {
            (0, _) => "444",
            (_, 0) => "422",
            _ => "420",
        };
        let profile = match (format.bit_depth, layout) {
            (12, _) | (_, "422") => "2",
            (_, "444") => "1",
            _ => "0",
        };
        let depth = format.bit_depth.to_string();
        if format.bit_depth == 12 && layout != "420" {
            // aomenc does not accept twelve bits with these shapes from a raw
            // file, but FFmpeg can ask libaom for the same thing.
            let pixels = format!("yuv{layout}p12le");
            let size = format!("{width}x{height}");
            let options = options.join(":");
            let mut args = vec!["-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", &pixels, "-s", &size, "-i", &raw];
            args.extend(["-c:v", "libaom-av1", "-usage", "allintra", "-cpu-used", "8", "-crf", "30", "-threads", "1"]);
            args.extend(["-aom-params", &options, "-f", "ivf", &output]);
            self.run("ffmpeg", &args);
        } else {
            let mut args: Vec<String> = ["--ivf", "--allintra", "--cpu-used=9", "--end-usage=q", "--cq-level=30", "-t", "1", "-q"].map(String::from).to_vec();
            args.extend([format!("--width={width}"), format!("--height={height}"), format!("--limit={limit}"), format!("--profile={profile}")]);
            args.extend([format!("--bit-depth={depth}"), format!("--input-bit-depth={depth}"), format!("--i{layout}")]);
            if format.mono {
                args.push("--monochrome".into());
            }
            args.extend(options.iter().map(|o| format!("--{o}")));
            args.extend(["-o".into(), output.clone(), raw]);
            self.run("aomenc", &args.iter().map(String::as_str).collect::<Vec<_>>());
        }
        std::fs::read(&output).unwrap()
    }

    /// Like `encode`, encoded with SVT-AV1 through FFmpeg. That encoder measures the
    /// noise in the pictures itself, and `strength` says how much of it is to
    /// become grain. Only 4:2:0 with eight or ten bits.
    pub fn encode_svt(&self, format: Format, input: &[u8], strength: u8) -> Vec<u8> {
        assert!(format.sub_x == 1 && format.sub_y == 1 && !format.mono && format.bit_depth <= 10);
        let (raw, output) = (self.file("in.yuv"), self.file("in.ivf"));
        std::fs::write(&raw, input).unwrap();
        let pixels = if format.bit_depth == 8 { "yuv420p" } else { "yuv420p10le" };
        let size = format!("{}x{}", format.width, format.height);
        let options = format!("film-grain={strength}:lp=1");
        let mut args = vec!["-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", pixels, "-s", &size, "-i", &raw];
        args.extend(["-c:v", "libsvtav1", "-preset", "12", "-g", "1", "-svtav1-params", &options, "-f", "ivf", &output]);
        self.run("ffmpeg", &args);
        std::fs::read(&output).unwrap()
    }

    /// The pictures from a stream, with or without grain, decoded with dav1d.
    pub fn dav1d(&self, format: Format, ivf: &[u8], grain: bool) -> Vec<Picture> {
        let (input, output) = (self.file("dav1d.ivf"), self.file("dav1d.yuv"));
        std::fs::write(&input, ivf).unwrap();
        self.run("dav1d", &["-q", "--threads", "1", "--filmgrain", if grain { "1" } else { "0" }, "--muxer", "yuv", "-i", &input, "-o", &output]);
        pictures(format, &std::fs::read(&output).unwrap())
    }

    /// Like `dav1d`, decoded with libaom.
    pub fn aomdec(&self, format: Format, ivf: &[u8], grain: bool) -> Vec<Picture> {
        let (input, output) = (self.file("aomdec.ivf"), self.file("aomdec.yuv"));
        std::fs::write(&input, ivf).unwrap();
        let mut args = vec!["--rawvideo", "-o", &output, &input];
        if !grain {
            args.push("--skip-film-grain");
        }
        self.run("aomdec", &args);
        pictures(format, &std::fs::read(&output).unwrap())
    }

    /// The frame headers in a stream, as FFmpeg reads them.
    pub fn headers(&self, ivf: &[u8]) -> Vec<Header> {
        let input = self.file("trace.ivf");
        std::fs::write(&input, ivf).unwrap();
        let trace = self.run("ffmpeg", &["-hide_banner", "-i", &input, "-c:v", "copy", "-bsf:v", "trace_headers", "-f", "null", "-"]);
        let mut headers = Vec::new();
        let mut sequence = HashMap::new();
        // 0 is something else, 1 the sequence header and 2 a frame header.
        let mut inside = 0;
        for line in trace.lines().filter(|line| line.starts_with("[trace_headers")) {
            let Some((_, text)) = line.split_once("] ") else { continue };
            let words: Vec<&str> = text.split_whitespace().collect();
            if words.len() >= 4 && words[words.len() - 2] == "=" {
                // An element without bits has nothing before the equals sign.
                let bits = if words.len() > 4 { words[2].len() } else { 0 };
                // The value can be negative, like delta_q.
                let value: i64 = words[words.len() - 1].parse().unwrap();
                let field = Field { position: words[0].parse().unwrap(), bits, value: value as u32 };
                match inside {
                    1 => drop(sequence.insert(words[1].to_owned(), field)),
                    2 => drop(headers.last_mut().map(|h: &mut Header| h.fields.insert(words[1].to_owned(), field))),
                    _ => {}
                }
            } else if text.trim() == "Sequence Header" {
                sequence.clear();
                inside = 1;
            } else if text.trim() == "Frame Header" {
                headers.push(Header { sequence: sequence.clone(), fields: HashMap::new() });
                inside = 2;
            } else {
                inside = 0;
            }
        }
        headers
    }
}

impl Drop for Tools {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

/// A syntax element as trace_headers writes it: where it starts,
/// counted in bits from the start of its OBU, how long it is and what it is.
#[derive(Clone, Copy, Debug)]
pub struct Field {
    position: usize,
    bits: usize,
    value: u32,
}

/// A frame header, and the sequence header that applied to it.
pub struct Header {
    sequence: HashMap<String, Field>,
    fields: HashMap<String, Field>,
}

impl Header {
    fn get(&self, name: &str) -> u32 {
        self.fields.get(name).map_or(0, |f| f.value)
    }

    fn sequence(&self, name: &str) -> u32 {
        self.sequence.get(name).map_or(0, |f| f.value)
    }

    /// The shape of the picture according to the sequence header (color_config, 5.5.2).
    pub fn format(&self, width: usize, height: usize) -> Format {
        let profile = self.sequence("seq_profile");
        let bit_depth = match (self.sequence("high_bitdepth"), profile == 2 && self.sequence("twelve_bit") == 1) {
            (0, _) => 8,
            (_, false) => 10,
            _ => 12,
        };
        let mono = self.sequence("mono_chrome") == 1;
        let (sub_x, sub_y) = match profile {
            _ if mono => (1, 1),
            0 => (1, 1),
            1 => (0, 0),
            _ if bit_depth == 12 => (self.sequence("subsampling_x") as u8, self.sequence("subsampling_y") as u8),
            _ => (1, 0),
        };
        Format { width, height, sub_x, sub_y, mono, bit_depth }
    }

    pub fn matrix(&self) -> u8 {
        if self.sequence("color_description_present_flag") == 1 { self.sequence("matrix_coefficients") as u8 } else { MC_UNSPECIFIED }
    }

    /// film_grain_params (5.9.30) for a picture that has all parameters in its
    /// own header.
    pub fn grain(&self) -> FilmGrainParams {
        let mut p = FilmGrainParams { apply_grain: self.get("apply_grain") == 1, ..Default::default() };
        if !p.apply_grain {
            return p;
        }
        assert!(!self.fields.contains_key("update_grain"), "testerna klarar bara nyckelbilder");
        let list = |name: &str, out: &mut [u8]| {
            for (i, value) in out.iter_mut().enumerate() {
                *value = self.get(&format!("{name}[{i}]")) as u8;
            }
        };
        p.update_grain = true;
        p.grain_seed = self.get("grain_seed") as u16;
        p.num_y_points = self.get("num_y_points") as u8;
        list("point_y_value", &mut p.point_y_value);
        list("point_y_scaling", &mut p.point_y_scaling);
        p.chroma_scaling_from_luma = self.get("chroma_scaling_from_luma") == 1;
        p.num_cb_points = self.get("num_cb_points") as u8;
        list("point_cb_value", &mut p.point_cb_value);
        list("point_cb_scaling", &mut p.point_cb_scaling);
        p.num_cr_points = self.get("num_cr_points") as u8;
        list("point_cr_value", &mut p.point_cr_value);
        list("point_cr_scaling", &mut p.point_cr_scaling);
        p.grain_scaling_minus_8 = self.get("grain_scaling_minus_8") as u8;
        p.ar_coeff_lag = self.get("ar_coeff_lag") as u8;
        list("ar_coeffs_y_plus_128", &mut p.ar_coeffs_y_plus_128);
        list("ar_coeffs_cb_plus_128", &mut p.ar_coeffs_cb_plus_128);
        list("ar_coeffs_cr_plus_128", &mut p.ar_coeffs_cr_plus_128);
        p.ar_coeff_shift_minus_6 = self.get("ar_coeff_shift_minus_6") as u8;
        p.grain_scale_shift = self.get("grain_scale_shift") as u8;
        p.cb_mult = self.get("cb_mult") as u8;
        p.cb_luma_mult = self.get("cb_luma_mult") as u8;
        p.cb_offset = self.get("cb_offset") as u16;
        p.cr_mult = self.get("cr_mult") as u8;
        p.cr_luma_mult = self.get("cr_luma_mult") as u8;
        p.cr_offset = self.get("cr_offset") as u16;
        p.overlap_flag = self.get("overlap_flag") == 1;
        p.clip_to_restricted_range = self.get("clip_to_restricted_range") == 1;
        p
    }

    /// Where film_grain_params starts and ends in its OBU, in bits.
    fn grain_span(&self) -> (usize, usize) {
        let start = self.fields["apply_grain"];
        let end = self.fields.get("clip_to_restricted_range").unwrap_or(&start);
        (start.position, end.position + end.bits)
    }
}

/// A pixel as the encoders want it in a raw file.
fn put(data: &mut Vec<u8>, value: usize, format: Format) {
    data.push(value as u8);
    if format.bit_depth > 8 {
        data.push((value >> 8) as u8);
    }
}

/// Moving test pictures for the encoder, plane by plane: ramps over the whole scale,
/// squares at the extremes and noise, so that the scaling and clipping of the grain get to
/// work. Monochrome is encoded from 4:2:0.
pub fn varied(format: Format, frames: usize) -> Vec<u8> {
    let mut random = Random(0x5eed + format.width as u64 * 131 + format.height as u64);
    let max = usize::from(format.max());
    let mut data = Vec::new();
    for frame in 0..frames {
        for plane in 0..3 {
            let (width, height) = Format { mono: false, ..format }.size(plane);
            for y in 0..height {
                for x in 0..width {
                    let value = match (y * 4 / height + plane + frame) % 4 {
                        0 => x * max / width.max(2),
                        1 => [0, max, max / 2, max / 4][(x * 8 / width + y * 8 / height + frame) % 4],
                        2 => random.below(max + 1),
                        _ => (max - y * max / height.max(2)).min(max),
                    };
                    put(&mut data, value, format);
                }
            }
        }
    }
    data
}

/// Test pictures that resemble film: smooth transitions with weak noise everywhere. In
/// such pictures the encoders can measure the grain themselves.
pub fn film(format: Format, frames: usize) -> Vec<u8> {
    let mut random = Random(0xf11a + format.width as u64 * 131 + format.height as u64);
    let max = usize::from(format.max());
    let mut data = Vec::new();
    for frame in 0..frames {
        for plane in 0..3 {
            let (width, height) = Format { mono: false, ..format }.size(plane);
            for y in 0..height {
                for x in 0..width {
                    let smooth = max / 4 + (x + frame) * max / (4 * width + 4 * frames) + y * max / (4 * height);
                    let noise = random.below(max / 16 + 1) + random.below(max / 16 + 1);
                    put(&mut data, smooth + noise - max / 16, format);
                }
            }
        }
    }
    data
}

/// The number of pictures in a raw file.
fn frames(format: Format, input: &[u8]) -> usize {
    let colour = Format { mono: false, ..format };
    let bytes = if format.bit_depth > 8 { 2 } else { 1 };
    let frame: usize = (0..3).map(|plane| colour.size(plane).0 * colour.size(plane).1 * bytes).sum();
    input.len() / frame
}

/// The pictures in what the decoders write: the planes in sequence, one byte per sample
/// with eight bits and otherwise two with the lowest first.
fn pictures(format: Format, data: &[u8]) -> Vec<Picture> {
    let bytes = if format.bit_depth > 8 { 2 } else { 1 };
    let frame: usize = (0..format.planes()).map(|plane| format.size(plane).0 * format.size(plane).1 * bytes).sum();
    assert!(data.len().is_multiple_of(frame), "avkodaren skrev {} byte, och en bild är {frame}", data.len());
    data.chunks(frame)
        .map(|mut data| {
            let mut picture: Picture = Default::default();
            for plane in 0..format.planes() {
                let (width, height) = format.size(plane);
                let (plane_data, rest) = data.split_at(width * height * bytes);
                picture[plane] = plane_data.chunks(bytes).map(|b| u16::from(b[0]) | if bytes == 2 { u16::from(b[1]) << 8 } else { 0 }).collect();
                data = rest;
            }
            picture
        })
        .collect()
}

/// Bits that are written with the highest first.
#[derive(Default)]
struct Bits {
    bytes: Vec<u8>,
    count: usize,
}

impl Bits {
    fn put(&mut self, value: u32, bits: usize) {
        for bit in (0..bits).rev() {
            if self.count.is_multiple_of(8) {
                self.bytes.push(0);
            }
            *self.bytes.last_mut().unwrap() |= ((value >> bit & 1) as u8) << (7 - self.count % 8);
            self.count += 1;
        }
    }
}

/// film_grain_params (5.9.30) for a key frame that is shown.
fn write_grain(bits: &mut Bits, p: &FilmGrainParams, format: Format) {
    bits.put(u32::from(p.apply_grain), 1);
    if !p.apply_grain {
        return;
    }
    let list = |bits: &mut Bits, values: &[u8]| values.iter().for_each(|&v| bits.put(u32::from(v), 8));
    bits.put(u32::from(p.grain_seed), 16);
    bits.put(u32::from(p.num_y_points), 4);
    for i in 0..usize::from(p.num_y_points) {
        list(bits, &[p.point_y_value[i], p.point_y_scaling[i]]);
    }
    if !format.mono {
        bits.put(u32::from(p.chroma_scaling_from_luma), 1);
    }
    if format.mono || p.chroma_scaling_from_luma || format.sub_x == 1 && format.sub_y == 1 && p.num_y_points == 0 {
        assert!(p.num_cb_points == 0 && p.num_cr_points == 0);
    } else {
        bits.put(u32::from(p.num_cb_points), 4);
        for i in 0..usize::from(p.num_cb_points) {
            list(bits, &[p.point_cb_value[i], p.point_cb_scaling[i]]);
        }
        bits.put(u32::from(p.num_cr_points), 4);
        for i in 0..usize::from(p.num_cr_points) {
            list(bits, &[p.point_cr_value[i], p.point_cr_scaling[i]]);
        }
    }
    bits.put(u32::from(p.grain_scaling_minus_8), 2);
    bits.put(u32::from(p.ar_coeff_lag), 2);
    let num_pos_luma = 2 * usize::from(p.ar_coeff_lag) * (usize::from(p.ar_coeff_lag) + 1);
    let num_pos_chroma = if p.num_y_points > 0 { num_pos_luma + 1 } else { num_pos_luma };
    if p.num_y_points > 0 {
        list(bits, &p.ar_coeffs_y_plus_128[..num_pos_luma]);
    }
    if p.chroma_scaling_from_luma || p.num_cb_points > 0 {
        list(bits, &p.ar_coeffs_cb_plus_128[..num_pos_chroma]);
    }
    if p.chroma_scaling_from_luma || p.num_cr_points > 0 {
        list(bits, &p.ar_coeffs_cr_plus_128[..num_pos_chroma]);
    }
    bits.put(u32::from(p.ar_coeff_shift_minus_6), 2);
    bits.put(u32::from(p.grain_scale_shift), 2);
    if p.num_cb_points > 0 {
        list(bits, &[p.cb_mult, p.cb_luma_mult]);
        bits.put(u32::from(p.cb_offset), 9);
    }
    if p.num_cr_points > 0 {
        list(bits, &[p.cr_mult, p.cr_luma_mult]);
        bits.put(u32::from(p.cr_offset), 9);
    }
    bits.put(u32::from(p.overlap_flag), 1);
    bits.put(u32::from(p.clip_to_restricted_range), 1);
}

/// A number in leb128 (4.10.5) and how many bytes it took.
fn leb128(data: &[u8]) -> (usize, usize) {
    let mut value = 0;
    for (i, &byte) in data.iter().enumerate() {
        value |= usize::from(byte & 127) << (7 * i);
        if byte & 128 == 0 {
            return (value, i + 1);
        }
    }
    panic!("leb128 tog slut");
}

/// The same stream with other grain parameters: `params[i]` is written in the i:th
/// frame header, instead of what was there. film_grain_params is last
/// in the header, so the rest of the picture is only moved. Every picture must be a
/// key frame in an OBU of its own of the type OBU_FRAME, as libaom makes them.
pub fn replace_grain(ivf: &[u8], headers: &[Header], params: &[FilmGrainParams], format: Format) -> Vec<u8> {
    let mut out = ivf[..32].to_vec();
    let mut at = 32;
    let mut frame = 0;
    while at < ivf.len() {
        let size = u32::from_le_bytes(ivf[at..at + 4].try_into().unwrap()) as usize;
        let packet = &ivf[at + 12..at + 12 + size];
        let mut unit = Vec::new();
        let mut obu = 0;
        while obu < packet.len() {
            let kind = packet[obu] >> 3 & 15;
            assert!(packet[obu] & 6 == 2, "OBU utan storlek eller med tillägg");
            let (length, length_bytes) = leb128(&packet[obu + 1..]);
            let whole = &packet[obu..obu + 1 + length_bytes + length];
            obu += whole.len();
            if kind != 6 {
                assert!(kind != 3, "bildhuvud i egen OBU");
                unit.extend(whole);
                continue;
            }
            let (start, end) = headers[frame].grain_span();
            let mut bits = Bits::default();
            for bit in 8 * (1 + length_bytes)..start {
                bits.put(u32::from(whole[bit / 8] >> (7 - bit % 8) & 1), 1);
            }
            write_grain(&mut bits, &params[frame], format);
            let mut payload = bits.bytes;
            payload.extend(&whole[end.div_ceil(8)..]);
            unit.push(whole[0]);
            let mut length = payload.len();
            while length >= 128 {
                unit.push(length as u8 | 128);
                length >>= 7;
            }
            unit.push(length as u8);
            unit.extend(payload);
            frame += 1;
        }
        out.extend((unit.len() as u32).to_le_bytes());
        out.extend(&ivf[at + 4..at + 12]);
        out.extend(unit);
        at += 12 + size;
    }
    assert_eq!(frame, params.len(), "strömmen har {frame} bilder");
    out
}

/// An encoded stream with what is needed to test the grain in it: the headers,
/// and the pictures without grain, which both decoders must agree on.
pub struct Stream {
    tools: Tools,
    format: Format,
    ivf: Vec<u8>,
    headers: Vec<Header>,
    clean: Vec<Picture>,
}

impl Stream {
    /// `ivf` must have only key frames, in the shape `format`.
    pub fn new(tools: Tools, format: Format, ivf: Vec<u8>) -> Self {
        let headers = tools.headers(&ivf);
        assert!(!headers.is_empty(), "strömmen har inga bilder");
        assert_eq!(headers[0].format(format.width, format.height), format, "kodaren gjorde en annan form än den vi bad om");
        let clean = tools.dav1d(format, &ivf, false);
        assert_eq!(clean.len(), headers.len(), "antalet bilder");
        assert!(clean == tools.aomdec(format, &ivf, false), "avkodarna är oense om bilden utan korn");
        Self { tools, format, ivf, headers, clean }
    }

    /// `frames` pictures from `varied`, encoded with libaom. `options` is aomenc's
    /// own, without the leading dashes.
    pub fn libaom(format: Format, frames: usize, options: &[&str]) -> Self {
        let tools = Tools::new();
        let ivf = tools.encode(format, &varied(format, frames), options);
        Self::new(tools, format, ivf)
    }

    pub fn matrix(&self) -> u8 {
        self.headers[0].matrix()
    }

    /// Our grain on the pictures without grain against the pictures with grain of both decoders,
    /// when the stream `ivf` has the parameters `params`. Says what differed in
    /// the first picture that was not equal, and otherwise how many pictures
    /// the grain changed something in.
    fn compare(&self, ivf: &[u8], params: &[FilmGrainParams]) -> Result<usize, String> {
        let (format, matrix) = (self.format, self.matrix());
        let dav1d = self.tools.dav1d(format, ivf, true);
        let aomdec = self.tools.aomdec(format, ivf, true);
        assert_eq!((self.clean.len(), dav1d.len(), aomdec.len()), (params.len(), params.len(), params.len()), "antalet bilder");
        let mut scratch = GrainScratch::new();
        let mut changed = 0;
        for (i, p) in params.iter().enumerate() {
            let grainy = ours(format, p, &self.clean[i], matrix, &mut scratch);
            changed += usize::from(grainy != self.clean[i]);
            for (name, theirs) in [("dav1d", &dav1d[i]), ("libaom", &aomdec[i])] {
                if let Some(wrong) = difference(format, &grainy, theirs) {
                    let book = by_the_book(format, p, &self.clean[i], matrix);
                    let verdict = if book == grainy {
                        "standardens pseudokod ger samma som vi"
                    } else if book == *theirs {
                        "standardens pseudokod ger samma som facit"
                    } else {
                        "standardens pseudokod ger något tredje"
                    };
                    return Err(format!("bild {i} mot {name}: {wrong} ({verdict})\n{format:?} matris {matrix}\n{p:?}"));
                }
            }
        }
        Ok(changed)
    }

    /// Tests the grain in the stream as it is, and returns the parameters as
    /// the encoder wrote them. Every picture must have grain that shows.
    pub fn check(&self) -> Vec<FilmGrainParams> {
        let params: Vec<FilmGrainParams> = self.headers.iter().map(Header::grain).collect();
        match self.compare(&self.ivf, &params) {
            Ok(changed) => assert_eq!(changed, params.len(), "kornet syns inte i alla bilder, så de prövar ingenting: {params:?}"),
            Err(wrong) => panic!("{wrong}"),
        }
        params
    }

    /// Swaps the grain parameters in each picture for random ones and tests the grain,
    /// `rounds` times. `adjust` may change the random ones first. The stream must
    /// be encoded with grain, so that the parameters have a place. Returns
    /// the parameters that were tested, and how many pictures the grain showed in.
    pub fn check_random(&self, rounds: usize, seed: u64, mut adjust: impl FnMut(&mut FilmGrainParams)) -> (Vec<FilmGrainParams>, usize) {
        let mut random = Random(seed);
        let mut tried = Vec::new();
        let mut visible = 0;
        for round in 0..rounds {
            let mut params: Vec<FilmGrainParams> = self.headers.iter().map(|_| random_params(&mut random, self.format)).collect();
            params.iter_mut().for_each(&mut adjust);
            let changed = replace_grain(&self.ivf, &self.headers, &params, self.format);
            assert!(self.clean == self.tools.dav1d(self.format, &changed, false), "bilden utan korn ändrades när parametrarna byttes");
            match self.compare(&changed, &params) {
                Ok(changed) => visible += changed,
                Err(wrong) => panic!("omgång {round}: {wrong}"),
            }
            tried.extend(params);
        }
        (tried, visible)
    }
}

/// A stream from libaom where the grain parameters are then swapped for random ones: see
/// `Stream::check_random`.
pub fn random_streams(format: Format, frames: usize, rounds: usize, seed: u64) -> (Vec<FilmGrainParams>, usize) {
    Stream::libaom(format, frames, &["film-grain-test=1"]).check_random(rounds, seed, |_| {})
}

#[test]
fn kornet_foljer_standardens_pseudokod() {
    let _slot = Slot::take();
    let mut random = Random(1);
    let mut scratch = GrainScratch::new();
    // The widest ones have more tiles across than are made at a time.
    let sizes = [(1, 1), (2, 2), (1, 40), (40, 1), (31, 33), (32, 32), (33, 31), (34, 35), (64, 64), (65, 66), (67, 97), (98, 66), (130, 36), (513, 3), (545, 34), (1057, 33)];
    for round in 0..320 {
        let (width, height) = sizes[round % sizes.len()];
        let layout = [420, 420, 444, 422, 400][random.below(5)];
        let format = Format::new(width, height, layout, [8, 10, 12][random.below(3)]);
        let params = random_params(&mut random, format);
        let picture = random_picture(&mut random, format);
        let matrix = if random.below(4) == 0 { MC_IDENTITY } else { MC_UNSPECIFIED };
        let grainy = ours(format, &params, &picture, matrix, &mut scratch);
        let book = by_the_book(format, &params, &picture, matrix);
        if let Some(wrong) = difference(format, &grainy, &book) {
            panic!("omgång {round}: {wrong}\n{format:?} matris {matrix}\n{params:?}");
        }
        // Eight bits may also be in planes with two bytes per sample.
        if format.bit_depth == 8 {
            let wide = padded::<u16>(format, &params, &picture, matrix, &mut scratch);
            assert!(wide == grainy, "omgång {round}: åtta bitar i breda plan gav en annan bild\n{format:?}\n{params:?}");
        }
    }
}

#[test]
fn utan_korn_kopieras_bilden() {
    let _slot = Slot::take();
    let mut random = Random(2);
    let mut scratch = GrainScratch::new();
    for layout in [420, 444, 422, 400] {
        for bit_depth in [8, 10] {
            let format = Format::new(37, 35, layout, bit_depth);
            let picture = random_picture(&mut random, format);
            // First apply_grain zero, then grain without a single point to scale
            // by. Then nothing is clipped either.
            let off = FilmGrainParams { apply_grain: false, ..random_params(&mut random, format) };
            let empty = FilmGrainParams {
                num_y_points: 0,
                num_cb_points: 0,
                num_cr_points: 0,
                chroma_scaling_from_luma: false,
                clip_to_restricted_range: true,
                ..random_params(&mut random, format)
            };
            for params in [off, empty] {
                let result = ours(format, &params, &picture, MC_UNSPECIFIED, &mut scratch);
                assert!(result == picture, "bilden ändrades: {format:?}\n{params:?}");
            }
        }
    }
}

/// The grain applied by two threads that take every other row of 32, from the bottom up.
fn row_by_row<P: Pixel>(format: Format, params: &FilmGrainParams, picture: &Picture, matrix: u8) -> Picture {
    let source: [Vec<P>; 3] = picture.each_ref().map(|plane| plane.iter().map(|&v| P::from_i32(i32::from(v))).collect());
    let mut target: [Vec<P>; 3] = source.each_ref().map(|plane| vec![P::default(); plane.len()]);
    let sizes: [(usize, usize); 3] = std::array::from_fn(|plane| if plane < format.planes() { format.size(plane) } else { (0, 0) });
    let src: [PlaneRef<P>; 3] = std::array::from_fn(|plane| PlaneRef::from_slice(&source[plane], sizes[plane].0, sizes[plane].0, sizes[plane].1));
    let [t0, t1, t2] = &mut target;
    let dst = [
        PlaneMut::from_slice(t0, sizes[0].0, sizes[0].0, sizes[0].1),
        PlaneMut::from_slice(t1, sizes[1].0, sizes[1].0, sizes[1].1),
        PlaneMut::from_slice(t2, sizes[2].0, sizes[2].0, sizes[2].1),
    ];
    let mut scratch = GrainScratch::new();
    let frame = scratch.prepare(params, format.width, format.height, format.sub_x, format.sub_y, format.bit_depth, format.mono, matrix);
    assert!(frame.fits(&src, &dst));
    assert_eq!(frame.rows(), format.height.div_ceil(32));
    std::thread::scope(|scope| {
        for part in 0..2 {
            let (frame, src, mut dst) = (&frame, &src, dst);
            scope.spawn(move || {
                for luma_num in (0..frame.rows()).rev().filter(|n| n % 2 == part) {
                    frame.apply_row(src, &mut dst, luma_num);
                }
                // Rows that do not exist must not do anything.
                frame.apply_row(src, &mut dst, frame.rows());
                frame.apply_row(src, &mut dst, usize::MAX);
            });
        }
    });
    target.map(|plane| plane.iter().map(|v| v.to_i32() as u16).collect())
}

#[test]
fn raderna_gar_att_gora_var_for_sig() {
    // Two threads work here, so the test takes both slots.
    let _slots = [Slot::take(), Slot::take()];
    let mut random = Random(3);
    for format in [Format::new(150, 100, 420, 8), Format::new(97, 131, 444, 10), Format::new(600, 70, 422, 12), Format::new(70, 170, 400, 8)] {
        for round in 0..4 {
            let params = FilmGrainParams { overlap_flag: round < 3, ..random_params(&mut random, format) };
            let picture = random_picture(&mut random, format);
            let whole = ours(format, &params, &picture, MC_UNSPECIFIED, &mut GrainScratch::new());
            let apart = if format.bit_depth == 8 {
                row_by_row::<u8>(format, &params, &picture, MC_UNSPECIFIED)
            } else {
                row_by_row::<u16>(format, &params, &picture, MC_UNSPECIFIED)
            };
            if let Some(wrong) = difference(format, &apart, &whole) {
                panic!("rad för rad blev inte som hela bilden: {wrong}\n{format:?}\n{params:?}");
            }
        }
    }
}

#[test]
fn arbetsminnet_ger_samma_bild_som_ett_nytt() {
    let _slot = Slot::take();
    let mut random = Random(4);
    let format = Format::new(70, 40, 420, 10);
    let picture = random_picture(&mut random, format);
    let mut base = FilmGrainParams {
        apply_grain: true,
        update_grain: true,
        grain_seed: 4711,
        num_y_points: 2,
        num_cb_points: 2,
        num_cr_points: 2,
        grain_scaling_minus_8: 1,
        ar_coeff_lag: 3,
        ar_coeff_shift_minus_6: 1,
        cb_mult: 140,
        cb_luma_mult: 180,
        cb_offset: 250,
        cr_mult: 120,
        cr_luma_mult: 200,
        cr_offset: 260,
        overlap_flag: true,
        ..Default::default()
    };
    (base.point_y_value[0], base.point_y_value[1], base.point_y_scaling[0], base.point_y_scaling[1]) = (20, 200, 60, 160);
    (base.point_cb_value[0], base.point_cb_value[1], base.point_cb_scaling[0], base.point_cb_scaling[1]) = (30, 220, 50, 190);
    (base.point_cr_value[0], base.point_cr_value[1], base.point_cr_scaling[0], base.point_cr_scaling[1]) = (10, 250, 180, 40);
    for (i, c) in base.ar_coeffs_y_plus_128.iter_mut().enumerate() {
        *c = (122 + i % 13) as u8;
    }
    for i in 0..25 {
        base.ar_coeffs_cb_plus_128[i] = (123 + i % 11) as u8;
        base.ar_coeffs_cr_plus_128[i] = (133 - i % 12) as u8;
    }

    // Each one changes a single thing, and every thing must show in the picture.
    let changes: [fn(&mut FilmGrainParams); 27] = [
        |p| p.grain_seed += 1,
        |p| p.num_y_points = 1,
        |p| p.num_y_points = 0,
        |p| p.point_y_value[1] = 180,
        |p| p.point_y_scaling[0] = 70,
        |p| (p.chroma_scaling_from_luma, p.num_cb_points, p.num_cr_points) = (true, 0, 0),
        |p| p.num_cb_points = 1,
        |p| p.point_cb_value[0] = 60,
        |p| p.point_cb_scaling[1] = 150,
        |p| p.num_cr_points = 1,
        |p| p.point_cr_value[1] = 200,
        |p| p.point_cr_scaling[0] = 140,
        |p| p.grain_scaling_minus_8 = 2,
        |p| p.ar_coeff_lag = 2,
        |p| p.ar_coeffs_y_plus_128[23] += 9,
        |p| p.ar_coeffs_cb_plus_128[24] += 9,
        |p| p.ar_coeffs_cr_plus_128[0] += 9,
        |p| p.ar_coeff_shift_minus_6 = 2,
        |p| p.grain_scale_shift = 1,
        |p| p.cb_mult += 9,
        |p| p.cb_luma_mult += 9,
        |p| p.cb_offset += 9,
        |p| p.cr_mult += 9,
        |p| p.cr_luma_mult += 9,
        |p| p.cr_offset += 9,
        |p| p.overlap_flag = false,
        |p| p.clip_to_restricted_range = true,
    ];
    let mut scratch = GrainScratch::new();
    let plain = ours(format, &base, &picture, MC_UNSPECIFIED, &mut scratch);
    assert!(plain == by_the_book(format, &base, &picture, MC_UNSPECIFIED));
    for (i, change) in changes.iter().enumerate() {
        let mut params = base.clone();
        change(&mut params);
        let kept = ours(format, &params, &picture, MC_UNSPECIFIED, &mut scratch);
        let fresh = ours(format, &params, &picture, MC_UNSPECIFIED, &mut GrainScratch::new());
        assert!(kept == fresh, "ändring {i}: något gammalt låg kvar");
        assert!(kept != plain, "ändring {i} syns inte i bilden, så den prövar ingenting");
        assert!(ours(format, &base, &picture, MC_UNSPECIFIED, &mut scratch) == plain, "tillbaka efter ändring {i}");
    }
    // The same parameters for another kind of picture. After the monochrome one, which has
    // no chroma grain, comes one in color that is otherwise the same.
    for other in [Format::new(70, 40, 420, 12), Format::new(70, 40, 444, 10), Format::new(70, 40, 422, 10), Format::new(70, 40, 400, 10), format, Format::new(70, 40, 420, 8)] {
        let picture = random_picture(&mut random, other);
        let kept = ours(other, &base, &picture, MC_UNSPECIFIED, &mut scratch);
        let fresh = ours(other, &base, &picture, MC_UNSPECIFIED, &mut GrainScratch::new());
        assert!(kept == fresh, "{other:?}: något gammalt låg kvar");
        assert!(kept == by_the_book(other, &base, &picture, MC_UNSPECIFIED), "{other:?}");
    }
}

/// Anything at all in each field, also what cannot be in a stream.
fn garbage_params(random: &mut Random) -> FilmGrainParams {
    let mut p = FilmGrainParams {
        apply_grain: random.below(8) != 0,
        grain_seed: random.below(65536) as u16,
        update_grain: random.flag(),
        num_y_points: random.byte(),
        chroma_scaling_from_luma: random.flag(),
        num_cb_points: random.byte(),
        num_cr_points: random.byte(),
        grain_scaling_minus_8: random.byte(),
        ar_coeff_lag: random.byte(),
        ar_coeff_shift_minus_6: random.byte(),
        grain_scale_shift: random.byte(),
        cb_mult: random.byte(),
        cb_luma_mult: random.byte(),
        cb_offset: random.below(65536) as u16,
        cr_mult: random.byte(),
        cr_luma_mult: random.byte(),
        cr_offset: random.below(65536) as u16,
        overlap_flag: random.flag(),
        clip_to_restricted_range: random.flag(),
        ..Default::default()
    };
    for bytes in [&mut p.point_y_value[..], &mut p.point_y_scaling, &mut p.point_cb_value, &mut p.point_cb_scaling, &mut p.point_cr_value] {
        bytes.fill_with(|| random.byte());
    }
    for bytes in [&mut p.point_cr_scaling[..], &mut p.ar_coeffs_y_plus_128, &mut p.ar_coeffs_cb_plus_128, &mut p.ar_coeffs_cr_plus_128] {
        bytes.fill_with(|| random.byte());
    }
    p
}

/// The grain with anything at all in the parameters, in the dimensions and in the planes, which
/// can also be too small, both those read and those written. Nothing
/// may crash, nothing may be written outside the visible picture, and if the planes are not
/// large enough nothing must be written at all.
fn garbage<P: Pixel>(random: &mut Random, scratch: &mut GrainScratch) {
    let untouched = P::from_i32(77);
    let params = garbage_params(random);
    let (width, height) = (random.below(80), random.below(80));
    let (sub_x, sub_y) = (random.below(3) as u8, random.below(3) as u8);
    let mono = random.below(4) == 0;
    let bit_depth = [8, 10, 12, random.byte()][random.below(4)];
    // What each plane must hold.
    let needed = |plane: usize| match plane {
        0 => (width, height),
        _ if mono => (0, 0),
        _ => (width.div_ceil(1 << sub_x.min(1)), height.div_ceil(1 << sub_y.min(1))),
    };
    // The planes that are read and those that are written get their own dimensions.
    let mut sizes = [[(0, 0); 3]; 2];
    let mut fits = true;
    for sizes in &mut sizes {
        for (plane, size) in sizes.iter_mut().enumerate() {
            let (w, h) = needed(plane);
            *size = match random.below(12) {
                0 if w > 0 => (w - 1, h + 2),
                1 if h > 0 => (w + 2, h - 1),
                2 | 3 => (w, h),
                _ => (w + random.below(4), h + random.below(4)),
            };
            fits &= size.0 >= w && size.1 >= h;
        }
    }
    let [from, to] = sizes;
    let source: [Vec<P>; 3] = std::array::from_fn(|plane| (0..from[plane].0 * from[plane].1).map(|_| P::from_i32(random.below(65536) as i32)).collect());
    let mut target: [Vec<P>; 3] = std::array::from_fn(|plane| vec![untouched; to[plane].0 * to[plane].1]);
    let src: [PlaneRef<P>; 3] = std::array::from_fn(|plane| PlaneRef::from_slice(&source[plane], from[plane].0, from[plane].0, from[plane].1));
    let [t0, t1, t2] = &mut target;
    let mut dst = [
        PlaneMut::from_slice(t0, to[0].0, to[0].0, to[0].1),
        PlaneMut::from_slice(t1, to[1].0, to[1].0, to[1].1),
        PlaneMut::from_slice(t2, to[2].0, to[2].0, to[2].1),
    ];
    apply_film_grain(&params, &src, &mut dst, width, height, sub_x, sub_y, bit_depth, mono, random.byte() % 3, scratch);
    // Dimensions that no plane can have.
    apply_film_grain(&params, &src, &mut dst, usize::MAX - random.below(3), usize::MAX - random.below(70), sub_x, sub_y, bit_depth, mono, 2, scratch);

    for plane in 0..3 {
        let (w, h) = if fits { needed(plane) } else { (0, 0) };
        for (i, &value) in target[plane].iter().enumerate() {
            let (x, y) = (i % to[plane].0, i / to[plane].0);
            if x >= w || y >= h {
                assert!(value == untouched, "plan {plane}: skrivet utanför bilden vid ({x}, {y})");
            } else if !params.apply_grain {
                assert!(value == source[plane][y * from[plane].0 + x], "plan {plane}: utan korn ska bilden kopieras");
            }
        }
    }
}

#[test]
fn skrap_valter_ingenting() {
    let _slot = Slot::take();
    let mut random = Random(5);
    let mut scratch = GrainScratch::new();
    for _ in 0..300 {
        garbage::<u8>(&mut random, &mut scratch);
        garbage::<u16>(&mut random, &mut scratch);
    }
}

#[test]
fn plan_med_fel_bitdjup_lamnas_ororda() {
    let _slot = Slot::take();
    let params = FilmGrainParams { apply_grain: true, num_y_points: 1, point_y_scaling: [200; 14], ..Default::default() };
    let source = [vec![100u8; 64 * 64], vec![100; 32 * 32], vec![100; 32 * 32]];
    let mut target = [vec![77u8; 64 * 64], vec![77; 32 * 32], vec![77; 32 * 32]];
    let src: [PlaneRef<u8>; 3] = std::array::from_fn(|plane| PlaneRef::from_slice(&source[plane], 64 >> plane.min(1), 64 >> plane.min(1), 64 >> plane.min(1)));
    let [t0, t1, t2] = &mut target;
    let mut dst = [PlaneMut::from_slice(t0, 64, 64, 64), PlaneMut::from_slice(t1, 32, 32, 32), PlaneMut::from_slice(t2, 32, 32, 32)];
    let mut scratch = GrainScratch::new();
    // The tables are made for ten bits, and the planes have eight.
    let frame = scratch.prepare(&params, 64, 64, 1, 1, 10, false, MC_UNSPECIFIED);
    assert!(!frame.fits(&src, &dst));
    frame.apply_row(&src, &mut dst, 0);
    let frame = scratch.prepare(&params, 64, 64, 1, 1, 8, false, MC_UNSPECIFIED);
    assert!(frame.fits(&src, &dst));
    frame.apply_row(&src, &mut dst, 1);
    assert!(target[0][..32 * 64].iter().all(|&v| v == 77), "skrivet med fel bitdjup");
    assert!(target[0][32 * 64..].iter().any(|&v| v != 100) && target[1][16 * 32..] == source[1][16 * 32..]);
}

#[test]
fn libaoms_egna_provuppsattningar() {
    for test in 1..=16 {
        Stream::libaom(Format::new(98, 66, 420, 8), 2, &[&format!("film-grain-test={test}")]).check();
    }
}

#[test]
fn former_och_bitdjup_mot_avkodarna() {
    // The encoder's sixteen sets spread over all shapes and bit depths,
    // in odd sizes.
    let sizes = [(33, 35), (98, 66), (65, 31), (17, 19)];
    let mut count = 0;
    for layout in [420, 444, 422, 400] {
        for bit_depth in [8, 10, 12] {
            for _ in 0..2 {
                let (width, height) = sizes[count % sizes.len()];
                let test = count * 7 % 16 + 1;
                Stream::libaom(Format::new(width, height, layout, bit_depth), 2, &[&format!("film-grain-test={test}")]).check();
                count += 1;
            }
        }
    }
}

#[test]
fn slumpade_parametrar_mot_avkodarna() {
    let formats = [
        Format::new(98, 66, 420, 8),
        Format::new(33, 35, 420, 10),
        Format::new(67, 34, 444, 8),
        Format::new(65, 37, 422, 10),
        Format::new(40, 70, 400, 8),
        Format::new(35, 67, 420, 12),
        Format::new(66, 33, 444, 10),
        Format::new(3, 5, 422, 8),
    ];
    let mut tried = Vec::new();
    let mut visible = 0;
    for (i, format) in formats.into_iter().enumerate() {
        let (params, changed) = random_streams(format, 4, 3, 100 + i as u64);
        tried.extend(params.into_iter().map(|p| (format, p)));
        visible += changed;
    }
    // Grain in chroma but not in luma is not possible in 4:2:0 and is unusual otherwise,
    // so it gets a stream of its own, with every ar_coeff_lag.
    let format = Format::new(34, 66, 422, 8);
    let mut lag = 0;
    let (params, changed) = Stream::libaom(format, 4, &["film-grain-test=1"]).check_random(1, 99, |p| {
        (p.num_y_points, p.chroma_scaling_from_luma, p.ar_coeff_lag) = (0, false, lag);
        (p.num_cb_points, p.num_cr_points) = (p.num_cb_points.max(1), p.num_cr_points.max(1));
        lag += 1;
    });
    tried.extend(params.into_iter().map(|p| (format, p)));
    visible += changed;
    assert!(tried.len() == 100 && visible >= 80, "kornet syntes bara i {visible} bilder av {}", tried.len());

    // What the encoders rarely choose must have been included.
    type Case<'a> = (String, Box<dyn Fn(Format, &FilmGrainParams) -> bool + 'a>);
    let mut cases: Vec<Case> = Vec::new();
    for value in 0..4 {
        cases.push((format!("ar_coeff_lag {value} i luma"), Box::new(move |_, p| p.ar_coeff_lag == value && p.num_y_points > 0)));
        cases.push((format!("ar_coeff_lag {value} i färg med luma"), Box::new(move |_, p| p.ar_coeff_lag == value && p.num_y_points > 0 && p.num_cb_points > 0)));
        cases.push((format!("ar_coeff_lag {value} i färg utan luma"), Box::new(move |_, p| p.ar_coeff_lag == value && p.num_y_points == 0 && p.num_cr_points > 0)));
        cases.push((format!("ar_coeff_shift_minus_6 {value}"), Box::new(move |_, p| p.ar_coeff_shift_minus_6 == value && p.num_y_points > 0)));
        cases.push((format!("grain_scale_shift {value}"), Box::new(move |_, p| p.grain_scale_shift == value && p.num_y_points > 0)));
        cases.push((format!("grain_scaling_minus_8 {value}"), Box::new(move |_, p| p.grain_scaling_minus_8 == value && p.num_y_points > 0)));
    }
    for flag in [false, true] {
        cases.push((format!("overlap_flag {flag}"), Box::new(move |_, p| p.overlap_flag == flag && p.num_y_points > 0)));
        cases.push((format!("clip_to_restricted_range {flag}"), Box::new(move |_, p| p.clip_to_restricted_range == flag && p.num_y_points > 0)));
        cases.push((format!("clip_to_restricted_range {flag} i färg"), Box::new(move |_, p| p.clip_to_restricted_range == flag && p.num_cb_points > 0)));
        cases.push((format!("chroma_scaling_from_luma {flag}"), Box::new(move |f, p| p.chroma_scaling_from_luma == flag && !f.mono)));
    }
    for (sub_x, sub_y) in [(1, 1), (1, 0), (0, 0)] {
        let here = move |f: Format| !f.mono && (f.sub_x, f.sub_y) == (sub_x, sub_y);
        cases.push((format!("chroma_scaling_from_luma med färgen förminskad {sub_x}, {sub_y}"), Box::new(move |f, p| here(f) && p.chroma_scaling_from_luma && p.num_y_points > 0)));
        cases.push((format!("egna punkter med färgen förminskad {sub_x}, {sub_y}"), Box::new(move |f, p| here(f) && p.num_cb_points > 0 && p.num_cr_points > 0)));
    }
    // The chroma weights: all three as usual, and each one alone different.
    for odd in [[false; 3], [true, false, false], [false, true, false], [false, false, true], [true; 3]] {
        cases.push((
            format!("färgens vikter annorlunda än vanligt: {odd:?}"),
            Box::new(move |_, p| p.num_cb_points > 0 && [p.cb_mult != 128, p.cb_luma_mult != 192, p.cb_offset != 256] == odd),
        ));
    }
    cases.push(("fjorton punkter i luma".into(), Box::new(|_, p| p.num_y_points == 14)));
    cases.push(("tio punkter i färg".into(), Box::new(|_, p| p.num_cb_points == 10 || p.num_cr_points == 10)));
    cases.push(("korn i bara ett färgplan".into(), Box::new(|_, p| (p.num_cb_points == 0) != (p.num_cr_points == 0))));
    cases.push(("färg från luma utan punkter i luma".into(), Box::new(|_, p| p.chroma_scaling_from_luma && p.num_y_points == 0)));
    let missing: Vec<&str> = cases.iter().filter(|(_, case)| !tried.iter().any(|(format, p)| case(*format, p))).map(|(name, _)| name.as_str()).collect();
    assert!(missing.is_empty(), "inget prov med: {missing:?}");
}

#[test]
fn fron_som_staller_registren_pa_noll() {
    for (i, format) in [Format::new(70, 66, 420, 8), Format::new(66, 70, 444, 10)].into_iter().enumerate() {
        let mut next = 0;
        let (tried, visible) = Stream::libaom(format, 6, &["film-grain-test=1"]).check_random(2, 30 + i as u64, |p| {
            p.grain_seed = ZERO_SEEDS[next % ZERO_SEEDS.len()];
            // Grain in all planes.
            p.num_y_points = p.num_y_points.max(1);
            if p.num_cb_points == 0 || p.num_cr_points == 0 {
                (p.chroma_scaling_from_luma, p.num_cb_points, p.num_cr_points) = (true, 0, 0);
            }
            next += 1;
        });
        assert!(tried.len() == 12 && visible >= 10, "kornet syntes bara i {visible} bilder");
    }
}

#[test]
fn identitetsmatrisen_klipper_fargen_som_luma() {
    for (i, bit_depth) in [8, 10].into_iter().enumerate() {
        let stream = Stream::libaom(Format::new(67, 35, 444, bit_depth), 4, &["film-grain-test=1", "matrix-coefficients=identity"]);
        assert_eq!(stream.matrix(), MC_IDENTITY);
        let (tried, visible) = stream.check_random(2, 50 + i as u64, |p| p.clip_to_restricted_range = true);
        assert!(tried.iter().any(|p| p.num_cb_points > 0 && p.num_cr_points > 0) && tried.iter().any(|p| p.chroma_scaling_from_luma));
        assert!(visible >= 6, "kornet syntes bara i {visible} bilder");
    }
}

#[test]
fn kodarens_egen_brusmatning() {
    for bit_depth in [8, 10] {
        let format = Format::new(160, 96, 420, bit_depth);
        let tools = Tools::new();
        let ivf = tools.encode(format, &film(format, 3), &["denoise-noise-level=25"]);
        let params = Stream::new(tools, format, ivf).check();
        assert!(params.iter().any(|p| p.num_y_points > 0), "kodaren hittade inget brus i luma: {params:?}");
    }
}

#[test]
fn brus_uppmatt_av_svt_av1() {
    let format = Format::new(160, 96, 420, 10);
    let tools = Tools::new();
    let ivf = tools.encode_svt(format, &film(format, 3), 30);
    let params = Stream::new(tools, format, ivf).check();
    assert!(params.iter().any(|p| p.num_y_points > 0), "kodaren hittade inget brus i luma: {params:?}");
}

// The last three are broader than the ordinary tests have time for, and take a couple of
// minutes together. Run them after changes to the grain, with
// `cargo test --release --test av1 korn::svep -- --ignored`.

/// All shapes and bit depths in twenty sizes, with 80 random sets of
/// parameters for each.
#[test]
#[ignore]
fn svep_slumpade_parametrar() {
    let sizes = [
        (1, 1), (2, 2), (3, 5), (16, 16), (17, 19), (31, 33), (32, 32), (33, 31), (34, 35), (63, 65),
        (64, 64), (65, 66), (98, 66), (129, 3), (1, 40), (40, 1), (130, 36), (200, 100), (35, 97), (66, 34),
    ];
    let mut seed = 1000;
    let mut tried = 0;
    for layout in [420, 444, 422, 400] {
        for bit_depth in [8, 10, 12] {
            for (width, height) in sizes {
                seed += 1;
                tried += random_streams(Format::new(width, height, layout, bit_depth), 8, 10, seed).0.len();
            }
        }
    }
    assert_eq!(tried, 19200);
}

/// The encoder's sixteen sets in all shapes and bit depths.
#[test]
#[ignore]
fn svep_kodarens_uppsattningar() {
    for layout in [420, 444, 422, 400] {
        for bit_depth in [8, 10, 12] {
            for (width, height) in [(98, 66), (33, 35), (65, 31), (17, 19)] {
                for test in 1..=16 {
                    Stream::libaom(Format::new(width, height, layout, bit_depth), 2, &[&format!("film-grain-test={test}")]).check();
                }
            }
        }
    }
}

/// Pictures with more than 256 rows of 32 and more than 256 tiles across, and
/// the identity matrix with all bit depths.
#[test]
#[ignore]
fn svep_stora_bilder() {
    for (i, (width, height, layout, bit_depth)) in [(8, 8300, 420, 8), (8300, 8, 420, 8), (9, 8231, 444, 10), (8231, 9, 422, 10), (520, 300, 420, 8)].into_iter().enumerate() {
        random_streams(Format::new(width, height, layout, bit_depth), 2, 6, 70 + i as u64);
    }
    for (i, bit_depth) in [8, 10, 12].into_iter().enumerate() {
        let stream = Stream::libaom(Format::new(67, 35, 444, bit_depth), 8, &["film-grain-test=1", "matrix-coefficients=identity"]);
        assert_eq!(stream.matrix(), MC_IDENTITY);
        stream.check_random(10, 50 + i as u64, |_| {});
    }
}
