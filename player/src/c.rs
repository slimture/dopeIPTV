//! Gränssnittet för andra språk. Beskrivet i `include/dopeplayer.h`.
mod look;
mod music;
mod record;
mod show;
mod trial;

use crate::audio::passthrough::Kinds;
use crate::audio::output::{self, Channels, Control, Device, Output};
use crate::audio::stretch::{FASTEST, SLOWEST};
use crate::net::http::Transport;
use crate::net::tls::{self, Tls, host::{Functions, Host}};
use crate::net::url::{Url, is_address};
use crate::net::{Cause, Feed, Options};
use crate::demux::{Codec, keys::Keys};
use crate::protect::license::Unreadable;
use crate::protect::widevine::{Maker, Stage};
use crate::protect::{License, Licensing, Outcome, System};
use crate::draw::{figure::{self, Figure, Figures}, font::Fonts, fonts, still::Still, subtitles::Subtitles, view::{SHARPEST, Shape, View, Zoom}};
use crate::player::memory::Memory;
use crate::player::tracks::{Choice, Id, Kind, Pick, Wishes};
use crate::player::unplayable;
use crate::player::{Deinterlace, FASTEST_DISPLAY, SLOWEST_DISPLAY, MOST_BEHIND, MOST_DELAY, MOST_SOUND_DELAY, Player, Poll, Source, TextFrom, can_show};
use crate::record::Fail;
use crate::show::{SKIPPED, Shared, sight::Sight};
use crate::text::{Cue, Look, Rgba};
use crate::video::{Matrix, Picture, Primaries, Sampling, Transfer, card, tone::{self, Mapping}};
use crate::gl::{Overlay, Overlays, Renderer};
#[cfg(target_vendor = "apple")]
use crate::metal::Renderer as Metal;
use std::collections::VecDeque;
use std::ffi::{CStr, c_char, c_void};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

/// Så många MB av en sändning får sparas i minnet, och på disken.
const MOST_SHIFT: usize = 8192;
/// Så många MB kan avkodaren få till bilder. Under det ryms knappt HD.
const LEAST_MEMORY: usize = 64;
const MOST_MEMORY: usize = 65536;
const MOST_DISK: usize = 4 << 20;

/// Sist: hur många gånger någon har öppnat eller stoppat.
pub struct Handle(Mutex<Inner>, Arc<Bell>, AtomicU64, Stage);

/// Väcker den som väntar på nästa bild när något annat än tiden kan ha ändrat den.
#[derive(Default)]
struct Bell {
    rung: Mutex<bool>,
    /// För `dope_wait_frame`.
    woken: Condvar,
    show: Mutex<Option<Arc<Shared>>>,
}

impl Bell {
    fn ring(&self) {
        *self.rung.lock().unwrap_or_else(|e| e.into_inner()) = true;
        self.woken.notify_all();
        if let Some(show) = &*self.show.lock().unwrap_or_else(|e| e.into_inner()) {
            show.wake();
        }
    }
}

/// Räknar bilderna som byts mot nästa innan de har ritats, för att den som ritar
/// inte hinner. En dold bild ritas inte alls, och då är inget tappat.
#[derive(Default)]
pub(crate) struct Undrawn {
    /// Bilden som visas nu har inte ritats.
    waiting: bool,
    /// När var och en byttes, sedan den förra ritningen.
    missed: VecDeque<Instant>,
    /// De som räknas om fönstret syntes då.
    held: VecDeque<Instant>,
    last: Option<Instant>,
    /// Skärmen tog inte emot bilden.
    refused: Option<Instant>,
}

impl Undrawn {
    /// Så länge mellan två ritningar är det en paus.
    const HIDDEN: Duration = Duration::from_secs(1);
    /// Tar skärmen inte emot något på så länge syns fönstret inte. Den som inte hinner rita får
    /// alltid en yta fortare än så.
    const REFUSED: Duration = Duration::from_millis(200);

    /// Skärmen tog inte emot bilden som skulle ritas. `gone`: den har sagt att den inte tar emot någon.
    pub(crate) fn refused(&mut self, gone: bool, now: Instant) {
        self.refused = Some(now);
        if gone {
            self.last = None;
        }
    }

    pub(crate) fn replaced(&mut self, now: Instant) {
        if std::mem::replace(&mut self.waiting, true) {
            self.missed.push_back(now);
        }
        // Efter så lång tid är det en paus, och då räknas de inte.
        while self.missed.front().is_some_and(|&at| now.saturating_duration_since(at) >= Self::HIDDEN) {
            self.missed.pop_front();
        }
    }

    /// Bilden ritas nu. De som har missats sedan förra gången räknas sedan av `seen`.
    pub(crate) fn drawing(&mut self, now: Instant) {
        self.waiting = false;
        let missed = std::mem::take(&mut self.missed);
        let last = self.last.replace(now);
        let last = last.filter(|_| self.refused.take().is_none_or(|at| now.saturating_duration_since(at) < Self::REFUSED));
        if last.is_some_and(|last| now.saturating_duration_since(last) < Self::HIDDEN) {
            self.held.extend(missed);
        }
    }

    /// Så många av dem är tappade. De som byttes medan fönstret var gömt är det inte, och de som
    /// `sight` inte kan svara på än får vänta. Utan `sight` räknas alla genast.
    pub(crate) fn seen(&mut self, sight: Option<&Mutex<Sight>>, now: Instant) -> u64 {
        if self.held.is_empty() {
            return 0;
        }
        let Some(sight) = sight else { return std::mem::take(&mut self.held).len() as u64 };
        let mut sight = sight.lock().unwrap_or_else(|e| e.into_inner());
        let (mut count, mut skipped) = (0, 0);
        self.held.retain(|&at| {
            let saw = sight.saw(at, now);
            count += u64::from(saw == Some(true));
            skipped += u64::from(saw == Some(false));
            saw.is_none()
        });
        sight.spared += skipped;
        SKIPPED.fetch_add(skipped, Ordering::Relaxed);
        count
    }
}

struct Inner {
    bell: Arc<Bell>,
    /// Ljudutgången, och hur ljudet ska vara.
    sound: Arc<Control>,
    options: Options,
    /// Kontrolleras certifikaten, och mot vilka utfärdare om inte systemets?
    verify: bool,
    authorities: String,
    /// Krypteringen, om programmet sköter den själv.
    host: Option<Functions>,
    volume: f32,
    deinterlace: Deinterlace,
    most_behind: Option<f64>,
    card: card::Choice,
    /// Så många byte får avkodarens bilder ta.
    video_memory: Option<usize>,
    /// Skärmens bildfrekvens, och om farten får följa den. När det senast ritades.
    display: (Option<f64>, bool),
    drawn: Option<Instant>,
    undrawn: Undrawn,
    /// Musiken som figur när det inte finns bild, dess färg och när den senast ritades om.
    figures: Option<Figures>,
    figure_color: Rgba,
    figured: Option<Instant>,
    /// Farten, och hur mycket senare ljud och text ska komma, i sekunder.
    speed: f64,
    delays: [f64; 2],
    /// Hur bilden ska synas.
    view: View,
    look: Look,
    /// Dit de egna raderna i `options` hör. En undertext kan ligga hos någon annan.
    home: Option<Url>,
    player: Option<Player>,
    /// Hålls kvar så länge den som ritar kan läsa den.
    picture: Option<Arc<Picture>>,
    /// Samma bild med åtta bitar, för `dope_next_frame`.
    plain: Option<Arc<Picture>>,
    /// Undertexten som fönstret senast fick veta om.
    text: Option<Arc<Vec<Cue>>>,
    /// Programmets egna bilder ovanpå, och om de har ändrats sedan `dope_wait_frame`.
    overlays: Arc<Overlays>,
    covered: bool,
    wishes: Wishes,
    only_forced: bool,
    keys: Keys,
    /// Licensraden för Widevine, och fönstret som systemet ritar sådana bilder i.
    widevine: Option<Result<License, Unreadable>>,
    stage: Stage,
    /// Ljudet till nästa adress, från en egen, med sina egna rader.
    beside: Option<String>,
    beside_headers: Vec<(String, String)>,
    /// Vad nästa kanal lärde oss förra gången. Gäller en öppning.
    memory: Option<String>,
    start: Option<f64>,
    ended: bool,
    record: record::Record,
    music: music::Settings,
    /// Ett fel innan spelaren kom i gång.
    error: Option<Fail>,
}

#[repr(C)]
pub struct Frame {
    plane: [*const u8; 3],
    stride: [i32; 3],
    width: i32,
    height: i32,
    aspect: [i32; 2],
    matrix: i32,
    damaged: i32,
}

#[repr(C)]
pub struct State {
    position: f64,
    duration: f64,
    open: i32,
    paused: i32,
    can_seek: i32,
    ended: i32,
    first_frame_ms: i32,
    pub(crate) shown: u64,
    pub(crate) dropped: u64,
    damaged: u64,
    pub(crate) stalls: u64,
    reconnects: u64,
}

/// Ett fel hos oss får aldrig fälla programmet runt omkring.
fn guard<T>(otherwise: T, run: impl FnOnce() -> T) -> T {
    catch_unwind(AssertUnwindSafe(run)).unwrap_or(otherwise)
}

/// Kör med spelaren, om det finns någon.
///
/// # Safety
/// `handle` är noll eller från `dope_new`, och inte släppt.
unsafe fn with<T>(handle: *const Handle, otherwise: T, run: impl FnOnce(&mut Inner) -> T) -> Option<T> {
    // SAFETY: enligt ovan.
    let handle = unsafe { handle.as_ref() }?;
    Some(guard(otherwise, || run(&mut handle.0.lock().unwrap_or_else(|e| e.into_inner()))))
}

