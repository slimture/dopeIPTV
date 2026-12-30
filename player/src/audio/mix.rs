//! From the stream's channels to the device's: more or fewer channels, smooth splices
//! and a limiter so that the sum is never clipped.
use super::ac3;
use super::layout::{self, Levels};
use super::passthrough::Kinds;
use super::aac::Speaker::{self, *};
use std::f32::consts::FRAC_1_SQRT_2 as LOW;

/// How the decoder is to deliver the audio.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Settings {
    /// The device takes this many channels: 2, 6 or 8.
    pub channels: usize,
    /// Make channels equally loud, using what the broadcaster says about its audio.
    pub loudness: bool,
    /// The broadcaster's own leveling of loud and quiet. Without a choice it is used in
    /// AC-3 and DTS as always, and in AAC when channels are made equally loud.
    pub compression: Option<bool>,
    /// What is to be sent untouched instead of being decoded.
    pub passthrough: Kinds,
}

impl Default for Settings {
    fn default() -> Self {
        Self { channels: 2, loudness: false, compression: None, passthrough: Kinds::default() }
    }
}

/// How much of a channel goes to each of the eight in WAV order:
/// left, right, center, bass, back left and right, side left and right.
type Share = [f32; 8];

fn share(parts: &[(usize, f32)]) -> Share {
    let mut out = [0.0; 8];
    parts.iter().for_each(|&(to, part)| out[to] = part);
    out
}

/// A channel that the stream has.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Place {
    Known(Speaker),
    Dolby(ac3::Speaker),
    /// Not heard, since we do not know what it is.
    Unknown,
}

impl Place {
    fn share(self) -> Share {
        use ac3::Speaker as D;
        let known = |speaker| match speaker {
            FrontLeft => share(&[(0, 1.0)]),
            FrontRight => share(&[(1, 1.0)]),
            FrontCenter => share(&[(2, 1.0)]),
            Lfe => share(&[(3, 1.0)]),
            BackLeft => share(&[(4, 1.0)]),
            BackRight => share(&[(5, 1.0)]),
            SideLeft => share(&[(6, 1.0)]),
            SideRight => share(&[(7, 1.0)]),
            // Between two speakers: equally much in both, with the same strength together.
            FrontLeftOfCenter => share(&[(0, LOW), (2, LOW)]),
            FrontRightOfCenter => share(&[(1, LOW), (2, LOW)]),
            BackCenter => share(&[(4, LOW), (5, LOW)]),
        };
        match self {
            Self::Known(speaker) => known(speaker),
            Self::Unknown => [0.0; 8],
            Self::Dolby(speaker) => match speaker {
                D::FrontLeft => known(FrontLeft),
                D::FrontRight => known(FrontRight),
                D::FrontCenter => known(FrontCenter),
                D::LowFrequency | D::LowFrequency2 => known(Lfe),
                D::BackLeft => known(BackLeft),
                D::BackRight => known(BackRight),
                D::FrontLeftOfCenter => known(FrontLeftOfCenter),
                D::FrontRightOfCenter => known(FrontRightOfCenter),
                D::BackCenter => known(BackCenter),
                D::SideLeft | D::SurroundDirectLeft => known(SideLeft),
                D::SideRight | D::SurroundDirectRight => known(SideRight),
                // Speakers that the device does not have: in the nearest one, slightly weaker.
                D::TopFrontLeft => share(&[(0, LOW)]),
                D::TopFrontRight => share(&[(1, LOW)]),
                D::TopFrontCenter => share(&[(2, LOW)]),
                D::TopCenter => share(&[(0, 0.5), (1, 0.5)]),
                D::WideLeft => share(&[(0, LOW), (6, LOW)]),
                D::WideRight => share(&[(1, LOW), (7, LOW)]),
                D::TopSideLeft => share(&[(6, LOW)]),
                D::TopSideRight => share(&[(7, LOW)]),
            },
        }
    }
}

/// Ordinary mono or stereo, which is not to be remixed.
fn is_plain(places: &[Place]) -> bool {
    use ac3::Speaker as D;
    let front = |p: &Place| matches!(p, Place::Known(FrontLeft | FrontRight) | Place::Dolby(D::FrontLeft | D::FrontRight));
    places.len() == 1 || places.len() == 2 && places.iter().all(front)
}

