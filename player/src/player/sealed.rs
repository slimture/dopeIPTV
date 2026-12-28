//! Bild och ljud som bara systemet kan låsa upp (Widevine på Android). Systemets avkodare får
//! proven som de är. Bilden ligger kvar i kretsen tills den ska synas, och ritas då rakt i ett
//! fönster, så ingen annan kan läsa den. Ljudet kommer tillbaka och går samma väg som annars.
use super::fields::Shot;
use super::{Arrival, Event, Format, HIDDEN, SECOND, Shared, State, show};
use crate::demux::{Lock, Packet};
use crate::net::Cause;
use crate::protect::Vault;
use crate::protect::widevine::form::{self, Form};
use crate::protect::widevine::line::{self, Fault, Line, Sample, Wake};
use crate::protect::widevine::stage::Want;
use crate::protect::widevine::{Seal, Session, Stage};
use crate::video::card::Route;
use crate::video::{self, Card, Colour, Memory, Picture, Pixels, VideoFormat, View};
use std::any::Any;
use std::sync::Arc;
use std::time::{Duration, Instant};

/// Varför det inte går att spela in, ta bilder av eller ändra.
pub const SEALED: &str = "bilden är kopieringsskyddad: den går bara att visa";
const NAP: Duration = Duration::from_millis(50);
/// Så ofta får avkodaren göras om, och så ofta får licensen gå förlorad.
const AGAIN: usize = 3;
const WITHIN: Duration = Duration::from_secs(60);
/// Så många paket utan nyckelbild hoppar vi över. Kommer ingen är märkningen fel.
const KEYLESS: usize = 250;
/// Så många paket i rad får vara låsta så att de inte går att läsa.
const BROKEN: usize = 10;

/// Det går inte, och därför.
pub(super) struct Halt {
    pub text: String,
    pub cause: Cause,
}

/// En bild som ligger i kretsen. Den har inga punkter att läsa.
struct Window(line::Shot);

impl Memory for Window {
    fn plane(&self, _: usize) -> View<'_> {
        View { samples: video::Samples::U8(&[]), stride: 0, width: 0, height: 0 }
    }
}

impl Card for Window {
    fn any(&self) -> &dyn Any {
        self
    }

    fn spare(&self) -> usize {
        line::SHOTS - 1
    }

    fn present(&self) {
        self.0.show();
    }

    fn is_sealed(&self) -> bool {
        true
    }
}

/// En av systemets avkodare, som görs om när den, fönstret eller licensen försvinner.
struct Source {
    form: Form,
    stage: Option<Stage>,
    /// Fönstret behövs också medan avkodaren byts.
    _want: Option<Want>,
    wake: Wake,
    line: Option<Line>,
    again: Vec<Instant>,
    lost: Option<Instant>,
}

impl Source {
    fn new(form: Form, stage: Option<Stage>, wake: Wake) -> Self {
        Self { form, _want: stage.as_ref().map(Stage::want), stage, wake, line: None, again: Vec::new(), lost: None }
    }

    /// Sessionen som har nyckeln, eller inget medan den är på väg.
    fn session(seal: &Seal, what: (&str, &str)) -> Result<Option<Arc<Session>>, Halt> {
        // Systemet kan ha tagit den utan att någon avkodare har märkt det.
        if let Some(lost) = seal.vault.session(&seal.id).filter(|s| s.is_lost()) {
            seal.vault.lose(&lost);
        }
        // I den här ordningen: svaret kan komma mellan frågorna.
        let coming = seal.vault.is_wanted(&seal.id);
        match seal.vault.session(&seal.id).filter(|s| !s.is_lost()) {
            None if coming => Ok(None),
            None => Err(Halt { text: seal.vault.why(what.0, what.1, false), cause: seal.vault.cause() }),
            session => Ok(session),
        }
    }

    /// Ser efter om något har gått sönder. Sant när avkodaren är borta och en ny behövs.
    fn check(&mut self, vault: &Vault) -> Result<bool, Halt> {
        let Some(line) = &self.line else { return Ok(true) };
        let halt = |text: String| Halt { text, cause: Cause::Key };
        match line.fault() {
            None => return Ok(false),
            Some(Fault::Window) => {}
            Some(Fault::Again) => {
                self.again.retain(|at| at.elapsed() < WITHIN);
                self.again.push(Instant::now());
                if self.again.len() > AGAIN {
                    return Err(halt("systemets avkodare slutar gång på gång".into()));
                }
            }
            Some(Fault::Lost) => {
                if self.lost.replace(Instant::now()).is_some_and(|at| at.elapsed() < WITHIN) {
                    return Err(halt("systemet säger att licensen inte gäller".into()));
                }
                vault.lose(&line.session);
            }
            Some(Fault::Final(text)) => return Err(halt(text)),
        }
        self.line = None;
        Ok(true)
    }

