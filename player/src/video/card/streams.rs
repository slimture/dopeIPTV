//! What differs between H.264 and HEVC for the one using a GPU.
use std::collections::VecDeque;

use super::backlog::Start;
use super::hybrid::Out;
use super::track::{Reply, Waker};
use super::{Codec, Engine, Fault};
use crate::demux::ColourInfo;
use crate::video::{Pixels, h264, hevc};

/// An event from the front end.
pub enum Step<'a, C: Stream> {
    Decode(&'a C::Picture),
    Show(&'a C::Shown),
    Free(u32),
    /// Only for software.
    Nothing,
}

pub trait Stream: Sized {
    const CODEC: Codec;
    type Front: Default;
    type Event;
    type Picture: Clone;
    type Shown: Clone;
    type Soft;

    fn next(front: &mut Self::Front) -> Option<Self::Event>;
    fn step(event: &Self::Event) -> Step<'_, Self>;
    fn number(picture: &Self::Picture) -> u32;
    fn size(picture: &Self::Picture) -> usize;
    fn start(picture: &Self::Picture) -> Start;
    /// The picture is a field, and the first or second in its frame.
    fn first(_: &Self::Picture) -> bool {
        false
    }
    fn second(_: &Self::Picture) -> bool {
        false
    }
    /// The pictures it fetches from. `None` when the picture is not intact.
    fn refs(picture: &Self::Picture) -> Option<Vec<u32>>;
    /// Is something missing in the picture, or does it build on something damaged?
    fn damaged(_picture: &Self::Picture) -> bool {
        false
    }
    fn submit(engine: &mut dyn Engine, fields: &[&Self::Picture], reply: Reply) -> Result<(), Fault>;
    fn id(shown: &Self::Shown) -> u32;
    /// What in the stream asked for a picture that is already decoded.
    fn again(_shown: &Self::Shown) -> Option<&[u8]> {
        None
    }
    fn out(shown: &Self::Shown, pixels: Option<Pixels>, broken: bool, file: Option<ColourInfo>) -> Out;

    // The software.
    fn front(soft: &mut Self::Soft) -> &mut Self::Front;
    /// The front end in the software has been given more.
    fn fed(soft: &mut Self::Soft);
    fn finish(soft: &mut Self::Soft);
    fn set_waker(soft: &mut Self::Soft, waker: Waker);
    fn ready(soft: &Self::Soft) -> bool;
    fn soft_next(soft: &mut Self::Soft, wait: bool, file: Option<ColourInfo>) -> Option<Out>;
    fn resume(soft: &mut Self::Soft, front: Self::Front, events: VecDeque<Self::Event>);
    /// Stop at the next picture that it is possible to start at.
    fn pause(soft: &mut Self::Soft);
    /// The front end and what is left, when the software has stopped and everything
    /// before is fetched.
    fn release(soft: &mut Self::Soft) -> Option<(Self::Front, VecDeque<Self::Event>)>;
}

pub struct H264;

impl Stream for H264 {
    const CODEC: Codec = Codec::H264;
    type Front = h264::Frontend;
    type Event = h264::Event;
    type Picture = h264::Picture;
    type Shown = h264::Shown;
    type Soft = h264::Decoder;

    fn next(front: &mut Self::Front) -> Option<Self::Event> {
        front.next()
    }

    fn step(event: &Self::Event) -> Step<'_, Self> {
        match event {
            h264::Event::Decode(picture) => Step::Decode(&**picture),
            h264::Event::Show(shown) => Step::Show(shown),
            h264::Event::Free(id) => Step::Free(*id),
        }
    }

    fn number(picture: &Self::Picture) -> u32 {
        picture.id
    }

    fn size(picture: &Self::Picture) -> usize {
        picture.data.len()
    }

    fn start(picture: &Self::Picture) -> Start {
        if picture.is_start() {
            Start::Yes
        } else if picture.kind == h264::Kind::I && !picture.second_field {
            Start::Perhaps
        } else {
            Start::No
        }
    }

    fn first(picture: &Self::Picture) -> bool {
        picture.structure != h264::Structure::Frame && !picture.second_field
    }

    fn second(picture: &Self::Picture) -> bool {
        picture.second_field
    }

    fn refs(picture: &Self::Picture) -> Option<Vec<u32>> {
        // A damaged picture works too, as long as it starts from the beginning and everything it
        // points at exists: the GPU itself fills in what is missing in it.
        let there = |r: &Option<h264::RefPic>| r.is_some_and(|r| !picture.refs[usize::from(r.index)].non_existing);
        let begins = picture.slices.first()?.header.first_mb_in_slice == 0;
        let whole = picture.trust != h264::Trust::Broken || begins && picture.slices.iter().all(|s| s.ref_lists.iter().flatten().all(there));
        whole.then(|| picture.used_refs())
    }

    fn damaged(picture: &Self::Picture) -> bool {
        picture.trust == h264::Trust::Broken
    }

    fn submit(engine: &mut dyn Engine, fields: &[&Self::Picture], reply: Reply) -> Result<(), Fault> {
        engine.h264(fields, reply)
    }

    fn id(shown: &Self::Shown) -> u32 {
        shown.id
    }

    fn out(shown: &Self::Shown, pixels: Option<Pixels>, broken: bool, file: Option<ColourInfo>) -> Out {
        let broken = broken || shown.trust == h264::Trust::Broken;
        let picture = pixels.map(|pixels| shown.picture(|at| pixels.at(at), broken, file));
        Out { time: shown.pts, rate: shown.sps.frame_rate().unwrap_or((25, 1)), picture, broken, torn: false, field: None }
    }

    fn front(soft: &mut Self::Soft) -> &mut Self::Front {
        soft.frontend_mut()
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
        soft.ready()
    }

    fn soft_next(soft: &mut Self::Soft, wait: bool, file: Option<ColourInfo>) -> Option<Out> {
        let output = if wait { soft.next() } else { soft.poll() }?;
        let mut picture = output.described(file);
        // A picture that builds on the wrong picture is damaged, also when everything could be decoded.
        picture.damaged = output.damaged || output.trust == h264::Trust::Broken;
        Some(Out { time: picture.pts, rate: picture.format.rate, broken: picture.damaged, torn: output.torn, picture: Some(picture), field: None })
    }

    fn resume(soft: &mut Self::Soft, front: Self::Front, events: VecDeque<Self::Event>) {
        soft.resume(front, events);
    }

    fn pause(soft: &mut Self::Soft) {
        soft.pause();
    }

    fn release(soft: &mut Self::Soft) -> Option<(Self::Front, VecDeque<Self::Event>)> {
        soft.release()
    }
}

