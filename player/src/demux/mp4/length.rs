//! Hur lång en fil i bitar är, när huvudet inte säger det. Bilden går först: när några
//! sekunder är lästa läses slutet, och sedan fortsätter det där det var. En sändning har
//! inget slut att läsa, och får aldrig det här.
use super::boxes::Head;
use super::codec::Medium;
use super::fragment::{self, Part, Run};
use super::seek::Step;
use super::{Mode, Mp4Demuxer, Stream, TICKS};

/// Så mycket film ska vara läst innan slutet letas upp.
const AHEAD: i64 = 3 * TICKS;
/// Så mycket av slutet läses, och som mest om ingen bit börjar där.
const TAIL: u64 = 256 << 10;
const MOST_TAIL: u64 = 8 << 20;
/// Bild och ljud i skilda bitar: så långt bort letas den andra.
const APART: u64 = 1 << 20;

/// Pågående läsning av slutet.
pub struct Look {
    /// Här fortsätter det sedan.
    resume: u64,
    /// Så långt före filens slut började läsningen.
    from: u64,
    /// Härifrån är det redan genomsökt.
    until: u64,
    /// Spår och var dess bit slutar.
    ends: Vec<(u32, i64)>,
    /// Den sista biten med varje spår enligt registret: spår, tid och plats.
    index: Vec<(u32, u64, u64)>,
    indexed: bool,
}

impl Look {
    pub fn is_past(&self, position: u64) -> bool {
        position >= self.until
    }
}

/// Det som behövs för att veta när det är dags.
#[derive(Default)]
pub struct Length {
    /// Filens längd i bytes, när slutet får läsas.
    total: Option<u64>,
    asked: bool,
    /// Tiden där läsningen började.
    since: Option<i64>,
    /// Så långt har spåren kommit.
    last: i64,
    /// Huvudet säger inte hur lång den är och inget register är läst, så den kan fortfarande skrivas.
    pub open: bool,
}

impl Mp4Demuxer {
    /// För en fil med så många bytes, där slutet får läsas för längdens skull.
    pub fn with_length(total: u64) -> Self {
        Self { length: Length { total: Some(total), ..Length::default() }, ..Self::default() }
    }

    pub(super) fn looks_at_end(&self) -> bool {
        matches!(self.seeking.step, Step::Length(_))
    }

    /// Ett hopp går före. Slutet får läsas en annan gång.
    pub(super) fn leave_end(&mut self) {
        self.length.asked &= !self.looks_at_end();
        self.length.since = None;
    }

    /// Bitarna som ska spelas, i den ordning de kommer.
    pub(super) fn count_ends(&mut self, parts: &[Part]) {
        if self.length.total.is_none() || self.duration.is_some() && !self.length.open {
            return;
        }
        let ends = self.lasting(parts).into_iter().filter_map(|(stream, part)| stream.end_of(&part.runs));
        let Some(end) = ends.max() else { return };
        self.length.last = self.length.last.max(end);
        self.length.since.get_or_insert(end);
    }

