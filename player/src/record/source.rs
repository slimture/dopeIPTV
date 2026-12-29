//! Inspelning med en egen förbindelse, eller ur en fil.
use super::timeline::{SECOND, WRAP};
use super::{Done, Fail, Goal, Options, Recording, Tap};
use super::mux::{first_apart, sounds};
use crate::demux::{Codec, Demuxer, Lock, Packet, Track, auto::{Auto, PAIR, lane_of}, keys::Keys, scrambled, ts::TsDemuxer};
use crate::net::{Cause, Chunk, http::Trouble};
use crate::player::{Source, listed};
use std::collections::VecDeque;
use std::io::{Read, Seek, SeekFrom};
use std::time::{Duration, Instant};

/// Så mycket läses i var ände av en fil för att se hur lång den är.
const LOOK: u64 = 4 << 20;
/// Och så mycket sparas medan det inte är klart om det går att spola.
const HELD: usize = 64 << 20;

/// Så länge väntar vi på att en fil ska bli längre, om den inte har blivit det förut.
const FIRST: Duration = Duration::from_secs(4);
/// Och när den har det. Många skriver bitar på sex till tio sekunder åt gången.
const PATIENCE: Duration = Duration::from_secs(15);
/// Så ofta frågas servern, och så många gånger om filen aldrig har vuxit.
const ASK: Duration = Duration::from_secs(2);
const REFUSALS: usize = 2;
const NAP: Duration = Duration::from_millis(200);

/// Väntar på ett program som fortfarande skrivs.
#[derive(Default)]
struct Growing {
    grew: bool,
    /// Allt som finns är läst, sedan dess.
    rests: Option<Instant>,
    asked: Option<Instant>,
    refused: usize,
}

impl Growing {
    /// Allt är läst. Sant när det kan komma mer, och då har vi väntat en stund.
    fn waits(&mut self, input: &mut Source) -> bool {
        let rested = self.rests.get_or_insert_with(Instant::now).elapsed();
        if !self.grew && !input.is_fresh() || rested > if self.grew { PATIENCE } else { FIRST } {
            return false;
        }
        match input {
            Source::Net(feed) => {
                if feed.length().is_none() {
                    return false;
                }
                if self.asked.is_none_or(|asked| asked.elapsed() >= ASK) {
                    if feed.more() {
                        return true;
                    }
                    (self.asked, self.refused) = (Some(Instant::now()), self.refused + 1);
                    if !self.grew && self.refused >= REFUSALS {
                        return false;
                    }
                }
                feed.cancel().sleep(NAP).is_ok()
            }
            Source::File(_) => {
                std::thread::sleep(NAP);
                true
            }
            _ => false,
        }
    }

    /// Det kom data. Var det slut nyss har filen vuxit.
    fn came(&mut self) {
        self.grew |= self.rests.is_some();
        (self.rests, self.refused) = (None, 0);
    }
}