/// Som `with`, för det som kan ändra bilden.
///
/// # Safety
/// Som `with`.
unsafe fn alter<T>(handle: *const Handle, otherwise: T, run: impl FnOnce(&mut Inner) -> T) -> Option<T> {
    // SAFETY: enligt ovan.
    unsafe {
        let result = with(handle, otherwise, run);
        handle.as_ref().inspect(|h| h.1.ring());
        result
    }
}

/// # Safety
/// `text` är noll eller slutar med en nolla.
unsafe fn string(text: *const c_char) -> Option<String> {
    // SAFETY: enligt ovan.
    (!text.is_null()).then(|| unsafe { CStr::from_ptr(text) }.to_str().ok().map(str::to_owned))?
}

/// Krypteringen med de inställningarna.
fn secure(host: Option<Functions>, verify: bool, file: &str) -> Result<Arc<dyn Tls>, ()> {
    match (host, verify, file) {
        (Some(functions), ..) => Ok(Arc::new(Host { functions, verify, authorities: file.into() })),
        (_, false, _) => tls::unchecked().map_err(drop),
        (_, _, "") => Ok(tls::system()),
        _ => tls::trusting(file).map_err(drop),
    }
}

/// Ett tal inom gränserna.
fn between(value: &str, least: f64, most: f64) -> Result<f64, ()> {
    value.trim().parse().ok().filter(|v| (least..=most).contains(v)).ok_or(())
}

/// `#RRGGBB`, eller `#AARRGGBB` där AA är hur mycket den täcker.
fn color(value: &str) -> Result<Option<Rgba>, ()> {
    if value.is_empty() {
        return Ok(None);
    }
    let digits = value.strip_prefix('#').filter(|d| d.bytes().all(|b| b.is_ascii_hexdigit())).ok_or(())?;
    let number = u32::from_str_radix(digits, 16).map_err(drop)?;
    let [a, r, g, b] = number.to_be_bytes();
    match digits.len() {
        6 => Ok(Some([r, g, b, 255])),
        8 => Ok(Some([r, g, b, a])),
        _ => Err(()),
    }
}

/// Färgen på figurerna av musiken när ingen är vald.
const BLUE: Rgba = [0x4d, 0xa3, 0xff, 255];

fn delay(player: &Player, [audio, text]: [f64; 2]) {
    player.delay_audio(audio);
    player.delay_text(text);
}

/// En mapp går att öppna på Linux, men inte att läsa.
fn file(address: &str) -> std::io::Result<std::fs::File> {
    let file = std::fs::File::open(address)?;
    if file.metadata()?.is_dir() { Err(std::io::ErrorKind::IsADirectory.into()) } else { Ok(file) }
}

/// Filen, när adressen är en sådan. En disk som sover eller en mapp på nätet kan dröja
/// länge, så det görs aldrig med spelaren låst.
fn local(address: &str) -> Option<std::io::Result<std::fs::File>> {
    (!is_address(address)).then(|| file(address))
}

/// `opened` är det som `local` gav.
fn source(address: &str, opened: Option<std::io::Result<std::fs::File>>, options: &Options) -> Result<Source, Fail> {
    Ok(match opened {
        // Kan vara en felskriven adress, så namnet sägs inte.
        Some(opened) => Source::File(Box::new(opened.map_err(|e| Fail::file(&e))?)),
        None => Source::Net(Box::new(Feed::new(address, options.clone()).map_err(|e| e.to_string())?)),
    })
}

impl Inner {
    /// En kopieringsskyddad bild ritar systemet själv, så den går inte att ändra. Det sägs hellre än
    /// att inget händer.
    fn set(&mut self, name: &str, value: &str) -> Result<(), ()> {
        const LOOKS: [&str; 11] = ["brightness", "contrast", "saturation", "gamma", "sharpen", "tone-mapping", "target-peak", "aspect", "zoom", "crop", "rotate"];
        if LOOKS.contains(&name) && self.picture.as_ref().is_some_and(|p| p.is_sealed()) {
            let before = std::mem::take(&mut self.view);
            let result = self.choose(name, value);
            let usual = self.view == View::default();
            self.view = before;
            result?;
            if !usual {
                return Err(());
            }
        }
        self.choose(name, value)
    }

