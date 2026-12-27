//! Rörelsen, från bilden före eller efter rakt till bilden som avkodas.
use super::slice::Vector;
use crate::video::lanes::{Bytes, Lanes, Simple, Way, Wide, Work};

/// En bild att hämta ur. Färgplanen har halva bredden och höjden.
#[derive(Clone, Copy)]
pub struct Source {
    pub planes: [*const u8; 3],
    /// Ljusplanets bredd, som också är steget mellan raderna, och höjd.
    pub size: (usize, usize),
}

/// Var ett block ligger. Lodrätt i den valda bildens rader.
#[derive(Clone, Copy)]
pub struct Area {
    /// None för hela bilden, annars undre halvbilden om sant.
    pub field: Option<bool>,
    /// Övre vänstra hörnet i ljusplanet.
    pub at: (usize, usize),
    /// Rader i ljusplanet, 16 eller 8.
    pub height: usize,
}

/// Var ett block läggs, i varje plan, och stegen mellan raderna i ljusplanet.
#[derive(Clone, Copy)]
pub struct Target {
    pub planes: [*mut u8; 3],
    pub step: usize,
}

/// Ett block att hämta. Den som gör arbetet lovar det som står i `all`.
pub struct Fetch<'a> {
    pub from: &'a Source,
    pub area: &'a Area,
    pub vector: Vector,
    /// Medelvärdet med det som redan ligger där.
    pub average: bool,
    pub to: &'a Target,
}

impl Work for Fetch<'_> {
    type Out = ();
    fn plain(self) {
        // SAFETY: lovat av den som gör arbetet.
        unsafe { all::<Simple>(self) }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: som ovan.
        unsafe { all::<Wide<V, H>>(self) }
    }
}

/// # Safety
/// Planen i `from` ska gå att läsa och ha de storlekar som `size` säger, och
/// `to` ska gå att skriva: 16 punkter i `height` rader, och 8 i hälften så
/// många i färgen. Det som skrivs får inte vara det som läses.
#[inline(always)]
unsafe fn all<W: Way>(Fetch { from, area: b, vector: v, average, to }: Fetch) {
    let (stride, rows) = from.size;
    let (start, step, rows) = match b.field {
        None => (0, stride, rows),
        Some(bottom) => (if bottom { stride } else { 0 }, stride * 2, rows / 2),
    };
    let (left, top) = (b.at.0 as i32 + (v[0] >> 1), b.at.1 as i32 + (v[1] >> 1));
    let half = [v[0] & 1 != 0, v[1] & 1 != 0];
    // Färgen har halva upplösningen, och vektorn avrundas mot noll.
    let slow = [v[0] / 2, v[1] / 2];
    let (left_c, top_c) = ((b.at.0 / 2) as i32 + (slow[0] >> 1), (b.at.1 / 2) as i32 + (slow[1] >> 1));
    let half_c = [slow[0] & 1 != 0, slow[1] & 1 != 0];
    let fits = |at: i32, size: usize, half: bool, most: usize| at >= 0 && at as usize + size + usize::from(half) <= most;
    // Ryms ljuset gör färgen det också: den rör sig hälften så långt eller
    // mindre, i ett plan som är hälften så stort.
    if fits(left, 16, half[0], stride) && fits(top, b.height, half[1], rows) {
        debug_assert!(fits(left_c, 8, half_c[0], stride / 2) && fits(top_c, b.height / 2, half_c[1], rows / 2));
        // SAFETY: hela blocken ligger i planen, enligt ovan, och resten är
        // lovat av den som anropar.
        unsafe {
            let luma = from.planes[0].add(start + top as usize * step + left as usize);
            W::go(Luma(Block { from: luma, step, to: to.planes[0], to_step: to.step, height: b.height, half, average }));
            let at = (start + top_c as usize * step) / 2 + left_c as usize;
            W::go(Chroma {
                from: [from.planes[1].add(at), from.planes[2].add(at)],
                to: [to.planes[1], to.planes[2]],
                steps: (step / 2, to.step / 2),
                height: b.height / 2,
                half: half_c,
                average,
            });
        }
        return;
    }
    // SAFETY: lovat av den som anropar.
    unsafe {
        for plane in 0..3 {
            let small = usize::from(plane > 0);
            let (at, half) = if small == 0 { ((left, top), half) } else { ((left_c, top_c), half_c) };
            outside::<W>(
                from.planes[plane].add(start >> small), (stride >> small, rows >> small, step >> small), at,
                Block { from: std::ptr::null(), step: 17, to: to.planes[plane], to_step: to.step >> small, height: b.height >> small, half, average },
                small == 1,
            );
        }
    }
}

