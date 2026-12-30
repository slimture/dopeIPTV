//! From HDR and other color spaces to an ordinary screen: the curves in ITU-R BT.2100 (PQ and
//! HLG), and the tone mapping in `tone`. Light is counted here in parts of white on an ordinary
//! screen, `WHITE`.
//!
//! Everything a renderer needs is computed here, so that all of them (OpenGL, Metal) show the
//! same thing: `Recipe` is the colors, `Plan::curves` the tables, `Placing` where the pixels
//! are and `Plan::show` the reference that the shader must follow.
use super::tone::Mapping;
use super::{Colour, Matrix, Primaries, Sampling, Transfer, VideoFormat};
use crate::draw::view::Place;

/// White in an ordinary picture when it is shown next to HDR, in cd/m² (BT.2408).
pub const WHITE: f64 = 203.0;
/// The screen that HLG is converted for, and the brightest pixel when nothing is said.
const USUAL: f64 = 1000.0;
/// The tone curve's table reaches this bright. PQ ends at 49, and a pure color becomes at most
/// 1.7 times larger when the color space changes.
pub const REACH: f64 = 100.0;
/// The curve of an ordinary screen (BT.1886).
const GAMMA: f64 = 2.4;
/// Colors this close to the edge of the screen's color space are compressed instead of clipped,
/// so that the differences outside do not disappear.
pub const EDGE: f64 = 0.9;

const M1: f64 = 2610.0 / 16384.0;
const M2: f64 = 2523.0 / 32.0;
const C1: f64 = 3424.0 / 4096.0;
const C2: f64 = 2413.0 / 128.0;
const C3: f64 = 2392.0 / 128.0;

/// PQ value to cd/m² (BT.2100, table 4).
pub fn from_pq(value: f64) -> f64 {
    let v = value.clamp(0.0, 1.0).powf(1.0 / M2);
    10_000.0 * ((v - C1).max(0.0) / (C2 - C3 * v)).powf(1.0 / M1)
}

pub fn to_pq(light: f64) -> f64 {
    let y = (light / 10_000.0).clamp(0.0, 1.0).powf(M1);
    ((C1 + C2 * y) / (1.0 + C3 * y)).powf(M2)
}

/// HLG value to the light in front of the camera, 0 to 1 (BT.2100, table 5).
pub fn from_hlg(value: f64) -> f64 {
    let (a, b, c) = (0.178_832_77, 0.284_668_92, 0.559_910_73);
    let v = value.clamp(0.0, 1.0);
    if v <= 0.5 { v * v / 3.0 } else { (((v - c) / a).exp() + b) / 12.0 }
}

/// Row by row.
pub type Grid = [[f64; 3]; 3];

pub(super) fn times(a: Grid, b: Grid) -> Grid {
    std::array::from_fn(|y| std::array::from_fn(|x| (0..3).map(|i| a[y][i] * b[i][x]).sum()))
}

pub(super) fn inverse(m: Grid) -> Grid {
    let minor = |y: usize, x: usize| {
        let (a, b, c, d) = ((y + 1) % 3, (y + 2) % 3, (x + 1) % 3, (x + 2) % 3);
        m[a][c] * m[b][d] - m[a][d] * m[b][c]
    };
    let whole: f64 = (0..3).map(|x| m[0][x] * minor(0, x)).sum();
    std::array::from_fn(|y| std::array::from_fn(|x| minor(x, y) / whole))
}

/// Red, green and blue to XYZ. All have the same white point (D65).
pub(super) fn to_xyz(primaries: Primaries) -> Grid {
    let places = match primaries {
        Primaries::Bt2020 => [(0.708, 0.292), (0.170, 0.797), (0.131, 0.046)],
        Primaries::P3 => [(0.680, 0.320), (0.265, 0.690), (0.150, 0.060)],
        _ => [(0.640, 0.330), (0.300, 0.600), (0.150, 0.060)],
    };
    let xyz = |(x, y): (f64, f64)| [x / y, 1.0, (1.0 - x - y) / y];
    let columns = places.map(xyz);
    let plain: Grid = std::array::from_fn(|y| std::array::from_fn(|x| columns[x][y]));
    let white = xyz((0.3127, 0.3290));
    let back = inverse(plain);
    let share: [f64; 3] = std::array::from_fn(|y| (0..3).map(|i| back[y][i] * white[i]).sum());
    std::array::from_fn(|y| std::array::from_fn(|x| plain[y][x] * share[x]))
}

