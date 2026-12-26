//! TS i en fil: spolad från början av filen, lokalt och genom nätet.
use super::mp4::{seeks, whole};
use super::nat::{alone, net, server::{Server, file}};
use super::{common::fair, check, film, watch};

#[test]
fn spolar_i_ts() {
    fair(spolar_i_ts_en_gang);
}

fn spolar_i_ts_en_gang() {
    // Utfyllt till 2 Mbit/s, så att filen är större än det som läses i början.
    let films = [
        ("vanlig", film(12, &["-g", "50", "-muxrate", "2M"])),
        ("räknaren slår runt", film(12, &["-g", "50", "-muxrate", "2M", "-output_ts_offset", "95437"])),
        ("aac", film(12, &["-g", "50", "-c:a", "aac"])),
    ];
    std::thread::scope(|scope| {
        for (name, data) in &films {
            for through_net in [false, true] {
                scope.spawn(move || {
                    let copy = data.clone();
                    let server = Server::single(move |r, s| file(r, s, &copy));
                    let input = if through_net { net(&server.url("/film.ts")) } else { whole(data) };
                    let seen = watch(input, 1.0, seeks(true));
                    // 0, 1, 2 | 9, 10, 11 | 10, 11
                    check(&format!("{name}, genom nätet: {through_net}"), &seen, 8, 20.0);
                    assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
                    assert!((seen.length.as_secs_f64() - 8.0).abs() < 0.6, "{:?}", seen.length);
                    if through_net {
                        println!("{name}: {} frågor på {} förbindelser", server.requests().len(), server.connections());
                        alone(&server);
                    }
                });
            }
        }
    });
}
