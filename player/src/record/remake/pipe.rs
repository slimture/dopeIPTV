//! Två trådar gör om bilden: en avkodar och gör halvbilder till hela, och en gör dem i
//! ordning och kodar. Mellan alla steg får bara några få bilder vänta, så den som är
//! långsammast bestämmer takten och minnet växer inte.
use super::pace::{LAST, Pace};
use super::text::Painter;
use super::{Link, Wishes, bitrate};
use crate::demux::{Codec, Packet, Track};
use crate::player::fields::{Deinterlace, Fields, Shot};
use crate::record::Unit;
use crate::record::timeline::SECOND;
use crate::text::Event;
use crate::video::h264::encode::{Coded, Encoder, Rate, Settings};
use crate::video::card::Choice;
use crate::video::prepare::{Preparer, Wish};
use crate::video::spare::{Spare, Use};
use crate::video::{Decoder, Picture, VideoFormat};
use std::collections::{BTreeMap, VecDeque};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Så mycket får vänta på varje steg: paket, bilder före kodaren och färdiga efter.
const COMING: usize = 8;
const SHOTS: usize = 3;
const MADE: usize = 8;
/// Så många texter får vänta på en bild.
const TEXTS: usize = 10_000;
/// Så många bilder räcker för att veta hur tätt de kommer.
const LOOK: usize = 9;
/// Så ofta ser den som väntar efter om allt är avbrutet.
const TICK: Duration = Duration::from_millis(20);
/// Har ett paket i en sändning väntat så här länge hoppas allt över, till en nyckelbild
/// som har väntat kortare än så här.
const STALE: Duration = Duration::from_secs(4);
const FRESH: Duration = Duration::from_secs(1);
/// Är hålet större än så här, i 90 kHz, fylls det inte.
const HOLE: i64 = 60 * SECOND;
/// Så länge får trådarna på sig att sluta innan vi går vidare utan dem.
const LEAVE: Duration = Duration::from_millis(100);

struct Ready {
    shot: Shot,
    arrived: Option<Instant>,
}

#[derive(Default)]
struct State {
    coming: VecDeque<Unit>,
    /// Det kommer inte fler paket, bilder eller färdiga.
    ends: [bool; 3],
    shots: VecDeque<Ready>,
    texts: Vec<Event>,
    made: VecDeque<Unit>,
    level: usize,
    /// Allt fram till en nyckelbild hoppades över.
    leapt: bool,
    skipped: u64,
    notes: Vec<String>,
    alive: usize,
    failed: bool,
}

#[derive(Default)]
struct Shared {
    state: Mutex<State>,
    changed: Condvar,
    gone: AtomicBool,
}

/// Allt är avbrutet.
struct Stopped;

impl Shared {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Väntar tills `ready` ger något.
    fn wait<T>(&self, link: &Link, mut ready: impl FnMut(&mut State) -> Option<T>) -> Result<T, Stopped> {
        let mut state = self.lock();
        loop {
            if self.is_over(link) || state.failed {
                return Err(Stopped);
            }
            if let Some(found) = ready(&mut state) {
                drop(state);
                self.changed.notify_all();
                return Ok(found);
            }
            state = self.changed.wait_timeout(state, TICK).unwrap_or_else(|e| e.into_inner()).0;
        }
    }

    fn is_over(&self, link: &Link) -> bool {
        self.gone.load(Ordering::Relaxed) || link.stopped.load(Ordering::Relaxed)
    }
}

/// Säger till när en tråd är borta, även om den gick sönder.
struct Alive(Arc<Shared>, Link);

impl Drop for Alive {
    fn drop(&mut self) {
        let mut state = self.0.lock();
        state.alive -= 1;
        state.failed |= std::thread::panicking();
        drop(state);
        self.0.changed.notify_all();
        (self.1.wake)();
    }
}

pub struct Pipe {
    shared: Arc<Shared>,
    link: Link,
}

