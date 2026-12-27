//! Punkter hämtade ur en annan bild (8.5.2.3 och 8.5.2.4).
use super::frame::{Pixel, Raw};
use super::tables::SUBPEL_FILTERS;

/// Ett block att hämta.
#[derive(Clone, Copy)]
pub struct Fetch {
    pub wide: usize,
    pub high: usize,
    pub filter: u8,
    /// Läget mellan punkterna, i sextondelar.
    pub fx: usize,
    pub fy: usize,
    /// Medelvärdet med det som redan står där.
    pub average: bool,
    pub max: i32,
}

pub const TEMP: usize = 64;

/// Filtren i VP8, som bara har åttondelar: `BilinearFilters` är redan ett
/// av de i VP9, och `filters` är det här (RFC 6386, avsnitt 18.3).
pub const TWO_TAPS: u8 = 3;
pub const SIX_TAPS: u8 = 4;
static SIX: [[i16; 8]; 16] = {
    let taps = [
        [0, 0, 128, 0, 0, 0],
        [0, -6, 123, 12, -1, 0],
        [2, -11, 108, 36, -8, 1],
        [0, -9, 93, 50, -6, 0],
        [3, -16, 77, 77, -16, 3],
        [0, -6, 50, 93, -9, 0],
        [1, -8, 36, 108, -11, 2],
        [0, -1, 12, 123, -6, 0],
    ];
    let mut all = [[0; 8]; 16];
    let mut i = 0;
    while i < 48 {
        all[i / 6 * 2][i % 6 + 1] = taps[i / 6][i % 6];
        i += 1;
    }
    all
};

#[inline(always)]
pub fn filters(filter: u8) -> &'static [[i16; 8]; 16] {
    SUBPEL_FILTERS.get(usize::from(filter)).unwrap_or(&SIX)
}

/// Samma filter med en byte per tapp: ingen är större än 127, utom 128 i
/// läge 0, som aldrig räknas.
#[cfg(target_arch = "x86_64")]
pub static BYTE_FILTERS: [[[i8; 8]; 16]; 5] = {
    let mut all = [[[0; 8]; 16]; 5];
    let mut i = 0;
    while i < 5 * 16 * 8 {
        let (filter, part, tap) = (i / 128, i / 8 % 16, i % 8);
        let value = if filter < 4 { SUBPEL_FILTERS[filter][part][tap] } else { SIX[part][tap] };
        assert!(value >= -128 && value < 128 || part == 0);
        all[filter][part][tap] = value as i8;
        i += 1;
    }
    all
};

#[inline(always)]
fn tap8<P: Pixel>(filter: &[i16; 8], max: i32, at: impl Fn(usize) -> P) -> i32 {
    let mut sum = 64;
    for (i, &tap) in filter.iter().enumerate() {
        sum += i32::from(tap) * at(i).to_i32();
    }
    (sum >> 7).clamp(0, max)
}

/// Åtta punkter i rad, först vågrätt och sedan lodrätt.
///
/// # Safety
/// `from` och `to` ska rymma blocket, och `from` också tre punkter före
/// och fyra efter i den led som har ett läge mellan punkterna.
#[inline(always)]
pub unsafe fn fetch<P: Pixel>(f: Fetch, from: *const P, from_stride: usize, to: *mut P, to_stride: usize) {
    let filters = filters(f.filter);
    let (wide, high) = (f.wide.min(TEMP), f.high.min(TEMP));
    let mut temp = [P::default(); TEMP * (TEMP + 7)];
    let (mut source, mut stride) = (from, from_stride);
    if f.fx != 0 {
        let filter = &filters[f.fx & 15];
        let (before, extra) = if f.fy != 0 { (3, 7) } else { (0, 0) };
        for y in 0..high + extra {
            // SAFETY: lovat av den som anropar.
            let row = unsafe { std::slice::from_raw_parts(from.offset((y as isize - before) * from_stride as isize - 3), wide + 7) };
            for (x, p) in temp[y * TEMP..y * TEMP + wide].iter_mut().enumerate() {
                *p = P::from_i32(tap8(filter, f.max, |i| row[x + i]));
            }
        }
        source = temp[before as usize * TEMP..].as_ptr();
        stride = TEMP;
    }
    let filter = &filters[f.fy & 15];
    for y in 0..high {
        // SAFETY: lovat av den som anropar, eller inom `temp`.
        let (row, out) = unsafe {
            let first = if f.fy != 0 { source.offset((y as isize - 3) * stride as isize) } else { source.add(y * stride) };
            (first, std::slice::from_raw_parts_mut(to.add(y * to_stride), wide))
        };
        for (x, p) in out.iter_mut().enumerate() {
            // SAFETY: som ovan.
            let value = unsafe {
                if f.fy != 0 { tap8(filter, f.max, |i| *row.add(i * stride + x)) } else { (*row.add(x)).to_i32() }
            };
            *p = P::from_i32(if f.average { (p.to_i32() + value + 1) >> 1 } else { value });
        }
    }
}

