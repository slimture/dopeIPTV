//! Hopp i en fil. Vi räknar ut var det ska läsas, anroparen läser.
//!
//! Finns ett register (Cues) används det, även om det ligger sist i filen.
//! Annars halveras filen tills rätt kluster är hittat, och därifrån letas
//! den sista nyckelbilden före tiden upp.
use super::{CLUSTER, CUES, MkvDemuxer, SEEK_HEAD, clamp, ebml, header, to_ticks};

/// Närmare än så här läser vi hellre rakt fram än hoppar.
const SPAN: u64 = 1 << 20;
const FIRST_STEP_BACK: u64 = 4 << 20;
/// Så många kluster kommer vi ihåg var de ligger.
const MAX_SEEN: usize = 1 << 16;
/// Så långt före klustrets tid kan ett block ligga, i filens steg.
const MAX_BEFORE: i64 = 32768;
pub(super) const TEXT: u64 = 17;
/// Så långt före landningen får en text som syns där börja, i tid och i bytes.
const TEXT_BEFORE: i64 = 10 * 90_000;
const MOST_TEXT: u64 = 16 << 20;

#[derive(Default)]
pub struct Seeking {
    /// Hit ska anroparen gå.
    pub jump: Option<u64>,
    step: Step,
    /// I 90 kHz, i samma räkning som blocken i huvudspåret.
    target: i64,
    /// Filens längd, när anroparen vet den.
    length: Option<u64>,
    /// Tid och plats för klustren med nyckelbilder, från registret.
    cues: Vec<(i64, u64)>,
    /// Början, slut och klustrets plats för texterna, från registret.
    texts: Vec<(i64, i64, u64)>,
    /// Före den här platsen lämnas bara texter som syns vid tiden ut.
    early: Option<(u64, i64)>,
    cues_at: Option<u64>,
    /// Registret är redan hämtat, eller pekade fel.
    cues_done: bool,
    /// Register över register. Fler än ett par finns inte i riktiga filer.
    heads: Vec<u64>,
    heads_read: usize,
    first_cluster: Option<u64>,
    /// Plats och tid för klustren vi har läst.
    seen: Vec<(u64, i64)>,
    wrong: u32,
}

#[derive(Default, Clone, Copy)]
enum Step {
    #[default]
    Idle,
    /// Början av filen är inte läst än.
    Header,
    Index,
    Probe { low: u64, high: u64, at: u64 },
    /// Letar nyckelbilden, från ett kluster och framåt.
    Scan { from: u64, until: u64, best: Option<(u64, i64)>, back: u64 },
    /// Ingen nyckelbild efter `before`: gå längre tillbaka.
    Back { before: u64, back: u64 },
    Land { gate: Option<i64> },
}

impl Seeking {
    /// Pågår ett hopp? Då lämnas inga paket ut.
    pub fn active(&self) -> bool {
        !matches!(self.step, Step::Idle | Step::Header)
    }

    pub fn is_idle(&self) -> bool {
        matches!(self.step, Step::Idle)
    }

    /// Är blocket i klustret på `offset` något att lämna ut? `end` är när en text slutar.
    pub fn wanted(&self, offset: u64, end: Option<i64>) -> bool {
        self.early.is_none_or(|(until, shown)| offset >= until || end.is_some_and(|end| end > shown))
    }

    /// Kluster att börja i för att texterna som syns vid `time` ska komma med.
    fn text_before(&self, offset: u64, time: i64) -> Option<u64> {
        let from = self.texts.partition_point(|t| t.0 < time.saturating_sub(TEXT_BEFORE));
        let near = self.texts[from..].iter().take_while(|t| t.0 < time);
        near.filter(|t| t.1 > time && t.2 < offset && offset - t.2 <= MOST_TEXT).map(|t| t.2).min()
    }
}

impl MkvDemuxer {
    /// Fortsätter från den sista nyckelbilden vid eller före `time`, i 90 kHz.
    /// `length` är filens längd i bytes, om den är känd. Paketen före den
    /// önskade tiden ska avkodas men inte visas.
    pub fn seek(&mut self, time: u64, length: Option<u64>) {
        self.out.clear();
        self.streams.iter_mut().filter_map(|s| s.order.as_mut()).for_each(|o| o.reset());
        self.seeking.wrong = 0;
        self.seeking.length = length;
        self.seeking.target = i64::try_from(time).unwrap_or(i64::MAX);
        if self.seeking.first_cluster.is_none() {
            self.seeking.step = Step::Header;
            return;
        }
        self.plan();
    }

    /// Platsen nästa `push` ska börja på, om det inte är direkt efter förra.
    pub fn jump(&mut self) -> Option<u64> {
        self.seeking.jump.take()
    }

    /// Spåret som hoppen rättar sig efter: helst bilden.
    fn main(&self) -> Option<usize> {
        let pick = |kind: u64, default: bool| {
            self.streams.iter().position(|s| s.readable && s.kind == kind && (s.default || !default))
        };
        pick(1, true).or_else(|| pick(1, false)).or_else(|| pick(2, true)).or_else(|| pick(2, false))
    }

