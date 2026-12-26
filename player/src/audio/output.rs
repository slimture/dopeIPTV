//! Utgången som spelaren använder. Den väljer ljudkort, byter när användaren vill,
//! ger kortet så många kanaler som det har, och kommer tillbaka när ett kort som
//! försvann finns igen. Går inget kort att använda är det tyst, men i takt.
use super::mix::{self, Joint, Limiter, Settings};
use super::mp2::Format;
use super::passthrough::{Kind, Kinds, Line};
use super::silent::Silent;
use super::{Card, Sink};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Ett ljudkort som går att välja.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Device {
    /// Det som ges till `Wishes::device`.
    pub id: String,
    pub name: String,
    /// Noll när det inte är känt.
    pub channels: usize,
    /// Det som används när inget är valt.
    pub default: bool,
}

/// Alla ljudkort som datorn har, eller inget om systemet inte vill säga.
pub fn devices() -> Vec<Device> {
    super::system::devices()
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Channels {
    /// Så många som kortet säger att det har.
    #[default]
    Auto,
    Stereo,
    /// Flera kanaler även om kortet säger sig bara ha två.
    Surround,
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Wishes {
    /// Tomt eller `default` är systemets val.
    pub device: String,
    pub channels: Channels,
    pub loudness: bool,
    pub compression: Option<bool>,
    /// Det som en förstärkare ska få orört, om utgången klarar det.
    pub passthrough: Kinds,
}

#[derive(Default)]
struct Inner {
    wishes: Wishes,
    /// Ökar när önskemålen ändras.
    version: u64,
    trouble: Option<String>,
    /// Den senast öppnade. En äldre kan leva kvar en stund, och ska inte synas.
    latest: u64,
}

/// Styr en `Output` från en annan tråd.
#[derive(Default)]
pub struct Control(Mutex<Inner>);

impl Control {
    pub fn new(wishes: Wishes) -> Arc<Self> {
        Arc::new(Self(Mutex::new(Inner { wishes, ..Inner::default() })))
    }

    fn lock(&self) -> MutexGuard<'_, Inner> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn wishes(&self) -> Wishes {
        self.lock().wishes.clone()
    }

    /// Gäller genast, utan att det som spelas stannar.
    pub fn change(&self, change: impl FnOnce(&mut Wishes)) {
        let mut inner = self.lock();
        let before = inner.wishes.clone();
        change(&mut inner.wishes);
        if inner.wishes != before {
            inner.version += 1;
        }
    }

    /// Varför det önskade kortet inte används just nu.
    pub fn trouble(&self) -> Option<String> {
        self.lock().trouble.clone()
    }
}

const USUAL: &str = "default";
/// Så länge väntar vi innan ett kort som inte gick provas igen, och som mest.
const AGAIN: Duration = Duration::from_secs(2);
const SELDOM: Duration = Duration::from_secs(60);
/// Så länge får det sista höras när kortet byts.
const LAST: Duration = Duration::from_millis(700);

struct Playing {
    sink: Box<dyn Sink>,
    device: String,
    /// Så många kanaler kortet säger sig ha.
    most: usize,
    since: Instant,
    format: Option<Format>,
    /// Kortet är öppet för ljud som går orört fram, och `format` finns då inte.
    line: Option<Line>,
}

impl Playing {
    fn is_open(&self) -> bool {
        self.format.is_some() || self.line.is_some()
    }
}

type Make = Box<dyn Fn(&str) -> Box<dyn Sink>>;

pub struct Output {
    control: Arc<Control>,
    number: u64,
    make: Make,
    wishes: Wishes,
    version: u64,
    playing: Option<Playing>,
    /// Det som kommer hit.
    given: Option<Format>,
    paused: bool,
    /// När något bättre än det som spelas ska provas, och väntan till nästa gång.
    again: Option<Instant>,
    wait: Duration,
    joint: Joint,
    limiter: Limiter,
    /// Det som den valda utgången inte tog emot orört, och när det senast provades.
    refused: Kinds,
    tried: Instant,
    /// Nästa bit kommer efter tystnad.
    fresh: bool,
}

impl Output {
    /// Datorns ljudkort.
    pub fn new(control: Arc<Control>) -> Self {
        Self::with(control, |device| Box::new(Card::new(device)))
    }

    /// Med egna ljudkort, för tester.
    pub fn with(control: Arc<Control>, make: impl Fn(&str) -> Box<dyn Sink> + 'static) -> Self {
        let (wishes, version, number) = {
            let mut inner = control.lock();
            inner.latest += 1;
            inner.trouble = None;
            (inner.wishes.clone(), inner.version, inner.latest)
        };
        Self {
            control, number, make: Box::new(make), wishes, version, playing: None, given: None, paused: false, again: None, wait: AGAIN,
            joint: Joint::default(), limiter: Limiter::default(), refused: Kinds::default(), tried: Instant::now(), fresh: true,
        }
    }

    fn report(&self, trouble: Option<String>) {
        let mut inner = self.control.lock();
        if inner.latest == self.number {
            inner.trouble = trouble;
        }
    }

    fn wanted(&self) -> &str {
        if self.wishes.device.is_empty() { USUAL } else { &self.wishes.device }
    }

    /// Så många kanaler ska ljudet ha som mest till ett kort med så många.
    fn most(&self, has: usize) -> usize {
        match (self.wishes.channels, has) {
            (Channels::Stereo, _) => 2,
            (_, 8..) => 8,
            (Channels::Surround, _) | (_, 6..) => 6,
            _ => 2,
        }
    }

    /// Öppnar ett kort för det som kommer hit, med färre kanaler om det krävs.
    fn open(&self, device: &str) -> Result<Playing, String> {
        let mut sink = (self.make)(device);
        let most = sink.channels();
        let mut format = None;
        if let Some(given) = self.given {
            let channels = given.channels.min(self.most(most));
            let mut tries = vec![channels];
            tries.extend([6, 2].into_iter().filter(|&less| less < channels));
            let mut result = Ok(());
            for channels in tries {
                let wanted = Format { rate: given.rate, channels };
                result = sink.configure(wanted);
                if result.is_ok() {
                    format = Some(wanted);
                    break;
                }
            }
            result?;
        }
        if self.paused {
            sink.pause(true);
        }
        Ok(Playing { sink, device: device.into(), most, since: Instant::now(), format, line: None })
    }

    /// Det önskade kortet, annars det vanliga, annars inget. `not` gick nyss sönder.
    fn choose(&mut self, not: Option<(&str, String)>) {
        let wanted = self.wanted().to_owned();
        let mut errors: Vec<String> = not.iter().map(|n| n.1.clone()).collect();
        let mut found = None;
        for device in [&*wanted, USUAL].into_iter().take(if wanted == USUAL { 1 } else { 2 }) {
            if not.as_ref().is_some_and(|n| n.0 == device) {
                continue;
            }
            match self.open(device) {
                Ok(playing) => {
                    found = Some(playing);
                    break;
                }
                Err(error) => errors.push(error),
            }
        }
        let trouble = errors.into_iter().next();
        let playing = found.unwrap_or_else(|| {
            let mut sink = Box::new(Silent::new(1.0));
            let given = self.given.map(|g| Format { channels: g.channels.min(2), ..g });
            let _ = given.map(|given| sink.configure(given));
            sink.pause(self.paused);
            // Tomt namn: det är inget kort alls.
            Playing { sink, device: String::new(), most: 2, since: Instant::now(), format: given, line: None }
        });
        let fine = playing.device == wanted;
        let trouble = trouble.filter(|_| !fine).map(|error| match &*playing.device {
            "" => format!("Ljudkortet: {error}"),
            _ => format!("Den valda ljudutgången går inte att använda, det vanliga kortet spelar: {error}"),
        });
        self.again = None;
        if !fine {
            self.later();
        }
        self.report(trouble);
        self.playing = Some(playing);
        self.silence();
    }

    /// Det som kommer härnäst börjar från tystnad.
    fn silence(&mut self) {
        self.joint.clear();
        self.fresh = true;
    }

    /// Låter det gamla kortet sluta mjukt.
    fn fade(&mut self, old: &mut Playing) {
        if let Some(format) = old.format.filter(|_| !self.paused) {
            let _ = old.sink.write(&self.joint.tail(format.rate)); // Är det redan borta gör det inget.
        }
    }

    /// Prova det önskade kortet om en stund, och längre för varje gång.
    fn later(&mut self) {
        self.again = Some(Instant::now() + self.wait);
        self.wait = (2 * self.wait).min(SELDOM);
    }

    /// Spelar klart och släpper det gamla kortet.
    fn finish(&self, mut old: Playing) {
        if self.paused {
            return;
        }
        let since = Instant::now();
        while old.is_open() && old.sink.delay() > 0.0 && since.elapsed() < LAST {
            std::thread::sleep(Duration::from_millis(3));
        }
    }

    /// Nya önskemål, eller dags att prova det önskade kortet igen.
    fn follow(&mut self) {
        let (wishes, version) = {
            let inner = self.control.lock();
            if inner.version == self.version { (None, self.version) } else { (Some(inner.wishes.clone()), inner.version) }
        };
        if let Some(wishes) = wishes {
            self.version = version;
            let same = wishes.device == self.wishes.device;
            if !same || wishes.passthrough != self.wishes.passthrough {
                self.refused = Kinds::default();
            }
            self.wishes = wishes;
            let Some(playing) = &self.playing else { return };
            // Fler kanaler kommer som ett nytt format, men för många måste bort nu.
            if same && playing.format.is_none_or(|f| f.channels <= self.most(playing.most)) {
                return;
            }
            self.wait = AGAIN;
            let Some(mut old) = self.playing.take() else { return };
            self.fade(&mut old);
            // Ett annat kort öppnas först, så att uppehållet blir kort. Samma
            // kort kan behöva bli ledigt.
            if same {
                self.finish(old);
                self.choose(None);
            } else {
                self.choose(None);
                self.finish(old);
            }
        } else if self.again.is_some_and(|at| at <= Instant::now()) && !self.paused {
            self.again = None;
            let wanted = self.wanted().to_owned();
            // Är det tyst duger det vanliga kortet också.
            let silent = self.playing.as_ref().is_none_or(|p| p.device.is_empty());
            let found = self.open(&wanted).or_else(|e| if silent && wanted != USUAL { self.open(USUAL) } else { Err(e) });
            let Ok(new) = found else {
                return self.later();
            };
            if new.device == wanted {
                self.report(None);
                self.refused = Kinds::default();
            } else {
                self.later();
            }
            if let Some(mut old) = self.playing.replace(new) {
                self.fade(&mut old);
                self.finish(old);
            }
            self.silence();
        }
    }

    /// Kortet tog inte emot.
    fn lost(&mut self, error: String) {
        let Some(old) = self.playing.take() else { return };
        if old.since.elapsed() > SELDOM {
            self.wait = AGAIN;
        }
        self.choose(Some((&old.device, error)));
    }

    /// Den valda utgången tar inte emot det orört.
    fn refuse(&mut self, line: Line) {
        (self.refused, self.tried) = (self.refused.with(line.kind), Instant::now());
        if line.kind == Kind::Dts {
            // Den som inte kan kärnan kan inte resten heller.
            self.refused = self.refused.with(Kind::DtsHd);
        }
    }

    fn send(&mut self, given: Format, samples: &[f32]) -> Result<(), String> {
        let Some(Playing { sink, format: Some(format), .. }) = &mut self.playing else { return Ok(()) };
        let mut pcm = mix::fit(given.channels, format.channels, self.wishes.loudness, samples);
        self.joint.run(format.channels, format.rate, std::mem::take(&mut self.fresh), &mut pcm);
        self.limiter.run(format.channels, &mut pcm);
        sink.write(&pcm)
    }
}

impl Drop for Output {
    fn drop(&mut self) {
        self.report(None);
    }
}

impl Sink for Output {
    fn configure(&mut self, format: Format) -> Result<(), String> {
        self.given = Some(format);
        // Färre kanaler går bra i samma kort, så att det inte blir ett avbrott vid
        // varje reklam i stereo.
        let enough = |p: &Playing| p.format.is_some_and(|f| f.rate == format.rate && f.channels >= format.channels.min(self.most(p.most)));
        if self.playing.as_ref().is_some_and(enough) {
            return Ok(());
        }
        if let Some(mut old) = self.playing.take() {
            self.fade(&mut old);
            self.finish(old);
        }
        self.choose(None);
        Ok(())
    }

    fn write(&mut self, samples: &[f32]) -> Result<(), String> {
        self.follow();
        let Some(given) = self.given else { return Ok(()) };
        if let Err(error) = self.send(given, samples) {
            self.lost(error);
            self.send(given, samples)?;
        }
        Ok(())
    }

    fn pass(&mut self, line: Line) -> Result<(), String> {
        self.follow();
        let wanted = self.wanted().to_owned();
        if self.playing.as_ref().is_some_and(|p| p.device != wanted) {
            return Err("den valda ljudutgången går inte att använda".into());
        }
        // Kortet måste bli ledigt först.
        if let Some(mut old) = self.playing.take() {
            self.fade(&mut old);
            self.finish(old);
        }
        self.given = None;
        let mut sink = (self.make)(&wanted);
        let most = sink.channels();
        if let Err(error) = sink.pass(line) {
            self.refuse(line);
            return Err(error);
        }
        if self.paused {
            sink.pause(true);
        }
        self.report(None);
        self.playing = Some(Playing { sink, device: wanted, most, since: Instant::now(), format: None, line: Some(line) });
        self.silence();
        Ok(())
    }

    fn write_raw(&mut self, data: &[u8]) -> Result<(), String> {
        self.follow();
        let Some(Playing { sink, line: Some(line), .. }) = &mut self.playing else {
            return Err("ljudutgången är bytt".into());
        };
        let line = *line;
        sink.write_raw(data).inspect_err(|error| {
            self.refuse(line);
            self.lost(error.clone());
        })
    }

    fn delay(&mut self) -> f64 {
        self.playing.as_mut().map_or(0.0, |p| p.sink.delay())
    }

    fn underruns(&mut self) -> u64 {
        self.playing.as_mut().map_or(0, |p| p.sink.underruns())
    }

    fn pause(&mut self, paused: bool) {
        self.paused = paused;
        if let Some(playing) = &mut self.playing {
            playing.sink.pause(paused);
        }
    }

    fn flush(&mut self) {
        self.silence();
        if self.tried.elapsed() > SELDOM {
            self.refused = Kinds::default(); // Förstärkaren kan ha slagits på.
        }
        if let Some(playing) = &mut self.playing {
            playing.sink.flush();
            // En ny kanal: kortet kan ha bytts eller kopplats om.
            playing.most = playing.sink.channels();
        }
    }

    fn channels(&mut self) -> usize {
        self.follow();
        if self.playing.is_none() {
            self.choose(None);
        }
        let has = self.playing.as_ref().map_or(2, |p| p.most);
        self.most(has)
    }

    fn settings(&mut self) -> Settings {
        let channels = self.channels();
        // Tills den valda utgången är tillbaka går allt som vanligt ljud.
        let there = self.playing.as_ref().is_some_and(|p| p.device == self.wanted());
        let passthrough = if there { self.wishes.passthrough.without(self.refused) } else { Kinds::default() };
        Settings { channels, loudness: self.wishes.loudness, compression: self.wishes.compression, passthrough }
    }
}
