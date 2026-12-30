//! A simple user interface for testing the player: start page, channel list and button row. Nothing here
//! belongs to a certain platform. The window provides events and shows the surface.
pub mod playlist;

use crate::window::Input;
use dopeplayer::draw::canvas::{Canvas, Color, Rect};
use playlist::Channel;
use std::time::{Duration, Instant};

const PANEL: Color = [18, 20, 26, 235];
const FIELD: Color = [255, 255, 255, 22];
const HOVER: Color = [255, 255, 255, 30];
const BLUE: Color = [58, 130, 246, 255];
const WHITE: Color = [240, 242, 246, 255];
const GREY: Color = [160, 166, 178, 255];
const RED: Color = [255, 138, 128, 255];

/// The buttons are shown this long after the mouse has stopped.
const LINGER: Duration = Duration::from_secs(3);
const ROW: f32 = 40.0;
const TOP: f32 = 64.0;

/// What the program is to do.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Action {
    OpenFile,
    Paste,
    /// The channel with that number in the list.
    Play(usize),
    Pause,
    /// To a fraction of the whole length, from 0 to 1.
    SeekTo(f64),
    /// Forward or backward, in seconds.
    Skip(f64),
    Volume(f32),
    Mute,
    Fullscreen,
    LeaveFullscreen,
    Quit,
}

/// What can be clicked.
#[derive(Debug, Clone, Copy, PartialEq)]
enum Target {
    Do(Action),
    Seek,
    Volume,
    Search,
    List,
    Info,
    /// Catches the click so that it does not reach the picture.
    Nothing,
}

/// What is to be shown, from the player.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Status {
    /// Something is open.
    pub open: bool,
    pub paused: bool,
    pub title: String,
    pub position: Option<u64>,
    pub duration: Option<u64>,
    pub can_seek: bool,
    /// From the network and without an end.
    pub live: bool,
    pub volume: f32,
    pub muted: bool,
    /// What is in progress, for example that a list is being fetched.
    pub note: Option<String>,
    pub error: Option<String>,
    /// The lines in the info box.
    pub facts: Vec<String>,
}

pub struct Ui {
    channels: Vec<Channel>,
    /// Name and group in lower case, for the search.
    keys: Vec<String>,
    /// The channels the search gives.
    found: Vec<usize>,
    query: String,
    searching: bool,
    list: bool,
    info: bool,
    scroll: f32,
    playing: Option<usize>,
    /// The row the arrow keys are on, in `found`.
    chosen: usize,
    status: Status,
    mouse: Option<(f32, f32)>,
    moved: Instant,
    shown: bool,
    dirty: bool,
    targets: Vec<(Rect, Target)>,
    /// The size of the window in points, which the mouse is counted in.
    size: (f32, f32),
}

impl Default for Ui {
    fn default() -> Self {
        Self::new()
    }
}

impl Ui {
    pub fn new() -> Self {
        Self {
            channels: Vec::new(),
            keys: Vec::new(),
            found: Vec::new(),
            query: String::new(),
            searching: false,
            list: false,
            info: false,
            scroll: 0.0,
            playing: None,
            chosen: 0,
            status: Status::default(),
            mouse: None,
            moved: Instant::now(),
            shown: true,
            dirty: true,
            targets: Vec::new(),
            size: (1280.0, 720.0),
        }
    }

    pub fn set_channels(&mut self, channels: Vec<Channel>) {
        self.keys = channels.iter().map(|c| format!("{} {}", c.name, c.group).to_lowercase()).collect();
        self.list = channels.len() > 1;
        self.channels = channels;
        self.playing = None;
        self.query.clear();
        self.search();
    }

    pub fn channel(&self, number: usize) -> Option<&Channel> {
        self.channels.get(number)
    }

    pub fn set_playing(&mut self, number: Option<usize>) {
        self.playing = number;
        if let Some(at) = number.and_then(|n| self.found.iter().position(|&f| f == n)) {
            self.choose(at);
        }
        self.dirty = true;
    }

