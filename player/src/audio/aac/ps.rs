//! PS: stereo from a single channel, with a small description of how the sides
//! differ. It is what makes HE-AAC into HE-AACv2.
use super::channel::Broken;
use super::huffman::{Bits, Book};
use super::ps_tables as tables;
use super::qmf::{Complex, multiply, turn};
use super::sbr::Slot;
use std::f64::consts::PI;
use std::sync::OnceLock;

const SLOTS: usize = 32;
/// The lowest bands are needed this far ahead in time.
pub const AHEAD: usize = 6;
/// The bands from QMF that are split further, at most.
const SPLIT: usize = 5;
/// Bands after the splitting, at most.
const MOST: usize = 91;
/// The delays remember this many steps.
const RING: usize = 16;

/// The splitting is either coarse (20 groups) or fine (34).
struct Layout {
    /// Filters for each of the lowest bands from QMF.
    filters: Vec<Vec<[Complex; 13]>>,
    /// The first band after the splitting that is a whole QMF band.
    whole: usize,
    bands: usize,
    /// Which group each band belongs to.
    groups: &'static [u8],
    count: usize,
    /// Bands where the frequency is really negative, so that the phase changes sign.
    mirrored: std::ops::Range<usize>,
    /// Bands that get reverberation, and those that get the longer delay.
    echoing: usize,
    delayed: usize,
    turn: Vec<Complex>,
    /// Rotation and attenuation for the three links.
    links: Vec<[(Complex, f32); 3]>,
}

struct Shared {
    layouts: [Layout; 2],
    iid: [[Book; 2]; 2],
    icc: [Book; 2],
    ipd: [Book; 2],
    opd: [Book; 2],
}

fn shared() -> &'static Shared {
    static SHARED: OnceLock<Shared> = OnceLock::new();
    SHARED.get_or_init(|| {
        let one = |codes: &[(u8, u32)]| {
            Book::new(&codes.iter().zip(0..).map(|(&(l, c), v)| (u32::from(l), c, v)).collect::<Vec<_>>())
        };
        let two = |by_band: &[(u8, u32)], by_time: &[(u8, u32)]| [one(by_band), one(by_time)];
        Shared {
            layouts: [layout(false), layout(true)],
            iid: [two(&tables::IID_BAND, &tables::IID_TIME), two(&tables::IID_FINE_BAND, &tables::IID_FINE_TIME)],
            icc: two(&tables::ICC_BAND, &tables::ICC_TIME),
            ipd: two(&tables::IPD_BAND, &tables::IPD_TIME),
            opd: two(&tables::OPD_BAND, &tables::OPD_TIME),
        }
    })
}

/// Filters that split a band into `count` parts. `half` is the weights up to the middle.
fn split(half: &[f64; 7], count: usize) -> Vec<[Complex; 13]> {
    let filter = |q: usize| {
        std::array::from_fn(|n| {
            let weight = half[n.min(12 - n)] as f32;
            let (re, im) = turn(2.0 * PI / count as f64 * (q as f64 + 0.5) * (n as f64 - 6.0));
            (re * weight, im * weight)
        })
    };
    (0..count).map(filter).collect()
}

/// Splits in two, without rotation.
fn halve() -> Vec<[Complex; 13]> {
    let filter = |sign: f64| {
        std::array::from_fn(|n| {
            let weight = tables::HALF[n.min(12 - n)] * if n % 2 == 1 { sign } else { 1.0 };
            (weight as f32, 0.0)
        })
    };
    vec![filter(1.0), filter(-1.0)]
}