/// Changes the color space of light, row by row.
pub fn between(from: Primaries, to: Primaries) -> Grid {
    times(inverse(to_xyz(to)), to_xyz(from))
}

/// Everything needed to show the picture.
#[derive(Debug, Clone)]
pub struct Plan {
    /// The curve is HLG: the light depends on the luminance of the whole pixel (OOTF).
    pub scene: bool,
    /// From the picture's colors to the screen's.
    pub gamut: Grid,
    /// How softly each color is compressed at the edge.
    pub soft: [f64; 3],
    peak: f64,
    transfer: Transfer,
    wide: bool,
    mapping: Mapping,
}

/// The exponent in the OOTF of HLG for a screen of 1000 cd/m², minus one.
pub const SCENE: f64 = 0.2;
/// The highest value of HLG becomes this bright.
pub const SCENE_PEAK: f64 = USUAL / WHITE;

/// The brightest pixel of the picture in cd/m², from what is said about it.
pub fn peak(colour: &Colour) -> f64 {
    let measured = colour.light.map(|l| f64::from(l.0));
    let screen = colour.mastering.map(|m| f64::from(m.brightest) / 10_000.0);
    // Unreasonable values occur: then it is better to guess.
    let sane = |v: &f64| (100.0..=10_000.0).contains(v);
    match colour.transfer {
        Transfer::Pq => measured.filter(sane).or(screen.filter(sane)).unwrap_or(USUAL),
        Transfer::Hlg => USUAL,
        Transfer::Sdr => WHITE,
    }
}

/// The brightest that the tone curve needs to hold. Dolby Vision says it for each scene, and
/// then a dark scene does not have to get darker because there is an explosion somewhere else.
fn needed(colour: &Colour) -> f64 {
    let Some(scene) = colour.vision.map(|v| f64::from(v.brightest)).filter(|&b| b > 0.0) else { return peak(colour) };
    // The base picture can be made for a darker screen than the metadata.
    let said = colour.light.is_some() || colour.mastering.is_some() || colour.transfer == Transfer::Hlg;
    if said { scene.min(peak(colour)) } else { scene }
}

impl Plan {
    /// Nothing when the picture already suits the screen. `wide` is a screen that itself accepts
    /// HDR (PQ in BT.2020). `colour` comes from `Colour::resolved`.
    pub fn new(colour: &Colour, wide: bool) -> Option<Self> {
        Self::with(colour, wide, Mapping::default())
    }

    /// With another tone curve than the usual one, for HDR on an ordinary screen.
    pub fn with(colour: &Colour, wide: bool, mapping: Mapping) -> Option<Self> {
        let screen = if wide { Primaries::Bt2020 } else { Primaries::Bt709 };
        let right = if wide { Transfer::Pq } else { Transfer::Sdr };
        if (colour.primaries, colour.transfer) == (screen, right) {
            return None;
        }
        let gamut = between(colour.primaries, screen);
        // How far outside the edge pure colors and their mixtures end up.
        let mut furthest = [1f64; 3];
        for mix in 1..7 {
            let light = gamut.map(|row| (0..3).filter(|i| mix >> i & 1 == 1).map(|i| row[i]).sum::<f64>());
            let top = light.into_iter().fold(0.0, f64::max);
            furthest = std::array::from_fn(|i| furthest[i].max(1.0 - light[i] / top));
        }
        // What is furthest out ends up exactly on the edge.
        let soft = furthest.map(|far| if far < 1.0 + 1e-6 { 1e9 } else { (far - EDGE) * (1.0 - EDGE) / (far - 1.0) });
        // An ordinary picture in a larger color space is not brighter than the screen.
        let mapping = if colour.transfer == Transfer::Sdr { Mapping::default() } else { mapping };
        Some(Self { mapping, scene: colour.transfer == Transfer::Hlg, gamut, soft, peak: needed(colour), transfer: colour.transfer, wide })
    }

    /// The picture's value to light. For HLG it is the light in front of the camera.
    pub fn decode(&self, value: f64) -> f64 {
        match self.transfer {
            Transfer::Sdr => value.clamp(0.0, 1.0).powf(GAMMA),
            Transfer::Pq => from_pq(value) / WHITE,
            Transfer::Hlg => from_hlg(value),
        }
    }

    /// The light must be reduced this much to fit on the screen.
    pub fn less(&self, light: f64) -> f64 {
        if self.wide {
            return 1.0;
        }
        let light = light.max(1e-9);
        let Mapping { curve, target } = self.mapping;
        curve.tone(light * WHITE, self.peak, target) / target / light
    }