    /// Tiden så som den står i filen, med plats för ljudet som ska avkodas före.
    fn raw_target(&self) -> i64 {
        let roll = self.tracks.iter().map(|t| t.seek_pre_roll).max().unwrap_or(0);
        let delay = self.main().map_or(0, |m| self.streams[m].delay);
        self.seeking.target.saturating_add(to_ticks(delay)).saturating_sub(to_ticks(roll.min(i64::MAX as u64) as i64))
    }

    fn go(&mut self, offset: u64, step: Step) {
        self.buffer.clear();
        self.start = 0;
        self.position = offset;
        self.skip = 0;
        self.searching = matches!(step, Step::Probe { .. } | Step::Back { .. });
        self.cluster = None;
        self.seeking.step = step;
        self.seeking.jump = Some(offset);
    }

    fn plan(&mut self) {
        let Some(first) = self.seeking.first_cluster else { return };
        let target = self.raw_target();
        self.seeking.early = None;
        if !self.seeking.cues.is_empty() {
            let after = self.seeking.cues.partition_point(|c| c.0 <= target);
            let (offset, gate) = match after.checked_sub(1) {
                Some(at) => (self.seeking.cues[at].1, Some(self.seeking.cues[at].0)),
                None => (first, None),
            };
            let text = gate.and_then(|gate| self.seeking.text_before(offset, gate));
            self.seeking.early = gate.filter(|_| text.is_some()).map(|gate| (offset, gate));
            return self.go(text.unwrap_or(offset), Step::Land { gate });
        }
        if !self.seeking.cues_done {
            if let Some(at) = self.seeking.cues_at.take() {
                return self.go(at, Step::Index);
            }
            if let Some(at) = self.seeking.heads.pop() {
                return self.go(at, Step::Index);
            }
        }
        let after = self.seeking.seen.partition_point(|c| c.1 <= target);
        let low = after.checked_sub(1).map_or(first, |at| self.seeking.seen[at].0);
        let known = self.segment_end.into_iter().chain(self.seeking.length).min();
        let end = known.or(self.seeking.seen.last().map(|c| c.0 + 1)).unwrap_or(first + 1);
        let high = self.seeking.seen.get(after).map_or(end, |c| c.0);
        self.narrow(low, high);
    }

    fn narrow(&mut self, low: u64, high: u64) {
        if high <= low.saturating_add(SPAN) {
            return self.scan(low, u64::MAX, FIRST_STEP_BACK);
        }
        let at = low + (high - low) / 2;
        self.go(at, Step::Probe { low, high, at });
    }

    fn scan(&mut self, from: u64, until: u64, back: u64) {
        if self.main().is_none() {
            return self.go(from, Step::Land { gate: None });
        }
        self.go(from, Step::Scan { from, until, best: None, back });
    }

    fn scanned(&mut self, from: u64, best: Option<(u64, i64)>, back: u64) {
        match best {
            Some((offset, time)) => self.go(offset, Step::Land { gate: Some(time) }),
            None if Some(from) == self.seeking.first_cluster => self.go(from, Step::Land { gate: None }),
            None => self.step_back(from, back),
        }
    }

    fn step_back(&mut self, before: u64, back: u64) {
        let first = self.seeking.first_cluster.unwrap_or(0);
        let at = before.saturating_sub(back);
        let back = back.saturating_mul(2);
        if at <= first {
            self.scan(first, before, back);
        } else {
            self.go(at, Step::Back { before, back });
        }
    }

    pub(super) fn cluster_found(&mut self, offset: u64) {
        self.seeking.first_cluster.get_or_insert(offset);
        match self.seeking.step {
            Step::Header => self.plan(),
            Step::Land { gate } => {
                self.seeking.step = Step::Idle;
                let main = self.main();
                for (at, stream) in self.streams.iter_mut().enumerate() {
                    stream.lost = true;
                    stream.gate = gate.filter(|_| stream.kind == 1 || Some(at) == main);
                }
            }
            Step::Back { before, back } if offset >= before => self.step_back(before, back),
            Step::Back { before, back } => self.scan(offset, before, back),
            Step::Scan { from, until, best, back } if offset >= until => self.scanned(from, best, back),
            _ => {}
        }
    }