impl Pipe {
    pub fn new(wishes: Wishes, link: Link) -> Self {
        let shared = Arc::new(Shared::default());
        shared.lock().alive = 2;
        let alive = [0, 1].map(|_| Alive(shared.clone(), link.clone()));
        let (threads, card, live) = (wishes.threads, wishes.card.clone(), wishes.live);
        let [first, second] = alive;
        std::thread::spawn(move || {
            yield_to_others();
            let _ = decode(&first.0, &first.1, threads, &card, live);
        });
        std::thread::spawn(move || {
            yield_to_others();
            let _ = encode(&second.0, &second.1, &wishes);
        });
        Self { shared, link }
    }

    /// Lämnar ett paket. Är det fullt väntar den, och tar under tiden hand om det
    /// som blir klart: annars väntar alla på varandra.
    pub fn push(&self, unit: Unit, made: &mut VecDeque<Unit>) {
        let mut unit = Some(unit);
        let _ = self.shared.wait(&self.link, |state| {
            made.extend(state.made.drain(..));
            if state.coming.len() < COMING {
                state.coming.extend(unit.take());
            }
            unit.is_none().then_some(())
        });
    }

    pub fn text(&self, events: Vec<Event>) {
        let mut state = self.shared.lock();
        if state.texts.len() < TEXTS {
            state.texts.extend(events);
        }
    }

    pub fn take(&self, made: &mut VecDeque<Unit>) {
        let mut state = self.shared.lock();
        if !state.made.is_empty() {
            made.extend(state.made.drain(..));
            drop(state);
            self.shared.changed.notify_all();
        }
    }

    /// Det kommer inget mer.
    pub fn end(&self) {
        self.shared.lock().ends[0] = true;
        self.shared.changed.notify_all();
    }

    /// Väntar på mer efter `end`. Falskt när allt är framme, eller avbrutet.
    pub fn more(&self, made: &mut VecDeque<Unit>) -> bool {
        let more = self.shared.wait(&self.link, |state| {
            made.extend(state.made.drain(..));
            (!made.is_empty() || state.ends[2]).then_some(!state.ends[2])
        });
        more.unwrap_or(false)
    }

    /// Väntar inget paket på att bli avkodat?
    pub fn is_idle(&self) -> bool {
        self.shared.lock().coming.is_empty()
    }

    pub fn failed(&self) -> bool {
        self.shared.lock().failed
    }

    /// Bilder som har hoppats över sedan sist, och det som är värt att berätta.
    pub fn news(&self) -> (u64, Vec<String>) {
        let mut state = self.shared.lock();
        (std::mem::take(&mut state.skipped), std::mem::take(&mut state.notes))
    }
}

impl Drop for Pipe {
    fn drop(&mut self) {
        self.shared.gone.store(true, Ordering::Relaxed);
        self.shared.changed.notify_all();
        let begun = Instant::now();
        let mut state = self.shared.lock();
        while state.alive > 0 && begun.elapsed() < LEAVE {
            state = self.shared.changed.wait_timeout(state, TICK).unwrap_or_else(|e| e.into_inner()).0;
        }
    }
}

/// Låter det som spelas gå före. Trådarna som startas härifrån ärver det i Linux.
fn yield_to_others() {
    #[cfg(any(target_os = "linux", target_os = "android"))]
    {
        unsafe extern "C" {
            fn setpriority(which: std::ffi::c_int, who: u32, value: std::ffi::c_int) -> std::ffi::c_int;
        }
        // SAFETY: noll är tråden själv. Går det inte är den redan så långt bak.
        unsafe { setpriority(0, 0, 10) };
    }
    #[cfg(target_vendor = "apple")]
    {
        unsafe extern "C" {
            fn pthread_set_qos_class_self_np(class: u32, relative: i32) -> i32;
        }
        // SAFETY: gäller bara tråden själv. 0x11 är QOS_CLASS_UTILITY.
        unsafe { pthread_set_qos_class_self_np(0x11, 0) };
    }
}

