//! The test program: the window, the user interface and the player together.
use dopeplayer::audio::Sink;
use dopeplayer::demux::Codec;
use dopeplayer::net::{Feed, Options, cancel::Cancel, http::Client, url::{Url, is_address}};
use dopeplayer::player::{Player, pulse::Event, Poll, Source, can_show};
use dopeplayer::draw::{canvas::Canvas, font::Fonts};
use crate::ui::{Action, Status, Ui, playlist::{self, Channel}};
use dopeplayer::video::{card::Choice, mpeg2::VideoFormat};
use crate::window::{Input, Window};
use std::fs::File;
use std::io::Read;
use std::path::Path;
use std::sync::mpsc;
use std::time::{Duration, Instant};

const MAX_LIST: usize = 128 << 20;
/// Large lists can take time to send.
const LIST_PATIENCE: Duration = Duration::from_secs(60);

/// Addresses contain passwords and must never appear in an error.
pub fn open(path: &str) -> Result<File, String> {
    if is_address(path) {
        return Err("this only works with files, not with addresses".into());
    }
    // A mistyped address looks like a file.
    let safe = !path.contains("//") && !path.contains('@') && !path.starts_with("http");
    let name = if safe { path } else { "the file" };
    File::open(path).map_err(|e| format!("{name}: {e}"))
}

fn source(path: &str, agent: Option<&str>) -> Result<Source, String> {
    if is_address(path) {
        let mut options = Options::default();
        if let Some(agent) = agent {
            options.user_agent = agent.into();
        }
        let feed = Feed::new(path, options).map_err(|e| e.to_string())?;
        return Ok(Source::Net(Box::new(feed)));
    }
    let pipe = |file: File| Source::pipe(file).map_err(|e| e.to_string());
    #[cfg(unix)]
    if path == "-" {
        use std::os::fd::AsFd;
        return pipe(std::io::stdin().as_fd().try_clone_to_owned().map_err(|e| e.to_string())?.into());
    }
    let file = open(path)?;
    match file.metadata() {
        Ok(data) if data.is_file() => Ok(Source::File(Box::new(file))),
        _ => pipe(file),
    }
}

/// A list being fetched from the network.
struct Loading {
    answer: mpsc::Receiver<Result<String, String>>,
    address: String,
    cancel: Cancel,
}

impl Drop for Loading {
    fn drop(&mut self) {
        self.cancel.cancel();
    }
}

fn load(address: &str) -> Result<Loading, String> {
    let url = Url::parse(address).map_err(|e| e.to_string())?;
    let cancel = Cancel::new().map_err(|e| e.to_string())?;
    let options = Options { response_timeout: LIST_PATIENCE, ..Options::default() };
    let mut client = Client::new(options, cancel.clone());
    let (send, answer) = mpsc::channel();
    std::thread::spawn(move || {
        let result = client.small(&url, MAX_LIST, "the channel list");
        client.close();
        let _ = send.send(result.map(|r| String::from_utf8_lossy(&r.0).into_owned()).map_err(|e| e.to_string()));
    });
    Ok(Loading { answer, address: address.into(), cancel })
}

/// Returns a new audio device. Called in the sound thread.
pub type Card = fn(&str) -> Box<dyn Sink>;

struct App {
    window: Window,
    ui: Ui,
    canvas: Canvas,
    player: Option<Player>,
    card: Card,
    device: String,
    title: String,
    live: bool,
    volume: f32,
    muted: bool,
    /// The format of the latest picture.
    format: Option<VideoFormat>,
    loading: Option<Loading>,
    /// An error that does not come from the player.
    error: Option<String>,
    told: Option<String>,
    hwdec: Choice,
    /// The latest event in the journal that we have read.
    event: u64,
}