/// This many channels out for these, when the device takes at most `most`.
fn wanted(places: &[Place], most: usize) -> usize {
    match places.len() {
        count @ 1..=2 if is_plain(places) => count,
        7.. if most >= 8 => 8,
        3.. if most >= 6 => 6,
        _ => 2,
    }
}

/// To 5.1 or 7.1. If there is only one back pair it is the sides, whatever it is called.
fn spread(places: &[Place], channels: usize) -> Vec<Share> {
    let mut shares: Vec<Share> = places.iter().map(|p| p.share()).collect();
    let used = |shares: &[Share], from: usize| shares.iter().any(|s| s[from] != 0.0 || s[from + 1] != 0.0);
    let (back, side) = (used(&shares, 4), used(&shares, 6));
    if channels == 6 || !side {
        // Two pairs that become one keep the same strength together.
        let part = if back && side { LOW } else { 1.0 };
        for share in &mut shares {
            for to in [6, 7] {
                share[to] = part * (share[to] + std::mem::take(&mut share[to - 2]));
            }
        }
    }
    if channels == 6 {
        // In 5.1 the sides come directly after the bass.
        shares.iter_mut().for_each(|s| s.copy_within(6..8, 4));
    }
    shares
}

/// Remixes to what the device takes. `whole` refrains from lowering everything in stereo,
/// so that it is as loud as other audio; the limiter takes the peaks.
pub fn render(places: &[Place], levels: Option<Levels>, most: usize, whole: bool, pcm: Vec<f32>) -> (usize, Vec<f32>) {
    let channels = wanted(places, most);
    if is_plain(places) {
        return (channels, pcm);
    }
    let out = if channels == 2 {
        layout::apply(&layout::stereo(places, levels, whole), &pcm)
    } else {
        let shares = spread(places, channels);
        let plain = shares.len() == channels
            && shares.iter().enumerate().all(|(n, s)| s[..channels].iter().enumerate().all(|(m, &v)| v == f32::from(u8::from(n == m))));
        if plain {
            return (channels, pcm);
        }
        blend(&shares, channels, &pcm)
    };
    (channels, out)
}

fn blend(shares: &[Share], channels: usize, pcm: &[f32]) -> Vec<f32> {
    let mut out = vec![0.0; pcm.len() / shares.len() * channels];
    for (to, from) in out.chunks_exact_mut(channels).zip(pcm.chunks_exact(shares.len())) {
        for (share, value) in shares.iter().zip(from) {
            to.iter_mut().zip(share).for_each(|(t, s)| *t += s * value);
        }
    }
    out
}

/// To a device with another number of channels. Both in WAV order.
pub fn fit(channels: usize, card: usize, whole: bool, pcm: &[f32]) -> Vec<f32> {
    if channels == card {
        return pcm.to_vec();
    }
    if channels == 1 {
        // As loud as when the device itself makes stereo from one channel.
        return blend(&[share(&[(0, 1.0), (1, 1.0)])], card, pcm);
    }
    let places: Vec<Place> = layout::wave(channels).iter().map(|&s| Place::Known(s)).collect();
    if card <= 2 {
        let both = layout::apply(&layout::stereo(&places, None, whole), pcm);
        return if card == 1 { both.chunks_exact(2).map(|p| 0.5 * (p[0] + p[1])).collect() } else { both };
    }
    blend(&spread(&places, card), card, pcm)
}

/// A smooth transition is this long.
const FADE: f64 = 0.004;

/// Removes jumps between two pieces of audio: the difference is added and fades away.
#[derive(Default)]
pub struct Joint {
    /// The last that was output, for each channel.
    last: Vec<f32>,
    offset: Vec<f32>,
    /// How far the transition has come, in samples.
    at: usize,
}

impl Joint {
    /// What was before is no longer heard: the next piece starts from silence.
    pub fn clear(&mut self) {
        self.last.fill(0.0);
        self.offset.clear();
    }

