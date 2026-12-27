//! När klockan i en TS-fil börjar om eller hoppar: varje stycke får sin egen början, så
//! att tiden ändå går jämnt. Ett hopp räknas först när flera paket i rad följer den nya
//! klockan, för en enstaka tokig tid är bara trasig.
use super::Packet;
use super::ts_file::{SECOND, SLACK, WRAP};
use std::collections::VecDeque;

const S: i64 = SECOND as i64;
/// Så långt bakåt är en ny klocka, och inte bara bildernas ordning.
pub(super) const BACK: i64 = S;
/// Så långt framåt är en ny klocka, om inget annat spår har fyllt tiden.
pub(super) const LEAP: i64 = 10 * S;
/// Så många paket ska följa den nya klockan, med högst så här långt emellan.
const SURE: u32 = 4;
const CLOSE: i64 = 5 * S / 2;
/// Så långt får ett spår gå vidare i den gamla. Sedan har det andra hoppat ensamt.
const ALONE: i64 = 3 * S;
/// Längre isär än så är det två hopp, om de så går till samma tid.
const SPAN: u64 = 2 << 20;
/// Så många tider räcker för att se hur långt det är mellan två bilder.
const RECENT: usize = 8;
/// Ljudet kan ligga så här långt efter bilden i filen.
const LAG: u64 = 256 << 10;
/// Så mycket får vänta på besked.
const MOST_HELD: usize = 8 << 20;
const MOST_WAITING: usize = 2000;

/// Ett stycke med egen klocka.
#[derive(Clone, Copy, Debug)]
pub(super) struct Part {
    /// Här har den nya klockan säkert börjat, och före `early` säkert inte.
    pub at: u64,
    pub early: u64,
    /// Tiden där den gamla klockan skulle ha fortsatt, och vad den nya säger där.
    pub from: u64,
    pub to: u64,
    /// Samma ställe räknat från filens början.
    pub start: i64,
    /// Platsen är räknad efter storleken, för hoppet är inte hittat.
    pub guess: bool,
}

/// Filens klockor. Den första räknas från `zero`.
#[derive(Default)]
pub(super) struct Parts {
    pub zero: Option<u64>,
    /// Alla stycken utom det första. Oftast inga.
    pub list: Vec<Part>,
}

/// Skillnaden mellan två tider, som är minus bara när den är liten.
fn since(pts: u64, from: u64) -> i64 {
    let time = pts.wrapping_sub(from) % WRAP;
    if time >= WRAP - SLACK { time as i64 - WRAP as i64 } else { time as i64 }
}

impl Parts {
    /// Tiden från filens början, enligt klockan i det stycket.
    pub fn time(&self, part: usize, pts: u64) -> i64 {
        match part.checked_sub(1).and_then(|n| self.list.get(n)) {
            Some(part) => part.start + since(pts, part.to),
            None => since(pts, self.zero.unwrap_or(0)),
        }
    }

    pub fn last(&self) -> usize {
        self.list.len()
    }

    /// Stycket som börjar senast vid `offset`.
    pub fn at(&self, offset: u64) -> usize {
        self.list.partition_point(|p| p.at <= offset)
    }

    /// Stycket för en tid som lästes strax efter `offset`. Alldeles vid ett hopp avgör tiden.
    pub fn find(&self, offset: u64, pts: u64) -> usize {
        let part = self.at(offset);
        match self.list.get(part) {
            Some(next) if next.early <= offset && (self.time(part + 1, pts) - next.start).abs() < (self.time(part, pts) - next.start).abs() => part + 1,
            _ => part,
        }
    }

    /// Hör tiden till det förra stycket, fast den ligger strax efter hoppet? Ljudet ligger ofta
    /// lite efter bilden i filen.
    pub fn lags(&self, part: usize, offset: u64, pts: u64) -> bool {
        let Some(new) = part.checked_sub(1).map(|n| self.list[n]).filter(|p| offset < p.at + 2 * (p.at - p.early) + LAG) else { return false };
        let old = self.time(part - 1, pts) - new.start;
        (-S..2 * S).contains(&old) && old.abs() < (self.time(part, pts) - new.start).abs()
    }

