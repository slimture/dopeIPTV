//! Valen för varje makroblock: hur det förutsägs, vad som blir kvar, och hur
//! avkodaren kommer att se det.
use super::intra::Edge;
use super::lanes::{self, Look};
use super::mb::{CHROMA_DC, Kind, LUMA_DC, Mb, Mv, RASTER, Rest, Shape, Slice, guess};
use super::motion::{Around, Found, Search};
use super::planes::{Reference, Shared, Source};
use super::source::Input;
use super::steps::{Cost, Step};
use crate::video::h264::decode::inter;
use crate::video::h264::decode::intra;
use crate::video::h264::decode::transform::{chroma_dc_420, luma_dc};

/// En bild som kodas, delad mellan trådarna.
pub struct Job<'a> {
    /// I makroblock.
    pub width: usize,
    pub height: usize,
    pub slice: Slice,
    pub input: &'a Input,
    /// Bilden före, och i B-bilder den efter.
    pub from: [Option<Source<'a>>; 2],
    pub out: &'a Reference,
    pub mbs: &'a Shared<Mb>,
    /// Några rader i taget: rad `y` ligger på plats `y % RING`.
    pub rests: &'a Shared<Rest>,
    pub qps: &'a [u8],
    /// Bara medelvärden får plats, se `Cost`.
    pub bare: bool,
    /// Blocken i bilden efter, för B-bilder.
    pub later: Option<&'a [Mb]>,
    /// Rörelsen från bilden före och efter vid en första titt, för varje
    /// block.
    pub hints: &'a [Vec<Mv>; 2],
    /// Hur långt upp och ner rörelsen får gå, i bildpunkter.
    pub vertical: i32,
}

impl Job<'_> {
    /// Bilden före eller efter.
    fn source(&self, list: usize) -> &Source<'_> {
        self.from[list].as_ref().expect("bilden som den här förutsägs från")
    }
}

/// Så många rader får vara valda men inte skrivna.
pub const RING: usize = 16;

/// Luma med grannarna runt om: 32 per rad, och blocket på (8, 1).
const TILE: usize = 32;
const LUMA: usize = TILE + 8;
/// Kroma: 16 per rad, och blocket på (8, 1).
const SMALL: usize = 16;
const CHROMA: usize = SMALL + 8;

type Tile = [u8; TILE * 17];

/// Ett sätt att koda luma i intra: hur det ser ut och vad som skrivs.
#[derive(Clone)]
struct Trial {
    tile: Tile,
    luma: [i16; 256],
    modes: [u8; 16],
    coded: u32,
}

/// En tråds arbetsminne.
pub struct Coder {
    /// Källan, 16 och 8 per rad.
    src: [u8; 256],
    colour: [[u8; 64]; 2],
    tile: Tile,
    chroma: [[u8; SMALL * 9]; 2],
    /// Förutsägelsen från andra bilder, och från var och en när de är två.
    pred: [u8; 256],
    tint: [[u8; 64]; 2],
    both: [([u8; 256], [[u8; 64]; 2]); 2],
    trials: Box<[Trial; 2]>,
    rest: Box<Rest>,
    pub line: Vec<i16>,
    /// Får transformen vara 8x8?
    high: bool,
}

/// Grannarna: vänster, ovanför, ovanför till höger och till vänster.
struct Near<'a> {
    all: [Option<&'a Mb>; 4],
}

impl Coder {
    pub fn new(high: bool) -> Self {
        let trial = Trial { tile: [0; TILE * 17], luma: [0; 256], modes: [2; 16], coded: 0 };
        Self {
            src: [0; 256],
            colour: [[0; 64]; 2],
            tile: [0; TILE * 17],
            chroma: [[0; SMALL * 9]; 2],
            pred: [0; 256],
            tint: [[0; 64]; 2],
            both: [([0; 256], [[0; 64]; 2]); 2],
            trials: Box::new([trial.clone(), trial]),
            rest: Box::new(Rest::new()),
            line: Vec::new(),
            high,
        }
    }

