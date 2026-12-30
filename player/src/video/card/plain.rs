//! VP9 and AV1 on a GPU. Their software decoders take the stream as it
//! is, so when software takes over it gets the data of the pictures, and not the headers.
use std::collections::VecDeque;
use std::marker::PhantomData;
use std::sync::Arc;

use super::backlog::Start;
use super::hybrid::Out;
use super::streams::{Step, Stream};
use super::track::{Reply, Waker};
use super::{Codec, Engine, Fault};
use crate::demux::ColourInfo;
use crate::video::budget::Budget;
use crate::video::{Pixels, av1, vp9};

/// An event from the front end.
pub enum Event<P, S> {
    Decode(Arc<P>),
    Show(S),
    Free(u32),
    /// Something is missing in the stream here.
    Lost,
}

/// The software decoder.
pub trait Core: Default {
    type Frame;
    fn push(&mut self, data: &[u8], pts: Option<u64>);
    fn lose(&mut self);
    fn finish(&mut self);
    fn waiting(&self) -> usize;
    fn ready(&self) -> bool;
    fn next(&mut self, wait: bool) -> Option<Self::Frame>;
    fn set_waker(&mut self, waker: Waker);
    fn budget(&mut self) -> &mut Budget;
}

/// A kind of stream: the front end, the software and what they say.
pub trait Plain {
    const CODEC: Codec;
    type Front: Default;
    type Coded;
    type Shown: Clone;
    type Core: Core;

    fn next(front: &mut Self::Front) -> Option<Event<Self::Coded, Self::Shown>>;
    fn id(picture: &Self::Coded) -> u32;
    fn data(picture: &Self::Coded) -> (&[u8], Option<u64>);
    /// It is possible to start at the picture.
    fn key(picture: &Self::Coded) -> bool;
    /// The pictures it fetches from. `None` when the picture is not intact.
    fn refs(picture: &Self::Coded) -> Option<Vec<u32>>;
    fn submit(engine: &mut dyn Engine, picture: &Self::Coded, reply: Reply) -> Result<(), Fault>;
    fn shown(shown: &Self::Shown) -> u32;
    /// What asked for a picture that is already decoded.
    fn again(shown: &Self::Shown) -> Option<(&[u8], Option<u64>)>;
    fn out(shown: &Self::Shown, pixels: Option<Pixels>, broken: bool, file: Option<ColourInfo>) -> Out;
    fn frame(frame: <Self::Core as Core>::Frame, file: Option<ColourInfo>) -> Out;
}

/// Such a stream, for `Hybrid`.
pub struct Whole<C>(PhantomData<C>);

impl<C: Plain> Stream for Whole<C> {
    const CODEC: Codec = C::CODEC;
    type Front = C::Front;
    type Event = Event<C::Coded, C::Shown>;
    type Picture = Arc<C::Coded>;
    type Shown = C::Shown;
    type Soft = Soft<C>;

    fn next(front: &mut Self::Front) -> Option<Self::Event> {
        C::next(front)
    }

    fn step(event: &Self::Event) -> Step<'_, Self> {
        match event {
            Event::Decode(picture) => Step::Decode(picture),
            Event::Show(shown) => Step::Show(shown),
            Event::Free(id) => Step::Free(*id),
            Event::Lost => Step::Nothing,
        }
    }

    fn number(picture: &Self::Picture) -> u32 {
        C::id(picture)
    }

    fn size(picture: &Self::Picture) -> usize {
        C::data(picture).0.len()
    }

    fn start(picture: &Self::Picture) -> Start {
        if C::key(picture) { Start::Yes } else { Start::No }
    }

    fn refs(picture: &Self::Picture) -> Option<Vec<u32>> {
        C::refs(picture)
    }

    fn submit(engine: &mut dyn Engine, fields: &[&Self::Picture], reply: Reply) -> Result<(), Fault> {
        C::submit(engine, fields[0], reply)
    }

    fn id(shown: &Self::Shown) -> u32 {
        C::shown(shown)
    }

    fn again(shown: &Self::Shown) -> Option<&[u8]> {
        C::again(shown).map(|again| again.0)
    }

    fn out(shown: &Self::Shown, pixels: Option<Pixels>, broken: bool, file: Option<ColourInfo>) -> Out {
        C::out(shown, pixels, broken, file)
    }

    fn front(soft: &mut Self::Soft) -> &mut Self::Front {
        &mut soft.front
    }

    fn fed(soft: &mut Self::Soft) {
        soft.advance();
    }

    fn finish(soft: &mut Self::Soft) {
        soft.finish();
    }

    fn set_waker(soft: &mut Self::Soft, waker: Waker) {
        soft.set_waker(waker);
    }

    fn ready(soft: &Self::Soft) -> bool {
        soft.core.ready()
    }

    fn soft_next(soft: &mut Self::Soft, wait: bool, file: Option<ColourInfo>) -> Option<Out> {
        soft.next(wait, file)
    }

    fn resume(soft: &mut Self::Soft, front: Self::Front, events: VecDeque<Self::Event>) {
        soft.resume(front, events);
    }

    fn pause(soft: &mut Self::Soft) {
        soft.pause = true;
    }

    fn release(soft: &mut Self::Soft) -> Option<(Self::Front, VecDeque<Self::Event>)> {
        soft.release()
    }
}