    fn begin(&mut self, session: Arc<Session>) {
        let ndk = session.module().ndk().clone();
        self.line = Some(Line::new(&ndk, self.form.clone(), session, self.stage.clone(), self.wake.clone()));
    }

    /// Provet så som avkodaren vill ha det. Inget när det är trasigt.
    fn sample(&self, packet: &mut Packet, seal: &Seal, time: Option<u64>, tag: Option<u64>) -> Option<Sample> {
        let (data, parts) = form::sample(std::mem::take(&mut packet.data), &seal.parts, self.form.nal)?;
        Some(Sample { data, parts, id: seal.id, iv: seal.iv, chained: seal.chained, pattern: seal.pattern, time, tag })
    }
}

/// Varför `play` slutade.
#[derive(PartialEq, Eq)]
pub(super) enum Over {
    /// Allt är visat.
    Finished,
    /// Nästa paket är inte låst så här, eller någon spolade.
    Other,
}

/// Bilden.
#[derive(Default)]
pub(super) struct Film {
    source: Option<(Format, Source)>,
    epoch: u64,
    /// Så många paket har hoppats över i väntan på en nyckelbild. Inget när det inte behövs.
    keyless: Option<usize>,
    /// Avkodaren är nygjord eller tömd efter det som redan har visats.
    behind: bool,
    broken: usize,
    next: Option<i64>,
    /// Nästa bild är den första efter ett avbrott.
    begins: bool,
    /// Hur länge varje bild syns, i 90 kHz.
    length: u32,
}

enum Step {
    Collect,
    Give(Box<super::Timed<Packet>>),
    /// Avkodaren ska tömmas, för det som kommer hänger inte ihop med det förra. Sant när samma
    /// kan fortsätta efteråt.
    Drain(bool),
    End,
    Leave,
}

impl Film {
    /// Bilden är inte låst längre. Bilder som väntar på sin tur visas ändå.
    pub fn close(&mut self) {
        if self.source.is_some() {
            *self = Self::default();
        }
    }

    /// Spelar det låsta tills det tar slut eller blir något annat.
    pub fn play(&mut self, shared: &Arc<Shared>, epoch: u64, arrival: &mut Arrival) -> Over {
        if self.epoch != epoch {
            (self.epoch, self.next, self.broken, self.begins, self.behind) = (epoch, None, 0, false, false);
            self.keyless = Some(0);
            if let Some(line) = self.source.as_ref().and_then(|s| s.1.line.as_ref()) {
                line.flush();
            }
        }
        if let Some(line) = self.source.as_ref().and_then(|s| s.1.line.as_ref()).filter(|l| l.has_ended()) {
            line.flush();
            self.keyless = Some(0);
        }
        let (mut draining, mut ending) = (None, false);
        loop {
            match self.run(shared, epoch, arrival, &mut draining, &mut ending) {
                Ok(Some(over)) => return over,
                Ok(None) => {}
                Err(halt) => {
                    self.source = None;
                    let mut state = shared.lock();
                    if state.epoch == epoch {
                        let text = if halt.text.starts_with("bilden") { halt.text } else { format!("bilden går inte att visa: {}", halt.text) };
                        state.without_picture(text, halt.cause);
                        state.give_up(); // Ljudet ensamt är inte det som någon valde att se.
                    }
                    drop(state);
                    shared.wake();
                    shared.changed.notify_all();
                    return Over::Other;
                }
            }
        }
    }

    fn run(&mut self, shared: &Arc<Shared>, epoch: u64, arrival: &mut Arrival, draining: &mut Option<bool>, ending: &mut bool) -> Result<Option<Over>, Halt> {
        if !self.collect(shared, epoch, arrival) {
            return Ok(Some(Over::Other));
        }
        let ended = self.source.as_ref().and_then(|s| s.1.line.as_ref()).is_none_or(Line::has_ended);
        if *ending && ended {
            return Ok(Some(Over::Finished));
        }
        if ended && let Some(same) = draining.take() {
            (self.keyless, self.next, self.begins) = (Some(0), None, true);
            if let Some((_, source)) = &mut self.source {
                // Bilderna som ligger kvar i den gamla visas i tur och ordning ändå.
                source.line = source.line.take().filter(|_| same);
                source.line.iter().for_each(Line::flush);
            }
        }
        match self.step(shared, epoch, draining.is_some(), *ending)? {
            Step::Collect => {}
            Step::Leave => return Ok(Some(Over::Other)),
            Step::Give(packet) => self.give(*packet)?,
            step @ (Step::Drain(_) | Step::End) => {
                (*draining, *ending) = if let Step::Drain(same) = step { (Some(same), false) } else { (None, true) };
                if let Some(line) = self.source.as_ref().and_then(|s| s.1.line.as_ref()) {
                    line.finish();
                }
            }
        }
        Ok(None)
    }