/// Stommen i en snabbare `fetch`: `run` räknar `COUNT` punkter med åtta
/// steg om `step` mellan varje, eller medelvärdet med det som redan är där.
/// Fyra punkter breda block räknas i en egen yta.
///
/// Ett makro, så att räkningen hamnar i den anropande funktionen och får dess
/// SIMD-stöd: en vanlig funktion utan stödet kan inte få `run` infogad.
///
/// # Safety
/// Som `fetch`, och `count` punkter förbi slutet av varje rad i `from`.
macro_rules! two_steps {
    ($pixel:ty, $f:expr, $from:expr, $from_stride:expr, $to:expr, $to_stride:expr, $count:expr, $run:expr) => {{
        use $crate::video::vp9::{frame::Pixel, motion::{TEMP, step}};
        let (f, from, from_stride, count): (Fetch, *const $pixel, usize, usize) = ($f, $from, $from_stride, $count);
        let run = step::<$pixel, _>($run);
        let (out, out_stride): (*mut $pixel, usize) = ($to, $to_stride);
        let filters = $crate::video::vp9::motion::filters(f.filter);
        let (asked, high) = (f.wide.min(TEMP), f.high.min(TEMP));
        // Smalare än ett register: räkna till en egen yta och kopiera.
        let mut small = [const { std::mem::MaybeUninit::<$pixel>::uninit() }; TEMP * 32];
        let narrow = asked < count;
        let (wide, to, to_stride) = if narrow { (count, small.as_mut_ptr().cast(), 32) } else { (asked, out, out_stride) };
        if narrow && f.average {
            small.fill(std::mem::MaybeUninit::zeroed());
            for y in 0..high {
                std::ptr::copy_nonoverlapping(out.add(y * out_stride), to.add(y * to_stride), asked);
            }
        }
        let pass = |filter: &[i16; 8], average: bool, from: *const $pixel, stride: usize, step: usize, to: *mut $pixel, to_stride: usize, high: usize| {
            for y in 0..high {
                for x in (0..wide).step_by(count) {
                    run(filter, average, from.add(y * stride + x), step, to.add(y * to_stride + x));
                }
            }
        };
        let (row, column) = (&filters[f.fx & 15], &filters[f.fy & 15]);
        match (f.fx, f.fy) {
            (0, 0) => {
                for y in 0..high {
                    let (from, to) = (from.add(y * from_stride), to.add(y * to_stride));
                    if f.average {
                        for x in 0..wide {
                            let (a, b) = ((*from.add(x)).to_i32(), (*to.add(x)).to_i32());
                            to.add(x).write(<$pixel>::from_i32((a + b + 1) >> 1));
                        }
                    } else {
                        std::ptr::copy_nonoverlapping(from, to, wide);
                    }
                }
            }
            (_, 0) => pass(row, f.average, from.sub(3), from_stride, 1, to, to_stride, high),
            (0, _) => pass(column, f.average, from.sub(3 * from_stride), from_stride, from_stride, to, to_stride, high),
            _ => {
                let mut temp = [const { std::mem::MaybeUninit::<$pixel>::uninit() }; TEMP * (TEMP + 7)];
                let temp: *mut $pixel = temp.as_mut_ptr().cast();
                pass(row, false, from.sub(3 * from_stride + 3), from_stride, 1, temp, TEMP, high + 7);
                pass(column, f.average, temp, TEMP, TEMP, to, to_stride, high);
            }
        }
        if narrow {
            for y in 0..high {
                std::ptr::copy_nonoverlapping(to.add(y * to_stride), out.add(y * out_stride), asked);
            }
        }
    }};
}
pub(super) use two_steps;

/// Säger åt kompilatorn vad ett steg i `two_steps` tar emot.
#[inline(always)]
pub fn step<P, F: Fn(&[i16; 8], bool, *const P, usize, *mut P)>(run: F) -> F {
    run
}

/// Kopierar ett område ur en bild, där det utanför är närmaste punkt.
pub fn surround<P: Pixel>(plane: &Raw<P>, x: isize, y: isize, wide: usize, high: usize, out: &mut [P], stride: usize) {
    let (last_x, last_y) = (plane.width as isize - 1, plane.height as isize - 1);
    // Punkterna som finns på varje rad.
    let inside = (x.max(0).min(last_x + 1), (x + wide as isize).max(0).min(last_x + 1));
    for (i, line) in out.chunks_mut(stride).take(high).enumerate() {
        let row = (y + i as isize).clamp(0, last_y);
        // SAFETY: raden är inom bilden.
        let from = unsafe { std::slice::from_raw_parts(plane.data.offset(row * plane.stride as isize), plane.width) };
        let line = &mut line[..wide];
        if inside.0 >= inside.1 {
            line.fill(from[if x < 0 { 0 } else { last_x as usize }]);
            continue;
        }
        let (left, count) = ((inside.0 - x) as usize, (inside.1 - inside.0) as usize);
        line[..left].fill(from[0]);
        line[left..left + count].copy_from_slice(&from[inside.0 as usize..inside.1 as usize]);
        line[left + count..].fill(from[last_x as usize]);
    }
}

/// Så många punkter flyttas åt gången i `surround_block`.
const STEP: usize = 16;

