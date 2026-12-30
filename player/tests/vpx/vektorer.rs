//! The WebM project's test streams. They are not in the repo: point out the folder with VPX_VEKTORER to
//! run them.
use crate::tools::{compare, decode_any, packets, run};
use dopeplayer::video::vp9;
use std::sync::atomic::{AtomicUsize, Ordering};

#[test]
fn provstrommarna_blir_som_libvpx() {
    let Ok(folder) = std::env::var("VPX_VEKTORER") else { return };
    let only = std::env::var("VPX_BARA").unwrap_or_default();
    let mut files: Vec<_> = std::fs::read_dir(folder).unwrap().map(|e| e.unwrap().path().to_str().unwrap().to_string()).collect();
    files.retain(|f| (f.ends_with(".webm") || f.ends_with(".ivf")) && f.contains(&only));
    files.sort();
    let [next, wrong, pictures] = [0; 3].map(AtomicUsize::new);
    std::thread::scope(|scope| {
        for _ in 0..4 {
            scope.spawn(|| {
                while let Some(file) = files.get(next.fetch_add(1, Ordering::Relaxed)) {
                    let name = file.rsplit('/').next().unwrap();
                    let truth = run("vpxdec", &["--rawvideo", "-o", "-", file], &[]);
                    let data = std::fs::read(file).unwrap();
                    let packets = packets(&data);
                    for (i, simd) in vp9::Simd::available().into_iter().enumerate() {
                        let threads = 1 + 2 * i;
                        let frames = decode_any(&data, &packets, threads, simd);
                        pictures.fetch_add(frames.len(), Ordering::Relaxed);
                        let damaged = frames.iter().filter(|f| f.damaged).count();
                        if let Err(error) = compare(&frames, &truth) {
                            println!("{name} {simd:?}: {error} ({damaged} skadade)");
                            wrong.fetch_add(1, Ordering::Relaxed);
                        } else if damaged > 0 {
                            println!("{name} {simd:?}: rätt, men {damaged} märkta som skadade");
                        }
                    }
                }
            });
        }
    });
    println!("{} strömmar, {} bilder", files.len(), pictures.into_inner());
    assert_eq!(wrong.into_inner(), 0);
}