    fn choose(&mut self, name: &str, value: &str) -> Result<(), ()> {
        match name {
            "user-agent" if value.is_empty() => self.options.user_agent = Options::default().user_agent,
            "user-agent" => self.options.user_agent = value.into(),
            "proxy" if value.is_empty() => self.options.proxy = None,
            "proxy" => self.options.proxy = Some(Url::parse(value).ok().filter(|u| !u.https).ok_or(())?),
            "tls-verify" | "tls-ca-file" => {
                let (verify, file) = match (name, value) {
                    ("tls-ca-file", file) => (self.verify, file.to_owned()),
                    (_, "yes" | "") => (true, self.authorities.clone()),
                    (_, "no") => (false, self.authorities.clone()),
                    _ => return Err(()),
                };
                self.options.tls = secure(self.host, verify, &file)?;
                (self.verify, self.authorities) = (verify, file);
            }
            "audio-language" | "text-language" => {
                let list = value.split(',').map(str::trim).filter(|l| !l.is_empty()).map(str::to_owned).collect();
                let wish = if name == "audio-language" { &mut self.wishes.audio } else { &mut self.wishes.text };
                *wish = list;
                self.player.iter().for_each(|p| p.wish(self.wishes.clone()));
            }
            "audio-address" => self.beside = Some(value.to_owned()).filter(|v| !v.is_empty()),
            "text-forced" => {
                self.only_forced = match value {
                    "yes" => true,
                    "no" | "" => false,
                    _ => return Err(()),
                };
                self.player.iter().for_each(|p| p.only_forced_text(self.only_forced));
            }
            "widevine" if value.is_empty() => self.widevine = None,
            "widevine" => self.widevine = Some(License::parse(Some(System::Widevine), value).ok_or(())?),
            "clearkey" => self.keys = Keys::parse(value).ok_or(())?,
            "license" => {
                self.options.license = match value {
                    "stream" | "" => Licensing::Stream,
                    "given" => Licensing::Given,
                    "no" => Licensing::No,
                    _ => return Err(()),
                }
            }
            "deinterlace" => {
                self.deinterlace = match value {
                    "yes" | "auto" | "" => Deinterlace::Auto,
                    "always" => Deinterlace::Always,
                    "no" => Deinterlace::No,
                    _ => return Err(()),
                };
                self.player.iter().for_each(|p| p.deinterlace(self.deinterlace));
            }
            "rtsp-transport" => {
                self.options.rtsp = match value {
                    "" | "auto" => Transport::Auto,
                    "tcp" => Transport::Tcp,
                    "udp" => Transport::Udp,
                    _ => return Err(()),
                }
            }
            "timeshift" => {
                let limit = if self.options.timeshift_folder.is_some() { MOST_DISK } else { MOST_SHIFT };
                let most = if value.is_empty() { 0 } else { value.parse::<usize>().ok().filter(|m| *m <= limit).ok_or(())? };
                self.options.timeshift = most.saturating_mul(1 << 20);
            }
            "timeshift-folder" if value.is_empty() => {
                self.options.timeshift_folder = None;
                self.options.timeshift = self.options.timeshift.min(MOST_SHIFT.saturating_mul(1 << 20));
            }
            "timeshift-folder" => self.options.timeshift_folder = Some(std::path::PathBuf::from(value)).filter(|f| f.is_dir()).map(Some).ok_or(())?,
            "timeshift-minutes" if value.is_empty() => self.options.timeshift_time = None,
            "timeshift-minutes" => {
                self.options.timeshift_time = Some(value.parse::<f64>().ok().filter(|m| (1.0..=100_000.0).contains(m)).ok_or(())? * 60.0);
            }
            // Bara för prov, och därför inte i dopeplayer.h: se python/resa.py.
            "simulate" => {
                let journey = if value.is_empty() { None } else { Some(value.parse()?) };
                self.options.simulate.set(journey);
            }
            "relay" => {
                self.options.relay = match value {
                    "yes" => true,
                    "no" | "" => false,
                    _ => return Err(()),
                };
            }
            "relay-reason" => {
                let cause = match value {
                    "0" | "" => None,
                    _ => Some(value.parse().ok().and_then(Cause::numbered).ok_or(())?),
                };
                self.player.iter().for_each(|p| p.blame(cause));
            }
            "max-behind" => {
                self.most_behind = if value.is_empty() { None } else { Some(between(value, 0.0, MOST_BEHIND)?) };
                self.player.iter().for_each(|p| p.stay_within(self.most_behind));
            }
            "memory" => {
                value.is_empty().then_some(()).ok_or(()).or_else(|()| value.parse::<Memory>().map(drop))?;
                self.memory = Some(value.into());
            }
            "start" => self.start = if value.is_empty() { None } else { Some(between(value, 0.0, 1e9)?) },
            "hwdec" => {
                self.card = card::Choice::parse(value).ok_or(())?;
                self.player.iter().for_each(|p| p.use_card(self.card.clone()));
            }
            "video-memory" => {
                let most = if value.is_empty() { None } else { Some(value.parse::<usize>().ok().filter(|m| (LEAST_MEMORY..=MOST_MEMORY).contains(m)).ok_or(())?) };
                self.video_memory = most.map(|m| m.saturating_mul(1 << 20));
                self.player.iter().for_each(|p| p.limit_memory(self.video_memory));
            }
            "audio-output" => self.sound.change(|w| w.device = value.into()),
            "audio-channels" => {
                let channels = match value {
                    "auto" | "" => Channels::Auto,
                    "stereo" => Channels::Stereo,
                    "surround" => Channels::Surround,
                    _ => return Err(()),
                };
                self.sound.change(|w| w.channels = channels);
            }
            "passthrough" => {
                let kinds = Kinds::parse(value).ok_or(())?;
                self.sound.change(|w| w.passthrough = kinds);
            }
            "loudness" | "audio-compression" => {
                let choice = match value {
                    "yes" => Some(true),
                    "no" => Some(false),
                    "" => None,
                    _ => return Err(()),
                };
                self.sound.change(|w| match name {
                    "loudness" => w.loudness = choice == Some(true),
                    _ => w.compression = choice,
                });
            }
            "equalizer" | "night-mode" | "replaygain" | "video" => {
                self.music.set(name, value)?;
                self.player.iter().for_each(|p| self.music.apply(p));
            }
            "speed" => {
                self.speed = if value.is_empty() { 1.0 } else { between(value, SLOWEST, FASTEST)? };
                self.player.iter().for_each(|p| p.set_speed(self.speed));
            }
            "audio-delay" | "text-delay" => {
                let (at, most) = if name == "audio-delay" { (0, MOST_SOUND_DELAY) } else { (1, MOST_DELAY) };
                self.delays[at] = if value.is_empty() { 0.0 } else { between(value, -most, most)? };
                self.player.iter().for_each(|p| delay(p, self.delays));
            }
            "brightness" | "contrast" | "saturation" | "gamma" => {
                let value = if value.is_empty() { 0.0 } else { between(value, -100.0, 100.0)? as f32 };
                *match name {
                    "brightness" => &mut self.view.brightness,
                    "contrast" => &mut self.view.contrast,
                    "saturation" => &mut self.view.saturation,
                    _ => &mut self.view.gamma,
                } = value;
            }
            "display-rate" | "display-adapt" => {
                match (name, value) {
                    ("display-rate", "" | "0") => self.display.0 = None,
                    ("display-rate", _) => self.display.0 = Some(between(value, SLOWEST_DISPLAY, FASTEST_DISPLAY)?),
                    (_, "yes") => self.display.1 = true,
                    (_, "no" | "") => self.display.1 = false,
                    _ => return Err(()),
                }
                self.player.iter().for_each(|p| p.set_display(self.display.0, self.display.1));
            }
            "visualizer" => {
                self.figures = match value {
                    "" | "no" => None,
                    _ => {
                        let kind = figure::Kind::named(value).ok_or(())?;
                        self.figures.take().filter(|f| f.kind() == kind).or(Some(Figures::new(kind, self.figure_color)))
                    }
                };
                self.covered = true; // Fönstret ska ritas om en gång också när den stängs av.
                self.player.iter().for_each(|p| p.listen(self.figures.is_some()));
            }
            "visualizer-color" => {
                self.figure_color = color(value)?.unwrap_or(BLUE);
                self.figures.iter_mut().for_each(|f| f.paint(self.figure_color));
            }
            "sharpen" => self.view.sharpness = if value.is_empty() { 0.0 } else { between(value, 0.0, SHARPEST.into())? as f32 },
            "tone-mapping" => self.view.mapping.curve = Mapping::curve(value).ok_or(())?,
            "target-peak" => {
                self.view.mapping.target = match value {
                    "" | "auto" => Mapping::default().target,
                    _ => between(value, tone::DIMMEST, tone::BRIGHTEST)?,
                }
            }
            "text-size" | "text-position" | "text-color" | "text-background" => {
                match name {
                    "text-size" => self.look.scale = if value.is_empty() { 1.0 } else { between(value, 0.25, 4.0)? as f32 },
                    "text-position" => self.look.position = if value.is_empty() { 1.0 } else { between(value, 0.0, 100.0)? as f32 / 100.0 },
                    "text-color" => self.look.color = color(value)?,
                    _ => self.look.background = color(value)?,
                }
                self.player.iter().for_each(|p| p.set_text_look(self.look));
            }
            "aspect" => {
                self.view.shape = match value {
                    "" => Shape::Own,
                    "stretch" => Shape::Stretched,
                    _ => {
                        let (w, h) = value.split_once(':').unwrap_or((value, "1"));
                        let part = |v| between(v, 0.001, 100_000.0);
                        Shape::Is((part(w)? / part(h)?) as f32)
                    }
                }
            }
            "zoom" => {
                self.view.zoom = match value {
                    "" => Zoom::Times(1.0),
                    "fill" => Zoom::Fill,
                    _ => Zoom::Times(between(value, 0.1, 10.0)? as f32),
                }
            }
            "crop" if value.is_empty() => self.view.crop = None,
            "crop" => {
                let parts = value.split(',').map(|p| p.trim().parse().ok()).collect::<Option<Vec<u32>>>().ok_or(())?;
                self.view.crop = Some(parts.try_into().ok().filter(|p: &[u32; 4]| p[2] > 0 && p[3] > 0).ok_or(())?);
            }
            "rotate" => {
                self.view.turn = match value {
                    "" | "0" => 0,
                    "90" => 1,
                    "180" => 2,
                    "270" => 3,
                    _ => return Err(()),
                }
            }
            "follow-schemes" if value.is_empty() => self.options.follow = Options::default().follow,
            "follow-schemes" => {
                let ok = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_alphanumeric());
                let list: Vec<String> = value.split(',').map(|s| s.trim().to_ascii_lowercase()).collect();
                self.options.follow = Some(list).filter(|l| l.iter().all(|s| ok(s))).ok_or(())?;
            }
            "max-height" if value.is_empty() => self.options.max_height = None,
            "max-height" => self.options.max_height = Some(value.parse().ok().filter(|h| *h > 0).ok_or(())?),
            "reconnect" => {
                self.options.reconnect = match value {
                    "yes" | "" => true,
                    "no" => false,
                    _ => return Err(()),
                };
            }
            "max-bitrate" if value.is_empty() => self.options.max_bitrate = None,
            "max-bitrate" => self.options.max_bitrate = Some(value.parse().map_err(|_| ())?),
            _ if name.starts_with("record-") => self.record.set(&name[7..], value)?,
            _ => {
                let (headers, header) = match name.strip_prefix("audio-header:") {
                    Some(header) => (&mut self.beside_headers, header),
                    None => (&mut self.options.headers, name.strip_prefix("header:").ok_or(())?),
                };
                if header.is_empty() {
                    return Err(());
                }
                headers.retain(|h| !h.0.eq_ignore_ascii_case(header));
                if !value.is_empty() {
                    headers.push((header.into(), value.into()));
                }
            }
        }
        Ok(())
    }

    /// `opened` är det som `local` gav.
    fn source(&mut self, address: &str, opened: Option<std::io::Result<std::fs::File>>) -> Result<Source, Fail> {
        let (beside, headers) = (self.beside.take(), std::mem::take(&mut self.beside_headers));
        let feed = |address: &str, options: Options| Feed::new(address, options).map_err(|e| e.to_string());
        if let Some(sound) = beside {
            if !is_address(address) || !is_address(&sound) {
                return Err("ljud från en egen adress går bara på nätet".into());
            }
            // Raderna till bilden kan vara nycklar till kontot, så de följer inte med.
            let options = Options { headers, ..self.options.clone() };
            return Ok(Source::Net(Box::new(Feed::pair(feed(address, self.options.clone())?, feed(&sound, options)?))));
        }
        source(address, opened, &self.options)
    }

    fn open(&mut self, address: &str, opened: Option<std::io::Result<std::fs::File>>) -> Result<(), Fail> {
        (self.error, self.picture, self.plain, self.ended) = (None, None, None, false);
        self.undrawn = Undrawn::default();
        self.home = Url::parse(address).ok();
        let source = self.source(address, opened)?;
        let player = self.player.get_or_insert_with(|| {
            let sound = self.sound.clone();
            let player = Player::new(Box::new(move || Box::new(Output::new(sound))));
            player.set_volume(self.volume);
            self.music.apply(&player);
            player.deinterlace(self.deinterlace);
            player.stay_within(self.most_behind);
            player.use_card(self.card.clone());
            player.limit_memory(self.video_memory);
            player.set_display(self.display.0, self.display.1);
            player.listen(self.figures.is_some());
            player.set_speed(self.speed);
            delay(&player, self.delays);
            let bell = self.bell.clone();
            player.set_waker(Arc::new(move || bell.ring()));
            player.wish(self.wishes.clone());
            player.only_forced_text(self.only_forced);
            player.set_text_look(self.look);
            player.set_stage(self.stage.clone());
            player
        });
        player.set_keys(self.keys.clone().with_widevine(self.widevine.clone(), system()));
        player.recall(&self.memory.take().unwrap_or_default());
        player.start_at(self.start.take());
        player.change(source);
        Ok(())
    }

    /// En egen undertext till det som spelas. Ger dess nummer.
    fn add_text(&self, address: &str, language: Option<String>, name: Option<String>) -> Option<i64> {
        let from = if is_address(address) {
            let url = Url::parse(address).ok()?;
            let mut options = self.options.clone();
            if !self.home.as_ref().is_some_and(|home| home.same_place(&url)) {
                options.headers.clear(); // Kan vara nycklar till kontot.
            }
            TextFrom::Net(Box::new(url), options)
        } else {
            TextFrom::File(address.into())
        };
        let known = |text: Option<String>| text.filter(|t| !t.is_empty());
        Some(number(self.player.as_ref()?.add_text(from, known(language), known(name))))
    }

    /// Nästa bild om den ska visas nu, annars hur länge det går att vänta.
    fn next(&mut self) -> Result<Arc<Picture>, Duration> {
        const IDLE: Duration = Duration::from_millis(20);
        let poll = self.player.as_ref().map(|player| player.poll(Instant::now()));
        self.ended = matches!(poll, Some(Poll::Ended));
        match poll {
            Some(Poll::Show(picture)) => {
                self.picture = Some(picture.clone());
                if !picture.is_sealed() {
                    self.undrawn.replaced(Instant::now()); // Annars ritar systemet den, och inte den som frågar.
                }
                Ok(picture)
            }
            Some(Poll::Wait(time)) => Err(time),
            Some(Poll::Ended) | None => Err(IDLE),
        }
    }

    /// Räknar dem som aldrig hann ritas. Ger hur många, och sekunderna mellan bilderna.
    fn count_undrawn(&mut self, sight: Option<&Mutex<Sight>>) -> Option<(u64, f64)> {
        let missed = self.undrawn.seen(sight, Instant::now());
        self.player.as_ref().filter(|_| missed > 0).and_then(|player| Some((missed, player.undrawn(missed)?)))
    }

    /// Händer inget med bilden förrän någon ringer i `Bell`? Efter slutet går klockan
    /// vidare, och då kan en undertext vara kvar att ta bort.
    fn rests(&self) -> bool {
        self.player.as_ref().is_none_or(|p| if self.ended { self.text.is_none() && !p.has_next() } else { p.rests() })
    }

    /// Hur länge till nästa figur av musiken, om det är en sådan som visas.
    fn figure_wait(&self) -> Option<Duration> {
        self.figures.as_ref().filter(|_| self.picture.is_none())?;
        self.player.as_ref().filter(|p| !p.is_paused() && p.heard(0).is_some())?;
        let every = Duration::from_secs_f64(1.0 / figure::PER_SECOND);
        Some(self.figured.map_or(Duration::ZERO, |last| every.saturating_sub(last.elapsed())))
    }

    /// Har undertexten ändrats sedan sist?
    fn text_changed(&mut self) -> bool {
        let new = self.player.as_ref().and_then(Player::text);
        let same = match (&new, &self.text) {
            (Some(a), Some(b)) => Arc::ptr_eq(a, b),
            (a, b) => a.is_none() && b.is_none(),
        };
        self.text = new;
        !same
    }

    fn error(&self) -> Option<String> {
        let player = self.player.as_ref();
        self.error.as_ref().map(|e| e.text.clone()).or_else(|| player?.error()).or_else(|| player?.trouble()).or_else(|| player.and_then(|_| self.sound.trouble()))
    }

    fn state(&self) -> State {
        let player = self.player.as_ref();
        let stats = player.map(Player::stats).unwrap_or_default();
        State {
            position: player.and_then(Player::position).unwrap_or(-1.0),
            duration: player.and_then(Player::duration).unwrap_or(-1.0),
            open: player.is_some().into(),
            paused: player.is_some_and(Player::is_paused).into(),
            can_seek: player.is_some_and(Player::can_seek).into(),
            ended: self.ended.into(),
            first_frame_ms: stats.first_picture.map_or(-1, |t| t.as_millis().min(i32::MAX as u128) as i32),
            shown: stats.shown,
            dropped: stats.dropped,
            damaged: stats.damaged,
            stalls: stats.stalls,
            reconnects: stats.reconnects,
        }
    }
}