    /// The curves as a table, 1024 pairs: `decode` of n / 1023, and `less` of REACH times (n /
    /// 1023) to the fourth power. Linear in between.
    pub fn curves(&self) -> Vec<[f32; 2]> {
        let place = |n: usize| n as f64 / 1023.0;
        (0..1024).map(|n| [self.decode(place(n)) as f32, self.less(REACH * place(n).powi(4)) as f32]).collect()
    }

    /// The whole way from the picture's red, green and blue to the screen's. This is how the GPU
    /// should compute, though it looks up the curves in tables.
    pub fn show(&self, signal: [f64; 3]) -> [f64; 3] {
        let mut light = signal.map(|v| self.decode(v));
        if self.scene {
            let whole = 0.2627 * light[0] + 0.6780 * light[1] + 0.0593 * light[2];
            light = light.map(|v| v * SCENE_PEAK * whole.powf(SCENE));
        }
        let light = self.gamut.map(|row| (0..3).map(|i| row[i] * light[i]).sum::<f64>());
        let top = light.into_iter().fold(0.0, f64::max);
        if top <= 0.0 {
            return [0.0; 3];
        }
        let shown: [f64; 3] = std::array::from_fn(|i| {
            let far = (1.0 - light[i] / top).max(0.0);
            let over = (far - EDGE).max(0.0);
            top * (1.0 - far.min(EDGE) - over / (1.0 + over / self.soft[i])).max(0.0)
        });
        // Each color on its own makes strong light whiter, and all by the same amount keeps the hue.
        // Half of each looks most natural.
        let shown = shown.map(|v| v * 0.5 * (self.less(top) + self.less(v)));
        shown.map(|v| self.screen(v))
    }

    /// The light as the screen's value.
    pub fn screen(&self, light: f64) -> f64 {
        if self.wide { to_pq(light * WHITE) } else { light.min(1.0).powf(1.0 / GAMMA) }
    }
}

/// How a format's values become colors on the screen: the values times `scale` minus `black`,
/// then `matrix`, then `plan` if there is one, then the dithering.
#[derive(Debug, Clone)]
pub struct Recipe {
    pub scale: [f32; 3],
    pub black: [f32; 3],
    pub matrix: Grid,
    pub plan: Option<Plan>,
    /// One step on the screen, or zero when no dithering is needed.
    pub dither: f32,
    /// One step on the screen, also when `dither` is zero.
    pub step: f32,
    /// How much red and blue weigh in the lightness on the screen, for `View::tone`.
    pub weights: [f32; 2],
    made_for: (Colour, Sampling, (u8, u8), bool, bool, Mapping),
}

impl Recipe {
    pub fn new(format: &VideoFormat, wide: bool) -> Self {
        Self::with(format, wide, Mapping::default())
    }

    pub fn with(format: &VideoFormat, wide: bool, mapping: Mapping) -> Self {
        let colour = format.colours();
        let (mut scale, mut black) = ([0.0; 3], [0.0; 3]);
        for n in 0..3 {
            let light = n == 0 || colour.matrix == Matrix::Rgb;
            let unit = f64::from(1u32 << (format.bits(n).max(8) - 8));
            let most = 256.0 * unit - 1.0;
            let (low, span) = match (light, colour.full_range) {
                (true, true) => (0.0, most),
                (true, false) => (16.0 * unit, 219.0 * unit),
                (false, true) => (128.0 * unit, most),
                (false, false) => (128.0 * unit, 224.0 * unit),
            };
            // The chroma in monochrome is zero, whatever is in the texture.
            if n == 0 || format.sampling != Sampling::Mono {
                (scale[n], black[n]) = ((1.0 / span) as f32, (low / span) as f32);
            }
        }
        let plan = Plan::with(&colour, wide, mapping);
        // Eight bits shown as they are need no dithering. A surface for HDR has ten.
        let coarse = plan.is_none() && format.depth.0 <= 8 && format.depth.1 <= 8;
        let step = if wide { 1.0 / 1023.0 } else { 1.0 / 255.0 };
        let dither = if coarse { 0.0 } else { step };
        // If the colors are converted, the screen's apply.
        let shown = match &plan {
            Some(_) if wide => Matrix::Bt2020,
            Some(_) => Matrix::Bt709,
            None => colour.matrix,
        };
        let (red, blue) = weights(shown);
        Self { scale, black, matrix: to_rgb(colour.matrix), plan, dither, step, weights: [red as f32, blue as f32], made_for: Self::key(format, wide, mapping) }
    }