    /// `broken` when the start does not continue from the previous.
    pub fn run(&mut self, channels: usize, rate: u32, broken: bool, pcm: &mut [f32]) {
        if self.last.len() != channels {
            *self = Self { last: vec![0.0; channels], ..Self::default() };
        }
        let Some(first) = pcm.get(..channels) else { return };
        if broken {
            self.offset = self.last.iter().zip(first).map(|(l, f)| l - f).collect();
            self.at = 0;
        }
        let length = (FADE * f64::from(rate)) as usize;
        if !self.offset.is_empty() {
            for frame in pcm.chunks_exact_mut(channels) {
                if self.at >= length {
                    self.offset.clear();
                    break;
                }
                let left = 0.5 + 0.5 * (std::f32::consts::PI * self.at as f32 / length as f32).cos();
                frame.iter_mut().zip(&self.offset).for_each(|(v, o)| *v += left * o);
                self.at += 1;
            }
        }
        self.last.copy_from_slice(&pcm[pcm.len() / channels * channels - channels..][..channels]);
    }

    /// The last part fades to silence.
    pub fn tail(&mut self, rate: u32) -> Vec<f32> {
        let channels = self.last.len();
        if self.last.iter().all(|v| *v == 0.0) {
            return Vec::new();
        }
        let mut out = vec![0.0; ((FADE * f64::from(rate)) as usize + 1) * channels];
        self.run(channels, rate, true, &mut out);
        out
    }

    pub fn is_silent(&self) -> bool {
        self.last.iter().all(|v| *v == 0.0)
    }
}

/// Lowers everything for a short while where the sum would otherwise have exceeded one. Touches
/// nothing else and delays nothing.
pub struct Limiter {
    gain: f32,
}

/// The gain is computed for this many samples at a time.
const STEP: usize = 32;
/// It may fall this much per step.
const FALL: f32 = 0.15;
/// And it goes back this large a part of the way.
const RISE: f32 = 0.01;

impl Default for Limiter {
    fn default() -> Self {
        Self { gain: 1.0 }
    }
}

