//! Figures of the music, when there is no picture: turns the sound being heard into
//! bars, curves or a small picture, which `gl` then draws in one color.
use crate::text::Rgba;
use std::f32::consts::PI;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    /// Bars, from bass to treble.
    Bars,
    /// The same thing as a continuous curve.
    Freqs,
    /// The sound wave.
    Wave,
    /// The strength of each tone over time, with the newest on the right.
    Spectrum,
    /// Left against right: mono is a line straight up.
    Scope,
}

impl Kind {
    pub fn named(name: &str) -> Option<Self> {
        Some(match name {
            "bars" => Self::Bars,
            "freqs" => Self::Freqs,
            "wave" => Self::Wave,
            "spectrum" => Self::Spectrum,
            "scope" => Self::Scope,
            _ => return None,
        })
    }

    /// Where the figure sits on the surface: space around it, and the ring is round.
    pub fn area(self, width: i32, height: i32) -> [i32; 4] {
        let (w, h) = match self {
            Self::Spectrum => (width, height),
            Self::Scope => (width.min(height) * 9 / 10, width.min(height) * 9 / 10),
            _ => (width * 9 / 10, height * 7 / 10),
        };
        [(width - w) / 2, (height - h) / 2, w.max(1), h.max(1)]
    }
}

/// How a pixel is lit, for both OpenGL and Metal. `shape` is from `Figure::shape`.
pub const SHADER: &str = "
// A pixel in bars and curves, with the bottom and top edge in the column.
vec3 figure_column(vec3 accent, vec2 at, vec3 shape, float low, float high) {
    float up = 1.0 - at.y;
    // The edges at the top and bottom are soft, one pixel wide.
    float lit = clamp((high - up) / shape.z + 0.5, 0.0, 1.0) * clamp((up - low) / shape.z + 0.5, 0.0, 1.0);
    float across = fract(at.x * shape.y);
    if (shape.x < 0.5) lit *= step(0.12, across) * step(across, 0.88) * step(0.0005, high);
    return accent * lit * (0.55 + 0.45 * up);
}

// A pixel in a picture. The strongest goes toward white.
vec3 figure_dot(vec3 accent, float lit) {
    return mix(accent * lit, vec3(1.0), 0.6 * lit * lit * lit);
}
";

/// How many new ones per second is about right.
pub const PER_SECOND: f64 = 30.0;
/// How many samples are needed each time.
pub const WINDOW: usize = 2048;

const BARS: usize = 48;
const COLUMNS: usize = 512;
const HISTORY: usize = 256;
const TONES: usize = 192;
const SCOPE: usize = 192;
/// The tone range, from and to, in Hz.
const LOWEST: f32 = 40.0;
const HIGHEST: f32 = 16_000.0;
/// This weak is empty, in dB. Music gets weaker the higher the tone, and that is evened out a little.
const FLOOR: f32 = -66.0;
const TILT: f32 = 3.0;
/// How fast a bar falls, in fractions of the height per second.
const FALL: f32 = 1.4;

/// What is to be drawn.
#[derive(Debug, Clone, PartialEq)]
pub struct Figure {
    pub kind: Kind,
    pub width: usize,
    pub height: usize,
    /// Columns: two rows of two bytes, bottom and top edge from 0 to 65535.
    /// Pictures: one byte per pixel, top row first.
    pub data: Vec<u8>,
    pub color: Rgba,
}

impl Figure {
    pub fn is_columns(&self) -> bool {
        matches!(self.kind, Kind::Bars | Kind::Freqs | Kind::Wave)
    }

    /// Kind, number of columns and how tall a pixel is on a surface of height `height`.
    pub fn shape(&self, height: i32) -> [f32; 3] {
        let sort = match self.kind {
            Kind::Bars => 0.0,
            Kind::Freqs | Kind::Wave => 1.0,
            Kind::Spectrum | Kind::Scope => 2.0,
        };
        [sort, self.width as f32, 1.0 / height as f32]
    }

