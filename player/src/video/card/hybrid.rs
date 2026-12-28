//! Kortet så länge det går, och annars programvaran.
use std::collections::VecDeque;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::time::{Duration, Instant};

use super::streams::Stream;
use super::track::{Track, Waker};
use super::{Choice, Fault, Maker, Route, TIRED};
use crate::demux::ColourInfo;
use crate::video::Picture;

/// En bild på tur att visas, från vem som än avkodade den.
pub struct Out {
    pub time: Option<u64>,
    pub rate: (u32, u32),
    /// `None` när kortet aldrig fick bilden, för att den inte är hel.
    pub picture: Option<Picture>,
    pub broken: bool,
    /// Felet är bildens eget, och inte bara ärvt.
    pub torn: bool,
    /// Bilden är ett ensamt fält, och i så fall om det är det övre.
    pub field: Option<bool>,
}

pub struct Hybrid<C: Stream> {
    pub soft: C::Soft,
    track: Option<Track<C>>,
    maker: Option<(Maker, Duration)>,
    waker: Option<Waker>,
    /// När kortet ska provas igen, och hur många gånger det har försvunnit.
    retry: Option<Instant>,
    losses: u32,
    /// Strömmen är slut.
    ended: bool,
    news: VecDeque<Route>,
    /// Programvaran ska aldrig ta över, och varför kortet i så fall slutade.
    only: bool,
    pub lost: Option<Fault>,
    /// Någon annan avkodar än nyss, och har inte de äldre bilderna.
    moved: bool,
    pub described: Option<ColourInfo>,
}

impl<C: Stream> Hybrid<C> {
    pub fn new(soft: C::Soft) -> Self {
        Self { soft, track: None, maker: None, waker: None, retry: None, losses: 0, ended: false, news: VecDeque::new(), only: false, lost: None, moved: false, described: None }
    }

    /// Avkodar på kortet härifrån, om det går. Ska komma före första paketet.
    pub fn use_card(&mut self, choice: &Choice) {
        self.maker = choice.maker();
        self.only = matches!(choice, Choice::Only(_));
        if self.maker.is_some() {
            let front = std::mem::take(C::front(&mut self.soft));
            self.start(front, VecDeque::new());
        }
    }

    fn start(&mut self, front: C::Front, events: VecDeque<C::Event>) {
        let Some((maker, _)) = &self.maker else { return C::resume(&mut self.soft, front, events) };
        self.moved = true;
        let made = catch_unwind(AssertUnwindSafe(|| maker(C::CODEC)));
        match made.unwrap_or_else(|_| Err(Fault::Gone("fel i vår kod för kortet".into()))) {
            Ok(engine) => {
                self.news.push_back(Route { card: Some(engine.name()), why: String::new() });
                let mut track = Track::new(front, events, engine, self.waker.clone());
                track.ended = self.ended;
                self.track = Some(track);
            }
            Err(fault) if self.only => self.lost = Some(fault),
            Err(fault) => {
                C::resume(&mut self.soft, front, events);
                self.leave(fault);
            }
        }
    }

    /// Programvaran tar över.
    fn leave(&mut self, fault: Fault) {
        self.moved = true;
        if self.only {
            self.track = None;
            self.lost = Some(fault);
            return;
        }
        self.retry = match &fault {
            Fault::Never(_) | Fault::Missing(_) => None,
            Fault::Gone(_) => {
                self.losses += 1;
                let wait = self.maker.as_ref().map_or(Duration::ZERO, |maker| maker.1);
                Some(Instant::now() + wait * (1 << (self.losses - 1).min(6)))
            }
        };
        self.news.push_back(Route { card: None, why: fault.why().into() });
        if let Some(track) = self.track.take() {
            let (front, events) = track.end();
            C::resume(&mut self.soft, front, events);
            if self.ended {
                C::finish(&mut self.soft);
            }
        }
    }

    /// Kortet har inte gett en hel bild på länge: låt programvaran försöka.
    /// Falskt när det redan är den som avkodar.
    pub fn give_up(&mut self) -> bool {
        let used = self.track.is_some();
        if used {
            self.leave(Fault::Gone(TIRED.into()));
        }
        used
    }

    /// Har avkodningen flyttat sedan sist?
    pub fn moved(&mut self) -> bool {
        std::mem::take(&mut self.moved)
    }

    /// Vem som avkodar, ett byte i taget sedan sist.
    pub fn news(&mut self) -> Option<Route> {
        let path = |track: &mut Track<C>| Some(Route { card: Some(String::new()), why: track.paths.pop_front()? });
        self.news.pop_front().or_else(|| path(self.track.as_mut()?))
    }

    pub fn set_waker(&mut self, waker: Waker) {
        if let Some(track) = &mut self.track {
            track.set_waker(waker.clone());
        }
        C::set_waker(&mut self.soft, waker.clone());
        self.waker = Some(waker);
    }

    /// Matar förledet, vem som än avkodar.
    pub fn feed(&mut self, f: impl FnOnce(&mut C::Front)) {
        self.ended = false;
        if self.lost.is_some() {
            return;
        }
        match &mut self.track {
            Some(track) => {
                track.ended = false;
                f(&mut track.front);
                track.advance();
            }
            None => {
                f(C::front(&mut self.soft));
                C::fed(&mut self.soft);
            }
        }
    }

    pub fn finish(&mut self, f: impl FnOnce(&mut C::Front)) {
        self.ended = true;
        if self.lost.is_some() {
            return;
        }
        match &mut self.track {
            Some(track) => {
                f(&mut track.front);
                track.ended = true;
            }
            None => C::finish(&mut self.soft),
        }
    }

    pub fn ready(&self) -> bool {
        self.track.as_ref().map_or_else(|| C::ready(&self.soft), |track| track.ready())
    }

    /// Nästa bild i visningsordning, hel eller inte.
    pub fn next(&mut self, wait: bool) -> Option<Out> {
        loop {
            if self.lost.is_some() {
                return None;
            }
            if let Some(track) = &mut self.track {
                let next = track.next(wait);
                if let Some(fault) = track.fault().filter(|_| next.is_none()) {
                    self.leave(fault);
                    continue;
                }
                let (shown, pixels, broken, torn) = next?;
                return Some(Out { torn, ..C::out(&shown, pixels, broken, self.described) });
            }
            if self.retry.is_some_and(|at| Instant::now() >= at) {
                self.retry = None;
                C::pause(&mut self.soft);
            }
            let next = C::soft_next(&mut self.soft, wait, self.described);
            if next.is_none()
                && let Some((front, events)) = C::release(&mut self.soft)
            {
                self.start(front, events);
                continue;
            }
            return next;
        }
    }
}
