//! Sound that goes untouched to a pretend amplifier. It unpacks the bursts, decodes them and hears the
//! beeps, so that picture against sound is measured in the same way as for ordinary sound.
use super::{Listening, Live, Seen, Times, check, common::ffmpeg, errors, film, listening, stream, watch_on};
use dopeplayer::audio::decoder::Decoder;
use dopeplayer::audio::output::{Control, Output, Wishes};
use dopeplayer::audio::passthrough::{Kind, Kinds, Line};
use dopeplayer::audio::{Sink, mp2::Format};
use dopeplayer::demux::{Codec, keys::Keys};
use dopeplayer::player::{Even, Player, Source};
use std::io::Cursor;
use std::sync::{Arc, Mutex};
use std::time::Duration;

/// What is on the other side, and what has happened there.
#[derive(Default)]
struct World {
    takes: Kinds,
    gone: bool,
    /// Every time the audio device has been opened.
    opened: Vec<String>,
    /// Bursts that have come, and samples of ordinary sound.
    bursts: usize,
    plain: usize,
    broken: usize,
    /// Exactly what came untouched.
    raw: Vec<u8>,
}

type Shared = Arc<Mutex<World>>;

struct Amplifier {
    name: String,
    world: Shared,
    inner: Listening,
    line: Option<(Line, Decoder)>,
    rest: Vec<u8>,
    /// TrueHD that is not a whole frame yet.
    piece: Vec<u8>,
}

impl Amplifier {
    fn there(&self) -> Result<(), String> {
        if self.name == "hdmi" && self.world.lock().unwrap().gone { Err("sladden är ur".into()) } else { Ok(()) }
    }
}

/// The content of the burst that starts here, and how long it is.
fn unpack(data: &[u8]) -> Option<(usize, Vec<u8>)> {
    let word = |at: usize| u16::from_le_bytes([data[at], data[at + 1]]);
    if word(0) != 0xf872 || word(2) != 0x4e1f {
        return None;
    }
    let (size, bits) = match word(4) & 0x1f {
        1 => (6144, true),
        0x0b => (2048, true),
        0x15 => (24_576, false),
        0x16 => (61_440, false),
        other => panic!("format {other}"),
    };
    let length = usize::from(word(6)) / if bits { 8 } else { 1 };
    Some((size, data[8..8 + length.next_multiple_of(2)].chunks(2).flat_map(|w| [w[1], w[0]]).collect()))
}

/// The frames of TrueHD in a burst, without the marks and the zeros between them. The last can continue
/// in the next.
fn truehd(sound: &[u8], piece: &mut Vec<u8>) -> Vec<u8> {
    piece.extend(&sound[20..30_708]);
    piece.extend(&sound[30_720..61_408]);
    let (mut at, mut out) = (0, Vec::new());
    while at + 2 <= piece.len() {
        let size = usize::from(u16::from_be_bytes([piece[at], piece[at + 1]]) & 0xfff) * 2;
        if at + size > piece.len() {
            break;
        }
        out.extend(&piece[at..at + size]);
        at += size.max(2);
    }
    piece.drain(..at);
    out
}

impl Sink for Amplifier {
    fn pass(&mut self, line: Line) -> Result<(), String> {
        self.there()?;
        if self.name != "hdmi" || !self.world.lock().unwrap().takes.has(line.kind) {
            return Err("förstärkaren kan inte det formatet".into());
        }
        let codec = match line.kind {
            Kind::Ac3 => Codec::Ac3,
            Kind::Eac3 => Codec::Eac3,
            Kind::TrueHd => Codec::TrueHd,
            _ => Codec::Dts,
        };
        self.world.lock().unwrap().opened.push(format!("{} {}x{}", line.kind, line.format.rate, line.format.channels));
        self.line = Some((line, Decoder::new(codec, &[]).unwrap()));
        self.inner.configure(Format { rate: 48_000, channels: 2 })
    }