    /// Bottom and top edge of a column, from 0 to 1.
    pub fn column(&self, n: usize) -> (f32, f32) {
        let at = |row: usize| {
            let from = (row * self.width + n) * 2;
            f32::from(u16::from_le_bytes([self.data[from], self.data[from + 1]])) / 65535.0
        };
        (at(0), at(1))
    }
}

pub struct Figures {
    kind: Kind,
    color: Rgba,
    /// The time of the latest one, in seconds.
    time: Option<f64>,
    levels: Vec<f32>,
    dots: Vec<f32>,
    /// How much time has passed without a column of its own in the history.
    owed: f64,
}

impl Figures {
    pub fn new(kind: Kind, color: Rgba) -> Self {
        Self { kind, color, time: None, levels: Vec::new(), dots: Vec::new(), owed: 0.0 }
    }

    pub fn kind(&self) -> Kind {
        self.kind
    }

    pub fn paint(&mut self, color: Rgba) {
        self.color = color;
    }

    /// `heard` is the `WINDOW` latest samples at `time`, in seconds.
    pub fn next(&mut self, heard: &[[f32; 2]], rate: u32, time: f64) -> Figure {
        let passed = self.time.replace(time).map_or(1.0 / PER_SECOND, |last| time - last);
        // A jump in the stream is not time that has passed.
        let passed = if (0.0..1.0).contains(&passed) { passed } else { 1.0 / PER_SECOND };
        let (width, height, data) = match self.kind {
            Kind::Bars | Kind::Freqs => {
                let count = if self.kind == Kind::Bars { BARS } else { COLUMNS };
                let new = tones(heard, rate, count);
                self.levels.resize(count, 0.0);
                let fall = FALL * passed as f32;
                self.levels.iter_mut().zip(new).for_each(|(old, new)| *old = new.max(*old - fall));
                (count, 2, columns(self.levels.iter().map(|&l| (0.0, l))))
            }
            Kind::Wave => (COLUMNS, 2, columns(wave(heard).into_iter())),
            Kind::Spectrum => {
                self.dots.resize(HISTORY * TONES, 0.0);
                self.owed += passed * PER_SECOND;
                let steps = (self.owed + 0.01) as usize;
                if steps > 0 {
                    self.owed = (self.owed - steps as f64).max(0.0);
                    let new = tones(heard, rate, TONES);
                    for (row, level) in self.dots.chunks_exact_mut(HISTORY).zip(new.iter().rev()) {
                        let steps = steps.min(HISTORY);
                        row.copy_within(steps.., 0);
                        row[HISTORY - steps..].fill(level.powf(1.3));
                    }
                }
                (HISTORY, TONES, bytes(&self.dots))
            }
            Kind::Scope => {
                self.dots.resize(SCOPE * SCOPE, 0.0);
                let fade = 0.02f32.powf(passed as f32 * 2.0);
                self.dots.iter_mut().for_each(|d| *d *= fade);
                let new = ((passed * f64::from(rate)) as usize).min(heard.len());
                for [left, right] in &heard[heard.len() - new..] {
                    // An eighth of a turn, so that the center is straight up.
                    let place = |v: f32| ((v.clamp(-1.0, 1.0) + 1.0) / 2.0 * (SCOPE - 1) as f32) as usize;
                    let (x, y) = (place((right - left) * 0.707), place(-(left + right) * 0.707));
                    let dot = &mut self.dots[y * SCOPE + x];
                    *dot = (*dot + 0.35).min(1.0);
                }
                (SCOPE, SCOPE, bytes(&self.dots))
            }
        };
        Figure { kind: self.kind, width, height, data, color: self.color }
    }
}

fn bytes(dots: &[f32]) -> Vec<u8> {
    dots.iter().map(|d| (d.clamp(0.0, 1.0) * 255.0) as u8).collect()
}

