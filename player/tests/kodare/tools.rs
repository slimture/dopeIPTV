//! Sources to encode, and the two references there are for a finished stream: our own
//! decoder and FFmpeg.
use dopeplayer::demux::Packet;
use dopeplayer::video::h264::encode::{Coded, Encoder, Settings};
use dopeplayer::video::h264::Decoder;
use dopeplayer::video::{Kind, Picture, Plane, VideoFormat};
use std::io::Write;
use std::process::{Command, Stdio};

pub type Planes = [Vec<u8>; 3];

/// Runs a program with this on stdin, and returns what came on stdout.
pub fn run(program: &str, args: &[&str], input: &[u8]) -> Vec<u8> {
    let mut child = Command::new(program).args(args).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().unwrap();
    let mut stdin = child.stdin.take().unwrap();
    let output = std::thread::scope(|scope| {
        scope.spawn(move || stdin.write_all(input).ok());
        child.wait_with_output().unwrap()
    });
    assert!(output.status.success(), "{program} {args:?}: {}", String::from_utf8_lossy(&output.stderr));
    let said = String::from_utf8_lossy(&output.stderr);
    assert!(said.is_empty(), "{program} {args:?}: {said}");
    output.stdout
}

/// Pictures in a format, from raw pixels in 4:2:0.
pub fn pictures(format: VideoFormat, raw: &[u8]) -> Vec<Picture> {
    let (w, h) = (format.width, format.height);
    let size = w * h + 2 * (w.div_ceil(2) * h.div_ceil(2));
    let step = 90_000 * u64::from(format.rate.1) / u64::from(format.rate.0);
    raw.chunks_exact(size)
        .enumerate()
        .map(|(n, raw)| {
            let (y, rest) = raw.split_at(w * h);
            let (u, v) = rest.split_at(rest.len() / 2);
            let plane = |data: &[u8], stride: usize| Plane { data: data.to_vec(), stride };
            let planes = [plane(y, w), plane(u, w.div_ceil(2)), plane(v, w.div_ceil(2))];
            Picture {
                format,
                kind: Kind::I,
                pixels: planes.into(),
                pts: Some(90_000 + n as u64 * step),
                progressive: true,
                top_first: true,
                repeat_first: false,
                damaged: false,
                dolby: None,
            }
        })
        .collect()
}

/// Pictures from one of FFmpeg's own sources.
pub fn source(filter: &str, (width, height): (usize, usize), rate: u32, count: usize) -> Vec<Picture> {
    let graph = format!("{filter}=size={width}x{height}:rate={rate}");
    let count = count.to_string();
    let raw = run("ffmpeg", &["-v", "error", "-f", "lavfi", "-i", &graph, "-frames:v", &count, "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"], &[]);
    pictures(VideoFormat { width, height, rate: (rate, 1), ..VideoFormat::default() }, &raw)
}

/// Encodes everything. With the packets come the pictures as the encoder says they turned out, in
/// the order they are shown.
pub fn encode(settings: &Settings, pictures: &[Picture]) -> (Vec<Coded>, Vec<Planes>) {
    let mut encoder = Encoder::new(settings.clone());
    encoder.keep();
    let (mut coded, mut seen) = (Vec::new(), Vec::new());
    let mut take = |encoder: &mut Encoder| {
        while let Some(one) = encoder.next_coded() {
            coded.push(one);
        }
        seen.extend(std::iter::from_fn(|| encoder.seen()));
    };
    for picture in pictures {
        encoder.push(picture, false);
        take(&mut encoder);
    }
    encoder.finish();
    take(&mut encoder);
    // The time can start over, but never inside a run of B pictures.
    let mut order: Vec<(i64, Planes)> = Vec::new();
    for one in seen {
        let swap = order.last().is_some_and(|last| one.0 < last.0 && last.0 - one.0 < 20_000);
        let back = if swap { order.iter().rev().take_while(|o| o.0 > one.0).count() } else { 0 };
        order.insert(order.len() - back, one);
    }
    (coded, order.into_iter().map(|o| o.1).collect())
}

/// The whole stream, with start codes.
pub fn stream(coded: &[Coded]) -> Vec<u8> {
    coded.iter().flat_map(Coded::annexb).collect()
}

fn join(planes: &[Planes]) -> Vec<u8> {
    planes.iter().flatten().flatten().copied().collect()
}

/// Both decoders must get exactly what the encoder says, without a single complaint.
pub fn check(coded: &[Coded], seen: &[Planes], what: &str) {
    let right = join(seen);
    assert!(coded.iter().all(|c| c.dts <= c.pts), "{what}: avkodas för sent");
    let stream = stream(coded);
    let mut decoder = Decoder::with_threads(4);
    for one in coded {
        decoder.push(&Packet { data: one.annexb(), pts: Some(one.pts as u64), ..Packet::default() });
    }
    decoder.finish();
    let (mut ours, mut times) = (Vec::new(), Vec::new());
    while let Some(output) = decoder.next() {
        assert!(!output.damaged, "{what}: skadad bild");
        times.push(output.shown.pts.unwrap() as i64);
        output.picture().write(&mut ours).unwrap();
    }
    let mut wanted: Vec<i64> = coded.iter().map(|c| c.pts).collect();
    wanted.sort();
    assert_eq!(times, wanted, "{what}: tiderna");
    same(&ours, &right, seen, &format!("{what}: vår avkodare"));
    let theirs = run("ffmpeg", &["-v", "warning", "-err_detect", "explode", "-probesize", "1G", "-f", "h264", "-i", "-", "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"], &stream);
    same(&theirs, &right, seen, &format!("{what}: FFmpeg"));
}

fn same(got: &[u8], right: &[u8], seen: &[Planes], what: &str) {
    if got == right {
        return;
    }
    let size = right.len() / seen.len().max(1);
    let at = got.iter().zip(right).position(|(a, b)| a != b).unwrap_or(got.len().min(right.len()));
    let rows = seen[0][0].len();
    panic!("{what}: {} byte i stället för {}, skiljer sig i bild {} vid byte {} (luma {rows})", got.len(), right.len(), at / size, at % size);
}

/// The error in a plane, in dB.
pub fn psnr(pictures: &[Picture], seen: &[Planes], plane: usize) -> f64 {
    let (mut sum, mut count) = (0u64, 0u64);
    for (picture, seen) in pictures.iter().zip(seen) {
        let (data, stride) = picture.bytes(plane);
        let (w, h) = picture.format.plane(plane);
        for y in 0..h {
            let (a, b) = (&data[y * stride..][..w], &seen[plane][y * w..][..w]);
            sum += a.iter().zip(b).map(|(a, b)| u64::from(a.abs_diff(*b)).pow(2)).sum::<u64>();
        }
        count += (w * h) as u64;
    }
    10.0 * (255.0 * 255.0 * count as f64 / (sum as f64).max(1.0)).log10()
}

/// The least there is in the receiver's buffer, in bits, when the stream comes
/// at `most` bits per second. It starts nine tenths full.
pub fn least(coded: &[Coded], most: u32, buffer: u32) -> f64 {
    let (mut fill, mut least) = (0.9 * f64::from(buffer), f64::MAX);
    for one in coded {
        fill -= 8.0 * one.annexb().len() as f64;
        least = least.min(fill);
        fill = (fill + f64::from(most) * one.duration as f64 / 90_000.0).min(buffer.into());
    }
    least
}