    fn write_raw(&mut self, data: &[u8]) -> Result<(), String> {
        self.there()?;
        let (line, decoder) = self.line.as_mut().expect("öppen för det");
        assert!(data.len().is_multiple_of(line.frame()));
        self.rest.extend(data);
        self.world.lock().unwrap().raw.extend(data);
        while self.rest.len() >= 8 {
            let Some((size, sound)) = unpack(&self.rest) else {
                // Silence between the bursts.
                let zeros = self.rest.chunks_exact(line.frame()).take_while(|f| f.iter().all(|b| *b == 0)).count();
                self.world.lock().unwrap().broken += usize::from(zeros == 0);
                let bytes = zeros.max(1) * line.frame();
                self.rest.drain(..bytes);
                let silence = (line.seconds(bytes) * 48_000.0).round() as usize;
                self.inner.write(&vec![0.0; 2 * silence])?;
                continue;
            };
            if self.rest.len() < size {
                break;
            }
            self.world.lock().unwrap().bursts += 1;
            self.rest.drain(..size);
            decoder.push(&if line.kind == Kind::TrueHd { truehd(&sound, &mut self.piece) } else { sound });
            // Without `end` the decoder waits for the next frame.
            while let Some(sound) = decoder.next_frame(true) {
                self.inner.write(&sound.unwrap().pcm)?;
            }
        }
        Ok(())
    }

    fn configure(&mut self, format: Format) -> Result<(), String> {
        self.there()?;
        self.line = None;
        self.rest.clear();
        self.piece.clear();
        self.world.lock().unwrap().opened.push(format!("{} vanligt", self.name));
        self.inner.configure(format)
    }

    fn write(&mut self, samples: &[f32]) -> Result<(), String> {
        self.there()?;
        assert!(self.line.is_none());
        self.world.lock().unwrap().plain += samples.len();
        self.inner.write(samples)
    }

    fn delay(&mut self) -> f64 {
        let waiting = self.line.as_ref().map_or(0.0, |(line, _)| line.seconds(self.rest.len()));
        self.inner.delay() + waiting
    }

    fn flush(&mut self) {
        self.rest.clear();
        self.piece.clear();
        self.inner.flush();
    }

    fn pause(&mut self, paused: bool) {
        self.inner.pause(paused);
    }
}

fn wishes(kinds: &str) -> Wishes {
    Wishes { device: "hdmi".into(), passthrough: Kinds::parse(kinds).unwrap(), ..Wishes::default() }
}

struct Result_ {
    seen: Seen,
    world: World,
    events: Vec<String>,
}

fn play(takes: &str, wishes: Wishes, input: Source, seconds: f64, mut each: impl FnMut(&Player, &Control, &Shared, Duration)) -> Result_ {
    let world = Shared::default();
    world.lock().unwrap().takes = Kinds::parse(takes).unwrap();
    let control = Control::new(wishes);
    let (ours, theirs) = (world.clone(), control.clone());
    let card = move |beeps: Times| -> Box<dyn Sink> {
        Box::new(Output::with(theirs, move |name| {
            let inner = listening(1.0, beeps.clone());
            Box::new(Amplifier { name: name.into(), world: ours.clone(), inner, line: None, rest: Vec::new(), piece: Vec::new() })
        }))
    };
    let (mut events, mut last) = (Vec::new(), 0);
    let seen = watch_on(card, input, Keys::default(), Duration::from_secs_f64(seconds), |player, time| {
        each(player, &control, &world, time);
        while let Some((number, _, event)) = player.event(last) {
            last = number;
            events.push(event.to_string());
        }
    });
    let world = std::mem::take(&mut *world.lock().unwrap());
    events.retain(|e| e.contains("untouched"));
    println!("{:?}, {} varv, {events:?}, {:.1?}", world.opened, world.bursts, errors(&seen));
    Result_ { seen, world, events }
}

