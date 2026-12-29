//! Ljudtråden. Den ställer klockan, så bilden följer ljudet.
use super::feed::{Feed, Gap, Stop};
use super::locked::Ear;
use super::pulse::{Event, SETTLE};
use super::sealed::{Halt, Voice};
use super::trim::Trim;
use super::{OpenSink, SECOND, Shared, Timed, ticks};
use crate::audio::decoder::{Decoder, Sound};
use crate::audio::effects::ramp;
use crate::audio::mix::Joint;
use crate::audio::mp2::Format;
use crate::audio::passthrough::{Burst, Kind, Kinds, Line, Packer, Unsuited};
use crate::audio::stretch::Stretch;
use crate::demux::{AudioInfo, Codec, Packet};
use crate::net::Cause;
use crate::protect::widevine::Seal;
use std::collections::VecDeque;
use std::sync::Arc;
use std::time::{Duration, Instant};

/// Mindre glapp än så märks inte och får vara.
const SLACK: i64 = SECOND / 50;
/// Större än så är ett hopp i strömmen, inte ett glapp.
const LEAP: i64 = SECOND;
/// Så mycket tystnad i taget, så att ett byte av ljud märks.
const PIECE: i64 = SECOND / 4;
/// Så mycket i taget i väntan på att få veta om bilden fattas på samma ställe.
const STEP: i64 = SECOND / 20;
/// Så länge är det tyst i väntan på att få veta om bilden fortsätter.
const UNSURE: i64 = 3 * SECOND / 2;
/// Så länge väntar ljudet på första bilden.
const PICTURE_PATIENCE: Duration = Duration::from_millis(1500);
/// Och så länge på en bild som hämtas efter ljudet.
const COMING_PATIENCE: Duration = Duration::from_secs(10);
/// Så länge till får det ta att fylla på efter ett stopp, från att data kommer.
const REFILL_PATIENCE: Duration = Duration::from_secs(1);
/// Så länge kan ljudet komma efter bilden i samma klump.
const ALONE_PATIENCE: Duration = Duration::from_millis(300);
/// Skiljer ljudet och bilden mer än så efter ett brott får ljudet vänta in
/// bilden, om det inte är så mycket att tiderna hör till olika saker.
const APART: i64 = SECOND / 10;
const MOST_APART: i64 = 6 * SECOND;

/// Så mycket som mest hämtas in under ett stopp när ljudet går orört.
const UNTOUCHED_REFILL: f64 = 2.0;

struct Out<'a> {
    shared: &'a Shared,
    feed: &'a Feed,
    /// Uppehåll som inte är sagda än, och när det senast sades något.
    gaps: Vec<Gap>,
    told: Option<Instant>,
    format: Option<Format>,
    /// Tiden för nästa prov.
    next: Option<i64>,
    paused: bool,
    epoch: u64,
    /// Inget är spelat än: ljud före starten kastas, hur mycket det än är.
    catching_up: bool,
    stretch: Stretch,
    speed: f64,
    joint: Joint,
    heard: Heard,
    /// Så mycket senare än bilden ska ljudet börja.
    late: i64,
    /// Så länge stod allt nyss still utan data, och hit i strömmen gäller det.
    waited: Option<(i64, i64)>,
    /// Nästa ram är den första i en låt, och börjar precis där den förra slutade.
    joining: bool,
    /// Så många gånger starkare blev det senaste, för att låtar ska låta lika starkt.
    even: Option<f32>,
    /// Det som kortet är öppet för, när ljudet går orört.
    line: Option<Line>,
    /// Det som senast sades om det, och för vilken kanal.
    way: Option<(u64, Kind, Option<String>)>,
    ear: Ear,
    /// Ljudet är i ett format som inte går.
    refused: bool,
}

/// Vägen från strömmen till kortet.
enum Way {
    Decode(Box<Decoder>),
    Pass(Packer),
}

/// Strömmen som spelas, från det att den börjar tills den är tömd.
struct Stream {
    codec: Codec,
    private: Arc<[u8]>,
    way: Way,
    /// Systemets avkodare, när bara den kan låsa upp ljudet. Då är `way` det som den lämnar.
    voice: Option<Voice>,
    /// Det senaste som gick orört.
    kind: Kind,
    /// Det som strömmen inte går att skicka som.
    unsuited: Kinds,
    fed: u64,
    /// Så många ramar blev hela och trasiga av det senaste paketet.
    good: usize,
    bad: usize,
    /// Tider som väntar på en ram, och från vilken byte de gäller.
    times: VecDeque<(u64, i64)>,
    expected: Option<i64>,
    trim: Trim,
}

impl Stream {
    fn new(codec: Codec, private: Arc<[u8]>) -> Result<Self, String> {
        let way = Way::Decode(Box::new(Decoder::new(codec, &private)?));
        Ok(Self { codec, private, way, voice: None, kind: Kind::Ac3, unsuited: Kinds::default(), fed: 0, good: 0, bad: 0, times: VecDeque::new(), expected: None, trim: Trim::default() })
    }