fn layout(fine: bool) -> Layout {
    let (filters, whole, bands, echoing, delayed, slow): (Vec<_>, _, _, _, _, _) = if fine {
        let four = split(&tables::QUARTER, 4);
        let filters = vec![split(&tables::TWELFTH, 12), split(&tables::EIGHTH_FINE, 8), four.clone(), four.clone(), four];
        (filters, 32, 91, 50, 62, 32)
    } else {
        let eight = split(&tables::EIGHTH, 8);
        let sum = |a: usize, b: usize| std::array::from_fn(|n| (eight[a][n].0 + eight[b][n].0, eight[a][n].1 + eight[b][n].1));
        // The outermost parts are merged in pairs. The band above is mirrored.
        let low = vec![eight[6], eight[7], eight[0], eight[1], sum(2, 5), sum(3, 4)];
        let mut next = halve();
        next.reverse();
        (vec![low, next, halve()], 10, 71, 30, 42, 10)
    };
    // The center of each band, counted in QMF bands.
    let centre = |k: usize| match (fine, k) {
        (true, 0..32) => f64::from(tables::CENTRES_FINE[k]) / 24.0,
        (true, _) => k as f64 - 26.5,
        (false, 0..10) => f64::from(tables::CENTRES[k]) / 8.0,
        (false, _) => k as f64 - 6.5,
    };
    let link = |k: usize| {
        let fade = (1.0 - 0.05 * k.saturating_sub(slow) as f64).max(0.0);
        std::array::from_fn(|m| {
            (turn(-PI * [0.43, 0.75, 0.347][m] * centre(k)), (fade * tables::ECHO[m]) as f32)
        })
    };
    Layout {
        filters,
        whole,
        bands,
        groups: if fine { &tables::GROUPS_FINE } else { &tables::GROUPS },
        count: if fine { 34 } else { 20 },
        mirrored: if fine { 9..14 } else { 0..2 },
        echoing,
        delayed,
        turn: (0..echoing).map(|k| turn(-PI * 0.39 * centre(k))).collect(),
        links: (0..echoing).map(link).collect(),
    }
}

/// The difference between the sides for each group, as integers.
#[derive(Clone, Copy)]
struct Sides {
    /// Strength, similarity and two phases. The order is the one they are sent in.
    levels: [i32; 34],
    likeness: [i32; 34],
    phases: [[i32; 17]; 2],
}

const EQUAL: Sides = Sides { levels: [0; 34], likeness: [0; 34], phases: [[0; 17]; 2] };

/// The mix of the audio and its reverberation to left and right.
type Mix = [Complex; 4];
const SILENT: Mix = [(0.0, 0.0); 4];

pub struct Ps {
    /// (number of groups, fine scale) for the strength, and (number of groups, mode B) for the similarity.
    levels: Option<(usize, bool)>,
    likeness: Option<(usize, bool)>,
    extended: bool,
    phases: bool,
    started: bool,
    last: Sides,
    /// The last time step for each part of the frame, and what applies there.
    parts: Vec<(usize, Sides)>,

    fine: bool,
    before: [[Complex; AHEAD]; SPLIT],
    time: usize,
    delay: Box<[[Complex; MOST]; RING]>,
    links: Box<[[[Complex; 50]; RING]; 3]>,
    peak: [f32; 34],
    smooth: [f32; 34],
    drop: [f32; 34],
    mix: [Mix; 34],
    /// The two previous rotations for each group and phase.
    turns: [[[Complex; 17]; 2]; 2],
}

impl Ps {
    pub fn new() -> Self {
        Self {
            levels: None,
            likeness: None,
            extended: false,
            phases: false,
            started: false,
            last: EQUAL,
            parts: Vec::new(),
            fine: false,
            before: [[(0.0, 0.0); _]; _],
            time: 0,
            delay: Box::new([[(0.0, 0.0); _]; _]),
            links: Box::new([[[(0.0, 0.0); _]; _]; _]),
            peak: [0.0; _],
            smooth: [0.0; _],
            drop: [0.0; _],
            mix: [SILENT; _],
            turns: [[[(1.0, 0.0); _]; _]; _],
        }
    }

    /// Has any description arrived to go by?
    pub fn started(&self) -> bool {
        self.started
    }

    pub fn read(&mut self, bits: &mut Bits) -> Result<(), Broken> {
        self.parts.clear();
        let result = self.read_parts(bits);
        if result.is_err() {
            self.parts.clear();
        }
        result
    }

