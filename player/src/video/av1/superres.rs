//! Horizontal upscaling (7.16 of the standard, superres). The picture is decoded narrower
//! than it is shown and is stretched with an eight-tap filter before loop
//! restoration.
use super::consts::*;
#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
use super::cpu;
#[cfg(target_arch = "aarch64")]
use super::cpu::Level;
use super::plane::{Pixel, PlaneMut, PlaneRef};
use super::tables::UPSCALE_FILTER;

#[cfg(target_arch = "aarch64")]
#[path = "superres_neon.rs"]
mod neon;
#[cfg(target_arch = "x86_64")]
#[path = "superres_x86.rs"]
mod x86;
/// `x86` for processors without AVX2, see build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/superres_sse.rs"));
}

/// There are no wider planes than this in AV1 (at most 65536). The limit keeps
/// the arithmetic below within 64 bits whatever `UpscaleParams` says.
const MAX_PLANE_WIDTH: usize = 1 << 20;

/// What 7.16 reads for one plane.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct UpscaleParams {
    /// subX in the text: 0 for luma, subsampling_x for the other planes.
    pub sub_x: u8,
    /// FrameWidth: the width of the downscaled picture in luma pixels.
    pub frame_width: usize,
    /// UpscaledWidth, in luma pixels.
    pub upscaled_width: usize,
    /// SuperresDenom. 8 (SUPERRES_NUM) is the same as use_superres = 0.
    pub superres_denom: u8,
    /// MiCols for the downscaled picture.
    pub mi_cols: usize,
    /// BitDepth.
    pub bit_depth: u8,
}

/// Where in the downscaled row the pixels of the upscaled row are taken from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Steps {
    /// upscaledPlaneW.
    upscaled_plane_w: usize,
    /// maxX: the last pixel that may be read.
    max_x: usize,
    initial_subpel_x: i64,
    step_x: i64,
}

impl UpscaleParams {
    /// Round2(FrameWidth, subX): the width of the plane before the upscaling.
    pub fn downscaled_plane_width(&self) -> usize {
        let sub_x = usize::from(self.sub_x != 0);
        self.frame_width.saturating_add(sub_x) >> sub_x
    }

    /// Round2(UpscaledWidth, subX): the width of the plane after the upscaling.
    pub fn upscaled_plane_width(&self) -> usize {
        let sub_x = usize::from(self.sub_x != 0);
        self.upscaled_width.saturating_add(sub_x) >> sub_x
    }

    /// The number of pixels read from each row of the source: (MiCols >> subX) *
    /// MI_SIZE, thus including the decoded pixels to the right of the picture.
    pub fn source_width(&self) -> usize {
        (self.mi_cols >> usize::from(self.sub_x != 0)).saturating_mul(MI_SIZE)
    }

    /// 7.16: stepX and initialSubpelX. Nothing if the dimensions cannot be computed with.
    fn steps(&self) -> Option<Steps> {
        let (down, up, source) = (self.downscaled_plane_width(), self.upscaled_plane_width(), self.source_width());
        if down == 0 || up == 0 || source == 0 || down > MAX_PLANE_WIDTH || up > MAX_PLANE_WIDTH {
            return None;
        }
        let (down, up_i) = (down as i64, up as i64);
        let step_x = ((down << SUPERRES_SCALE_BITS) + up_i / 2) / up_i;
        let err = up_i * step_x - (down << SUPERRES_SCALE_BITS);
        // Division toward zero, as in the text: the numerator is mostly negative.
        let initial = (-((up_i - down) << (SUPERRES_SCALE_BITS - 1)) + up_i / 2) / up_i
            + (1 << (SUPERRES_EXTRA_BITS - 1))
            - err / 2;
        Some(Steps {
            upscaled_plane_w: up,
            max_x: source - 1,
            initial_subpel_x: initial & i64::from(SUPERRES_SCALE_MASK),
            step_x,
        })
    }
}

