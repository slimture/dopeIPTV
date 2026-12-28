//! Vad som syns när.
use super::{Content, Cue, Event, SECOND};
use std::collections::VecDeque;

/// Går tiden bakåt mer än så har strömmens klocka hoppat.
const JUMP: i64 = SECOND;
/// En text som är senare än så hör till en annan klocka.
const LATE: i64 = 5 * SECOND;
/// Så länge sparas sidor som inte syns mer.
const KEEP: i64 = 10 * SECOND;
const MAX_PAGES: usize = 1000;
const MAX_CUES: usize = 200_000;
const MAX_SAME: usize = 1000;
const MAX_BYTES: usize = 64 << 20;

/// Ungefär så mycket minne tar en text eller bild.
fn weight(cue: &Cue) -> usize {
    size_of::<Cue>() + match &cue.content {
        Content::Bitmap(b) => b.parts.iter().map(|p| p.pixels.len() + p.palette.len() * 4).sum::<usize>(),
        Content::Text(t) => t.lines.iter().map(|l| size_of_val(l) + l.spans.iter().map(|s| size_of_val(s) + s.text.len()).sum::<usize>()).sum(),
    }
}

struct Page {
    start: i64,
    /// Saknas när skärmen är tom.
    cue: Option<Cue>,
    /// Klockan har passerat början.
    passed: bool,
}

/// Samlar det avkodarna ger och svarar på vad som syns vid en viss tid.
///
/// Hoppar man själv i filen: anropa `seek`. Hoppar klockan i en direktsändning
/// behövs inget. Texter från den nya klockan väntar då tills bilden också är där.
#[derive(Default)]
pub struct Timeline {
    /// Texter med eget slut, i ordning efter början.
    cues: Vec<Cue>,
    /// Så mycket minne tar de, ungefär.
    bytes: usize,
    /// Den längsta av dem, så att bara några behöver gås igenom.
    longest: i64,
    /// Sidor där den senaste ersätter den förra. En lista per klocka: den
    /// första är den som visas, och den sista är den som fylls på.
    pages: VecDeque<Vec<Page>>,
    shown: Option<i64>,
}

impl Timeline {
    pub fn new() -> Self {
        Self::default()
    }

    /// Av en hel fil.
    pub fn of(cues: Vec<Cue>) -> Self {
        let mut line = Self::new();
        line.extend(cues.into_iter().map(Event::Cue));
        line
    }

    pub fn extend(&mut self, events: impl IntoIterator<Item = Event>) {
        for event in events {
            self.push(event);
        }
    }

    pub fn push(&mut self, event: Event) {
        match event {
            Event::Cue(cue) => self.add(cue),
            Event::Again(cue) => self.join(cue),
            Event::Page(cue) => self.page(Page { start: cue.start, cue: Some(cue), passed: false }),
            Event::Clear(start) => self.page(Page { start, cue: None, passed: false }),
        }
    }

    fn add(&mut self, cue: Cue) {
        let end = cue.end.unwrap_or(i64::MAX);
        if end <= cue.start {
            return;
        }
        let at = self.cues.partition_point(|c| c.start <= cue.start);
        // Efter ett hopp bakåt kommer samma texter en gång till. Bara så många
        // jämförs, så att en fil med allt på samma tid inte tar för lång tid.
        if self.cues[..at].iter().rev().take(MAX_SAME).take_while(|c| c.start == cue.start).any(|c| *c == cue) {
            return;
        }
        self.longest = self.longest.max(end.saturating_sub(cue.start));
        self.bytes += weight(&cue);
        self.cues.insert(at, cue);
        // Många tas på en gång: att ta bort den första flyttar alla andra.
        if self.cues.len() > MAX_CUES || self.bytes > MAX_BYTES {
            let mut gone = 0;
            while gone + 1 < self.cues.len() && (self.cues.len() - gone > MAX_CUES / 8 * 7 || self.bytes > MAX_BYTES / 8 * 7) {
                self.bytes -= weight(&self.cues[gone]);
                gone += 1;
            }
            self.cues.drain(..gone);
        }
    }

    /// Hänger ihop med samma text ur biten före eller efter, när den finns.
    fn join(&mut self, mut cue: Cue) {
        let end = |c: &Cue| c.end.unwrap_or(i64::MAX);
        let from = self.cues.partition_point(|c| c.start < cue.start.saturating_sub(self.longest));
        let to = self.cues.partition_point(|c| c.start <= end(&cue));
        let near = (from.min(to)..to).rev().take(MAX_SAME);
        let same: Vec<usize> = near.filter(|&n| end(&self.cues[n]) >= cue.start && self.cues[n].content == cue.content).collect();
        for n in same {
            let old = self.cues.remove(n);
            self.bytes -= weight(&old);
            cue.start = cue.start.min(old.start);
            cue.end = Some(end(&cue).max(end(&old))).filter(|e| *e != i64::MAX);
        }
        self.add(cue);
    }