fn columns(all: impl Iterator<Item = (f32, f32)> + Clone) -> Vec<u8> {
    let two = |v: f32| ((v.clamp(0.0, 1.0) * 65535.0) as u16).to_le_bytes();
    all.clone().map(|c| c.0).chain(all.map(|c| c.1)).flat_map(two).collect()
}

/// Lowest and highest in each column. Starts where the wave rises through zero, so that
/// a steady tone stands still.
fn wave(heard: &[[f32; 2]]) -> Vec<(f32, f32)> {
    let both: Vec<f32> = heard.iter().map(|[l, r]| (l + r) / 2.0).collect();
    let shown = both.len() / 2;
    let start = (1..both.len() - shown).find(|&n| both[n - 1] < 0.0 && both[n] >= 0.0).unwrap_or(0);
    let place = |v: f32| (v.clamp(-1.0, 1.0) + 1.0) / 2.0;
    (0..COLUMNS)
        .map(|n| {
            // The first one of the next column too, so that the line is connected.
            let (a, b) = (start + n * shown / COLUMNS, start + (n + 1) * shown / COLUMNS);
            let part = &both[a.min(both.len() - 1)..=b.min(both.len() - 1)];
            let (low, high) = part.iter().fold((f32::MAX, f32::MIN), |(l, h), &v| (l.min(v), h.max(v)));
            (place(low), place(high))
        })
        .collect()
}

/// The strength from 0 to 1 in this many bands with equally many tones in each.
fn tones(heard: &[[f32; 2]], rate: u32, count: usize) -> Vec<f32> {
    let size = WINDOW;
    let mut wave = vec![[0.0f32; 2]; size];
    let skip = heard.len().saturating_sub(size);
    for (n, (to, [l, r])) in wave.iter_mut().zip(&heard[skip..]).enumerate() {
        to[0] = (l + r) / 2.0 * (0.5 - 0.5 * (2.0 * PI * n as f32 / size as f32).cos());
    }
    fourier(&mut wave);
    // A pure tone at full strength is 1.
    let power: Vec<f32> = wave[..size / 2].iter().map(|[a, b]| (a * a + b * b) * (4.0 / size as f32).powi(2)).collect();
    let wide = rate as f32 / size as f32;
    let top = HIGHEST.min(rate as f32 * 0.45);
    let edge = |n: usize| LOWEST * (top / LOWEST).powf(n as f32 / count as f32) / wide;
    (0..count)
        .map(|n| {
            let (from, to) = (edge(n), edge(n + 1));
            let (a, b) = (from.ceil() as usize, to.ceil() as usize);
            let strongest = if a < b {
                power[a.min(power.len() - 1)..b.min(power.len())].iter().fold(0.0f32, |m, p| m.max(*p))
            } else {
                // Narrower than one point in the bass: between the two adjacent ones.
                let part = from.fract();
                power[(from as usize).min(power.len() - 1)] * (1.0 - part) + power[(from as usize + 1).min(power.len() - 1)] * part
            };
            let octaves = ((from + to) / 2.0 * wide / 1000.0).log2();
            let level = 10.0 * crate::audio::decimal(strongest.max(1e-12)) + TILT * octaves;
            (1.0 - level / FLOOR).clamp(0.0, 1.0)
        })
        .collect()
}