    /// Kodar blocket på (`x`, `y`).
    ///
    /// # Safety
    /// Grannarna ovanför, också till höger, ska vara klara, och ingen annan
    /// får röra blocket.
    pub unsafe fn code(&mut self, job: &Job, x: usize, y: usize) {
        let at = y * job.width + x;
        let mb = |there: bool, back: usize| there.then(|| unsafe { &job.mbs.read(at - back..at - back + 1)[0] });
        let right = y > 0 && x + 1 < job.width;
        let near = Near { all: [mb(x > 0, 1), mb(y > 0, job.width), mb(right, job.width.wrapping_sub(1)), mb(x > 0 && y > 0, job.width + 1)] };
        unsafe { self.load(job, x, y, right) };
        let qp = job.qps[at];
        let cost = Cost::new(qp, job.bare);
        let done = match job.slice {
            Slice::I => {
                let mut mb = Mb::new(Kind::Whole, qp);
                self.intra(&mut mb, &near, &cost, u32::MAX);
                mb
            }
            Slice::P => self.inter(job, (x, y), &near, &cost),
            Slice::B => self.between(job, (x, y), &near, &cost),
        };
        unsafe {
            self.store(job, x, y);
            job.mbs.write(at..at + 1)[0] = done;
            let slot = y % RING * job.width + x;
            job.rests.write(slot..slot + 1)[0].clone_from(&self.rest);
        }
    }

    /// Hämtar källan, och grannarna ur bilden som byggs.
    unsafe fn load(&mut self, job: &Job, x: usize, y: usize, right: bool) {
        let plane = &job.input.planes[0];
        let from = plane.at(16 * x as isize, 16 * y as isize);
        for (row, out) in self.src.chunks_exact_mut(16).enumerate() {
            out.copy_from_slice(&job.input.data(0)[from + row * plane.stride..][..16]);
        }
        for (n, out) in self.colour.iter_mut().enumerate() {
            let plane = &job.input.planes[1 + n];
            let from = plane.at(8 * x as isize, 8 * y as isize);
            for (row, out) in out.chunks_exact_mut(8).enumerate() {
                out.copy_from_slice(&job.input.data(1 + n)[from + row * plane.stride..][..8]);
            }
        }
        let planes = [&job.out.luma[0], &job.out.chroma[0], &job.out.chroma[1]];
        let [cb, cr] = &mut self.chroma;
        for (plane, (tile, step, size)) in planes.into_iter().zip([(&mut self.tile[..], TILE, 16), (&mut cb[..], SMALL, 8), (&mut cr[..], SMALL, 8)]) {
            let from = plane.at((x * size) as isize - 1, (y * size) as isize - 1);
            if y > 0 {
                let count = size + 1 + if right && size == 16 { 8 } else { 0 };
                tile[7..7 + count].copy_from_slice(unsafe { plane.data.read(from..from + count) });
            }
            if x > 0 {
                for row in 1..=size {
                    let at = from + row * plane.stride;
                    tile[row * step + 7] = unsafe { plane.data.read(at..at + 1)[0] };
                }
            }
        }
    }

    unsafe fn store(&self, job: &Job, x: usize, y: usize) {
        let planes = [&job.out.luma[0], &job.out.chroma[0], &job.out.chroma[1]];
        for (plane, (tile, step, size)) in planes.into_iter().zip([(&self.tile[..], TILE, 16), (&self.chroma[0][..], SMALL, 8), (&self.chroma[1][..], SMALL, 8)]) {
            let to = plane.at((x * size) as isize, (y * size) as isize);
            for row in 0..size {
                let at = to + row * plane.stride;
                unsafe { plane.data.write(at..at + size) }.copy_from_slice(&tile[(row + 1) * step + 8..][..size]);
            }
        }
    }

    // ----- Intra -----

    /// Det bästa sättet inom bilden, om det kostar mindre än `limit`.
    fn intra(&mut self, mb: &mut Mb, near: &Near, cost: &Cost, limit: u32) -> bool {
        let there = [near.all[0].is_some(), near.all[1].is_some()];
        let (whole, mode) = self.whole_mode(there, cost);
        // I andra bilder än I är det sällan värt mödan.
        if limit != u32::MAX && whole > limit.saturating_add(limit / 2) {
            return false;
        }
        let bound = whole.min(limit);
        // Mindre block har fler lägen att skriva, utöver det som räknas in.
        let large = if self.high { self.parts(0, 8, near, cost, bound) } else { u32::MAX };
        let small = self.parts(1, 4, near, cost, bound.min(large)).saturating_add(4 * cost.price);
        if whole.min(large).min(small) >= limit {
            return false;
        }
        self.rest.delta = [[[0; 2]; 4]; 2];
        if small < whole.min(large) || large <= whole {
            let n = usize::from(small < large);
            let trial = &self.trials[n];
            mb.kind = [Kind::Large, Kind::Small][n];
            mb.large = n == 0;
            (mb.modes, mb.coded) = (trial.modes, trial.coded);
            for part in 0..4 {
                let own = 0x33 << (part % 2 * 2 + part / 2 * 8);
                mb.cbp |= u8::from(mb.coded & own != 0) << part;
            }
            self.tile = trial.tile;
            self.rest.luma = trial.luma;
        } else {
            mb.kind = Kind::Whole;
            mb.mode = mode;
            self.whole(mb, mode, there, cost);
        }
        self.tint_intra(mb, there, cost);
        true
    }

