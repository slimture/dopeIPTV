//! What the drawing program is told, the same for Metal and Direct3D 11. The colors come from `Recipe` and
//! the positions from `Placing`.
use super::figure::Figure;
use super::view::{Place, SHARPEST, Subject, View};
use crate::video::dolby::Dolby;
use crate::video::light::{self, Grid, Placing, Recipe};
use crate::video::{Matrix, Picture, Primaries, Sampling};

/// Only groups of four, so that the layout is the same in all languages.
#[repr(C)]
#[derive(Clone, Copy, Default)]
pub(crate) struct Values {
    across: [f32; 4],
    down: [f32; 4],
    /// The size of the picture in luma and chroma samples.
    size: [f32; 4],
    /// The offset of the chroma, and where the visible picture starts in the surface.
    shift: [f32; 4],
    step: [f32; 4],
    /// The last visible sample in luma and in chroma.
    last: [f32; 4],
    /// What the texture's values times this give: the picture's own numbers. Then whether it is Dolby
    /// Vision, and whether to draw more simply.
    pack: [f32; 4],
    /// And last whether each pixel on the screen is exactly one of the picture's.
    scale: [f32; 4],
    black: [f32; 4],
    matrix: [[f32; 4]; 3],
    gamut: [[f32; 4]; 3],
    /// And the dithering last.
    soft: [f32; 4],
    tone: [[f32; 4]; 3],
    /// Offset, power, and where the visible chroma starts.
    after: [f32; 4],
    /// Larger, both chroma components in the same texture, convert the light, light in front of the camera.
    how: [f32; 4],
    /// HDR out, the viewer's colors, sharpness, and whether it applies to all three planes.
    what: [f32; 4],
    /// From the three colors of the eye, in Dolby Vision.
    linear: [[f32; 4]; 3],
}

/// Both chroma components in the same texture, where the picture starts, and `Values::pack`.
pub(crate) type Layout = (bool, [usize; 2], [f32; 2]);

fn flag(on: bool) -> f32 {
    f32::from(u8::from(on))
}

/// Does every pixel on the screen lie in the middle of one in the picture, with the same size?
fn exact(place: &Place, size: [f32; 2]) -> bool {
    let [wide, high] = [place.area[2] as f32, place.area[3] as f32];
    let near = |a: f32, b: f32| (a - b).abs() < 1e-2;
    (0..2).all(|n| {
        let [across, down, from] = [0, 1, 2].map(|m| place.map[n * 3 + m] * size[n]);
        // Over the whole width, because a little in each pixel becomes a lot on the other side.
        let whole = if across.abs() > down.abs() { wide } else { high };
        near(across.abs() + down.abs(), whole) && near((0.5 * across / wide + 0.5 * down / high + from).rem_euclid(1.0), 0.5)
    })
}

impl Values {
    /// For a picture on a surface of that size, and where on the surface it ends up.
    pub(crate) fn picture(picture: &Picture, dolby: Option<&Dolby>, recipe: &Recipe, (view, own): &(View, u8), (paired, from, pack): Layout, [w, h]: [usize; 2], wide: bool) -> (Self, [i32; 4]) {
        let format = &picture.format;
        let subject = Subject { size: (format.width, format.height), aspect: format.aspect, turn: *own };
        let place = view.place(subject, w as i32, h as i32);
        let placing = Placing::new(format, &place);
        let tone = view.tone(recipe.weights[0], recipe.weights[1]);
        let (sx, sy) = format.sampling.shift();
        let tint = if format.sampling == Sampling::Mono { (1, 1) } else { format.plane(1) };
        let map = place.map;
        let four = |a: [f32; 2], b: [f32; 2]| [a[0], a[1], b[0], b[1]];
        let three = |a: [f32; 3], b: f32| [a[0], a[1], a[2], b];
        let same = flag(!placing.smaller && exact(&place, placing.size0));
        let mut values = Self {
            across: [map[0], map[1], map[2], 0.0],
            down: [map[3], map[4], map[5], 0.0],
            size: four(placing.size0, placing.size1),
            shift: four(placing.shift1, from.map(|v| v as f32)),
            step: four(placing.step0, placing.step1),
            last: [format.width - 1, format.height - 1, tint.0 - 1, tint.1 - 1].map(|v| v as f32),
            pack: four(pack, [0.0; 2]),
            scale: three(recipe.scale, same),
            black: three(recipe.black, 0.0),
            matrix: rows(recipe.matrix),
            // Changed colors end up between the steps, even with eight bits.
            soft: [0.0, 0.0, 0.0, if tone.is_some() { recipe.step } else { recipe.dither }],
            after: [0.0, 1.0, (from[0] >> sx) as f32, (from[1] >> sy) as f32],
            how: [flag(!placing.smaller), flag(paired), flag(recipe.plan.is_some()), 0.0],
            // In red, green and blue only green is in the first plane, but all should be changed equally.
            what: [flag(wide), flag(tone.is_some()), view.sharpness.clamp(0.0, SHARPEST), flag(format.colours().matrix == Matrix::Rgb)],
            ..Self::default()
        };
        if let Some(own) = dolby {
            values.pack[2] = 1.0;
            values.scale = three([1.0 / f32::from(1u16 << format.depth.0); 3], same);
            values.black = three(own.offset.map(|v| v as f32), 0.0);
            values.matrix = rows(own.matrix);
            values.linear = rows(own.linear);
        }
        if let Some(plan) = &recipe.plan {
            values.how[3] = flag(plan.scene);
            values.soft = three(plan.soft.map(|v| v as f32), values.soft[3]);
            values.gamut = rows(plan.gamut);
        }
        if let Some(tone) = &tone {
            values.tone = [0, 1, 2].map(|n| [tone.matrix[n], tone.matrix[n + 3], tone.matrix[n + 6], 0.0]);
            (values.after[0], values.after[1]) = (tone.offset, tone.power);
        }
        (values, place.area)
    }