    fn read_parts(&mut self, bits: &mut Bits) -> Result<(), Broken> {
        let header = bits.flag();
        if header {
            let mode = |bits: &mut Bits| match bits.flag().then(|| bits.take(3) as usize) {
                None => Ok(None),
                Some(mode @ 0..6) => Ok(Some(([10, 20, 34][mode % 3], mode >= 3))),
                Some(_) => Err(Broken),
            };
            let levels = mode(bits)?;
            if levels.map(|m| m.1) != self.levels.map(|m| m.1) {
                // The old numbers mean something else in a new scale.
                self.last.levels = [0; 34];
            }
            self.levels = levels;
            self.likeness = mode(bits)?;
            self.extended = bits.flag();
        }
        let free = bits.flag();
        let count = bits.take(2) as usize;
        let count = if free { count + 1 } else { [0, 1, 2, 4][count] };
        let mut ends: Vec<usize> = (1..=count).map(|e| e * SLOTS / count - 1).collect();
        if free {
            ends.iter_mut().for_each(|end| *end = bits.take(5) as usize);
            if ends.windows(2).any(|w| w[0] >= w[1]) {
                return Err(Broken);
            }
        }
        let s = shared();
        let mut sides = vec![EQUAL; count];
        // The previous one applies until something else is said.
        let mut last = self.last;
        if let Some((groups, fine)) = self.levels {
            let (middle, most) = if fine { (30, 15) } else { (14, 7) };
            for side in &mut sides {
                let by_time = bits.flag();
                read_row(bits, &s.iid[usize::from(fine)], middle, by_time, &mut last.levels[..groups]);
                if last.levels[..groups].iter().any(|v| v.abs() > most) {
                    return Err(Broken);
                }
                side.levels = last.levels;
            }
        }
        if let Some((groups, _)) = self.likeness {
            for side in &mut sides {
                let by_time = bits.flag();
                read_row(bits, &s.icc, 7, by_time, &mut last.likeness[..groups]);
                if last.likeness[..groups].iter().any(|v| !(0..8).contains(v)) {
                    return Err(Broken);
                }
                side.likeness = last.likeness;
            }
        }
        self.phases &= self.extended;
        if self.extended {
            let mut size = bits.take(4) as usize;
            if size == 15 {
                size += bits.take(8) as usize;
            }
            let part = bits.copy(8 * size);
            let mut bits = Bits::new(&part);
            // Only one kind of extension exists, and it comes first.
            if size > 0 && bits.take(2) == 0 {
                self.phases = bits.flag();
                if self.phases {
                    let groups = self.phase_groups();
                    for side in &mut sides {
                        for (books, row) in [&s.ipd, &s.opd].into_iter().zip(&mut last.phases) {
                            let by_time = bits.flag();
                            read_row(&mut bits, books, 0, by_time, &mut row[..groups]);
                            row.iter_mut().for_each(|v| *v &= 7);
                        }
                        side.phases = last.phases;
                    }
                }
                if bits.overrun() {
                    return Err(Broken);
                }
            }
        }
        if bits.overrun() {
            return Err(Broken);
        }
        if self.levels.is_none() {
            last.levels = [0; 34];
        }
        if self.likeness.is_none() {
            last.likeness = [0; 34];
        }
        if !self.phases {
            last.phases = [[0; 17]; 2];
        }
        self.last = last;
        self.parts = ends.into_iter().zip(sides).collect();
        self.started |= header;
        Ok(())
    }

    fn phase_groups(&self) -> usize {
        match self.levels {
            Some((10, _)) | None => 5,
            Some((20, _)) => 11,
            _ => 17,
        }
    }