    /// Bästa läget för hela blocket, och vad det kostar.
    fn whole_mode(&mut self, [left, top]: [bool; 2], cost: &Cost) -> (u32, u8) {
        let mut best = (u32::MAX, 0);
        for mode in 0..4 {
            if intra::large_mode_allowed(mode, false, left, top, left && top) {
                intra::luma16(&mut self.tile, LUMA, TILE, mode, left, top, 8);
                let satd = lanes::satd(&self.src, 16, (16, 16), Look { a: &self.tile[LUMA..], b: None, stride: TILE });
                best = best.min((16 * satd + 6 * cost.price, mode));
            }
        }
        best
    }

    fn whole(&mut self, mb: &mut Mb, mode: u8, [left, top]: [bool; 2], cost: &Cost) {
        let step = cost.luma();
        intra::luma16(&mut self.tile, LUMA, TILE, mode, left, top, 8);
        let mut coef = [0i16; 256];
        let mut coded = 0;
        for pair in 0..8 {
            let (x, y) = (pair / 2 % 2 * 8, pair / 4 * 8 + pair % 2 * 4);
            lanes::forward4::<8>(&self.src[16 * y + x..], 16, &self.tile[LUMA + TILE * y + x..], TILE, &mut coef[32 * pair..]);
        }
        let mut dc = [0i32; 16];
        for n in 0..16 {
            let first = &mut coef[16 * (n & !1) + 4 * (n & 1)];
            dc[usize::from(RASTER[n])] = i32::from(*first);
            *first = 0;
        }
        self.rest.luma_dc = luma_dc(&dc).map(|v| step.dc(v >> 1));
        for pair in 0..8 {
            let levels = &mut self.rest.luma[32 * pair..][..32];
            let filled = lanes::quantize(&coef[32 * pair..][..32], levels, &step.small, step.down);
            (0..2).filter(|&n| filled[n]).for_each(|n| coded |= 1 << RASTER[2 * pair + n]);
        }
        mb.coded = coded | u32::from(self.rest.luma_dc != [0; 16]) << LUMA_DC;
        mb.cbp = if coded != 0 { 15 } else { 0 };
        let dc = luma_dc(&self.rest.luma_dc.map(i32::from));
        for pair in 0..8 {
            let (x, y) = (pair / 2 % 2 * 8, pair / 4 * 8 + pair % 2 * 4);
            let mut back = [0; 32];
            lanes::scale(&self.rest.luma[32 * pair..][..32], &mut back, &step.small);
            (0..2).for_each(|n| back[4 * n] = step.luma_dc(dc[usize::from(RASTER[2 * pair + n])]));
            let at = LUMA + TILE * y + x;
            let mut out = [0; 32];
            lanes::back4::<8>(&back, &self.tile[at..], TILE, &mut out, 8);
            (0..4).for_each(|row| self.tile[at + TILE * row..][..8].copy_from_slice(&out[8 * row..][..8]));
        }
    }

