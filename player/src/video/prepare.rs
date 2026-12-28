//! Gör avkodade bilder i ordning för en kodare: hela bilder i stället för
//! halva, lagom stora, med åtta bitar i 4:2:0 och färger för en vanlig skärm,
//! och med undertexten inbränd om någon vill ha den.
//!
//! Allt som kommer ut har samma format, det som `Preparer::format` säger,
//! också om källan byter mitt i.
use super::light::Recipe;
use super::{Colour, Matrix, Picture, Plane, Primaries, Samples, Sampling, Transfer, VideoFormat, View};
use crate::draw::canvas::Canvas;
use crate::player::fields::{Deinterlace, Fields, Shot};
use std::collections::VecDeque;
use std::sync::Arc;

/// Vad mottagaren klarar.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Wish {
    /// Bilden får inte bli större än så. Den förstoras aldrig.
    pub width: usize,
    pub height: usize,
    /// Så många bilder per sekund, som mest.
    pub rate: u32,
    /// Gör två hela bilder av varje sammanflätad.
    pub deinterlace: bool,
    pub threads: usize,
}

impl Default for Wish {
    fn default() -> Self {
        let threads = std::thread::available_parallelism().map_or(4, |n| n.get()).min(8);
        Self { width: 1920, height: 1088, rate: 60, deinterlace: true, threads }
    }
}

pub struct Preparer {
    format: VideoFormat,
    wish: Wish,
    fields: Fields,
    /// Så långt efter den förra som gick vidare ska nästa vara, i 90 kHz, och hur
    /// mycket glesare det är just nu.
    gap: i64,
    thin: i64,
    kept: Option<i64>,
    step: i64,
    ready: VecDeque<Shot>,
    /// Hur bilder av det senaste formatet görs om.
    scheme: Option<(VideoFormat, Scheme)>,
    last: Option<i64>,
}

impl Preparer {
    /// `first` är källans format.
    pub fn new(first: &VideoFormat, wish: Wish) -> Self {
        let (width, height) = fit(first, &wish);
        let double = wish.deinterlace && !first.progressive;
        let (num, den) = (first.rate.0.max(1) * if double { 2 } else { 1 }, first.rate.1.max(1));
        // 59,94 ryms i 60 men inte i 50.
        let every = num.div_ceil(den * wish.rate.max(1)).max(1);
        let mut colour = first.colours();
        if Recipe::new(first, false).plan.is_some() || colour.matrix == Matrix::Rgb {
            colour = Colour { matrix: Matrix::Bt709, primaries: Primaries::Bt709, transfer: Transfer::Sdr, ..colour };
        }
        let place = if first.sampling == Sampling::C420 { colour.place } else { 0 };
        let format = VideoFormat {
            width,
            height,
            rate: (num, den * every),
            progressive: true,
            sampling: Sampling::C420,
            depth: (8, 8),
            colour: Colour { full_range: false, place, mastering: None, light: None, vision: None, ..colour },
            ..*first
        };
        Self { format, wish, fields: Fields::default(), gap: 90_000 / i64::from(wish.rate.max(1)), thin: 1, kept: None, step: 90_000 * i64::from(format.rate.1) / i64::from(format.rate.0.max(1)), ready: VecDeque::new(), scheme: None, last: None }
    }

    /// Formatet på det som kommer ut.
    pub fn format(&self) -> &VideoFormat {
        &self.format
    }

    /// Bara var så många bild går vidare, tills något annat sägs.
    pub fn thin(&mut self, every: u32) {
        self.thin = i64::from(every.max(1));
    }

    pub fn push(&mut self, picture: &Arc<Picture>) {
        let rate = picture.format.rate;
        let length = 90_000 * i64::from(rate.1.max(1)) / i64::from(rate.0.max(1));
        let time = picture.pts.map_or_else(|| self.last.map_or(0, |last| last + length), |pts| pts as i64);
        self.last = Some(time);
        let mut out = Vec::new();
        self.fields.push(Shot { time, length, picture: picture.clone() }, if self.wish.deinterlace { Deinterlace::Auto } else { Deinterlace::No }, &mut out);
        self.keep(out);
    }