/// Som `surround`, för ett block med högst `STRIDE - 7` punkter på raden.
/// Punkterna flyttas i jämna steg och får gå förbi: det som hamnar fel
/// skrivs över av nästa del eller nästa rad.
pub fn surround_block<P: Pixel, const STRIDE: usize>(plane: &Raw<P>, x: isize, y: isize, wide: usize, high: usize, out: &mut [P]) {
    assert!(wide <= STRIDE && out.len() >= STRIDE * (high + 1) + STEP && plane.width > 0 && plane.height > 0);
    let (last_x, last_y) = (plane.width as isize - 1, plane.height as isize - 1);
    // Punkterna som finns på varje rad.
    let from = x.clamp(0, last_x);
    let left = (-x).clamp(0, wide as isize) as usize;
    let count = (x + wide as isize).min(last_x + 1).saturating_sub(x.max(0)).max(0) as usize;
    for i in 0..high {
        let row = (y + i as isize).clamp(0, last_y);
        // SAFETY: raden är inom bilden, och efter varje rad finns minst
        // `STEP` punkter till. Högst `wide` rundat uppåt skrivs i `out`.
        unsafe {
            let line = plane.data.offset(row * plane.stride as isize);
            let to = out.as_mut_ptr().add(i * STRIDE);
            for at in (0..left).step_by(STEP) {
                to.add(at).cast::<[P; STEP]>().write_unaligned([*line; STEP]);
            }
            for at in (0..count).step_by(STEP) {
                let some = line.offset(from).add(at).cast::<[P; STEP]>().read_unaligned();
                to.add(left + at).cast::<[P; STEP]>().write_unaligned(some);
            }
            let end = *line.offset(last_x);
            for at in (left + count..wide).step_by(STEP) {
                to.add(at).cast::<[P; STEP]>().write_unaligned([end; STEP]);
            }
        }
    }
}

/// Ett block ur en bild med annan storlek. `x` och `y` är läget i
/// sextondelar, och `step` hur långt det är mellan punkterna.
#[derive(Clone, Copy)]
pub struct Scaled {
    pub x: i64,
    pub y: i64,
    pub step: (i64, i64),
}

/// Som `fetch`, men med steg mellan punkterna och kanten inräknad.
///
/// # Safety
/// `to` ska rymma blocket.
pub unsafe fn fetch_scaled<P: Pixel>(f: Fetch, s: Scaled, plane: &Raw<P>, to: *mut P, to_stride: usize) {
    let filters = filters(f.filter);
    let (wide, high) = (f.wide.min(TEMP), f.high.min(TEMP));
    // Högst 80 sextondelar per steg, och då fem rader för varje ny.
    let rows = ((((high as i64 - 1) * s.step.1 + 15) >> 4) + 8) as usize;
    let mut temp = vec![P::default(); rows * TEMP];
    let columns = (((wide as i64 - 1) * s.step.0 + 15) >> 4) as usize + 8;
    let mut line = vec![P::default(); columns];
    for (r, out) in temp.chunks_mut(TEMP).enumerate() {
        surround(plane, (s.x >> 4) as isize - 3, (s.y >> 4) as isize + r as isize - 3, columns, 1, &mut line, columns);
        for (c, p) in out[..wide].iter_mut().enumerate() {
            let at = (s.x & 15) + s.step.0 * c as i64;
            let first = (at >> 4) as usize;
            *p = P::from_i32(tap8(&filters[(at & 15) as usize], f.max, |i| line[first + i]));
        }
    }
    for r in 0..high {
        let at = (s.y & 15) + s.step.1 * r as i64;
        let first = (at >> 4) as usize;
        for c in 0..wide {
            let value = tap8(&filters[(at & 15) as usize], f.max, |i| temp[(first + i) * TEMP + c]);
            // SAFETY: lovat av den som anropar.
            unsafe {
                let p = to.add(r * to_stride + c);
                let value = if f.average { (p.read().to_i32() + value + 1) >> 1 } else { value };
                p.write(P::from_i32(value));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Runt och utanför alla kanter, också långt bort.
    #[test]
    fn blocket_med_kant_blir_som_det_enkla() {
        for (width, height) in [(1, 1), (5, 3), (40, 30), (100, 20)] {
            let stride = width + 64;
            let mut data: Vec<u8> = (0..stride * height + 64).map(|i| (i * 7 % 251) as u8).collect();
            let plane = Raw { data: data.as_mut_ptr(), stride, rows: height, width, height };
            for (wide, high) in [(11, 11), (15, 11), (71, 39), (39, 71), (71, 71)] {
                for y in [-200, -71, -9, -1, 0, 2, 11, 29, 200] {
                    for x in -90..180 {
                        let (mut plain, mut fast) = (vec![0; 6400], vec![0; 6400]);
                        surround(&plane, x, y, wide, high, &mut plain, 80);
                        surround_block::<u8, 80>(&plane, x, y, wide, high, &mut fast);
                        for row in 0..high {
                            let row = row * 80..row * 80 + wide;
                            assert_eq!(plain[row.clone()], fast[row], "{width}x{height} {wide}x{high} {x} {y}");
                        }
                    }
                }
            }
        }
    }
}