/// Opens the window, and what is on the command line. A single file or
/// address is played to the end, then the program exits.
pub fn run(paths: &[&str], device: &str, card: Card, hwdec: Choice) -> Result<(), String> {
    let mut app = App {
        window: Window::open("dopeplayer", 1280, 720)?,
        ui: Ui::new(),
        canvas: Canvas::new(Fonts::system()?),
        player: None,
        card,
        device: device.into(),
        title: String::new(),
        live: false,
        volume: 1.0,
        muted: false,
        format: None,
        loading: None,
        error: None,
        told: None,
        hwdec,
        event: 0,
    };
    let alone = paths.len() == 1 && !is_playlist(paths[0]);
    if alone {
        let player = Channel { name: playlist::title(paths[0]), address: paths[0].into(), ..Channel::default() };
        app.start(&player)?;
    } else {
        app.files(paths.iter().map(|p| p.to_string()).collect());
    }
    app.run(alone)?;
    let Some(player) = &app.player else { return Ok(()) };
    let s = player.stats();
    if alone
        && s.shown == 0
        && let Some(error) = player.error()
    {
        return Err(error);
    }
    eprintln!(
        "{} pictures shown, {} too late, {} damaged, {} stalls, {} interruptions, first picture after {} ms",
        s.shown, s.dropped, s.damaged, s.stalls, s.reconnects, s.first_picture.unwrap_or_default().as_millis()
    );
    Ok(())
}

fn is_playlist(path: &str) -> bool {
    let end = path.to_ascii_lowercase();
    if is_address(path) { playlist::is_list(path) } else { end.ends_with(".m3u") || end.ends_with(".m3u8") }
}

impl App {
    fn run(&mut self, alone: bool) -> Result<(), String> {
        loop {
            let poll = self.player.as_ref().map(|p| p.poll(Instant::now()));
            let wait = match poll {
                Some(Poll::Show(picture)) => {
                    self.format = Some(picture.format);
                    self.window.show(&picture)?;
                    Duration::ZERO
                }
                Some(Poll::Wait(time)) => time,
                Some(Poll::Ended) if alone => return Ok(()),
                Some(Poll::Ended) => Duration::from_millis(30),
                None => Duration::from_millis(50),
            };
            self.loaded();
            self.tell();
            // Everything that has happened is taken at once, so that the mouse does not lag behind.
            let mut input = self.window.wait(wait);
            for _ in 0..100 {
                let Some(event) = input else { break };
                if self.handle(event) {
                    return Ok(());
                }
                input = self.window.wait(Duration::ZERO);
            }
            self.draw()?;
        }
    }

    fn draw(&mut self) -> Result<(), String> {
        self.ui.set_status(self.status());
        if self.ui.tick(Instant::now()) {
            let (width, height, scale) = self.window.size();
            self.ui.draw(&mut self.canvas, width, height, scale);
            self.window.overlay(&self.canvas)?;
            self.window.show_pointer(!self.ui.is_hidden());
            self.window.redraw();
        }
        Ok(())
    }

    /// Also prints the errors, for whoever started from a terminal.
    fn tell(&mut self) {
        let error = self.trouble();
        if error != self.told {
            eprintln!("{}", error.as_deref().unwrap_or("Running again"));
            self.told = error;
        }
        // Who decodes the picture, and why.
        while let Some((number, _, event)) = self.player.as_ref().and_then(|p| p.event(self.event)) {
            self.event = number;
            if let Event::Decoder(route) = event {
                eprintln!("{route}");
            }
        }
    }

    fn trouble(&self) -> Option<String> {
        let player = self.player.as_ref();
        self.error.clone().or_else(|| player?.error()).or_else(|| player?.trouble())
    }