/// Den som får det som läses.
pub(crate) trait Listener {
    /// De här svarar falskt när det räcker.
    fn tracks(&mut self, tracks: &[Track]) -> bool;
    fn packet(&mut self, packet: Packet) -> bool;
    fn is_over(&self) -> bool;
    /// Finns det något här att ta emot?
    fn is_worth(&self, tracks: &[Track]) -> bool;
    /// Har något paket kommit?
    fn has_any(&self) -> bool {
        true
    }
    /// Förbindelsen bröts och är tillbaka, något fattas, eller något annat börjar.
    fn lost(&mut self) {}
    fn hole(&mut self) {}
    fn new_part(&mut self) {}
    /// Så lång är den ungefär, i sekunder.
    fn expect(&mut self, _seconds: f64) {}
    /// Vad det är som läses, och om det är utan slut.
    fn origin(&mut self, _container: Option<&'static str>, _endless: bool) {}
    /// Det som kommer nu hör till den här tiden från början, i 90 kHz.
    fn landed(&mut self, _time: i64) {}
    /// Tiderna i paketen som kommer är tiderna i källan.
    fn own_times(&mut self) {}
    /// Så många bitar har inte funnits på servern.
    fn missing(&mut self, _count: u64) {}
    /// Ett ljud som ska hämtas ur en egen lista, eller inget sådant. Inget: det som blir.
    fn choice(&self, _tracks: &[Track]) -> Option<Option<usize>> {
        None
    }
    /// Härifrån ska den läsas, i sekunder.
    fn start(&self) -> f64 {
        0.0
    }
    /// Är det ett fel när en fil tar slut före det som den själv säger?
    fn wants_all(&self) -> bool {
        false
    }
    /// Behöver veta hur lång också en fil i TS är, vad det än kostar i läsning.
    fn measures(&self) -> bool {
        self.start() > 0.0
    }
}

impl Listener for Tap {
    fn tracks(&mut self, tracks: &[Track]) -> bool {
        Tap::tracks(self, tracks)
    }
    fn packet(&mut self, packet: Packet) -> bool {
        Tap::packet(self, packet)
    }
    fn is_over(&self) -> bool {
        Tap::is_over(self)
    }
    fn is_worth(&self, tracks: &[Track]) -> bool {
        Tap::is_worth(self, tracks)
    }
    fn has_any(&self) -> bool {
        Tap::has_any(self)
    }
    fn lost(&mut self) {
        Tap::lost(self);
    }
    fn hole(&mut self) {
        Tap::hole(self);
    }
    fn new_part(&mut self) {
        Tap::new_part(self);
    }
    fn expect(&mut self, seconds: f64) {
        Tap::expect(self, seconds);
    }
    fn origin(&mut self, _container: Option<&'static str>, endless: bool) {
        self.endless(endless);
    }
    fn landed(&mut self, time: i64) {
        Tap::landed(self, Some(time));
    }
    fn own_times(&mut self) {
        Tap::landed(self, None);
    }
    fn missing(&mut self, count: u64) {
        Tap::missing(self, count);
    }
    fn wants_all(&self) -> bool {
        true
    }
    fn choice(&self, tracks: &[Track]) -> Option<Option<usize>> {
        let options = &self.options;
        (!options.sounds.is_empty()).then(|| first_apart(&sounds(tracks), options).and_then(lane_of))
    }
    fn start(&self) -> f64 {
        self.options.start
    }
}

/// Sparar allt från `input` i en ny fil. Språken gäller ljud som ligger för sig,
/// där bara ett hämtas.
pub fn start(input: Source, path: &str, keys: Keys, languages: &[String]) -> Result<Recording, String> {
    let options = Options { languages: languages.to_vec(), ..Options::default() };
    start_as(vec![input], Goal::File(path.into()), keys, options)
}

/// Sparar allt från `inputs`, den ena efter den andra som en enda film.
pub fn start_as(inputs: Vec<Source>, goal: Goal, keys: Keys, options: Options) -> Result<Recording, String> {
    start_with(inputs, goal, keys, options, None, None).map_err(|e| e.text)
}

/// `trouble` är någon annans, när det är den som har förbindelsen.
pub(crate) fn start_with(
    mut inputs: Vec<Source>, goal: Goal, keys: Keys, options: Options, trouble: Option<Trouble>, done: Option<Done>,
) -> Result<Recording, Fail> {
    let languages = options.languages.clone();
    let (mut recording, mut tap) = Recording::new(goal, options, true, matches!(inputs[..], [Source::Net(_), ..]), done)?;
    recording.cancels = inputs.iter().filter_map(Source::cancel).collect();
    for input in &mut inputs {
        if let Source::Net(feed) = input {
            feed.prefer(&languages);
            recording.trouble.get_or_insert_with(|| trouble.clone().unwrap_or_else(|| feed.trouble()));
        }
    }
    recording.threads.insert(0, std::thread::spawn(move || {
        if let Err(error) = read(inputs, &mut tap, &keys) {
            tap.fail(error);
        }
    }));
    Ok(recording)
}

pub(crate) fn read(inputs: Vec<Source>, tap: &mut dyn Listener, keys: &Keys) -> Result<(), Fail> {
    let mut inputs = VecDeque::from(inputs);
    let Some(mut input) = inputs.pop_front() else { return Err("det finns inget att läsa".into()) };
    let mut own = keys.within(&input.vault());
    let mut length = input.length();
    // Längden på den första säger inget om alla.
    let mut expected = if inputs.is_empty() && !tap.measures() { seconds(&mut input, length)? } else { None };
    let mut demuxer: Option<Auto> = None;
    let mut chunk = vec![0; 64 << 10];
    let mut tracks: Vec<Track> = Vec::new();
    let (mut told, mut told_length) = (false, !inputs.is_empty());
    let mut start = Some(tap.start()).filter(|&s| s > 0.0).map(|s| (s * SECOND as f64) as i64);
    let mut held: Vec<Packet> = Vec::new();
    // Är det sagt vad tiderna i paketen betyder, och så många bitar som har saknats.
    let (mut timed, mut missing) = (false, 0);
    // Ljudet någon har valt, och var det ska börja.
    let (mut picked, mut begins) = (tap.choice(&[]).is_none(), None);
    // En egen ström som ligger i ett stycke som bilden har lämnat. Dess tider gäller inte här.
    let mut late = None;
    let mut shut = scrambled::Wait::default();
    let mut growing = Growing::default();
    loop {
        while let Some(jump) = demuxer.as_mut().and_then(Auto::next_jump) {
            input.go(jump)?;
        }
        if let (Source::Net(feed), Some(demuxer)) = (&mut input, &demuxer) {
            feed.turn(demuxer.turn(), false);
        }
        let kind = match input.next(&mut chunk) {
            // Bara den sista kan pågå än. Den som avbryter får svar i nästa varv.
            Ok(Chunk::End) if inputs.is_empty() && start.is_none() && demuxer.as_mut().is_some_and(Auto::goes_on) && growing.waits(&mut input) => Chunk::Nothing,
            Ok(kind) => {
                if let Chunk::Data(_) = kind {
                    growing.came();
                }
                kind
            }
            // Vi blev avbrutna, och det är inget fel.
            Err(_) if input.cancel().is_some_and(|c| c.is_cancelled()) => return Ok(()),
            // Det som är läst är med, men det är felet som ska sägas.
            Err(error) => {
                let _ = finish(demuxer, &own, tap, &mut tracks);
                return Err(error.fail());
            }
        };
        if let Source::Net(feed) = &input {
            length = feed.length();
            if let (Some(demuxer), Some(length)) = (&mut demuxer, length) {
                demuxer.grown(length, &[]);
            }
            begins = begins.or(feed.place_in_list());
            if std::mem::replace(&mut missing, feed.missing()) != feed.missing() {
                tap.missing(feed.missing());
            }
        }
        if let (Source::Net(feed), Chunk::At(time)) = (&input, kind) && feed.has_place() {
            timed = true;
            tap.landed(time);
        }
        let measures = tap.measures();
        match kind {
            // I TS finns inget längre fram att leta efter.
            Chunk::Data(_) if demuxer.is_none() => {
                let new = Auto::new(length.filter(|_| measures || chunk[0] != 0x47), own.clone());
                demuxer = Some(if measures { new } else { new.straight() });
            }
            Chunk::Lane(_) | Chunk::Shift(_) | Chunk::Key(_) | Chunk::Behind(_) if demuxer.is_none() => demuxer = Some(Auto::new(None, own.clone())),
            _ => {}
        }
        if let Some(demuxer) = &mut demuxer {
            if !told && let Source::Net(feed) = &input {
                demuxer.list(feed.listed().into_iter().filter(|l| l.caption.is_none()).map(listed).collect());
                told = true;
            }
            match kind {
                Chunk::Data(size) => {
                    if let Source::Net(feed) = &input {
                        demuxer.sized(feed.length_here().filter(|_| measures || chunk[0] != 0x47));
                    }
                    demuxer.push(&chunk[..size]);
                }
                Chunk::Done | Chunk::Behind(_) => demuxer.finish_lane(),
                Chunk::Lost | Chunk::Skipped => {
                    // Det som är helt hör till det förra.
                    if start.is_none() && !hand_over(demuxer, &own, tap, &mut tracks, late)? {
                        return Ok(());
                    }
                    demuxer.discontinuity();
                    if kind == Chunk::Lost { tap.lost() } else { tap.hole() };
                }
                Chunk::Segment => demuxer.boundary(),
                Chunk::New => demuxer.finish(),
                Chunk::Lane(lane) => demuxer.lane(lane),
                Chunk::Shift(by) => demuxer.shift(by),
                Chunk::Key(secret) => demuxer.unlock(secret),
                Chunk::End => demuxer.finish(),
                Chunk::At(_) | Chunk::Title(_) | Chunk::Nothing => {}
            }
        }
        let mut end = kind == Chunk::End;
        if let Some(demuxer) = &mut demuxer {
            // Slutet kan vara ett svar på vägen till rätt plats.
            if end && let Some(jump) = demuxer.next_jump() {
                input.go(jump)?;
                end = false;
            }
            let told = if let Source::Net(feed) = &input { feed.duration() } else { None };
            let whole = demuxer.duration().map(|d| d as i64).or(told).filter(|_| !told_length);
            if let Some(seconds) = expected.take().or(whole.map(|d| d as f64 / SECOND as f64)) {
                told_length = true;
                tap.expect(seconds);
            }
            if !demuxer.tracks().is_empty() {
                let (list, live) = if let Source::Net(feed) = &input { (feed.list(), feed.is_live()) } else { (None, length.is_none()) };
                tap.origin(list.or(demuxer.container()), live);
                let given = matches!(input, Source::Stream(_) | Source::Pipe(..));
                if !std::mem::replace(&mut timed, true) && (!live || given) {
                    // Den läsare som inte kan spola i en sådan fil säger tiden som den står.
                    let raw = !demuxer.is_measured() && list.is_none() && matches!(demuxer.container(), Some("MPEG-TS" | "MPEG-PS" | "FLV"));
                    if raw || given { tap.landed(0) } else { tap.own_times() }
                }
            }
            if let Some(time) = start.filter(|_| !demuxer.tracks().is_empty()) {
                // Är det inte dags att hoppa än sparas det så länge.
                let there = match &mut input {
                    Source::Net(feed) if feed.can_seek_time() => {
                        feed.seek_time(time);
                        begins = feed.place_in_list();
                        demuxer.restart();
                        held.clear();
                        while demuxer.next_packet().is_some() {}
                        true
                    }
                    _ if length.is_some() && demuxer.can_seek_whole() => {
                        demuxer.seek_whole(time as u64, length);
                        held.clear();
                        while demuxer.next_packet().is_some() {}
                        end = false;
                        true
                    }
                    // Går det inte att spola tas allt som är läst.
                    _ => end || length.is_none() || held.iter().map(|p| p.data.len()).sum::<usize>() > HELD,
                };
                held.extend(std::iter::from_fn(|| demuxer.next_packet()));
                if there {
                    start = None;
                    if !held.is_empty() && !tap.tracks(demuxer.tracks()) {
                        return Ok(());
                    }
                    if !held.drain(..).all(|p| tap.packet(p)) {
                        return Ok(());
                    }
                }
            }
            // Numren gäller först när bildens egna spår är kända.
            if start.is_none() && !picked && !demuxer.tracks().is_empty() && !demuxer.awaits_picture() {
                picked = true;
                if let (Source::Net(feed), Some(lane)) = (&mut input, tap.choice(demuxer.tracks())) {
                    feed.choose(false, lane.filter(|l| *l != PAIR), begins);
                }
            }
            if start.is_none() && (picked || end) && !hand_over(demuxer, &own, tap, &mut tracks, late)? {
                return Ok(());
            }
            if shut.is_over(!tap.has_any() && demuxer.is_scrambled(), end, Instant::now()) {
                return Err(Fail::new(Cause::Key, scrambled::WHY));
            }
            if kind == Chunk::New {
                demuxer.restart();
                tap.new_part();
            }
            if let Chunk::Behind(parts) = kind {
                demuxer.restart_lane();
                late = Some(demuxer.at_lane()).filter(|_| parts > 0);
            }
        }
        if end && tap.wants_all() && tap.has_any() && is_cut_short(&input, demuxer.as_ref()) {
            return Err(Fail::new(Cause::Missing, CUT_SHORT));
        }
        if end {
            let Some(next) = inputs.pop_front() else { return empty(tap, &tracks, demuxer.as_ref().and_then(|d| Some((unplayable(d, &own), d.error()?)))) };
            input = next;
            (length, demuxer, told, picked) = (input.length(), None, false, tap.choice(&[]).is_none());
            begins = None;
            own = keys.within(&input.vault());
            tap.new_part();
        }
    }
}

pub(crate) const CUT_SHORT: &str = "filen tog slut för tidigt";

/// Servern kan stänga mitt i en film utan att det syns på förbindelsen, när den inte har sagt hur
/// lång den är. Då är det filen själv som får svara.
pub(crate) fn is_cut_short(input: &Source, demuxer: Option<&Auto>) -> bool {
    let listed = matches!(input, Source::Net(feed) if feed.list().is_some());
    !listed && demuxer.is_some_and(Auto::is_cut_short)
}

/// Ungefär hur lång en fil i TS är, som inte själv säger det: takten i början och
/// tiden i slutet. Gissar hellre för långt än för kort.
fn seconds(input: &mut Source, length: Option<u64>) -> Result<Option<f64>, String> {
    let (Some(length), Source::File(file)) = (length, input) else { return Ok(None) };
    // Första och sista tiden i en bit av filen, och hur stor biten var.
    let mut look = |from: u64| -> std::io::Result<Option<(i64, i64, u64)>> {
        let mut data = Vec::new();
        file.seek(SeekFrom::Start(from))?;
        file.take(LOOK).read_to_end(&mut data)?;
        if from == 0 && data.first() != Some(&0x47) {
            return Ok(None);
        }
        let mut demuxer = TsDemuxer::new();
        demuxer.push(&data);
        demuxer.finish();
        let times: Vec<i64> = std::iter::from_fn(|| demuxer.next_packet()).filter_map(|p| p.pts).map(|t| t as i64).collect();
        Ok(times.iter().min().zip(times.iter().max()).map(|(a, b)| (*a, *b, data.len() as u64)))
    };
    let (start, end) = (look(0), look(length.saturating_sub(LOOK) / 188 * 188));
    file.rewind().map_err(|e| e.to_string())?;
    let Ok(Some((first, last, size))) = start else { return Ok(None) };
    let pace = (last - first).clamp(0, WRAP / 4) as f64 / SECOND as f64 * length as f64 / size.max(1) as f64 * 1.5;
    let whole = end.ok().flatten().map(|(_, last, _)| (last - first).rem_euclid(WRAP) as f64 / SECOND as f64 * 1.05);
    Ok(Some(whole.filter(|w| (pace / 6.0..pace * 4.0).contains(w)).unwrap_or(pace)))
}

/// Det som finns att spara lämnas vidare. Falskt när ingen tar emot det.
fn hand_over(demuxer: &mut Auto, keys: &Keys, tap: &mut dyn Listener, tracks: &mut Vec<Track>, late: Option<usize>) -> Result<bool, Fail> {
    if tracks != demuxer.tracks() {
        *tracks = demuxer.tracks().to_vec();
        if !tap.tracks(tracks) {
            return Ok(false);
        }
    }
    while let Some(packet) = demuxer.next_packet() {
        let passed = late.is_some() && lane_of(packet.track) == late;
        if packet.lock != Lock::Shut && !passed && !tap.packet(packet) {
            return Ok(false);
        }
    }
    // Till exempel en låst film utan nyckel.
    match demuxer.error().or(demuxer.shut_out()) {
        Some(error) if !tap.is_worth(tracks) => Err(Fail::new(unplayable(demuxer, keys), error)),
        _ => Ok(!tap.is_over()),
    }
}

/// Orsaken till läsarens fel.
fn unplayable(demuxer: &Auto, keys: &Keys) -> Cause {
    if demuxer.lacks_key() { keys.vault().cause() } else { Cause::Format }
}

fn finish(demuxer: Option<Auto>, keys: &Keys, tap: &mut dyn Listener, tracks: &mut Vec<Track>) -> Result<(), Fail> {
    if let Some(mut demuxer) = demuxer {
        demuxer.finish();
        hand_over(&mut demuxer, keys, tap, tracks, None)?;
    }
    empty(tap, tracks, None)
}

fn empty(tap: &dyn Listener, tracks: &[Track], error: Option<(Cause, &str)>) -> Result<(), Fail> {
    // Till exempel en film med huvudet sist, där det inte går att hoppa tillbaka.
    if let Some((cause, error)) = error.filter(|_| !tap.has_any()) {
        return Err(Fail::new(cause, error));
    }
    if tap.is_worth(tracks) {
        return Ok(());
    }
    let codecs: Vec<_> = tracks.iter().map(|t| t.codec).collect();
    // Finns det något känt är det formatet på filen som inte räcker.
    let known = codecs.iter().any(|c| !matches!(c, Codec::Unknown(_)));
    Err(Fail::new(if known { Cause::Container } else { Cause::Format }, format!("Inget att spara. Spår: {codecs:?}")))
}
