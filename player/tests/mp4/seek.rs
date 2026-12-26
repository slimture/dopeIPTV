//! Hopp: rätt nyckelbild, och sedan samma paket som när filen läses rakt fram.
use super::common::{ffprobe, hash};
use super::{film, play, read};
use dopeplayer::demux::{Demuxer, mp4::Mp4Demuxer};

/// Efter varje hopp: rätt bild först, allt som följer, och ljudet i gång i tid.
pub fn check(name: &str, path: &str, data: &[u8], length: Option<u64>) {
    let (whole, all) = read(data, 65_536);
    let main = whole.tracks().iter().find(|t| t.video.is_some()).unwrap_or(&whole.tracks()[0]);
    let index = whole.tracks().iter().position(|t| t.id == main.id).unwrap().to_string();
    // Vad som är en nyckelbild kommer från ffprobe.
    let keys: Vec<(u64, String)> = ffprobe(&["-show_packets", "-select_streams", &index], path)
        .iter()
        .filter(|p| p["flags"].starts_with('K') && !p["flags"].contains('D'))
        .map(|p| ((p["pts_time"].parse::<f64>().unwrap() * 90_000.0).round() as u64, p["data_hash"].clone()))
        .collect();
    assert!(keys.len() > 3, "{name}");
    let step = keys.len().div_ceil(12);
    let mut times: Vec<u64> = keys.iter().step_by(step).flat_map(|k| [k.0.saturating_sub(2), k.0 + 1]).collect();
    times.extend((0..20).map(|n| n * 90_000 * 7 / 20));
    // I en ordning som gör att det hoppas både framåt och bakåt.
    times.sort_by_key(|t| t * 7919 % 1009);
    let mut demuxer = Mp4Demuxer::new();
    let (mut most, mut most_read) = (0, 0);
    for time in times {
        demuxer.seek(time, length);
        let jumped = play(&mut demuxer, data, 4096);
        (most, most_read) = (most.max(jumped.jumps), most_read.max(jumped.before));
        let want = keys.iter().rev().find(|k| k.0 <= time + 1).unwrap_or(&keys[0]);
        let first = jumped.packets.iter().find(|p| p.track == main.id).unwrap_or_else(|| panic!("{name} {time}: inget"));
        if main.video.is_some() {
            assert!(first.pts.unwrap().abs_diff(want.0) <= 1, "{name} {time}: {:?} mot {want:?}", first.pts);
            assert_eq!(hash(&first.data), want.1, "{name} {time}");
        }
        assert!(first.keyframe && first.discontinuity, "{name} {time}");
        for track in whole.tracks() {
            let ours: Vec<_> = jumped.packets.iter().filter(|p| p.track == track.id).collect();
            let straight: Vec<_> = all.iter().filter(|p| p.track == track.id).collect();
            assert!(ours.len() <= straight.len(), "{name} {time}");
            let tail = &straight[straight.len() - ours.len()..];
            assert!(ours.iter().zip(tail).all(|(a, b)| a.pts == b.pts && a.data == b.data), "{name} {time}");
            if track.audio.is_some() && time < 5 * 90_000 {
                assert!(ours[0].pts.unwrap() <= time.max(straight[0].pts.unwrap() + 1), "{name} {time}: ljudet börjar för sent");
            }
        }
    }
    assert_eq!((demuxer.losses, demuxer.error()), (0, None), "{name}");
    println!("{name}: {} nyckelbilder, som mest {most} hopp och {} kB till första paketet", keys.len(), most_read >> 10);
}

#[test]
fn hoppar_till_ratt_nyckelbild() {
    let x264 = "-map 0 -map 1 -c:v libx264 -preset veryfast -bf 2 -g 20 -keyint_min 5 -b:v 6M -c:a aac";
    let fragments = "-movflags empty_moov+frag_keyframe";
    let variants: Vec<(&str, String)> = vec![
        ("hopp-sist.mp4", format!("{x264} -map 2 -c:s mov_text")),
        ("hopp-forst.mp4", format!("{x264} -movflags faststart")),
        ("hopp-negativ.mp4", format!("{x264} -movflags negative_cts_offsets")),
        ("hopp-oppen.mov", "-map 0 -map 1 -c:v mpeg2video -bf 2 -c:a pcm_s16le".into()),
        ("hopp-ljud.m4a", "-map 1 -c:a aac".into()),
        ("hopp-sent.mp4", format!("{x264} -af asetpts=PTS+0.7/TB")),
        ("hopp-bitar.mp4", format!("{x264} {fragments}")),
        // Flera nyckelbilder i varje bit, och ingen i de flesta.
        ("hopp-langa.mp4", format!("{x264} -g 8 -movflags empty_moov -frag_duration 1500000")),
        ("hopp-korta.mp4", format!("{x264} -g 30 -movflags empty_moov -frag_duration 100000")),
        ("hopp-sidx.mp4", format!("{x264} {fragments}+dash+global_sidx")),
        ("hopp-dash.mp4", format!("{x264} {fragments}+dash")),
        ("hopp-skilda.mp4", format!("{x264} {fragments}+separate_moof")),
        ("hopp-blandad.mp4", format!("{x264} -movflags frag_keyframe")),
        ("hopp-ljudbitar.mp4", "-map 1 -c:a aac -movflags empty_moov -frag_duration 300000".into()),
    ];
    std::thread::scope(|scope| {
        for part in variants.chunks(3) {
            scope.spawn(move || {
                for (name, args) in part {
                    let file = film(name, args);
                    let data = file.read();
                    check(name, &file.0, &data, Some(data.len() as u64));
                    // Utan registret sist måste filen letas igenom.
                    let Some(index) = data.windows(4).rposition(|w| w == b"mfra") else { continue };
                    check(&format!("{name} utan register"), &file.0, &data[..index - 4], Some(index as u64 - 4));
                    check(&format!("{name} utan längd"), &file.0, &data, None);
                }
            });
        }
    });
}