    /// Väntar på något att göra.
    fn step(&mut self, shared: &Arc<Shared>, epoch: u64, draining: bool, ending: bool) -> Result<Step, Halt> {
        let mut state = shared.lock();
        loop {
            if state.quit || state.epoch != epoch {
                return Ok(Step::Leave);
            }
            let line = self.source.as_ref().and_then(|s| s.1.line.as_ref());
            if line.is_some_and(|l| l.is_ready() || l.has_ended() && (draining || ending)) {
                return Ok(Step::Collect);
            }
            if let Some((_, source)) = &mut self.source && source.line.is_some() {
                let vault = state.vault.clone();
                if source.check(&vault)? {
                    shared.changed.notify_all(); // Den som läser kan behöva hämta en ny licens.
                    (self.keyless, self.behind) = (Some(0), true);
                    return Ok(Step::Collect);
                }
            }
            if draining || ending {
                state = shared.wait_for(state, NAP);
                continue;
            }
            let Some(front) = state.video.front_mut() else {
                if state.read {
                    return Ok(Step::End);
                }
                state = shared.wait_for(state, NAP);
                continue;
            };
            let running = self.source.as_ref().is_some_and(|s| s.1.line.is_some());
            let Some(seal) = front.item.seal.clone().filter(|_| front.item.lock != Lock::Shut) else {
                return Ok(if running { Step::Drain(false) } else { Step::Leave });
            };
            if std::mem::take(&mut front.fresh) && running {
                return Ok(Step::Drain(true));
            }
            let format = front.format.clone();
            let id = front.item.track;
            let same = self.source.as_ref().is_some_and(|s| Some(&s.0) == format.as_ref());
            if !same {
                if running {
                    return Ok(Step::Drain(false));
                }
                let Some(format) = format else { return Ok(Step::Leave) };
                let info = state.tracks.iter().find(|t| t.id == id).and_then(|t| t.video);
                let form = form::video(format.0, &format.1, info).map_err(|text| Halt { text: format!("bilden går inte att visa: {text}"), cause: Cause::Format })?;
                let stage = shared.stage.lock().unwrap_or_else(|e| e.into_inner()).clone();
                self.source = Some((format, Source::new(form, Some(stage), waker(shared))));
                self.keyless.get_or_insert(0);
            }
            let Some((_, source)) = &mut self.source else { return Ok(Step::Leave) };
            let Some(session) = Source::session(&seal, ("bilden", "krypterad"))? else {
                state = shared.wait_for(state, NAP);
                continue;
            };
            match &source.line {
                // En annan licens tar över. Det som är på gång ska synas först.
                Some(line) if !Arc::ptr_eq(&line.session, &session) => return Ok(Step::Drain(false)),
                Some(line) if line.is_full() => {
                    state = shared.wait_for(state, NAP);
                    continue;
                }
                Some(_) => {}
                None => {
                    let level = session.module().level().to_owned();
                    source.begin(session);
                    let why = format!("bilden är kopieringsskyddad (Widevine {level}) och avkodas av systemet, rakt till fönstret, så bildens inställningar gäller inte");
                    state.load.on_card = true;
                    state.journal.add(Event::Decoder(Route { card: Some("systemet".into()), why }), Instant::now());
                }
            }
            if std::mem::take(&mut self.behind) {
                state.leave_behind();
            }
            let Some(packet) = state.video.pop_front() else { continue };
            state.video_bytes -= packet.item.data.len();
            state.taken = packet.time.filter(|t| *t != HIDDEN as i64).max(state.taken);
            if let Some(skipped) = &mut self.keyless {
                if !packet.item.keyframe && *skipped < KEYLESS {
                    *skipped += 1;
                    shared.changed.notify_all();
                    continue;
                }
                self.keyless = None;
            }
            drop(state);
            shared.changed.notify_all();
            return Ok(Step::Give(Box::new(packet)));
        }
    }

    fn give(&mut self, mut packet: super::Timed<Packet>) -> Result<(), Halt> {
        let Some((_, source)) = &self.source else { return Ok(()) };
        let (Some(seal), Some(line)) = (packet.item.seal.take(), &source.line) else { return Ok(()) };
        let tag = packet.time.map(|t| t as u64);
        let time = tag.filter(|t| *t != HIDDEN);
        match source.sample(&mut packet.item, &seal, time, tag) {
            Some(sample) => {
                self.broken = 0;
                line.push(sample);
            }
            None => {
                self.broken += 1;
                if self.broken >= BROKEN {
                    return Err(Halt { text: "bilden är låst så att den inte går att dela upp".into(), cause: Cause::Format });
                }
            }
        }
        // Takten kan stå bara i filen.
        if let Some(length) = packet.item.duration.filter(|d| (1..=SECOND as u64).contains(d)) {
            self.length = length as u32;
        }
        Ok(())
    }