    /// Det som väntar på en bild som inte kommer.
    pub fn finish(&mut self) {
        let mut out = Vec::new();
        self.fields.finish(&mut out);
        self.keep(out);
    }

    fn keep(&mut self, shots: Vec<Shot>) {
        for shot in shots {
            // Tiderna avgör, för strömmen kan byta takt. De är ofta avrundade.
            let gap = if self.thin > 1 { self.gap.max(self.step * self.thin) } else { self.gap };
            if self.kept.is_none_or(|kept| shot.time < kept || shot.time - kept >= gap - gap / 10) {
                self.kept = Some(shot.time);
                self.ready.push_back(shot);
            }
        }
    }

    /// När nästa bild ska visas, så att rätt text kan ritas för den.
    pub fn time(&self) -> Option<i64> {
        self.ready.front().map(|shot| shot.time)
    }

    /// Nästa färdiga bild, med texten ovanpå.
    pub fn next_picture(&mut self, text: Option<&Overlay>) -> Option<Picture> {
        let Shot { time, picture, .. } = self.ready.pop_front()?;
        // Scenens ljus i Dolby Vision används inte här: det kan bytas i varje bild, och tabellen tar 33 ms.
        let mut from = picture.format;
        from.colour.vision = None;
        if self.scheme.as_ref().is_none_or(|(format, _)| *format != from) {
            self.scheme = Some((from, Scheme::new(&from, &self.format)));
        }
        let scheme = &self.scheme.as_ref().expect("just gjord").1;
        let pixels = if scheme.same && text.is_none() && (0..3).all(|n| matches!(picture.plane(n).samples, Samples::U8(_))) {
            picture.pixels.clone()
        } else {
            let mut planes = scheme.run(&picture, &self.format, self.wish.threads);
            if let Some(text) = text {
                text.put(&mut planes);
            }
            planes.into()
        };
        Some(Picture { format: self.format, pixels, pts: Some(time.max(0) as u64), progressive: true, repeat_first: false, ..Picture::clone(&picture) })
    }
}

/// Den största storleken som ryms, med samma form och jämna sidor.
fn fit(format: &VideoFormat, wish: &Wish) -> (usize, usize) {
    let (w, h) = (format.width.max(2) as f64, format.height.max(2) as f64);
    let by = (wish.width as f64 / w).min(wish.height as f64 / h).min(1.0);
    let even = |size: f64| ((size * by / 2.0).round() as usize * 2).max(2);
    if by == 1.0 { (format.width.max(2) & !1, format.height.max(2) & !1) } else { (even(w), even(h)) }
}

/// Bildens form på skärmen.
fn shape(format: &VideoFormat) -> f64 {
    match format.aspect {
        (0, _) | (_, 0) => format.width.max(1) as f64 / format.height.max(1) as f64,
        (w, h) => f64::from(w) / f64::from(h),
    }
}

/// Punkterna räknas med så många bitar utöver åtta medan de görs om.
const EXTRA: u32 = 5;
/// Vikterna i filtret är delar av så här mycket.
const ONE: u32 = 14;

/// Hur bilder av ett format blir till ett annat.
struct Scheme {
    /// Punkterna är redan rätt.
    same: bool,
    /// Var i den nya bilden den hamnar. Utanför blir det svart.
    area: [usize; 4],
    /// Vågrätt och lodrätt för ljuset, och för färgen.
    scales: [[Scale; 2]; 2],
    table: Option<Table>,
}