/// Systemets Widevine finns bara på Android. På andra system sägs det att skyddet inte stöds.
fn system() -> Option<Maker> {
    #[cfg(target_os = "android")]
    return Some(Arc::new(crate::protect::widevine::ndk::system));
    #[cfg(not(target_os = "android"))]
    None
}

/// Bildens form på skärmen.
fn shape(picture: &Picture) -> [i32; 2] {
    let f = picture.format;
    match f.aspect {
        (0, _) | (_, 0) => [f.width as i32, f.height as i32],
        (w, h) => [w as i32, h as i32],
    }
}

/// En bild från `Picture::plain`.
fn frame(picture: &Picture) -> Frame {
    let f = picture.format;
    let planes = [0, 1, 2].map(|i| picture.bytes(i));
    Frame {
        plane: planes.map(|p| p.0.as_ptr()),
        stride: planes.map(|p| p.1 as i32),
        width: f.width as i32,
        height: f.height as i32,
        aspect: shape(picture),
        matrix: if f.colours().matrix == Matrix::Bt601 { 601 } else { 709 },
        damaged: picture.damaged.into(),
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn dope_api() -> i32 {
    1
}

/// # Safety
/// Se `include/dopeplayer.h`, som gäller för allt nedan.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_new(device: *const c_char) -> *mut Handle {
    // SAFETY: enligt huvudfilen.
    let device = unsafe { string(device) }.unwrap_or_else(|| "default".into());
    guard(std::ptr::null_mut(), || {
        let bell = Arc::<Bell>::default();
        let stage = Stage::default();
        let inner = Inner {
            bell: bell.clone(),
            sound: Control::new(output::Wishes { device, ..Default::default() }), options: Options::default(), verify: true, authorities: String::new(), host: None, volume: 1.0, deinterlace: Deinterlace::Auto, most_behind: None, card: card::Choice::No, video_memory: None, display: (None, false), drawn: None, undrawn: Undrawn::default(), figures: None, figure_color: BLUE, figured: None, speed: 1.0, delays: [0.0; 2], view: View::default(), look: Look::default(), home: None, player: None, picture: None, plain: None, text: None,
            overlays: Arc::default(), covered: false, wishes: Wishes::default(), only_forced: false, keys: Keys::default(), widevine: None, stage: stage.clone(), memory: None, start: None, beside: None, beside_headers: Vec::new(), ended: false, record: Default::default(), music: Default::default(), error: None,
        };
        Box::into_raw(Box::new(Handle(Mutex::new(inner), bell, AtomicU64::new(0), stage)))
    })
}

/// # Safety
/// Som `dope_new`, och `handle` används inte mer.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_free(handle: *mut Handle) {
    if !handle.is_null() {
        // SAFETY: kommer från `dope_new` och släpps en gång.
        guard((), || drop(unsafe { Box::from_raw(handle) }));
    }
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_set(handle: *mut Handle, name: *const c_char, value: *const c_char) -> i32 {
    // SAFETY: enligt huvudfilen.
    unsafe {
        let (Some(name), Some(value)) = (string(name), string(value)) else { return -1 };
        alter(handle, -1, |p| if p.set(&name, &value).is_ok() { 0 } else { -1 }).unwrap_or(-1)
    }
}

/// # Safety
/// Som `dope_new`. `functions` är noll eller beskrivs i huvudfilen.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_set_tls(handle: *mut Handle, functions: *const Functions) -> i32 {
    // SAFETY: enligt huvudfilen.
    unsafe {
        let host = functions.as_ref().copied();
        if host.is_some_and(|f| !f.complete()) {
            return -1;
        }
        let set = |p: &mut Inner| {
            let tls = secure(host, p.verify, &p.authorities)?;
            (p.host, p.options.tls) = (host, tls);
            Ok(())
        };
        with(handle, Err(()), set).map_or(-1, |r| if r.is_ok() { 0 } else { -1 })
    }
}

