//! Measures the deinterlacing against the truth: 50 whole pictures per second are woven together
//! into 25, taken apart again and compared with the 50 we started with.
use dopeplayer::video::deinterlace::{Around, Deinterlacer};
use dopeplayer::video::{Kind, Picture, Pixels, Plane, VideoFormat};

mod common;
use common::ffmpeg;

const W: usize = 640;
const H: usize = 480;
const FRAME: usize = W * H * 3 / 2;

fn planes(data: &[u8]) -> [Plane; 3] {
    let plane = |from: usize, w: usize, h: usize| Plane { data: data[from..from + w * h].to_vec(), stride: w };
    [plane(0, W, H), plane(W * H, W / 2, H / 2), plane(W * H * 5 / 4, W / 2, H / 2)]
}

fn film(source: &str) -> Vec<[Plane; 3]> {
    let raw = ffmpeg(&["-f", "lavfi", "-i", source, "-frames:v", "40", "-pix_fmt", "yuv420p", "-f", "rawvideo"], &[]);
    raw.chunks_exact(FRAME).map(planes).collect()
}

/// The top rows from one picture, the bottom rows from the other.
fn weave(top: &[Plane; 3], bottom: &[Plane; 3]) -> [Plane; 3] {
    std::array::from_fn(|i| {
        let mut plane = top[i].clone();
        let stride = plane.stride;
        let rows = plane.data.chunks_exact_mut(stride).zip(bottom[i].data.chunks_exact(stride));
        rows.skip(1).step_by(2).for_each(|(a, b)| a.copy_from_slice(b));
        plane
    })
}

/// An interlaced picture with `depth` bits.
fn picture(pixels: impl Into<Pixels>, (width, height): (usize, usize), depth: u8, top_first: bool) -> Picture {
    let format = VideoFormat { width, height, depth: (depth, depth), progressive: false, ..VideoFormat::default() };
    Picture { format, kind: Kind::I, pixels: pixels.into(), pts: None, progressive: false, top_first, repeat_first: false, damaged: false, dolby: None }
}

fn ours(woven: &[[Plane; 3]], top_first: bool) -> Vec<[Plane; 3]> {
    let woven: Vec<_> = woven.iter().map(|p| picture(p.clone(), (W, H), 8, top_first)).collect();
    let mut out = Vec::new();
    for (i, this) in woven.iter().enumerate() {
        let around = Around { before: &woven[i.saturating_sub(1)], this, after: woven.get(i + 1).unwrap_or(this) };
        let deinterlacer = Deinterlacer::new(around);
        for second in [false, true] {
            let whole = Picture { pixels: deinterlacer.picture(second), ..this.clone() };
            let mut data = Vec::new();
            whole.write(&mut data).unwrap();
            out.push(planes(&data));
        }
    }
    out
}

fn theirs(woven: &[[Plane; 3]], filter: &str) -> Vec<[Plane; 3]> {
    let raw: Vec<u8> = woven.iter().flatten().flat_map(|p| p.data.iter().copied()).collect();
    let size = format!("{W}x{H}");
    let filter = format!("setfield=tff,{filter}");
    let out = ffmpeg(
        &["-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", &size, "-r", "25", "-i", "pipe:0", "-vf", &filter,
          "-f", "rawvideo", "-pix_fmt", "yuv420p"],
        &raw,
    );
    out.chunks_exact(FRAME).map(planes).collect()
}

/// Similarity in brightness, in decibels. The first and last pictures do not count.
fn psnr(a: &[[Plane; 3]], b: &[[Plane; 3]]) -> f64 {
    assert_eq!(a.len(), b.len());
    let pairs = a.iter().zip(b).skip(4).take(a.len() - 8);
    let (mut sum, mut count) = (0f64, 0f64);
    for (a, b) in pairs {
        for (&a, &b) in a[0].data.iter().zip(&b[0].data) {
            sum += (f64::from(a) - f64::from(b)).powi(2);
            count += 1.0;
        }
    }
    if sum == 0.0 { 99.0 } else { 10.0 * (255.0 * 255.0 * count / sum).log10() }
}

