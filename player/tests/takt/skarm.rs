//! The picture changes follow the screen's, in real time: a pretend screen at 60 Hz that holds whoever
//! draws until the next refresh, as a window does.
use super::*;

/// Plays the film and returns at which refresh each picture showed, and the error of the flashes
/// against the sound.
fn play(display: Option<f64>, adapt: bool) -> (Vec<i64>, Vec<f64>, Stats) {
    const PERIOD: f64 = 1.0 / 60.0;
    let beeps = Times::default();
    let heard = beeps.clone();
    let player = Player::new(Box::new(move || {
        let format = Format { rate: 48_000, channels: 2 };
        Box::new(Listening { inner: Silent::new(1.0), speed: 1.0, format, quiet: 1 << 20, beeps: heard })
    }));
    player.set_display(display, adapt);
    player.change(Source::File(Box::new(Cursor::new(FILM.clone()))));
    let start = Instant::now();
    let (mut swaps, mut flashes, mut dark) = (Vec::new(), Vec::new(), true);
    loop {
        assert!(start.elapsed() < Duration::from_secs(40), "spelaren fastnade");
        match player.poll(Instant::now()) {
            Poll::Show(picture) => {
                let plain = picture.plain();
                let (y, stride) = plain.bytes(0);
                let bright = y[stride * 120 + 160] > 128;
                let drawn = Instant::now();
                let number = (start.elapsed().as_secs_f64() / PERIOD).ceil();
                let swap = start + Duration::from_secs_f64(number * PERIOD);
                std::thread::sleep(swap.saturating_duration_since(Instant::now()));
                player.swapped(Some(drawn));
                swaps.push(number as i64);
                if bright && dark {
                    flashes.push(swap);
                }
                dark = !bright;
            }
            Poll::Wait(time) => std::thread::sleep(time),
            Poll::Ended => break,
        }
    }
    let beeps = beeps.lock().unwrap().clone();
    let seen = Seen { flashes, beeps, stats: player.stats(), error: player.error(), length: start.elapsed(), pts: Vec::new(), shown: Vec::new() };
    (swaps, errors(&seen), seen.stats)
}

#[test]
fn bilderna_foljer_skarmens_byten() {
    let [before, after, both] = [(None, false), (Some(60.0), false), (Some(60.0), true)].map(|(display, adapt)| {
        let (swaps, errors, stats) = play(display, adapt);
        // After two seconds the screen is known. Five pictures must always take twelve refreshes.
        let known = &swaps[50..];
        let broken = known.windows(6).filter(|w| w[5] - w[0] != 12).count();
        println!("{display:?} {adapt}: {broken} av {} femtal bröt mönstret, ms efter ljudet {errors:.1?}, {stats:?}", known.len() - 5);
        assert!(errors[1..].iter().all(|e| e.abs() < 40.0), "{errors:?}");
        broken
    });
    // A single picture in the wrong place is noticed in five groups of five.
    assert!(after <= 5 && both <= 5, "{before} före, {after} och {both} efter");
}