/// # Safety
/// `folder` är noll eller slutar med en nolla.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_font_folder(folder: *const c_char) -> i32 {
    // SAFETY: enligt huvudfilen.
    let folder = unsafe { string(folder) };
    guard(-1, || if fonts::use_folder(folder.as_deref()) { 0 } else { -1 })
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_open(handle: *mut Handle, address: *const c_char) -> i32 {
    // SAFETY: enligt huvudfilen.
    unsafe {
        let Some(address) = string(address) else { return -1 };
        let Some(turns) = handle.as_ref().map(|h| &h.2) else { return -1 };
        let turn = turns.fetch_add(1, Ordering::Relaxed) + 1;
        let opened = guard(None, || local(&address));
        let open = |p: &mut Inner| {
            if opened.is_some() && turns.load(Ordering::Relaxed) != turn {
                return 0; // Något annat öppnades medan vi väntade, eller så stoppades det.
            }
            match p.open(&address, opened) {
                Ok(()) => 0,
                Err(error) => {
                    p.keep_recording();
                    p.player = None; // Annars spelas den förra vidare.
                    p.error = Some(error);
                    -1
                }
            }
        };
        alter(handle, -1, open).unwrap_or(-1)
    }
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_stop(handle: *mut Handle) {
    // SAFETY: enligt huvudfilen.
    unsafe {
        handle.as_ref().inspect(|h| _ = h.2.fetch_add(1, Ordering::Relaxed));
        alter(handle, (), |p| {
            p.keep_recording();
            (p.player, p.picture, p.plain, p.error, p.ended) = (None, None, None, None, false);
        })
    };
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_pause(handle: *mut Handle, paused: i32) {
    // SAFETY: enligt huvudfilen.
    unsafe { alter(handle, (), |p| p.player.iter().for_each(|p| p.pause(paused != 0))) };
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_seek(handle: *mut Handle, seconds: f64) -> i32 {
    let seek = |p: &mut Inner| {
        let done = seconds.is_finite() && p.player.as_ref().is_some_and(|p| p.seek(seconds));
        p.ended &= !done;
        if done { 0 } else { -1 }
    };
    // SAFETY: enligt huvudfilen.
    unsafe { alter(handle, -1, seek) }.unwrap_or(-1)
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_step(handle: *mut Handle, forward: i32) -> i32 {
    // SAFETY: enligt huvudfilen.
    let done = unsafe {
        alter(handle, false, |p| {
            let done = p.player.as_ref().is_some_and(|p| p.step(forward != 0));
            p.ended &= !done;
            done
        })
    };
    if done == Some(true) { 0 } else { -1 }
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_repeat(handle: *mut Handle, from: f64, to: f64) -> i32 {
    let range = (from >= 0.0).then_some((from, Some(to).filter(|&to| to >= 0.0)));
    let valid = !from.is_nan() && !to.is_nan();
    // SAFETY: enligt huvudfilen.
    let done = unsafe { alter(handle, false, |p| valid && p.player.as_ref().is_some_and(|p| p.repeat(range))) };
    if done == Some(true) { 0 } else { -1 }
}

#[repr(C)]
pub struct Chapter {
    start: f64,
    end: f64,
    title: [u8; 240],
}

/// # Safety
/// Som `dope_new`. `out` rymmer `count` kapitel, eller är noll.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_chapters(handle: *mut Handle, out: *mut Chapter, count: i32) -> i32 {
    // SAFETY: enligt huvudfilen.
    unsafe {
        let all = with(handle, Vec::new(), |p| p.player.as_ref().map(Player::chapters).unwrap_or_default()).unwrap_or_default();
        if !out.is_null() {
            let seconds = |ticks: u64| ticks as f64 / 90_000.0;
            for (n, c) in all.iter().enumerate().take(count.max(0) as usize) {
                let title = fixed(c.title.as_deref().unwrap_or(""));
                out.add(n).write(Chapter { start: seconds(c.start), end: c.end.map_or(-1.0, seconds), title });
            }
        }
        all.len() as i32
    }
}

/// # Safety
/// Som `dope_new`. `size` går att skriva till.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_still(handle: *mut Handle, text: i32, size: *mut usize) -> *mut u8 {
    // SAFETY: enligt huvudfilen. Låset hålls inte medan bilden görs.
    unsafe {
        if size.is_null() {
            return std::ptr::null_mut();
        }
        let shown = with(handle, None, |p| {
            let player = p.player.as_ref()?;
            Some((p.picture.clone().filter(|p| !p.is_sealed())?, player.turn(), player.text().filter(|_| text != 0), p.view))
        });
        let png = guard(None, || {
            let (picture, turn, text, view) = shown.flatten()?;
            let cues: Vec<&Cue> = text.iter().flat_map(|t| t.iter()).collect();
            let mut painter = if cues.is_empty() { None } else { Fonts::system().ok().map(Subtitles::new) };
            Still::new(&picture, &view, turn, painter.as_mut().map(|p| (p, &cues[..])))?.png()
        });
        write_png(png, size)
    }
}

/// Lämnar över en bild, som kommer tillbaka i `dope_still_free`.
///
/// # Safety
/// `size` går att skriva till.
unsafe fn write_png(png: Option<Vec<u8>>, size: *mut usize) -> *mut u8 {
    // SAFETY: enligt ovan.
    unsafe { size.write(png.as_ref().map_or(0, Vec::len)) };
    png.map_or(std::ptr::null_mut(), |png| Box::into_raw(png.into_boxed_slice()).cast())
}

/// # Safety
/// `data` och `size` är från `dope_still`, eller noll, och används inte mer.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_still_free(data: *mut u8, size: usize) {
    if !data.is_null() {
        // SAFETY: enligt ovan.
        drop(unsafe { Box::from_raw(std::ptr::slice_from_raw_parts_mut(data, size)) });
    }
}

/// # Safety
/// Som `dope_new`. `from` och `to` är noll eller går att skriva till.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_get_window(handle: *mut Handle, from: *mut f64, to: *mut f64) -> i32 {
    // SAFETY: enligt huvudfilen.
    unsafe { range(handle, from, to, Player::window) }
}

/// Som `dope_get_window`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_get_buffer(handle: *mut Handle, from: *mut f64, to: *mut f64) -> i32 {
    // SAFETY: enligt huvudfilen.
    unsafe { range(handle, from, to, Player::range) }
}

/// # Safety
/// `from` och `to` är noll eller går att skriva till.
unsafe fn range(handle: *mut Handle, from: *mut f64, to: *mut f64, get: impl Fn(&Player) -> Option<(f64, f64)>) -> i32 {
    // SAFETY: enligt den som anropar.
    unsafe {
        let Some(window) = with(handle, None, |p| get(p.player.as_ref()?)).flatten() else { return 0 };
        for (out, value) in [(from, window.0), (to, window.1)] {
            if !out.is_null() {
                out.write(value);
            }
        }
    }
    1
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_volume(handle: *mut Handle, volume: f64) {
    let set = |p: &mut Inner| {
        p.volume = if volume.is_nan() { 1.0 } else { volume as f32 };
        p.player.iter().for_each(|player| player.set_volume(p.volume));
    };
    // SAFETY: enligt huvudfilen.
    unsafe { with(handle, (), set) };
}

/// # Safety
/// Som `dope_new`. `out` och `wait_ms` går att skriva till, eller är noll.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_next_frame(handle: *mut Handle, out: *mut Frame, wait_ms: *mut i32) -> i32 {
    let next = |p: &mut Inner| match p.next() {
        Ok(picture) if picture.is_sealed() => (None, 1),
        Ok(picture) => (Some(frame(p.plain.insert(picture.plain()))), 0),
        Err(wait) => (None, wait.as_micros().div_ceil(1000) as i32),
    };
    // SAFETY: enligt huvudfilen.
    unsafe {
        let (frame, wait) = with(handle, (None, 20), next).unwrap_or((None, 20));
        if !wait_ms.is_null() {
            wait_ms.write(wait);
        }
        match frame {
            Some(frame) if !out.is_null() => {
                out.write(frame);
                1
            }
            _ => 0,
        }
    }
}

/// # Safety
/// Som `dope_new`. `out` går att skriva till, eller är noll.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_get_state(handle: *mut Handle, out: *mut State) {
    // SAFETY: enligt huvudfilen.
    unsafe {
        if let Some(Some(state)) = with(handle, None, |p| Some(p.state()))
            && !out.is_null()
        {
            out.write(state);
        }
    }
}

/// # Safety
/// Som `dope_new`. `out` rymmer `size` bytes, eller är noll.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_error(handle: *mut Handle, out: *mut c_char, size: usize) -> usize {
    // SAFETY: enligt huvudfilen.
    unsafe {
        write_text(&with(handle, None, |p| p.error()).flatten().unwrap_or_default(), out, size)
    }
}

/// # Safety
/// Som `dope_error`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_get_memory(handle: *mut Handle, out: *mut c_char, size: usize) -> usize {
    // SAFETY: enligt huvudfilen.
    unsafe { write_text(&with(handle, None, |p| p.player.as_ref()?.memory()).flatten().unwrap_or_default(), out, size) }
}

/// # Safety
/// Som `dope_error`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_fairplay_link(handle: *mut Handle, out: *mut c_char, size: usize) -> usize {
    // SAFETY: enligt huvudfilen.
    unsafe { write_text(&with(handle, None, |p| p.player.as_ref()?.fairplay_link()).flatten().unwrap_or_default(), out, size) }
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_reason(handle: *mut Handle) -> i32 {
    let reason = |p: &mut Inner| match (&p.error, p.player.as_ref().and_then(Player::cause)) {
        (Some(error), _) => error.cause as i32,
        (_, cause) => cause.map_or(0, |cause| cause as i32),
    };
    // SAFETY: enligt huvudfilen.
    unsafe { with(handle, 0, reason) }.unwrap_or(0)
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_fault(handle: *mut Handle) -> i32 {
    // SAFETY: enligt huvudfilen.
    unsafe { with(handle, 0, |p| p.player.as_ref().and_then(Player::fault).map_or(0, |fault| fault as i32)) }.unwrap_or(0)
}

/// # Safety
/// Som `dope_error`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_event(handle: *mut Handle, after: u64, out: *mut c_char, size: usize) -> u64 {
    // SAFETY: enligt huvudfilen.
    unsafe {
        let event = with(handle, None, |p| {
            let played = p.player.as_ref().and_then(|p| p.event(after)).map(|(number, time, e)| (number, time.as_secs_f64(), e.to_string()));
            let recorded = p.recording().and_then(|r| r.notes.into_iter().find(|n| n.0 > after));
            played.into_iter().chain(recorded).min_by_key(|e| e.0)
        })
        .flatten();
        let text = event.as_ref().map_or(String::new(), |(_, time, e)| format!("{time:.1} s: {e}"));
        write_text(&text, out, size);
        event.map_or(0, |e| e.0)
    }
}

/// # Safety
/// `out` rymmer `size` bytes, eller är noll.
unsafe fn write_text(text: &str, out: *mut c_char, size: usize) -> usize {
    if !out.is_null() && size > 0 {
        // Inte mitt i ett tecken.
        let end = text.floor_char_boundary(size - 1);
        // SAFETY: enligt ovan.
        unsafe {
            out.cast::<u8>().copy_from_nonoverlapping(text.as_ptr(), end);
            out.add(end).write(0);
        }
    }
    text.len()
}

/// Ska något ritas nu? `Ok(true)` är en ny bild och `Ok(false)` något annat, som en undertext.
/// Annars hur länge det går att vänta, om ingen ringer i `Bell` under tiden. `sight` som i `showing`.
///
/// # Safety
/// Som `with`.
pub(crate) unsafe fn due(handle: *const Handle, sight: Option<&Mutex<Sight>>) -> Option<Result<bool, Duration>> {
    // SAFETY: enligt ovan.
    unsafe {
        with(handle, Err(Duration::MAX), |p| {
            p.count_undrawn(sight);
            let next = p.next().map(|_| true).map_err(|wait| if p.rests() { Duration::MAX } else { wait });
            let covered = std::mem::take(&mut p.covered);
            if p.text_changed() || covered {
                return Ok(next.is_ok());
            }
            match p.figure_wait() {
                Some(wait) if wait.is_zero() => {
                    p.figured = Some(Instant::now());
                    Ok(next.is_ok())
                }
                Some(wait) => next.map_err(|n| n.min(wait)),
                None => next,
            }
        })
    }
}

/// Den som delar ut fönstret till det som systemet ritar.
///
/// # Safety
/// Som `with`.
pub(crate) unsafe fn stage(handle: *const Handle) -> Option<Stage> {
    // SAFETY: enligt ovan.
    unsafe { handle.as_ref() }.map(|handle| handle.3.clone())
}