#[test]
fn nara_det_som_flatades_ihop() {
    let size = format!("{W}x{H}");
    let still = format!("mandelbrot=size={size}:rate=50:start_scale=0.02:end_scale=0.02,loop=-1:1,noise=alls=0");
    let pan = "mandelbrot=size=1280x960:rate=50:start_scale=0.3:end_scale=0.3,loop=-1:1,setpts=N/50/TB,gblur=1";
    let cases = [
        ("stilla", still),
        ("glider i sidled", format!("{pan},crop={W}:{H}:'n*4':200")),
        ("glider snett", format!("{pan},crop={W}:{H}:'n*3':'100+n*2'")),
        ("zoomar", format!("mandelbrot=size={size}:rate=50:start_scale=0.3:end_scale=0.1:end_pts=80,gblur=1")),
        ("snurrar", format!("testsrc2=size={size}:rate=50,rotate=t/2")),
        ("provbild", format!("testsrc2=size={size}:rate=50")),
        ("rullande text", format!("mandelbrot=size=640x1200:rate=50:start_scale=0.3,loop=-1:1,setpts=N/50/TB,crop={W}:{H}:0:'n*2'")),
        // These were not included when the weights were chosen.
        ("fraktal i sidled", format!("sierpinski=size=1280x960:rate=50:seed=3,gblur=1.2,loop=-1:1,setpts=N/50/TB,crop={W}:{H}:'n*5':'200+n'")),
        ("snurrande detaljer", format!("mandelbrot=size=900x900:rate=50:start_scale=0.4:end_scale=0.4,loop=-1:1,setpts=N/50/TB,gblur=0.8,rotate=n/60,crop={W}:{H}")),
        ("liv", format!("life=size=160x120:rate=12.5:seed=5:ratio=0.3,scale={W}:{H}:flags=bicubic,fps=50")),
        ("film i sidled", format!("{pan},fps=25,setpts=N/25/TB,crop={W}:{H}:'n*8':200,fps=50")),
        ("tecknat", format!("{pan},fps=12.5,setpts=N/12.5/TB,crop={W}:{H}:'n*12':200,fps=50")),
        ("film med remsa", format!("{pan},fps=25,setpts=N/25/TB,crop={W}:{H}:'n*8':200,fps=50[f];testsrc2=size=1280x64:rate=50,crop={W}:64:'n*4':0[r];[f][r]overlay=0:400")),
        ("provbild i höjdled", format!("testsrc=size=640x1000:rate=50,crop={W}:{H}:0:'n*3'")),
    ];
    let mut total = [0.0; 4];
    std::thread::scope(|scope| {
        let runs: Vec<_> = cases.iter().map(|(name, source)| (name, scope.spawn(move || {
            let truth = film(source);
            assert_eq!(truth.len(), 40, "{name}");
            let woven: Vec<_> = truth.chunks_exact(2).map(|p| weave(&p[0], &p[1])).collect();
            let doubled: Vec<_> = woven.iter().flat_map(|w| [w.clone(), w.clone()]).collect();
            [
                psnr(&truth, &ours(&woven, true)),
                psnr(&truth, &theirs(&woven, "yadif=1")),
                psnr(&truth, &theirs(&woven, "bwdif=1")),
                psnr(&truth, &doubled),
            ]
        }))).collect();
        for (name, run) in runs {
            let result = run.join().unwrap();
            println!("{name}: vår {:.1} dB, yadif {:.1}, bwdif {:.1}, utan {:.1}", result[0], result[1], result[2], result[3]);
            total.iter_mut().zip(result).for_each(|(t, r)| *t += r / cases.len() as f64);
            // Whole pictures are flawless if left alone. There bwdif is the one to beat.
            let whole = result[3] == 99.0;
            let least = if whole { result[2] } else { result[3] + 1.5 };
            assert!(result[0] >= least, "{name}");
        }
    });
    println!("medel: vår {:.1}, yadif {:.1}, bwdif {:.1}, utan {:.1}", total[0], total[1], total[2], total[3]);
    assert!(total[0] > total[2], "sämre än bwdif i medeltal");
}

