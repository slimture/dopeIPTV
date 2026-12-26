//! När disken är full, när filen finns och när programmet dör mitt i.
use super::avbrott::channel;
use super::format::clean;
use super::common::Temp;
use super::server::Server;
use super::{FILM, Keys, film, lines, net, record, same, sound, wait, whole};
#[cfg(target_os = "linux")]
use dopeplayer::record::Phase;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

#[cfg(target_os = "linux")]
#[test]
fn full_disk_ar_ett_tydligt_fel() {
    let data = film(3, FILM);
    let recording = record::start(whole(&data), "/dev/full", Keys::default(), &[]).unwrap();
    wait("full disk", &recording, |_| false);
    let status = recording.finish();
    assert_eq!((status.phase, status.error.as_deref(), status.bytes), (Phase::Failed, Some("disken är full"), 0));
}

#[test]
fn skriver_inte_over_en_film() {
    let file = Temp::with("finns.ts", b"en film");
    assert_eq!(record::start(whole(&[]), &file.0, Keys::default(), &[]).err().unwrap(), "filen finns redan");
    assert_eq!(file.read(), b"en film");
}

/// Körs bara som ett eget program, av provet nedan.
#[test]
#[ignore = "körs av programmet_dor_mitt_i"]
fn barnet_som_dor() {
    let Ok(address) = std::env::var("PROV_ADRESS") else { return };
    let recording = record::start(net(&address), &std::env::var("PROV_FIL").unwrap(), Keys::default(), &[]).unwrap();
    wait("barnet", &recording, |_| false);
}

#[test]
fn programmet_dor_mitt_i() {
    std::thread::scope(|scope| {
        for end in ["ts", "mp4", "mkv"] {
            scope.spawn(move || dor(end));
        }
    });
}

fn dor(end: &str) {
    const SPEED: f64 = 2.0;
    let data = film(20, FILM);
    let from = Temp::with(&format!("fran-dod-{end}.ts"), &data);
    let server = Server::single(move |_, s| channel(s, &data, Instant::now(), SPEED, 0.0, 20.0));
    let to = Temp::new(&format!("till-dod.{end}"));
    let mut child = Command::new(std::env::current_exe().unwrap())
        .args(["--ignored", "--exact", "disken::barnet_som_dor"])
        .envs([("PROV_ADRESS", server.url("/1.ts")), ("PROV_FIL", to.0.clone())])
        .stdout(Stdio::null())
        .spawn()
        .unwrap();
    let begun = Instant::now();
    std::thread::sleep(Duration::from_secs(5));
    child.kill().unwrap(); // SIGKILL: inget hinner städas.
    child.wait().unwrap();
    let sent = begun.elapsed().as_secs_f64() * SPEED;
    if end == "ts" { sound("död", &to.0) } else { clean("död", &to.0) }
    // Det som hann fram är orört, så när som på det allra sista.
    let (mut right, mut ours) = (lines(&from.0), lines(&to.0));
    let start = right[0].pieces[0].pts.unwrap();
    for (right, ours) in right.iter_mut().zip(&mut ours) {
        if end == "ts" {
            ours.pieces.pop();
        }
        assert!(ours.pieces.len() > 50);
        right.pieces.retain(|p| p.pts.unwrap() >= start - 90);
        right.pieces.truncate(ours.pieces.len());
    }
    if end == "ts" {
        same("död", &right, &ours);
    } else {
        // Ljudet är delat i ramar, så där jämförs bara tiden.
        assert!(ours[0].pieces.iter().zip(&right[0].pieces).all(|(a, b)| a.key == b.key));
        let long = |line: &super::Line| line.pieces.last().unwrap().pts.unwrap() - line.pieces[0].pts.unwrap();
        assert!((long(&ours[0]) - long(&ours[1])).abs() < 90_000, "{} {}", long(&ours[0]), long(&ours[1]));
    }
    let kept = ours[0].pieces.len() as f64 / 25.0;
    println!("{end}: sändes högst {sent:.1} s, {kept:.1} s fanns i filen");
    assert!(sent - kept < 3.0 * SPEED, "{sent} {kept}");
}