impl Limiter {
    pub fn run(&mut self, channels: usize, pcm: &mut [f32]) {
        let peak = |part: &[f32]| part.iter().fold(0.0f32, |m, v| m.max(v.abs()));
        if self.gain == 1.0 && peak(pcm) <= 1.0 {
            return;
        }
        let size = STEP * channels;
        let needs: Vec<f32> = pcm.chunks(size).map(|p| 1.0 / peak(p).max(1.0)).collect();
        // At each border what both sides need, and on its way down in good time.
        let mut nodes = vec![1.0; needs.len() + 1];
        for (n, need) in needs.iter().enumerate() {
            nodes[n] = need.min(nodes[n]);
            nodes[n + 1] = *need;
        }
        for n in (1..needs.len()).rev() {
            nodes[n] = f32::min(nodes[n], nodes[n + 1] + FALL);
        }
        nodes[0] = self.gain;
        for n in 1..nodes.len() {
            let back = nodes[n - 1] + (1.0 - nodes[n - 1]) * RISE;
            nodes[n] = nodes[n].min(if back > 0.9999 { 1.0 } else { back });
        }
        for ((part, pair), need) in pcm.chunks_mut(size).zip(nodes.windows(2)).zip(&needs) {
            let count = part.len() / channels;
            // The first step can have a peak before the gain has had time to come down.
            let first = part.chunks(channels).position(|f| peak(f) * pair[0] > 1.0);
            let hurry = first.filter(|_| pair[0] > *need).map(|at| at.max(1) as f32);
            for (n, frame) in part.chunks_mut(channels).enumerate() {
                let slope = pair[0] + (pair[1] - pair[0]) * n as f32 / count as f32;
                let gain = match hurry {
                    Some(at) => slope.min(pair[0] + (need - pair[0]) * (n as f32 / at).min(1.0)),
                    None => slope,
                };
                // The rounding, and a peak in the very first sample.
                frame.iter_mut().for_each(|v| *v = (*v * gain).clamp(-1.0, 1.0));
            }
        }
        self.gain = nodes[nodes.len() - 1];
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn known(speakers: &[Speaker]) -> Vec<Place> {
        speakers.iter().map(|&s| Place::Known(s)).collect()
    }

    #[test]
    fn varje_kanal_hamnar_i_ratt_hogtalare() {
        let one = |places: &[Place], most: usize| -> Vec<Vec<f32>> {
            (0..places.len())
                .map(|n| {
                    let pcm = (0..places.len()).map(|m| f32::from(u8::from(m == n))).collect();
                    render(places, None, most, false, pcm).1
                })
                .collect()
        };
        let unit = |to: &[usize], count: usize| -> Vec<Vec<f32>> {
            to.iter().map(|&t| (0..count).map(|m| f32::from(u8::from(m == t))).collect()).collect()
        };
        // 5.1 with "back" and with "side" is the same thing, on both kinds of devices.
        for name in [layout::wave(6), &[FrontLeft, FrontRight, FrontCenter, Lfe, SideLeft, SideRight]] {
            assert_eq!(one(&known(name), 6), unit(&[0, 1, 2, 3, 4, 5], 6));
            assert_eq!(one(&known(name), 8), unit(&[0, 1, 2, 3, 4, 5], 6));
        }
        assert_eq!(one(&known(layout::wave(8)), 8), unit(&[0, 1, 2, 3, 4, 5, 6, 7], 8));
        assert_eq!(one(&known(layout::vorbis(6)), 6), unit(&[0, 2, 1, 4, 5, 3], 6));
        assert_eq!(one(&known(layout::wave(4)), 6), unit(&[0, 1, 4, 5], 6));
        // 7.1 in a 5.1 device: both pairs in the sides, with the same strength together.
        let less = one(&known(layout::wave(8)), 6);
        assert_eq!((less[4][4], less[6][4], less[5][5], less[4][5]), (LOW, LOW, LOW, 0.0));
        // Stereo and mono are not touched. Center and bass is not stereo.
        assert_eq!(render(&known(&[FrontLeft, FrontRight]), None, 8, false, vec![0.5, 1.0]), (2, vec![0.5, 1.0]));
        assert_eq!(render(&known(&[FrontCenter]), None, 8, false, vec![0.5]), (1, vec![0.5]));
        assert_eq!(render(&known(&[FrontCenter, Lfe]), None, 2, false, vec![1.0, 1.0]), (2, vec![LOW, LOW]));
        assert_eq!(wanted(&known(layout::wave(7)), 8), 8);
        assert_eq!(wanted(&known(layout::wave(8)), 2), 2);
    }

    #[test]
    fn begransaren_klipper_inte_och_ror_inget_annat() {
        let wave = |n: usize, level: f32| level * (n as f32 * 0.03).sin();
        let mut quiet: Vec<f32> = (0..9600).map(|n| wave(n, 0.99)).collect();
        let before = quiet.clone();
        let mut limiter = Limiter::default();
        quiet.chunks_mut(1024).for_each(|c| limiter.run(2, c));
        assert_eq!(quiet, before);
        // Three times too strong in the middle, in pieces of different lengths.
        let level = |n: usize| if (4000..5000).contains(&n) { 3.0 } else { 0.9 };
        let input: Vec<f32> = (0..96_000).map(|n| wave(n / 2, level(n / 2))).collect();
        for size in [256, 1024, 2048, 5000] {
            let mut out = input.clone();
            let mut limiter = Limiter::default();
            out.chunks_mut(size).for_each(|c| limiter.run(2, c));
            let peak = out.iter().fold(0.0f32, |m, v| m.max(v.abs()));
            // Clipped peaks are flat: many samples in a row at exactly one.
            let mut run = 0;
            let mut flat = 0;
            for v in out.iter().step_by(2) {
                run = if v.abs() >= 0.9999 { run + 1 } else { 0 };
                flat = flat.max(run);
            }
            println!("bitar om {size}: topp {peak}, högst {flat} prov i rad vid taket");
            assert!(peak <= 1.0 && flat <= 12, "{peak} {flat}");
            assert_eq!(out[95_000..], input[95_000..], "tillbaka till ingenting");
        }
    }

    #[test]
    fn skarvar_blir_mjuka() {
        let mut joint = Joint::default();
        let mut one = vec![0.8; 960];
        joint.run(2, 48_000, false, &mut one);
        assert!(one.iter().all(|v| *v == 0.8));
        let mut two = vec![-0.5; 960];
        joint.run(2, 48_000, true, &mut two);
        let whole = [one, two.clone()].concat();
        let step = whole.chunks(2).zip(whole.chunks(2).skip(1)).map(|(a, b)| (a[0] - b[0]).abs()).fold(0.0, f32::max);
        println!("största steget {step}");
        assert!(step < 0.012 && two[500..].iter().all(|v| *v == -0.5));
        let tail = joint.tail(48_000);
        assert!((tail[0] + 0.5).abs() < 0.001 && tail[tail.len() - 1] == 0.0 && joint.is_silent());
    }
}