    /// The channel `step` steps away in the list shown, wrapping around.
    pub fn neighbour(&self, step: isize) -> Option<usize> {
        let count = self.found.len() as isize;
        let at = self.playing.and_then(|p| self.found.iter().position(|&f| f == p));
        match at {
            Some(at) if count > 1 => Some(self.found[(at as isize + step).rem_euclid(count) as usize]),
            Some(_) => None,
            None => self.found.first().copied(),
        }
    }

    pub fn set_status(&mut self, status: Status) {
        if status != self.status {
            self.status = status;
            self.dirty = true;
        }
    }

    /// The mouse is still and nothing needs to be shown: then the pointer is to go too.
    pub fn is_hidden(&self) -> bool {
        !self.shown
    }

    fn wake(&mut self, now: Instant) {
        self.moved = now;
        self.dirty |= !self.shown;
        self.shown = true;
    }

    /// Does the surface need to be redrawn?
    pub fn tick(&mut self, now: Instant) -> bool {
        let busy = !self.status.open || self.status.paused || self.searching || self.status.error.is_some();
        if self.shown && !busy && now - self.moved > LINGER {
            self.shown = false;
            self.dirty = true;
        }
        self.dirty
    }

    fn search(&mut self) {
        let query = self.query.to_lowercase();
        let words: Vec<&str> = query.split_whitespace().collect();
        let fits = |key: &String| words.iter().all(|w| key.contains(w));
        self.found = (0..self.channels.len()).filter(|&n| fits(&self.keys[n])).collect();
        (self.chosen, self.scroll) = (0, 0.0);
        self.dirty = true;
    }

    /// The rows shown are this many points high.
    fn view(&self) -> f32 {
        (self.size.1 - TOP - BAR).max(ROW)
    }

    fn scroll_by(&mut self, by: f32) {
        let most = (self.found.len() as f32 * ROW - self.view()).max(0.0);
        self.scroll = (self.scroll + by).clamp(0.0, most);
        self.dirty = true;
    }

    fn choose(&mut self, at: usize) {
        self.chosen = at.min(self.found.len().saturating_sub(1));
        let top = self.chosen as f32 * ROW;
        self.scroll = self.scroll.clamp((top + ROW - self.view()).max(0.0), top);
        self.scroll_by(0.0);
    }

    fn target(&self, x: f32, y: f32) -> Option<(Rect, Target)> {
        self.targets.iter().rev().find(|(r, _)| r.holds(x, y)).copied()
    }

    pub fn handle(&mut self, input: &Input, now: Instant) -> Option<Action> {
        match input {
            Input::Close => return Some(Action::Quit),
            Input::Redraw => self.dirty = true,
            Input::Move(x, y) => {
                self.wake(now);
                let old = self.mouse.and_then(|(x, y)| self.target(x, y));
                self.mouse = Some((*x, *y));
                self.dirty |= old != self.target(*x, *y);
            }
            Input::Leave => {
                self.mouse = None;
                self.dirty = true;
            }
            Input::Wheel(by) => {
                self.wake(now);
                let over = self.mouse.is_some_and(|(x, _)| x < LIST);
                if self.list && over {
                    self.scroll_by(-by * ROW * 1.5);
                } else {
                    return Some(Action::Volume((self.status.volume + by * 0.05).clamp(0.0, 1.0)));
                }
            }
            Input::Press { x, y, double } => {
                self.wake(now);
                self.mouse = Some((*x, *y));
                return self.press(*x, *y, *double);
            }
            Input::Text(text) if self.searching => {
                self.query.extend(text.chars().filter(|c| !c.is_control()));
                self.search();
            }
            Input::Key { key, control } => {
                self.wake(now);
                return self.key(*key, *control);
            }
            Input::Text(_) | Input::Files(_) | Input::Dropped(_) => {}
        }
        None
    }