    /// Ett hopp efter `part`. Falskt när det redan var känt.
    fn add(&mut self, part: usize, new: Part) -> bool {
        if let Some(next) = self.list.get(part) {
            let here = next.early.saturating_sub(SPAN)..next.at + SPAN;
            if !next.guess && here.contains(&new.at) && since(new.to.wrapping_add(SLACK / 2), next.to).abs_diff(SLACK as i64 / 2) <= SECOND {
                return false;
            }
            if next.guess && !new.guess {
                self.list.remove(part);
            }
        }
        self.list.insert(part, new);
        for n in part..self.list.len() {
            self.list[n].start = self.time(n, self.list[n].from);
        }
        true
    }

    /// Ett hopp som inte går att hitta, någonstans mellan två platser.
    pub fn suppose(&mut self, from: (u64, i64), to: (u64, u64), start: i64) {
        let part = self.at(from.0);
        // Den gamla klockan vid `start`.
        let base = part.checked_sub(1).map_or((self.zero.unwrap_or(0), 0), |n| (self.list[n].to, self.list[n].start));
        let old = (base.0 as i64 + start - base.1).rem_euclid(WRAP as i64) as u64;
        self.add(part, Part { at: to.0, early: from.0, from: old, to: to.1, start, guess: true });
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Kind {
    /// Spåret som styr: bilden, eller ljudet när det inte finns någon.
    Lead,
    Other,
    /// Text och annat, som aldrig får bestämma.
    Sparse,
}

#[derive(Clone)]
struct Line {
    track: u32,
    part: usize,
    raw: u64,
    last: i64,
    /// De senaste tiderna, i den ordning de kom.
    recent: VecDeque<i64>,
    /// Så långt var det mellan de två senaste. Ett bildspel går alltid i stora steg.
    gap: i64,
    /// Härifrån har tiden gått utan avbrott.
    since: i64,
}

impl Line {
    fn new(track: u32, part: usize, raw: u64, time: i64) -> Self {
        Self { track, part, raw, last: time, recent: VecDeque::from([time]), gap: 0, since: time }
    }

    /// Så länge räcker ett paket. Bilder kommer i oordning, så det är det minsta avståndet
    /// mellan två som gäller.
    fn step(&self) -> i64 {
        let mut recent: Vec<i64> = self.recent.iter().copied().collect();
        recent.sort_unstable();
        recent.windows(2).map(|w| w[1] - w[0]).filter(|gap| *gap > 0).min().unwrap_or(0).min(S / 5)
    }

    fn fits(&self, time: i64) -> bool {
        (-BACK..=LEAP.max(2 * self.gap)).contains(&(time - self.last))
    }

    fn follow(&mut self, raw: u64, time: i64) {
        self.recent.push_back(time);
        if self.recent.len() > RECENT {
            self.recent.pop_front();
        }
        // Bilder kommer inte i den ordning de visas.
        if time > self.last || self.last - time > BACK {
            if !self.fits(time) {
                self.since = time;
                self.recent = VecDeque::from([time]);
            }
            self.gap = time - self.last;
            (self.raw, self.last) = (raw, time);
        }
    }
}

/// Paket i rad som följer en annan klocka.
struct Run {
    track: u32,
    lead: bool,
    count: u32,
    first: u64,
    newest: u64,
    /// Var i filen den började.
    early: u64,
    at: u64,
    /// Så många har fortsatt i den gamla sedan dess.
    old: u32,
}

/// Paketen väntar tills det är klart om klockan har hoppat.
struct Doubt {
    held: Vec<(Packet, Kind)>,
    bytes: usize,
    lines: Vec<Line>,
    runs: Vec<Run>,
    /// Spår som går i stora steg från början, och om det visade sig vara en trasig tid.
    slides: Vec<u32>,
    broken: bool,
}

/// Ett paket med sin plats räknad från filens början.
pub(super) struct Placed {
    pub packet: Packet,
    pub time: Option<i64>,
    pub part: usize,
}

/// Följer spåren genom filen, i den ordning paketen ligger.
#[derive(Default)]
pub(super) struct Flow {
    /// Stycket som det styrande spåret är i.
    part: usize,
    /// Var vi är, tills något spår har visat det.
    near: Option<i64>,
    lines: Vec<Line>,
    doubt: Option<Doubt>,
    out: VecDeque<Placed>,
    /// Hoppen räknas inte alls.
    still: bool,
}

impl Flow {
    /// `leaps` är falskt för filer där klockan alltid är en och samma.
    pub fn new(leaps: bool) -> Self {
        Self { still: !leaps, ..Self::default() }
    }

    /// Börjar om på en annan plats, i det stycket.
    pub fn start(&mut self, part: usize, near: Option<i64>) {
        *self = Self { part, near, still: self.still, ..Self::default() };
    }

    pub fn doubts(&self) -> bool {
        self.doubt.is_some()
    }

    /// Så långt har det gått utan tvekan.
    pub fn front(&self) -> Option<i64> {
        self.lines.iter().filter(|l| l.part == self.part).map(|l| l.last).max()
    }

    pub fn next(&mut self) -> Option<Placed> {
        self.out.pop_front()
    }

    /// `place` är var i filen paketet kan ha börjat, och var det blev färdigt.
    pub fn take(&mut self, packet: Packet, kind: Kind, place: (u64, u64), parts: &mut Parts) {
        if self.still {
            let time = packet.pts.map(|pts| parts.time(0, pts));
            return self.out.push_back(Placed { packet, time, part: 0 });
        }
        if self.doubt.is_some() {
            return self.wait(packet, kind, place, parts);
        }
        if let Some(pts) = packet.pts.filter(|_| kind != Kind::Sparse) && self.leaps(packet.track, pts, place.1, parts) {
            self.doubt = Some(Doubt { held: Vec::new(), bytes: 0, lines: self.lines.clone(), runs: Vec::new(), slides: Vec::new(), broken: false });
            return self.wait(packet, kind, place, parts);
        }
        self.give(packet, kind, place.1, parts);
    }

    /// Passar tiden inte i någon klocka som gäller nu?
    fn leaps(&self, track: u32, pts: u64, offset: u64, parts: &Parts) -> bool {
        let Some(line) = self.lines.iter().find(|l| l.track == track) else {
            // Ett nytt spår jämförs med de andra.
            let time = parts.time(self.pick(pts, offset, parts), pts);
            return self.front().is_some_and(|front| (time - front).abs() > LEAP);
        };
        if (line.part..=self.part).any(|part| line.fits(parts.time(part, pts))) {
            return false;
        }
        // Har ett annat spår gått hela vägen dit är det bara ett hål i det här.
        let time = parts.time(line.part, pts);
        let ahead = time - line.last;
        ahead < 0 || !self.lines.iter().any(|l| l.track != track && l.part == line.part && l.since <= line.last + S && l.last > time - ahead / 2)
    }

    /// Stycket för ett spår som inte har synts förut, eller för text.
    fn pick(&self, pts: u64, offset: u64, parts: &Parts) -> usize {
        let Some(front) = self.front().or(self.near) else { return if parts.lags(self.part, offset, pts) { self.part - 1 } else { self.part } };
        let near = self.part.saturating_sub(1)..=(self.part + 1).min(parts.at(offset).max(self.part));
        // Lika nära: det som gäller nu.
        near.min_by_key(|part| ((parts.time(*part, pts) - front).abs(), part.abs_diff(self.part))).unwrap_or(self.part)
    }

    /// Lämnar ut paketet i det stycke där det passar bäst.
    fn give(&mut self, packet: Packet, kind: Kind, offset: u64, parts: &Parts) {
        let Some(pts) = packet.pts else {
            return self.out.push_back(Placed { packet, time: None, part: self.part });
        };
        let picked = self.pick(pts, offset, parts);
        let now = self.part;
        let line = self.lines.iter_mut().find(|l| l.track == packet.track);
        let part = line.as_ref().map_or(picked, |line| (line.part..=now).find(|part| line.fits(parts.time(*part, pts))).unwrap_or(line.part));
        let time = parts.time(part, pts);
        match line {
            Some(line) => {
                line.part = part;
                line.follow(pts, time);
            }
            None if kind != Kind::Sparse => self.lines.push(Line::new(packet.track, part, pts, time)),
            None => {}
        }
        self.out.push_back(Placed { packet, time: Some(time), part });
    }

    fn wait(&mut self, packet: Packet, kind: Kind, place: (u64, u64), parts: &mut Parts) {
        let now = self.part;
        let Some(doubt) = &mut self.doubt else { return };
        if let Some(pts) = packet.pts.filter(|_| kind != Kind::Sparse) {
            let line = doubt.lines.iter_mut().find(|l| l.track == packet.track);
            let run = doubt.runs.iter_mut().find(|r| r.track == packet.track);
            let known = line.and_then(|line| {
                let part = (line.part..=now).find(|part| line.fits(parts.time(*part, pts)))?;
                line.part = part;
                line.follow(pts, parts.time(part, pts));
                Some(())
            });
            match run {
                Some(run) if known.is_some() => run.old += 1,
                Some(run) if (-BACK..=CLOSE).contains(&since(pts, run.newest)) => {
                    run.count += 1;
                    if since(pts, run.newest) > 0 {
                        run.newest = pts;
                    }
                    if since(pts, run.first) < 0 {
                        run.first = pts;
                    }
                }
                _ if known.is_some() => {}
                Some(run) => {
                    // En annan tid igen, så det förra var ingen klocka.
                    doubt.broken = true;
                    let new = doubt.lines.iter().any(|l| l.track == packet.track && l.recent.len() < SURE as usize);
                    if new && since(pts, run.newest) < WRAP as i64 / 2 {
                        doubt.slides.push(packet.track);
                    }
                }
                None => {
                    doubt.runs.push(Run { track: packet.track, lead: kind == Kind::Lead, count: 1, first: pts, newest: pts, early: place.0, at: place.1, old: 0 });
                }
            }
        }
        doubt.bytes += packet.data.len();
        doubt.held.push((packet, kind));
        doubt.runs.retain(|r| r.old < 2);
        let led = doubt.held.iter().any(|h| h.1 == Kind::Lead);
        let gone = doubt.lines.iter().zip(&self.lines).any(|(now, begun)| now.last - begun.last > ALONE);
        let full = doubt.bytes > MOST_HELD || doubt.held.len() > MOST_WAITING;
        if doubt.runs.iter().any(|r| r.lead && r.count >= SURE) || full && !led {
            self.settle(parts);
        } else if doubt.runs.is_empty() || doubt.broken || full || gone {
            self.release(parts);
        }
    }

    /// Klockan har hoppat, om det finns något som visar det.
    pub fn settle(&mut self, parts: &mut Parts) {
        let Some(doubt) = &self.doubt else { return };
        if let Some(run) = doubt.runs.iter().filter(|r| r.count >= SURE).max_by_key(|r| (r.lead, r.count)) {
            // Byter spåret nummer samtidigt fortsätter det där de andra slutade.
            let line = doubt.lines.iter().find(|l| l.track == run.track).or(doubt.lines.iter().max_by_key(|l| l.last));
            if let Some(line) = line {
                let from = (line.raw + line.step() as u64) % WRAP;
                parts.add(line.part, Part { at: run.at, early: run.early, from, to: run.first, start: 0, guess: false });
                self.part = line.part + 1;
            }
        }
        self.release(parts);
    }

    /// Det som väntade lämnas ut som det är.
    pub fn release(&mut self, parts: &Parts) {
        let Some(doubt) = self.doubt.take() else { return };
        let odd: Vec<u32> = doubt.runs.iter().filter(|r| r.count >= SURE).map(|r| r.track).chain(doubt.slides).collect();
        for (packet, kind) in doubt.held {
            let track = packet.track;
            let before = self.lines.iter().find(|l| l.track == track).cloned();
            self.give(packet, kind, u64::MAX, parts);
            // En enstaka tokig tid ändrar inte var spåret är.
            if let Some(before) = before.filter(|_| !odd.contains(&track))
                && let Some(line) = self.lines.iter_mut().find(|l| l.track == track)
                && line.part == before.part && !before.fits(line.last)
            {
                *line = before;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const VIDEO: u32 = 1;
    const AUDIO: u32 = 2;
    const TEXT: u32 = 3;

    /// Skickar paketen genom klockorna och ger spår, tid och klocka för var och en.
    fn run(packets: &[(u32, u64)]) -> (Vec<(u32, i64, u64)>, Parts) {
        let mut parts = Parts { zero: Some(packets[0].1), ..Parts::default() };
        let mut flow = Flow::new(true);
        for (n, &(track, pts)) in packets.iter().enumerate() {
            let kind = [Kind::Lead, Kind::Other, Kind::Sparse][track as usize - 1];
            let place = (n as u64 * 1000, n as u64 * 1000 + 1000);
            flow.take(Packet { track, pts: Some(pts % WRAP), ..Packet::default() }, kind, place, &mut parts);
        }
        flow.settle(&mut parts);
        let out = std::iter::from_fn(|| flow.next()).map(|p| (p.packet.track, p.time.unwrap(), p.packet.pts.unwrap())).collect();
        (out, parts)
    }

    /// Bild i 25 per sekund, ljud en halv sekund efter i filen, och en text i sekunden.
    fn film(seconds: std::ops::Range<u64>, clock: impl Fn(u32, u64) -> Option<u64>) -> Vec<(u32, u64)> {
        let mut out = Vec::new();
        for n in seconds.start * 25..seconds.end * 25 {
            let time = n * 3600;
            out.extend(clock(VIDEO, time).map(|t| (VIDEO, t)));
            out.extend(time.checked_sub(45_000).and_then(|t| Some((AUDIO, clock(AUDIO, t)?))));
            if n % 25 == 10 {
                out.extend(clock(TEXT, time).map(|t| (TEXT, t)));
            }
        }
        out
    }

    #[test]
    fn alla_spar_foljer_med_over_ett_hopp() {
        for to in [0, 7 * SECOND, 500 * SECOND, WRAP - 3 * SECOND] {
            let half = 20 * SECOND;
            let real = film(0..40, |_, t| Some(t));
            let hopped = film(0..40, |_, t| Some(if t < half { 1000 * SECOND + t } else { to + t - half }));
            let (out, parts) = run(&hopped);
            assert_eq!((parts.last(), out.len()), (1, real.len()), "{to}");
            assert!(out.iter().zip(&real).all(|(a, b)| a.0 == b.0 && a.1 == b.1 as i64), "{to}");
            // En plats en bit före hoppet, precis vid det, och efter.
            let part = parts.list[0];
            assert!(part.early < part.at && parts.find(0, 1000 * SECOND) == 0 && parts.find(part.at, to) == 1);
            assert!(parts.lags(1, part.at, 1020 * SECOND + 9000) && !parts.lags(1, part.at, to + 9000), "{to}");
            assert_eq!((parts.find(part.early, 1020 * SECOND - 3600), parts.find(part.early, to)), (0, 1), "{to}");
        }
    }

    #[test]
    fn trasiga_tider_och_hal_ar_inga_hopp() {
        let check = |name: &str, clock: &dyn Fn(u32, u64) -> Option<u64>| {
            let packets = film(0..60, clock);
            let (out, parts) = run(&packets);
            assert_eq!((parts.last(), out.len()), (0, packets.len()), "{name}");
            assert!(out.iter().zip(&packets).all(|(a, b)| (a.0, a.2) == (b.0, b.1 % WRAP) && a.1 == since(b.1, 0)), "{name}");
        };
        check("som det ska", &|_, t| Some(t));
        // Några enstaka, var för sig och i rad, i varje spår.
        for track in [VIDEO, AUDIO] {
            check("tokiga tider", &|t, time| Some(if t == track && time % (7 * SECOND) < 7200 { time * 977 % WRAP } else { time }));
            check("hål", &|t, time| (t != track || !(15 * SECOND..40 * SECOND).contains(&time)).then_some(time));
            check("börjar sent", &|t, time| (t != track || time == 0 || time > 30 * SECOND).then_some(time));
        }
        check("bilder sällan", &|t, time| (t != VIDEO || time % (15 * SECOND) == 0).then_some(time));
        let alone = |time: u64| time.is_multiple_of(15 * SECOND);
        check("bara bilder, och sällan", &|t, time| (t == VIDEO && alone(time)).then_some(time));
        check("ljudet har egen klocka", &|t, time| Some(if t == AUDIO && time > 30 * SECOND { time + 4000 * SECOND } else { time }));
    }

    #[test]
    fn hopp_hittas_i_vilken_ordning_som_helst() {
        // Tre stycken om 100 s som alla börjar på noll. Det sista hoppet hittas först.
        let mut parts = Parts { zero: Some(0), ..Parts::default() };
        let part = |at: u64| Part { at, early: at - 1000, from: 100 * SECOND, to: 0, start: 0, guess: false };
        assert!(parts.add(0, part(20_000_000)));
        assert_eq!(parts.time(1, 50 * SECOND), 150 * S);
        assert!(parts.add(0, part(10_000_000)), "samma tid, men på en annan plats");
        assert!(!parts.add(0, part(10_500_000)), "det är redan känt");
        assert_eq!([0, 1, 2].map(|n| parts.time(n, 50 * SECOND)), [50 * S, 150 * S, 250 * S]);
        // En gissning ger vika när det riktiga hoppet hittas.
        let mut parts = Parts { zero: Some(0), ..Parts::default() };
        parts.suppose((5_000_000, 50 * S), (15_000_000, 50 * SECOND), 150 * S);
        assert_eq!((parts.at(12_000_000), parts.time(1, 60 * SECOND)), (0, 160 * S));
        assert!(parts.add(0, part(10_000_000)) && parts.last() == 1);
        assert_eq!(parts.time(1, 50 * SECOND), 150 * S);
    }
}