/// Avkodaren, och det som är inne i den.
struct Decoding {
    track: Arc<Track>,
    decoder: Decoder,
    spare: Spare,
    /// När paketen kom, efter deras tider, och den senaste bilden ut.
    arrived: BTreeMap<i64, Option<Instant>>,
    last: i64,
    fields: Fields,
    /// Hoppades något över måste avkodaren börja om på en nyckelbild.
    lost: bool,
    /// Vi är för sent ute, och väntar på en nyckelbild som är ny.
    stale: bool,
}

fn decode(shared: &Shared, link: &Link, threads: usize, card: &Choice, live: bool) -> Result<(), Stopped> {
    let mut now: Option<Decoding> = None;
    while let (Some(unit), level) = shared.wait(link, |s| match s.coming.pop_front() {
        None => s.ends[0].then_some((None, 0)),
        unit => Some((unit, s.level)),
    })? {
        let Some(track) = unit.track.clone() else { continue };
        if now.as_ref().is_none_or(|d| !Arc::ptr_eq(&d.track, &track) && (d.track.codec, &d.track.private) != (track.codec, &track.private)) {
            if let Some(old) = &mut now {
                old.finish(shared, link)?;
            }
            // Parametrarna ligger i bilderna i de här formaten.
            let private = if matches!(track.codec, Codec::H264 | Codec::Hevc | Codec::Mpeg2Video) { &[][..] } else { &track.private };
            now = Decoder::with_threads(track.codec, private, threads).map(|mut decoder| {
                decoder.describe(track.colour);
                // Utan valet är det programvaran, och det behöver inte sägas.
                if *card != Choice::No && let Some(route) = decoder.use_card(card) {
                    shared.lock().notes.push(route.to_string());
                }
                Decoding { decoder, track, spare: Spare::default(), arrived: BTreeMap::new(), last: i64::MIN, fields: Fields::default(), lost: false, stale: false }
            });
        }
        if let Some(now) = &mut now {
            now.hurry(&unit, live, shared);
            now.push(unit, level, shared, link, threads)?;
            now.tell(card, shared);
        }
    }
    if let Some(now) = &mut now {
        now.finish(shared, link)?;
        now.tell(card, shared);
    }
    shared.lock().ends[1] = true;
    shared.changed.notify_all();
    Ok(())
}

impl Decoding {
    /// Berättar vem som avkodar, varje gång det ändras.
    fn tell(&mut self, card: &Choice, shared: &Shared) {
        if *card != Choice::No && let Some(route) = self.decoder.news() {
            shared.lock().notes.push(route.to_string());
        }
    }

    /// Är det för sent? Då är det bättre att hoppa fram än att visa allt.
    fn hurry(&mut self, unit: &Unit, live: bool, shared: &Shared) {
        let Some(waited) = unit.arrived.filter(|_| live).map(|a| a.elapsed()) else { return };
        if !self.stale && waited > STALE {
            self.stale = true;
            let mut state = shared.lock();
            state.leapt = true;
            state.notes.push(format!("bilden var {:.0} sekunder sen, och hoppar fram", waited.as_secs_f64()));
        } else if self.stale && waited < FRESH && unit.key {
            self.stale = false;
        }
    }

    fn push(&mut self, unit: Unit, level: usize, shared: &Shared, link: &Link, threads: usize) -> Result<(), Stopped> {
        let used = self.spare.look(self.track.codec, &[], &unit.data);
        let start = !self.stale && (unit.key || used == Use::Start);
        self.lost &= !start;
        self.lost |= self.stale;
        let skip = level >= LAST && !start || level >= 2 && used == Use::Alone;
        if skip || self.lost {
            self.lost |= used != Use::Alone;
            shared.lock().skipped += u64::from(unit.pts.is_some());
            return Ok(());
        }
        if let Some(pts) = unit.pts {
            self.arrived.insert(pts, unit.arrived);
        }
        let packet = Packet { pts: unit.pts.map(|t| t.max(0) as u64), keyframe: unit.key, discontinuity: unit.fresh, torn: unit.torn, data: unit.data, ..Packet::default() };
        self.decoder.push(&packet);
        self.look(false, shared, link)?;
        // Har den mycket kvar får den arbeta undan det, annars växer det.
        while self.arrived.range(self.last.saturating_add(1)..).count() > threads + 2 && self.look(true, shared, link)? {}
        Ok(())
    }

