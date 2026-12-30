//! A still image of what is shown, in the right shape and the right colors.
use super::view::{Shape, Subject, View, Zoom};
use super::{png, subtitles::Subtitles};
use crate::text::Cue;
use crate::video::{Matrix, Picture};
use crate::video::light::{Plan, Recipe};
use std::sync::Arc;

/// Eight bits of red, green and blue per pixel, row by row.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Still {
    pub width: usize,
    pub height: usize,
    pub rgb: Vec<u8>,
}

/// No still image gets larger than this, whatever the file says about its shape.
const LARGEST: usize = 16384;

/// How much red and blue weigh in the brightness.
pub fn weights(matrix: Matrix, height: usize) -> (f32, f32) {
    match matrix {
        Matrix::Bt601 => (0.299, 0.114),
        Matrix::Bt709 => (0.2126, 0.0722),
        Matrix::Bt2020 => (0.2627, 0.0593),
        _ if height >= 720 => (0.2126, 0.0722),
        _ => (0.299, 0.114),
    }
}

/// Two neighbors and the weight of the second one, for a chroma sample in half resolution.
fn between(place: f32, most: usize) -> (usize, usize, f32) {
    let place = place.clamp(0.0, most as f32 - 1.0);
    (place as usize, (place as usize + 1).min(most - 1), place.fract())
}

/// A row of the picture, from `x` and as many pixels as `out` holds.
fn row(p: &Picture, x: usize, y: usize, out: &mut [[f32; 3]]) {
    let f = p.format;
    let (red, blue) = weights(f.colours().matrix, f.height);
    let green = 1.0 - red - blue;
    let (black, light, tint) = if f.colour.full_range { (0.0, 255.0, 255.0) } else { (16.0, 219.0, 224.0) };
    // The chroma rows lie midway between the luma rows, but are aligned horizontally.
    let (y0, y1, down) = between((y as f32 - 0.5) / 2.0, f.height.div_ceil(2));
    let lines = [p.bytes(1), p.bytes(2)].map(|(data, stride)| [y0, y1].map(|y| &data[y * stride..]));
    let (own, stride) = p.bytes(0);
    let own = &own[y * stride..];
    for (n, out) in out.iter_mut().enumerate() {
        let (x0, x1, across) = between((x + n) as f32 / 2.0, f.width.div_ceil(2));
        let colour = lines.map(|[a, b]| {
            let mix = |l: &[u8]| f32::from(l[x0]) * (1.0 - across) + f32::from(l[x1]) * across;
            (mix(a) * (1.0 - down) + mix(b) * down - 128.0) / tint
        });
        let y = (f32::from(own[x + n]) - black) / light;
        let (r, b) = (y + 2.0 * (1.0 - red) * colour[1], y + 2.0 * (1.0 - blue) * colour[0]);
        *out = [r, (y - red * r - blue * b) / green, b].map(|v| v.clamp(0.0, 1.0));
    }
}

/// Colors in HDR and in larger color spaces converted for an ordinary screen, as a
/// table over the whole color space: `Plan::show` is too slow for every pixel.
struct Shown(Vec<[f32; 3]>);

impl Shown {
    const STEPS: usize = 64;

    fn new(plan: &Plan) -> Self {
        const SIDE: usize = Shown::STEPS + 1;
        let part = |n: usize| n as f64 / Self::STEPS as f64;
        Self((0..SIDE * SIDE * SIDE).map(|n| plan.show([n / (SIDE * SIDE), n / SIDE % SIDE, n % SIDE].map(part)).map(|v| v as f32)).collect())
    }

    /// Linear between the eight nearest.
    fn show(&self, colour: [f32; 3]) -> [f32; 3] {
        let place = colour.map(|v| v.clamp(0.0, 1.0) * Self::STEPS as f32);
        let low = place.map(|v| (v as usize).min(Self::STEPS - 1));
        let mut out = [0.0; 3];
        for corner in 0..8 {
            let (mut at, mut share) = (0, 1.0);
            for n in 0..3 {
                let up = corner >> n & 1;
                let part = place[n] - low[n] as f32;
                at = at * (Self::STEPS + 1) + low[n] + up;
                share *= if up == 1 { part } else { 1.0 - part };
            }
            out.iter_mut().zip(self.0[at]).for_each(|(out, v)| *out += share * v);
        }
        out
    }
}

/// Weights for four neighbors, the same smooth curve as in OpenGL.
fn curve(x: f32) -> [f32; 4] {
    let (x2, x3) = (x * x, x * x * x);
    [2.0 * x2 - x3 - x, 3.0 * x3 - 5.0 * x2 + 2.0, 4.0 * x2 - 3.0 * x3 + x, x3 - x2].map(|w| w * 0.5)
}

/// For each new pixel: four neighbors and their weights.
fn stretch(old: usize, new: usize) -> Vec<([usize; 4], [f32; 4])> {
    (0..new)
        .map(|n| {
            let place = (n as f32 + 0.5) * old as f32 / new as f32 - 0.5;
            let near = place.floor();
            let at = [-1, 0, 1, 2].map(|d| (near as i64 + d).clamp(0, old as i64 - 1) as usize);
            (at, curve(place - near))
        })
        .collect()
}

/// Is the whole visible picture there?
fn whole(p: &Picture) -> bool {
    let holds = |n| (p.plane(n).width, p.plane(n).height) == p.format.plane(n);
    p.format.width > 0 && p.format.height > 0 && (0..3).all(holds)
}