    /// Ställer de färdiga bilderna i kö. Falskt när de inte är önskade.
    fn collect(&mut self, shared: &Arc<Shared>, epoch: u64, arrival: &mut Arrival) -> bool {
        loop {
            let Some((format, source)) = &self.source else { return true };
            let Some(shot) = source.line.as_ref().and_then(Line::shot) else { return true };
            if shot.tag == Some(HIDDEN) {
                continue;
            }
            let Some(time) = shot.tag.map(|t| t as i64).or(self.next) else { continue };
            let length = if self.length == 0 { SECOND / 25 } else { i64::from(self.length) };
            self.next = Some(time + length);
            if std::mem::take(&mut self.begins) {
                shared.lock().begins = Some(time);
            }
            let picture = Picture {
                format: VideoFormat {
                    width: source.form.size.0,
                    height: source.form.size.1,
                    aspect: source.form.aspect,
                    rate: (SECOND as u32, length as u32),
                    colour: format.2.map_or_else(Colour::default, |c| Colour::new(c, 0)),
                    ..VideoFormat::default()
                },
                kind: video::Kind::P,
                pixels: Pixels::Card { owner: Arc::new(Window(shot)), at: (0, 0) },
                pts: Some(time as u64),
                progressive: true,
                top_first: true,
                repeat_first: false,
                damaged: false,
                dolby: None,
            };
            if !show(shared, epoch, arrival, &mut vec![Shot { time, length, picture: Arc::new(picture) }]) {
                return false;
            }
        }
    }
}

/// Väcker trådarna. Låset gör att väckningen inte går förlorad.
fn waker(shared: &Arc<Shared>) -> Wake {
    let waiting = Arc::downgrade(shared);
    Arc::new(move || {
        if let Some(shared) = waiting.upgrade() {
            drop(shared.lock());
            shared.changed.notify_all();
        }
    })
}

impl State {
    /// En ny avkodare börjar på den sista nyckelbilden som redan skulle ha synts, inte på det som
    /// är äldre.
    fn leave_behind(&mut self) {
        let Some(now) = self.clock.now(Instant::now()).map(|t| t as i64) else { return };
        let last = self.video.iter().rposition(|p| p.item.keyframe && p.time.is_some_and(|t| t != HIDDEN as i64 && t <= now));
        for _ in 0..last.unwrap_or(0) {
            let Some(old) = self.video.pop_front() else { break };
            self.video_bytes -= old.item.data.len();
        }
    }
}

/// Ljudet.
pub(super) struct Voice {
    source: Source,
    vault: Vault,
}

impl Voice {
    pub fn new(format: &Format, info: Option<crate::demux::AudioInfo>, vault: &Vault) -> Result<Self, String> {
        let form = form::audio(format.0, &format.1, info)?;
        // Ljudtråden frågar själv ofta nog.
        Ok(Self { source: Source::new(form, None, Arc::new(|| {})), vault: vault.clone() })
    }

    /// Går det att lämna nästa paket? Inte medan licensen är på väg eller byts.
    pub fn ready(&mut self, seal: &Seal) -> Result<bool, Halt> {
        if self.source.check(&self.vault)? {
            let Some(session) = Source::session(seal, ("ljudet", "krypterat"))? else { return Ok(false) };
            self.source.begin(session);
        }
        let Some(line) = &self.source.line else { return Ok(false) };
        if Source::session(seal, ("ljudet", "krypterat"))?.is_some_and(|s| !Arc::ptr_eq(&s, &line.session)) {
            line.finish();
            if line.has_ended() {
                self.source.line = None;
            }
            return Ok(false);
        }
        Ok(!line.is_full())
    }

    /// `at` är var i strömmen paketet börjar, och kommer tillbaka med ljudet.
    pub fn push(&mut self, packet: &Packet, seal: &Seal, time: Option<i64>, at: u64) {
        let time = time.and_then(|t| u64::try_from(t).ok());
        let sample = self.source.sample(&mut packet.clone(), seal, time, Some(at));
        if let (Some(line), Some(sample)) = (&self.source.line, sample) {
            line.push(sample);
        }
    }

    pub fn sound(&self) -> Option<line::Sound> {
        self.source.line.as_ref().and_then(Line::sound)
    }

    /// Inget mer kommer. Sant när allt är ute.
    pub fn finish(&mut self) -> bool {
        let Some(line) = &self.source.line else { return true };
        line.finish();
        line.has_ended() || line.fault().is_some()
    }

    /// Glömmer det som är på väg.
    pub fn flush(&self) {
        if let Some(line) = &self.source.line {
            line.flush();
        }
    }
}
