//! How the picture should appear: colors, shape, crop and rotation. It is computed
//! here, and whoever draws (OpenGL or the still image) uses the answer.

use crate::video::tone::Mapping;

/// The shape of the picture on the screen.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub enum Shape {
    /// As the file says.
    #[default]
    Own,
    /// Width divided by height, as the picture appears after the rotation.
    Is(f32),
    /// Fills the surface, whatever it looks like.
    Stretched,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Zoom {
    /// 1 is the whole picture.
    Times(f32),
    /// Large enough that no black is visible.
    Fill,
}

/// The viewer's choices. The colors go from -100 to 100, and 0 changes nothing.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct View {
    pub brightness: f32,
    pub contrast: f32,
    pub saturation: f32,
    pub gamma: f32,
    pub shape: Shape,
    pub zoom: Zoom,
    /// Left, top edge, width and height in the picture's own pixels, before the rotation.
    pub crop: Option<[u32; 4]>,
    /// Quarter turns clockwise, in addition to what the file says.
    pub turn: u8,
    /// Sharpness in what is drawn on the screen, from 0 to `SHARPEST`. The still image is without.
    pub sharpness: f32,
    /// How HDR is shown on an ordinary screen.
    pub mapping: Mapping,
}

/// The maximum sharpness.
pub const SHARPEST: f32 = 3.0;

impl Default for View {
    fn default() -> Self {
        Self {
            brightness: 0.0, contrast: 0.0, saturation: 0.0, gamma: 0.0, shape: Shape::Own, zoom: Zoom::Times(1.0), crop: None, turn: 0,
            sharpness: 0.0, mapping: Mapping::default(),
        }
    }
}

/// The color change, made last on red, green and blue from 0 to 1:
/// `(matrix * rgb + offset)`, clipped to 0..1, raised to `power`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Tone {
    /// Column by column, as in OpenGL.
    pub matrix: [f32; 9],
    pub offset: f32,
    pub power: f32,
}

impl Tone {
    pub fn apply(&self, [r, g, b]: [f32; 3]) -> [f32; 3] {
        let m = &self.matrix;
        [0, 1, 2].map(|n| (m[n] * r + m[n + 3] * g + m[n + 6] * b + self.offset).clamp(0.0, 1.0).powf(self.power))
    }
}

/// The picture to draw: size in pixels, shape (zero is square pixels)
/// and quarter turns clockwise according to the file.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Subject {
    pub size: (usize, usize),
    pub aspect: (u32, u32),
    pub turn: u8,
}

/// Where the picture ends up on a surface.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Place {
    /// The part of the surface where the picture is visible: left, top edge, width and height.
    /// The subtitles are also placed here.
    pub area: [i32; 4],
    /// From a position in `area` to one in the picture, both from 0 to 1 with zero
    /// at the top left: `x' = a x + b y + c` and `y' = d x + e y + f`.
    pub map: [f32; 6],
    /// The picture gets smaller than it is in some direction.
    pub smaller: bool,
}

impl View {
    /// `red` and `blue` are how much the colors weigh in the brightness, for example
    /// 0.2126 and 0.0722. `None` when nothing is changed.
    pub fn tone(&self, red: f32, blue: f32) -> Option<Tone> {
        let part = |v: f32| if v.is_finite() { v.clamp(-100.0, 100.0) / 100.0 } else { 0.0 };
        let values = [self.brightness, self.contrast, self.saturation, self.gamma].map(part);
        if values == [0.0; 4] {
            return None;
        }
        let [brightness, contrast, saturation, gamma] = values;
        let (contrast, saturation) = (1.0 + contrast, 1.0 + saturation);
        let weights = [red, 1.0 - red - blue, blue];
        let mut matrix = [0.0; 9];
        for (column, weight) in weights.iter().enumerate() {
            for row in 0..3 {
                let own = if row == column { saturation } else { 0.0 };
                matrix[column * 3 + row] = contrast * (own + (1.0 - saturation) * weight);
            }
        }
        // From one eighth to eight, with 1 in the middle.
        Some(Tone { matrix, offset: brightness, power: 8f32.powf(-gamma) })
    }

    /// Quarter turns clockwise in total.
    pub fn turns(&self, own: u8) -> u8 {
        (self.turn % 4 + own % 4) % 4
    }

    /// The crop in whole pixels, always inside the picture and never empty.
    pub fn cut(&self, (width, height): (usize, usize)) -> [usize; 4] {
        let whole = [0, 0, width, height];
        let Some([x, y, w, h]) = self.crop.map(|c| c.map(|v| v as usize)) else { return whole };
        if x >= width || y >= height || w == 0 || h == 0 {
            return whole;
        }
        [x, y, w.min(width - x), h.min(height - y)]
    }

