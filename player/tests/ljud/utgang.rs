//! Choice and change of audio output, with fake audio devices that run in real time.
use dopeplayer::audio::mp2::Format;
use dopeplayer::audio::output::{Channels, Control, Output, Wishes};
use dopeplayer::audio::{Sink, silent::Silent};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

#[derive(Default)]
struct World {
    /// How many channels the devices say they have, and how many they take.
    cards: HashMap<&'static str, (usize, usize)>,
    opened: Vec<(String, Format)>,
    heard: Vec<(String, Instant, Vec<f32>)>,
}

type Shared = Arc<Mutex<World>>;

struct Fake {
    name: String,
    world: Shared,
    inner: Silent,
}

impl Fake {
    fn card(&self) -> Result<(usize, usize), String> {
        self.world.lock().unwrap().cards.get(&*self.name).copied().ok_or_else(|| format!("{} finns inte", self.name))
    }
}

impl Sink for Fake {
    fn configure(&mut self, format: Format) -> Result<(), String> {
        if format.channels > self.card()?.1 {
            return Err("för många kanaler".into());
        }
        self.world.lock().unwrap().opened.push((self.name.clone(), format));
        self.inner.configure(format)
    }

    fn write(&mut self, samples: &[f32]) -> Result<(), String> {
        self.card()?;
        self.world.lock().unwrap().heard.push((self.name.clone(), Instant::now(), samples.to_vec()));
        self.inner.write(samples)
    }

    fn delay(&mut self) -> f64 {
        self.inner.delay()
    }

    fn pause(&mut self, paused: bool) {
        self.inner.pause(paused);
    }

    fn flush(&mut self) {
        self.inner.flush();
    }

    fn channels(&mut self) -> usize {
        self.card().map_or(2, |c| c.0)
    }
}