/// # Safety
/// Som `dope_new`. `window` är noll eller ett ANativeWindow som lever tills det har bytts bort.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_protected_window(handle: *mut Handle, window: *mut c_void) -> i32 {
    // Spelarens lås tas inte: den kan vara upptagen, och avkodaren ska släppa det gamla ändå.
    // SAFETY: enligt huvudfilen.
    unsafe { stage(handle) }.is_some_and(|stage| guard(false, || stage.give(window as usize))).into()
}

/// Säger till vem som ska väckas när något annat än bilden ändras.
///
/// # Safety
/// Som `with`.
pub(crate) unsafe fn set_waker(handle: *const Handle, waker: Option<Arc<Shared>>) {
    // SAFETY: enligt ovan.
    if let Some(handle) = unsafe { handle.as_ref() } {
        *handle.1.show.lock().unwrap_or_else(|e| e.into_inner()) = waker;
    }
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_wait_frame(handle: *mut Handle, timeout_ms: i32) -> i32 {
    let end = Instant::now() + Duration::from_millis(timeout_ms.max(0) as u64);
    loop {
        // SAFETY: enligt huvudfilen.
        let Some(bell) = (unsafe { handle.as_ref() }).map(|h| &h.1) else { return 0 };
        *bell.rung.lock().unwrap_or_else(|e| e.into_inner()) = false;
        // Låset släpps mellan varven, så att andra kan styra under tiden.
        // SAFETY: enligt huvudfilen.
        let next = unsafe { due(handle, None) };
        let Some(Err(wait)) = next else { return next.is_some().into() };
        let left = end.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return 0;
        }
        let rung = bell.rung.lock().unwrap_or_else(|e| e.into_inner());
        drop(bell.woken.wait_timeout_while(rung, wait.min(left), |rung| !*rung));
    }
}

/// # Safety
/// Som `dope_new`. `pixels` är noll eller rymmer raderna.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_overlay(
    handle: *mut Handle, id: i32, x: i32, y: i32, width: i32, height: i32, stride: i32, pixels: *const u8,
) -> i32 {
    let new = if pixels.is_null() {
        None
    } else {
        let Some(size) = Overlay::bytes([width, height], stride) else { return -1 };
        // SAFETY: enligt ovan. Kopieras innan låset tas.
        let new = guard(None, || Overlay::new([x, y], [width, height], stride, unsafe { std::slice::from_raw_parts(pixels, size) }));
        if new.is_none() {
            return -1;
        }
        new
    };
    // SAFETY: enligt huvudfilen.
    let done = unsafe {
        alter(handle, false, |p| {
            let all = Arc::make_mut(&mut p.overlays);
            p.covered |= match new {
                Some(new) => {
                    new.put(id, all);
                    true
                }
                None => all.remove(&id).is_some(),
            };
            true
        })
    };
    if done == Some(true) { 0 } else { -1 }
}

#[repr(C)]
#[derive(Default)]
pub struct Media {
    has_video: i32,
    has_audio: i32,
    waiting: i32,
    failed: i32,
    width: i32,
    height: i32,
    aspect: [i32; 2],
    rate: [i32; 2],
    interlaced: i32,
    channels: i32,
    sample_rate: i32,
    hdr: i32,
    buffered: f64,
    video_codec: [u8; 20],
}

impl Inner {
    fn media(&self) -> Media {
        let Some(player) = &self.player else {
            return Media { failed: self.error.is_some().into(), ..Media::default() };
        };
        let (tracks, choices) = (player.tracks(), player.choices());
        let video = tracks.iter().find(|t| can_show(t.codec)).or(tracks.iter().find(|t| unplayable::is_picture(t)));
        let heard = choices.iter().find(|c| c.kind == Kind::Audio && c.selected);
        let sound = heard.and_then(|c| tracks.iter().find(|t| t.id == c.id.0)?.audio);
        let mut media = Media {
            has_video: video.is_some().into(),
            has_audio: choices.iter().any(|c| c.kind == Kind::Audio).into(),
            waiting: player.is_waiting().into(),
            failed: player.has_failed().into(),
            channels: sound.map_or(0, |s| s.channels as i32),
            sample_rate: sound.map_or(0, |s| s.rate as i32),
            buffered: player.buffered(),
            video_codec: fixed(&video.map(|v| if can_show(v.codec) { codec_name(v.codec, 0) } else { unplayable::name(v) }).unwrap_or_default()),
            ..Media::default()
        };
        if let Some(info) = video.and_then(|v| v.video) {
            (media.width, media.height) = (info.width as i32, info.height as i32);
            media.aspect = [info.display.0 as i32, info.display.1 as i32];
        }
        if let Some(picture) = &self.picture {
            let f = picture.format;
            (media.width, media.height, media.aspect) = (f.width as i32, f.height as i32, shape(picture));
            media.rate = [f.rate.0 as i32, f.rate.1 as i32];
            media.interlaced = (!picture.format.progressive).into();
            media.hdr = match f.colour.transfer {
                Transfer::Sdr => 0,
                Transfer::Pq => 1,
                Transfer::Hlg => 2,
            };
        }
        media
    }
}

/// # Safety
/// Som `dope_new`. `out` går att skriva till.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_get_media(handle: *mut Handle, out: *mut Media) {
    // SAFETY: enligt huvudfilen.
    unsafe {
        let media = with(handle, Media::default(), |p| p.media()).unwrap_or_default();
        if !out.is_null() {
            out.write(media);
        }
    }
}

/// Nytt läggs sist, och den som anropar säger hur mycket den känner till.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Info {
    av_sync: f64,
    video_bitrate: i64,
    net_speed: i64,
    container: [u8; 20],
    reserved: i32,
    depth: i32,
    sampling: i32,
    matrix: i32,
    primaries: i32,
    transfer: i32,
    range: i32,
    dolby_vision: i32,
    atmos: i32,
    protection: i32,
    license: i32,
    license_code: i32,
    reserved2: i32,
    protection_level: [u8; 8],
}

/// Bilden i tal: bitar, färgens täthet, matris, grundfärger, överföring och räckvidd.
/// Färgerna är de som bilden visas med, också när strömmen inget säger.
fn colours(picture: &Picture) -> [i32; 6] {
    let (f, c) = (&picture.format, picture.format.colours());
    let sampling = match f.sampling {
        Sampling::Mono => 400,
        Sampling::C420 => 420,
        Sampling::C422 => 422,
        Sampling::C444 => 444,
    };
    let matrix = match c.matrix {
        Matrix::Unspecified => 0,
        Matrix::Rgb => 1,
        Matrix::Ipt => 2,
        Matrix::Bt601 => 601,
        Matrix::Bt709 => 709,
        Matrix::Bt2020 => 2020,
    };
    let primaries = match c.primaries {
        Primaries::Unspecified => 0,
        Primaries::P3 => 3,
        Primaries::Bt709 => 709,
        Primaries::Bt2020 => 2020,
    };
    let transfer = match c.transfer {
        Transfer::Sdr => 1,
        Transfer::Pq => 2,
        Transfer::Hlg => 3,
    };
    [f.depth.0.max(f.depth.1).into(), sampling, matrix, primaries, transfer, if c.full_range { 2 } else { 1 }]
}

/// # Safety
/// Som `dope_new`. `out` rymmer `size` bytes, eller är noll.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_get_info(handle: *mut Handle, out: *mut Info, size: usize) {
    // SAFETY: enligt huvudfilen.
    unsafe {
        let info = with(handle, None, |p| {
            let player = p.player.as_ref()?;
            let vision = p.picture.as_ref().and_then(|p| p.format.colour.vision).map_or(0, |v| v.profile);
            let atmos = player.choices().iter().any(|c| c.kind == Kind::Audio && c.selected && c.atmos);
            Some((player.info(), p.picture.as_deref().map(colours), [i32::from(vision), i32::from(atmos)]))
        });
        let (info, picture, [dolby_vision, atmos]) = info.flatten().unwrap_or_default();
        let [depth, sampling, matrix, primaries, transfer, range] = picture.unwrap_or_default();
        let whole = |rate: u64| rate.min(i64::MAX as u64) as i64;
        let (license, license_code) = match info.license {
            None => (0, 0),
            Some(Outcome::Granted) => (1, 0),
            Some(Outcome::Unreadable) => (2, 0),
            Some(Outcome::Refused(code)) => (3, i32::from(code)),
            Some(Outcome::Silent(_)) => (4, 0),
            Some(Outcome::Wrong) => (5, 0),
            Some(Outcome::Missing) => (6, 0),
            Some(Outcome::Unsupported) => (7, 0),
            Some(Outcome::Forbidden) => (8, 0),
        };
        let info = Info {
            av_sync: info.sync.unwrap_or(f64::NAN),
            video_bitrate: whole(info.video_rate.unwrap_or(0)),
            net_speed: whole(info.received),
            container: fixed(info.container.unwrap_or("")),
            reserved: 0,
            depth,
            sampling,
            matrix,
            primaries,
            transfer,
            range,
            dolby_vision,
            atmos,
            protection: info.systems.bits() as i32,
            license,
            license_code,
            reserved2: 0,
            protection_level: fixed(&info.level),
        };
        if !out.is_null() {
            let known = size.min(size_of::<Info>());
            out.cast::<u8>().write_bytes(0, size);
            out.cast::<u8>().copy_from_nonoverlapping((&raw const info).cast(), known);
        }
    }
}

#[repr(C)]
pub struct Track {
    id: i64,
    kind: i32,
    selected: i32,
    default: i32,
    forced: i32,
    hearing_impaired: i32,
    described: i32,
    second: i32,
    codec: [u8; 20],
    language: [u8; 20],
    name: [u8; 128],
}