impl Scheme {
    fn new(from: &VideoFormat, to: &VideoFormat) -> Self {
        // En källa med annan form får svarta kanter.
        let ratio = shape(from) / shape(to);
        let part = |size: usize, by: f64| if by > 0.985 { size } else { ((size as f64 * by / 4.0).round() as usize * 4).clamp(2, size) };
        let (w, h) = (part(to.width, ratio), part(to.height, 1.0 / ratio));
        let area = [(to.width - w) / 4 * 2, (to.height - h) / 4 * 2, w, h];
        let (sx, sy) = from.sampling.shift();
        // Hur långt till höger om, och under, ljusets punkt färgens ligger.
        let offset = |format: &VideoFormat, shift: (usize, usize)| {
            let place = usize::from(format.colour.place);
            [if shift.0 == 0 { 0.0 } else { [0.0, 0.5][place % 2] }, if shift.1 == 0 { 0.0 } else { [0.5, 0.0, 1.0][(place / 2).min(2)] }]
        };
        let (old, new) = (offset(from, (sx, sy)), offset(to, (1, 1)));
        let scale = |from: usize, to: usize| Scale::new(from, to, from as f64 / to as f64, |n| (n + 0.5) * from as f64 / to as f64 - 0.5);
        let tint = |from: usize, to: usize, shift: usize, old: f64, new: f64| {
            let (by, less) = (from as f64 / to as f64, (1 << shift) as f64);
            Scale::new(from.div_ceil(1 << shift), to / 2, 2.0 * by / less, |n| ((2.0 * n + new + 0.5) * by - 0.5 - old) / less)
        };
        let scales = [
            [scale(from.width, w), scale(from.height, h)],
            [tint(from.width, w, sx, old[0], new[0]), tint(from.height, h, sy, old[1], new[1])],
        ];
        let table = Table::new(from, to);
        let same = table.is_none() && from.sampling == Sampling::C420 && from.depth == (8, 8) && (from.width, from.height) == (to.width, to.height) && (w, h) == (to.width, to.height);
        Self { same, area, scales, table }
    }

    fn run(&self, picture: &Picture, to: &VideoFormat, threads: usize) -> [Plane; 3] {
        let (width, half) = (to.width, to.width / 2);
        let mut luma = vec![16u8; width * to.height];
        let mut tints = [vec![128u8; half * to.height / 2], vec![128u8; half * to.height / 2]];
        let [left, top, w, h] = self.area;
        // En färgrad och dess två ljusrader görs i taget.
        let each = (h / 2).div_ceil(threads.max(1)).max(1);
        let [cb, cr] = &mut tints;
        let parts = luma[top * width..][..h * width].chunks_mut(2 * each * width).zip(cb[top / 2 * half..][..h / 2 * half].chunks_mut(each * half)).zip(cr[top / 2 * half..][..h / 2 * half].chunks_mut(each * half));
        std::thread::scope(|scope| {
            for (n, ((luma, cb), cr)) in parts.enumerate() {
                let mut work = move || self.part(picture, n * each, (luma, cb, cr), width, left, w);
                if threads > 1 { drop(scope.spawn(work)) } else { work() }
            }
        });
        let [cb, cr] = tints;
        [Plane { data: luma, stride: width }, Plane { data: cb, stride: half }, Plane { data: cr, stride: half }]
    }

