//! Inspelning från ett program i C och ett i Python.
use super::avbrott::channel;
use super::common::{Temp, library};
use super::server::{Server, file, respond};
use super::{FILM, film, lines, same, sound};
use std::process::Command;
use std::time::Instant;

const PROGRAM: &str = r#"
#include "dopeplayer.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static dope_recording seen(dope_player *p) {
    dope_recording r;
    dope_get_recording(p, &r, sizeof r);
    return r;
}

static void wait_for(dope_player *p, int state, double seconds) {
    for (int n = 0; seen(p).state < state || seen(p).seconds < seconds; n++) { assert(n < 4000); dope_wait_frame(p, 5); }
}

int main(int argc, char **argv) {
    assert(argc == 6);
    char text[300];
    dope_player *p = dope_new("null");
    assert(seen(p).state == 0 && dope_recorded(p) == -1 && dope_record(p, NULL) == 0);
    assert(dope_record(p, argv[2]) == -1 && dope_record_error(p, text, sizeof text) > 0 && !strcmp(text, "det finns inget att spela in"));

    /* Ur det som spelas. Kontot tål bara en förbindelse. */
    assert(dope_open(p, argv[1]) == 0);
    for (int n = 0; n < 10; n++) assert(dope_wait_frame(p, 5000) == 1);
    assert(dope_record(p, "/finns/inte/a.ts") == -1 && dope_record_error(p, text, sizeof text) > 0 && !strcmp(text, "mappen finns inte"));
    assert(dope_record(p, argv[2]) == 0 && dope_record_error(p, NULL, 0) == 0);
    assert(dope_record(p, argv[3]) == -1 && dope_record_open(p, argv[1], argv[3]) == -1);
    wait_for(p, 2, 2);
    assert(dope_recorded(p) > 10000);
    dope_recording small;
    memset(&small, 1, sizeof small);
    dope_get_recording(p, &small, 4); /* Den som är byggd mot en äldre, kortare. */
    assert(small.state == 2 && small.bytes == 0x0101010101010101);
    assert(dope_record(p, NULL) == 0);
    wait_for(p, 3, 2); /* Disken kan ha mycket att göra. */
    assert(dope_recorded(p) == -1 && seen(p).state == 3);
    assert(dope_record_from(p, argv[3], 0.0 / 0.0) == -1 && dope_record_from(p, argv[1], 1) == -1);
    /* En till, som slutar med dope_stop och går att fråga om efteråt. */
    assert(dope_record(p, argv[2]) == -1 && dope_record(p, argv[3]) == 0);
    wait_for(p, 2, 1);
    dope_stop(p);
    wait_for(p, 3, 1);
    assert(seen(p).state == 3 && seen(p).bytes > 10000 && seen(p).seconds >= 1);

    /* En hel fil med en egen förbindelse, utan att något spelas. */
    assert(dope_record_open(p, argv[4], argv[5]) == 0);
    for (int n = 0; seen(p).state < 3; n++) { assert(n < 3000); usleep(10000); }
    printf("%.2f s, %lld bytes\n", seen(p).seconds, (long long)seen(p).bytes);
    assert(seen(p).state == 3 && seen(p).seconds > 19.8 && seen(p).seconds < 20.2 && !seen(p).joined && !seen(p).skipped);
    assert(dope_record_open(p, argv[4], argv[5]) == -1 && dope_record_error(p, text, sizeof text) > 0 && !strcmp(text, "filen finns redan"));
    dope_free(p);
    assert(dope_record(NULL, "x") == -1 && dope_recorded(NULL) == -1 && dope_record_error(NULL, NULL, 0) == 0 && seen(NULL).state == 0);
    puts("klart");
    return 0;
}
"#;

const PYTHON: &str = r#"
import sys, time
sys.path.insert(0, sys.argv[1])
import dopeplayer
p = dopeplayer.Player("null")
assert p.record(None) and p.recorded is None
assert p.record(sys.argv[3], sys.argv[2])
while p.recording.state < 3: time.sleep(0.01)
assert p.recording.state == 3 and p.recording.seconds > 19.8 and p.record_error is None
assert not p.record(sys.argv[3], sys.argv[2]) and p.record_error == "filen finns redan"
# Bild och ljud från varsin adress, och raderna till den ena går inte till den andra.
p.set("header:X-Bild", "ja")
p.open(sys.argv[4], audio=sys.argv[5], audio_headers={"X-Ljud": "ja"})
shown = 0
while shown < 5: shown += p.wait_frame(5000)
assert [t.codec for t in p.tracks if t.kind == dopeplayer.AUDIO] == [b"AAC"], [t.codec for t in p.tracks]
p.stop()
p.set("audio-address", sys.argv[5])
p.set("audio-header:X-Ljud", "ja")
assert p.record(sys.argv[6], sys.argv[4])
while p.recording.state < 3: time.sleep(0.01)
assert p.recording.state == 3 and p.recording.seconds > 3.8 and p.record_error is None
# Det gällde bara den gången, och fel rader ger fel.
assert p.record(sys.argv[7], sys.argv[4])
while p.recording.state < 3: time.sleep(0.01)
# Bilden görs om till H.264, och händelserna säger hur.
for name, value in {"record-video": "h264", "record-video-height": 120, "record-video-rate": 13, "record-video-bitrate": 200000,
                    "record-video-threads": 2, "record-video-hwdec": "auto", "record-live": "no", "record-segment": 2, "record-segment-most": 2.5}.items():
    p.set(name, value)