#[test]
fn stilla_bild_ar_oforandrad_och_faltordningen_foljs() {
    let truth = film("testsrc2=size=640x480:rate=50");
    let still = vec![truth[0].clone(); 3];
    for top_first in [true, false] {
        assert!(ours(&still, top_first).iter().all(|p| *p == truth[0]));
        // With bottom first, the first moment is on the bottom rows.
        let woven: Vec<_> = truth
            .chunks_exact(2)
            .map(|p| if top_first { weave(&p[0], &p[1]) } else { weave(&p[1], &p[0]) })
            .collect();
        for (i, (out, truth)) in ours(&woven, top_first).iter().zip(&truth).enumerate() {
            let kept = usize::from((i % 2 == 0) != top_first);
            for y in (kept..H).step_by(2) {
                assert!(out[0].data[y * W..][..W] == truth[0].data[y * W..][..W], "bild {i}, rad {y}");
            }
        }
    }
}

/// More bits must give the same picture, only more accurately rounded.
#[test]
fn samma_med_fler_bitar() {
    let truth = film("mandelbrot=size=640x480:rate=50:start_scale=0.3:end_scale=0.1:end_pts=80,gblur=1");
    let woven: Vec<_> = truth.chunks_exact(2).map(|p| weave(&p[0], &p[1])).collect();
    let out = ours(&woven[..3], true);
    for depth in [10, 12] {
        let deep: Vec<_> = woven[..3].iter().map(|planes| {
            let planes = planes.clone().map(|p| Plane { data: p.data.iter().map(|&v| u16::from(v) << (depth - 8)).collect::<Vec<_>>(), stride: p.stride });
            picture(planes, (W, H), depth, true)
        }).collect();
        let deinterlacer = Deinterlacer::new(Around { before: &deep[0], this: &deep[1], after: &deep[2] });
        for (second, right) in [false, true].into_iter().zip(&out[2..]) {
            let whole = Picture { pixels: deinterlacer.picture(second), ..deep[1].clone() };
            let mut data = Vec::new();
            whole.write(&mut data).unwrap();
            let (mut far, mut worst) = (0, 0);
            for (a, b) in data.iter().zip(right.iter().flat_map(|p| &p.data)) {
                worst = worst.max(a.abs_diff(*b));
                far += usize::from(a.abs_diff(*b) > 1);
            }
            println!("{depth} bitar: störst skillnad {worst}, {far} av {} skiljer mer än ett steg", data.len());
            // Where two edges fit almost equally well the rounding can decide.
            assert!(far * 1000 < data.len());
        }
    }
}

#[test]
#[ignore]
fn farten() {
    let plane = |w: usize, h: usize| Plane { data: (0..w * h).map(|i| (i * 7 % 251) as u8).collect(), stride: w };
    let planes = [plane(1920, 1080), plane(960, 540), plane(960, 540)];
    let deep = planes.clone().map(|p| Plane { data: p.data.iter().map(|&v| u16::from(v) * 4).collect::<Vec<_>>(), stride: p.stride });
    for picture in [picture(planes, (1920, 1080), 8, true), picture(deep, (1920, 1080), 10, true)] {
        let start = std::time::Instant::now();
        for _ in 0..50 {
            let deinterlacer = Deinterlacer::new(Around { before: &picture, this: &picture, after: &picture });
            for second in [false, true] {
                std::hint::black_box(deinterlacer.picture(second));
            }
        }
        println!("1080i, {} bitar: {:.2} ms per bild ut", picture.format.depth.0, start.elapsed().as_secs_f64() * 10.0);
    }
}