    fn lasting<'a>(&'a self, parts: &'a [Part]) -> Vec<(&'a Stream, &'a Part)> {
        let lasts = |s: &&Stream| matches!(s.medium, Medium::Video | Medium::Audio) && s.readable && s.known;
        parts.iter().filter_map(|p| Some((self.streams.iter().filter(lasts).find(|s| s.id == p.track)?, p))).collect()
    }

    /// Nästa låda. Är det dags att läsa slutet, eller är det läst? Då har vi hoppat.
    pub(super) fn turn_to_end(&mut self, head: &Head) -> bool {
        if let Step::Length(look) = &self.seeking.step {
            return look.is_past(self.position) && self.end_seen();
        }
        let Some(total) = self.length.total.filter(|&t| t > self.position) else { return false };
        let read = self.length.since.is_some_and(|s| self.length.last - s >= AHEAD);
        let wanted = &head.kind == b"moof" && self.fragmented && self.duration.is_none() && !self.length.asked;
        if !wanted || !read || self.seeking.active() || self.main().is_none() {
            return false;
        }
        self.length.asked = true;
        let look = Look { resume: self.position, from: 0, until: u64::MAX, ends: Vec::new(), index: Vec::new(), indexed: false };
        self.look_from(look, TAIL, total);
        true
    }

    fn look_from(&mut self, mut look: Look, from: u64, total: u64) {
        look.from = from;
        let at = total.saturating_sub(from).max(look.resume);
        self.go(at);
        self.searching = at > look.resume;
        self.seeking.step = Step::Length(look);
    }

    /// En bit nära slutet.
    pub(super) fn end_part(&mut self, offset: u64, parts: &[Part]) {
        let Step::Length(look) = &self.seeking.step else { return };
        let mut ends = Vec::new();
        for (stream, part) in self.lasting(parts) {
            let Some(end) = stream.end_of(&part.runs) else { continue };
            if part.timed {
                ends.push((stream.id, end));
            } else if let Some(entry) = look.index.iter().find(|i| i.0 == stream.id && i.2 == offset)
                && let Some(first) = part.runs.first().and_then(Run::next).and_then(|s| stream.ready(s, &stream.edits[0]))
            {
                // Bitarna säger inte när de börjar, men det gör registret.
                let time = stream.ticks(entry.1.min(1 << 60) as i64, &stream.edits[0]);
                ends.push((stream.id, time + end - first.pts));
            }
        }
        if let Step::Length(look) = &mut self.seeking.step {
            look.ends.extend(ends);
        }
    }

    /// Registret ligger sist, så nu är allt efter där vi började läst.
    pub(super) fn end_index(&mut self, mfra: &[u8]) {
        self.length.open = false;
        let index = self.streams.iter().filter_map(|s| {
            fragment::random_access(mfra, s.id).into_iter().max_by_key(|e| e.1).map(|e| (s.id, e.0, e.1))
        });
        let index: Vec<_> = index.collect();
        if let Step::Length(look) = &mut self.seeking.step {
            look.index = index;
        }
        self.end_seen();
    }

    /// Räcker det som är läst? Annars letas det tidigare i filen. Alltid sant.
    pub(super) fn end_seen(&mut self) -> bool {
        let Step::Length(mut look) = std::mem::take(&mut self.seeking.step) else { return true };
        let total = self.length.total.unwrap_or(0);
        let id = |at: Option<usize>| at.map(|at| self.streams[at].id);
        let (main, sound) = (id(self.main()), id(self.pick(Medium::Audio)));
        let seen = |id: Option<u32>| id.is_none_or(|id| look.ends.iter().any(|e| e.0 == id));
        let split = self.seeking.split && look.from < APART;
        if !seen(main) || split && !seen(sound) {
            let place = |id: Option<u32>| look.index.iter().find(|i| Some(i.0) == id).map(|i| i.2);
            let near = place(sound).filter(|&p| p >= total.saturating_sub(MOST_TAIL));
            let place = place(main).map(|p| near.map_or(p, |n| n.min(p))).filter(|&p| p >= look.resume && p < total);
            if let Some(place) = place.filter(|_| !look.indexed) {
                (look.indexed, look.until) = (true, u64::MAX);
                self.go(place);
                self.seeking.step = Step::Length(look);
                return true;
            }
            if look.from < MOST_TAIL && total.saturating_sub(look.from) > look.resume {
                look.until = total - look.from;
                let from = look.from * 8;
                self.look_from(look, from.min(MOST_TAIL), total);
                return true;
            }
        }
        // Fanns inte bilden får det vara osagt, hellre än för kort.
        if seen(main) {
            let last = look.ends.iter().map(|e| e.1).max().unwrap_or(0).max(self.length.last);
            self.duration = u64::try_from(last).ok().filter(|&l| l > 0);
        }
        self.go(look.resume);
        true
    }

    /// Allt som finns är läst, men det kan komma mer.
    pub(super) fn end_waits(&mut self) {
        if self.length.total.is_some() {
            self.duration = u64::try_from(self.length.last).ok().filter(|&l| l > 0).or(self.duration);
        }
    }

    /// Filen är större nu. Slutet är inte läst igen, så längden är en gissning efter storleken.
    pub(super) fn lengthen(&mut self, total: u64) {
        let Some(old) = self.length.total.filter(|&old| old > 0 && total > old) else { return };
        self.length.total = Some(total);
        self.duration = self.duration.map(|d| (d as f64 * total as f64 / old as f64) as u64);
    }

    /// Allt är läst, rakt fram.
    pub(super) fn end_came(&mut self) {
        if self.mode == Mode::Walk && self.fragmented && self.duration.is_none() && self.length.total.is_some() {
            self.duration = u64::try_from(self.length.last).ok().filter(|&l| l > 0);
        }
    }
}

impl Stream {
    /// När det sista i körningarna har synts eller hörts klart, i filmens tid.
    fn end_of(&self, runs: &[Run]) -> Option<i64> {
        let edit = self.edits.first()?;
        let mut end = None;
        for run in runs {
            let mut run = run.clone();
            while let Some(sample) = run.next() {
                run.pass(&sample);
                end = end.max(self.ready(sample, edit).map(|r| r.pts + r.duration as i64));
            }
        }
        end
    }
}