/// 7.16 for the rows y0..y1 of a plane: reads the downscaled picture and
/// writes the upscaled one, `p.upscaled_plane_width()` pixels per row.
///
/// Preconditions: `src` is at least `p.source_width()` pixels wide, with what
/// the decoding wrote to the right of the picture still there, and `dst` is at least
/// `p.upscaled_plane_width()` wide. If either is too narrow or too low
/// only what fits is computed, and the result is then not that of the standard. `src` and
/// `dst` must not be the same memory.
pub fn upscale_rows<P: Pixel>(src: PlaneRef<P>, dst: &mut PlaneMut<P>, p: &UpscaleParams, y0: usize, y1: usize) {
    let y1 = y1.min(src.height()).min(dst.height());
    if i32::from(p.superres_denom) == SUPERRES_NUM {
        // use_superres is 0: the picture is left as it is.
        let width = p.upscaled_plane_width().min(src.width()).min(dst.width());
        for y in y0..y1 {
            dst.row_mut(0, y, width).copy_from_slice(&src.row(y)[..width]);
        }
        return;
    }
    let Some(steps) = p.steps() else { return };
    let width = steps.upscaled_plane_w.min(dst.width());
    let readable = (steps.max_x + 1).min(src.width());
    if width == 0 || readable == 0 {
        return;
    }
    let pixel_max = (1 << p.bit_depth.clamp(8, 12)) - 1;
    for y in y0..y1 {
        upscale_row(&src.row(y)[..readable], dst.row_mut(0, y, width), steps.initial_subpel_x, steps.step_x, pixel_max);
    }
}

/// 7.16 for one row. `src` is the row up to and including maxX, `dst` the upscaled one.
fn upscale_row<P: Pixel>(src: &[P], dst: &mut [P], initial_subpel_x: i64, step_x: i64, pixel_max: i32) {
    let src_x = -(1 << SUPERRES_SCALE_BITS) + initial_subpel_x;
    #[cfg(target_arch = "x86_64")]
    // SAFETY: the path comes from `cpu`, so the processor supports it.
    cpu::on_x86!(cpu::level(), k => return unsafe { k::upscale_row(src, dst, src_x, step_x, pixel_max) });
    #[cfg(target_arch = "aarch64")]
    if cpu::level() == Level::Neon {
        // SAFETY: NEON exists on all aarch64.
        return unsafe { neon::upscale_row(src, dst, src_x, step_x, pixel_max) };
    }
    upscale_row_plain(src, dst, src_x, step_x, pixel_max)
}