    /// Provar block om `n` gånger `n`, ett i taget. Svaret är kostnaden, eller
    /// `u32::MAX` när den når `limit`.
    fn parts(&mut self, trial: usize, n: usize, near: &Near, cost: &Cost, limit: u32) -> u32 {
        let [left, up, right, _] = near.all;
        let step = cost.luma();
        let trial = &mut self.trials[trial];
        trial.tile = self.tile;
        trial.coded = 0;
        let mut mb = Mb::new(Kind::Small, cost.qp);
        let mut sum = 0;
        for z in (0..16).step_by(n * n / 16) {
            let block = usize::from(RASTER[z]);
            let (bx, by) = (block % 4, block / 4);
            let there = [bx > 0 || left.is_some(), by > 0 || up.is_some()];
            // Till höger ovanför: i raden ovanför blocket, eller redan kodat.
            let corner = match (by, bx + n / 4) {
                (0, 4) => right.is_some(),
                (0, _) => up.is_some(),
                (_, 4) => false,
                _ => if n == 8 { true } else { !matches!(z, 3 | 11 | 7 | 13 | 15) },
            };
            let at = LUMA + TILE * 4 * by + 4 * bx;
            let edge = Edge::new(&trial.tile, at, TILE, n, [there[0], there[1], corner]);
            let guess = guess(&mb, left, up, block);
            let src = &self.src[64 * by + 4 * bx..];
            let mut best = (u32::MAX, 0);
            let mut pred = [0u8; 64];
            for mode in (0..9).filter(|&mode| edge.allows(mode)) {
                let bits = if mode == guess { cost.price } else { 4 * cost.price };
                if n == 8 {
                    let p = edge.large(mode);
                    let found = 16 * lanes::satd(src, 16, (8, 8), Look { a: &p, b: None, stride: 8 }) + bits;
                    if found < best.0 {
                        (best, pred) = ((found, mode), p);
                    }
                } else {
                    let p = edge.small(mode);
                    let found = 16 * lanes::satd4(src, 16, &p, 4) + bits;
                    if found < best.0 {
                        best = (found, mode);
                        pred[..16].copy_from_slice(&p);
                    }
                }
            }
            sum += best.0;
            if sum >= limit {
                return u32::MAX;
            }
            let levels = &mut trial.luma[32 * (z / 2)..];
            let mut coef = [0i16; 64];
            let out = &mut trial.tile[at..];
            if n == 8 {
                for b in [block, block + 1, block + 4, block + 5] {
                    mb.modes[b] = best.1;
                }
                lanes::forward8(src, 16, &pred, 8, &mut coef);
                if lanes::quantize(&coef, &mut levels[..64], &step.large, step.down) != [false; 2] {
                    trial.coded |= 0x33 << block;
                    lanes::scale(&levels[..64], &mut coef, &step.large);
                    lanes::back8(&coef, &pred, 8, out, TILE);
                } else {
                    (0..8).for_each(|y| out[TILE * y..][..8].copy_from_slice(&pred[8 * y..][..8]));
                }
            } else {
                mb.modes[block] = best.1;
                let mut own = [0i16; 32];
                lanes::forward4::<4>(src, 16, &pred, 4, &mut coef[..32]);
                let filled = lanes::quantize(&coef[..32], &mut own, &step.small, step.down)[0];
                (0..4).for_each(|u| levels[8 * u + z % 2 * 4..][..4].copy_from_slice(&own[8 * u..][..4]));
                if filled {
                    trial.coded |= 1 << block;
                    lanes::scale(&own, &mut coef[..32], &step.small);
                    lanes::back4::<4>(&coef, &pred, 4, out, TILE);
                } else {
                    (0..4).for_each(|y| out[TILE * y..][..4].copy_from_slice(&pred[4 * y..][..4]));
                }
            }
        }
        trial.modes = mb.modes;
        sum
    }

    /// Färgen i intra: ett läge för båda planen.
    fn tint_intra(&mut self, mb: &mut Mb, [left, top]: [bool; 2], cost: &Cost) {
        let mut best = (u32::MAX, 0);
        for mode in 0..4 {
            if intra::large_mode_allowed(mode, true, left, top, left && top) {
                let mut found = cost.price * if mode == 0 { 1 } else { 3 };
                for (tile, src) in self.chroma.iter_mut().zip(&self.colour) {
                    intra::chroma(tile, CHROMA, SMALL, 8, mode, [left; 2], top, 8);
                    found += 16 * lanes::satd(src, 8, (8, 8), Look { a: &tile[CHROMA..], b: None, stride: SMALL });
                }
                best = best.min((found, mode));
            }
        }
        mb.chroma_mode = best.1;
        for (tile, tint) in self.chroma.iter_mut().zip(&mut self.tint) {
            intra::chroma(tile, CHROMA, SMALL, 8, best.1, [left; 2], top, 8);
            (0..8).for_each(|y| tint[8 * y..][..8].copy_from_slice(&tile[CHROMA + SMALL * y..][..8]));
        }
        self.tint(mb, cost.chroma());
    }

    // ----- Resten -----

    /// Kodar färgen ovanpå förutsägelsen i `tint`.
    fn tint(&mut self, mb: &mut Mb, step: &Step) {
        let mut coef = [[0i16; 64]; 2];
        let (mut ac, mut dc) = (0, 0);
        for n in 0..2 {
            let coef = &mut coef[n];
            for pair in 0..2 {
                lanes::forward4::<8>(&self.colour[n][32 * pair..], 8, &self.tint[n][32 * pair..], 8, &mut coef[32 * pair..]);
            }
            let first = [0, 4, 32, 36].map(|at| i32::from(std::mem::take(&mut coef[at])));
            self.rest.chroma_dc[n] = chroma_dc_420(first).map(|v| step.dc(v));
            dc |= u32::from(self.rest.chroma_dc[n] != [0; 4]) << n;
            let mut own = 0;
            for pair in 0..2 {
                let filled = lanes::quantize(&coef[32 * pair..][..32], &mut self.rest.chroma[n][32 * pair..][..32], &step.small, step.down);
                (0..2).filter(|&b| filled[b]).for_each(|b| own |= 1 << (2 * pair + b));
            }
            // Några ensamma ettor syns inte men kostar.
            if own != 0 && !mb.kind.intra() && worth(&self.rest.chroma[n]) < 3 {
                self.rest.chroma[n] = [0; 64];
                own = 0;
            }
            ac |= own << (4 * n);
        }
        mb.cbp |= if ac != 0 { 2 } else { u8::from(dc != 0) } << 4;
        mb.coded |= ac << 16 | dc << CHROMA_DC;
        for n in 0..2 {
            let (tile, tint) = (&mut self.chroma[n][CHROMA..], &self.tint[n]);
            if (ac >> (4 * n) & 15) | (dc >> n & 1) == 0 {
                (0..8).for_each(|y| tile[SMALL * y..][..8].copy_from_slice(&tint[8 * y..][..8]));
                continue;
            }
            let first = chroma_dc_420(self.rest.chroma_dc[n].map(i32::from)).map(|v| step.chroma_dc(v));
            let mut back = [0; 64];
            lanes::scale(&self.rest.chroma[n], &mut back, &step.small);
            [0, 4, 32, 36].into_iter().zip(first).for_each(|(at, v)| back[at] = v);
            for pair in 0..2 {
                lanes::back4::<8>(&back[32 * pair..], &tint[32 * pair..], 8, &mut tile[4 * SMALL * pair..], SMALL);
            }
        }
    }

