//! VideoToolbox som ett grafikkort bland andra.
use super::{Codec, Engine, Fault, System};
use crate::video::card::{self, Reply};
use crate::video::{h264, hevc};

pub struct Card<S: System>(Engine<S>);

impl<S: System> Card<S> {
    /// `any`: även systemets programvara duger.
    pub fn new(system: S, codec: Codec, any: bool) -> Self {
        Self(Engine::new(system, codec, !any))
    }
}

fn answer(reply: Reply) -> super::Answer {
    Box::new(move |result| match result {
        Ok((pixels, sound)) => reply.done(pixels, sound),
        Err(fault) => reply.fail(fault),
    })
}

impl<S: System> card::Engine for Card<S> {
    fn name(&self) -> String {
        "VideoToolbox".into()
    }

    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Result<(), Fault> {
        self.0.h264(fields, answer(reply))
    }

    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Result<(), Fault> {
        self.0.hevc(picture, answer(reply))
    }
}
