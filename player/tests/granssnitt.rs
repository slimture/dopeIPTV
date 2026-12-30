//! The interface without a window: what is visible must be clickable.
#![cfg(feature = "prov")]
#[allow(dead_code)]
#[path = "../src/prov/ui/mod.rs"]
mod ui;
#[allow(dead_code)]
#[path = "../src/prov/window.rs"]
mod window;

use dopeplayer::draw::{canvas::Canvas, font::Fonts};
use std::time::{Duration, Instant};
use ui::{Action, Status, Ui, playlist::Channel};
use window::Input;

const ENTER: u32 = 13;
const DOWN: u32 = 0x4000_0051;
const UP: u32 = 0x4000_0052;

fn channels(count: usize) -> Vec<Channel> {
    let groups = ["Sverige", "Sport", "Film och serier"];
    let channel = |n: usize| Channel {
        name: format!("Kanal {n} på åäö"),
        group: groups[n % 3].into(),
        address: format!("http://exempel.test/{n}"),
        agent: None,
    };
    (0..count).map(channel).collect()
}

fn film() -> Status {
    Status {
        open: true, title: "En lång film.mkv".into(), position: Some(3725), duration: Some(7450), can_seek: true,
        volume: 0.8, facts: vec!["Picture: MPEG-2".into(), "1920 × 1080, 25,00 bilder/s".into()], ..Status::default()
    }
}

struct Screen {
    ui: Ui,
    canvas: Canvas,
    now: Instant,
    scale: f32,
}

impl Screen {
    fn new(scale: f32) -> Self {
        let mut this =
            Self { ui: Ui::new(), canvas: Canvas::new(Fonts::system().unwrap()), now: Instant::now(), scale };
        this.draw("start");
        this
    }

    /// Also saves what is visible when DOPE_BILDER is a folder.
    fn draw(&mut self, name: &str) {
        let size = |points: f32| (points * self.scale) as usize;
        self.ui.draw(&mut self.canvas, size(1280.0), size(720.0), self.scale);
        let Ok(folder) = std::env::var("DOPE_BILDER") else { return };
        let mut out = format!("P6 {} {} 255\n", self.canvas.width, self.canvas.height).into_bytes();
        for p in self.canvas.pixels.chunks_exact(4) {
            // As if on top of a blue picture.
            out.extend([20, 60, 110].iter().zip(p).map(|(b, c)| (b * (255 - i32::from(p[3])) / 255 + i32::from(*c)) as u8));
        }
        std::fs::write(format!("{folder}/{name}-{}.ppm", self.scale), out).unwrap();
    }

    fn send(&mut self, input: Input) -> Option<Action> {
        let action = self.ui.handle(&input, self.now);
        self.draw("sist");
        action
    }

    fn click(&mut self, x: f32, y: f32) -> Option<Action> {
        self.send(Input::Press { x, y, double: false })
    }

    fn key(&mut self, key: u32) -> Option<Action> {
        self.send(Input::Key { key, control: false })
    }

    fn alpha(&self, x: f32, y: f32) -> u8 {
        let at = (y * self.scale) as usize * self.canvas.width + (x * self.scale) as usize;
        self.canvas.pixels[at * 4 + 3]
    }
}

#[test]
fn startsidan() {
    for scale in [1.0, 2.0] {
        let mut s = Screen::new(scale);
        assert_eq!(s.click(640.0, 300.0), Some(Action::OpenFile));
        assert_eq!(s.click(640.0, 360.0), Some(Action::Paste));
        assert_eq!(s.click(100.0, 100.0), None);
        assert_eq!(s.send(Input::Key { key: 'v' as u32, control: true }), Some(Action::Paste));
        assert_eq!(s.key('q' as u32), Some(Action::Quit));
    }
}