pub struct Hevc;

impl Stream for Hevc {
    const CODEC: Codec = Codec::Hevc;
    type Front = hevc::Frontend;
    type Event = hevc::Event;
    type Picture = hevc::Picture;
    type Shown = hevc::Shown;
    type Soft = hevc::Decoder;

    fn next(front: &mut Self::Front) -> Option<Self::Event> {
        front.next()
    }

    fn step(event: &Self::Event) -> Step<'_, Self> {
        match event {
            hevc::Event::Decode(picture) => Step::Decode(&**picture),
            hevc::Event::Show(shown) => Step::Show(shown),
            hevc::Event::Free(id) => Step::Free(*id),
        }
    }

    fn number(picture: &Self::Picture) -> u32 {
        picture.id
    }

    fn size(picture: &Self::Picture) -> usize {
        picture.data.len()
    }

    fn start(picture: &Self::Picture) -> Start {
        if picture.irap {
            Start::Yes
        } else if picture.kind == hevc::Kind::I {
            Start::Perhaps
        } else {
            Start::No
        }
    }

    fn refs(picture: &Self::Picture) -> Option<Vec<u32>> {
        // As in H.264: a damaged picture works, if it starts from the beginning.
        if !picture.slices.first()?.header.first_slice_segment_in_pic {
            return None;
        }
        // The GPU gets the whole set, so everything in it must exist.
        let lists = [&picture.st_curr_before, &picture.st_curr_after, &picture.lt_curr];
        lists.into_iter().flatten().map(|&index| picture.refs[usize::from(index)].id).collect()
    }

    fn damaged(picture: &Self::Picture) -> bool {
        picture.trust == hevc::Trust::Broken
    }

    fn submit(engine: &mut dyn Engine, fields: &[&Self::Picture], reply: Reply) -> Result<(), Fault> {
        engine.hevc(fields[0], reply)
    }

    fn id(shown: &Self::Shown) -> u32 {
        shown.id
    }

    fn out(shown: &Self::Shown, pixels: Option<Pixels>, broken: bool, file: Option<ColourInfo>) -> Out {
        let broken = broken || shown.trust == hevc::Trust::Broken;
        let info = hevc::frame::FrameInfo::new(shown);
        let picture = pixels.map(|pixels| info.picture(hevc::format(&shown.sps), |at| pixels.at(at), broken, file));
        Out { time: shown.pts, rate: info.pace(), picture, broken, torn: false, field: info.field() }
    }

    fn front(soft: &mut Self::Soft) -> &mut Self::Front {
        soft.frontend()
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
        soft.ready()
    }

    fn soft_next(soft: &mut Self::Soft, wait: bool, file: Option<ColourInfo>) -> Option<Out> {
        let frame = if wait { soft.wait_frame() } else { soft.next_frame() }?;
        let broken = frame.damaged || frame.trust == hevc::Trust::Broken;
        let mut picture = frame.described(file);
        picture.damaged = broken;
        Some(Out { time: frame.pts, rate: frame.pace(), picture: Some(picture), broken, torn: frame.torn, field: frame.field() })
    }

    fn resume(soft: &mut Self::Soft, front: Self::Front, events: VecDeque<Self::Event>) {
        soft.resume(front, events);
    }

    fn pause(soft: &mut Self::Soft) {
        soft.pause();
    }

    fn release(soft: &mut Self::Soft) -> Option<(Self::Front, VecDeque<Self::Event>)> {
        soft.release()
    }
}