    fn sealed(format: &super::Format, info: Option<AudioInfo>, seal: &Seal) -> Result<Self, String> {
        Ok(Self {
            codec: format.0, private: format.1.clone(), way: Way::Decode(Box::new(Decoder::finished())), voice: Some(Voice::new(format, info, &seal.vault)?), kind: Kind::Ac3,
            unsuited: Kinds::default(), fed: 0, good: 0, bad: 0, times: VecDeque::new(), expected: None, trim: Trim::default(),
        })
    }

    fn push(&mut self, time: Option<i64>, packet: &Packet) {
        if packet.discontinuity {
            match &mut self.way {
                Way::Decode(decoder) => decoder.reset(),
                Way::Pass(packer) => packer.reset(),
            }
            self.voice.iter().for_each(Voice::flush);
            self.times.clear();
            self.expected = None;
        }
        self.times.extend(time.map(|time| (self.fed, time)));
        self.trim.push(self.fed, packet.trim_start, packet.trim_end);
        if let (Some(voice), Some(seal)) = (&mut self.voice, &packet.seal) {
            voice.push(packet, seal, time, self.fed);
            self.fed += packet.data.len() as u64;
            return;
        }
        self.fed += packet.data.len() as u64;
        match &mut self.way {
            Way::Decode(decoder) => decoder.push(&packet.data),
            Way::Pass(packer) => packer.push(&packet.data),
        }
    }

    /// Tiden för ramen som började vid en byte, och är så lång.
    fn time(&mut self, position: u64, length: i64) -> Option<i64> {
        while self.times.front().is_some_and(|t| t.0 <= position) {
            self.expected = self.times.pop_front().map(|t| t.1);
        }
        let time = self.expected?;
        self.expected = Some(time + length);
        Some(time)
    }

    /// Byter väg vid en byte. `rest` är det som är inmatat därifrån.
    fn turn(&mut self, allowed: Kinds, position: u64, rest: &[u8]) {
        let packer = if allowed.suits(self.codec) { Packer::new(self.codec, allowed) } else { None };
        self.way = match (packer, Decoder::new(self.codec, &self.private)) {
            (Some(packer), _) => Way::Pass(packer),
            (None, Ok(decoder)) => Way::Decode(Box::new(decoder)),
            (None, Err(_)) => return, // Det gick när strömmen började.
        };
        self.fed = rest.len() as u64;
        self.times.iter_mut().for_each(|t| t.0 = t.0.saturating_sub(position).min(self.fed));
        self.trim.turn(position, self.fed);
        match &mut self.way {
            Way::Decode(decoder) => decoder.push(rest),
            Way::Pass(packer) => packer.push(rest),
        }
    }
}

/// Vilken tid i strömmen som hörs, när ljudkortet har en del kvar att spela.
#[derive(Default)]
struct Heard {
    /// Sekunder lämnade till ljudkortet, dit de räcker i strömmen, och farten fram
    /// till dess.
    marks: VecDeque<(f64, f64, f64)>,
    written: f64,
}

impl Heard {
    /// Ljud från en tid till en annan är lämnat, och tar så många sekunder.
    fn wrote(&mut self, from: f64, to: f64, seconds: f64, speed: f64) {
        if self.marks.back().is_none_or(|last| (last.1 - from).abs() > 1.0) {
            self.marks.push_back((self.written, from, speed));
        }
        self.written += seconds;
        self.marks.push_back((self.written, to, speed));
    }

    /// Och så fort den går just där: en ny fart hörs inte genast.
    fn at(&mut self, delay: f64) -> Option<(f64, f64)> {
        let now = self.written - delay;
        while self.marks.get(1).is_some_and(|next| next.0 <= now) {
            self.marks.pop_front();
        }
        let first = *self.marks.front()?;
        let rate = match self.marks.get(1) {
            Some(next) if now > first.0 => (next.1 - first.1) / (next.0 - first.0),
            _ => ticks(1.0),
        };
        Some((first.1 + (now - first.0) * rate, self.marks.get(1).unwrap_or(&first).2))
    }
}

/// Spelaren stängs, eller någon spolade.
struct Interrupted;

/// Så ofta sägs det högst att ljudkortet blev utan.
const REPEAT: Duration = Duration::from_secs(5);

pub fn play(shared: &Shared, open: OpenSink) {
    let feed = Feed::new();
    std::thread::scope(|scope| {
        scope.spawn(|| feed.run(open, || shared.wanted(), &shared.scope));
        let _stop = Stop(&feed);
        decode(shared, &feed);
    });
}