    /// From one channel's bands to two. `input` has `AHEAD` more steps than the frame, but
    /// only the lowest bands are needed there.
    pub fn run(&mut self, input: &[Slot], left: &mut [Slot], right: &mut [Slot]) {
        let mut parts = std::mem::take(&mut self.parts);
        if parts.last().is_none_or(|p| p.0 < SLOTS - 1) {
            parts.push((SLOTS - 1, self.last));
        }
        let sent = [self.levels, self.likeness];
        let fine = sent.iter().flatten().any(|m| m.0 == 34);
        // If none of them is sent there is no reason to change.
        if fine != self.fine && sent.iter().any(Option::is_some) {
            self.change(fine);
        }
        let layout = &shared().layouts[usize::from(self.fine)];
        let mut at = 0;
        for (end, sides) in parts {
            let goal = self.goals(&sides, layout);
            let length = (end + 1 - at) as f32;
            let mut step = [SILENT; 34];
            for g in 0..layout.count {
                for (i, step) in step[g].iter_mut().enumerate() {
                    let (from, to) = (self.mix[g][i], goal[g][i]);
                    *step = ((to.0 - from.0) / length, (to.1 - from.1) / length);
                }
            }
            for slot in at..=end {
                for (mix, step) in self.mix.iter_mut().zip(&step) {
                    for (value, step) in mix.iter_mut().zip(step) {
                        *value = (value.0 + step.0, value.1 + step.1);
                    }
                }
                self.slot(input, slot, layout, &mut left[slot], &mut right[slot]);
            }
            self.mix = goal;
            at = end + 1;
        }
        for (k, before) in self.before.iter_mut().enumerate() {
            *before = std::array::from_fn(|n| input[SLOTS - AHEAD + n][k]);
        }
    }

    /// Changes between coarse and fine splitting.
    fn change(&mut self, fine: bool) {
        self.fine = fine;
        for i in 0..4 {
            for part in 0..2 {
                let get = |m: &Mix| if part == 0 { m[i].0 } else { m[i].1 };
                let old: [f32; 34] = std::array::from_fn(|g| get(&self.mix[g]));
                let new = if fine { finer(&old) } else { coarser(&old) };
                for (mix, new) in self.mix.iter_mut().zip(new) {
                    if part == 0 { mix[i].0 = new } else { mix[i].1 = new }
                }
            }
        }
        self.turns = [[[(1.0, 0.0); _]; _]; _];
        *self.delay = [[(0.0, 0.0); _]; _];
        *self.links = [[[(0.0, 0.0); _]; _]; _];
        self.peak = [0.0; _];
        self.smooth = [0.0; _];
        self.drop = [0.0; _];
    }

    /// Which mix a part of the frame is to end with.
    fn goals(&mut self, sides: &Sides, layout: &Layout) -> [Mix; 34] {
        let spread = |row: &[i32], groups: usize| {
            let mut out = [0; 34];
            for (g, out) in out[..layout.count].iter_mut().enumerate() {
                *out = match (groups, layout.count) {
                    (10, 20) => row[g / 2],
                    (10, _) => row[usize::from(tables::COARSE_TO_FINE[g].0) / 2],
                    (20, 34) => {
                        let (a, b) = tables::COARSE_TO_FINE[g];
                        (row[usize::from(a)] + row[usize::from(b)]) / 2
                    }
                    _ => row[g],
                };
            }
            out
        };
        let (level_groups, fine) = self.levels.unwrap_or((layout.count, false));
        let (like_groups, other_way) = self.likeness.unwrap_or((layout.count, false));
        let levels = spread(&sides.levels, level_groups);
        let likeness = spread(&sides.likeness, like_groups);
        let phase_groups = self.phase_groups();
        let turned = if self.phases { if layout.count == 34 { 17 } else { 11 } } else { 0 };
        let phases = sides.phases.map(|row| {
            let mut all = [0; 34];
            all[..phase_groups].copy_from_slice(&row[..phase_groups]);
            let mut out = spread(&all, [10, 20, 34][[5, 11, 17].iter().position(|&g| g == phase_groups).unwrap()]);
            out[turned..].fill(0);
            out
        });
        let mut goals = [SILENT; 34];
        for (g, goal) in goals[..layout.count].iter_mut().enumerate() {
            let size = levels[g].unsigned_abs() as usize;
            let decibel = if fine { tables::LEVELS_FINE[size] } else { tables::LEVELS[size] };
            let ratio = 10f64.powf(f64::from(decibel) * f64::from(levels[g].signum()) / 20.0);
            let like = tables::LIKENESS[likeness[g] as usize];
            let mix = if other_way { mix_b(ratio, like) } else { mix_a(ratio, like) };
            *goal = mix.map(|v| (v as f32, 0.0));
            if g < turned {
                let mut angles = [(0.0, 0.0); 2];
                for (kind, angle) in angles.iter_mut().enumerate() {
                    let now = turn(PI / 4.0 * f64::from(phases[kind][g]));
                    let [old, older] = &mut self.turns[kind];
                    let sum = (
                        now.0 + 0.5 * old[g].0 + 0.25 * older[g].0,
                        now.1 + 0.5 * old[g].1 + 0.25 * older[g].1,
                    );
                    let size = sum.0.hypot(sum.1);
                    *angle = (sum.0 / size, sum.1 / size);
                    older[g] = std::mem::replace(&mut old[g], now);
                }
                let [between, whole] = angles;
                let right = multiply(whole, (between.0, -between.1));
                for (value, turn) in goal.iter_mut().zip([whole, right, whole, right]) {
                    *value = (value.0 * turn.0, value.0 * turn.1);
                }
            }
        }
        goals
    }