    fn status(&self) -> Status {
        let mut status = Status {
            title: self.title.clone(),
            volume: self.volume,
            muted: self.muted,
            live: self.live,
            error: self.trouble(),
            note: self.loading.is_some().then(|| "Fetching the channel list …".into()),
            ..Status::default()
        };
        let Some(player) = &self.player else { return status };
        let tracks = player.tracks();
        let video = tracks.iter().find(|t| is_video(t.codec));
        let stats = player.stats();
        status.open = true;
        status.paused = player.is_paused();
        status.can_seek = player.can_seek();
        status.live &= !status.can_seek;
        status.duration = player.duration().map(|d| d as u64);
        status.position = player.position().filter(|_| status.can_seek).map(|p| p.max(0.0) as u64);
        if let Some(video) = video.filter(|v| !can_show(v.codec)) {
            status.note = Some(format!("{} can't be shown yet, only the sound is heard", name(video.codec)));
        } else if stats.shown == 0 && tracks.is_empty() {
            status.note = Some("Opening …".into());
        }
        let sound: Vec<String> = tracks.iter().filter(|t| is_sound(t.codec)).map(|t| name(t.codec)).collect();
        status.facts = vec![format!("Picture: {}", video.map_or("none".into(), |v| name(v.codec)))];
        if let Some(f) = self.format {
            let rate = f64::from(f.rate.0) / f64::from(f.rate.1.max(1));
            let kind = if f.progressive { "progressive" } else { "interlaced" };
            status.facts.push(format!("{} × {}, {rate:.2} pictures/s, {kind}", f.width, f.height));
        }
        status.facts.extend([
            format!("Sound: {}", if sound.is_empty() { "none".into() } else { sound.join(", ") }),
            match stats.first_picture {
                Some(time) => format!("First picture after {} ms", time.as_millis()),
                None => "No picture yet".into(),
            },
            format!("Late pictures: {}, damaged: {}", stats.dropped, stats.damaged),
            format!("Stalls: {}, interruptions: {}", stats.stalls, stats.reconnects),
        ]);
        status
    }

    /// True when the program is to exit.
    fn handle(&mut self, input: Input) -> bool {
        if let Some(action) = self.ui.handle(&input, Instant::now()) {
            return self.act(action);
        }
        match input {
            Input::Files(files) if !files.is_empty() => self.files(files),
            Input::Dropped(text) => self.paste(&text),
            _ => {}
        }
        false
    }

    fn act(&mut self, action: Action) -> bool {
        match action {
            Action::Quit => return true,
            Action::OpenFile => self.window.choose_files(),
            Action::Paste => {
                let text = self.window.clipboard();
                self.paste(&text);
            }
            Action::Play(number) => {
                let Some(channel) = self.ui.channel(number).cloned() else { return false };
                self.ui.set_playing(Some(number));
                self.play(&channel);
            }
            Action::Volume(volume) => (self.volume, self.muted) = (volume, false),
            Action::Mute => self.muted = !self.muted,
            Action::Fullscreen => self.window.toggle_fullscreen(),
            Action::LeaveFullscreen if self.window.is_fullscreen() => self.window.toggle_fullscreen(),
            Action::LeaveFullscreen => {}
            Action::Pause | Action::SeekTo(_) | Action::Skip(_) => self.steer(action),
        }
        if let Some(player) = &self.player {
            player.set_volume(if self.muted { 0.0 } else { self.volume });
        }
        false
    }

    fn steer(&self, action: Action) {
        let Some(player) = &self.player else { return };
        match (action, player.position(), player.duration()) {
            (Action::Pause, ..) => player.pause(!player.is_paused()),
            (Action::SeekTo(part), _, Some(length)) => _ = player.seek(part * length),
            (Action::Skip(step), Some(now), _) => _ = player.seek(now + step),
            _ => {}
        }
    }

    fn paste(&mut self, text: &str) {
        let text = text.trim();
        if text.starts_with("#EXTM3U") && !playlist::is_hls(text) {
            self.channels(playlist::parse(text, None));
        } else if text.is_empty() || text.lines().count() > 1 {
            self.error = Some("Copy an address first, and try again".into());
        } else if is_address(text) || Path::new(text).exists() {
            self.files(vec![text.into()]);
        } else {
            self.error = Some("What was copied is not an address. It should start with http:// or https://".into());
        }
    }

    /// Opens one or more files or addresses. A list fills the channel list.
    fn files(&mut self, mut paths: Vec<String>) {
        self.error = None;
        match &paths[..] {
            [] => {}
            [one] if is_playlist(one) => {
                let one = paths.remove(0);
                self.list(&one);
            }
            [one] => {
                let channel = Channel { name: playlist::title(one), address: one.clone(), ..Channel::default() };
                self.ui.set_playing(None);
                self.play(&channel);
            }
            many => {
                let channel = |p: &String| Channel { name: playlist::title(p), address: p.clone(), ..Channel::default() };
                self.ui.set_channels(many.iter().map(channel).collect());
                self.act(Action::Play(0));
            }
        }
    }