    /// Kodar luma ovanpå förutsägelsen i `pred`, med den transform som ger
    /// minst att skriva.
    fn luma(&mut self, mb: &mut Mb, step: &Step) {
        let mut large = [0i16; 256];
        let mut small = [0i16; 256];
        let mut coef = [0i16; 64];
        let (mut coded, mut sizes) = ([0u32; 2], [0u32; 2]);
        for part in 0..4 {
            let at = part % 2 * 8 + part / 2 * 128;
            let (src, pred) = (&self.src[at..], &self.pred[at..]);
            let bits = 0x33 << (part % 2 * 2 + part / 2 * 8);
            let levels = &mut large[64 * part..][..64];
            lanes::forward8(src, 16, pred, 16, &mut coef);
            if lanes::quantize(&coef, levels, &step.large, step.down) != [false; 2] {
                let worth = worth(levels);
                if worth < 2 {
                    levels.fill(0);
                } else {
                    coded[1] |= bits;
                    sizes[1] += worth;
                }
            }
            let levels = &mut small[64 * part..][..64];
            let mut own = 0;
            for half in 0..2 {
                lanes::forward4::<8>(&src[64 * half..], 16, &pred[64 * half..], 16, &mut coef);
                let filled = lanes::quantize(&coef[..32], &mut levels[32 * half..][..32], &step.small, step.down);
                (0..2).filter(|&n| filled[n]).for_each(|n| own |= 1 << RASTER[4 * part + 2 * half + n]);
            }
            if own != 0 {
                let worth = worth(levels);
                if worth < 2 {
                    levels.fill(0);
                } else {
                    coded[0] |= own;
                    sizes[0] += worth + 1;
                }
            }
        }
        mb.large = self.high && coded[1] != 0 && (sizes[1] <= sizes[0] || coded[0] == 0);
        let n = usize::from(mb.large);
        // Också för hela blocket ska det vara värt att skriva något.
        if sizes[n] < 4 {
            (coded[n], mb.large) = (0, false);
        }
        mb.coded |= coded[n];
        self.rest.luma = if mb.large { large } else { small };
        for part in 0..4 {
            let at = part % 2 * 8 + part / 2 * 128;
            let bits = 0x33 << (part % 2 * 2 + part / 2 * 8);
            let pred = &self.pred[at..];
            let out = &mut self.tile[LUMA + part % 2 * 8 + part / 2 * 8 * TILE..];
            if mb.coded & bits == 0 {
                (0..8).for_each(|y| out[TILE * y..][..8].copy_from_slice(&pred[16 * y..][..8]));
                continue;
            }
            mb.cbp |= 1 << part;
            let levels = &self.rest.luma[64 * part..][..64];
            if mb.large {
                lanes::scale(levels, &mut coef, &step.large);
                lanes::back8(&coef, pred, 16, out, TILE);
            } else {
                lanes::scale(levels, &mut coef, &step.small);
                (0..2).for_each(|half| lanes::back4::<8>(&coef[32 * half..], &pred[64 * half..], 16, &mut out[4 * TILE * half..], TILE));
            }
        }
    }

    // ----- Från andra bilder -----

