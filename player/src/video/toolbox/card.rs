//! VideoToolbox as one GPU among others.
use super::{Codec, Engine, Fault, System};
use crate::video::card::{self, Reply};
use crate::video::{av1, h264, hevc, vp9};

pub struct Card<S: System> {
    engine: Engine<S>,
    /// The pictures are to be drawn directly when possible.
    direct: bool,
    /// The latest picture is fields, which are woven together in the computer's memory.
    fields: bool,
}

impl<S: System> Card<S> {
    /// `any`: the system's software decoder will do as well.
    pub fn new(system: S, codec: Codec, any: bool) -> Self {
        Self { engine: Engine::new(system, codec, !any), direct: false, fields: false }
    }

    fn note(&mut self, fields: bool) {
        self.fields = fields;
        self.engine.set_direct(self.direct && !fields);
    }
}

/// Why the one drawing cannot take the picture as it is. Metal always can.
fn hinder() -> Option<&'static str> {
    #[cfg(target_os = "macos")]
    return crate::gl::iosurface::refused();
    #[cfg(not(target_os = "macos"))]
    None
}

/// The computer's model and the system's version, like "MacBookPro18,3, 26.1 (25B78)".
#[cfg(target_vendor = "apple")]
pub fn version() -> String {
    use std::ffi::{CStr, c_char, c_int, c_void};
    unsafe extern "C" {
        fn sysctlbyname(name: *const c_char, old: *mut c_void, size: *mut usize, new: *const c_void, length: usize) -> c_int;
    }
    let read = |name: &CStr| {
        let mut text = [0u8; 64];
        let mut size = text.len();
        // SAFETY: `size` is as much as fits in `text`.
        let code = unsafe { sysctlbyname(name.as_ptr(), text.as_mut_ptr().cast(), &mut size, std::ptr::null(), 0) };
        let end = text.iter().position(|&b| b == 0).unwrap_or(text.len());
        if code == 0 { String::from_utf8_lossy(&text[..end]).into_owned() } else { "?".into() }
    };
    format!("{}, {} ({})", read(c"hw.model"), read(c"kern.osproductversion"), read(c"kern.osversion"))
}

#[cfg(not(target_vendor = "apple"))]
fn version() -> String {
    String::new()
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

    /// The decoder comes with the system.
    fn driver(&self) -> String {
        version()
    }

    fn show_direct(&mut self) {
        self.direct = true;
    }

    fn path(&self) -> Option<String> {
        self.direct.then(|| match hinder().or(self.fields.then_some("it is interlaced")) {
            Some(why) => format!("the picture goes through the computer's memory: {why}"),
            None => "the picture is shown straight from the GPU".into(),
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

    fn vp9(&mut self, picture: &vp9::Coded, reply: Reply) -> Result<(), Fault> {
        self.note(false);
        self.engine.vp9(picture, answer(reply))
    }

    fn av1(&mut self, picture: &av1::Coded, reply: Reply) -> Result<(), Fault> {
        self.note(false);
        self.engine.av1(picture, answer(reply))
    }
}