    fn list(&mut self, path: &str) {
        if is_address(path) {
            // The account may allow only one connection at a time.
            self.stop();
            match load(path) {
                Ok(loading) => self.loading = Some(loading),
                Err(error) => self.error = Some(error),
            }
            return;
        }
        let mut data = Vec::new();
        let read = open(path).and_then(|f| f.take(MAX_LIST as u64).read_to_end(&mut data).map_err(|e| e.to_string()));
        let text = String::from_utf8_lossy(&data);
        match read {
            Err(error) => self.error = Some(error),
            Ok(_) if playlist::is_hls(&text) => self.error = Some("HLS can only be played from an address".into()),
            Ok(_) => self.channels(playlist::parse(&text, Path::new(path).parent())),
        }
    }

    fn channels(&mut self, channels: Vec<Channel>) {
        if channels.is_empty() {
            self.error = Some("There are no channels in the list".into());
        } else {
            self.error = None;
            self.ui.set_channels(channels);
        }
    }

    fn loaded(&mut self) {
        let Some(Ok(answer)) = self.loading.as_ref().map(|l| l.answer.try_recv()) else { return };
        let address = self.loading.take().map(|l| l.address.clone()).unwrap_or_default();
        match answer {
            Err(error) => self.error = Some(error),
            Ok(text) if playlist::is_hls(&text) => {
                let name = playlist::title(&address);
                self.play(&Channel { name, address, ..Channel::default() });
            }
            Ok(text) => self.channels(playlist::parse(&text, None)),
        }
    }

    fn stop(&mut self) {
        self.player = None;
        self.format = None;
        self.window.blank();
    }

    fn play(&mut self, channel: &Channel) {
        self.error = self.start(channel).err();
    }

    fn start(&mut self, channel: &Channel) -> Result<(), String> {
        self.loading = None;
        (self.format, self.title) = (None, channel.name.clone());
        self.live = is_address(&channel.address);
        let source = source(&channel.address, channel.agent.as_deref())?;
        match &self.player {
            Some(player) => player.change(source),
            None => {
                let (card, device) = (self.card, self.device.clone());
                let player = Player::new(Box::new(move || card(&device)));
                player.use_card(self.hwdec.clone());
                player.set_volume(if self.muted { 0.0 } else { self.volume });
                player.change(source);
                self.player = Some(player);
            }
        }
        Ok(())
    }
}

fn is_video(codec: Codec) -> bool {
    use Codec::{Av1, H264, Hevc, Mpeg2Video, Mpeg4, Vp8, Vp9};
    matches!(codec, Mpeg2Video | H264 | Hevc | Mpeg4 | Vp8 | Vp9 | Av1)
}

fn is_sound(codec: Codec) -> bool {
    use Codec::{Aac, AacLatm, Ac3, Alac, Dts, Eac3, Flac, MpegAudio, Opus, Pcm, TrueHd, Vorbis};
    matches!(codec, MpegAudio | Aac | AacLatm | Ac3 | Eac3 | Dts | TrueHd | Opus | Vorbis | Flac | Alac | Pcm { .. })
}

/// The name people recognize.
fn name(codec: Codec) -> String {
    match codec {
        Codec::Mpeg2Video => "MPEG-2".into(),
        Codec::H264 => "H.264".into(),
        Codec::Hevc => "HEVC".into(),
        Codec::MpegAudio => "MP2/MP3".into(),
        Codec::Aac | Codec::AacLatm => "AAC".into(),
        Codec::Ac3 => "Dolby Digital".into(),
        Codec::Eac3 => "Dolby Digital Plus".into(),
        Codec::Pcm { .. } => "PCM".into(),
        other => format!("{other:?}").to_uppercase(),
    }
}