    /// Width divided by height for what is visible, before the rotation, as a fraction.
    pub fn shape(&self, s: Subject) -> (f64, f64) {
        let [_, _, w, h] = self.cut(s.size);
        let (width, height) = (s.size.0.max(1) as f64, s.size.1.max(1) as f64);
        let (a, b) = match self.shape {
            Shape::Is(shape) if shape.is_finite() && shape > 0.0 => {
                let shape = f64::from(shape.clamp(0.01, 100.0));
                if self.turns(s.turn) % 2 == 1 { (1.0, shape) } else { (shape, 1.0) }
            }
            _ if s.aspect.0 == 0 || s.aspect.1 == 0 => (width, height),
            _ => (f64::from(s.aspect.0), f64::from(s.aspect.1)),
        };
        (a * w as f64 * height, b * h as f64 * width)
    }

    pub fn place(&self, s: Subject, width: i32, height: i32) -> Place {
        let turns = self.turns(s.turn);
        let (a, b) = self.shape(s);
        let (a, b) = if turns % 2 == 1 { (b, a) } else { (a, b) };
        let (wide, high) = (f64::from(width), f64::from(height));
        let round = |v: f64| ((v + 0.5).floor()).max(1.0);
        // The largest box with the shape of the picture, in whole pixels.
        let (w, h) = match self.shape {
            Shape::Stretched => (wide, high),
            _ if wide * b > high * a => (round(high * a / b), high),
            _ => (wide, round(wide * b / a)),
        };
        let zoom = match self.zoom {
            Zoom::Fill => (wide / w).max(high / h),
            Zoom::Times(z) if z.is_finite() => f64::from(z.clamp(0.01, 100.0)),
            Zoom::Times(_) => 1.0,
        };
        let (w, h) = if zoom == 1.0 { (w, h) } else { (round(w * zoom), round(h * zoom)) };
        let (x, y) = (((wide - w) / 2.0).trunc(), ((high - h) / 2.0).trunc());
        // What is visible of it, and where that lies in it.
        let (left, top) = (x.max(0.0), y.max(0.0));
        let (right, bottom) = ((x + w).min(wide), (y + h).min(high));
        let (u0, u1) = ((left - x) / w, (right - x) / w);
        let (v0, v1) = ((top - y) / h, (bottom - y) / h);
        // From the rotated back to the unrotated: `px = p · (x, y, 1)`.
        let (across, down) = ([u1 - u0, 0.0, u0], [0.0, v1 - v0, v0]);
        let back = |r: [f64; 3]| [-r[0], -r[1], 1.0 - r[2]];
        let (px, py) = match turns {
            0 => (across, down),
            1 => (down, back(across)),
            2 => (back(across), back(down)),
            _ => (back(down), across),
        };
        let [cx, cy, cw, ch] = self.cut(s.size);
        let (sw, sh) = (s.size.0.max(1) as f64, s.size.1.max(1) as f64);
        let part = |r: [f64; 3], from: usize, size: usize, all: f64| {
            let (size, from) = (size as f64 / all, from as f64 / all);
            [r[0] * size, r[1] * size, r[2] * size + from].map(|v| v as f32)
        };
        let (px, py) = (part(px, cx, cw, sw), part(py, cy, ch, sh));
        let (shown_w, shown_h) = if turns % 2 == 1 { (h, w) } else { (w, h) };
        Place {
            area: [left as i32, top as i32, (right - left) as i32, (bottom - top) as i32],
            map: [px[0], px[1], px[2], py[0], py[1], py[2]],
            smaller: shown_w < cw as f64 || shown_h < ch as f64,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const HD: Subject = Subject { size: (1920, 1080), aspect: (16, 9), turn: 0 };

    #[test]
    fn hela_bilden_utan_andringar() {
        let v = View::default();
        assert_eq!(v.place(HD, 1280, 720), Place { area: [0, 0, 1280, 720], map: [1.0, 0.0, 0.0, 0.0, 1.0, 0.0], smaller: true });
        assert_eq!(v.place(HD, 2000, 2000).area, [0, 437, 2000, 1125]);
        let tv = Subject { size: (720, 576), aspect: (4, 3), turn: 0 };
        assert_eq!(v.place(tv, 640, 360).area, [80, 0, 480, 360]);
        assert_eq!(v.tone(0.2126, 0.0722), None);
    }

    /// Where in the picture a position on the surface comes from, in the picture's pixels.
    fn from(v: &View, s: Subject, (w, h): (i32, i32), (x, y): (f32, f32)) -> (f32, f32) {
        let p = v.place(s, w, h);
        let x = (x - p.area[0] as f32) / p.area[2] as f32;
        let y = (y - p.area[1] as f32) / p.area[3] as f32;
        let m = p.map;
        ((m[0] * x + m[1] * y + m[2]) * s.size.0 as f32, (m[3] * x + m[4] * y + m[5]) * s.size.1 as f32)
    }

    #[test]
    fn vridning_utsnitt_och_zoom() {
        let near = |a: (f32, f32), b: (f32, f32)| assert!((a.0 - b.0).abs() < 0.01 && (a.1 - b.1).abs() < 0.01, "{a:?} {b:?}");
        // A quarter turn clockwise: what was at the bottom left ends up at the top left.
        let phone = Subject { turn: 1, ..HD };
        let v = View::default();
        assert_eq!(v.place(phone, 1080, 1920).area, [0, 0, 1080, 1920]);
        near(from(&v, phone, (1080, 1920), (0.0, 0.0)), (0.0, 1080.0));
        near(from(&v, phone, (1080, 1920), (1080.0, 0.0)), (0.0, 0.0));
        near(from(&v, phone, (1080, 1920), (0.0, 1920.0)), (1920.0, 1080.0));
        let half = View { turn: 1, ..v };
        near(from(&half, phone, (1920, 1080), (0.0, 0.0)), (1920.0, 1080.0));
        let back = View { turn: 3, ..v };
        assert_eq!(back.place(phone, 1920, 1080), v.place(HD, 1920, 1080));
        near(from(&back, HD, (1080, 1920), (0.0, 0.0)), (1920.0, 0.0));
        // Black borders removed: 1920x800 from the middle.
        let cut = View { crop: Some([0, 140, 1920, 800]), ..v };
        assert_eq!(cut.place(HD, 1920, 1080).area, [0, 140, 1920, 800]);
        near(from(&cut, HD, (1920, 1080), (0.0, 140.0)), (0.0, 140.0));
        let fill = View { zoom: Zoom::Fill, ..cut };
        assert_eq!(fill.place(HD, 1920, 1080).area, [0, 0, 1920, 1080]);
        near(from(&fill, HD, (1920, 1080), (960.0, 1080.0)), (960.0, 940.0));
        // A crop outside the picture does not count, and one that sticks out is shortened.
        assert_eq!(View { crop: Some([5000, 0, 10, 10]), ..v }.cut((1920, 1080)), [0, 0, 1920, 1080]);
        assert_eq!(View { crop: Some([1900, 0, u32::MAX, 10]), ..v }.cut((1920, 1080)), [1900, 0, 20, 10]);
        let double = View { zoom: Zoom::Times(2.0), ..v };
        assert_eq!(double.place(HD, 1920, 1080).area, [0, 0, 1920, 1080]);
        near(from(&double, HD, (1920, 1080), (0.0, 0.0)), (480.0, 270.0));
        let small = View { zoom: Zoom::Times(0.5), ..v };
        assert_eq!(small.place(HD, 1920, 1080).area, [480, 270, 960, 540]);
    }

    #[test]
    fn egen_form() {
        let v = View { shape: Shape::Is(4.0 / 3.0), ..View::default() };
        assert_eq!(v.place(HD, 1920, 1080).area, [240, 0, 1440, 1080]);
        // The shape applies to what is visible, even when the picture is rotated.
        assert_eq!(v.place(Subject { turn: 1, ..HD }, 1920, 1080).area, [240, 0, 1440, 1080]);
        assert_eq!(View { shape: Shape::Stretched, ..v }.place(HD, 300, 900).area, [0, 0, 300, 900]);
        for bad in [f32::NAN, 0.0, -1.0, f32::INFINITY] {
            assert_eq!(View { shape: Shape::Is(bad), zoom: Zoom::Times(f32::NAN), ..v }.place(HD, 1920, 1080).area, [0, 0, 1920, 1080]);
        }
    }

    #[test]
    fn fargerna() {
        let near = |a: [f32; 3], b: [f32; 3]| assert!(a.iter().zip(b).all(|(a, b)| (a - b).abs() < 1e-5), "{a:?} {b:?}");
        let v = View::default();
        let tone = |v: View| v.tone(0.2126, 0.0722).unwrap();
        let gray = tone(View { saturation: -100.0, ..v });
        near(gray.apply([1.0, 0.0, 0.0]), [0.2126; 3]);
        near(gray.apply([0.3; 3]), [0.3; 3]);
        near(tone(View { saturation: 50.0, ..v }).apply([0.4; 3]), [0.4; 3]);
        near(tone(View { contrast: 20.0, brightness: -10.0, ..v }).apply([0.5, 0.0, 1.0]), [0.5, 0.0, 1.0]);
        near(tone(View { gamma: 100.0 / 3.0, ..v }).apply([0.25; 3]), [0.5; 3]);
        near(tone(View { gamma: 500.0, ..v }).apply([0.0, 1.0, 0.0]), [0.0, 1.0, 0.0]);
    }
}