    fn inter(&mut self, job: &Job, place: (usize, usize), near: &Near, cost: &Cost) -> Mb {
        let around = Around::new(0, near.all);
        // Liknar blocket grannarna så väl att inget behöver skrivas?
        let skip = around.skip();
        let mut mb = Mb::new(Kind::Inter, cost.qp);
        (mb.refs[0], mb.mv[0]) = ([0; 4], [skip; 4]);
        let src = self.src;
        let (search, starts) = search(job, 0, place, &src, &around, cost);
        let skip_cost = if search.allows(skip) { lanes::satd(&src, 16, (16, 16), search.source.luma(search.at, skip)) } else { u32::MAX };
        if skip_cost < 24 * cost.price {
            self.fetch(job, search.at, &mb);
            self.finish(&mut mb, cost);
            if mb.cbp == 0 {
                mb.kind = Kind::Skip;
                return mb;
            }
            (mb.cbp, mb.coded, mb.large) = (0, 0, false);
        }

        let mut one = search.best(&starts, 16, [2, 2]);
        if skip_cost != u32::MAX && 16 * skip_cost + cost.price < one.0 {
            one = (16 * skip_cost + cost.price, skip);
        }
        let mut best = one.0;
        mb.mv[0] = [one.1; 4];
        // Delningen är bara värd att prova när något är kvar.
        if best > 16 * 20 * cost.price {
            let mut around = around;
            let mut four = [(0, [0; 2]); 4];
            let mut sum = 9 * cost.price;
            for part in 0..4 {
                let guess = around.guess(Shape::Four, part);
                four[part] = search.part(part, (8, 8), guess, job).best(&[one.1, guess, four[part.saturating_sub(1)].1], 4, [1, 1]);
                around.set(part, 0, four[part].1);
                sum += four[part].0;
            }
            if sum < best {
                (best, mb.shape, mb.mv[0]) = (sum, Shape::Four, four.map(|f| f.1));
            }
            // Två hälfter, om rutorna antyder det.
            for (shape, parts, size) in [(Shape::Rows, [0, 2], (16, 8)), (Shape::Columns, [0, 1], (8, 16))] {
                let beside = if shape == Shape::Rows { 1 } else { 2 };
                let near = |a: Mv, b: Mv| (a[0] - b[0]).unsigned_abs() + (a[1] - b[1]).unsigned_abs() < 8;
                if !parts.iter().all(|&p| near(four[p].1, four[p + beside].1)) {
                    continue;
                }
                let mut sum = 3 * cost.price;
                let mut mvs = [[0; 2]; 4];
                for part in parts {
                    let guess = around.guess(shape, part);
                    let half = search.part(part, size, guess, job).best(&[four[part].1, four[part + beside].1, one.1], 4, [1, 1]);
                    sum += half.0;
                    for p in [part, part + beside] {
                        mvs[p] = half.1;
                        around.set(p, 0, half.1);
                    }
                }
                if sum < best {
                    (best, mb.shape, mb.mv[0]) = (sum, shape, mvs);
                }
            }
        }
        if best > 16 * 16 * cost.price {
            let mut other = Mb::new(Kind::Whole, cost.qp);
            if self.intra(&mut other, near, cost, best) {
                return other;
            }
        }
        self.deltas(&mb, near);
        self.fetch(job, search.at, &mb);
        self.finish(&mut mb, cost);
        if mb.cbp == 0 && mb.shape == Shape::One && mb.mv[0][0] == skip {
            mb.kind = Kind::Skip;
        }
        mb
    }