fn fixed<const N: usize>(text: &str) -> [u8; N] {
    let mut out = [0; N];
    let end = text.floor_char_boundary(N - 1);
    out[..end].copy_from_slice(&text.as_bytes()[..end]);
    out
}

/// Högst 65 536 undertexter i samma spår.
fn number(id: Id) -> i64 {
    i64::from(id.0) << 16 | id.1 as i64 & 0xffff
}

/// `layer` är lagret i ljud från MPEG, eller noll när det inte är känt.
fn codec_name(codec: Codec, layer: u8) -> String {
    match codec {
        Codec::Pcm { .. } => "PCM".into(),
        Codec::Eac3 => "E-AC-3".into(),
        Codec::Ac3 => "AC-3".into(),
        Codec::MpegAudio if layer == 3 => "MP3".into(),
        Codec::MpegAudio => "MPEG".into(),
        Codec::AacLatm | Codec::Aac => "AAC".into(),
        Codec::DvbSubtitle => "DVB".into(),
        Codec::Text => "SRT".into(),
        Codec::Cea608 => "CEA-608".into(),
        Codec::Cea708 => "CEA-708".into(),
        other => format!("{other:?}"),
    }
}

fn track(c: &Choice) -> Track {
    Track {
        id: number(c.id),
        kind: if c.kind == Kind::Audio { 1 } else { 2 },
        selected: c.selected.into(),
        default: c.default.into(),
        forced: c.forced.into(),
        hearing_impaired: c.hearing_impaired.into(),
        described: c.described.into(),
        second: c.second.into(),
        codec: fixed(&codec_name(c.codec, c.layer)),
        language: fixed(c.language.as_deref().unwrap_or("")),
        name: fixed(c.name.as_deref().unwrap_or("")),
    }
}

/// # Safety
/// Som `dope_new`. `out` rymmer `count` spår, eller är noll.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_tracks(handle: *mut Handle, out: *mut Track, count: i32) -> i32 {
    // SAFETY: enligt huvudfilen.
    unsafe {
        let all = with(handle, Vec::new(), |p| p.player.as_ref().map(Player::choices).unwrap_or_default()).unwrap_or_default();
        if !out.is_null() {
            for (n, c) in all.iter().enumerate().take(count.max(0) as usize) {
                out.add(n).write(track(c));
            }
        }
        all.len() as i32
    }
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_track_atmos(handle: *mut Handle, id: i64) -> i32 {
    let find = |p: &mut Inner| p.player.as_ref()?.choices().into_iter().find(|c| c.kind == Kind::Audio && number(c.id) == id);
    // SAFETY: enligt huvudfilen.
    unsafe { with(handle, None, find) }.flatten().is_some_and(|c| c.atmos).into()
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_choose(handle: *mut Handle, kind: i32, id: i64) -> i32 {
    let choose = |p: &mut Inner| {
        let Some(player) = &p.player else { return false };
        let found = player.choices().iter().find(|c| number(c.id) == id).map(|c| c.id);
        match (kind, id) {
            (1, -1) => player.choose_audio(None),
            (1, _) => found.is_some() && player.choose_audio(found),
            (2, -1) => player.choose_text(Pick::Auto),
            (2, -2) => player.choose_text(Pick::Off),
            (2, _) => found.is_some_and(|id| player.choose_text(Pick::This(id))),
            (3, -2) => player.choose_second_text(None),
            (3, _) => found.is_some() && player.choose_second_text(found),
            _ => false,
        }
    };
    // SAFETY: enligt huvudfilen.
    if unsafe { alter(handle, false, choose) } == Some(true) { 0 } else { -1 }
}

#[repr(C)]
pub struct AudioOutput {
    channels: i32,
    default: i32,
    id: [u8; 256],
    name: [u8; 128],
}

/// # Safety
/// `out` rymmer `count` utgångar, eller är noll.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_outputs(out: *mut AudioOutput, count: i32) -> i32 {
    guard(0, || {
        // Ett avhugget id går inte att använda.
        let all: Vec<Device> = output::devices().into_iter().filter(|d| d.id.len() < 256).collect();
        if !out.is_null() {
            for (n, d) in all.iter().enumerate().take(count.max(0) as usize) {
                let one = AudioOutput { channels: d.channels as i32, default: d.default.into(), id: fixed(&d.id), name: fixed(&d.name) };
                // SAFETY: enligt ovan.
                unsafe { out.add(n).write(one) };
            }
        }
        all.len() as i32
    })
}

/// # Safety
/// Som `dope_new`. `language` och `name` är noll eller slutar med en nolla.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_add_text(
    handle: *mut Handle, address: *const c_char, language: *const c_char, name: *const c_char,
) -> i64 {
    // SAFETY: enligt huvudfilen.
    unsafe {
        let Some(address) = string(address) else { return -1 };
        let (language, name) = (string(language), string(name));
        alter(handle, None, |p| p.add_text(&address, language, name)).flatten().unwrap_or(-1)
    }
}

type GetProc = Option<unsafe extern "C" fn(*mut c_void, *const c_char) -> *mut c_void>;

/// # Safety
/// Ett sammanhang är aktivt, och `out` rymmer `size` bytes eller är noll.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_gl_new(
    get_proc: GetProc, user: *mut c_void, out: *mut c_char, size: usize,
) -> *mut Renderer {
    // SAFETY: enligt huvudfilen.
    let made = guard(Err("internt fel".into()), || unsafe {
        let get = get_proc.ok_or("get_proc saknas")?;
        Renderer::new(&|name| get(user, name.as_ptr()).cast_const())
    });
    match made {
        Ok(renderer) => Box::into_raw(Box::new(renderer)),
        Err(error) => {
            // SAFETY: enligt ovan.
            unsafe { write_text(&error, out, size) };
            std::ptr::null_mut()
        }
    }
}

/// # Safety
/// `gl` är från `dope_gl_new`, och samma sammanhang är aktivt.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_gl_draw(
    gl: *mut Renderer, handle: *mut Handle, framebuffer: u32, width: i32, height: i32, turned: i32,
) {
    // SAFETY: enligt ovan. Låset hålls inte medan det ritas.
    unsafe {
        let now = showing(handle, None);
        match gl.as_mut() {
            Some(gl) => paint(gl, handle, now, framebuffer, [width, height], turned != 0),
            None => drop(with(handle, (), |p| p.drawn = Some(Instant::now()))),
        }
    }
}

/// Ritar det som `showing` gav.
///
/// # Safety
/// Som `with`, och sammanhanget som `gl` hör till är aktivt.
pub(crate) unsafe fn paint(gl: &mut Renderer, handle: *const Handle, now: Showing, framebuffer: u32, [width, height]: [i32; 2], turned: bool) {
    gl.set_view(now.view.0, now.view.1);
    gl.set_overlays(now.overlays);
    gl.set_figure(now.figure);
    let eased = gl.eased();
    if let Some((count, apart)) = now.missed {
        gl.missed(count, apart);
    }
    guard((), || gl.draw(now.picture.as_ref(), now.text.as_ref(), framebuffer, width, height, turned));
    // SAFETY: enligt ovan.
    unsafe {
        with(handle, (), |p| {
            if gl.eased() != eased {
                p.player.iter().for_each(|player| player.drawn_simply(!eased));
            }
            p.drawn = Some(Instant::now());
        })
    };
}

/// # Safety
/// Som `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_swapped(handle: *mut Handle) {
    // SAFETY: enligt huvudfilen.
    unsafe { swapped(handle) };
}

/// # Safety
/// Som `with`.
pub(crate) unsafe fn swapped(handle: *const Handle) {
    // SAFETY: enligt ovan.
    unsafe {
        with(handle, (), |p| {
            let drawn = p.drawn.take(); // Ett byte utan ny ritning säger inget.
            p.player.iter().for_each(|player| player.swapped(drawn));
        })
    };
}

/// # Safety
/// Som `dope_gl_draw`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_gl_hdr(gl: *mut Renderer, on: i32) {
    // SAFETY: enligt ovan.
    if let Some(gl) = unsafe { gl.as_mut() } {
        gl.set_hdr(on != 0);
    }
}

/// # Safety
/// Som `dope_gl_draw`, och `gl` används inte mer.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_gl_free(gl: *mut Renderer) {
    if !gl.is_null() {
        // SAFETY: kommer från `dope_gl_new` och släpps en gång.
        guard((), || drop(unsafe { Box::from_raw(gl) }));
    }
}

/// # Safety
/// `device` är en MTLDevice eller noll, och `out` rymmer `size` bytes.
#[cfg(target_vendor = "apple")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_metal_new(device: *const c_void, out: *mut c_char, size: usize) -> *mut Metal {
    // SAFETY: enligt huvudfilen.
    match guard(Err("internt fel".into()), || unsafe { Metal::new(device) }) {
        Ok(renderer) => Box::into_raw(Box::new(renderer)),
        Err(error) => {
            // SAFETY: enligt ovan.
            unsafe { write_text(&error, out, size) };
            std::ptr::null_mut()
        }
    }
}

/// Det som ska ritas nu.
#[derive(Default)]
pub struct Showing {
    picture: Option<Arc<Picture>>,
    text: Option<Arc<Vec<Cue>>>,
    view: (View, u8),
    overlays: Arc<Overlays>,
    figure: Option<Arc<Figure>>,
    /// Så många hann inte ritas, och sekunderna mellan bilderna.
    #[cfg_attr(target_vendor = "apple", allow(dead_code))]
    missed: Option<(u64, f64)>,
}

impl Showing {
    pub(crate) fn picture(&self) -> Option<&Picture> {
        self.picture.as_deref()
    }

    /// Ställer in ritaren, och ger bilden och undertexten.
    #[cfg(target_vendor = "apple")]
    pub(crate) fn set_up(self, metal: &mut Metal) -> (Option<Arc<Picture>>, Option<Arc<Vec<Cue>>>) {
        metal.set_view(self.view.0, self.view.1);
        metal.set_overlays(self.overlays);
        metal.set_figure(self.figure);
        (self.picture, self.text)
    }
}

