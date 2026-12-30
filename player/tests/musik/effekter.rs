//! Equalizer, night mode, volume and ReplayGain against ffmpeg, and through the whole player.
use crate::common::{Temp, ffmpeg};
use crate::verktyg::*;
use dopeplayer::audio::effects::{BANDS, Effects, Wanted};
use dopeplayer::audio::mp2::Format;
use dopeplayer::player::Even;

const FORMAT: Format = Format { rate: 48_000, channels: 2 };

fn floats(raw: &[u8]) -> Vec<f32> {
    raw.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect()
}

fn bytes(pcm: &[f32]) -> Vec<u8> {
    pcm.iter().flat_map(|v| v.to_le_bytes()).collect()
}

/// The sound through ffmpeg's filter, in floats all the way.
fn filtered(pcm: &[f32], filter: &str, name: &str) -> Vec<f32> {
    let input = Temp::with(name, &bytes(pcm));
    floats(&ffmpeg(&["-f", "f32le", "-ar", "48000", "-ac", "2", "-i", &input.0, "-af", filter, "-f", "f32le"], &[]))
}

fn ours(pcm: &[f32], wanted: &Wanted) -> Vec<f32> {
    let (mut effects, mut pcm) = (Effects::new(wanted.volume), pcm.to_vec());
    pcm.chunks_mut(2 * 1024).for_each(|part| effects.run(FORMAT, wanted, part, |_| ()));
    pcm
}

/// The level in decibels for each piece of that many frames.
fn levels(pcm: &[f32], size: usize) -> Vec<f64> {
    let power = |part: &[f32]| part.iter().map(|v| f64::from(*v).powi(2)).sum::<f64>() / part.len() as f64;
    pcm.chunks_exact(2 * size).map(|part| 10.0 * power(part).max(1e-12).log10()).collect()
}

/// How strong a tone is, in decibels.
fn strength(pcm: &[f32], hz: f64) -> f64 {
    let (mut re, mut im) = (0.0, 0.0);
    for (n, frame) in pcm.chunks_exact(2).enumerate() {
        let (sin, cos) = (std::f64::consts::TAU * hz * n as f64 / 48_000.0).sin_cos();
        (re, im) = (re + f64::from(frame[0]) * cos, im + f64::from(frame[0]) * sin);
    }
    10.0 * (re * re + im * im).log10()
}

#[test]
fn equalizern_har_samma_kurva_som_ffmpeg() {
    // Quiet, so that the limiter never has to do anything. A spike has all tones equally strong.
    let mut click = vec![0.0f32; 2 * 48_000];
    (click[2 * 200], click[2 * 200 + 1]) = (0.05, 0.05);
    let choices: [[f32; 10]; 3] =
        [[6.0, -4.0, 3.0, 0.0, -12.0, 12.0, 2.5, -6.0, 9.0, -3.0], [12.0; 10], [0.0, 0.0, 0.0, 0.0, 0.0, 12.0, 0.0, 0.0, 0.0, 0.0]];
    for (n, bands) in choices.into_iter().enumerate() {
        let filter: Vec<String> = BANDS.iter().zip(bands).map(|(hz, g)| format!("equalizer=f={hz}:width_type=o:width=1:g={g}")).collect();
        let theirs = filtered(&click, &filter.join(","), &format!("eq{n}"));
        let ours = ours(&click, &Wanted { bands, ..Wanted::default() });
        // The limiter waits for 2.5 ms, which does not change the level.
        let (mut most, mut at) = (0.0f64, 0.0);
        for step in 0..60 {
            let hz = 20.0 * 1000f64.powf(f64::from(step) / 60.0);
            let off = (strength(&ours, hz) - strength(&theirs, hz)).abs();
            (most, at) = if off > most { (off, hz) } else { (most, at) };
        }
        println!("equalizer {n}: högst {most:.5} dB från ffmpeg, vid {at:.0} Hz");
        assert!(most < 0.05, "{n}: {most} dB vid {at} Hz");
    }
}

#[test]
fn nattlaget_trycker_ihop_som_ffmpeg() {
    // Speech at broadcast level, ads, silence and a bang.
    let parts = [(6.0, 0.06), (10.0, 0.5), (4.0, 0.02), (0.3, 0.95), (12.0, 0.06), (5.0, 0.3)];
    let mut pcm = Vec::new();
    for (length, level) in parts {
        for _ in 0..(length * 48_000.0) as usize {
            let t = (pcm.len() / 2) as f64 / 48_000.0;
            let wave = 0.6 * (t * 220.0 * 6.283).sin() + 0.4 * (t * 1730.0 * 6.283).sin();
            pcm.extend([(level * wave) as f32, (level * 0.8 * wave) as f32]);
        }
    }
    let filter = "acompressor=threshold=0.133:ratio=4:attack=2000:release=9000:knee=1:detection=rms,\
                  acompressor=threshold=0.25:ratio=8:attack=50:release=1000:knee=1:detection=rms,\
                  acompressor=threshold=0.35:ratio=20:attack=5:release=400:knee=1:detection=rms";
    let theirs = filtered(&pcm, filter, "natt");
    let ours = ours(&pcm, &Wanted { night: true, ..Wanted::default() });
    let step = 4800;
    let (before, a, b) = (levels(&pcm, step), levels(&ours, step), levels(&theirs, step));
    let off: Vec<f64> = a.iter().zip(&b).map(|(a, b)| (a - b).abs()).collect();
    let most = off.iter().copied().fold(0.0, f64::max);
    let mean = off.iter().sum::<f64>() / off.len() as f64;
    let down = before.iter().zip(&a).map(|(x, y)| x - y).fold(0.0, f64::max);
    println!("nattläge: sänker som mest {down:.1} dB, skillnad mot ffmpeg {mean:.2} dB i snitt och {most:.2} som mest");
    assert!(down > 5.0 && mean < 0.5 && most < 1.5);
    // Ordinary speech is not touched, and nothing gets louder.
    assert!((0..55).all(|n| (a[n] - before[n]).abs() < 0.01));
    assert!(a.iter().zip(&before).all(|(a, b)| *a < b + 0.01));
}

