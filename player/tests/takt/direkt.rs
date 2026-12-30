//! SRT and RTMP from ffmpeg through the whole player: picture and sound in sync.
use super::common::{Temp, wait_for_listener};
use super::nat::net;
use super::{common::fair, check, film, watch_until};
use std::process::{Child, Command, Stdio};
use std::time::Duration;

struct Sender(Child);

impl Drop for Sender {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[test]
fn srt_och_rtmp_i_takt() {
    fair(srt_och_rtmp_i_takt_en_gang);
}

fn srt_och_rtmp_i_takt_en_gang() {
    std::thread::scope(|scope| {
        for (name, form, codecs, how, more) in [
            ("srt", "mpegts", &[][..], "?mode=listener", &[][..]),
            ("rtmp", "flv", &["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-f", "matroska"][..], "/live/kanal", &["-listen", "1"][..]),
        ] {
            scope.spawn(move || {
                let source = Temp::with(&format!("direkt-{name}"), &film(12, codecs));
                let port = super::common::free_port();
                let to = format!("{name}://127.0.0.1:{port}");
                let args = [&["-v", "error", "-re", "-i", &source.0, "-c", "copy", "-flvflags", "no_duration_filesize"][..], more, &["-f", form]].concat();
                let args = args.into_iter().filter(|a| form == "flv" || !matches!(*a, "-flvflags" | "no_duration_filesize"));
                let _sender = Sender(Command::new("ffmpeg").args(args).arg(format!("{to}{how}")).stdin(Stdio::null()).stdout(Stdio::null()).spawn().unwrap());
                if name == "rtmp" {
                    wait_for_listener(port);
                }
                let address = if name == "srt" { to } else { to + how };
                let mut seen = watch_until(net(&address), 1.0, Duration::from_secs(9), |_, _| {});
                // As in udp: the first picture can stand still until the reserve is there.
                seen.flashes.remove(0);
                check(name, &seen, seen.flashes.len(), 20.0);
                assert!(seen.flashes.len() >= 6 && seen.stats.damaged == 0, "{name}: {}", seen.flashes.len());
            });
        }
    });
}