    /// Raderna från färgrad `first`.
    fn part(&self, picture: &Picture, first: usize, (luma, cb, cr): (&mut [u8], &mut [u8], &mut [u8]), width: usize, left: usize, w: usize) {
        let views = [0, 1, 2].map(|n| picture.plane(n));
        let extra = [0, 1, 1].map(|n| picture.format.bits(n).saturating_sub(8));
        let mut sum = Vec::new();
        let mut line = Vec::new();
        let mut rows = [vec![0i16; w], vec![0i16; w], vec![0i16; w / 2], vec![0i16; w / 2]];
        let half = width / 2;
        let lines = luma.chunks_mut(2 * width).zip(cb.chunks_mut(half)).zip(cr.chunks_mut(half));
        for (n, ((luma, cb), cr)) in lines.enumerate() {
            let y = first + n;
            for (row, (plane, y)) in rows.iter_mut().zip([(0, 2 * y), (0, 2 * y + 1), (1, y), (2, y)]) {
                let scales = &self.scales[usize::from(plane > 0)];
                if views[plane].width == 0 || views[plane].height == 0 {
                    row.fill(128 << EXTRA);
                    continue;
                }
                match views[plane].samples {
                    Samples::U8(samples) => scales[1].down(samples, &views[plane], extra[plane], y, &mut sum, &mut line),
                    Samples::U16(samples) => scales[1].down(samples, &views[plane], extra[plane], y, &mut sum, &mut line),
                }
                scales[0].across(&line, row);
            }
            if let Some(table) = &self.table {
                table.rows(&mut rows);
            }
            let [a, b, u, v] = &rows;
            let (one, two) = luma.split_at_mut(width);
            for (row, out) in [(a, &mut one[left..]), (b, &mut two[left..]), (u, &mut cb[left / 2..]), (v, &mut cr[left / 2..])] {
                for (out, &v) in out.iter_mut().zip(row) {
                    *out = ((v + (1 << EXTRA >> 1)) >> EXTRA).clamp(0, 255) as u8;
                }
            }
        }
    }
}

/// Hur en rad eller kolumn blir längre eller kortare: för varje ny punkt var
/// de gamla börjar, och deras vikter.
struct Scale {
    taps: usize,
    from: Vec<usize>,
    weights: Vec<i16>,
    /// Punkterna är desamma.
    same: bool,
}

/// Bikubisk kurva (Catmull-Rom): skarp, och nästan utan ringar.
fn curve(x: f64) -> f64 {
    let x = x.abs();
    if x < 1.0 {
        (1.5 * x - 2.5) * x * x + 1.0
    } else if x < 2.0 {
        ((2.5 - 0.5 * x) * x - 4.0) * x + 2.0
    } else {
        0.0
    }
}

impl Scale {
    /// `place` är var bland de `old` punkterna en ny ligger, och `by` hur
    /// många av dem det går på varje.
    fn new(old: usize, new: usize, by: f64, place: impl Fn(f64) -> f64) -> Self {
        // Kurvan breds ut när bilden krymper, så att alla punkter räknas.
        let wide = by.max(1.0);
        let taps = ((4.0 * wide).ceil() as usize).next_multiple_of(4).min(old.max(1));
        let (mut from, mut weights) = (Vec::with_capacity(new), Vec::with_capacity(new * taps));
        let mut same = old == new;
        for n in 0..new {
            let at = place(n as f64);
            same &= (at - n as f64).abs() < 1e-9;
            let first = (at - taps as f64 / 2.0).floor() as i64 + 1;
            let start = first.clamp(0, (old - taps) as i64);
            let mut own = vec![0.0; taps];
            for i in 0..taps as i64 {
                // Utanför kanten upprepas den sista punkten.
                let to = (first + i).clamp(0, old as i64 - 1) - start;
                own[to.clamp(0, taps as i64 - 1) as usize] += curve(((first + i) as f64 - at) / wide);
            }
            let whole: f64 = own.iter().sum();
            let mut round: Vec<i16> = own.iter().map(|v| (v / whole * f64::from(1 << ONE)).round() as i16).collect();
            // Summan ska vara precis ett: en jämn yta förblir som den är.
            let less = (1 << ONE) - round.iter().map(|&v| i32::from(v)).sum::<i32>();
            let most = (0..taps).max_by_key(|&i| round[i]).unwrap_or(0);
            round[most] += less as i16;
            from.push(start as usize);
            weights.extend(round);
        }
        Self { taps, from, weights, same }
    }

    fn weights(&self, n: usize) -> &[i16] {
        &self.weights[n * self.taps..][..self.taps]
    }