/// The Cooley–Tukey fast transform in place, for a power of two.
fn fourier(wave: &mut [[f32; 2]]) {
    let size = wave.len();
    let bits = size.trailing_zeros();
    for n in 0..size {
        let to = n.reverse_bits() >> (usize::BITS - bits);
        if n < to {
            wave.swap(n, to);
        }
    }
    let turns: Vec<[f32; 2]> = (0..size / 2).map(|n| (-2.0 * PI * n as f32 / size as f32).sin_cos()).map(|(s, c)| [c, s]).collect();
    let mut half = 1;
    while half < size {
        for block in wave.chunks_exact_mut(half * 2) {
            let (low, high) = block.split_at_mut(half);
            for ((a, b), [c, s]) in low.iter_mut().zip(high).zip(turns.iter().step_by(size / 2 / half)) {
                let turned = [b[0] * c - b[1] * s, b[0] * s + b[1] * c];
                *b = [a[0] - turned[0], a[1] - turned[1]];
                *a = [a[0] + turned[0], a[1] + turned[1]];
            }
        }
        half *= 2;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const RATE: u32 = 48_000;

    fn tone(hz: f32, left: f32, right: f32, from: usize) -> Vec<[f32; 2]> {
        (from..from + WINDOW).map(|n| (2.0 * PI * hz * n as f32 / RATE as f32).sin()).map(|v| [v * left, v * right]).collect()
    }

    #[test]
    fn transformen_som_definitionen() {
        let mut wave: Vec<[f32; 2]> = (0..64).map(|n| [((n * 37 % 19) as f32) / 19.0, ((n * 11 % 7) as f32) / 7.0]).collect();
        let right: Vec<[f64; 2]> = (0..64)
            .map(|k| {
                wave.iter().enumerate().fold([0.0; 2], |sum, (n, v)| {
                    let (s, c) = (-2.0 * std::f64::consts::PI * (k * n) as f64 / 64.0).sin_cos();
                    let (a, b) = (f64::from(v[0]), f64::from(v[1]));
                    [sum[0] + a * c - b * s, sum[1] + a * s + b * c]
                })
            })
            .collect();
        fourier(&mut wave);
        assert!(wave.iter().zip(&right).all(|(a, b)| (f64::from(a[0]) - b[0]).abs() < 1e-4 && (f64::from(a[1]) - b[1]).abs() < 1e-4));
    }

    #[test]
    fn tonen_hamnar_i_ratt_stapel() {
        for hz in [100.0, 440.0, 1000.0, 5000.0, 12_000.0] {
            for rate_kind in [Kind::Bars, Kind::Freqs] {
                let figure = Figures::new(rate_kind, [255; 4]).next(&tone(hz, 1.0, 1.0, 0), RATE, 0.0);
                let most = (0..figure.width).max_by(|&a, &b| figure.column(a).1.total_cmp(&figure.column(b).1)).unwrap();
                let place = (hz / LOWEST).ln() / (HIGHEST / LOWEST).ln() * figure.width as f32;
                // In the bass one point of the transform is several columns wide.
                let near = 1.0 + (1.0 + 24.0 / hz).ln() / (HIGHEST / LOWEST).ln() * figure.width as f32;
                assert!((most as f32 + 0.5 - place).abs() <= near, "{hz} Hz hamnar i {most}, borde {place}");
            }
        }
        let one = Figures::new(Kind::Bars, [255; 4]).next(&tone(1000.0, 1.0, 1.0, 0), RATE, 0.0);
        let most = |f: &Figure| (0..f.width).map(|n| f.column(n).1).fold(0.0, f32::max);
        assert!(most(&one) > 0.97, "full styrka når upp: {}", most(&one));
        let quiet = Figures::new(Kind::Bars, [255; 4]).next(&tone(1000.0, 0.1, 0.1, 0), RATE, 0.0);
        assert!((most(&one) - most(&quiet) - 20.0 / 66.0).abs() < 0.03, "20 dB svagare");
    }

    #[test]
    fn staplarna_sjunker_mjukt_och_tystnad_ar_tom() {
        let mut figures = Figures::new(Kind::Bars, [255; 4]);
        let most = |f: &Figure| (0..f.width).map(|n| f.column(n).1).fold(0.0, f32::max);
        let first = most(&figures.next(&tone(1000.0, 1.0, 1.0, 0), RATE, 0.0));
        let silence = vec![[0.0; 2]; WINDOW];
        let later = most(&figures.next(&silence, RATE, 0.1));
        assert!((first - later - FALL * 0.1).abs() < 0.01);
        assert_eq!(most(&figures.next(&silence, RATE, 0.1)), later, "i paus står allt still");
        for n in 0..12 {
            figures.next(&silence, RATE, 0.2 + f64::from(n) * 0.1);
        }
        assert_eq!(most(&figures.next(&silence, RATE, 1.5)), 0.0);
    }

    #[test]
    fn vagen_star_still_och_har_ratt_hojd() {
        let mut figures = Figures::new(Kind::Wave, [255; 4]);
        let [a, b] = [0, 777].map(|from| figures.next(&tone(200.0, 0.5, 0.5, from), RATE, from as f64 / 48_000.0));
        let far = (0..a.width).map(|n| (a.column(n).1 - b.column(n).1).abs()).fold(0.0, f32::max);
        assert!(far < 0.02, "{far}");
        let (low, high) = (0..a.width).map(|n| a.column(n)).fold((1.0f32, 0.0f32), |(l, h), c| (l.min(c.0), h.max(c.1)));
        assert!((low - 0.25).abs() < 0.01 && (high - 0.75).abs() < 0.01);
        assert!((1..a.width).all(|n| a.column(n).0 <= a.column(n - 1).1 + 0.001 && a.column(n).1 >= a.column(n - 1).0 - 0.001), "hänger ihop");
    }

    #[test]
    fn spektrum_rullar_och_ringen_visar_sidan() {
        let mut figures = Figures::new(Kind::Spectrum, [255; 4]);
        let mut last = figures.next(&tone(1000.0, 1.0, 1.0, 0), RATE, 0.0);
        let row = (0..TONES).max_by_key(|y| last.data[y * HISTORY + HISTORY - 1]).unwrap();
        for n in 1..=30 {
            last = figures.next(&vec![[0.0; 2]; WINDOW], RATE, f64::from(n) / 30.0);
        }
        let bright: Vec<usize> = (0..HISTORY).filter(|x| last.data[row * HISTORY + x] > 200).collect();
        assert_eq!(bright, [HISTORY - 31], "en sekund är trettio kolumner");
        assert!(row > 40 && row < 110, "1000 Hz ligger nära mitten: {row}");
        // Light around the center: mono straight up, left only at a slant.
        let place = |left, right| {
            let f = Figures::new(Kind::Scope, [255; 4]).next(&tone(1000.0, left, right, 0), RATE, 0.0);
            let lit = (0..SCOPE * SCOPE).filter(|&n| f.data[n] > 0).map(|n| (n % SCOPE, n / SCOPE));
            lit.fold((SCOPE, 0, SCOPE, 0), |(a, b, c, d), (x, y)| (a.min(x), b.max(x), c.min(y), d.max(y)))
        };
        let (a, b, c, d) = place(0.7, 0.7);
        assert!(b - a <= 1 && d - c > SCOPE * 9 / 10, "{:?}", (a, b, c, d));
        let (a, b, c, d) = place(0.7, 0.0);
        assert!((b - a).abs_diff(d - c) <= 2 && b - a > SCOPE / 3);
        assert!(place(0.7, -0.7).3 - place(0.7, -0.7).2 <= 1);
    }

    #[test]
    fn konstiga_varden() {
        for kind in ["bars", "freqs", "wave", "spectrum", "scope"].map(|n| Kind::named(n).unwrap()) {
            let mut figures = Figures::new(kind, [255; 4]);
            for (rate, value) in [(8000, 5.0), (192_000, f32::NAN), (1, f32::INFINITY), (44_100, -1e30)] {
                let figure = figures.next(&vec![[value; 2]; WINDOW], rate, f64::from(rate));
                assert_eq!(figure.data.len(), figure.width * figure.height * if figure.is_columns() { 2 } else { 1 });
            }
        }
        assert!(Kind::named("Bars").is_none() && Kind::named("").is_none());
    }
}