    /// Tar hand om det som är avkodat. Med `wait` också nästa bild, om en är på väg.
    fn look(&mut self, wait: bool, shared: &Shared, link: &Link) -> Result<bool, Stopped> {
        let mut any = false;
        while let Some(picture) = self.decoder.next_picture(wait && !any) {
            any = true;
            let (count, per) = picture.format.rate;
            let length = SECOND * i64::from(per.max(1)) / i64::from(count.max(1));
            let time = picture.pts.map_or(self.last.max(-length) + length, |t| t as i64);
            let arrived = self.arrived.range(..=time).next_back().and_then(|a| *a.1);
            self.arrived = self.arrived.split_off(&(time - SECOND / 2));
            self.last = time;
            let mut out = Vec::new();
            self.fields.push(Shot { time, length, picture }, Deinterlace::Auto, &mut out);
            give(out, arrived, shared, link)?;
        }
        // En ström som aldrig ger någon bild ska inte fylla listan.
        while self.arrived.len() > 256 {
            self.arrived.pop_first();
        }
        Ok(any)
    }

    fn finish(&mut self, shared: &Shared, link: &Link) -> Result<(), Stopped> {
        self.decoder.finish();
        while self.look(true, shared, link)? {}
        let mut out = Vec::new();
        self.fields.finish(&mut out);
        give(out, None, shared, link)
    }
}

fn give(shots: Vec<Shot>, arrived: Option<Instant>, shared: &Shared, link: &Link) -> Result<(), Stopped> {
    for shot in shots {
        let mut ready = Some(Ready { shot, arrived });
        shared.wait(link, |state| {
            if state.shots.len() < SHOTS {
                state.shots.extend(ready.take());
            }
            ready.is_none().then_some(())
        })?;
    }
    Ok(())
}

/// Det som gör en färdig bild av en avkodad.
struct Maker {
    preparer: Preparer,
    encoder: Encoder,
    painter: Painter,
    /// Tiderna på de senaste bilderna in i kodaren.
    times: VecDeque<i64>,
    /// Färdigt av en kodare som är utbytt.
    done: VecDeque<Coded>,
    last: Option<Picture>,
}

fn encode(shared: &Shared, link: &Link, wishes: &Wishes) -> Result<(), Stopped> {
    let mut first: Vec<Ready> = Vec::new();
    let mut maker: Option<Maker> = None;
    let mut pace = Pace::default();
    loop {
        let next = shared.wait(link, |s| match s.shots.pop_front() {
            None => s.ends[1].then_some(None),
            ready => Some(ready),
        })?;
        let end = next.is_none();
        first.extend(next.map(|mut ready| {
            // Dolby Vision profil 5 har egna färger, och blir HDR10 först.
            if ready.shot.picture.dolby.is_some() {
                ready.shot.picture = ready.shot.picture.plain();
            }
            ready
        }));
        if maker.is_none() && (first.len() >= LOOK || end && !first.is_empty()) {
            let new = Maker::new(&first, wishes);
            shared.lock().notes.push(new.says(&first[0].shot.picture.format, wishes));
            maker = Some(new);
        }
        let Some(maker) = &mut maker else {
            if end { break } else { continue }
        };
        for ready in first.drain(..) {
            if wishes.live && let Some(arrived) = ready.arrived {
                let (blocked, leapt) = {
                    let mut state = shared.lock();
                    (state.made.len() >= MADE, std::mem::take(&mut state.leapt))
                };
                let changed = if leapt { pace.behind(blocked) } else { pace.seen(Instant::now(), arrived, ready.shot.time, blocked) };
                if changed {
                    let mut state = shared.lock();
                    state.level = pace.level;
                    state.notes.push(pace.says().into());
                    drop(state);
                    maker.preparer.thin(pace.every());
                }
            }
            maker.painter.add(std::mem::take(&mut shared.lock().texts));
            let any = maker.take(&ready.shot, wishes);
            if pace.level > 0 && !any {
                shared.lock().skipped += 1;
            }
            maker.give(shared, link)?;
        }
        if end {
            maker.encoder.finish();
            maker.give(shared, link)?;
            break;
        }
    }
    shared.lock().ends[2] = true;
    shared.changed.notify_all();
    (link.wake)();
    Ok(())
}