#[test]
fn listan_soks_rullas_och_klickas() {
    let mut s = Screen::new(1.0);
    s.ui.set_channels(channels(50_000));
    s.draw("lista");
    assert_eq!(s.click(100.0, 80.0), Some(Action::Play(0)));
    assert_eq!(s.click(100.0, 130.0), Some(Action::Play(1)));
    s.send(Input::Move(100.0, 200.0));
    s.send(Input::Wheel(-2.0));
    assert_eq!(s.click(100.0, 80.0), Some(Action::Play(3)));
    // The buttons are below the list.
    assert_ne!(s.click(100.0, 700.0).map(|a| matches!(a, Action::Play(_))), Some(true));

    s.click(100.0, 30.0);
    for text in ["SPORT", " 49 ", "Q"] {
        s.send(Input::Text(text.into()));
    }
    assert_eq!(s.key('q' as u32), None, "bokstäver hör till sökningen");
    s.key(8);
    s.draw("sokning");
    // Every third is sport, and 49 first occurs in channel 49.
    assert_eq!(s.key(ENTER), Some(Action::Play(49)));
    s.ui.set_playing(Some(49));
    assert_eq!(s.ui.neighbour(1), Some(349));
    assert_eq!(s.key(DOWN), None);
    assert_eq!(s.key(ENTER), Some(Action::Play(349)));
    assert_eq!(s.key('q' as u32), Some(Action::Quit), "sökningen är klar");
}

#[test]
fn upp_ar_nasta_kanal_utan_lista() {
    let mut s = Screen::new(1.0);
    s.ui.set_channels(channels(3));
    s.ui.set_playing(Some(2));
    s.key('l' as u32);
    assert_eq!(s.key(UP), Some(Action::Play(0)));
    assert_eq!(s.key(DOWN), Some(Action::Play(1)));
}

#[test]
fn spola_volym_och_knappar() {
    let mut s = Screen::new(1.0);
    s.ui.set_status(film());
    s.key('i' as u32);
    s.draw("film");
    assert_eq!(s.click(30.0, 688.0), Some(Action::Pause));
    assert_eq!(s.click(1245.0, 688.0), Some(Action::Fullscreen));
    // Somewhere on the row with the time it is possible to seek to the middle.
    let part = |a| if let Some(Action::SeekTo(part)) = a { Some(part) } else { None };
    let hits: Vec<f64> = (0..1280).step_by(10).filter_map(|x| part(s.click(x as f32, 700.0))).collect();
    assert!(hits.len() > 50 && hits.is_sorted() && hits[0] < 0.03 && *hits.last().unwrap() > 0.97, "{hits:?}");
    let volume = |a| if let Some(Action::Volume(v)) = a { Some(v) } else { None };
    let hits: Vec<f32> = (0..1280).step_by(4).filter_map(|x| volume(s.click(x as f32, 688.0))).collect();
    assert!(hits.len() > 15 && hits.is_sorted(), "{hits:?}");
    assert_eq!(s.send(Input::Press { x: 600.0, y: 300.0, double: true }), Some(Action::Fullscreen));
}

#[test]
fn knapparna_forsvinner_nar_musen_ar_stilla() {
    let mut s = Screen::new(1.0);
    s.ui.set_status(film());
    s.send(Input::Move(600.0, 300.0));
    assert!(s.alpha(600.0, 700.0) > 200 && s.alpha(600.0, 300.0) == 0);
    let later = s.now + Duration::from_secs(4);
    assert!(s.ui.tick(later) && s.ui.is_hidden());
    s.draw("tom");
    assert!(s.canvas.pixels.iter().all(|&p| p == 0));
    assert!(!s.ui.tick(later), "ritas inte om i onödan");
    s.now = later;
    s.send(Input::Move(610.0, 300.0));
    assert!(s.alpha(600.0, 700.0) > 200);
    // When paused and on errors they may stay.
    s.ui.set_status(Status { paused: true, error: Some("Servern svarade 404".into()), ..film() });
    s.ui.tick(later + Duration::from_secs(60));
    assert!(!s.ui.is_hidden());
    s.draw("fel");
}
