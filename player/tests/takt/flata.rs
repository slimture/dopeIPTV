//! Deinterlacing through the whole player: an interleaved stream that claims to be progressive.
use super::*;
use dopeplayer::player::Deinterlace;

/// How combed the picture is: how much every other row differs from those next to it.
fn combs(picture: &Arc<dopeplayer::video::Picture>) -> f64 {
    let plain = picture.plain();
    let (y, stride) = plain.bytes(0);
    let at = |x: usize, line: usize| i32::from(y[line * stride + x]);
    let sum: i32 = (10..230).flat_map(|line| (0..320).map(move |x| (x, line))).map(|(x, line)| {
        let (a, b, c) = (at(x, line - 1), at(x, line), at(x, line + 1));
        ((b - a).min(b - c)).max((a - b).min(c - b)).max(0)
    }).sum();
    f64::from(sum) / (220.0 * 320.0)
}

#[test]
fn alltid_nar_strommen_sager_fel() {
    // The fields are woven, but the encoder is not told.
    let args = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=50:duration=3", "-vf", "tinterlace=interleave_top,setfield=prog,fps=25",
        "-pix_fmt", "yuv420p", "-c:v", "mpeg2video", "-q:v", "2", "-g", "12", "-f", "mpegts"];
    let film = ffmpeg(&args, &[]);
    let play = |wanted| {
        let player = Player::new(Box::new(|| Box::new(Silent::new(1.0))));
        player.deinterlace(wanted);
        player.change(Source::File(Box::new(Cursor::new(film.clone()))));
        let (mut count, mut comb, start) = (0, 0.0, Instant::now());
        loop {
            assert!(start.elapsed() < Duration::from_secs(30));
            match player.poll(Instant::now()) {
                Poll::Show(picture) => (count, comb) = (count + 1, comb + combs(&picture)),
                Poll::Wait(time) => std::thread::sleep(time),
                Poll::Ended => break,
            }
        }
        (count + player.stats().dropped as i32, comb / f64::from(count))
    };
    let [no, auto, always] = [Deinterlace::No, Deinterlace::Auto, Deinterlace::Always].map(play);
    println!("bilder och kam: av {no:?}, auto {auto:?}, alltid {always:?}");
    assert_eq!((no.0, auto.0), (75, 75), "strömmen säger att allt är helt");
    assert_eq!(always.0, 150);
    assert!(always.1 < auto.1 / 2.0);
}
