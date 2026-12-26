//! Förutsägelsen ur en oskalad referens i ett svep: från referensens plan
//! rakt till bilden, eller till arbetsminnet när något mer ska göras med den.
//! Kärnorna finns för x86-64 och aarch64; på den enkla vägen säger `sweeps`
//! nej, och då går förutsägelsen stegen i `inter`.
use super::super::cpu::Level;
use super::super::plane::{Pixel, PlaneMut};
use super::*;

#[cfg(target_arch = "x86_64")]
#[path = "motion_x86.rs"]
mod x86;
/// `x86` för processorer utan AVX2, se build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/motion_sse.rs"));
}
#[cfg(target_arch = "aarch64")]
#[path = "motion_neon.rs"]
mod neon;

/// Vart rutan ska, med hörnet (x, y) i planet.
#[cfg_attr(not(any(target_arch = "x86_64", target_arch = "aarch64")), allow(dead_code))]
pub(super) enum To<'a, 'p, P: Pixel> {
    /// Till bilden, avrundad och klippt till `max`: en ensam referens.
    Pixels(&'a mut PlaneMut<'p, P>, usize, usize, i32),
    /// Till arbetsminnet, som preds[] minus bias.
    Words(&'a mut [i16]),
    /// Medelvärdet (COMPOUND_AVERAGE) med den första förutsägelsen, som står
    /// i arbetsminnet, till bilden.
    #[allow(clippy::type_complexity)]
    Mean(&'a [i16], &'a mut PlaneMut<'p, P>, usize, usize, i32),
}

/// Om `sweep` kan ta en ruta med de här måtten på vägen `way`.
#[inline]
pub(super) fn sweeps(way: Way, w: usize, h: usize) -> bool {
    matches!(way.level(), Level::Avx2 | Level::Sse41 | Level::Neon) && w.is_power_of_two() && h.is_power_of_two() && w >= 2 && h >= 2
}

/// 7.11.3.4 för läget (x, y) i 1/1024 punkter, när steget är precis en punkt
/// åt båda håll och `sweeps` gäller. `filters` är valda med `filter_index`.
/// Med `To::Pixels` ska `rnd` vara den för en referens och `bias` noll.
#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
#[allow(clippy::too_many_arguments)]
pub(super) fn sweep<P: Pixel>(
    way: Way,
    src: &Source<'_, P>,
    (x, y): (i32, i32),
    (w, h): (usize, usize),
    filters: (usize, usize),
    rnd: Rounding,
    bias: i32,
    work: &mut Work<'_>,
    to: To<'_, '_, P>,
) {
    let phase = |v: i32| ((v >> PHASE_SHIFT) & SUBPEL_MASK) as usize;
    let taps = (&SUBPEL_FILTERS[filters.0][phase(x)], &SUBPEL_FILTERS[filters.1][phase(y)]);
    // Noll par: läget ligger på en hel punkt, och inget filtreras på den ledden.
    let nx = usize::from(TAP_PAIRS[filters.0][phase(x)]);
    let ny = usize::from(TAP_PAIRS[filters.1][phase(y)]);
    let left = nx.saturating_sub(1);
    #[cfg(target_arch = "x86_64")]
    use x86::reads;
    #[cfg(target_arch = "aarch64")]
    use neon::reads;
    let pad_x = (left, reads(P::BYTES, w, nx) - left - w);
    let pad_y = (ny.saturating_sub(1), ny);
    let edge = edge_buffer::<P>(work.edge8, work.edge16);
    let (plane, px, py) = window(src, x >> SCALE_SUBPEL_BITS, y >> SCALE_SUBPEL_BITS, w, h, pad_x, pad_y, edge);
    #[cfg(target_arch = "aarch64")]
    if way.level() == Level::Neon {
        // SAFETY: alla processorer med aarch64 har NEON.
        unsafe {
            match to {
                To::Pixels(dst, x, y, max) => neon::block(&plane, px, py, taps, (nx, ny), rnd, neon::Out::pixels(dst, x, y, w, h, max)),
                To::Words(pred) => neon::block(&plane, px, py, taps, (nx, ny), rnd, neon::Out::words(pred, w, h, bias)),
                To::Mean(first, dst, x, y, max) => {
                    neon::block(&plane, px, py, taps, (nx, ny), rnd, neon::Out::mean(first, bias, dst, x, y, w, h, max));
                }
            }
        }
    }
    #[cfg(target_arch = "x86_64")]
    let pairs = &mut *work.inter;
    #[cfg(target_arch = "x86_64")]
    cpu::on_x86!(way.level(), k => {
        // SAFETY: vägen finns bara när processorn har det som kärnan kräver.
        unsafe {
            match to {
                To::Pixels(dst, x, y, max) => k::block(&plane, px, py, taps, (nx, ny), rnd, pairs, k::Out::pixels(dst, x, y, w, h, max)),
                To::Words(pred) => k::block(&plane, px, py, taps, (nx, ny), rnd, pairs, k::Out::words(pred, w, h, bias)),
                To::Mean(first, dst, x, y, max) => {
                    k::block(&plane, px, py, taps, (nx, ny), rnd, pairs, k::Out::mean(first, bias, dst, x, y, w, h, max));
                }
            }
        }
    });
}

#[cfg(not(any(target_arch = "x86_64", target_arch = "aarch64")))]
#[allow(clippy::too_many_arguments)]
pub(super) fn sweep<P: Pixel>(_: Way, _: &Source<'_, P>, _: (i32, i32), _: (usize, usize), _: (usize, usize), _: Rounding, _: i32, _: &mut Work<'_>, _: To<'_, '_, P>) {
    unreachable!("`sweeps` gäller inte här");
}

/// En ren kopia av rutan med hörnet (x0, y0) i `src` till (x, y) i `dst`. Alla
/// bredder som block har får en egen slinga, där kopian är en läsning och en
/// skrivning i stället för ett anrop.
#[allow(clippy::too_many_arguments)]
pub(super) fn copy<P: Pixel>(src: &PlaneRef<'_, P>, x0: usize, y0: usize, dst: &mut PlaneMut<'_, P>, x: usize, y: usize, w: usize, h: usize) {
    fn rows<P: Pixel, const W: usize>(src: &PlaneRef<'_, P>, x0: usize, y0: usize, dst: &mut PlaneMut<'_, P>, x: usize, y: usize, h: usize) {
        assert!(h > 0 && x0 + W <= src.width() && y0 + h <= src.height() && x + W <= dst.width() && y + h <= dst.height());
        let (mut from, mut to) = (src.ptr(x0, y0), dst.row_mut(x, y, W).as_mut_ptr());
        for r in 0..h {
            // SAFETY: hela rutan ligger i båda planen, prövat ovan, och planen
            // är olika bilder. Pekarna flyttas bara till rader som finns.
            unsafe {
                std::ptr::copy_nonoverlapping(from, to, W);
                if r + 1 < h {
                    from = from.add(src.stride());
                    to = to.add(dst.stride());
                }
            }
        }
    }
    match w {
        2 => rows::<P, 2>(src, x0, y0, dst, x, y, h),
        4 => rows::<P, 4>(src, x0, y0, dst, x, y, h),
        8 => rows::<P, 8>(src, x0, y0, dst, x, y, h),
        16 => rows::<P, 16>(src, x0, y0, dst, x, y, h),
        32 => rows::<P, 32>(src, x0, y0, dst, x, y, h),
        64 => rows::<P, 64>(src, x0, y0, dst, x, y, h),
        _ => {
            for r in 0..h {
                dst.row_mut(x, y + r, w).copy_from_slice(&src.row(y0 + r)[x0..x0 + w]);
            }
        }
    }
}

/// `tap_pairs` för varje filter och läge, och noll när läget är en hel punkt.
#[cfg_attr(not(any(target_arch = "x86_64", target_arch = "aarch64")), allow(dead_code))]
static TAP_PAIRS: [[u8; 16]; SUBPEL_FILTERS.len()] = {
    let mut table = [[0; 16]; SUBPEL_FILTERS.len()];
    let mut i = 0;
    while i < table.len() {
        let mut phase = 1;
        while phase < 16 {
            table[i][phase] = tap_pairs(&SUBPEL_FILTERS[i][phase]) as u8;
            phase += 1;
        }
        i += 1;
    }
    table
};