    fn press(&mut self, x: f32, y: f32, double: bool) -> Option<Action> {
        let hit = self.target(x, y);
        let searching = matches!(hit, Some((_, Target::Search)));
        self.dirty |= searching != self.searching;
        self.searching = searching;
        let Some((r, target)) = hit else { return double.then_some(Action::Fullscreen) };
        let part = ((x - r.x) / r.w).clamp(0.0, 1.0);
        match target {
            Target::Do(action) => return Some(action),
            Target::Seek => return Some(Action::SeekTo(part.into())),
            Target::Volume => return Some(Action::Volume(part)),
            Target::List => self.list = !self.list,
            Target::Info => self.info = !self.info,
            Target::Search | Target::Nothing => return None,
        }
        self.dirty = true;
        None
    }

    fn key(&mut self, key: u32, control: bool) -> Option<Action> {
        const ESCAPE: u32 = 0x1b;
        const ENTER: u32 = 0x0d;
        const RIGHT: u32 = 0x4000_004f;
        const LEFT: u32 = 0x4000_0050;
        const DOWN: u32 = 0x4000_0051;
        const UP: u32 = 0x4000_0052;
        const PAGE_UP: u32 = 0x4000_004b;
        const PAGE_DOWN: u32 = 0x4000_004e;
        let letter = char::from_u32(key).unwrap_or('\0');
        let listed = self.list && !self.found.is_empty();
        match (key, letter) {
            (_, 'v') if control => return Some(Action::Paste),
            (_, 'o') if control => return Some(Action::OpenFile),
            (_, 'q') if control => return Some(Action::Quit),
            (_, 'f') if control => {
                (self.list, self.searching) = (!self.channels.is_empty(), !self.channels.is_empty());
            }
            (UP, _) if listed => self.choose(self.chosen.saturating_sub(1)),
            (DOWN, _) if listed => self.choose(self.chosen + 1),
            (ENTER, _) if listed => {
                self.searching = false;
                return Some(Action::Play(self.found[self.chosen]));
            }
            // As on a remote control: up is the next channel.
            (UP | PAGE_UP, _) => return self.neighbour(1).map(Action::Play),
            (DOWN | PAGE_DOWN, _) => return self.neighbour(-1).map(Action::Play),
            (ESCAPE, _) if self.searching => {
                self.searching = false;
                self.query.clear();
                self.search();
            }
            (ESCAPE, _) => return Some(Action::LeaveFullscreen),
            (8, _) if self.searching => {
                self.query.pop();
                self.search();
            }
            _ if self.searching || control => return None,
            (LEFT, _) => return Some(Action::Skip(-10.0)),
            (RIGHT, _) => return Some(Action::Skip(10.0)),
            (_, ' ') => return Some(Action::Pause),
            (_, 'f') => return Some(Action::Fullscreen),
            (_, 'm') => return Some(Action::Mute),
            (_, 'o') => return Some(Action::OpenFile),
            (_, 'q') => return Some(Action::Quit),
            (_, 'l') => self.list = !self.list,
            (_, 'i') => self.info = !self.info,
            _ => return None,
        }
        self.dirty = true;
        None
    }