    fn key(format: &VideoFormat, wide: bool, mapping: Mapping) -> (Colour, Sampling, (u8, u8), bool, bool, Mapping) {
        // A screen for HDR does not get the scene's light, so the recipe is the same there.
        let colour = Colour { vision: format.colour.vision.filter(|v| !wide && v.brightest > 0), ..format.colour };
        (colour, format.sampling, format.depth, format.height >= 720, wide, mapping)
    }

    /// Do the two compute the same way?
    pub fn same(&self, other: &Self) -> bool {
        self.made_for == other.made_for
    }

    /// Does the recipe apply to this format too?
    pub fn fits(&self, format: &VideoFormat, wide: bool, mapping: Mapping) -> bool {
        self.made_for == Self::key(format, wide, mapping)
    }
}

/// How much red and blue weigh in the lightness.
fn weights(matrix: Matrix) -> (f64, f64) {
    match matrix {
        Matrix::Bt601 => (0.299, 0.114),
        Matrix::Bt2020 => (0.2627, 0.0593),
        _ => (0.2126, 0.0722),
    }
}

/// From luminance and two color values to red, green and blue.
pub(super) fn to_rgb(matrix: Matrix) -> Grid {
    if matrix == Matrix::Rgb {
        return [[0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]];
    }
    let (red, blue) = weights(matrix);
    let green = 1.0 - red - blue;
    let (r, b) = (2.0 * (1.0 - red), 2.0 * (1.0 - blue));
    [[1.0, 0.0, r], [1.0, -b * blue / green, -r * red / green], [1.0, b, 0.0]]
}

/// Where in the planes a position in the picture (0 to 1 in each direction) is: times `size`,
/// and for chroma plus `shift1`. `step` is how many of the plane's pixels fit in one on the
/// screen, at least one.
#[derive(Debug, Clone, Copy)]
pub struct Placing {
    pub smaller: bool,
    pub size0: [f32; 2],
    pub size1: [f32; 2],
    pub shift1: [f32; 2],
    pub step0: [f32; 2],
    pub step1: [f32; 2],
}