/// Bilder i sekunden, efter det vanligaste avståndet mellan tiderna. Inget när det
/// inte går att säga.
pub fn rate(times: impl Iterator<Item = i64>) -> Option<(u32, u32)> {
    const RATES: [(u32, u32); 11] =
        [(24_000, 1001), (24, 1), (25, 1), (30_000, 1001), (30, 1), (48, 1), (50, 1), (60_000, 1001), (60, 1), (100, 1), (120, 1)];
    let times: Vec<i64> = times.collect();
    let mut steps: Vec<i64> = times.windows(2).map(|w| w[1] - w[0]).filter(|&s| s > 0).collect();
    steps.sort_unstable();
    let usual = *steps.get(steps.len() / 2)?;
    // Tiderna kan vara avrundade till millisekunder. Medlet av dem som är lika är säkrare.
    let near: Vec<i64> = steps.into_iter().filter(|s| s.abs_diff(usual) <= 180).collect();
    let rate = near.len() as f64 * SECOND as f64 / near.iter().sum::<i64>() as f64;
    let of = |r: &(u32, u32)| f64::from(r.0) / f64::from(r.1);
    let known = RATES.into_iter().min_by(|a, b| (of(a) - rate).abs().total_cmp(&(of(b) - rate).abs())).filter(|r| (of(r) / rate - 1.0).abs() < 0.01);
    Some(known.unwrap_or(((rate * 1000.0).round().clamp(100.0, 300_000.0) as u32, 1000)))
}

impl Maker {
    fn new(first: &[Ready], wishes: &Wishes) -> Self {
        let source = first[0].shot.picture.format;
        // Avkodaren vet inte alltid takten, men tiderna finns.
        let rate = rate(first.iter().map(|r| r.shot.time)).unwrap_or(source.rate);
        let of = |r: (u32, u32)| f64::from(r.0) / f64::from(r.1.max(1));
        // Några få tider räcker inte för att skilja 23,976 från 24.
        let rate = if (of(rate) / of(source.rate) - 1.0).abs() < 0.01 { source.rate } else { rate };
        let (width, height) = wishes.height.map_or((4096, 2304), |h| (h * 16 / 9, h));
        let wish = Wish { width, height, rate: wishes.rate.unwrap_or(240), deinterlace: false, threads: wishes.threads };
        let preparer = Preparer::new(&VideoFormat { rate, progressive: true, ..source }, wish);
        let encoder = Self::encoder(preparer.format(), wishes);
        Self { preparer, encoder, painter: Painter::default(), times: VecDeque::new(), done: VecDeque::new(), last: None }
    }

    fn encoder(format: &VideoFormat, wishes: &Wishes) -> Encoder {
        let average = wishes.bitrate.unwrap_or_else(|| bitrate(format));
        let most = average + average / 4;
        Encoder::new(Settings {
            rate_control: Rate::Target { average, most, buffer: most },
            segment: wishes.segment,
            threads: wishes.threads,
            b_pictures: if wishes.live { 0 } else { 2 },
            ..Settings::new(format)
        })
    }