/// Utanför bilden upprepas kanten. `size` är bredden, raderna och steget.
///
/// # Safety
/// Som i `all`, för ett av planen.
#[cold]
#[inline(never)]
unsafe fn outside<W: Way>(plane: *const u8, size: (usize, usize, usize), at: (i32, i32), block: Block, narrow: bool) {
    let mut area = [0u8; 17 * 17];
    for (y, line) in area.chunks_exact_mut(17).enumerate().take(block.height + 1) {
        let row = (at.1 + y as i32).clamp(0, size.1 as i32 - 1) as usize * size.2;
        for (x, dot) in line.iter_mut().enumerate() {
            // SAFETY: raden och punkten är kapade till planet.
            *dot = unsafe { *plane.add(row + (at.0 + x as i32).clamp(0, size.0 as i32 - 1) as usize) };
        }
    }
    let block = Block { from: area.as_ptr(), ..block };
    // SAFETY: 17 punkter finns i 17 rader, och resten är lovat.
    unsafe { if narrow { W::call(Narrow(block)) } else { W::call(Luma(block)) } }
}

/// Bildpunkter mitt emellan andra, åt sidan och neråt var för sig. En rad och
/// en kolumn extra läses där `half` säger det.
#[derive(Clone, Copy)]
struct Block {
    from: *const u8,
    step: usize,
    to: *mut u8,
    to_step: usize,
    height: usize,
    half: [bool; 2],
    /// Medelvärdet med det som redan ligger där.
    average: bool,
}

/// Sexton punkter.
struct Luma(Block);
/// Åtta punkter.
struct Narrow(Block);

/// Åtta punkter ur båda färgplanen.
struct Chroma {
    from: [*const u8; 2],
    to: [*mut u8; 2],
    steps: (usize, usize),
    height: usize,
    half: [bool; 2],
    average: bool,
}

impl Block {
    /// # Safety
    /// Alla rader ska gå att läsa och skriva, `width` punkter.
    unsafe fn plain(self, width: usize) {
        let (right, down) = (usize::from(self.half[0]), if self.half[1] { self.step } else { 0 });
        for y in 0..self.height {
            for x in 0..width {
                // SAFETY: lovat av den som anropar.
                unsafe {
                    let from = self.from.add(y * self.step + x);
                    let [a, b, c, d] = [0, right, down, right + down].map(|at| u16::from(*from.add(at)));
                    // Med bara ett halvt steg finns varje punkt två gånger.
                    let new = (a + b + c + d + 2) >> 2;
                    let to = self.to.add(y * self.to_step + x);
                    *to = if self.average { (u16::from(*to) + new + 1) >> 1 } else { new } as u8;
                }
            }
        }
    }

    /// # Safety
    /// Alla rader ska gå att läsa och skriva: 8 punkter om `HALF`, annars 16.
    #[inline(always)]
    unsafe fn wide<B: Bytes, const HALF: bool>(self) {
        // SAFETY: lovat av den som anropar.
        unsafe {
            match (self.half, self.average) {
                ([false, false], false) => self.lines::<B, HALF, false, false, false>(),
                ([true, false], false) => self.lines::<B, HALF, true, false, false>(),
                ([false, true], false) => self.lines::<B, HALF, false, true, false>(),
                ([true, true], false) => self.lines::<B, HALF, true, true, false>(),
                ([false, false], true) => self.lines::<B, HALF, false, false, true>(),
                ([true, false], true) => self.lines::<B, HALF, true, false, true>(),
                ([false, true], true) => self.lines::<B, HALF, false, true, true>(),
                ([true, true], true) => self.lines::<B, HALF, true, true, true>(),
            }
        }
    }

    /// # Safety
    /// Som `wide`.
    #[inline(always)]
    unsafe fn lines<B: Bytes, const HALF: bool, const RIGHT: bool, const DOWN: bool, const AVERAGE: bool>(self) {
        // SAFETY i hela metoden: lovat av den som anropar.
        let read = |at: *const u8| unsafe { B::read::<HALF>(at) };
        // Medelvärdet åt sidan, och var det avrundades uppåt.
        let across = |at: *const u8| {
            let (a, b) = (read(at), read(at.wrapping_add(1)));
            (a.mean(b), a.differ(b))
        };
        let (mut from, mut to) = (self.from, self.to);
        let mut above = match (DOWN, RIGHT) {
            (false, _) => (B::all(0), B::all(0)),
            (true, false) => (read(from), B::all(0)),
            (true, true) => across(from),
        };
        let one = B::all(1);
        let mut line = || {
            let below = from.wrapping_add(self.step);
            let new = match (RIGHT, DOWN) {
                (false, false) => read(from),
                (true, false) => read(from).mean(read(from.wrapping_add(1))),
                (false, true) => {
                    let next = read(below);
                    let new = above.0.mean(next);
                    above.0 = next;
                    new
                }
                (true, true) => {
                    // Medelvärden av två avrundar uppåt, och ger ett för mycket
                    // när det första steget avrundade och det andra också.
                    let next = across(below);
                    let new = above.0.mean(next.0).minus(above.1.or(next.1).and(above.0.differ(next.0)).and(one));
                    above = next;
                    new
                }
            };
            // SAFETY: som ovan.
            unsafe { (if AVERAGE { B::read::<HALF>(to).mean(new) } else { new }).write::<HALF>(to) };
            from = below;
            to = to.wrapping_add(self.to_step);
        };
        // Fyra rader i taget: slut på en kort slinga är svårt att gissa.
        for _ in 0..self.height / 4 {
            line();
            line();
            line();
            line();
        }
    }
}