    fn slot(&mut self, input: &[Slot], at: usize, layout: &Layout, left: &mut Slot, right: &mut Slot) {
        // The lowest bands are split further; the rest are as they are.
        let mut bands = [(0.0, 0.0); MOST];
        let mut k = 0;
        for (q, filters) in layout.filters.iter().enumerate() {
            let recent: [Complex; 13] =
                std::array::from_fn(|n| if at + n < AHEAD { self.before[q][at + n] } else { input[at + n - AHEAD][q] });
            for filter in filters {
                // The filter runs backwards in time.
                bands[k] = filter.iter().zip(recent.iter().rev()).fold((0.0, 0.0), |sum, (&a, &b)| {
                    let value = multiply(a, b);
                    (sum.0 + value.0, sum.1 + value.1)
                });
                k += 1;
            }
        }
        let split = layout.filters.len();
        bands[layout.whole..layout.bands].copy_from_slice(&input[at][split..]);

        // The reverberation is attenuated when something suddenly happens.
        let mut power = [0.0; 34];
        for (&band, &g) in bands[..layout.bands].iter().zip(layout.groups) {
            power[usize::from(g)] += band.0 * band.0 + band.1 * band.1;
        }
        let mut damping = [1.0; 34];
        for (g, damping) in damping[..layout.count].iter_mut().enumerate() {
            self.peak[g] = (0.765_928_3 * self.peak[g]).max(power[g]);
            self.smooth[g] += 0.25 * (power[g] - self.smooth[g]);
            self.drop[g] += 0.25 * (self.peak[g] - power[g] - self.drop[g]);
            let limit = 1.5 * self.drop[g];
            if limit > self.smooth[g] {
                *damping = self.smooth[g] / limit;
            }
        }

        self.time = (self.time + 1) % RING;
        let ago = |steps: usize| (self.time + RING - steps) % RING;
        self.delay[self.time] = bands;
        let mut echo = [(0.0, 0.0); MOST];
        for (k, echo) in echo[..layout.echoing].iter_mut().enumerate() {
            let mut value = multiply(self.delay[ago(2)][k], layout.turn[k]);
            for (m, &(turn, gain)) in layout.links[k].iter().enumerate() {
                let link = &mut self.links[m];
                let old = multiply(link[ago(3 + m)][k], turn);
                let out = (old.0 - gain * value.0, old.1 - gain * value.1);
                link[self.time][k] = (value.0 + gain * out.0, value.1 + gain * out.1);
                value = out;
            }
            *echo = value;
        }
        echo[layout.echoing..layout.delayed].copy_from_slice(&self.delay[ago(14)][layout.echoing..layout.delayed]);
        echo[layout.delayed..layout.bands].copy_from_slice(&self.delay[ago(1)][layout.delayed..layout.bands]);

        let mut sides = [[(0.0, 0.0); MOST]; 2];
        for k in 0..layout.bands {
            let g = usize::from(layout.groups[k]);
            let mix = &self.mix[g];
            let sound = bands[k];
            let echo = (echo[k].0 * damping[g], echo[k].1 * damping[g]);
            let sign = if layout.mirrored.contains(&k) { -1.0 } else { 1.0 };
            for (side, out) in sides.iter_mut().enumerate() {
                let (a, b) = (mix[side], mix[side + 2]);
                let (a, b) = (multiply(sound, (a.0, sign * a.1)), multiply(echo, (b.0, sign * b.1)));
                out[k] = (a.0 + b.0, a.1 + b.1);
            }
        }
        for (side, out) in sides.iter().zip([left, right]) {
            let mut parts = side.iter();
            for (q, filters) in layout.filters.iter().enumerate() {
                out[q] = parts.by_ref().take(filters.len()).fold((0.0, 0.0), |s, v| (s.0 + v.0, s.1 + v.1));
            }
            out[split..].copy_from_slice(&side[layout.whole..layout.bands]);
        }
    }
}

