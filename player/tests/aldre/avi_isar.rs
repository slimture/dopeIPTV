//! AVI where the audio is far from the video, and AVI with text files in it.
use super::avi::{check_against, opendml};
use super::bygge::{gab2, rebuild, unmixed};
use super::common::{Temp, ffmpeg, ffprobe};
use super::tid;
use super::{Drive, SECOND, film, random, straight};
use dopeplayer::demux::{Codec, Demuxer, Packet, auto::Auto};
use dopeplayer::text::{Content, Decoder, Event};
use std::time::Duration;

fn by_track(packets: &[Packet], track: u32) -> Vec<(Option<u64>, &[u8])> {
    packets.iter().filter(|p| p.track == track).map(|p| (p.pts, &p.data[..])).collect()
}

/// Everything in file order, from a source that cannot be seeked in.
fn forward(data: &[u8]) -> Vec<Packet> {
    let mut demuxer = Auto::new(None, Default::default());
    demuxer.push(data);
    demuxer.finish();
    assert!(demuxer.jump().is_none());
    std::iter::from_fn(|| demuxer.next_packet()).collect()
}

/// Everything comes, and the tracks go side by side. Returns the largest distance in seconds.
fn check_together(name: &str, data: &[u8], right: &[Packet], apart: f64) -> (usize, usize) {
    let mut drive = Drive::new(data);
    let ours = drive.rest();
    let tracks: Vec<u32> = drive.demuxer.tracks().iter().map(|t| t.id).collect();
    let mut at = vec![0u64; tracks.len()];
    let mut worst = 0;
    for packet in &ours {
        at[packet.track as usize - 1] = packet.pts.unwrap();
        worst = worst.max(at.iter().max().unwrap() - at.iter().min().unwrap());
    }
    for &track in &tracks {
        assert!(by_track(&ours, track) == by_track(right, track), "{name}: spår {track}");
    }
    let worst = worst as f64 / SECOND as f64;
    println!("{name}: som mest {worst:.1} s isär, {} hopp, {:.2} gånger filen läst", drive.jumps, drive.bytes as f64 / data.len() as f64);
    assert!(worst < apart, "{name}: {worst}");
    assert!(!ours.iter().any(|p| p.discontinuity), "{name}");
    (drive.jumps, drive.bytes)
}

#[test]
fn ljud_langt_fran_bilden() {
    std::thread::scope(|scope| {
        for (name, args) in [
            ("isär-ac3.avi", "-map 0 -map 1 -c:v mpeg4 -bf 2 -g 25 -b:v 2M -c:a ac3"),
            ("isär-mp3.avi", "-map 0 -map 1 -c:v mpeg4 -g 25 -b:v 2M -c:a libmp3lame -q:a 4"),
            ("isär-två.avi", "-map 0 -map 1 -map 1 -c:v mpeg4 -g 25 -b:v 2M -c:a:0 pcm_s16le -c:a:1 mp2"),
        ] {
            scope.spawn(move || {
                let mixed = film(name, 60, args).read();
                let right = straight(&mixed, 65_536).1;
                for sound_first in [false, true] {
                    let name = format!("{name}, {} först", if sound_first { "ljudet" } else { "bilden" });
                    let data = unmixed(&mixed, sound_first);
                    // Once per eight seconds and stream, and the way to the index.
                    let (jumps, bytes) = check_together(&name, &data, &right, 9.0);
                    assert!(jumps < 40 && bytes < data.len() * 2, "{name}");
                    assert!(check_against(&name, &data, &mixed, 60).0 < 40);
                    if !name.contains("två") {
                        let parts = opendml(&data, 3);
                        check_together(&format!("{name}, OpenDML"), &parts, &right, 9.0);
                        check_against(&format!("{name}, OpenDML"), &parts, &mixed, 60);
                    }
                    // Where seeking is not possible everything comes anyway, in file order.
                    assert_eq!(forward(&data).len(), right.len());
                    // Without an index too, and with one that points wrong.
                    let index = data.windows(4).rposition(|w| w == b"idx1").unwrap();
                    check_together(&format!("{name}, utan register"), &data[..index], &right, 61.0);
                    let mut wrong = data.clone();
                    for entry in wrong[index + 8..].chunks_exact_mut(16) {
                        let at = u32::from_le_bytes(entry[8..12].try_into().unwrap());
                        entry[8..12].copy_from_slice(&(at + 6).to_le_bytes());
                    }
                    let ours = Drive::new(&wrong).rest();
                    assert!(ours.len() >= right.len(), "{name}: {} {}", ours.len(), right.len());
                }
            });
        }
    });
}