    /// More simply, for a GPU that does not keep up.
    #[cfg(any(windows, test))]
    pub(crate) fn simply(mut self) -> Self {
        // Whoever has chosen sharpness should get it.
        self.pack[3] = flag(self.what[2] == 0.0);
        self
    }

    /// For a texture of that size that covers its whole place, such as the subtitles.
    pub(crate) fn flat(size: [i32; 2], wide: bool) -> Self {
        Self::part(size, [0, 0, size[0], size[1]], wide)
    }

    /// For a part of a texture of that size: where it starts, and its size.
    pub(crate) fn part([w, h]: [i32; 2], part: [i32; 4], wide: bool) -> Self {
        let ([w, h], [x, y, across, down]) = ([w as f32, h as f32], part.map(|v| v as f32));
        Self {
            across: [across / w, 0.0, x / w, 0.0],
            down: [0.0, down / h, y / h, 0.0],
            size: [w, h, 0.0, 0.0],
            gamut: rows(light::between(Primaries::Bt709, Primaries::Bt2020)),
            what: [flag(wide), 0.0, 0.0, 0.0],
            ..Self::default()
        }
    }

    /// For the music as a figure, and where it lies.
    pub(crate) fn figure(figure: &Figure, [w, h]: [usize; 2], wide: bool) -> ([i32; 4], Self) {
        let area = figure.kind.area(w as i32, h as i32);
        let [r, g, b, _] = figure.color.map(|c| f32::from(c) / 255.0);
        let [sort, count, pixel] = figure.shape(area[3]);
        (area, Self { size: [sort, count, pixel, 0.0], scale: [r, g, b, 0.0], ..Self::flat([1, 1], wide) })
    }
}

fn rows(grid: Grid) -> [[f32; 4]; 3] {
    grid.map(|row| [row[0] as f32, row[1] as f32, row[2] as f32, 0.0])
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::draw::view::Zoom;

    /// Then one sample is enough, and that is the most common case on a television.
    #[test]
    fn punkt_for_punkt_kanns_igen() {
        let own = View::default();
        let at = |view: View, turn, size: (usize, usize), w, h| {
            let subject = Subject { size, aspect: (0, 0), turn };
            exact(&view.place(subject, w, h), [size.0 as f32, size.1 as f32])
        };
        for turn in 0..4 {
            let (w, h) = if turn % 2 == 0 { (3840, 2160) } else { (2160, 3840) };
            assert!(at(own, turn, (3840, 2160), w, h), "{turn}");
        }
        assert!(at(own, 0, (3840, 1608), 3840, 2160) && at(own, 0, (1920, 804), 1920, 1080), "svart runt om");
        assert!(at(View { crop: Some([100, 60, 400, 300]), ..own }, 0, (720, 576), 400, 300));
        assert!(!at(own, 0, (1920, 1080), 3840, 2160) && !at(own, 0, (3840, 2160), 3838, 2159) && !at(own, 0, (3840, 2160), 3842, 2161));
        assert!(!at(View { zoom: Zoom::Times(1.01), ..own }, 0, (1920, 1080), 1920, 1080));
    }
}