// SAFETY för alla: den som gör ett arbete lovar att raderna finns, se `all`.
impl Work for Luma {
    type Out = ();
    fn plain(self) {
        unsafe { self.0.plain(16) }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        unsafe { self.0.wide::<V::Bytes, false>() }
    }
}

impl Work for Narrow {
    type Out = ();
    fn plain(self) {
        unsafe { self.0.plain(8) }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        unsafe { self.0.wide::<V::Bytes, true>() }
    }
}

impl Chroma {
    #[inline(always)]
    fn block(&self, i: usize) -> Block {
        let (&Self { height, half, average, .. }, (step, to_step)) = (self, self.steps);
        Block { from: self.from[i], step, to: self.to[i], to_step, height, half, average }
    }
}

impl Work for Chroma {
    type Out = ();
    fn plain(self) {
        unsafe { (0..2).for_each(|i| self.block(i).plain(8)) }
    }
    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        unsafe {
            self.block(0).wide::<V::Bytes, true>();
            self.block(1).wide::<V::Bytes, true>();
        }
    }
}

#[cfg(test)]
mod prov {
    use super::*;
    use crate::video::lanes::Path;

    /// Alla vektorer i en liten bild, också långt utanför, mot formeln.
    #[test]
    fn alla_vektorer_ger_formelns_punkter() {
        let mut state = 0x1234_5678_9abc_def1u64;
        let mut dot = || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            // Mest låga tal och ytterlägen, där avrundningen syns.
            [state as u8, state as u8 & 3, 255 - (state as u8 & 3), 0][state as usize >> 20 & 3]
        };
        let (width, rows) = (48, 32);
        // Precis så mycket minne som behövs.
        let planes: [Box<[u8]>; 3] = [width * rows, width * rows / 4, width * rows / 4].map(|n| (0..n).map(|_| dot()).collect());
        let source = Source { planes: [0, 1, 2].map(|i| planes[i].as_ptr()), size: (width, rows) };
        let before: Vec<Vec<u8>> = [16 * 16, 64, 64].map(|n| (0..n).map(|_| dot()).collect()).into();
        for v in (-80..80).flat_map(|x| (-90..90).map(move |y| [x, y])) {
            let average = (v[0] ^ v[1]) & 4 != 0;
            for (field, at, height) in [(None, (16, 16), 16), (Some(false), (0, 0), 8), (Some(true), (32, 8), 8)] {
                let area = Area { field, at, height };
                for path in Path::all() {
                    let mut out = before.clone();
                    let to = [0, 1, 2].map(|i| out[i].as_mut_ptr());
                    path.run(Fetch { from: &source, area: &area, vector: v, average, to: &Target { planes: to, step: 16 } });
                    for (i, (out, before)) in out.iter().zip(&before).enumerate() {
                        let (size, v) = if i == 0 { (16, v) } else { (8, [v[0] / 2, v[1] / 2]) };
                        let (scale, height) = (16 / size, height * size / 16);
                        let (width, rows) = (width / scale, rows / scale);
                        let from = |x: i32, y: i32| {
                            let x = x.clamp(0, width as i32 - 1) as usize;
                            let y = match field {
                                None => y.clamp(0, rows as i32 - 1) as usize,
                                Some(bottom) => y.clamp(0, rows as i32 / 2 - 1) as usize * 2 + usize::from(bottom),
                            };
                            u32::from(planes[i][y * width + x])
                        };
                        for (n, (&got, &old)) in out.iter().zip(before).enumerate() {
                            let (x, y) = ((n % size) as i32, (n / size) as i32);
                            let (sx, sy) = ((at.0 / scale) as i32 * 2 + 2 * x + v[0], (at.1 / scale) as i32 * 2 + 2 * y + v[1]);
                            let sum: u32 = [(0, 0), (1, 0), (0, 1), (1, 1)].map(|(a, b)| from((sx + a) >> 1, (sy + b) >> 1)).iter().sum();
                            let new = (sum + 2) >> 2;
                            let new = if average { (u32::from(old) + new + 1) >> 1 } else { new };
                            let wanted = if y < height as i32 { new } else { old.into() };
                            assert_eq!(u32::from(got), wanted, "{path:?} {v:?} {field:?} plan {i} {x},{y}");
                        }
                    }
                }
            }
        }
    }
}