/// How many pictures may wait to be fetched.
const WAITING: usize = 32;

pub struct Soft<C: Plain> {
    front: C::Front,
    core: C::Core,
    waker: Option<Waker>,
    /// What is to be decoded before what the front end has.
    events: VecDeque<Event<C::Coded, C::Shown>>,
    /// Whether the waiting pictures are to be shown: one that is already shown can be decoded again.
    shown: VecDeque<bool>,
    /// The latest picture came out of the decoder.
    made: bool,
    pause: bool,
    stopped: bool,
}

impl<C: Plain> Default for Soft<C> {
    fn default() -> Self {
        Self { front: C::Front::default(), core: C::Core::default(), waker: None, events: VecDeque::new(), shown: VecDeque::new(), made: false, pause: false, stopped: false }
    }
}

impl<C: Plain> Soft<C> {
    fn push(&mut self, (data, pts): (&[u8], Option<u64>), show: bool) {
        self.core.push(data, pts);
        self.made = self.core.waiting() > self.shown.len();
        while self.shown.len() < self.core.waiting() {
            self.shown.push_back(show);
        }
    }

    pub fn advance(&mut self) {
        while !self.stopped && self.shown.len() < WAITING {
            let Some(event) = self.events.pop_front().or_else(|| C::next(&mut self.front)) else { break };
            match &event {
                Event::Decode(picture) if self.pause && C::key(picture) => {
                    self.stopped = true;
                    self.events.push_front(event);
                }
                Event::Decode(picture) => self.push(C::data(picture), false),
                Event::Show(shown) => match C::again(shown) {
                    Some(again) => self.push(again, true),
                    None => {
                        if let Some(last) = self.shown.back_mut().filter(|_| self.made) {
                            *last = true;
                        }
                    }
                },
                Event::Free(_) => {}
                Event::Lost => self.core.lose(),
            }
        }
    }

    pub fn finish(&mut self) {
        self.advance();
        self.core.finish();
    }

    pub fn budget(&mut self) -> &mut Budget {
        self.core.budget()
    }

    pub fn set_waker(&mut self, waker: Waker) {
        self.core.set_waker(waker.clone());
        self.waker = Some(waker);
    }

    pub fn next(&mut self, wait: bool, file: Option<ColourInfo>) -> Option<Out> {
        loop {
            self.advance();
            let frame = self.core.next(wait)?;
            if self.shown.pop_front() == Some(true) {
                return Some(C::frame(frame, file));
            }
        }
    }

    pub fn resume(&mut self, front: C::Front, events: VecDeque<Event<C::Coded, C::Shown>>) {
        let most = self.core.budget().most;
        *self = Self { front, events, waker: self.waker.take(), ..Self::default() };
        self.core.budget().most = most;
        if let Some(waker) = &self.waker {
            self.core.set_waker(waker.clone());
        }
        self.advance();
    }

    pub fn release(&mut self) -> Option<(C::Front, VecDeque<Event<C::Coded, C::Shown>>)> {
        if !self.stopped || !self.shown.is_empty() {
            return None;
        }
        (self.stopped, self.pause) = (false, false);
        Some((std::mem::take(&mut self.front), std::mem::take(&mut self.events)))
    }
}

/// VP9.
pub struct Vp9;

pub struct Vp9Core(vp9::Decoder);

impl Default for Vp9Core {
    fn default() -> Self {
        let mut decoder = vp9::Decoder::new();
        decoder.set_threads(std::thread::available_parallelism().map_or(1, |n| n.get()).min(16));
        Self(decoder)
    }
}

impl Core for Vp9Core {
    type Frame = vp9::Frame;

    fn push(&mut self, data: &[u8], pts: Option<u64>) {
        self.0.push_frame(data, pts);
    }

    fn lose(&mut self) {
        self.0.discontinuity();
    }

    fn finish(&mut self) {
        self.0.finish();
    }

    fn waiting(&self) -> usize {
        self.0.waiting()
    }

    fn ready(&self) -> bool {
        self.0.ready()
    }

    fn next(&mut self, wait: bool) -> Option<Self::Frame> {
        if wait { self.0.next() } else { self.0.poll() }
    }

    fn set_waker(&mut self, waker: Waker) {
        self.0.set_waker(waker);
    }

    fn budget(&mut self) -> &mut Budget {
        &mut self.0.budget
    }
}