/// 7.16 for the pixels in `dst`, where the first has the position `src_x` (srcX) in `src`
/// and each following one is `step_x` further on.
fn upscale_row_plain<P: Pixel>(src: &[P], dst: &mut [P], mut src_x: i64, step_x: i64, pixel_max: i32) {
    const TAPS: usize = SUPERRES_FILTER_TAPS;
    let Some(max_x) = src.len().checked_sub(1) else { return };
    for out in dst.iter_mut() {
        let first = (src_x >> SUPERRES_SCALE_BITS) - i64::from(SUPERRES_FILTER_OFFSET);
        let filter = &UPSCALE_FILTER[((src_x & i64::from(SUPERRES_SCALE_MASK)) >> SUPERRES_EXTRA_BITS) as usize];
        let window = usize::try_from(first).ok().and_then(|at| src.get(at..)).and_then(|rest| rest.get(..TAPS));
        let sum: i32 = match window {
            Some(window) => window.iter().zip(filter).map(|(px, &tap)| px.to_i32() * i32::from(tap)).sum(),
            // At the edges the read position is pulled in to 0..maxX.
            None => filter
                .iter()
                .enumerate()
                .map(|(k, &tap)| src[(first + k as i64).clamp(0, max_x as i64) as usize].to_i32() * i32::from(tap))
                .sum(),
        };
        *out = P::from_i32(((sum + (1 << (FILTER_BITS - 1))) >> FILTER_BITS).clamp(0, pixel_max));
        src_x += step_x;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 7;
            self.0 ^= self.0 << 17;
            self.0
        }

        fn below(&mut self, n: usize) -> usize {
            (self.next() >> 11) as usize % n
        }
    }

    fn params(sub_x: u8, upscaled_width: usize, superres_denom: u8, bit_depth: u8) -> UpscaleParams {
        // 5.9.8 and 5.9.9: FrameWidth and MiCols from UpscaledWidth and the denominator.
        let denom = usize::from(superres_denom);
        let frame_width = (upscaled_width * 8 + denom / 2) / denom;
        let mi_cols = 2 * ((frame_width + 7) >> 3);
        UpscaleParams { sub_x, frame_width, upscaled_width, superres_denom, mi_cols, bit_depth }
    }

    /// The text in 7.16 literally for one row, with large numbers.
    fn by_the_text(frame: &[i64], p: &UpscaleParams) -> Vec<i64> {
        let sub_x = i64::from(p.sub_x);
        let round2 = |x: i64, n: i64| if n == 0 { x } else { (x + (1 << (n - 1))) >> n };
        let downscaled_plane_w = round2(p.frame_width as i64, sub_x);
        let upscaled_plane_w = round2(p.upscaled_width as i64, sub_x);
        let step_x = ((downscaled_plane_w << 14) + (upscaled_plane_w / 2)) / upscaled_plane_w;
        let err = (upscaled_plane_w * step_x) - (downscaled_plane_w << 14);
        let mut initial_subpel_x =
            (-((upscaled_plane_w - downscaled_plane_w) << (14 - 1)) + upscaled_plane_w / 2) / upscaled_plane_w
                + (1 << (8 - 1))
                - err / 2;
        initial_subpel_x &= 16383;
        let mi_w = (p.mi_cols as i64) >> sub_x;
        let min_x = 0;
        let max_x = mi_w * 4 - 1;
        let mut out = Vec::new();
        for x in 0..upscaled_plane_w {
            let src_x = -(1 << 14) + initial_subpel_x + x * step_x;
            let src_x_px = src_x >> 14;
            let src_x_subpel = (src_x & 16383) >> 8;
            let mut sum = 0;
            for k in 0..8 {
                let sample_x = (src_x_px + (k - 3)).clamp(min_x, max_x);
                let px = frame[sample_x as usize];
                sum += px * i64::from(UPSCALE_FILTER[src_x_subpel as usize][k as usize]);
            }
            out.push(round2(sum, 7).clamp(0, (1 << p.bit_depth) - 1));
        }
        out
    }

    fn upscale<P: Pixel>(src: &[P], stride: usize, width: usize, height: usize, p: &UpscaleParams) -> Vec<P> {
        let out_w = p.upscaled_plane_width();
        let mut out = vec![P::default(); out_w * height];
        let mut dst = PlaneMut::from_slice(&mut out, out_w, out_w, height);
        upscale_rows(PlaneRef::from_slice(src, stride, width, height), &mut dst, p, 0, height);
        out
    }

    #[test]
    fn tabellen_summerar_till_ett() {
        for taps in &UPSCALE_FILTER {
            assert_eq!(taps.iter().map(|&t| i32::from(t)).sum::<i32>(), 128);
        }
    }

    #[test]
    fn namnare_8_kopierar() {
        let mut rng = Rng(1);
        let p = params(0, 37, 8, 8);
        assert_eq!((p.frame_width, p.source_width()), (37, 40));
        let src: Vec<u8> = (0..40 * 5).map(|_| rng.below(256) as u8).collect();
        let out = upscale(&src, 40, 40, 5, &p);
        for y in 0..5 {
            assert_eq!(out[y * 37..][..37], src[y * 40..][..37]);
        }
    }

    #[test]
    fn platt_bild_forblir_platt() {
        for denom in 9..=16 {
            for (bit_depth, value) in [(8, 255u16), (10, 1023), (12, 4095), (12, 1), (10, 513)] {
                for sub_x in 0..2 {
                    let p = params(sub_x, 131, denom, bit_depth);
                    let width = p.source_width();
                    let out = upscale(&vec![value; width * 3], width, width, 3, &p);
                    assert!(out.iter().all(|&v| v == value), "nämnare {denom}, {bit_depth} bitar");
                }
            }
        }
    }

    #[test]
    fn som_texten_for_alla_namnare() {
        let mut rng = Rng(7);
        for round in 0..400 {
            let denom = 9 + (round % 8) as u8;
            let sub_x = rng.below(2) as u8;
            let bit_depth = [8u8, 10, 12][rng.below(3)];
            let upscaled_width = 1 + rng.below(if round % 5 == 0 { 20 } else { 400 });
            let p = params(sub_x, upscaled_width, denom, bit_depth);
            if p.upscaled_plane_width() <= p.downscaled_plane_width() {
                continue; // not allowed by 7.16
            }
            let (width, height) = (p.source_width(), 1 + rng.below(4));
            // The view is exactly as wide as the text reads: one more step panics.
            let src: Vec<u16> = (0..width * height).map(|_| rng.below(1 << bit_depth) as u16).collect();
            let out = upscale(&src, width, width, height, &p);
            let out_w = p.upscaled_plane_width();
            for y in 0..height {
                let row: Vec<i64> = src[y * width..][..width].iter().map(|&v| i64::from(v)).collect();
                let want = by_the_text(&row, &p);
                let got: Vec<i64> = out[y * out_w..][..out_w].iter().map(|&v| i64::from(v)).collect();
                assert_eq!(got, want, "nämnare {denom}, bredd {upscaled_width}, subX {sub_x}");
            }
            if bit_depth == 8 {
                let src8: Vec<u8> = src.iter().map(|&v| v as u8).collect();
                let out8 = upscale(&src8, width, width, height, &p);
                assert!(out8.iter().zip(&out).all(|(&a, &b)| u16::from(a) == b));
            }
        }
    }

    /// Reference from dav1d. A 32x16 key frame (4:2:0, 8 bits) was encoded with
    /// aomenc and superres and decoded without filters twice: as it is,
    /// and with the headers rewritten so that the same blocks are decoded MiCols * 4 wide
    /// without upscaling. Here is the same row from the two decodings.
    #[test]
    fn samma_som_dav1d() {
        let check = |p: &UpscaleParams, src: &[u8], want: &[u8]| {
            assert_eq!((p.source_width(), p.upscaled_plane_width()), (src.len(), want.len()));
            assert_eq!(upscale(src, src.len(), src.len(), 1, p), want);
            let wide: Vec<u16> = src.iter().map(|&v| u16::from(v)).collect();
            assert!(upscale(&wide, src.len(), src.len(), 1, p).iter().zip(want).all(|(&a, &b)| a == u16::from(b)));
        };
        // Denominator 11: the picture is 23 wide, and the last decoded column lies outside it.
        let p = UpscaleParams { sub_x: 0, frame_width: 23, upscaled_width: 32, superres_denom: 11, mi_cols: 6, bit_depth: 8 };
        check(
            &p,
            &[80, 92, 74, 83, 73, 94, 152, 141, 164, 200, 234, 115, 51, 51, 44, 71, 102, 79, 101, 126, 156, 181, 163, 126],
            &[
                79, 90, 87, 74, 80, 81, 71, 88, 135, 153, 141, 156, 177, 214, 236, 165, 78, 51, 52, 48, 45, 69, 98, 94, 79, 95, 116,
                133, 156, 176, 180, 157,
            ],
        );
        check(
            &p,
            &[83, 60, 17, 161, 76, 48, 36, 138, 162, 130, 67, 37, 35, 145, 64, 1, 101, 155, 35, 21, 123, 97, 37, 112],
            &[
                83, 81, 32, 18, 132, 143, 64, 48, 31, 63, 141, 166, 151, 117, 71, 48, 22, 44, 131, 126, 35, 0, 58, 146, 148, 56, 1,
                48, 122, 121, 57, 43,
            ],
        );
        check(
            &UpscaleParams { sub_x: 1, ..p },
            &[228, 139, 87, 80, 76, 64, 67, 133, 144, 149, 143, 152],
            &[233, 177, 110, 84, 79, 79, 73, 61, 62, 109, 144, 144, 149, 145, 145, 153],
        );
        // Denominator 16: half the width.
        let p = UpscaleParams { sub_x: 0, frame_width: 16, upscaled_width: 32, superres_denom: 16, mi_cols: 4, bit_depth: 8 };
        check(
            &p,
            &[79, 36, 127, 51, 54, 155, 136, 55, 42, 120, 16, 103, 99, 31, 116, 57],
            &[
                87, 61, 34, 57, 110, 123, 79, 34, 35, 80, 134, 165, 154, 116, 74, 37, 29, 70, 116, 98, 36, 21, 72, 122, 119, 72, 33,
                48, 99, 113, 78, 48,
            ],
        );
        check(
            &UpscaleParams { sub_x: 1, ..p },
            &[201, 105, 73, 65, 83, 135, 147, 108],
            &[210, 181, 130, 89, 74, 71, 67, 65, 74, 95, 122, 145, 151, 138, 117, 104],
        );
    }

    #[test]
    fn rader_i_bitar_ger_samma() {
        let mut rng = Rng(3);
        let p = params(1, 203, 13, 10);
        let (width, height) = (p.source_width(), 9);
        let src: Vec<u16> = (0..width * height).map(|_| rng.below(1024) as u16).collect();
        let whole = upscale(&src, width, width, height, &p);
        let out_w = p.upscaled_plane_width();
        let mut parts = vec![0u16; out_w * height];
        let mut dst = PlaneMut::from_slice(&mut parts, out_w, out_w, height);
        for (y0, y1) in [(7, 9), (0, 1), (3, 7), (1, 3)] {
            upscale_rows(PlaneRef::from_slice(&src, width, width, height), &mut dst, &p, y0, y1);
        }
        assert_eq!(parts, whole);
    }

    /// An even slope must stay where it was: the center of each new pixel
    /// ends up at its place in the old row.
    #[test]
    fn lutning_hamnar_pa_ratt_plats() {
        for denom in 9..=16 {
            let p = params(0, 240, denom, 12);
            let width = p.source_width();
            let src: Vec<u16> = (0..width).map(|x| 16 * x as u16).collect();
            let out = upscale(&src, width, width, 1, &p);
            let scale = p.frame_width as f64 / p.upscaled_width as f64;
            for (x, &got) in out.iter().enumerate().take(p.upscaled_width - 8).skip(8) {
                let want = 16.0 * ((x as f64 + 0.5) * scale - 0.5);
                assert!((f64::from(got) - want).abs() <= 2.0, "nämnare {denom}, x {x}: {got} mot {want}");
            }
        }
    }

    /// A kernel against the plain code, for pixels of kind `P`: all lengths,
    /// positions and steps, including those no stream gives, and the largest and
    /// smallest values.
    fn check_upscale<P: Pixel>(seed: u64, kernel: impl Fn(&[P], &mut [P], i64, i64, i32)) {
        let mut rng = Rng(seed);
        let top = (1usize << (8 * P::BYTES)) - 1;
        for round in 0..6000 {
            let bit_depth = [8, 10, 12][rng.below(3)];
            let pixel_max = (1 << bit_depth) - 1;
            // Pixels within the bit depth, or any that the kind can hold.
            let max = if rng.below(3) == 0 { top } else { top.min(pixel_max as usize) };
            let kind = rng.below(5);
            let src: Vec<P> = (0..rng.below(100))
                .map(|_| {
                    P::from_i32(match kind {
                        0 => 0,
                        1 => max,
                        2 => [0, max][rng.below(2)],
                        _ => rng.below(max + 1),
                    } as i32)
                })
                .collect();
            let step_x = match rng.below(8) {
                0 => 0,
                1 => rng.below(1 << 18) as i64,
                2 => -(rng.below(1 << 16) as i64),
                // Roughly the steps that the denominators 9 to 16 give.
                _ => (8 << SUPERRES_SCALE_BITS) / (9 + rng.below(8) as i64) + rng.below(5) as i64 - 2,
            };
            let src_x = if rng.below(4) == 0 {
                rng.below((src.len() + 16) << SUPERRES_SCALE_BITS) as i64 - (8 << SUPERRES_SCALE_BITS)
            } else {
                rng.below(1 << SUPERRES_SCALE_BITS) as i64 - (1 << SUPERRES_SCALE_BITS)
            };
            let width = if round < 64 { round } else { rng.below(200) };
            let before: Vec<P> = (0..width).map(|_| P::from_i32(rng.below(top + 1) as i32)).collect();
            let (mut want, mut got) = (before.clone(), before);
            upscale_row_plain(&src, &mut want, src_x, step_x, pixel_max);
            kernel(&src, &mut got, src_x, step_x, pixel_max);
            assert_eq!(got, want, "varv {round}: {} punkter, läge {src_x}, steg {step_x}, {bit_depth} bitar", src.len());
        }
    }

    #[cfg(target_arch = "x86_64")]
    #[test]
    fn avx2_ger_samma_som_den_enkla() {
        if !std::arch::is_x86_feature_detected!("avx2") {
            return;
        }
        // SAFETY: AVX2 exists, it has just been checked.
        unsafe {
            check_upscale::<u8>(21, |src, dst, src_x, step_x, pixel_max| x86::upscale_row(src, dst, src_x, step_x, pixel_max));
            check_upscale::<u16>(22, |src, dst, src_x, step_x, pixel_max| x86::upscale_row(src, dst, src_x, step_x, pixel_max));
        }
    }

    #[cfg(target_arch = "aarch64")]
    #[test]
    fn neon_ger_samma_som_den_enkla() {
        // SAFETY: NEON exists on all aarch64.
        unsafe {
            check_upscale::<u8>(21, |src, dst, src_x, step_x, pixel_max| neon::upscale_row(src, dst, src_x, step_x, pixel_max));
            check_upscale::<u16>(22, |src, dst, src_x, step_x, pixel_max| neon::upscale_row(src, dst, src_x, step_x, pixel_max));
        }
    }

    /// How long it takes to stretch a 1920x1080 plane, in nanoseconds per
    /// pixel. Run with
    /// `cargo test --release --lib -- --exact superres::tests::fart --ignored --nocapture`.
    #[test]
    #[ignore]
    fn fart() {
        fn measure<P: Pixel>(bit_depth: u8) {
            let mut rng = Rng(5);
            for denom in [9, 12, 16] {
                let p = params(0, 1920, denom, bit_depth);
                let (width, height) = (p.source_width(), 1080);
                let src: Vec<P> = (0..width * height).map(|_| P::from_i32(rng.below(1 << bit_depth) as i32)).collect();
                let out_w = p.upscaled_plane_width();
                let mut out = vec![P::default(); out_w * height];
                let mut best = f64::MAX;
                for _ in 0..15 {
                    let mut dst = PlaneMut::from_slice(&mut out, out_w, out_w, height);
                    let started = std::time::Instant::now();
                    upscale_rows(std::hint::black_box(PlaneRef::from_slice(&src, width, width, height)), &mut dst, std::hint::black_box(&p), 0, height);
                    best = best.min(started.elapsed().as_secs_f64());
                }
                std::hint::black_box(&out);
                println!("{bit_depth:2} bitar, nämnare {denom:2}: {:.3} ns per punkt", best * 1e9 / (out_w * height) as f64);
            }
        }
        measure::<u8>(8);
        measure::<u16>(10);
    }

    #[test]
    fn konstiga_varden_kraschar_inte() {
        let src = vec![0u8; 64];
        let mut out = vec![0u8; 64];
        let cases = [
            UpscaleParams { sub_x: 0, frame_width: 0, upscaled_width: 0, superres_denom: 9, mi_cols: 0, bit_depth: 8 },
            UpscaleParams { sub_x: 1, frame_width: 1, upscaled_width: 1, superres_denom: 16, mi_cols: 2, bit_depth: 8 },
            UpscaleParams { sub_x: 7, frame_width: 9, upscaled_width: 5, superres_denom: 0, mi_cols: 2, bit_depth: 0 },
            UpscaleParams {
                sub_x: 0,
                frame_width: usize::MAX,
                upscaled_width: usize::MAX,
                superres_denom: 255,
                mi_cols: usize::MAX,
                bit_depth: 255,
            },
            UpscaleParams { sub_x: 0, frame_width: 1 << 20, upscaled_width: 1, superres_denom: 12, mi_cols: 4000, bit_depth: 8 },
            UpscaleParams { sub_x: 0, frame_width: 3, upscaled_width: 1 << 20, superres_denom: 12, mi_cols: 4000, bit_depth: 8 },
            UpscaleParams { sub_x: 0, frame_width: 8, upscaled_width: 16, superres_denom: 8, mi_cols: 2, bit_depth: 8 },
        ];
        for p in &cases {
            for (width, height) in [(0, 0), (1, 1), (8, 8), (5, 3)] {
                let mut dst = PlaneMut::from_slice(&mut out, 8, width, height);
                upscale_rows(PlaneRef::from_slice(&src, 8, width, height), &mut dst, p, 0, 100);
                upscale_rows(PlaneRef::from_slice(&src, 8, width, height), &mut dst, p, 9, 2);
            }
        }
    }
}