/// An ordinary file must never seek, not even when one of the audio tracks ends early.
#[test]
fn varvade_filer_hoppar_inte() {
    let mixed = film("varvad.avi", 30, "-map 0 -map 1 -map 1 -c:v mpeg4 -g 25 -c:a mp2").read();
    let right = straight(&mixed, 65_536).1;
    let mut drive = Drive::new(&mixed);
    assert!(drive.rest() == right && drive.jumps == 0);
    let short = rebuild(&mixed, &[], |chunks| {
        let mut left = 200;
        chunks.retain(|c| c.0 != 2 || { left -= 1; left > 0 });
    });
    let right = forward(&short);
    let mut drive = Drive::new(&short);
    let ours = drive.rest();
    println!("ett ljud slutar i förtid: {} hopp", drive.jumps);
    assert!(ours == right);
    assert!(drive.jumps <= 2);
}

const SRT: &str = "\u{feff}1\r\n00:00:01,000 --> 00:00:02,500\r\nHej <i>på</i> dig\r\n\r\n2\r\n00:00:03,000 --> 00:00:13,250\r\nTvå\r\nrader\r\n\r\n3\r\n00:00:14,000 --> 00:00:15,000\r\nSist\r\n";
const SSA: &str = "[Script Info]\nScriptType: v4.00+\nPlayResX: 640\nPlayResY: 480\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: Default,Arial,40,&H0000FFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,8,10,10,10,1\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:05.00,0:00:07.00,Default,,0,0,0,,Senare, med komma\nDialogue: 1,0:00:01.50,0:00:02.00,Default,,0,0,0,,{\\i1}Först\n";

fn cues(demuxer: &Auto, packets: &[Packet], n: usize) -> Vec<(i64, i64, String)> {
    let track = &demuxer.tracks()[n];
    let mut decoder = Decoder::new(track, 0).unwrap();
    let mut out = Vec::new();
    for packet in packets.iter().filter(|p| p.track == track.id) {
        for event in decoder.decode(packet, packet.pts.map(|t| t as i64)) {
            let Event::Cue(cue) = event else { panic!("{event:?}") };
            let Content::Text(text) = cue.content else { panic!() };
            out.push((cue.start / 90, cue.end.unwrap() / 90, text.plain()));
        }
    }
    out
}

#[test]
fn texter_i_avi() {
    let mixed = film("text.avi", 20, "-map 0 -map 1 -c:v mpeg4 -g 25 -c:a mp2").read();
    // The third one is in Windows' own character encoding, as old files usually are.
    let old: Vec<u8> = SRT[3..].chars().map(|c| c as u32 as u8).collect();
    let texts = [gab2("Svenska", SRT.as_bytes()), gab2("Stil", SSA.as_bytes()), gab2("", &old)];
    let data = rebuild(&mixed, &texts, |_| {});
    let file = Temp::with("text-i.avi", &data);
    let (demuxer, all) = straight(&data, 5000);
    let codecs: Vec<_> = demuxer.tracks()[2..].iter().map(|t| (t.codec, t.name.as_deref())).collect();
    assert_eq!(codecs, [(Codec::Text, Some("Svenska")), (Codec::Ass, Some("Stil")), (Codec::Text, None)]);
    let srt = [(1000, 2500, "Hej på dig"), (3000, 13_250, "Två\nrader"), (14_000, 15_000, "Sist")];
    let right = |list: &[(i64, i64, &str)]| list.iter().map(|c| (c.0, c.1, c.2.to_string())).collect::<Vec<_>>();
    assert_eq!(cues(&demuxer, &all, 2), right(&srt));
    assert_eq!(cues(&demuxer, &all, 4), right(&srt));
    assert_eq!(cues(&demuxer, &all, 3), right(&[(1500, 2000, "Först"), (5000, 7000, "Senare, med komma")]));
    // FFmpeg reads the same texts from the same file.
    for (n, stream) in ["s:0", "s:1"].iter().enumerate() {
        let theirs = ffprobe(&["-show_packets", "-select_streams", stream], &file.0);
        let times: Vec<_> = theirs.iter().map(|p| (p["pts_time"].parse::<f64>().unwrap() * 1000.0).round() as i64).collect();
        assert_eq!(times, cues(&demuxer, &all, 2 + n).iter().map(|c| c.0).collect::<Vec<_>>());
        let text = ffmpeg(&["-i", &file.0, "-map", &format!("0:{stream}"), "-f", "srt"], &[]);
        let theirs = dopeplayer::text::file(&text);
        let plain: Vec<_> = theirs.iter().map(|c| if let Content::Text(t) = &c.content { t.plain() } else { panic!() }).collect();
        assert_eq!(plain, cues(&demuxer, &all, 2 + n).into_iter().map(|c| c.2).collect::<Vec<_>>());
    }
    // They come in step with the video and not all at once.
    let mut shown = 0;
    for packet in &all {
        match packet.track {
            1 => shown = packet.pts.unwrap(),
            2 => {}
            _ => assert!(packet.pts.unwrap() <= shown + SECOND * 6 / 5),
        }
    }
    let videos = by_track(&all, 1).len();
    assert_eq!((videos, by_track(&all, 2)), (500, by_track(&straight(&mixed, 65_536).1, 2)));
}