impl Placing {
    /// `at` is where the picture is shown, from `View::place`.
    pub fn new(format: &VideoFormat, at: &Place) -> Self {
        // The whole picture becomes this big on the screen, in the picture's own directions.
        let [wide, high] = [at.area[2] as f32, at.area[3] as f32];
        let whole = |a: f32, b: f32| if a != 0.0 { wide / a.abs() } else { high / b.abs() };
        let shown = [whole(at.map[0], at.map[1]), whole(at.map[3], at.map[4])];
        let place = format.colour.place;
        // How far to the right of and below the first luma sample the first chroma sample is
        // (chroma_sample_loc_type in H.273).
        let offset = [f32::from(place % 2) / 2.0, [0.5, 0.0, 1.0][usize::from(place / 2).min(2)]];
        let (sx, sy) = format.sampling.shift();
        let size0 = [format.width as f32, format.height as f32];
        let less = [(1 << sx) as f32, (1 << sy) as f32];
        let step = [size0[0] / shown[0], size0[1] / shown[1]];
        let each = |f: &dyn Fn(usize) -> f32| [f(0), f(1)];
        Self {
            smaller: at.smaller,
            size0,
            size1: each(&|i| size0[i] / less[i]),
            shift1: each(&|i| if less[i] > 1.0 { 0.5 - (0.5 + offset[i]) / less[i] } else { 0.0 }),
            step0: each(&|i| step[i].max(1.0)),
            step1: each(&|i| (step[i] / less[i]).max(1.0)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::demux::Mastering;
    use crate::video::tone::Curve;

    fn near(a: f64, b: f64, most: f64) {
        assert!((a - b).abs() <= most, "{a} men borde vara {b}");
    }

    #[test]
    fn kurvorna_foljer_standarderna() {
        // BT.2408, table 1: 203 cd/m² is 58 % in PQ and 75 % in HLG.
        near(to_pq(203.0), 0.5807, 1e-4);
        near(to_pq(1000.0), 0.7518, 1e-4);
        near(to_pq(100.0), 0.5081, 1e-4);
        near(from_hlg(0.75), 0.2650, 1e-4);
        near(1000.0 * from_hlg(0.75).powf(1.2), 203.0, 0.5);
        near(from_hlg(1.0), 1.0, 1e-6);
        near(from_hlg(0.5), 1.0 / 12.0, 1e-9);
        for i in 0..=100 {
            near(to_pq(from_pq(f64::from(i) / 100.0)), f64::from(i) / 100.0, 1e-6);
        }
    }

    #[test]
    fn tonkurvan_ar_jamn_och_nar_precis_fram() {
        for peak in [203.0, 400.0, 1000.0, 4000.0, 10_000.0] {
            near(Curve::Bt2390.tone(peak, peak, WHITE), WHITE, 1e-6);
            let shown: Vec<f64> = (0..=1000).map(|i| Curve::Bt2390.tone(from_pq(f64::from(i) / 1000.0), peak, WHITE)).collect();
            assert!(shown.windows(2).all(|p| p[1] >= p[0]), "{peak}");
        }
        // Dark is left alone. White at 203 becomes 79 % of the brightest.
        near(Curve::Bt2390.tone(50.0, 1000.0, WHITE), 50.0, 1e-9);
        near(Curve::Bt2390.tone(203.0, 1000.0, WHITE), 160.0, 1.0);
    }

    #[test]
    fn fargrymderna_foljer_bt2087() {
        let right = [[1.6605, -0.5876, -0.0728], [-0.1246, 1.1329, -0.0083], [-0.0182, -0.1006, 1.1187]];
        let grid = between(Primaries::Bt2020, Primaries::Bt709);
        grid.iter().flatten().zip(right.iter().flatten()).for_each(|(a, b)| near(*a, *b, 1e-4));
    }

    #[test]
    fn inget_klipps_och_ljusast_foljer_uppgifterna() {
        let colour = Colour { transfer: Transfer::Pq, ..Colour::default() }.resolved(2160);
        let plan = Plan::new(&colour, false).unwrap();
        let steps = [0.0, 0.2, 0.4, 0.55, 0.7, 0.75];
        for n in 0..216 {
            let signal = [steps[n / 36], steps[n / 6 % 6], steps[n % 6]];
            let shown = plan.show(signal);
            assert!(shown.iter().all(|v| (0.0..=1.0).contains(v)), "{signal:?}: {shown:?}");
            // Gray stays gray.
            assert!(signal[0] != signal[1] || signal[1] != signal[2] || (shown[0] - shown[1]).abs() + (shown[1] - shown[2]).abs() < 1e-6);
        }
        // Differently saturated colors outside the edge stay different.
        let green = [0.0, 0.1, 0.2].map(|r| plan.show([r, 0.5, 0.1])[0]);
        assert!(green[0] < green[1] && green[1] < green[2], "{green:?}");
        let mastering = Some(Mastering { primaries: [(0, 0); 3], white: (0, 0), brightest: 40_000_000, darkest: 1 });
        assert_eq!(peak(&colour), 1000.0);
        assert_eq!(peak(&Colour { mastering, ..colour }), 4000.0);
        assert_eq!(peak(&Colour { mastering, light: Some((650, 100)), ..colour }), 650.0);
        assert_eq!(peak(&Colour { mastering, light: Some((3, 1)), ..colour }), 4000.0);
        assert!(Plan::new(&Colour::default().resolved(1080), false).is_none());
        assert!(Plan::new(&colour, true).is_none());
    }

    #[test]
    fn valen_andrar_bara_hdr_pa_vanlig_skarm() {
        let pq = Colour { transfer: Transfer::Pq, ..Colour::default() }.resolved(2160);
        let dark = Mapping { curve: Curve::Hable, target: 400.0 };
        let grey = |colour: &Colour, wide, mapping| Plan::with(colour, wide, mapping).unwrap().show([0.5; 3])[0];
        assert_eq!(grey(&pq, false, Mapping::default()), Plan::new(&pq, false).unwrap().show([0.5; 3])[0]);
        assert!(grey(&pq, false, dark) < grey(&pq, false, Mapping::default()) - 0.05);
        // A brighter screen needs a weaker signal for the same light: 50 cd/m² is an eighth of 400.
        let bright = Mapping { target: 400.0, ..Mapping::default() };
        let shown = Plan::with(&pq, false, bright).unwrap().show([to_pq(50.0); 3])[0];
        near(shown.powf(GAMMA) * 400.0, 50.0, 0.01);
        let wide = Colour { primaries: Primaries::Bt2020, transfer: Transfer::Sdr, ..Colour::default() };
        assert_eq!(grey(&wide, false, dark), grey(&wide, false, Mapping::default()));
        let hlg = Colour { transfer: Transfer::Hlg, ..pq };
        assert_eq!(grey(&hlg, true, dark), grey(&hlg, true, Mapping::default()), "en skärm för HDR räknar själv");
    }
}