fn sound(codec: &str, seconds: u32, container: &str) -> Vec<u8> {
    let rate = if codec == "dca" { "1509k" } else { "384k" };
    film(seconds, &["-c:a", codec, "-ac", "2", "-strict", "-2", "-b:a", rate, "-f", container])
}

fn once(data: Vec<u8>) -> Source {
    stream(Cursor::new(data))
}

#[test]
fn orort_i_takt() {
    std::thread::scope(|scope| {
        for (codec, name, opened) in [
            ("ac3", "ac3", "Dolby Digital 48000x2"), ("eac3", "eac3", "Dolby Digital Plus 192000x2"), ("dca", "dts", "DTS 48000x2"),
            ("truehd", "truehd", "Dolby TrueHD 192000x8"),
        ] {
            for container in ["mpegts", "matroska"] {
                scope.spawn(move || {
                    let r = play(name, wishes("ac3,eac3,dts,dts-hd,truehd"), once(sound(codec, 6, container)), 40.0, |_, _, _, _| {});
                    check(&format!("{codec} i {container}"), &r.seen, 6, 20.0);
                    assert_eq!((r.seen.beeps.len(), r.seen.stats.dropped), (6, 0));
                    assert_eq!((r.world.opened, r.world.plain, r.world.broken), (vec![opened.to_string()], 0, 0));
                    assert!(r.events.len() == 1 && r.events[0].starts_with("sends "), "{:?}", r.events);
                });
            }
        }
    });
}

/// If the amplifier cannot handle it it is decoded instead, from the first frame.
#[test]
fn det_som_inte_gar_orort_avkodas() {
    std::thread::scope(|scope| {
        for (codec, takes, wanted) in [("eac3", "ac3", "ac3,eac3"), ("dca", "ac3", "dts,dts-hd"), ("ac3", "ac3", "dts"), ("truehd", "ac3", "ac3,truehd")] {
            scope.spawn(move || {
                let r = play(takes, wishes(wanted), once(sound(codec, 6, "mpegts")), 40.0, |_, _, _, _| {});
                check(codec, &r.seen, 6, 20.0);
                assert_eq!((r.seen.beeps.len(), r.seen.stats.dropped, r.seen.stats.stalls, r.world.bursts), (6, 0, 0, 0));
                let why = r.events.iter().filter(|e| e.contains("förstärkaren kan inte det formatet")).count();
                assert_eq!((why, r.events.len()), if codec == "ac3" { (0, 0) } else { (1, 1) });
            });
        }
    });
}

#[test]
fn paus_stopp_spolning_och_ny_kanal() {
    std::thread::scope(|scope| {
        scope.spawn(|| {
            let r = play("ac3", wishes("ac3"), once(sound("ac3", 8, "mpegts")), 40.0, |player, _, _, time| {
                player.pause((3000..4500).contains(&time.as_millis()));
            });
            let late = errors(&r.seen).split_off(4);
            assert!(late.len() == 4 && late.iter().all(|e| e.abs() < 20.0), "{late:?}");
            assert!((r.seen.length.as_secs_f64() - 9.5).abs() < 0.5 && r.world.opened.len() == 1);
        });
        scope.spawn(|| {
            let data = sound("ac3", 10, "mpegts");
            let live = Live { data, at: 0, start: None, seconds: 10.0, lead: 1.0, gap: Some((4.0, 3.0)) };
            let r = play("ac3", wishes("ac3"), stream(live), 40.0, |_, _, _, _| {});
            check("tre sekunder utan data", &r.seen, 10, 30.0);
            assert!(r.seen.stats.stalls >= 1 && r.world.opened.len() == 1);
        });
        scope.spawn(|| {
            let file = Source::File(Box::new(Cursor::new(sound("ac3", 12, "matroska"))));
            let mut step = 0;
            let r = play("ac3,dts", wishes("ac3,dts"), file, 40.0, |player, _, _, time| {
                if step == 0 && time.as_secs_f64() > 2.0 {
                    step = 1;
                    assert!(player.seek(6.4));
                } else if step == 1 && time.as_secs_f64() > 5.0 {
                    // Ordinary sound, and then another format.
                    step = 2;
                    player.change(once(film(3, &[])));
                } else if step == 2 && time.as_secs_f64() > 7.5 {
                    step = 3;
                    player.change(once(sound("dca", 4, "mpegts")));
                }
            });
            assert_eq!(r.world.opened, ["Dolby Digital 48000x2", "hdmi vanligt", "DTS 48000x2"]);
            let errors = errors(&r.seen);
            assert!(errors.len() >= 10 && errors.iter().filter(|e| e.abs() > 30.0).count() <= 1, "{errors:?}");
        });
    });
}