/// After a seek the text that has already started is shown, also when the file is opened in the middle.
#[test]
fn texter_efter_hopp() {
    let mixed = film("text-hopp.avi", 20, "-map 0 -map 1 -c:v mpeg4 -g 25 -c:a mp2").read();
    let texts = [gab2("Svenska", SRT.as_bytes())];
    for (name, data) in [("varvad", rebuild(&mixed, &texts, |_| {})), ("isär", rebuild(&mixed, &texts, |c| c.sort_by_key(|c| c.0)))] {
        for steps in [1, 5] {
            let mut drive = Drive::new(&data);
            (0..steps).for_each(|_| { drive.step(); });
            for (time, want) in [(8, vec!["Två\nrader", "Sist"]), (0, vec!["Hej på dig", "Två\nrader", "Sist"]), (17, vec![])] {
                let packets = drive.seek(time * SECOND);
                let ours: Vec<_> = cues(&drive.demuxer, &packets, 2).into_iter().map(|c| c.2).collect();
                assert_eq!(ours, want, "{name}, {time} s");
                assert!(drive.jumps < 12);
            }
        }
    }
    // Directly to the target, before anything is read.
    let data = rebuild(&mixed, &texts, |_| {});
    let mut demuxer = Auto::new(Some(data.len() as u64), Default::default());
    demuxer.push(&data[..64]);
    demuxer.seek(8 * SECOND, Some(data.len() as u64));
    let mut drive = Drive { demuxer, at: 64, ..Drive::new(&data) };
    let packets = drive.rest();
    let ours: Vec<_> = cues(&drive.demuxer, &packets, 2).into_iter().map(|c| c.2).collect();
    assert_eq!(ours, ["Två\nrader", "Sist"]);
    assert_eq!(packets.iter().find(|p| p.track == 1).unwrap().pts, Some(8 * SECOND));
}

#[test]
fn trasiga_filer_isar() {
    let mixed = film("trasig-isär.avi", 30, "-map 0 -map 1 -c:v mpeg4 -g 25 -c:a mp2").read();
    let texts = [gab2("Svenska", SRT.as_bytes()), gab2("Stil", SSA.as_bytes())];
    let apart = rebuild(&mixed, &texts, |c| c.sort_by_key(|c| c.0));
    let films = [apart, unmixed(&mixed, true), opendml(&unmixed(&mixed, false), 3)];
    let mut random = random(0x1507);
    let (start, mut slowest, mut most) = (tid::busy(), Duration::ZERO, 0);
    for round in 0..300 {
        let film = &films[round % 3];
        let mut data = film.clone();
        if round % 2 == 0 {
            data.truncate(film.len() - random(film.len() / 2));
        }
        for _ in 0..[3, 100, 5000][round / 3 % 3] {
            let at = match random(4) {
                0 => random(6000),
                1 => data.len() - 1 - random(20_000),
                _ => random(data.len()),
            };
            data[at] = random(256) as u8;
        }
        let began = tid::busy();
        let mut drive = Drive::new(&data);
        for _ in 0..3 {
            (0..random(40)).for_each(|_| { drive.step(); });
            drive.demuxer.seek(random(30 * SECOND as usize) as u64, None);
        }
        drive.rest();
        most = most.max(drive.jumps);
        slowest = slowest.max(tid::busy() - began);
    }
    println!("300 trasiga filer på {:?}, högst {:?} och {most} hopp", tid::busy() - start, slowest);
    assert!(most < 200 && slowest < Duration::from_secs(5));
}