    /// Draws everything in a surface of `width` times `height` pixels. `scale` is
    /// how many pixels there are to a point.
    pub fn draw(&mut self, canvas: &mut Canvas, width: usize, height: usize, scale: f32) {
        canvas.clear(width, height);
        self.size = (width as f32 / scale, height as f32 / scale);
        self.targets.clear();
        self.dirty = false;
        let mut p = Painter { canvas, scale, mouse: self.mouse, targets: &mut self.targets };
        let (w, h) = self.size;
        let s = &self.status;
        if !s.open {
            p.fill(Rect::new(0.0, 0.0, w, h), 0.0, [12, 13, 17, 255]);
        }
        if self.info && !s.facts.is_empty() {
            p.info(&s.facts, w);
        }
        if !self.shown {
            return;
        }
        let panel = self.list && !self.channels.is_empty();
        let left = if panel { LIST } else { 0.0 };
        if !s.open {
            p.start(Rect::new(left, 0.0, w - left, h - BAR));
        }
        p.message(s, Rect::new(left, 0.0, w - left, h - BAR));
        if panel {
            self.scroll = self.scroll.min((self.found.len() as f32 * ROW - (h - TOP - BAR)).max(0.0));
            let first = (self.scroll / ROW) as usize;
            let rows = Rect::new(0.0, TOP, LIST, h - TOP - BAR);
            p.fill(Rect::new(0.0, 0.0, LIST, h - BAR), 0.0, PANEL);
            p.targets.push((Rect::new(0.0, 0.0, LIST, h - BAR), Target::Nothing));
            p.search(&self.query, self.searching, self.found.len());
            p.canvas.clip = p.pixels(rows);
            for (n, &number) in self.found.iter().enumerate().skip(first).take((rows.h / ROW) as usize + 2) {
                let r = Rect::new(8.0, TOP + n as f32 * ROW - self.scroll, LIST - 16.0, ROW);
                let c = &self.channels[number];
                p.channel(c, r, rows, number, self.playing == Some(number), n == self.chosen);
            }
            p.canvas.unclip();
            let all = self.found.len() as f32 * ROW;
            if all > rows.h {
                let size = (rows.h * rows.h / all).max(24.0);
                let at = self.scroll / (all - rows.h) * (rows.h - size);
                p.fill(Rect::new(LIST - 6.0, TOP + at, 3.0, size), 1.5, [255, 255, 255, 70]);
            }
        }
        p.bar(s, Rect::new(0.0, h - BAR, w, BAR), self.channels.len() > 1);
    }
}

const BAR: f32 = 64.0;
const LIST: f32 = 340.0;

fn clock(seconds: u64) -> String {
    let (h, m, s) = (seconds / 3600, seconds / 60 % 60, seconds % 60);
    if h > 0 { format!("{h}:{m:02}:{s:02}") } else { format!("{m}:{s:02}") }
}

/// Draws in points, and remembers where it can be clicked.
struct Painter<'a> {
    canvas: &'a mut Canvas,
    scale: f32,
    mouse: Option<(f32, f32)>,
    targets: &'a mut Vec<(Rect, Target)>,
}