fn decode(shared: &Shared, feed: &Feed) {
    let usual = Format { rate: 48_000, channels: 2 };
    let mut out = Out {
        shared, feed, gaps: Vec::new(), told: None, format: None, next: None, paused: false, epoch: 0, catching_up: true,
        stretch: Stretch::new(usual), speed: 1.0, joint: Joint::default(), heard: Heard::default(), late: 0, joining: false, even: None, line: None, way: None, ear: Ear::default(), refused: false, waited: None,
    };
    loop {
        let finished = out.play().is_ok();
        let mut state = shared.lock();
        if finished && state.sound_epoch == out.epoch {
            state.audio_done = !state.more_sound();
            if state.audio_done && state.paused {
                shared.wake();
            }
            out.feed.excuse();
            shared.changed.notify_all();
        }
        while !state.quit && state.sound_epoch == out.epoch && !state.more_sound() {
            state = shared.wait(state);
        }
        if state.quit {
            return;
        }
        if state.sound_epoch == out.epoch {
            state.audio_done = false;
            continue; // Nästa låt, som skarvas på det som är spelat.
        }
        out.epoch = state.sound_epoch;
        drop(state);
        out.next = None;
        out.catching_up = true;
        out.waited = None;
        out.stretch.clear();
        out.joint.clear();
        out.heard = Heard::default();
        (out.even, out.joining) = (None, false);
        out.feed.flush();
        shared.tape().clear();
    }
}

fn length(samples: usize, format: Format) -> i64 {
    (samples / format.channels) as i64 * SECOND / i64::from(format.rate)
}

/// Efter ett brott börjar ljudet ofta långt före den första hela bilden. Då
/// kastas det däremellan, för annars står bilden stilla en stund till.
/// Falskt när bilden inte är framme än.
fn meet(state: &mut super::State) -> bool {
    let apart = state.apart_by();
    let super::State { audio, audio_bytes, begins, video, .. } = state;
    let Some(from) = audio.front().and_then(|p| p.time) else { return true };
    if !audio.iter().any(|p| p.fresh) {
        return true;
    }
    if video.iter().any(|p| p.fresh) {
        return false;
    }
    let Some(picture) = begins.map(|time| time - apart).filter(|time| time + SECOND >= from) else { return false };
    if picture - from <= APART || picture - from > MOST_APART {
        return true;
    }
    while audio.get(1).and_then(|p| p.time).is_some_and(|time| time <= picture) {
        let Some(gone) = audio.pop_front() else { break };
        *audio_bytes -= gone.item.data.len();
        if let Some(first) = audio.front_mut() {
            first.fresh |= gone.fresh;
            first.item.discontinuity = true;
        }
    }
    true
}

/// Nästa bit, None när allt är läst, och fel när spelaren stängs.
fn next_packet(out: &mut Out) -> Result<Option<Timed<Packet>>, Interrupted> {
    let shared = out.shared;
    let mut state = shared.lock();
    // Det tog slut, och när det sedan kom något igen.
    let mut empty = false;
    let mut coming: Option<Instant> = None;
    // Bilden hopar sig utan ljud sedan dess.
    let mut alone: Option<Instant> = None;
    // Bilden går själv, och ljudet får hoppa in där den är.
    let mut left_behind = false;
    loop {
        if state.quit || state.sound_epoch != out.epoch {
            return Err(Interrupted);
        }
        state.alone = left_behind;
        if left_behind {
            state.drop_heard(Instant::now());
        }
        let mut reserve = state.pulse.refill(Instant::now());
        if state.untouched {
            // Farten går inte att ändra, så det som annars läggs på sakta tas i stoppet.
            reserve = reserve.max(state.distance.value().min(UNTOUCHED_REFILL));
        }
        let met = !empty || !state.has_video || state.video_done || meet(&mut state);
        let refill = ticks(reserve) as i64;
        let span = match (state.audio.front(), state.audio.back()) {
            (Some(a), Some(b)) => b.time.zip(a.time).map_or(refill, |(b, a)| b - a),
            _ => -1,
        };
        if empty && span >= 0 {
            coming.get_or_insert_with(Instant::now);
        }
        let waited = |since: Instant| since.elapsed() > REFILL_PATIENCE + Duration::from_secs_f64(reserve * if reserve > 4.0 { 1.5 } else { 1.0 });
        let settled = coming.is_some_and(|since| since.elapsed() >= SETTLE);
        // Går bilden själv och ljudet hör till senare finns reserven redan: det är tyst fram till dess.
        let later = left_behind && state.audio.front().and_then(|p| p.time).zip(state.clock.now(Instant::now())).is_some_and(|(time, now)| time as f64 - now > LEAP as f64);
        let ready = if empty { settled && met && span >= refill || later || coming.is_some_and(waited) } else { span >= 0 };
        if ready || state.read {
            state.alone = false;
            let mut packet = state.audio.pop_front();
            if let Some(packet) = &mut packet {
                state.audio_bytes -= packet.item.data.len();
                if left_behind && let Some(now) = state.clock.now(Instant::now()) {
                    packet.item.discontinuity = true;
                    (out.next, out.catching_up) = (Some(now as i64), true);
                }
            }
            if let Some(packet) = &packet {
                if empty && !left_behind && let Some((since, time)) = state.stalled.zip(packet.time) {
                    out.waited = Some((ticks(since.elapsed().as_secs_f64()) as i64, time + SECOND));
                }
                state.resume(span.max(0) as f64 / SECOND as f64, Instant::now());
            }
            drop(state);
            shared.changed.notify_all();
            return Ok(packet);
        }
        // Inget kvar att spela och inget att hämta: stå still tills det
        // kommer mer, om inte bilden hopar sig, då den får gå själv.
        if out.next.is_some() && !empty && !state.paused {
            drop(state);
            let left = out.feed.delay();
            state = shared.lock();
            if left > 0.0 && state.audio.is_empty() {
                state = shared.wait_for(state, Duration::from_secs_f64(left.min(0.02)));
                continue;
            }
            if state.audio.is_empty() && !state.read {
                left_behind = state.sound_missing();
                if !left_behind {
                    state.stall(Instant::now());
                }
                empty = true;
                out.feed.excuse();
            }
            continue;
        }
        // Har ljudet kommit väntar det bara på sin reserv, och bilden med det.
        if !empty || state.paused || !state.audio.is_empty() || !state.sound_missing() {
            alone = None;
        } else if alone.get_or_insert_with(Instant::now).elapsed() > ALONE_PATIENCE {
            let now = Instant::now();
            state.clock.go(now);
            let reserve = state.fronts[0].zip(state.clock.now(now)).map_or(0.0, |(front, now)| (front as f64 - now).max(0.0) / SECOND as f64);
            state.resume(reserve, now);
            left_behind = true;
        }
        state = shared.wait_for(state, Duration::from_millis(20));
    }
}