impl Plain for Vp9 {
    const CODEC: Codec = Codec::Vp9;
    type Front = vp9::Frontend;
    type Coded = vp9::Coded;
    type Shown = vp9::Shown;
    type Core = Vp9Core;

    fn next(front: &mut Self::Front) -> Option<Event<Self::Coded, Self::Shown>> {
        front.next()
    }

    fn id(picture: &Self::Coded) -> u32 {
        picture.id
    }

    fn data(picture: &Self::Coded) -> (&[u8], Option<u64>) {
        (&picture.data, picture.pts)
    }

    fn key(picture: &Self::Coded) -> bool {
        picture.header.key
    }

    fn refs(picture: &Self::Coded) -> Option<Vec<u32>> {
        if picture.broken {
            return None;
        }
        picture.refs().into_iter().collect()
    }

    fn submit(engine: &mut dyn Engine, picture: &Self::Coded, reply: Reply) -> Result<(), Fault> {
        engine.vp9(picture, reply)
    }

    fn shown(shown: &Self::Shown) -> u32 {
        shown.id
    }

    fn again(shown: &Self::Shown) -> Option<(&[u8], Option<u64>)> {
        shown.again.as_deref().map(|data| (data, shown.pts))
    }

    fn out(shown: &Self::Shown, pixels: Option<Pixels>, broken: bool, file: Option<ColourInfo>) -> Out {
        let broken = broken || shown.broken;
        let h = &shown.coded.header;
        let look = vp9::Look { format: h.format, render: h.render, colour: h.colour, full_range: h.full_range, described: file };
        let key = h.key && shown.again.is_none();
        let picture = pixels.map(|pixels| look.picture(pixels, shown.pts, key, broken));
        Out { time: shown.pts, rate: (0, 1), picture, broken, torn: false, field: None }
    }

    fn frame(mut frame: vp9::Frame, file: Option<ColourInfo>) -> Out {
        frame.described = file;
        Out { time: frame.pts, rate: (0, 1), broken: frame.damaged, picture: Some(frame.picture()), torn: false, field: None }
    }
}

/// AV1.
pub struct Av1;

pub struct Av1Core(av1::Decoder);

impl Default for Av1Core {
    fn default() -> Self {
        let threads = std::thread::available_parallelism().map_or(1, |n| n.get()).min(16);
        // With layers the front end has already chosen which ones are to be shown.
        Self(av1::Decoder::new(av1::Settings { threads, all_layers: true, ..Default::default() }))
    }
}

impl Core for Av1Core {
    type Frame = av1::Frame;

    fn push(&mut self, data: &[u8], pts: Option<u64>) {
        self.0.push(data, pts);
    }

    fn lose(&mut self) {
        self.0.discontinuity();
    }

    fn finish(&mut self) {
        self.0.finish();
    }

    fn waiting(&self) -> usize {
        self.0.waiting()
    }

    fn ready(&self) -> bool {
        self.0.ready()
    }

    fn next(&mut self, wait: bool) -> Option<Self::Frame> {
        if wait { self.0.next() } else { self.0.poll() }
    }

    fn set_waker(&mut self, waker: Waker) {
        self.0.set_waker(waker);
    }

    fn budget(&mut self) -> &mut Budget {
        &mut self.0.budget
    }
}

impl Plain for Av1 {
    const CODEC: Codec = Codec::Av1;
    type Front = av1::Frontend;
    type Coded = av1::Coded;
    type Shown = av1::Shown;
    type Core = Av1Core;

    fn next(front: &mut Self::Front) -> Option<Event<Self::Coded, Self::Shown>> {
        front.next()
    }

    fn id(picture: &Self::Coded) -> u32 {
        picture.id
    }

    fn data(picture: &Self::Coded) -> (&[u8], Option<u64>) {
        (&picture.data, picture.pts)
    }

    fn key(picture: &Self::Coded) -> bool {
        // One that is shown later does not replace all references.
        picture.header.frame_type == av1::consts::KEY_FRAME && picture.header.show_frame
    }

    fn refs(picture: &Self::Coded) -> Option<Vec<u32>> {
        if picture.broken {
            return None;
        }
        picture.refs().into_iter().map(|held| held.map(|held| held.id)).collect()
    }

    fn submit(engine: &mut dyn Engine, picture: &Self::Coded, reply: Reply) -> Result<(), Fault> {
        engine.av1(picture, reply)
    }

    fn shown(shown: &Self::Shown) -> u32 {
        shown.id
    }

    fn again(shown: &Self::Shown) -> Option<(&[u8], Option<u64>)> {
        shown.again.as_deref().map(|data| (data, shown.pts))
    }

    fn out(shown: &Self::Shown, pixels: Option<Pixels>, broken: bool, file: Option<ColourInfo>) -> Out {
        av1::shown(shown, pixels, broken, file)
    }

    fn frame(frame: av1::Frame, file: Option<ColourInfo>) -> Out {
        av1::out(frame, file)
    }
}