    fn page(&mut self, page: Page) {
        let late = self.shown.is_some_and(|t| page.start < t.saturating_sub(LATE));
        let back = self.pages.back().and_then(|p| p.last()).is_some_and(|l| page.start < l.start.saturating_sub(JUMP));
        // Är den nya klockans lista redan börjad ska den fyllas på, inte delas.
        let begun = self.pages.len() > 1;
        if self.pages.is_empty() || back || late && !begun {
            self.pages.push_back(Vec::new());
        }
        let list = self.pages.back_mut().unwrap();
        // Den som kom sist har rätt.
        while list.last().is_some_and(|l| l.start >= page.start) {
            list.pop();
        }
        if let Some(last) = list.last_mut() {
            match (&mut last.cue, &page.cue) {
                (None, None) => return,
                // Samma sida en gång till: den gäller bara längre.
                (Some(old), Some(new)) if old.end.is_none_or(|e| e >= new.start) && old.content == new.content => {
                    old.end = new.end;
                    return;
                }
                _ => {}
            }
        }
        list.push(page);
        self.limit();
    }

    /// Skydd om ingen frågar efter texterna.
    fn limit(&mut self) {
        let size = |p: &Page| p.cue.as_ref().map_or(0, weight);
        let mut count: usize = self.pages.iter().map(Vec::len).sum();
        let mut bytes: usize = self.pages.iter().flatten().map(size).sum();
        while count > MAX_PAGES || bytes > MAX_BYTES && count > 1 {
            let first = self.pages.front_mut().unwrap();
            if first.is_empty() {
                self.pages.pop_front();
                continue;
            }
            bytes -= size(&first.remove(0));
            count -= 1;
        }
    }

    /// Efter ett hopp i filen. Texter med eget slut stämmer ändå och sparas:
    /// den man hoppar mitt in i kommer inte en gång till.
    pub fn seek(&mut self) {
        self.pages.clear();
        self.shown = None;
    }

    /// Ett annat spår: glöm allt.
    pub fn clear(&mut self) {
        *self = Self::default();
    }

    /// Det som syns vid `time`, det som ska ligga underst först.
    pub fn visible(&mut self, time: i64) -> Vec<&Cue> {
        self.follow(time);
        let mut found: Vec<&Cue> = Vec::new();
        if let Some((page, _)) = self.current(time)
            && let Some(cue) = &page.cue
            && cue.end.is_none_or(|e| e > time)
        {
            found.push(cue);
        }
        found.extend(self.active(time));
        found.sort_by_key(|c| match &c.content {
            Content::Text(t) => t.layer,
            Content::Bitmap(_) => 0,
        });
        found
    }

    /// Nästa tid efter `time` då något ändras, av det som är känt nu.
    pub fn next_change(&self, time: i64) -> Option<i64> {
        let page = self.current(time);
        let list = self.pages.front().map_or(&[][..], |p| p);
        let next_page = list.get(list.partition_point(|p| p.start <= time)).map(|p| p.start);
        let page_end = page.and_then(|(p, _)| p.cue.as_ref()?.end);
        let next_cue = self.cues.get(self.cues.partition_point(|c| c.start <= time)).map(|c| c.start);
        let cue_end = self.active(time).filter_map(|c| c.end).min();
        [next_page, page_end, next_cue, cue_end].into_iter().flatten().filter(|&t| t > time).min()
    }

    fn active(&self, time: i64) -> impl Iterator<Item = &Cue> {
        let from = self.cues.partition_point(|c| c.start < time.saturating_sub(self.longest));
        let to = self.cues.partition_point(|c| c.start <= time);
        self.cues[from.min(to)..to].iter().filter(move |c| c.end.is_none_or(|e| e > time))
    }

    fn current(&self, time: i64) -> Option<(&Page, usize)> {
        let list = self.pages.front()?;
        let at = list.partition_point(|p| p.start <= time).checked_sub(1)?;
        Some((&list[at], at))
    }

    /// Håller reda på vilken klocka som gäller, och städar.
    fn follow(&mut self, time: i64) {
        if self.shown.is_some_and(|t| time < t.saturating_sub(JUMP)) {
            if self.pages.len() > 1 {
                self.pages.pop_front();
            } else if let Some(list) = self.pages.front_mut() {
                // Det som visats är från den gamla klockan.
                list.retain(|p| p.start <= time || !p.passed);
            }
        }
        self.shown = Some(time);
        // Den nya klockan har gått förbi den gamla: det var bara ett hack.
        while self.pages.len() > 1 {
            let last = self.pages[0].last().map_or(i64::MIN, |p| p.start);
            let caught_up = |p: &Page| p.start <= time && p.start >= last && p.start >= time.saturating_sub(LATE);
            if self.pages[1].iter().any(caught_up) {
                self.pages.pop_front();
            } else {
                break;
            }
        }
        let Some((_, at)) = self.current(time) else { return };
        let list = self.pages.front_mut().unwrap();
        list[..=at].iter_mut().for_each(|p| p.passed = true);
        let old = list.partition_point(|p| p.start <= time.saturating_sub(KEEP));
        list.drain(..old.saturating_sub(1));
    }
}
