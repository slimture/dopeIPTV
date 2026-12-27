//! VideoToolbox som ett grafikkort bland andra.
use super::{Codec, Engine, Fault, System};
use crate::video::card::{self, Reply};
use crate::video::{h264, hevc};

pub struct Card<S: System> {
    engine: Engine<S>,
    /// Bilderna ska ritas direkt när det går.
    direct: bool,
    /// Den senaste bilden är fält, som flätas ihop i datorns minne.
    fields: bool,
}

impl<S: System> Card<S> {
    /// `any`: även systemets programvara duger.
    pub fn new(system: S, codec: Codec, any: bool) -> Self {
        Self { engine: Engine::new(system, codec, !any), direct: false, fields: false }
    }

    fn note(&mut self, fields: bool) {
        self.fields = fields;
        self.engine.set_direct(self.direct && !fields);
    }
}

/// Varför den som ritar inte kan ta bilden som den är. Metal kan alltid det.
fn hinder() -> Option<&'static str> {
    #[cfg(target_os = "macos")]
    return crate::gl::iosurface::refused();
    #[cfg(not(target_os = "macos"))]
    None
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

    fn show_direct(&mut self) {
        self.direct = true;
    }

    fn path(&self) -> Option<String> {
        self.direct.then(|| match hinder().or(self.fields.then_some("den är sammanflätad")) {
            Some(why) => format!("bilden går genom datorns minne: {why}"),
            None => "bilden visas direkt från kortet".into(),
        })
    }

    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Result<(), Fault> {
        self.note(!fields[0].sps.frame_mbs_only);
        self.engine.h264(fields, answer(reply))
    }

    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Result<(), Fault> {
        let sps = &picture.sps;
        self.note(sps.vui.as_ref().is_some_and(|vui| vui.field_seq) || sps.ptl.interlaced_source && !sps.ptl.progressive_source);
        self.engine.hevc(picture, answer(reply))
    }
}