    /// Räknar ut ny rad `y` ur raderna i planet, med `extra` bitar utöver åtta.
    fn down<T: Copy + Into<i32>>(&self, samples: &[T], view: &View, extra: u32, y: usize, sum: &mut Vec<i32>, out: &mut Vec<i16>) {
        let row = |y: usize| &samples[y.min(view.height - 1) * view.stride..][..view.width];
        out.clear();
        if self.same {
            out.extend(row(y).iter().map(|&v| ((v.into() << EXTRA) >> extra) as i16));
            return;
        }
        sum.clear();
        sum.resize(view.width, 1 << (ONE + extra - EXTRA) >> 1);
        for (n, &weight) in self.weights(y).iter().enumerate() {
            let weight = i32::from(weight);
            if weight != 0 {
                for (sum, &v) in sum.iter_mut().zip(row(self.from[y] + n)) {
                    *sum += v.into() * weight;
                }
            }
        }
        out.extend(sum.iter().map(|&v| (v >> (ONE + extra - EXTRA)) as i16));
    }

    fn across(&self, line: &[i16], out: &mut [i16]) {
        if self.same {
            return out.copy_from_slice(&line[..out.len()]);
        }
        match self.taps {
            4 => self.dots::<4>(line, out),
            8 => self.dots::<8>(line, out),
            12 => self.dots::<12>(line, out),
            _ => {
                for (n, out) in out.iter_mut().enumerate() {
                    *out = dot(&line[self.from[n]..][..self.taps], self.weights(n));
                }
            }
        }
    }

    fn dots<const TAPS: usize>(&self, line: &[i16], out: &mut [i16]) {
        for ((out, &from), weights) in out.iter_mut().zip(&self.from).zip(self.weights.as_chunks::<TAPS>().0) {
            *out = dot(&line[from..from + TAPS], weights);
        }
    }
}

#[inline(always)]
fn dot(line: &[i16], weights: &[i16]) -> i16 {
    let sum: i32 = line.iter().zip(weights).map(|(&a, &b)| i32::from(a) * i32::from(b)).sum();
    ((sum + (1 << ONE >> 1)) >> ONE) as i16
}

/// Färgerna omräknade för en vanlig skärm: från ljus och två färger till
/// rött, grönt och blått, och därifrån genom ett galler av färdiga svar.
/// Mellan dem räknas det rakt, mellan de fyra hörn som ligger närmast.
struct Table {
    /// Rad för rad, och det som läggs till, i 4096-delar.
    matrix: [[i32; 4]; 3],
    grid: Vec<[i16; 4]>,
}

/// Så många steg har gallret åt varje håll, som logaritm.
const STEPS: u32 = 5;
const SIDE: usize = (1 << STEPS) + 1;
/// Fullt rött, grönt eller blått.
const FULL: i32 = 256 << EXTRA;

impl Table {
    /// Inget när färgerna redan är rätt.
    fn new(from: &VideoFormat, to: &VideoFormat) -> Option<Self> {
        // Punkterna räknas som åtta bitar med decimaler.
        let recipe = Recipe::new(&VideoFormat { depth: (8, 8), ..*from }, false);
        let (old, new) = (from.colours(), to.colours());
        if recipe.plan.is_none() && !old.full_range && old.matrix == new.matrix {
            return None;
        }
        let matrix = recipe.matrix.map(|row| {
            let share: [f64; 3] = std::array::from_fn(|i| row[i] * f64::from(recipe.scale[i]) * 256.0 * 4096.0);
            let less = (0..3).map(|i| row[i] * f64::from(recipe.black[i])).sum::<f64>() * f64::from(FULL) * 4096.0;
            [share[0], share[1], share[2], 2048.0 - less].map(|v| v.round() as i32)
        });
        let (red, blue) = crate::draw::still::weights(new.matrix, to.height);
        let (red, blue) = (f64::from(red), f64::from(blue));
        let answer = |n: usize| {
            let rgb = [n / SIDE / SIDE, n / SIDE % SIDE, n % SIDE].map(|v| v as f64 / (SIDE - 1) as f64);
            let [r, g, b] = recipe.plan.as_ref().map_or(rgb, |plan| plan.show(rgb));
            let light = red * r + (1.0 - red - blue) * g + blue * b;
            let all = [16.0 + 219.0 * light, 128.0 + 112.0 * (b - light) / (1.0 - blue), 128.0 + 112.0 * (r - light) / (1.0 - red), 0.0];
            all.map(|v| (v * f64::from(1 << EXTRA)).round() as i16)
        };
        Some(Self { matrix, grid: (0..SIDE * SIDE * SIDE).map(answer).collect() })
    }

