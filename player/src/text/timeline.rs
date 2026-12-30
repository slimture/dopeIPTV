//! What is shown when.
use super::{Content, Cue, Event, SECOND};
use std::collections::VecDeque;

/// If time goes back more than this the stream's clock has jumped.
const JUMP: i64 = SECOND;
/// A text later than this belongs to another clock.
const LATE: i64 = 5 * SECOND;
/// How long pages that are no longer shown are kept.
const KEEP: i64 = 10 * SECOND;
const MAX_PAGES: usize = 1000;
const MAX_CUES: usize = 200_000;
const MAX_SAME: usize = 1000;
const MAX_BYTES: usize = 64 << 20;

/// About how much memory a text or picture takes.
fn weight(cue: &Cue) -> usize {
    size_of::<Cue>() + match &cue.content {
        Content::Bitmap(b) => b.parts.iter().map(|p| p.pixels.len() + p.palette.len() * 4).sum::<usize>(),
        Content::Text(t) => t.lines.iter().map(|l| size_of_val(l) + l.spans.iter().map(|s| size_of_val(s) + s.text.len()).sum::<usize>()).sum(),
    }
}

struct Page {
    start: i64,
    /// Missing when the screen is empty.
    cue: Option<Cue>,
    /// The clock has passed the start.
    passed: bool,
}

/// Collects what the decoders give and answers what is shown at a certain time.
///
/// If you seek in the file yourself: call `seek`. If the clock jumps in a live stream
/// nothing is needed. Texts from the new clock then wait until the picture is there too.
#[derive(Default)]
pub struct Timeline {
    /// Texts with an end of their own, ordered by start.
    cues: Vec<Cue>,
    /// About how much memory they take.
    bytes: usize,
    /// The longest of them, so that only a few need to be gone through.
    longest: i64,
    /// Pages where the latest replaces the previous one. One list per clock: the
    /// first is the one being shown, and the last is the one being filled.
    pages: VecDeque<Vec<Page>>,
    shown: Option<i64>,
}

impl Timeline {
    pub fn new() -> Self {
        Self::default()
    }

    /// From a whole file.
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
        // After a seek backward the same texts come once more. Only this many are
        // compared, so that a file with everything at the same time does not take too long.
        if self.cues[..at].iter().rev().take(MAX_SAME).take_while(|c| c.start == cue.start).any(|c| *c == cue) {
            return;
        }
        self.longest = self.longest.max(end.saturating_sub(cue.start));
        self.bytes += weight(&cue);
        self.cues.insert(at, cue);
        // Many are taken at once: removing the first one moves all the others.
        if self.cues.len() > MAX_CUES || self.bytes > MAX_BYTES {
            let mut gone = 0;
            while gone + 1 < self.cues.len() && (self.cues.len() - gone > MAX_CUES / 8 * 7 || self.bytes > MAX_BYTES / 8 * 7) {
                self.bytes -= weight(&self.cues[gone]);
                gone += 1;
            }
            self.cues.drain(..gone);
        }
    }

    /// Joins the same text from the segment before or after, when it exists.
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
        // If the new clock's list is already started it is to be filled, not split.
        let begun = self.pages.len() > 1;
        if self.pages.is_empty() || back || late && !begun {
            self.pages.push_back(Vec::new());
        }
        let list = self.pages.back_mut().unwrap();
        // The one that came last is right.
        while list.last().is_some_and(|l| l.start >= page.start) {
            list.pop();
        }
        if let Some(last) = list.last_mut() {
            match (&mut last.cue, &page.cue) {
                (None, None) => return,
                // The same page once more: it just applies longer.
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

    /// Protection in case no one asks for the texts.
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

    /// After a seek in the file. Texts with an end of their own are still right and are kept:
    /// the one you seek into the middle of does not come again.
    pub fn seek(&mut self) {
        self.pages.clear();
        self.shown = None;
    }

    /// Another track: forget everything.
    pub fn clear(&mut self) {
        *self = Self::default();
    }

    /// What is shown at `time`, with what goes at the back first.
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

    /// The next time after `time` when something changes, from what is known now.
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

    /// Keeps track of which clock applies, and cleans up.
    fn follow(&mut self, time: i64) {
        if self.shown.is_some_and(|t| time < t.saturating_sub(JUMP)) {
            if self.pages.len() > 1 {
                self.pages.pop_front();
            } else if let Some(list) = self.pages.front_mut() {
                // What has been shown is from the old clock.
                list.retain(|p| p.start <= time || !p.passed);
            }
        }
        self.shown = Some(time);
        // The new clock has gone past the old one: it was only a glitch.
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
