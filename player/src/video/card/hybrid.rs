//! The GPU as long as it works, and otherwise software.
use std::collections::VecDeque;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::time::{Duration, Instant};

use super::streams::Stream;
use super::track::{Track, Waker};
use super::{Choice, Fault, Maker, Route, TIRED};
use crate::demux::ColourInfo;
use crate::video::Picture;

/// A picture whose turn it is to be shown, whoever decoded it.
pub struct Out {
    pub time: Option<u64>,
    pub rate: (u32, u32),
    /// `None` when the GPU never got the picture, because it is not intact.
    pub picture: Option<Picture>,
    pub broken: bool,
    /// The error is the picture's own, and not just inherited.
    pub torn: bool,
    /// The picture is a single field, and if so whether it is the top one.
    pub field: Option<bool>,
}

pub struct Hybrid<C: Stream> {
    pub soft: C::Soft,
    track: Option<Track<C>>,
    maker: Option<(Maker, Duration)>,
    waker: Option<Waker>,
    /// When the GPU is to be tried again, and how many times it has disappeared.
    retry: Option<Instant>,
    losses: u32,
    /// The stream has ended.
    ended: bool,
    news: VecDeque<Route>,
    /// Software must never take over, and why the GPU stopped if it did.
    only: bool,
    pub lost: Option<Fault>,
    /// Something else decodes than a moment ago, and does not have the older pictures.
    moved: bool,
    pub described: Option<ColourInfo>,
}

impl<C: Stream> Hybrid<C> {
    pub fn new(soft: C::Soft) -> Self {
        Self { soft, track: None, maker: None, waker: None, retry: None, losses: 0, ended: false, news: VecDeque::new(), only: false, lost: None, moved: false, described: None }
    }

    /// Decodes on the GPU from here on, if possible. Must come before the first packet.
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
        match made.unwrap_or_else(|_| Err(Fault::Gone("an error in our code for the GPU".into()))) {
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

    /// Software takes over.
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

    /// The GPU has not given an intact picture for a long time: let software try.
    /// False when software is already the one decoding.
    pub fn give_up(&mut self) -> bool {
        let used = self.track.is_some();
        if used {
            self.leave(Fault::Gone(TIRED.into()));
        }
        used
    }

    /// Has the decoding moved since the last call?
    pub fn moved(&mut self) -> bool {
        std::mem::take(&mut self.moved)
    }

    /// Who decodes, one change at a time since the last call.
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

    /// Feeds the front end, whoever decodes.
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

    /// The next picture in display order, intact or not.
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
