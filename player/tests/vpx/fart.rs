//! Measures the speed when VPX_FART points out files, separated by colons. Run in `--release`.
//! VPX_TRADAR is the numbers of threads to try.
use crate::tools::{decode_any, demuxer, packets, run};
use dopeplayer::demux::Codec;
use dopeplayer::video::vp9::Simd;
use std::time::Instant;

#[test]
fn farten() {
    let Ok(files) = std::env::var("VPX_FART") else { return };
    let threads = std::env::var("VPX_TRADAR").unwrap_or("1,5".into());
    for file in files.split(':') {
        let data = std::fs::read(file).unwrap();
        let packets = packets(&data);
        println!("{}", file.rsplit('/').next().unwrap());
        for threads in threads.split(',') {
            let start = Instant::now();
            let frames = decode_any(&data, &packets, threads.parse().unwrap(), Simd::default()).len();
            let ours = frames as f64 / start.elapsed().as_secs_f64();
            print!("  {threads:>2} trådar: vi {ours:.0}");
            let others: &[&str] = if std::env::var("VPX_ENSAM").is_ok() { &[] } else { if demuxer(&data).tracks()[0].codec == Codec::Vp8 { &["vp8", "libvpx"] } else { &["vp9", "libvpx-vp9"] } };
            for decoder in others {
                let start = Instant::now();
                run("ffmpeg", &["-v", "error", "-threads", threads, "-c:v", decoder, "-i", file, "-f", "null", "-"], &[]);
                print!(", {decoder} {:.0}", frames as f64 / start.elapsed().as_secs_f64());
            }
            println!(" bilder/s");
        }
    }
}