    #[inline(always)]
    fn show(&self, colour: [i16; 3]) -> [i32; 4] {
        // Var i gallret, och hur långt in i rutan i 256-delar.
        const DOWN: u32 = 8 + EXTRA - STEPS;
        const { assert!(DOWN == 8) };
        let [y, u, v] = colour.map(i32::from);
        let rgb = self.matrix.map(|m| ((m[0] * y + m[1] * u + m[2] * v + m[3]) >> 12).clamp(0, FULL - 1));
        let step = [SIDE * SIDE, SIDE, 1];
        let at = (0..3).map(|n| (rgb[n] >> DOWN) as usize * step[n]).sum::<usize>();
        let [a, b, c] = [0, 1, 2].map(|n| (rgb[n] & 255, step[n]));
        // Från hörnet längst ner till det längst upp, åt det håll först som
        // färgen har kommit längst.
        let (a, b) = if a.0 < b.0 { (b, a) } else { (a, b) };
        let (b, c) = if b.0 < c.0 { (c, b) } else { (b, c) };
        let (a, b) = if a.0 < b.0 { (b, a) } else { (a, b) };
        let corners = [at, at + a.1, at + a.1 + b.1, at + a.1 + b.1 + c.1].map(|at| self.grid[at]);
        let shares = [256 - a.0, a.0 - b.0, b.0 - c.0, c.0];
        std::array::from_fn(|i| ((0..4).map(|n| i32::from(corners[n][i]) * shares[n]).sum::<i32>() + 128) >> 8)
    }

    /// Två rader ljus och deras färg.
    fn rows(&self, [a, b, u, v]: &mut [Vec<i16>; 4]) {
        let count = u.len();
        // Färgen mellan två punkter, för udda kolumner.
        let mut next = [u[0], v[0]];
        for x in 0..count {
            let own = next;
            next = [u[(x + 1).min(count - 1)], v[(x + 1).min(count - 1)]];
            let between = [0, 1].map(|n| (own[n] + next[n] + 1) >> 1);
            let mut sum = [0i32; 2];
            for row in [&mut *a, &mut *b] {
                for (at, tint) in [(2 * x, own), (2 * x + 1, between)] {
                    let [y, cb, cr, _] = self.show([row[at], tint[0], tint[1]]);
                    row[at] = y as i16;
                    // Färgens punkt ligger i linje med den första.
                    if at % 2 == 0 {
                        sum = [sum[0] + cb, sum[1] + cr];
                    }
                }
            }
            (u[x], v[x]) = ((sum[0] + 1 >> 1) as i16, (sum[1] + 1 >> 1) as i16);
        }
    }
}

/// En ritad text, omräknad till kodarens färger så att den bara ska läggas på.
pub struct Overlay {
    /// Översta raden och så många rader, i färgens punkter.
    rows: (usize, usize),
    width: usize,
    /// Vad som läggs till, och hur mycket av bilden som är kvar.
    planes: [Vec<[u8; 2]>; 3],
}

impl Overlay {
    /// `canvas` ska vara lika stor som bilderna i `format`. Inget när inget är
    /// ritat.
    pub fn new(canvas: &Canvas, format: &VideoFormat) -> Option<Self> {
        let [_, top, _, bottom] = canvas.painted?;
        if (canvas.width, canvas.height) != (format.width, format.height) {
            return None;
        }
        Some(Self::of(&canvas.pixels, (top, bottom), format))
    }