    /// Ett block i en B-bild: från bilden före, den efter eller båda.
    fn between(&mut self, job: &Job, place: (usize, usize), near: &Near, cost: &Cost) -> Mb {
        let mut arounds = [0, 1].map(|list| Around::new(list, near.all));
        let src = self.src;
        let [(before, starts), (after, others)] = [0, 1].map(|list| search(job, list, place, &src, &arounds[list], cost));
        let at = before.at;
        let mut mb = Mb::new(Kind::Inter, cost.qp);

        // Rörelsen som följer av grannarna kostar inget att skriva.
        let direct = direct(&arounds, job.later.map(|later| &later[place.1 * job.width + place.0]));
        let allowed = [&before, &after].iter().zip(&direct).all(|(search, (used, mvs))| *used < 0 || mvs.iter().all(|&mv| search.allows(mv)));
        // Mer än något block kan kosta, men så att summan ryms.
        let mut costs = [1 << 24; 4];
        if allowed {
            mb.direct = 15;
            (mb.refs, mb.mv) = (direct.map(|d| [d.0; 4]), direct.map(|d| d.1));
            self.fetch(job, at, &mb);
            costs = [0, 8, 128, 136].map(|at| lanes::satd(&src[at..], 16, (8, 8), Look { a: &self.pred[at..], b: None, stride: 16 }));
            if costs.iter().sum::<u32>() < 24 * cost.price {
                self.finish(&mut mb, cost);
                if mb.cbp == 0 {
                    mb.kind = Kind::Skip;
                    return mb;
                }
                (mb.cbp, mb.coded, mb.large) = (0, 0, false);
            }
        }
        let mut best = 16 * costs.iter().sum::<u32>() + 2 * cost.price;

        let found = [before.best(&starts, 16, [2, 2]), after.best(&others, 16, [2, 2])];
        let (one, used) = self.pick([&before, &after], found, cost);
        if one < best {
            best = one;
            take(&mut mb, &[0, 1, 2, 3], used, found);
        }
        if best > 16 * 20 * cost.price {
            let mut four = Mb { shape: Shape::Four, ..Mb::new(Kind::Inter, cost.qp) };
            let mut sum = 7 * cost.price;
            for part in 0..4 {
                let guesses = [0, 1].map(|list| arounds[list].guess(Shape::Four, part));
                let parts = [before.part(part, (8, 8), guesses[0], job), after.part(part, (8, 8), guesses[1], job)];
                let own = [0, 1].map(|list| parts[list].best(&[found[list].1, guesses[list]], 2, [1, 1]));
                let (one, used) = self.pick([&parts[0], &parts[1]], own, cost);
                let free = 16 * costs[part] + cost.price;
                if free <= one {
                    four.direct |= 1 << part;
                    (0..2).for_each(|list| (four.refs[list][part], four.mv[list][part]) = (direct[list].0, direct[list].1[part]));
                } else {
                    take(&mut four, &[part], used, own);
                }
                sum += one.min(free);
                (0..2).for_each(|list| arounds[list].set(part, four.refs[list][part], four.mv[list][part]));
            }
            if sum < best && four.direct != 15 {
                (best, mb) = (sum, four);
            }
        }
        if best > 16 * 16 * cost.price {
            let mut other = Mb::new(Kind::Whole, cost.qp);
            if self.intra(&mut other, near, cost, best) {
                return other;
            }
        }
        self.deltas(&mb, near);
        self.fetch(job, at, &mb);
        self.finish(&mut mb, cost);
        if mb.cbp == 0 && mb.direct == 15 {
            mb.kind = Kind::Skip;
        }
        mb
    }

    /// Billigast av bilden före, den efter och medel av dem. Svaret är
    /// kostnaden, och vilka som används.
    fn pick(&mut self, searches: [&Search; 2], found: [Found; 2], cost: &Cost) -> (u32, [bool; 2]) {
        let size = searches[0].size;
        for (list, search) in searches.into_iter().enumerate() {
            lanes::blend(&mut self.both[list].0, 16, size, search.source.luma(search.at, found[list].1));
        }
        let satd = lanes::satd(searches[0].src, 16, size, Look { a: &self.both[0].0, b: Some(&self.both[1].0), stride: 16 });
        let both = 16 * satd + searches[0].price(found[0].1) + searches[1].price(found[1].1) + 5 * cost.price;
        let single = [found[0].0 + 3 * cost.price, found[1].0 + 3 * cost.price];
        if both < single[0].min(single[1]) {
            (both, [true; 2])
        } else {
            (single[0].min(single[1]), [single[0] <= single[1], single[0] > single[1]])
        }
    }

    /// Rörelsens skillnad mot den som grannarna tyder på, som skrivs.
    fn deltas(&mut self, mb: &Mb, near: &Near) {
        self.rest.delta = [[[0; 2]; 4]; 2];
        let (parts, beside): (&[usize], &[usize]) = match mb.shape {
            Shape::One => return if mb.direct == 0 { self.delta(mb, near, &[0], &[]) },
            Shape::Rows => (&[0, 2], &[1]),
            Shape::Columns => (&[0, 1], &[2]),
            Shape::Four => (&[0, 1, 2, 3], &[]),
        };
        self.delta(mb, near, parts, beside);
    }

    fn delta(&mut self, mb: &Mb, near: &Near, parts: &[usize], beside: &[usize]) {
        for list in 0..2 {
            let mut around = Around::new(list, near.all);
            for &part in parts {
                let (used, mv) = (mb.refs[list][part], mb.mv[list][part]);
                if used == 0 && mb.direct >> part & 1 == 0 {
                    let guess = around.guess(mb.shape, part);
                    self.rest.delta[list][part] = [0, 1].map(|i| mv[i] - guess[i]);
                }
                around.set(part, used, mv);
                beside.iter().for_each(|by| around.set(part + by, used, mv));
            }
        }
    }