impl Out<'_> {
    /// Spelar allt som finns.
    fn play(&mut self) -> Result<(), Interrupted> {
        let mut stream: Option<Stream> = None;
        let mut playing: Option<super::Format> = None;
        self.ear.restart();
        self.refused = false;
        loop {
            let Some(packet) = next_packet(self)? else { break };
            if packet.begins || packet.format != playing && playing.is_some() {
                self.ear.restart();
            }
            let state = self.shared.lock();
            let next = state.audio.iter().map(|p| &p.item);
            if self.ear.is_shut(packet.format.as_ref().map(|f| f.0), &packet.item, next, state.locks.1.is_some() && packet.item.seal.is_none()) {
                drop(state);
                self.finish(&mut stream)?;
                playing = None;
                self.hush(&packet)?;
                continue;
            }
            drop(state);
            // Formatet kan bytas mitt i en sändning.
            if packet.begins || packet.format != playing || stream.as_ref().is_some_and(|s| s.trim.ends() && packet.item.trim_end == 0 || s.voice.is_some() != packet.item.seal.is_some()) {
                self.finish(&mut stream)?;
                self.joining |= packet.begins;
                let info = self.shared.lock().tracks.iter().find(|t| t.id == packet.item.track).and_then(|t| t.audio);
                stream = match packet.format.as_ref().map(|format| match &packet.item.seal {
                    Some(seal) => Stream::sealed(format, info, seal),
                    None => Stream::new(format.0, format.1.clone()),
                }) {
                    Some(Ok(stream)) => {
                        self.refused = false;
                        // Ett fel i spåret före gäller inte det nya.
                        let mut state = self.shared.lock();
                        if state.error.as_deref().is_some_and(|told| told.starts_with("Ljudet: ")) {
                            (state.error, state.cause) = (None, None);
                        }
                        drop(state);
                        Some(stream)
                    }
                    Some(Err(error)) => {
                        self.refused = true;
                        let mut state = self.shared.lock();
                        (state.error, state.cause) = (Some(format!("Ljudet: {error}")), Some(Cause::Format));
                        None
                    }
                    None => None,
                };
                playing = packet.format.clone();
            }
            if let (Some(sealed), Some(seal)) = (&mut stream, &packet.item.seal)
                && let Some(halt) = self.admit(sealed, seal)?
            {
                stream = None;
                self.refused = true;
                let mut state = self.shared.lock();
                // Samma licens gäller ofta bilden, och då är det den som ska nämnas.
                if state.error.is_none() {
                    (state.error, state.cause) = (Some(format!("Ljudet: {}", halt.text)), Some(halt.cause));
                }
            }
            if let Some(stream) = &mut stream {
                self.steer(stream);
                stream.push(packet.time, &packet.item);
                (stream.good, stream.bad) = (0, 0);
                while self.next_sound(stream, false)? {}
                if stream.voice.is_none() {
                    self.ear.hears(self.shared, &packet.item, (stream.good, stream.bad));
                }
            }
        }
        self.finish(&mut stream)?;
        self.drain()?;
        // Varken bild eller ljud: då är det här inget vanligt slut.
        let mut state = self.shared.lock();
        state.gave_up |= self.refused && !state.has_video;
        drop(state);
        // Det sista ska höras innan allt är slut.
        while self.feed.delay() > 0.0 && !self.shared.lock().more_sound() {
            self.hold()?;
            std::thread::sleep(Duration::from_millis(5));
        }
        Ok(())
    }

    /// Väntar tills systemets avkodare kan ta nästa paket, och spelar det som blir klart under
    /// tiden. Säger varför när det aldrig går.
    fn admit(&mut self, stream: &mut Stream, seal: &Seal) -> Result<Option<Halt>, Interrupted> {
        loop {
            self.steer(stream);
            while self.next_sound(stream, false)? {}
            match stream.voice.as_mut().map(|voice| voice.ready(seal)) {
                None | Some(Ok(true)) => return Ok(None),
                Some(Err(halt)) => return Ok(Some(halt)),
                Some(Ok(false)) => {}
            }
            self.shared.changed.notify_all(); // En ny licens kan behöva hämtas.
            self.hold()?;
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    /// Tystnad så länge som paketet skulle ha hörts, så att bilden går vidare.
    fn hush(&mut self, packet: &Timed<Packet>) -> Result<(), Interrupted> {
        self.ear.hush(self.shared);
        let Some(time) = packet.time else { return Ok(()) };
        let format = self.format.unwrap_or(Format { rate: 48_000, channels: 2 });
        let length = packet.item.duration.unwrap_or(0).min(SECOND as u64) * u64::from(format.rate) / SECOND as u64;
        self.frame(format, time, vec![0.0; length as usize * format.channels])
    }

    /// Det sista ur strömmen.
    fn finish(&mut self, stream: &mut Option<Stream>) -> Result<(), Interrupted> {
        let Some(mut stream) = stream.take() else { return Ok(()) };
        self.steer(&mut stream);
        while stream.voice.as_mut().is_some_and(|voice| !voice.finish()) {
            while self.next_sound(&mut stream, false)? {}
            self.hold()?;
            std::thread::sleep(Duration::from_millis(5));
        }
        while self.next_sound(&mut stream, true)? {}
        for (format, time, pcm) in stream.trim.finish() {
            self.frame(format, time, pcm)?;
        }
        Ok(())
    }

    /// Väljer om ljudet ska avkodas eller gå orört, som det är inställt just nu.
    fn steer(&mut self, stream: &mut Stream) {
        let settings = self.feed.settings();
        let normal = self.shared.lock().speed.0 == 1.0;
        // Orört ljud har bara en fart.
        let allowed = if normal && stream.voice.is_none() { settings.passthrough.without(stream.unsuited) } else { Kinds::default() };
        let passes = allowed.suits(stream.codec);
        self.shared.lock().untouched = passes;
        let position = match &mut stream.way {
            Way::Decode(decoder) => {
                decoder.set(settings);
                if !passes {
                    return;
                }
                // Det avkodaren har halvt färdigt blir en kort tystnad.
                stream.fed
            }
            Way::Pass(packer) => {
                packer.allowed = allowed;
                if passes {
                    return;
                }
                if !normal {
                    self.tell(stream.kind, Some("farten är ändrad".into()));
                }
                stream.fed.saturating_sub(packer.rest().len() as u64)
            }
        };
        let rest = if let Way::Pass(packer) = &stream.way { packer.rest() } else { Vec::new() };
        stream.turn(allowed, position, &rest);
        if let Way::Decode(decoder) = &mut stream.way {
            decoder.set(settings);
        }
    }

    /// Spelar nästa ram. Falskt när det behövs mer data.
    fn next_sound(&mut self, stream: &mut Stream, end: bool) -> Result<bool, Interrupted> {
        let packer = match &mut stream.way {
            Way::Pass(packer) => packer,
            Way::Decode(decoder) => {
                while let Some(sound) = stream.voice.as_ref().and_then(Voice::sound) {
                    decoder.ready(sound.tag.unwrap_or(stream.fed), Format { rate: sound.rate, channels: sound.channels }, sound.pcm);
                }
                let before = decoder.damaged();
                let Some(sound) = decoder.next_frame(end) else { return Ok(false) };
                if sound.is_ok() && decoder.damaged() == before { stream.good += 1 } else { stream.bad += 1 }
                match sound {
                    Ok(Sound { format, position, mut pcm }) => {
                        stream.trim.start(position, format, &mut pcm);
                        let time = stream.time(position, length(pcm.len(), format));
                        if let Some(time) = time.filter(|_| !pcm.is_empty()) {
                            for (format, time, pcm) in stream.trim.hold((format, time, pcm)) {
                                self.frame(format, time, pcm)?;
                            }
                        }
                    }
                    Err(error) => {
                        self.shared.lock().error = Some(format!("Ljudet: {error}"));
                        stream.expected = None;
                    }
                }
                return Ok(true);
            }
        };
        let Some(burst) = packer.next_burst(end) else { return Ok(false) };
        let (position, rest) = match burst {
            Ok(burst) => {
                stream.good += 1;
                stream.kind = burst.line.kind;
                match self.open(burst.line)? {
                    Ok(()) => {
                        self.tell(burst.line.kind, None);
                        let early = stream.trim.early(burst.position);
                        let length = ticks(burst.line.seconds(burst.data.len())) as i64;
                        if let Some(time) = stream.time(burst.position, length - early) {
                            self.burst(time - early, &burst)?;
                        }
                        return Ok(true);
                    }
                    Err(why) => self.tell(burst.line.kind, Some(why)),
                }
                (burst.position, [burst.raw, packer.rest()].concat())
            }
            Err(Unsuited) => {
                stream.unsuited = packer.allowed;
                self.tell(stream.kind, Some("strömmen har något som inte ryms på ledningen".into()));
                (packer.from(), packer.rest())
            }
        };
        // Samma ljud en gång till, på det sätt som är kvar.
        let left = self.feed.settings().passthrough.without(stream.unsuited);
        stream.turn(left, position, &rest);
        self.steer(stream);
        Ok(true)
    }

    /// Ser till att kortet är öppet för ljudet orört, eller säger varför det inte går.
    fn open(&mut self, line: Line) -> Result<Result<(), String>, Interrupted> {
        if self.line == Some(line) && self.feed.takes(line) {
            return Ok(Ok(()));
        }
        self.drain()?;
        (self.format, self.line) = (None, None);
        self.feed.ask(line);
        let answer = loop {
            if let Some(answer) = self.feed.answer(line) {
                break answer;
            }
            self.hold()?;
        };
        self.line = answer.is_ok().then_some(line);
        self.joint.clear();
        Ok(answer)
    }

    /// Skriver i loggen hur ljudet går fram, en gång för varje kanal.
    fn tell(&mut self, kind: Kind, why: Option<String>) {
        let mut state = self.shared.lock();
        let news = (state.input, kind, why);
        if self.way.as_ref() != Some(&news) {
            state.journal.add(Event::Passthrough { kind, why: news.2.clone() }, Instant::now());
            self.way = Some(news);
        }
    }

    /// Som `frame`, för ett varv som går orört. Det går inte att dela, tona eller sträcka ut.
    fn burst(&mut self, time: i64, burst: &Burst) -> Result<(), Interrupted> {
        self.join(time);
        let line = burst.line;
        let Some(next) = self.reach(Some(line), time)? else { return Ok(()) };
        let gap = time - next;
        if gap > SLACK && (gap <= LEAP || self.catching_up && gap <= LEAP + self.late) {
            self.silence(Some(line), next, gap)?;
        } else if gap < -SLACK && (gap >= -LEAP || self.catching_up) {
            self.next.get_or_insert(next);
            return Ok(());
        }
        self.write_raw(line, time, &burst.data)
    }

    /// Hit är ljudet framme när det som börjar vid `time` ska spelas. Är det långt dit är det
    /// tyst så länge bilden går vidare, och resten är ett hopp för båda. Inget när
    /// ljudet inte behövs längre.
    fn reach(&mut self, line: Option<Line>, time: i64) -> Result<Option<i64>, Interrupted> {
        let mut next = match self.next {
            Some(next) => self.repay(line, next, time)?,
            None => self.start(time)?,
        };
        let mut unsure = 0;
        while time - next > LEAP {
            let state = self.shared.lock();
            if state.quit || state.sound_epoch != self.epoch {
                return Err(Interrupted);
            }
            // Någon har bytt till ett ljud som finns redan här.
            if state.audio.front().and_then(|p| p.time).is_some_and(|t| t < time - LEAP) {
                return Ok(None);
            }
            let (to, over) = state.picture_reaches(next);
            drop(state);
            let length = if to > next || time - to <= LEAP {
                unsure = 0;
                if time - to <= LEAP { PIECE } else { PIECE.min(to - next) }
            } else if over || unsure >= UNSURE {
                break;
            } else {
                unsure += PIECE;
                PIECE
            };
            self.silence(line, next, length)?;
            next = self.next.unwrap_or(next + length);
        }
        Ok(Some(next))
    }

    /// Fattas ett stycke av sändningen för att det försvann på vägen har vi redan stått still så
    /// länge. Då hoppas det över, annars står bilden still en gång till och kanalen hamnar efter.
    fn repay(&mut self, line: Option<Line>, mut next: i64, time: i64) -> Result<i64, Interrupted> {
        let Some((waited, until)) = self.waited else { return Ok(next) };
        if time - next <= SLACK {
            self.waited = self.waited.filter(|_| time < until);
            return Ok(next);
        }
        self.waited = None;
        while next < until && time - next > SLACK {
            let hole = self.shared.lock().picture_hole(next, time);
            let from = hole.map_or(next + STEP, |hole| hole.0).clamp(next, time);
            // Bilden som finns före stycket ska synas. Kommer den efter ljudet vet vi inte än var
            // stycket är.
            if from > next {
                self.silence(line, next, from - next)?;
                next = from;
            }
            if let Some((_, to)) = hole {
                return Ok(next + (to.min(time) - next).clamp(0, waited));
            }
        }
        Ok(next)
    }

    /// Så lång tystnad, till kortet som det är öppet.
    fn silence(&mut self, line: Option<Line>, from: i64, length: i64) -> Result<(), Interrupted> {
        if let Some(line) = line {
            let frames = (length * i64::from(line.format.rate) / SECOND).max(1) as usize;
            return self.write_raw(line, from, &vec![0; frames * line.frame()]);
        }
        let Some(format) = self.format else { return Ok(()) };
        let mut hush = vec![0.0; (length * i64::from(format.rate) / SECOND).max(1) as usize * format.channels];
        self.joint.run(format.channels, format.rate, true, &mut hush);
        self.write(format, from, &hush)
    }

    fn write_raw(&mut self, line: Line, time: i64, data: &[u8]) -> Result<(), Interrupted> {
        let mut at = time as f64;
        for part in data.chunks(line.frame() * line.format.rate as usize / 40) {
            self.hold()?;
            let seconds = line.seconds(part.len());
            self.feed.write_raw(line, part);
            (self.speed, self.even) = (1.0, None);
            self.sent(at, at + ticks(seconds), seconds);
            at += ticks(seconds);
        }
        self.next = Some(at as i64);
        self.catching_up = false;
        Ok(())
    }

    /// Skarvar en ny låt på den förra, om det är en som börjar nu.
    fn join(&mut self, time: i64) {
        if std::mem::take(&mut self.joining) && self.next.is_some() {
            self.next = Some(time);
        }
    }

    /// Spelar en ram på rätt plats i tiden.
    fn frame(&mut self, format: Format, time: i64, mut pcm: Vec<f32>) -> Result<(), Interrupted> {
        if self.format != Some(format) {
            self.drain()?;
            self.format = Some(format);
            self.stretch = Stretch::new(format);
        }
        self.join(time);
        let before = self.next;
        let Some(next) = self.reach(None, time)? else { return Ok(()) };
        let gap = time - next;
        let samples = |time: i64| (time * i64::from(format.rate) / SECOND) as usize * format.channels;
        let mut skip = 0;
        // Tystnad och det som hoppas över skarvas mjukt.
        let mut cut = before != Some(next);
        if gap > SLACK && (gap <= LEAP || self.catching_up && gap <= LEAP + self.late) {
            self.silence(None, next, gap)?;
            cut = true;
        } else if gap < -SLACK && (gap >= -LEAP || self.catching_up) {
            skip = samples(-gap);
            if skip >= pcm.len() {
                self.next.get_or_insert(next);
                return Ok(());
            }
            cut = true;
        }
        self.joint.run(format.channels, format.rate, cut, &mut pcm[skip..]);
        self.write(format, time + length(skip, format), &pcm[skip..])
    }

    /// Var ljudet börjar: vid första bilden, om den kommer i tid.
    fn start(&mut self, time: i64) -> Result<i64, Interrupted> {
        let since = Instant::now();
        let mut holding = None;
        let mut state = self.shared.lock();
        loop {
            if state.quit || state.sound_epoch != self.epoch {
                return Err(Interrupted);
            }
            // Så länge det finns bild att avkoda kan den första vara på väg.
            let waiting = state.has_video
                && !state.video_done
                && (since.elapsed() < PICTURE_PATIENCE || state.from.is_some() && !state.video.is_empty());
            let coming = state.awaits_picture && !state.read && since.elapsed() < COMING_PATIENCE;
            if state.origin.is_some() || !waiting && !coming {
                let from = state.origin.or(state.from).unwrap_or(time);
                // Bilden kan ha gått en bit själv, om ljudet börjar sent.
                let now = state.clock.now(Instant::now()).map(|now| now as i64).filter(|now| state.has_video && *now < time);
                let from = now.map_or(from, |now| now.max(from));
                // Först en liten reserv. En snabb server har redan gett den.
                let begun = *holding.get_or_insert_with(Instant::now);
                let reserve = state.first_reserve();
                let here = state.fronts[1].is_none_or(|front| (front - from) as f64 >= ticks(reserve));
                if here || begun.elapsed().as_secs_f64() > reserve + 0.3 || state.sound_missing() {
                    self.late = state.apart_by().max(0);
                    return Ok(from);
                }
                state.silent_since = state.silent_since.map(|_| Instant::now());
            }
            state = self.shared.wait_for(state, Duration::from_millis(20));
        }
    }

    fn write(&mut self, format: Format, time: i64, samples: &[f32]) -> Result<(), Interrupted> {
        // I små bitar, så att paus och klocka hänger med.
        let mut at = time;
        for part in samples.chunks(1024 * format.channels) {
            self.hold()?;
            let mut played = Vec::with_capacity(part.len());
            let from = at as f64 - ticks(self.stretch.held());
            let state = self.shared.lock();
            self.speed = state.rate();
            let even = state.evenness(at);
            drop(state);
            self.stretch.set_speed(self.speed);
            let before = self.even.replace(even).unwrap_or(even);
            if (before, even) == (1.0, 1.0) {
                self.stretch.push(part, &mut played);
            } else {
                let mut part = part.to_vec();
                ramp(&mut part, format.channels, before, even);
                self.stretch.push(&part, &mut played);
            }
            at += length(part.len(), format);
            self.emit(format, &played, from, at as f64 - ticks(self.stretch.held()));
        }
        self.next = Some(time + length(samples.len(), format));
        self.catching_up = false;
        Ok(())
    }

    /// Det som tidssträckningen har kvar.
    fn drain(&mut self) -> Result<(), Interrupted> {
        let (Some(format), Some(next)) = (self.format, self.next) else { return Ok(()) };
        let (mut played, from) = (Vec::new(), next as f64 - ticks(self.stretch.held()));
        self.stretch.finish(&mut played);
        if !played.is_empty() {
            self.hold()?;
            self.emit(format, &played, from, next as f64);
        }
        Ok(())
    }

    /// Till ljudkortet. Ljudet är från en tid till en annan.
    fn emit(&mut self, format: Format, samples: &[f32], from: f64, to: f64) {
        self.line = None;
        self.feed.write(format, samples);
        self.shared.tape().put(format.rate, format.channels, samples, from, to);
        self.sent(from, to, (samples.len() / format.channels) as f64 / f64::from(format.rate));
    }

    /// Så många sekunder är lämnade, från en tid till en annan. Ställer klockan.
    fn sent(&mut self, from: f64, to: f64, seconds: f64) {
        self.heard.wrote(from, to, seconds, self.speed);
        let heard = if self.feed.started() { self.heard.at(self.feed.delay()) } else { None };
        let (error, gaps) = self.feed.news();
        self.gaps.extend(gaps);
        let mut state = self.shared.lock();
        if let Some(error) = error {
            state.error = Some(format!("Ljudet går inte att spela: {error}"));
        }
        if let Some(last) = self.gaps.last().filter(|_| self.told.is_none_or(|told| told.elapsed() > REPEAT)) {
            let stored = match (state.audio.front().and_then(|p| p.time), state.audio.back().and_then(|p| p.time)) {
                (Some(a), Some(b)) => (b - a).max(0) as f64 / SECOND as f64,
                _ => 0.0,
            };
            let length = self.gaps.iter().map(|g| g.length).sum();
            let event = Event::Silent { times: self.gaps.len(), length, ready: last.ready, stored, margin: last.margin };
            state.journal.add(event, Instant::now());
            self.gaps.clear();
            self.told = Some(Instant::now());
        }
        if !state.paused && state.sound_epoch == self.epoch && let Some((heard, rate)) = heard {
            let now = Instant::now();
            let before = state.time(now).filter(|_| !state.clock.is_stopped());
            state.clock.correct(heard, now);
            if state.leapt(before, now) {
                self.shared.changed.notify_all(); // Avkodaren får plats igen.
            }
            state.measured.heard(heard, now);
            state.clock.set_rate(rate, now);
            state.silent_since = None;
            state.cross(now);
        }
    }

    /// Står still så länge det är paus, eller redan finns nog med färdigt ljud.
    fn hold(&mut self) -> Result<(), Interrupted> {
        loop {
            let state = self.shared.lock();
            if state.quit || state.sound_epoch != self.epoch {
                return Err(Interrupted);
            }
            if state.paused != self.paused {
                self.paused = state.paused;
                self.feed.pause(self.paused);
            }
            if !self.paused {
                drop(state);
                if self.feed.has_room() {
                    return Ok(());
                }
                continue;
            }
            drop(self.shared.wait_for(state, Duration::from_millis(100)));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ljudet_moter_bilden_efter_ett_brott() {
        let state = |fresh: bool, begins: Option<i64>| {
            let audio = (0..100).map(|n| {
                let item = Packet { data: vec![0; 10], ..Packet::default() };
                Timed { time: Some(n * SECOND / 25), item, fresh: fresh && n == 0, begins: false, format: None }
            });
            super::super::State { audio: audio.collect(), audio_bytes: 1000, begins, ..Default::default() }
        };
        let left = |state: &super::super::State| (state.audio.len(), state.audio_bytes, state.audio.front().unwrap().time);
        // Inget brott: allt spelas, var bilden än är.
        let mut s = state(false, Some(2 * SECOND));
        assert!(meet(&mut s) && left(&s) == (100, 1000, Some(0)));
        // Den första hela bilden kommer två sekunder in, och då börjar ljudet där.
        let mut s = state(true, None);
        assert!(!meet(&mut s), "bilden är inte framme");
        s.begins = Some(2 * SECOND);
        assert!(meet(&mut s) && left(&s) == (50, 500, Some(2 * SECOND)));
        assert!(s.audio[0].fresh && s.audio[0].item.discontinuity);
        // Tider som inte hör ihop, och en bild som är framme från början.
        for begins in [SECOND / 25, 60 * SECOND] {
            let mut s = state(true, Some(begins));
            assert!(meet(&mut s) && left(&s) == (100, 1000, Some(0)));
        }
    }
}