impl Painter<'_> {
    fn pixels(&self, r: Rect) -> Rect {
        let s = self.scale;
        Rect::new(r.x * s, r.y * s, r.w * s, r.h * s)
    }

    fn fill(&mut self, r: Rect, radius: f32, color: Color) {
        self.canvas.fill(self.pixels(r), radius * self.scale, color);
    }

    fn label(&mut self, text: &str, r: Rect, size: f32, color: Color) {
        self.canvas.label(text, self.pixels(r), size * self.scale, color);
    }

    fn centered(&mut self, text: &str, r: Rect, size: f32, color: Color) {
        self.canvas.centered(text, self.pixels(r), size * self.scale, color);
    }

    fn polygon(&mut self, r: Rect, points: &[(f32, f32)], color: Color) {
        let place = |&(x, y): &(f32, f32)| ((r.x + x * r.w) * self.scale, (r.y + y * r.h) * self.scale);
        self.canvas.polygon(&points.iter().map(place).collect::<Vec<_>>(), color);
    }

    fn is_over(&self, r: Rect) -> bool {
        self.mouse.is_some_and(|(x, y)| r.holds(x, y))
    }

    /// A surface that lights up under the mouse.
    fn button(&mut self, r: Rect, target: Target) {
        if self.is_over(r) {
            self.fill(r, 8.0, HOVER);
        }
        self.targets.push((r, target));
    }

    fn start(&mut self, r: Rect) {
        let (x, y) = (r.x + r.w / 2.0, r.y + r.h / 2.0);
        self.centered("dopeplayer", Rect::new(r.x, y - 120.0, r.w, 48.0), 36.0, WHITE);
        for (n, (text, action)) in
            [("Open a file or channel list", Action::OpenFile), ("Paste address", Action::Paste)].into_iter().enumerate()
        {
            let b = Rect::new(x - 140.0, y - 44.0 + 56.0 * n as f32, 280.0, 46.0);
            self.fill(b, 10.0, if n == 0 { BLUE } else { FIELD });
            self.button(b, Target::Do(action));
            self.centered(text, b, 16.0, WHITE);
        }
        self.centered("You can also drag a file here", Rect::new(r.x, y + 76.0, r.w, 24.0), 14.0, GREY);
    }

    fn message(&mut self, s: &Status, r: Rect) {
        let (text, color) = match (&s.error, &s.note) {
            (Some(error), _) => (error, RED),
            (None, Some(note)) => (note, WHITE),
            _ => return,
        };
        let size = 15.0;
        let width = (self.canvas.fonts.width(text, size * self.scale) / self.scale + 40.0).min(r.w - 32.0);
        let b = Rect::new(r.x + (r.w - width) / 2.0, r.y + r.h - 60.0, width, 40.0);
        self.fill(b, 10.0, PANEL);
        self.centered(text, b.inside(8.0), size, color);
    }

    fn info(&mut self, facts: &[String], w: f32) {
        let r = Rect::new(w - 376.0, 16.0, 360.0, facts.len() as f32 * 22.0 + 20.0);
        self.fill(r, 10.0, PANEL);
        for (n, fact) in facts.iter().enumerate() {
            self.label(fact, Rect::new(r.x + 14.0, r.y + 10.0 + 22.0 * n as f32, r.w - 28.0, 22.0), 13.0, WHITE);
        }
    }

    fn search(&mut self, query: &str, active: bool, count: usize) {
        let r = Rect::new(12.0, 14.0, LIST - 24.0, 38.0);
        self.fill(r, 8.0, if active { HOVER } else { FIELD });
        self.targets.push((r, Target::Search));
        let inner = Rect::new(r.x + 12.0, r.y, r.w - 24.0, r.h);
        if query.is_empty() && !active {
            self.label(&format!("Search among {count} channels"), inner, 14.0, GREY);
        } else {
            self.label(&format!("{query}{}", if active { "|" } else { "" }), inner, 14.0, WHITE);
        }
    }

    fn channel(&mut self, c: &Channel, r: Rect, rows: Rect, number: usize, playing: bool, chosen: bool) {
        if playing {
            self.fill(r, 8.0, [BLUE[0], BLUE[1], BLUE[2], 200]);
        } else if chosen {
            self.fill(r, 8.0, FIELD);
        }
        // The row may stick out under the search box or the buttons.
        let (top, bottom) = (r.y.max(rows.y), (r.y + r.h).min(rows.y + rows.h));
        if bottom > top {
            self.button(Rect::new(r.x, top, r.w, bottom - top), Target::Do(Action::Play(number)));
        }
        let inner = Rect::new(r.x + 10.0, r.y, r.w - 20.0, r.h);
        if c.group.is_empty() {
            return self.label(&c.name, inner, 15.0, WHITE);
        }
        self.label(&c.name, Rect { h: 25.0, ..inner }, 15.0, WHITE);
        let group = Rect::new(inner.x, inner.y + 20.0, inner.w, 18.0);
        self.label(&c.group, group, 11.0, if playing { WHITE } else { GREY });
    }

    fn bar(&mut self, s: &Status, r: Rect, list: bool) {
        self.fill(r, 0.0, PANEL);
        self.targets.push((r, Target::Nothing));
        let middle = r.y + r.h / 2.0;
        let square = |x: f32| Rect::new(x, middle - 20.0, 40.0, 40.0);
        // From the left.
        let mut left = 12.0;
        let mut next = |width: f32| {
            left += width;
            left - width
        };
        if s.open {
            let b = square(next(48.0));
            self.button(b, Target::Do(Action::Pause));
            let icon = b.inside(12.0);
            if s.paused {
                self.polygon(icon, &[(0.1, 0.0), (1.0, 0.5), (0.1, 1.0)], WHITE);
            } else {
                for x in [0.1, 0.6] {
                    self.fill(Rect::new(icon.x + x * icon.w, icon.y, icon.w * 0.3, icon.h), 1.0, WHITE);
                }
            }
        }
        if list {
            let b = square(next(48.0));
            self.button(b, Target::List);
            for n in 0..3 {
                self.fill(Rect::new(b.x + 11.0, b.y + 12.0 + 7.0 * n as f32, 18.0, 2.0), 1.0, WHITE);
            }
        }
        let b = square(next(52.0));
        self.button(b, Target::Do(Action::OpenFile));
        for (x, y, w, h) in [(19.0, 11.0, 2.0, 18.0), (11.0, 19.0, 18.0, 2.0)] {
            self.fill(Rect::new(b.x + x, b.y + y, w, h), 1.0, WHITE);
        }
        if !s.open {
            return;
        }
        // From the right.
        let mut right = r.w - 12.0;
        let mut back = |width: f32| {
            right -= width;
            right
        };
        let b = square(back(40.0));
        self.button(b, Target::Do(Action::Fullscreen));
        let icon = b.inside(12.0);
        for (x, y) in [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)] {
            let turn = |v: f32, way: f32| if way == 0.0 { v } else { 1.0 - v };
            self.polygon(icon, &[(0.0, 0.0), (0.42, 0.0), (0.0, 0.42)].map(|(a, b)| (turn(a, x), turn(b, y))), WHITE);
        }
        let b = square(back(44.0));
        self.button(b, Target::Info);
        self.centered("i", b, 17.0, WHITE);
        let slider = Rect::new(back(96.0), middle - 10.0, 84.0, 20.0);
        self.slider(slider, if s.muted { 0.0 } else { s.volume }, WHITE);
        self.targets.push((slider, Target::Volume));
        let b = square(back(46.0));
        self.button(b, Target::Do(Action::Mute));
        let icon = b.inside(11.0);
        let horn = [(0.0, 0.3), (0.25, 0.3), (0.6, 0.0), (0.6, 1.0), (0.25, 0.7), (0.0, 0.7)];
        self.polygon(icon, &horn, if s.muted { GREY } else { WHITE });
        if s.muted {
            self.polygon(icon, &[(0.0, 0.04), (0.08, 0.0), (1.0, 0.96), (0.92, 1.0)], RED);
        }
        // In between: the title and the time.
        let space = Rect::new(left, r.y, right - left - 12.0, r.h);
        let (upper, lower) = (Rect { h: 34.0, ..space }, Rect::new(space.x, r.y + 32.0, space.w, 22.0));
        let at = s.position.map(clock).unwrap_or_default();
        match s.duration.filter(|&d| s.can_seek && d > 0) {
            Some(duration) => {
                self.label(&s.title, upper, 14.0, WHITE);
                let side = 58.0;
                self.label(&at, Rect { w: side, ..lower }, 12.0, GREY);
                let end = Rect::new(lower.x + lower.w - side + 8.0, lower.y, side - 8.0, lower.h);
                self.label(&clock(duration), end, 12.0, GREY);
                let track = Rect::new(lower.x + side, lower.y, (lower.w - 2.0 * side).max(10.0), lower.h);
                self.slider(track, s.position.unwrap_or(0) as f32 / duration as f32, BLUE);
                self.targets.push((track, Target::Seek));
            }
            None => {
                self.label(&s.title, upper, 15.0, WHITE);
                self.label(if s.live { "Live" } else { &at }, lower, 12.0, GREY);
            }
        }
    }

    fn slider(&mut self, r: Rect, part: f32, color: Color) {
        let part = part.clamp(0.0, 1.0);
        let y = r.y + r.h / 2.0;
        self.fill(Rect::new(r.x, y - 2.0, r.w, 4.0), 2.0, [255, 255, 255, 60]);
        self.fill(Rect::new(r.x, y - 2.0, r.w * part, 4.0), 2.0, color);
        let knob = if self.is_over(r) { 7.0 } else { 5.0 };
        self.fill(Rect::new(r.x + r.w * part - knob, y - knob, 2.0 * knob, 2.0 * knob), knob, WHITE);
    }
}