    /// Av en yta som är lika hög som bilden men har kvadratiska punkter, när
    /// bildens är avlånga.
    pub fn squeezed(canvas: &Canvas, format: &VideoFormat) -> Option<Self> {
        if canvas.width == format.width {
            return Self::new(canvas, format);
        }
        let [_, top, _, bottom] = canvas.painted?;
        if canvas.height != format.height || canvas.width == 0 {
            return None;
        }
        let mut pixels = vec![0; 4 * format.width * format.height];
        let by = canvas.width as f32 / format.width as f32;
        for y in top..bottom {
            let from = &canvas.pixels[4 * y * canvas.width..][..4 * canvas.width];
            for (x, out) in pixels[4 * y * format.width..][..4 * format.width].chunks_exact_mut(4).enumerate() {
                // Medlet av det som punkten täcker.
                let (start, end) = (x as f32 * by, (x + 1) as f32 * by);
                let mut sum = [0.0f32; 4];
                for at in start as usize..(end.ceil() as usize).min(canvas.width) {
                    let part = (end.min(at as f32 + 1.0) - start.max(at as f32)).max(0.0);
                    (0..4).for_each(|n| sum[n] += part * f32::from(from[4 * at + n]));
                }
                (0..4).for_each(|n| out[n] = (sum[n] / by).round() as u8);
            }
        }
        Some(Self::of(&pixels, (top, bottom), format))
    }

    fn of(pixels: &[u8], (top, bottom): (usize, usize), format: &VideoFormat) -> Self {
        let (width, first, last) = (format.width, top / 2, bottom.div_ceil(2).min(format.height / 2));
        let (red, blue) = crate::draw::still::weights(format.colours().matrix, format.height);
        let mut planes = [Vec::with_capacity(4 * (last - first) * width / 2), Vec::new(), Vec::new()];
        // Färgen är redan gånger täckningen, och svart och grått ska också vara det.
        let light = |p: &[f32]| red * p[0] + (1.0 - red - blue) * p[1] + blue * p[2];
        let all = &pixels[4 * 2 * first * width..4 * 2 * last * width];
        for p in all.chunks_exact(4) {
            let p = [0, 1, 2, 3].map(|n| f32::from(p[n]));
            planes[0].push([(light(&p) * 219.0 / 255.0 + 16.0 * p[3] / 255.0).round() as u8, 255 - p[3] as u8]);
        }
        for two in all.chunks_exact(8 * width) {
            let (a, b) = two.split_at(4 * width);
            for (a, b) in a.chunks_exact(8).zip(b.chunks_exact(8)) {
                let p: [f32; 4] = std::array::from_fn(|n| [a[n], a[n + 4], b[n], b[n + 4]].map(f32::from).iter().sum::<f32>() / 4.0);
                let (y, left) = (light(&p), 255 - p[3].round() as u8);
                for (plane, from, most) in [(1, p[2], 1.0 - blue), (2, p[0], 1.0 - red)] {
                    planes[plane].push([((from - y) / most * 112.0 / 255.0 + 128.0 * p[3] / 255.0).round() as u8, left]);
                }
            }
        }
        Self { rows: (first, last - first), width, planes }
    }

    fn put(&self, planes: &mut [Plane; 3]) {
        for (n, (plane, over)) in planes.iter_mut().zip(&self.planes).enumerate() {
            let (width, times) = if n == 0 { (self.width, 2) } else { (self.width / 2, 1) };
            let rows = plane.data[times * self.rows.0 * plane.stride..].chunks_mut(plane.stride);
            for (out, over) in rows.zip(over.chunks_exact(width)) {
                for (out, &[add, left]) in out.iter_mut().zip(over) {
                    *out = add.saturating_add(((u32::from(*out) * u32::from(left) + 127) / 255) as u8);
                }
            }
        }
    }
}