impl Still {
    /// `turn` is the file's own rotation in quarter turns. From `view`, the colors,
    /// shape, crop and rotation are used, but not zoom or stretching,
    /// which belong to the window. The subtitles are drawn on it if they are given.
    pub fn new(p: &Arc<Picture>, view: &View, turn: u8, text: Option<(&mut Subtitles, &[&Cue])>) -> Option<Self> {
        if !whole(p) {
            return None;
        }
        let p = &p.plain();
        let shape = if view.shape == Shape::Stretched { Shape::Own } else { view.shape };
        let view = View { shape, zoom: Zoom::Times(1.0), ..*view };
        let subject = Subject { size: (p.format.width, p.format.height), aspect: p.format.aspect, turn };
        let [x, y, w, h] = view.cut(subject.size);
        // Square pixels: one side grows, so that nothing is lost.
        let (a, b) = view.shape(subject);
        let ratio = (a / b) / (w as f64 / h as f64);
        let grown = |size: usize, by: f64| ((size as f64 * by).round() as usize).clamp(1, LARGEST.max(size));
        let (new_w, new_h) = if ratio >= 1.0 { (grown(w, ratio), h) } else { (w, grown(h, 1.0 / ratio)) };
        let recipe = Recipe::with(&p.format, false, view.mapping);
        let tone = view.tone(recipe.weights[0], recipe.weights[1]);
        let shown = recipe.plan.as_ref().map(Shown::new);

        let mut line = vec![[0f32; 3]; w];
        let mut colours: Vec<[f32; 3]> = Vec::with_capacity(new_w * h);
        let across = stretch(w, new_w);
        for y in y..y + h {
            row(p, x, y, &mut line);
            if let Some(shown) = &shown {
                line.iter_mut().for_each(|c| *c = shown.show(*c));
            }
            if new_w == w {
                colours.extend_from_slice(&line);
            } else {
                colours.extend(across.iter().map(|(at, part)| [0, 1, 2].map(|c| (0..4).map(|n| line[at[n]][c] * part[n]).sum::<f32>())));
            }
        }
        let byte = |v: [f32; 3]| {
            let v = v.map(|v| v.clamp(0.0, 1.0));
            tone.map_or(v, |t| t.apply(v)).map(|v| (v * 255.0 + 0.5) as u8)
        };
        let mut rgb: Vec<[u8; 3]> = Vec::with_capacity(new_w * new_h);
        if new_h == h {
            rgb.extend(colours.iter().map(|c| byte(*c)));
        } else {
            for (at, part) in stretch(h, new_h) {
                rgb.extend((0..new_w).map(|x| byte([0, 1, 2].map(|c| (0..4).map(|n| colours[at[n] * new_w + x][c] * part[n]).sum::<f32>()))));
            }
        }
        let (width, height, rgb) = turned(new_w, new_h, rgb, view.turns(turn));
        let mut this = Self { width, height, rgb: rgb.into_flattened() };
        if let Some((painter, cues)) = text {
            painter.draw(cues, width, height);
            for (under, over) in this.rgb.chunks_exact_mut(3).zip(painter.canvas.pixels.chunks_exact(4)) {
                if over[3] > 0 {
                    let left = 255 - u32::from(over[3]);
                    under.iter_mut().zip(over).for_each(|(u, &o)| *u = (u32::from(o) + (u32::from(*u) * left + 127) / 255).min(255) as u8);
                }
            }
        }
        Some(this)
    }

    /// Smaller, if it is wider than this. Each new pixel is the mean of those it covers.
    pub fn at_most(self, width: usize) -> Self {
        if width == 0 || width >= self.width {
            return self;
        }
        let height = ((self.height * width) as f64 / self.width as f64).round().max(1.0) as usize;
        // First horizontally, row by row, and then vertically.
        let shares = |old: usize, new: usize| -> Vec<Vec<(usize, f32)>> {
            let step = old as f32 / new as f32;
            (0..new).map(|n| {
                let (from, to) = (n as f32 * step, ((n + 1) as f32 * step).min(old as f32));
                (from as usize..(to.ceil() as usize).min(old)).map(|at| (at, (to.min(at as f32 + 1.0) - from.max(at as f32)) / step)).collect()
            }).collect()
        };
        let (across, down) = (shares(self.width, width), shares(self.height, height));
        let mut rgb = Vec::with_capacity(width * height * 3);
        let mut sums = vec![0f32; width * 3];
        for rows in down {
            sums.fill(0.0);
            for (y, share) in rows {
                let line = &self.rgb[y * self.width * 3..][..self.width * 3];
                for (sum, columns) in sums.chunks_exact_mut(3).zip(&across) {
                    for &(x, part) in columns {
                        sum.iter_mut().zip(&line[x * 3..]).for_each(|(s, &v)| *s += f32::from(v) * part * share);
                    }
                }
            }
            rgb.extend(sums.iter().map(|v| (v + 0.5) as u8));
        }
        Self { width, height, rgb }
    }

    pub fn png(&self) -> Option<Vec<u8>> {
        png::encode(self.width, self.height, &self.rgb)
    }
}

fn turned(w: usize, h: usize, rgb: Vec<[u8; 3]>, turns: u8) -> (usize, usize, Vec<[u8; 3]>) {
    match turns {
        1 => (h, w, (0..w * h).map(|n| rgb[(h - 1 - n % h) * w + n / h]).collect()),
        2 => (w, h, rgb.into_iter().rev().collect()),
        3 => (h, w, (0..w * h).map(|n| rgb[(n % h) * w + w - 1 - n / h]).collect()),
        _ => (w, h, rgb),
    }
}
