//! En film som görs om på väg till en fil, avkodad på låtsaskortet. Kodaren gör alltid lika
//! av lika bilder, så filen ska bli byte för byte som när programvaran avkodar.
use crate::gpu::{cards, drivrutin::{Fail, Setup}};
use crate::tools::encode;
use dopeplayer::demux::keys::Keys;
use dopeplayer::player::Source;
use dopeplayer::record::{Goal, Options, Phase, Pictures, Way, start_as};
use dopeplayer::video::card::Choice;
use std::io::Cursor;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const LONG: Duration = Duration::from_secs(600);

fn remade(name: &str, film: &[u8], card: Choice) -> (Vec<u8>, Vec<String>) {
    let all = Arc::new(Mutex::new(Vec::new()));
    let to = all.clone();
    let goal = Goal::Flow(Box::new(move |_, data| {
        to.lock().unwrap().extend_from_slice(data.unwrap());
        true
    }));
    let pictures = Pictures { way: Some(Way::H264), height: Some(96), threads: Some(2), card, ..Pictures::default() };
    let recording = start_as(vec![Source::File(Box::new(Cursor::new(film.to_vec())))], goal, Keys::default(), Options { pictures, ..Options::default() }).unwrap();
    let begun = Instant::now();
    while !recording.is_over() {
        assert!(begun.elapsed() < Duration::from_secs(60), "{name}: {:?}", recording.status());
        std::thread::sleep(Duration::from_millis(5));
    }
    let status = recording.finish();
    assert_eq!((status.phase, &status.error), (Phase::Done, &None), "{name}: {status:?}");
    let file = std::mem::take(&mut *all.lock().unwrap());
    (file, status.notes.into_iter().map(|n| n.2).collect())
}

#[test]
fn kortet_och_programvaran_ger_samma_fil() {
    let film = encode("testsrc2=size=320x180:rate=25", 90, &["-x264-params", "bframes=2:keyint=15:ref=3"]);
    let (right, said) = remade("ratt", &film, Choice::No);
    assert!(right.len() > 10_000 && !said.iter().any(|n| n.contains("avkodas")), "{said:?}");
    // Också när kortet försvinner mitt i, eller inte vill från början.
    for (name, fail) in [("hel", None), ("tappas", Some((Fail::Decode, 20))), ("nekar", Some((Fail::Create, 0)))] {
        let cards = cards(LONG, move |_| Setup { fail, ..Setup::default() });
        let (ours, said) = remade(name, &film, cards.choice.clone());
        println!("{name}: {said:?}");
        let on_card = cards.sound(name);
        assert_eq!(on_card >= 90, fail.is_none(), "{name}: {on_card}");
        assert!(said.iter().any(|n| n.contains(if fail.is_none() { "på grafikkortet" } else { "i programvara" })), "{name}: {said:?}");
        assert!(ours == right, "{name}: {} mot {}", ours.len(), right.len());
    }
}