/// Speed, mute, a changed choice and a cable that is pulled out, while it plays.
#[test]
fn byten_medan_det_gar_orort() {
    std::thread::scope(|scope| {
        scope.spawn(|| {
            let r = play("ac3", wishes("ac3"), once(sound("ac3", 12, "mpegts")), 40.0, |player, _, _, time| {
                player.set_speed(if (3.0..6.0).contains(&time.as_secs_f64()) { 1.5 } else { 1.0 });
            });
            assert_eq!(r.world.opened, ["Dolby Digital 48000x2", "hdmi vanligt", "Dolby Digital 48000x2"]);
            assert!(r.events.iter().any(|e| e.contains("the speed has been changed")), "{:?}", r.events);
            assert!((r.seen.length.as_secs_f64() - 10.5).abs() < 0.6 && r.seen.flashes.len() == 12, "{:?}", r.seen.length);
            assert!(errors(&r.seen).iter().filter(|e| e.abs() > 30.0).count() <= 1);
        });
        scope.spawn(|| {
            let r = play("ac3", wishes("ac3"), once(sound("ac3", 8, "mpegts")), 40.0, |player, _, _, time| {
                player.set_volume(if (2.5..5.5).contains(&time.as_secs_f64()) { 0.0 } else { 0.4 });
            });
            assert_eq!((r.seen.beeps.len(), r.seen.flashes.len(), r.world.opened.len(), r.seen.stats.dropped), (5, 8, 1, 0));
        });
        scope.spawn(|| {
            let r = play("ac3", wishes("ac3"), once(sound("ac3", 10, "mpegts")), 40.0, |_, control, _, time| {
                let kinds = if (3.0..6.0).contains(&time.as_secs_f64()) { "" } else { "ac3" };
                control.change(|w| w.passthrough = Kinds::parse(kinds).unwrap());
            });
            check("valet ändras", &r.seen, 10, 40.0);
            assert_eq!(r.world.opened, ["Dolby Digital 48000x2", "hdmi vanligt", "Dolby Digital 48000x2"]);
        });
        scope.spawn(|| {
            let r = play("ac3", wishes("ac3"), once(sound("ac3", 12, "mpegts")), 40.0, |_, _, world, time| {
                // Between two flashes, because a couple of pictures may disappear in the switch.
                world.lock().unwrap().gone = (3.4..6.4).contains(&time.as_secs_f64());
            });
            check("sladden dras ur", &r.seen, 12, 40.0);
            assert!(r.world.opened.iter().any(|o| o == "default vanligt"), "{:?}", r.world.opened);
            assert_eq!(r.world.opened.last().unwrap(), "Dolby Digital 48000x2");
            assert!(r.seen.stats.stalls == 0 && r.seen.stats.dropped <= 5, "{:?}", r.seen.stats);
        });
    });
}