    /// Hämtar förutsägelsen till `pred` och `tint`.
    fn fetch(&mut self, job: &Job, at: (usize, usize), mb: &Mb) {
        let whole = mb.mv.iter().all(|mv| *mv == [mv[0]; 4]) && mb.refs.iter().all(|used| *used == [used[0]; 4]);
        for part in 0..if whole { 1 } else { 4 } {
            let (x, y, size) = if whole { (0, 0, 16) } else { (part % 2 * 8, part / 2 * 8, 8) };
            let half = size / 2;
            let (own, tint) = (16 * y + x, 4 * y + x / 2);
            let two = mb.refs[0][part] == 0 && mb.refs[1][part] == 0;
            for list in (0..2).filter(|&list| mb.refs[list][part] == 0) {
                let source = job.source(list);
                let mv = mb.mv[list][part];
                let (pred, tints) = if two { (&mut self.both[list].0, &mut self.both[list].1) } else { (&mut self.pred, &mut self.tint) };
                lanes::blend(&mut pred[own..], 16, (size, size), source.luma((at.0 + x, at.1 + y), mv));
                let plane = &source.reference.chroma[0];
                let from = plane.at(((at.0 + x) / 2) as isize + isize::from(mv[0] >> 3), ((at.1 + y) / 2) as isize + isize::from(mv[1] >> 3));
                let frac = ((mv[0] & 7) as usize, (mv[1] & 7) as usize);
                for (out, src) in tints.iter_mut().zip(source.chroma) {
                    inter::chroma_one(&mut out[tint..], 8, src, from, plane.stride, (half, half), frac);
                }
            }
            if two {
                let [a, b] = &self.both;
                lanes::blend(&mut self.pred[own..], 16, (size, size), Look { a: &a.0[own..], b: Some(&b.0[own..]), stride: 16 });
                for (out, (a, b)) in self.tint.iter_mut().zip(a.1.iter().zip(&b.1)) {
                    for row in (tint..tint + 8 * half).step_by(8) {
                        for ((out, a), b) in out[row..row + half].iter_mut().zip(&a[row..]).zip(&b[row..]) {
                            *out = ((u16::from(*a) + u16::from(*b) + 1) >> 1) as u8;
                        }
                    }
                }
            }
        }
    }

    /// Lägger resten ovanpå förutsägelsen.
    fn finish(&mut self, mb: &mut Mb, cost: &Cost) {
        self.luma(mb, cost.luma());
        self.tint(mb, cost.chroma());
    }
}

/// Sökandet efter hela blocket i en av bilderna, och var det kan börja.
fn search<'a>(job: &'a Job, list: usize, (x, y): (usize, usize), src: &'a [u8], around: &Around, cost: &Cost) -> (Search<'a>, [Mv; 6]) {
    let guess = around.guess(Shape::One, 0);
    let [a, b, c] = around.starts();
    let search = Search::new(src, job.source(list), (16 * x, 16 * y), (16, 16), guess, cost.price, job);
    (search, [guess, [0; 2], a, b, c, job.hints[list][y * job.width + x]])
}

/// Skriver in rörelsen för några rutor, från de bilder som används.
fn take(mb: &mut Mb, parts: &[usize], used: [bool; 2], found: [Found; 2]) {
    for (list, used) in used.into_iter().enumerate() {
        for &part in parts {
            (mb.refs[list][part], mb.mv[list][part]) = if used { (0, found[list].1) } else { (-1, [0; 2]) };
        }
    }
    mb.direct &= !parts.iter().fold(0, |all, part| all | 1 << part);
}

/// Rörelsen som en B-bild får av grannarna (8.4.1.2.2): för varje lista om
/// den används, och rörelsen i varje ruta. `later` är blocket på samma plats
/// i bilden efter.
fn direct(arounds: &[Around; 2], later: Option<&Mb>) -> [(i8, [Mv; 4]); 2] {
    let used = [0, 1].map(|list| arounds[list].used());
    if used == [false; 2] {
        return [(0, [[0; 2]; 4]); 2];
    }
    // Det som står still i bilden efter antas stå still här.
    let still = |part: usize| later.is_some_and(|mb| mb.refs[0][part] == 0 && mb.mv[0][part].iter().all(|v| (-1..=1).contains(v)));
    [0, 1].map(|list| {
        if !used[list] {
            return (-1, [[0; 2]; 4]);
        }
        let mv = arounds[list].guess(Shape::One, 0);
        (0, std::array::from_fn(|part| if still(part) { [0; 2] } else { mv }))
    })
}

/// Ungefär vad nivåerna är värda att skriva: ensamma ettor lite, större tal
/// mer.
fn worth(levels: &[i16]) -> u32 {
    let (mut count, mut size) = (0u16, 0u16);
    for &level in levels {
        count += u16::from(level != 0);
        size += level.unsigned_abs().min(1000);
    }
    u32::from(if size == count { count + count * 3 / 4 } else { size + count * 3 / 2 })
}