fn read_row(bits: &mut Bits, books: &[Book; 2], middle: i32, by_time: bool, row: &mut [i32]) {
    let mut below = 0;
    for value in row {
        let step = books[usize::from(by_time)].read(bits) as i32 - middle;
        *value = if by_time { *value } else { below } + step;
        below = *value;
    }
}

/// The order is audio to left and right, reverberation to left and right.
fn mix_a(ratio: f64, like: f64) -> [f64; 4] {
    let right = (2.0 / (1.0 + ratio * ratio)).sqrt();
    let left = ratio * right;
    let half = 0.5 * like.acos();
    let lean = half * (right - left) * 0.5f64.sqrt();
    [left * (lean + half).cos(), right * (lean - half).cos(), left * (lean + half).sin(), right * (lean - half).sin()]
}

fn mix_b(ratio: f64, like: f64) -> [f64; 4] {
    let like = like.max(0.05);
    let mut angle = 0.5 * (2.0 * ratio * like).atan2(ratio * ratio - 1.0);
    if angle < 0.0 {
        angle += PI / 2.0;
    }
    let sum = ratio + 1.0 / ratio;
    let mu = (1.0 + (4.0 * like * like - 4.0) / (sum * sum)).sqrt();
    let share = ((1.0 - mu) / (1.0 + mu)).sqrt().atan();
    let root = 2f64.sqrt();
    [
        root * angle.cos() * share.cos(),
        root * angle.sin() * share.cos(),
        -root * angle.sin() * share.sin(),
        root * angle.cos() * share.sin(),
    ]
}

fn finer(row: &[f32; 34]) -> [f32; 34] {
    tables::COARSE_TO_FINE.map(|(a, b)| 0.5 * (row[usize::from(a)] + row[usize::from(b)]))
}

fn coarser(p: &[f32; 34]) -> [f32; 34] {
    let mut out = [0.0; 34];
    for (g, out) in out[..20].iter_mut().enumerate() {
        *out = match g {
            0 => (2.0 * p[0] + p[1]) / 3.0,
            1 => (p[1] + 2.0 * p[2]) / 3.0,
            2 => (2.0 * p[3] + p[4]) / 3.0,
            3 => (p[4] + 2.0 * p[5]) / 3.0,
            4 | 5 => (p[2 * g - 2] + p[2 * g - 1]) / 2.0,
            6 | 7 => p[g + 4],
            8 | 9 => (p[2 * g - 4] + p[2 * g - 3]) / 2.0,
            10..14 => p[g + 6],
            14..18 => (p[2 * g - 8] + p[2 * g - 7]) / 2.0,
            18 => (p[28] + p[29] + p[30] + p[31]) / 4.0,
            _ => (p[32] + p[33]) / 2.0,
        };
    }
    out
}