    fn says(&self, source: &VideoFormat, wishes: &Wishes) -> String {
        let to = self.encoder.settings();
        let Rate::Target { average, .. } = to.rate_control else { return String::new() };
        let rate = f64::from(to.rate.0) / f64::from(to.rate.1.max(1));
        format!(
            "bilden görs om från {}x{} till H.264 i {}x{}, {} bilder i sekunden och {:.1} Mbit/s, med {} trådar",
            source.width, source.height, to.width, to.height, (rate * 100.0).round() / 100.0, f64::from(average) / 1e6, wishes.threads,
        )
    }

    /// Falskt när bilden hoppades över.
    fn take(&mut self, shot: &Shot, wishes: &Wishes) -> bool {
        self.preparer.push(&Arc::new(Picture { pts: Some(shot.time.max(0) as u64), ..Picture::clone(&shot.picture) }));
        let mut any = false;
        while let Some(time) = self.preparer.time() {
            let format = *self.preparer.format();
            let Some(picture) = self.preparer.next_picture(self.painter.at(time, &format)) else { break };
            self.times.push_back(time);
            if self.times.len() > 25 {
                self.times.pop_front();
                self.follow(wishes);
            }
            self.fill(time);
            self.encoder.push(&picture, false);
            self.last = Some(picture);
            any = true;
        }
        any
    }

    /// Fattas det bild där en bit i HLS ska börja får den förra stå kvar, annars blir
    /// biten längre än listan har lovat.
    fn fill(&mut self, time: i64) {
        let Some(last) = &mut self.last else { return };
        let long = SECOND * i64::from(last.format.rate.1.max(1)) / i64::from(last.format.rate.0.max(1));
        let gap = time - last.pts.unwrap_or(0) as i64;
        // I 23,976 hamnar gränsen ofta mellan två bilder utan att någon fattas.
        if gap > HOLE || gap < long * 3 / 2 {
            return;
        }
        while let Some(due) = self.encoder.due().filter(|&due| due > last.pts.unwrap_or(0) as i64 && due < time - long / 2) {
            last.pts = Some(due as u64);
            self.encoder.push(last, false);
        }
    }

    /// Kommer bilderna mycket tätare än kodaren har fått veta räcker inte nivån som
    /// står i strömmen, och de får för få bitar. Då börjar en ny.
    fn follow(&mut self, wishes: &Wishes) {
        let settings = self.encoder.settings();
        let Some(now) = rate(self.times.iter().copied()) else { return };
        let of = |r: (u32, u32)| f64::from(r.0) / f64::from(r.1.max(1));
        if of(now) > 1.4 * of(settings.rate) {
            self.encoder.finish();
            let format = VideoFormat { rate: now, ..*self.preparer.format() };
            self.done.extend(std::iter::from_fn(|| self.encoder.next_coded()));
            self.encoder = Self::encoder(&format, wishes);
        }
    }

    fn give(&mut self, shared: &Shared, link: &Link) -> Result<(), Stopped> {
        while let Some(coded) = self.done.pop_front().or_else(|| self.encoder.next_coded()) {
            let mut unit = Some(Unit { pts: Some(coded.pts), order: coded.dts, key: coded.keyframe, data: coded.annexb(), ..Unit::default() });
            shared.wait(link, |state| {
                if state.made.len() < MADE {
                    state.made.extend(unit.take());
                }
                unit.is_none().then_some(())
            })?;
            (link.wake)();
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn takten_ur_tiderna() {
        assert_eq!(rate((0..9).map(|n| n * 1800)), Some((50, 1)));
        // Avrundat till millisekunder, som i Matroska.
        assert_eq!(rate((0..9).map(|n| (n * 1000 / 30) * 90)), Some((30, 1)));
        assert_eq!(rate([0, 3600, 7200, 14_400, 18_000].into_iter()), Some((25, 1)));
        assert_eq!((rate([5].into_iter()), rate([5, 5].into_iter())), (None, None));
        assert_eq!(rate([0, 9_000, 18_000].into_iter()), Some((10_000, 1000)));
    }
}
