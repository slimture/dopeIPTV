//! The computation in kernels.rs, eight numbers at a time: with SSE2 on x86_64, NEON on
//! aarch64 and plain Rust on everything else.
#[cfg(target_arch = "aarch64")]
#[path = "lanes_arm.rs"]
mod native;
#[cfg(any(test, not(any(target_arch = "x86_64", target_arch = "aarch64"))))]
#[path = "lanes_plain.rs"]
mod plain;
#[cfg(target_arch = "x86_64")]
#[path = "lanes_x86.rs"]
mod native;

/// What eight coefficients in a row are divided by: `share` is 65536 divided by
/// the step, `bias` the rounding before that and `scale` the step on the way back.
#[derive(Clone, Copy, Default)]
pub struct Weight {
    pub share: [i16; 8],
    pub bias: [i16; 8],
    pub scale: [i16; 8],
}

mod chosen {
    use super::Weight;
    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    use super::native::*;
    #[cfg(not(any(target_arch = "x86_64", target_arch = "aarch64")))]
    use super::plain::*;
    include!("kernels.rs");
}

pub use chosen::*;

#[cfg(test)]
mod tests {
    use super::*;

    mod plain {
        use super::super::Weight;
        use super::super::plain::*;
        include!("kernels.rs");
    }

    fn noise(seed: &mut u32, len: usize) -> Vec<u8> {
        let spread = [3, 20, 255][(*seed >> 8) as usize % 3];
        (0..len)
            .map(|_| {
                *seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                (100 + (*seed >> 16) as i32 % (2 * spread + 1) - spread).clamp(0, 255) as u8
            })
            .collect()
    }

    #[test]
    fn matten_ar_lika_pa_alla_vagar() {
        let mut seed = 5;
        for _ in 0..400 {
            let (src, a, b) = (noise(&mut seed, 32 * 32), noise(&mut seed, 32 * 32), noise(&mut seed, 32 * 32));
            for size in [(16, 16), (16, 8), (8, 16), (8, 8)] {
                for b in [None, Some(&b[3..])] {
                    let (fast, slow) = (Look { a: &a[1..], b, stride: 32 }, plain::Look { a: &a[1..], b, stride: 32 });
                    assert_eq!(sad(&src, 32, size, fast), plain::sad(&src, 32, size, slow));
                    assert_eq!(satd(&src, 32, size, fast), plain::satd(&src, 32, size, slow));
                    let (mut x, mut y) = ([0; 256], [0; 256]);
                    blend(&mut x, 16, size, fast);
                    plain::blend(&mut y, 16, size, slow);
                    assert_eq!(x, y);
                }
            }
            assert_eq!(satd4(&src, 32, &a, 32), plain::satd4(&src, 32, &a, 32));
            assert_eq!(moments(&src, 32, 16), plain::moments(&src, 32, 16));
        }
    }

    #[test]
    fn transformerna_ar_lika_pa_alla_vagar() {
        let mut seed = 9;
        for round in 0..400 {
            let (src, pred) = (noise(&mut seed, 16 * 8), noise(&mut seed, 16 * 8));
            let row = |n: usize| std::array::from_fn(|i| (i * 1000 + n * 777 + round) as i16);
            let weights = [Weight { share: row(3), bias: row(1), scale: row(2).map(|v: i16| v & 63) }, Weight { share: row(5), bias: row(4), scale: [7; 8] }];
            macro_rules! same {
                ($len:expr, $forward:ident, $back:ident $(, $w:literal)?) => {{
                    let run = |f: &dyn Fn(&mut [i16]), q: &dyn Fn(&[i16], &mut [i16]) -> [bool; 2], b: &dyn Fn(&[i16], &mut [u8])| {
                        let (mut coef, mut levels, mut out) = ([0i16; $len], [0i16; $len], [0u8; 128]);
                        f(&mut coef);
                        let filled = q(&coef, &mut levels);
                        b(&coef, &mut out);
                        (coef, levels, filled, out)
                    };
                    let fast = run(&|c| $forward$(::<$w>)?(&src, 16, &pred, 16, c), &|c, l| quantize(c, l, &weights, 3), &|c, o| $back$(::<$w>)?(c, &pred, 16, o, 16));
                    let slow = run(
                        &|c| plain::$forward$(::<$w>)?(&src, 16, &pred, 16, c),
                        &|c, l| plain::quantize(c, l, &weights, 3),
                        &|c, o| plain::$back$(::<$w>)?(c, &pred, 16, o, 16),
                    );
                    assert!(fast == slow);
                    let (mut x, mut y) = ([0; $len], [0; $len]);
                    scale(&fast.1, &mut x, &weights);
                    plain::scale(&fast.1, &mut y, &weights);
                    assert_eq!(x, y);
                }};
            }
            same!(32, forward4, back4, 8);
            same!(32, forward4, back4, 4);
            same!(64, forward8, back8);
        }
    }

    #[test]
    fn mellanproven_ar_lika_och_som_avkodarens() {
        use crate::video::h264::decode::inter::luma_plain;
        let mut seed = 77;
        for _ in 0..200 {
            let src = noise(&mut seed, 64 * 24);
            let at = 8 * 64 + 8;
            let mut line = [0; 64];
            let (mut fast, mut slow) = ([[0; 32]; 3], [[0; 32]; 3]);
            let [b, h, j] = &mut fast;
            between(&src, at, 64, b, h, j, &mut line);
            let [b, h, j] = &mut slow;
            plain::between(&src, at, 64, b, h, j, &mut line);
            assert_eq!(fast, slow);
            for (ours, frac) in fast.iter().zip([(2, 0), (0, 2), (2, 2)]) {
                let mut right = [0; 16];
                luma_plain(&mut right, 16, &src, at, 64, (16, 1), frac, 255);
                assert_eq!(ours[..16], right);
            }
        }
    }
}