/// Plays to the end and returns what reached the audio device.
fn play(data: &[u8], set: impl FnOnce(&Playing)) -> Vec<f32> {
    let playing = Playing::new();
    set(&playing);
    playing.player.change(source(data));
    playing.until(|_| true);
    playing.pcm()
}

#[test]
fn replaygain_foljer_taggarna() {
    let wav = music(2.0, 48_000);
    let tags = ["-c:a", "flac", "-metadata", "REPLAYGAIN_TRACK_GAIN=-6.02 dB", "-metadata", "REPLAYGAIN_TRACK_PEAK=0.5", "-metadata", "REPLAYGAIN_ALBUM_GAIN=+20 dB", "-metadata", "REPLAYGAIN_ALBUM_PEAK=0.8"];
    let song = file("styrka.flac", &wav, &tags);
    let plain = play(&song, |_| {});
    let level = |pcm: &[f32]| pcm.iter().map(|v| f64::from(*v).powi(2)).sum::<f64>().sqrt() / plain.iter().map(|v| f64::from(*v).powi(2)).sum::<f64>().sqrt();
    let track = level(&play(&song, |p| p.player.set_replaygain(Some(Even::Track))));
    let album = level(&play(&song, |p| p.player.set_replaygain(Some(Even::Album))));
    println!("replaygain: {track:.4} och {album:.4}");
    // The album is ten times too quiet according to the file, but the peak only allows 1/0.8.
    assert!((track - 0.5).abs() < 0.001 && (album - 1.25).abs() < 0.001);
}

/// The app's side music: a player with effects must not be heard in the other.
#[test]
fn effekterna_galler_bara_sin_egen_spelare() {
    let song = file("sida.flac", &music(3.0, 48_000), &["-c:a", "flac"]);
    let alone = play(&song, |_| {});
    let (main, side) = std::thread::scope(|scope| {
        let main = scope.spawn(|| play(&song, |_| {}));
        let side = scope.spawn(|| {
            play(&song, |p| {
                p.player.set_equalizer([12.0; 10]);
                p.player.set_night_mode(true);
                p.player.set_volume(1.5);
            })
        });
        (main.join().unwrap(), side.join().unwrap())
    });
    // With assert_eq the whole song would have been printed.
    assert!(main == alone, "huvudspelaren ändrades");
    let right = reference(&song, "sida");
    println!("{} prov av {}, {:?}", alone.len(), right.len(), worst(&alone, &right));
    // The start is faded in, and then everything passes untouched.
    assert!(alone.len() == right.len() && alone[2048..] == right[2048..], "utan val ska ljudet gå orört");
    let peak = side.iter().fold(0.0f32, |m, v| m.max(v.abs()));
    println!("sidan: topp {peak}");
    assert!(side != alone && peak <= 1.0 && peak > 0.5);
}

/// What is drawn is what is heard, also when more is waiting in the audio device.
#[test]
fn bilden_av_ljudet_foljer_det_som_hors() {
    use crate::common::ffmpeg;
    // One second with a low tone, then a high one.
    let graph = "aevalsrc=exprs='0.5*sin(2*PI*if(lt(t,1),200,4000)*t)':s=48000:d=2";
    let song = file("tva-toner.flac", &ffmpeg(&["-f", "lavfi", "-i", graph, "-ac", "2", "-f", "wav"], &[]), &["-c:a", "flac"]);
    let playing = Playing::new();
    playing.player.set_volume(0.1);
    playing.player.change(source(&song));
    let (mut switch, mut unseen) = (None, 0.0);
    let mut slowest = std::time::Duration::ZERO;
    playing.until(|p| {
        let mut bands = [0.0; 24];
        let since = std::time::Instant::now();
        let before = p.position();
        let rate = p.scope(&mut bands, &mut [[0.0; 2]; 512]);
        slowest = slowest.max(since.elapsed());
        let loudest = (0..24).max_by(|a, b| bands[*a].total_cmp(&bands[*b])).unwrap();
        if rate > 0 && loudest > 16 && bands[loudest] > -12.0 {
            switch = switch.or(p.position());
        } else if switch.is_none() {
            unseen = before.unwrap_or(unseen);
        }
        true
    });
    println!("den höga tonen syns vid {switch:?} och inte vid {unseen}, den långsammaste frågan tog {slowest:?}");
    // Half the window must have had time to get the new tone. If the computer is busy a long time can pass
    // between two questions, so what counts is the last time the tone was not seen.
    assert!(switch.unwrap() >= 1.0 && unseen < 1.12, "{switch:?}, inte vid {unseen}");
}