/// What the listener has chosen for ordinary sound does not touch a burst, whatever it is.
#[test]
fn effekterna_ror_inte_orort_ljud() {
    std::thread::scope(|scope| {
        for (codec, name) in [("ac3", "ac3"), ("dca", "dts"), ("truehd", "truehd")] {
            scope.spawn(move || {
                let gain = ["-metadata", "REPLAYGAIN_TRACK_GAIN=-9.00 dB", "-metadata", "REPLAYGAIN_TRACK_PEAK=0.8"];
                let rate = if codec == "dca" { "1509k" } else { "384k" };
                let data = film(4, &[&["-c:a", codec, "-ac", "2", "-strict", "-2", "-b:a", rate, "-f", "matroska"][..], &gain].concat());
                let run = |chosen: bool| {
                    let mut looked = 0;
                    let r = play(name, wishes(name), once(data.clone()), 40.0, |player, _, _, time| {
                        looked = looked.max(player.scope(&mut [0.0; 8], &mut []));
                        if chosen {
                            // Also when it changes while it plays.
                            let up = time.as_millis() / 300 % 2 == 0;
                            player.set_equalizer([if up { 12.0 } else { -12.0 }; 10]);
                            player.set_night_mode(up);
                            player.set_replaygain(Some(if up { Even::Track } else { Even::Album }));
                            player.set_volume(if up { 2.0 } else { 0.3 });
                        }
                    });
                    assert_eq!((r.world.plain, r.world.broken, r.world.opened.len(), looked), (0, 0, 1, 0));
                    r.world.raw
                };
                let (right, chosen) = (run(false), run(true));
                assert!(right.len() > 100_000 && right == chosen, "{codec}: {} mot {}", right.len(), chosen.len());
            });
        }
    });
}

/// Two songs after each other: all frames in order, without the audio device being reopened.
#[test]
fn nasta_lat_orort() {
    let song = |hz: u32| ffmpeg(&["-f", "lavfi", "-i", &format!("sine={hz}:r=48000:d=3"), "-ac", "2", "-c:a", "ac3", "-f", "matroska"], &[]);
    let (first, second) = (song(500), song(900));
    let alone = |data: &Vec<u8>| play("ac3", wishes("ac3"), once(data.clone()), 40.0, |_, _, _, _| {}).world;
    let (a, b) = (alone(&first), alone(&second));
    let mut asked = false;
    let r = play("ac3", wishes("ac3"), once(first), 40.0, |player, _, _, _| {
        if !std::mem::replace(&mut asked, true) {
            let next = second.clone();
            player.queue(Some(Arc::new(move || Ok(once(next.clone())))));
        }
    });
    assert_eq!((r.world.opened.len(), r.world.plain, r.world.broken), (1, 0, 0));
    assert_eq!(r.world.bursts, a.bursts + b.bursts);
    assert!(r.world.raw == [a.raw, b.raw].concat());
}

/// A gap in the sound while the picture goes on: the line gets silence for that long.
#[test]
fn hal_i_ljudet_orort() {
    std::thread::scope(|scope| {
        for (codec, name) in [("ac3", "ac3"), ("dca", "dts")] {
            scope.spawn(move || {
                let rate = if codec == "dca" { "1509k" } else { "384k" };
                let data = super::hal::holed(10, 2.2, 6.2, &["-c:a", codec, "-ac", "2", "-strict", "-2", "-b:a", rate, "-f", "matroska"]);
                let r = play(name, wishes(name), once(data), 40.0, |_, _, _, _| {});
                assert_eq!((r.seen.stats.shown, r.seen.stats.dropped, r.seen.stats.stalls), (250, 0, 0), "{codec}");
                assert_eq!((r.seen.beeps.len(), r.seen.flashes.len(), r.world.opened.len(), r.world.plain, r.world.broken), (6, 10, 1, 0, 0), "{codec}");
                let apart = |f: usize, b: usize| (r.seen.flashes[f].max(r.seen.beeps[b]) - r.seen.flashes[f].min(r.seen.beeps[b])).as_secs_f64();
                assert!((1..3).all(|n| apart(n, n) < 0.03) && (3..6).all(|n| apart(n + 4, n) < 0.03), "{codec}");
            });
        }
    });
}