    pub(super) fn cluster_time(&mut self, time: u64) {
        let Some(cluster) = &mut self.cluster else { return };
        cluster.time = Some(time);
        let offset = cluster.offset;
        let ticks = to_ticks(clamp(i128::from(time) * i128::from(self.scale)));
        let seen = &mut self.seeking.seen;
        let at = seen.partition_point(|c| c.0 < offset);
        // Tider som går baklänges skulle göra listan oanvändbar.
        let fits = (at == 0 || seen[at - 1].1 <= ticks) && seen.get(at).is_none_or(|c| c.0 != offset && c.1 >= ticks);
        if fits {
            seen.insert(at, (offset, ticks));
        }
        if seen.len() > MAX_SEEN {
            let mut keep = false;
            seen.retain(|_| {
                keep = !keep;
                keep
            });
        }
        let target = self.raw_target();
        match self.seeking.step {
            Step::Probe { low, high, at } => {
                if offset < high && ticks <= target {
                    self.narrow(offset.max(low), high);
                } else {
                    self.narrow(low, at);
                }
            }
            Step::Scan { from, best, back, .. } => {
                let margin = to_ticks(clamp(i128::from(MAX_BEFORE) * i128::from(self.scale)));
                if ticks > target.saturating_add(margin) {
                    self.scanned(from, best, back);
                }
            }
            _ => {}
        }
    }

    /// Ett block under letandet. `time` är tiden i filen, i 90 kHz.
    pub(super) fn block_seen(&mut self, stream: usize, time: i64, keyframe: bool) {
        let target = self.raw_target();
        let main = self.main();
        let Step::Scan { from, best, back, .. } = &mut self.seeking.step else { return };
        if Some(stream) != main {
            return;
        }
        if time > target {
            // Nyckelbilder längre fram visas ännu senare.
            let (from, best, back) = (*from, *best, *back);
            self.scanned(from, best, back);
        } else if keyframe && let Some(cluster) = &self.cluster {
            *best = Some((cluster.offset, time));
        }
    }

    /// Låg det något annat än väntat dit vi hoppade?
    pub(super) fn wrong_landing(&mut self, id: Option<u32>) -> bool {
        match self.seeking.step {
            Step::Index if !matches!(id, Some(CUES | SEEK_HEAD)) => {}
            // Texternas platser stämde inte. Bildens kan göra det ändå.
            Step::Land { .. } if id != Some(CLUSTER) && self.seeking.early.is_some() => self.seeking.texts.clear(),
            Step::Land { .. } if id != Some(CLUSTER) => {
                self.seeking.cues.clear();
                self.seeking.cues_done = true;
            }
            _ => return false,
        }
        self.losses += 1;
        self.seeking.wrong += 1;
        if self.seeking.wrong > 3 {
            // Filen ändras under oss: spela från nästa kluster som finns.
            self.seeking.step = Step::Idle;
            self.start_search();
            self.lose_all();
        } else {
            self.plan();
        }
        true
    }

    /// Slut på data. Under ett hopp är det också ett svar.
    pub(super) fn end_reached(&mut self) {
        match self.seeking.step {
            Step::Idle | Step::Header => {}
            Step::Index => {
                self.plan();
            }
            Step::Probe { low, at, .. } => self.narrow(low, at),
            Step::Scan { from, best, back, .. } => self.scanned(from, best, back),
            Step::Back { before, back } => self.step_back(before, back),
            Step::Land { .. } => {
                self.wrong_landing(None);
            }
        }
    }

    pub(super) fn forget_index(&mut self) {
        let step = self.seeking.step;
        self.seeking = Seeking {
            step: if matches!(step, Step::Header) { step } else { Step::Idle },
            target: self.seeking.target,
            length: self.seeking.length,
            ..Seeking::default()
        };
    }

    pub(super) fn seek_head(&mut self, data: &[u8]) {
        let base = self.segment.unwrap_or(0);
        if ebml::intact(data) {
            for (id, position) in header::seek_head(data) {
                let at = base.saturating_add(position);
                if id == CUES && !self.seeking.cues_done {
                    self.seeking.cues_at = Some(at);
                } else if id == SEEK_HEAD && self.seeking.heads_read < 4 {
                    self.seeking.heads_read += 1;
                    self.seeking.heads.push(at);
                }
            }
        }
        if matches!(self.seeking.step, Step::Index) {
            self.plan();
        }
    }

    pub(super) fn cues(&mut self, data: &[u8]) {
        if !self.seeking.cues_done && ebml::intact(data) && let Some(main) = self.main() {
            let base = self.segment.unwrap_or(0);
            let points = header::cues(data, self.streams[main].id);
            let ticks = |t: u64| to_ticks(clamp(i128::from(t) * i128::from(self.scale)));
            self.seeking.cues = points.iter().map(|&(t, at)| (ticks(t), base.saturating_add(at))).collect();
            self.seeking.cues.sort_unstable();
            let written: Vec<u32> = self.streams.iter().filter(|s| s.kind == TEXT && s.readable).map(|s| s.id).collect();
            let texts = header::texts(data, &written);
            self.seeking.texts = texts.iter().map(|&(t, long, at)| (ticks(t), ticks(t.saturating_add(long)), base.saturating_add(at))).collect();
            self.seeking.texts.sort_unstable();
            self.seeking.cues_done = true;
        }
        if matches!(self.seeking.step, Step::Index) {
            self.seeking.cues_done = true;
            self.plan();
        }
    }
}
