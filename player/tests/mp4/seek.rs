//! Seeking: the right key frame, and then the same packets as when the file is read straight ahead.
use super::common::{ffprobe, hash};
use super::{film, play, read};
use dopeplayer::demux::{Demuxer, auto::Auto, mp4::Mp4Demuxer};

/// After every seek: the right picture first, everything that follows, and the sound running in time.
pub fn check(name: &str, path: &str, data: &[u8], length: Option<u64>) {
    let (whole, all) = read(data, 65_536);
    let main = whole.tracks().iter().find(|t| t.video.is_some()).unwrap_or(&whole.tracks()[0]);
    let index = whole.tracks().iter().position(|t| t.id == main.id).unwrap().to_string();
    // What is a key frame comes from ffprobe.
    let keys: Vec<(u64, String)> = ffprobe(&["-show_packets", "-select_streams", &index], path)
        .iter()
        .filter(|p| p["flags"].starts_with('K') && !p["flags"].contains('D'))
        .map(|p| ((p["pts_time"].parse::<f64>().unwrap() * 90_000.0).round() as u64, p["data_hash"].clone()))
        .collect();
    assert!(keys.len() > 3, "{name}");
    let step = keys.len().div_ceil(12);
    let mut times: Vec<u64> = keys.iter().step_by(step).flat_map(|k| [k.0.saturating_sub(2), k.0 + 1]).collect();
    times.extend((0..20).map(|n| n * 90_000 * 7 / 20));
    // In an order that makes it seek both forward and backward.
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
        // Several key frames in each fragment, and none in most.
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
                    // Without the index at the end the file has to be searched through.
                    let Some(index) = data.windows(4).rposition(|w| w == b"mfra") else { continue };
                    check(&format!("{name} utan register"), &file.0, &data[..index - 4], Some(index as u64 - 4));
                    check(&format!("{name} utan längd"), &file.0, &data, None);
                }
            });
        }
    });
}

/// Picture and sound in files of their own with the index first, as on the web. The index says enough: every
/// seek goes straight to the right fragment, and nothing is fetched twice.
#[test]
fn ett_hopp_racker_med_index() {
    let bits = "-movflags empty_moov+default_base_moof+dash+global_sidx";
    for (name, args) in [
        ("ett-bild.mp4", format!("-map 0 -c:v libx264 -preset veryfast -bf 2 -g 25 -keyint_min 25 -b:v 6M {bits}+frag_keyframe")),
        ("ett-ljud.m4a", format!("-map 1 -c:a aac {bits} -frag_duration 1000000")),
        ("ett-bada.mp4", format!("-map 0 -map 1 -c:v libx264 -preset veryfast -bf 2 -g 25 -keyint_min 25 -c:a aac {bits}+frag_keyframe")),
    ] {
        let file = film(name, &args);
        let data = file.read();
        check(name, &file.0, &data, Some(data.len() as u64));
        let mut demuxer = read(&data, 65_536).0;
        let jumps: Vec<usize> = [4.5, 1.2, 3.02, 0.5, 5.0].iter().map(|time| {
            demuxer.seek((time * 90_000.0) as u64, Some(data.len() as u64));
            play(&mut demuxer, &data, 4096).jumps
        }).collect();
        println!("{name}: {jumps:?}");
        assert!(jumps.iter().all(|&n| n == 1), "{name}: {jumps:?}");
    }
}

/// The length is looked up at the end of a file in fragments, and what is playing notices nothing.
#[test]
fn langden_pa_en_fil_i_bitar() {
    let x264 = "-map 0 -map 1 -c:v libx264 -preset veryfast -bf 2 -g 20 -keyint_min 5 -c:a aac";
    let cut = |data: &[u8]| data[..data.windows(4).rposition(|w| w == b"mfra").unwrap() - 4].to_vec();
    let untimed = |data: &[u8]| {
        let mut data = data.to_vec();
        while let Some(at) = data.windows(4).position(|w| w == b"tfdt") {
            data[at..at + 4].copy_from_slice(b"free");
        }
        data
    };
    let mut wrong = Vec::new();
    for (name, args) in [
        ("langd.mp4", format!("{x264} -b:v 6M -movflags empty_moov+frag_keyframe")),
        ("langd-hog.mp4", format!("{x264} -g 25 -keyint_min 25 -vf noise=alls=60:allf=t,scale=960:720 -b:v 40M -movflags empty_moov+frag_keyframe")),
        ("langd-skilda.mp4", format!("{x264} -movflags empty_moov+frag_keyframe+separate_moof")),
        ("langd-blandad.mp4", format!("{x264} -movflags frag_keyframe")),
        ("langd-dash.mp4", format!("{x264} -movflags empty_moov+frag_keyframe+dash")),
        ("langd-ljud.mp4", "-map 1 -c:a aac -movflags empty_moov -frag_duration 300000".into()),
        ("langd-kortbild.mp4", format!("{x264} -vf trim=0:4 -movflags empty_moov+frag_keyframe")),
        ("langd-kortljud.mp4", format!("{x264} -af atrim=0:4 -movflags empty_moov+frag_keyframe")),
        ("langd-kort.mp4", format!("{x264} -t 2 -movflags empty_moov+frag_keyframe")),
    ] {
        let file = film(name, &args);
        let data = file.read();
        let end = |p: &std::collections::HashMap<String, String>| Some(p["pts_time"].parse::<f64>().ok()? + p["duration_time"].parse::<f64>().ok()?);
        let right = ffprobe(&["-show_packets"], &file.0).iter().filter_map(end).fold(0.0, f64::max);
        for (kind, data) in [("", data.clone()), (" utan register", cut(&data)), (" utan tider", untimed(&data))] {
            let mut demuxer = Auto::new(Some(data.len() as u64), Default::default());
            let mut fed = 0;
            let played = super::play_from(&mut demuxer, 65_536, |at| {
                let part = data.get(at as usize..data.len().min(at as usize + 65_536)).unwrap_or(&[]).to_vec();
                fed += part.len();
                part
            });
            let ours = demuxer.duration().map(|d| d as f64 / 90_000.0);
            println!("{name}{kind}: {ours:?} mot {right:.3}, {} hopp, {} kB läst av {}", played.jumps, fed >> 10, data.len() >> 10);
            if ours.is_none_or(|o| (o - right).abs() > 0.03) || played.jumps > 4 {
                wrong.push(format!("{name}{kind}"));
            }
            // Straight ahead, like a live stream: no seek and no length, but the same packets.
            let mut live = Auto::new(None, Default::default());
            let straight = play(&mut live, &data, 65_536);
            assert_eq!((straight.jumps, live.duration()), (0, None), "{name}{kind}");
            assert!(straight.packets == played.packets, "{name}{kind}: andra paket");
        }
    }
    assert_eq!(wrong, [""; 0]);
}