/// Det som `showing` gav har lämnats till skärmen.
///
/// # Safety
/// Som `with`.
pub(crate) unsafe fn handed(handle: *const Handle) {
    // SAFETY: enligt ovan.
    unsafe { with(handle, (), |p| p.drawn = Some(Instant::now())) };
}

/// Bilden från `showing` gick inte att lämna, för skärmen hade ingen yta.
///
/// # Safety
/// Som `with`.
pub(crate) unsafe fn refused(handle: *const Handle, gone: bool) {
    // SAFETY: enligt ovan.
    unsafe { with(handle, (), |p| p.undrawn.refused(gone, Instant::now())) };
}

/// Låset hålls inte medan det ritas. `sight` är vad skärmen säger om fönstret, om den säger något.
///
/// # Safety
/// Som `with`.
pub(crate) unsafe fn showing(handle: *const Handle, sight: Option<&Mutex<Sight>>) -> Showing {
    // SAFETY: enligt ovan.
    unsafe {
        with(handle, Default::default(), |p| {
            p.text_changed();
            p.undrawn.drawing(Instant::now());
            let missed = p.count_undrawn(sight);
            let heard = || p.player.as_ref()?.heard(figure::WINDOW);
            let figure = p.figures.as_mut().filter(|_| p.picture.is_none()).zip(heard());
            let figure = figure.map(|(figures, (rate, heard, time))| Arc::new(figures.next(&heard, rate, time)));
            let view = (p.view, p.player.as_ref().map_or(0, Player::turn));
            Showing { picture: p.picture.clone().filter(|p| !p.is_sealed()), text: p.text.clone(), view, overlays: p.overlays.clone(), figure, missed }
        })
    }
    .unwrap_or_default()
}

/// # Safety
/// `metal` är från `dope_metal_new`, `layer` är ett CAMetalLayer, och ingen
/// annan tråd ritar samtidigt.
#[cfg(target_vendor = "apple")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_metal_draw(metal: *mut Metal, handle: *mut Handle, layer: *const c_void, width: i32, height: i32) -> i32 {
    // SAFETY: enligt ovan.
    unsafe {
        let now = showing(handle, None);
        let Some(metal) = metal.as_mut().filter(|_| !layer.is_null()) else { return -1 };
        let (width, height) = (width.max(0) as usize, height.max(0) as usize);
        let (picture, text) = now.set_up(metal);
        match guard(Err(String::new()), || metal.present(layer, picture.as_ref(), text.as_ref(), width, height)) {
            Ok(drawn) => {
                if drawn {
                    handed(handle);
                }
                i32::from(drawn)
            }
            Err(_) => -1,
        }
    }
}

/// # Safety
/// `handle` är från `dope_new`.
#[cfg(target_vendor = "apple")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_copy_pixels(handle: *mut Handle) -> *const c_void {
    // SAFETY: enligt ovan.
    let picture = unsafe { with(handle, None, |p| p.picture.clone()) }.flatten();
    let made = guard(None, || crate::apple::pixels::buffer(&picture?));
    // Andelen går till den som frågade.
    made.map_or(std::ptr::null(), |buffer| std::mem::ManuallyDrop::new(buffer).0)
}

/// # Safety
/// Som `dope_metal_draw`.
#[cfg(target_vendor = "apple")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_metal_hdr(metal: *mut Metal, on: i32) {
    // SAFETY: enligt ovan.
    if let Some(metal) = unsafe { metal.as_mut() } {
        metal.set_hdr(on != 0);
    }
}

/// # Safety
/// Som `dope_metal_draw`, och `metal` används inte mer.
#[cfg(target_vendor = "apple")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_metal_free(metal: *mut Metal) {
    if !metal.is_null() {
        // SAFETY: kommer från `dope_metal_new` och släpps en gång.
        guard((), || drop(unsafe { Box::from_raw(metal) }));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// En bild som systemet ritar själv.
    struct Closed;

    impl crate::video::Memory for Closed {
        fn plane(&self, _: usize) -> crate::video::View<'_> {
            panic!("ingen får läsa den")
        }
    }

    impl crate::video::Card for Closed {
        fn any(&self) -> &dyn std::any::Any {
            self
        }
        fn is_sealed(&self) -> bool {
            true
        }
    }

    #[test]
    fn det_kopieringsskyddade_gar_varken_att_andra_eller_spara() {
        // SAFETY: spelaren är vår, och släpps sist.
        unsafe {
            let p = dope_new(c"null".as_ptr());
            assert_eq!(dope_set(p, c"brightness".as_ptr(), c"20".as_ptr()), 0);
            let format = crate::video::VideoFormat { width: 320, height: 240, aspect: (4, 3), ..Default::default() };
            let picture = Picture {
                format, kind: crate::video::Kind::P, pixels: crate::video::Pixels::Card { owner: Arc::new(Closed), at: (0, 0) }, pts: None, progressive: true, top_first: true,
                repeat_first: false, damaged: false, dolby: None,
            };
            with(p, (), |p| p.picture = Some(Arc::new(picture)));
            for (name, value, usual) in [(c"brightness", c"10", c"0"), (c"zoom", c"fill", c""), (c"rotate", c"90", c""), (c"sharpen", c"1", c"0"), (c"aspect", c"4:3", c"")] {
                assert_eq!((dope_set(p, name.as_ptr(), value.as_ptr()), dope_set(p, name.as_ptr(), usual.as_ptr())), (-1, 0), "{name:?}");
            }
            assert_eq!((dope_set(p, c"text-size".as_ptr(), c"2".as_ptr()), dope_set(p, c"zoom".as_ptr(), c"x".as_ptr())), (0, -1));
            let mut size = 7;
            assert!(dope_still(p, 1, &mut size).is_null());
            assert!(showing(p, None).picture.is_none());
            // Inget av det nekade blev kvar, och det som gick att ta tillbaka är borta.
            with(p, (), |p| {
                assert!(p.view == View::default());
                p.picture = None;
            });
            assert_eq!(dope_set(p, c"zoom".as_ptr(), c"fill".as_ptr()), 0);
            dope_free(p);
        }
    }

    #[test]
    fn bara_det_som_ritaren_inte_hann_ar_tappat() {
        let (mut u, start) = (Undrawn::default(), Instant::now());
        fn draw(u: &mut Undrawn, now: Instant) -> u64 {
            u.drawing(now);
            u.seen(None, now)
        }
        let at = |ms: u64| start + Duration::from_millis(ms);
        // Den första ritas aldrig, men ingen ritade då.
        (0..3).for_each(|_| u.replaced(at(0)));
        assert_eq!(draw(&mut u, at(0)), 0);
        u.replaced(at(20));
        assert_eq!((draw(&mut u, at(20)), draw(&mut u, at(25))), (0, 0), "samma bild får ritas två gånger");
        (0..3).for_each(|_| u.replaced(at(80)));
        assert_eq!(draw(&mut u, at(80)), 2);
        // Fönstret var dolt en stund.
        (0..200).for_each(|_| u.replaced(at(4080)));
        assert_eq!(draw(&mut u, at(4080)), 0);
        (0..2).for_each(|_| u.replaced(at(4120)));
        assert_eq!(draw(&mut u, at(4120)), 1);
        // En yta som dröjer lite ändrar inget.
        u.refused(false, at(4150));
        (0..3).for_each(|_| u.replaced(at(4180)));
        assert_eq!(draw(&mut u, at(4180)), 2);
        // Frågan hängde länge, och sedan fanns det ingen yta. Så är det när fönstret är täckt.
        u.refused(false, at(4200));
        (0..40).for_each(|_| u.replaced(at(5000)));
        assert_eq!(draw(&mut u, at(5000)), 0);
        u.refused(true, at(5000));
        (0..3).for_each(|_| u.replaced(at(5050)));
        assert_eq!(draw(&mut u, at(5050)), 0);
        (0..3).for_each(|_| u.replaced(at(5110)));
        assert_eq!(draw(&mut u, at(5110)), 2, "nu syns det igen");
    }

    /// En mapp på nätet som inte svarar: allt annat ska gå att göra, och det som öppnades
    /// sist är det som gäller när svaret till slut kommer.
    #[cfg(unix)]
    #[test]
    fn en_fil_som_hanger_laser_inget() {
        let path = std::env::temp_dir().join(format!("dope-hanger-{}", std::process::id()));
        assert!(std::process::Command::new("mkfifo").arg(&path).status().unwrap().success());
        let address = std::ffi::CString::new(path.to_str().unwrap()).unwrap();
        // SAFETY: spelaren lever tills sist, och texterna slutar med en nolla.
        unsafe {
            let player = dope_new(std::ptr::null());
            let shared = player as usize;
            let slow = std::thread::spawn(move || dope_open(shared as *mut Handle, address.as_ptr()));
            std::thread::sleep(Duration::from_millis(200));
            let (tell, told) = std::sync::mpsc::channel();
            std::thread::spawn(move || {
                dope_stop(shared as *mut Handle);
                assert_eq!(dope_open(shared as *mut Handle, c"/finns/inte".as_ptr()), -1);
                tell.send(()).unwrap();
            });
            let free = told.recv_timeout(Duration::from_secs(10));
            drop(std::fs::File::options().write(true).open(&path)); // Nu svarar den.
            assert_eq!(slow.join().unwrap(), 0);
            std::fs::remove_file(&path).unwrap();
            free.expect("spelaren var låst");
            let left = with(player, None, |p| p.error.as_ref().map(|e| e.text.clone())).flatten();
            assert!(left.is_some(), "det som öppnades sist gäller inte");
            dope_free(player);
        }
    }
}
