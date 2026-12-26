//! Paket som försvinner på vägen: det som kom fram av bilden ska synas, och
//! bilden ska fortsätta rulla. FFmpeg gör strömmarna.
use dopeplayer::demux::{Codec, Demuxer, Packet, ts::TsDemuxer};
use dopeplayer::video::{Decoder, Picture};
use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::Duration;

mod common;
#[path = "common/kort.rs"]
mod kort;
use common::ffmpeg;

const PACKET: usize = 188;
const PICTURES: usize = 75;

fn stream(options: &[&str]) -> Vec<u8> {
    let mut args = vec!["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=3", "-an", "-pix_fmt", "yuv420p", "-g", "25", "-bf", "2"];
    args.extend(options);
    args.extend(["-f", "mpegts"]);
    ffmpeg(&args, &[])
}

fn packets(ts: &[u8]) -> (Decoder, Vec<Packet>) {
    let mut demuxer = TsDemuxer::new();
    demuxer.push(ts);
    demuxer.finish();
    let track = demuxer.tracks()[0].clone();
    let packets = std::iter::from_fn(|| demuxer.next_packet()).filter(|p| p.track == track.id).collect();
    (Decoder::new(track.codec, &track.private).unwrap(), packets)
}

fn play(ts: &[u8]) -> Vec<Arc<Picture>> {
    let (mut decoder, packets) = packets(ts);
    let mut pictures = Vec::new();
    for packet in &packets {
        decoder.push(packet);
        pictures.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    }
    decoder.finish();
    pictures.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    pictures
}

fn bytes(picture: &Picture) -> Vec<u8> {
    let mut out = Vec::new();
    picture.write(&mut out).unwrap();
    out
}

/// Så mycket skiljer bilderna i snitt, av 255.
fn error(a: &[u8], b: &[u8]) -> f64 {
    let sum: u64 = a.iter().zip(b).map(|(&a, &b)| u64::from(a.abs_diff(b))).sum();
    sum as f64 / a.len() as f64
}

/// Tar bort ett paket i taget, jämnt spritt över strömmen, och svarar hur
/// många bilder som kom i sämsta fallet och hur fel de var i snitt.
fn lose(name: &str, options: &[&str]) {
    let ts = stream(options);
    let whole: Vec<_> = play(&ts).iter().map(|p| (p.pts, bytes(p))).collect();
    assert_eq!(whole.len(), PICTURES, "{name}");
    // Tabellerna och första bilden måste finnas för att något ska gå att laga.
    let count = ts.len() / PACKET;
    let (mut least, mut wrong, mut tried, mut marked) = (usize::MAX, 0.0, 0, 0);
    for at in (count / 4..count).step_by(count / 24) {
        let cut = [&ts[..at * PACKET], &ts[(at + 1) * PACKET..]].concat();
        let played = play(&cut);
        least = least.min(played.len());
        for picture in &played {
            let Some((_, same)) = whole.iter().find(|w| w.0 == picture.pts) else { continue };
            let found = bytes(picture);
            // En bild som inte är märkt ska vara helt rätt.
            assert!(picture.damaged || found == *same, "{name}: {at} {:?}", picture.pts);
            if picture.damaged {
                (wrong, marked) = (wrong + error(&found, same), marked + 1);
            }
        }
        tried += 1;
    }
    let wrong = wrong / f64::from(marked.max(1));
    println!("{name}: {tried} luckor, minst {least} av {PICTURES} bilder, {marked} märkta med i snitt {wrong:.2} av 255 fel");
    // Var paketet det första i bilden är den borta, annars inte.
    assert!(least >= PICTURES - 1, "{name}: {least}");
    assert!(marked > 0 && wrong < 8.0, "{name}: {marked} {wrong}");
}

#[test]
fn mpeg2() {
    lose("MPEG-2", &["-c:v", "mpeg2video", "-q:v", "4"]);
}

#[test]
fn h264_en_skiva() {
    lose("H.264, en skiva", &["-c:v", "libx264", "-preset", "fast", "-b:v", "3M"]);
}

#[test]
fn h264_flera_skivor() {
    lose("H.264, fyra skivor", &["-c:v", "libx264", "-preset", "fast", "-b:v", "3M", "-x264-params", "slices=4"]);
}

#[test]
fn hevc() {
    lose("HEVC", &["-c:v", "libx265", "-preset", "fast", "-b:v", "3M", "-x265-params", "log-level=none"]);
}

/// Samma luckor med ett låtsaskort: det ska få de skadade bilderna, och
/// bilden ska rulla vidare där också.
fn lose_on_card(name: &str, codec: Codec, options: &[&str]) {
    let ts = stream(options);
    let count = ts.len() / PACKET;
    let (mut least, mut card, mut left) = (usize::MAX, 0, 0);
    for at in (count / 4..count).step_by(count / 12) {
        let cut = [&ts[..at * PACKET], &ts[(at + 1) * PACKET..]].concat();
        let log = Arc::new(kort::Log::default());
        let choice = kort::choice(&log, Duration::from_secs(600), |_| None);
        let (pictures, routes) = kort::play(codec, &[], &packets(&cut).1, &choice, Duration::ZERO);
        kort::sound(&log);
        least = least.min(pictures.len());
        card += log.decoded.load(Ordering::Relaxed);
        left += routes.len() - 1;
    }
    println!("{name} på kortet: minst {least} av {PICTURES} bilder, {card} på kortet, {left} byten till programvaran");
    assert!(least >= PICTURES - 1 && left == 0, "{name}: {least} {left}");
}

#[test]
fn h264_pa_kortet() {
    lose_on_card("H.264, en skiva", Codec::H264, &["-c:v", "libx264", "-preset", "fast", "-b:v", "3M"]);
    lose_on_card("H.264, fyra skivor", Codec::H264, &["-c:v", "libx264", "-preset", "fast", "-b:v", "3M", "-x264-params", "slices=4"]);
}

#[test]
fn hevc_pa_kortet() {
    lose_on_card("HEVC", Codec::Hevc, &["-c:v", "libx265", "-preset", "fast", "-b:v", "3M", "-x265-params", "log-level=none"]);
}