for name, value in {"record-video": "vp9", "record-video-height": 5000, "record-video-rate": 0, "record-video-hwdec": "direct", "record-burn-text": -1, "record-live": "ja"}.items():
    try: p.set(name, value)
    except ValueError: continue
    raise AssertionError(name)
files = {}
def keep(name, data): files[name] = data
p.set("record-format", "hls")
assert p.convert(sys.argv[3], keep)
assert p.converted().seconds > 19.8
master = files["master.m3u8"].decode()
assert "RESOLUTION=160x120" in master and 'CODECS="avc1.' in master, master
assert files["main.m3u8"].count(b'#EXTINF:2.0') >= 9, files["main.m3u8"].decode()
text = [text for _, text in p.events()]
assert any("till H.264 i 160x120, 12.5 bilder" in t for t in text), text
p.close()
print("klart")
"#;

fn run(command: &mut Command) {
    let output = command.output().unwrap();
    let text = String::from_utf8_lossy(&[output.stdout, output.stderr].concat()).into_owned();
    assert!(output.status.success() && text.contains("klart"), "{text}");
    print!("{text}");
}

#[test]
#[cfg_attr(windows, ignore = "programmen körs av Linux under wine, och laddar ingen dll")]
fn fran_c_och_python() {
    let data = film(20, FILM);
    let from = Temp::with("fran-c.ts", &data);
    let server = Server::single(move |r, s| if r.path == "/hel.ts" { file(r, s, &data) } else { channel(s, &data, Instant::now(), 1.0, 0.0, 20.0) });
    let (source, program) = (Temp::with("inspelning.c", PROGRAM.as_bytes()), Temp::new("inspelning-c"));
    let library = library();
    let root = env!("CARGO_MANIFEST_DIR");
    let built = Command::new("cc")
        .args(["-std=c11", "-D_DEFAULT_SOURCE", "-Wall", "-Wextra", "-Werror", "-I", &format!("{root}/include"), "-o", &program.0, &source.0])
        .arg(&library)
        .status()
        .unwrap();
    assert!(built.success());
    let part = |args: &[&str], own: &'static str, other: &'static str| {
        let data = film(4, args);
        Server::single(move |r, s| if r.head.contains(own) && !r.head.contains(other) { file(r, s, &data) } else { respond(s, "403 Forbidden", "", b"") })
    };
    let picture = part(&["-map", "0", "-c:v", "libx264", "-preset", "veryfast", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov"], "X-Bild: ja", "X-Ljud");
    let sound_apart = part(&["-map", "1", "-c:a", "aac", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov"], "X-Ljud: ja", "X-Bild");
    let [both, silent] = ["par.mp4", "tyst.mp4"].map(Temp::new);
    let [one, two, three, four] = ["c-1.ts", "c-2.mp4", "c-3.ts", "py.ts"].map(Temp::new);
    run(Command::new(&program.0).args([&server.url("/1.ts"), &one.0, &two.0, &server.url("/hel.ts"), &three.0]).env("LD_LIBRARY_PATH", library.parent().unwrap()));
    run(Command::new("python3").args(["-c", PYTHON, &format!("{root}/python"), &server.url("/hel.ts"), &four.0, &picture.url("/b"), &sound_apart.url("/l"), &both.0, &silent.0]).env("DOPEPLAYER_LIB", &library));
    let kinds = |path: &str| lines(path).iter().map(|l| l.codec.clone()).collect::<Vec<_>>();
    assert_eq!((kinds(&both.0), kinds(&silent.0)), (vec!["h264".to_owned(), "aac".to_owned()], vec!["h264".to_owned()]));
    // Namnet säger vilket format det blir.
    super::format::clean("c", &two.0);
    assert!(two.read()[4..].starts_with(b"ftyp"));
    for file in [&one, &three, &four] {
        sound("c", &file.0);
    }
    let right = lines(&from.0);
    same("c", &right, &lines(&three.0));
    same("python", &right, &lines(&four.0));
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}