fn start(cards: &[(&'static str, usize, usize)], wishes: Wishes) -> (Shared, Arc<Control>, Output) {
    let world = Shared::default();
    world.lock().unwrap().cards = cards.iter().map(|&(name, says, takes)| (name, (says, takes))).collect();
    let control = Control::new(wishes);
    let ours = world.clone();
    let make = move |name: &str| -> Box<dyn Sink> { Box::new(Fake { name: name.into(), world: ours.clone(), inner: Silent::new(1.0) }) };
    (world, control.clone(), Output::with(control, make))
}

fn format(channels: usize) -> Format {
    Format { rate: 48_000, channels }
}

/// Ten milliseconds, with a value of its own in each channel.
fn part(channels: usize) -> Vec<f32> {
    (0..480 * channels).map(|n| 0.1 * (n % channels + 1) as f32).collect()
}

/// The last frame that reached a device, and which one.
fn last(world: &Shared) -> (String, Vec<f32>, usize) {
    let world = world.lock().unwrap();
    let (name, _, pcm) = world.heard.last().unwrap();
    let channels = world.opened.last().unwrap().1.channels;
    (name.clone(), pcm[pcm.len() - channels..].iter().map(|v| (v * 1000.0).round() / 1000.0).collect(), world.opened.len())
}

fn play(output: &mut Output, channels: usize, count: usize) {
    output.configure(format(channels)).unwrap();
    (0..count).for_each(|_| output.write(&part(channels)).unwrap());
}

#[test]
fn kortet_far_de_kanaler_det_har() {
    let wish = |channels| Wishes { channels, ..Wishes::default() };
    for (says, takes, channels, wanted) in [
        (2, 2, Channels::Auto, 2), (6, 6, Channels::Auto, 6), (8, 8, Channels::Auto, 8), (4, 4, Channels::Auto, 2),
        (8, 8, Channels::Stereo, 2), (2, 6, Channels::Surround, 6), (32, 32, Channels::Auto, 8),
    ] {
        let (_, _, mut output) = start(&[("default", says, takes)], wish(channels));
        assert_eq!(output.settings().channels, wanted, "{says} {channels:?}");
    }
    // Commercials in stereo in the middle of a 5.1 broadcast: the same device, and the sound in front.
    let (world, _, mut output) = start(&[("default", 6, 6)], wish(Channels::Auto));
    play(&mut output, 6, 3);
    assert_eq!(last(&world), ("default".into(), vec![0.1, 0.2, 0.3, 0.4, 0.5, 0.6], 1));
    play(&mut output, 2, 3);
    assert_eq!(last(&world), ("default".into(), vec![0.1, 0.2, 0.0, 0.0, 0.0, 0.0], 1));
    play(&mut output, 1, 3);
    assert_eq!(last(&world), ("default".into(), vec![0.1, 0.1, 0.0, 0.0, 0.0, 0.0], 1));
    // From stereo to 5.1 it must be opened again.
    let (world, control, mut output) = start(&[("default", 6, 6)], wish(Channels::Auto));
    play(&mut output, 2, 3);
    play(&mut output, 6, 3);
    assert_eq!(last(&world).2, 2);
    // Stereo is wanted while 5.1 plays: downmixed at once.
    control.change(|w| w.channels = Channels::Stereo);
    play(&mut output, 6, 3);
    let (_, heard, opened) = last(&world);
    println!("5.1 till stereo: {heard:?}");
    let sum = 1.0 + 2.0 * 0.5f32.sqrt();
    assert!((heard[0] - (0.1 + 0.707 * 0.8) / sum).abs() < 0.002 && heard.len() == 2 && opened == 3, "{heard:?}");
    // A device that promises too much gets stereo.
    let (world, _, mut output) = start(&[("default", 8, 2)], wish(Channels::Auto));
    play(&mut output, 8, 3);
    assert_eq!(last(&world).1.len(), 2);
}

#[test]
fn byte_av_utgang_medan_det_spelar() {
    let (world, control, mut output) = start(&[("default", 2, 2), ("hdmi", 6, 6)], Wishes::default());
    play(&mut output, 2, 15);
    control.change(|w| w.device = "hdmi".into());
    let before = Instant::now();
    output.write(&part(2)).unwrap();
    println!("bytet tog {:.0} ms", before.elapsed().as_secs_f64() * 1000.0);
    assert!(before.elapsed() < Duration::from_millis(200), "bara det som låg i kö");
    assert_eq!(output.settings().channels, 6);
    play(&mut output, 2, 5);
    assert_eq!((last(&world).0.as_str(), control.trouble()), ("hdmi", None));
    // The same wish once more does nothing.
    control.change(|w| w.device = "hdmi".into());
    play(&mut output, 2, 5);
    assert_eq!(last(&world).2, 2);
    // Everything that was played is somewhere, and each device starts softly.
    let world = world.lock().unwrap();
    // Except the 4 ms that the old device fades out with.
    let all: usize = world.heard.iter().map(|h| h.2.len()).sum();
    assert_eq!(all, 26 * 960 + 2 * 193);
    let first = world.heard.iter().find(|h| h.0 == "hdmi").unwrap();
    assert!(first.2[0].abs() < 0.001 && first.2[1].abs() < 0.001);
}

#[test]
fn ett_kort_som_forsvinner_och_kommer_tillbaka() {
    let wishes = Wishes { device: "usb".into(), ..Wishes::default() };
    let (world, control, mut output) = start(&[("default", 2, 2), ("usb", 2, 2)], wishes);
    let gone = |name| world.lock().unwrap().cards.remove(name);
    play(&mut output, 2, 30);
    assert_eq!((last(&world).0.as_str(), control.trouble()), ("usb", None));
    gone("usb");
    play(&mut output, 2, 5);
    assert_eq!(last(&world).0, "default");
    println!("{}", control.trouble().unwrap());
    // No device at all: silent, but time goes at the right pace.
    gone("default");
    let since = Instant::now();
    play(&mut output, 2, 60);
    let taken = since.elapsed().as_secs_f64() + output.delay();
    println!("tyst i {taken:.3} s: {}", control.trouble().unwrap());
    assert!((taken - 0.6).abs() < 0.1, "{taken}");
    // Back by itself.
    world.lock().unwrap().cards.insert("usb", (2, 2));
    let since = Instant::now();
    while last(&world).0 != "usb" || control.trouble().is_some() {
        play(&mut output, 2, 5);
        assert!(since.elapsed() < Duration::from_secs(9), "{:?}", control.trouble());
    }
    println!("tillbaka efter {:.1} s", since.elapsed().as_secs_f64());
    drop(output);
    // A device that has never existed.
    let (world, control, mut output) = start(&[("default", 2, 2)], Wishes { device: "wrong name".into(), ..Wishes::default() });
    play(&mut output, 2, 2);
    assert!(last(&world).0 == "default" && control.trouble().is_some());
    drop(output);
    assert_eq!(control.trouble(), None);
}

#[test]
fn starkt_ljud_begransas() {
    let (world, _, mut output) = start(&[("default", 2, 2)], Wishes::default());
    output.configure(format(2)).unwrap();
    let loud: Vec<f32> = (0..9600).map(|n| 2.5 * ((n / 2) as f32 * 0.05).sin()).collect();
    loud.chunks(960).for_each(|c| output.write(c).unwrap());
    let all: Vec<f32> = world.lock().unwrap().heard.iter().flat_map(|h| h.2.clone()).collect();
    let peak = all.iter().fold(0.0f32, |m, v| m.max(v.abs()));
    assert!((0.9..=1.0).contains(&peak), "{peak}");
}
