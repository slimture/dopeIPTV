//! Decoding on the GPU: what is the same for all GPUs, and the switch to
//! software when the GPU is not enough.
//!
//! The stream is parsed here, once, and an `Engine` only decodes the pictures.
//! `Hybrid` chooses between the GPU and software.
mod backlog;
mod hybrid;
#[cfg(not(target_vendor = "apple"))]
#[doc(hidden)]
pub mod loan;
pub(super) mod lists;
#[cfg(not(target_vendor = "apple"))]
#[doc(hidden)]
pub mod numbers;
pub(super) mod pixels;
mod plain;
mod streams;
#[cfg(not(target_vendor = "apple"))]
#[doc(hidden)]
pub mod surfaces;
mod track;
pub mod trial;

use std::sync::Arc;
use std::time::Duration;

pub(super) use hybrid::{Hybrid, Out};
pub use plain::Event;
pub(super) use plain::{Av1, Vp9, Whole};
pub(super) use streams::{H264, Hevc};
pub use track::Reply;

use super::{av1, h264, hevc, vp9};

/// Which streams can be decoded on a GPU.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Codec {
    H264,
    Hevc,
    Vp9,
    Av1,
}

/// Why the GPU does not decode.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Fault {
    /// The GPU cannot handle the stream, or does not exist.
    Never(String),
    /// The GPU is lost, busy or hangs. It may go better later.
    Gone(String),
    /// The computer has no GPU, or none that can be reached.
    Missing(String),
}

/// Errors that the test of the GPU recognizes.
pub(super) const SILENT: &str = "the GPU does not answer";
const TIRED: &str = "too many broken pictures";

impl From<String> for Fault {
    fn from(why: String) -> Self {
        Self::Never(why)
    }
}

impl From<&str> for Fault {
    fn from(why: &str) -> Self {
        Self::Never(why.into())
    }
}

impl Fault {
    pub fn why(&self) -> &str {
        let (Self::Never(why) | Self::Gone(why) | Self::Missing(why)) = self;
        why
    }
}

/// A decoder on a GPU.
///
/// It gets one picture at a time, in decoding order, and only pictures whose
/// references it has already been given. The replies come in the same order, from any
/// thread. The order in which the pictures are shown is handled outside.
///
/// An error, directly or in the reply, means that the GPU is not used any more:
/// software then decodes everything that has not been shown again.
pub trait Engine: Send {
    /// The name of the GPU, for the log.
    fn name(&self) -> String;
    /// The driver and its version, as far as the system tells.
    fn driver(&self) -> String {
        String::new()
    }
    /// A frame, or both fields of a picture.
    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Result<(), Fault>;
    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Result<(), Fault>;

    fn vp9(&mut self, _picture: &vp9::Coded, _reply: Reply) -> Result<(), Fault> {
        Err(Fault::Never("VP9 is not decoded on the GPU".into()))
    }

    fn av1(&mut self, _picture: &av1::Coded, _reply: Reply) -> Result<(), Fault> {
        Err(Fault::Never("AV1 is not decoded on the GPU".into()))
    }

    /// The pictures are to be drawn directly from the GPU's memory, if the engine can do that. If it
    /// cannot for a picture, it leaves the pixels in system memory instead.
    fn show_direct(&mut self) {}

    /// How the latest picture reaches the screen, for the log. `None` when it is as usual.
    fn path(&self) -> Option<String> {
        None
    }

    /// How many finished pictures may wait to be fetched.
    fn waiting(&self) -> usize {
        WAITING
    }

    /// The whole stream goes in, and the pictures come out when the chip wants to: only when it has
    /// been given several, or after `finish`.
    fn streams(&self) -> bool {
        false
    }

    /// How many pictures the GPU may have in progress.
    fn busy(&self) -> usize {
        track::BUSY
    }

    /// The stream has ended, or is pausing.
    fn finish(&mut self) {}

    /// Somebody wants the next picture and it is not ready, or now it is.
    fn hurry(&mut self, _late: bool) {}

    /// A picture that is already decoded is to be shown again. Only for an engine that gets the whole
    /// stream; `data` is what asked for it.
    fn again(&mut self, _data: &[u8], _reply: Reply) -> Result<(), Fault> {
        Err(Fault::Never("the picture is not shown again on the GPU".into()))
    }
}

/// How many finished pictures may otherwise wait to be fetched.
pub(super) const WAITING: usize = 32;

/// Opens a GPU for a stream. Called again when a GPU that disappeared is to be
/// tried anew.
pub type Maker = Arc<dyn Fn(Codec) -> Result<Box<dyn Engine>, Fault> + Send + Sync>;

/// The first wait before a lost GPU is tried again. It is doubled every time.
const RETRY: Duration = Duration::from_secs(10);

/// Is the GPU to be used? The "hwdec" option in the C interface.
#[derive(Clone, Default)]
pub enum Choice {
    #[default]
    No,
    /// When there is a real GPU that can handle the stream.
    Auto,
    /// Like `Auto`, and the picture is drawn directly from the GPU's memory when possible.
    Direct,
    /// Like `Auto`, and also when the driver computes on the CPU.
    Yes,
    /// A certain GPU, and how long we wait before a lost one is tried again.
    /// For the tests.
    Engine(Maker, Duration),
    /// A certain GPU, without software taking over: then it is over. For `trial`.
    Only(Maker),
}

impl Choice {
    fn maker(&self) -> Option<(Maker, Duration)> {
        match self {
            Self::No => None,
            Self::Auto => Some((Arc::new(|codec| open(codec, false)), RETRY)),
            Self::Direct => Some((
                Arc::new(|codec| {
                    let mut engine = open(codec, false)?;
                    engine.show_direct();
                    Ok(engine)
                }),
                RETRY,
            )),
            Self::Yes => Some((Arc::new(|codec| open(codec, true)), RETRY)),
            Self::Engine(maker, retry) => Some((maker.clone(), *retry)),
            Self::Only(maker) => Some((maker.clone(), RETRY)),
        }
    }
}

/// The system's path to the GPU, for what is to be shown.
fn open(codec: Codec, any: bool) -> Result<Box<dyn Engine>, Fault> {
    if trial::is_stuck() {
        return Err(Fault::Gone(SILENT.into()));
    }
    system(codec, any, false)
}

/// The same path as "auto", but the GPU is opened separately and closed afterwards. For `trial`.
pub fn fresh() -> Maker {
    Arc::new(|codec| system(codec, false, true))
}

/// The names of the GPU and the driver, also when it does not decode the format. For `trial`.
pub fn identity() -> Option<(String, String)> {
    #[cfg(target_vendor = "apple")]
    return Some(("VideoToolbox".into(), super::toolbox::version()));
    #[cfg(target_os = "windows")]
    if let Some(found) = super::d3d11::system::identity() {
        return Some(found);
    }
    #[cfg(target_os = "android")]
    return Some(("MediaCodec".into(), super::mediacodec::version()));
    #[cfg(not(any(target_vendor = "apple", target_os = "android")))]
    let found = super::gpu::identity();
    #[cfg(all(target_os = "linux", target_pointer_width = "64"))]
    let found = found.or_else(super::vaapi::system::identity);
    #[cfg(not(any(target_vendor = "apple", target_os = "android")))]
    found
}

#[cfg(target_vendor = "apple")]
fn system(codec: Codec, any: bool, _fresh: bool) -> Result<Box<dyn Engine>, Fault> {
    use super::toolbox::{Card, system::VideoToolbox};
    Ok(Box::new(Card::new(VideoToolbox, codec, any)))
}

#[cfg(not(target_vendor = "apple"))]
fn vulkan(codec: Codec, any: bool, fresh: bool) -> Result<Box<dyn Engine>, Fault> {
    use super::gpu::{Card, Device};
    Ok(Box::new(Card::new(if fresh { Device::fresh(codec)? } else { Device::get(codec, any)? })))
}

/// Direct3D 11, which all drivers in Windows have, and otherwise Vulkan.
#[cfg(target_os = "windows")]
fn system(codec: Codec, any: bool, fresh: bool) -> Result<Box<dyn Engine>, Fault> {
    use super::d3d11::system::Direct3d;
    first(|| Ok(Box::new(surfaces::Card::new(if fresh { Direct3d::fresh(codec)? } else { Direct3d::new(codec)? }))), || vulkan(codec, any, fresh))
}

/// Vulkan, which can also show the picture directly, and otherwise VA-API, which older GPUs from
/// Intel and AMD have.
#[cfg(all(target_os = "linux", target_pointer_width = "64"))]
fn system(codec: Codec, any: bool, fresh: bool) -> Result<Box<dyn Engine>, Fault> {
    first(|| vulkan(codec, any, fresh), || Ok(Box::new(surfaces::Card::new(super::vaapi::system::Device::new(codec)?))))
}

/// Can anyone draw directly from the GPU that `auto` chooses for `codec`? For the one testing.
pub fn reachable(codec: Codec) -> Result<(), String> {
    #[cfg(all(target_os = "linux", target_pointer_width = "64"))]
    if super::gpu::Device::get(codec, false).is_err() {
        return super::vaapi::system::reachable(codec);
    }
    super::gpu::reachable(codec)
}

/// Only VA-API, also on a GPU that Vulkan would otherwise take. For the one testing.
#[cfg(all(target_os = "linux", target_pointer_width = "64"))]
pub fn vaapi(direct: bool) -> Result<Choice, String> {
    Ok(Choice::Engine(
        Arc::new(move |codec| {
            let mut engine: Box<dyn Engine> = Box::new(surfaces::Card::new(super::vaapi::system::Device::new(codec)?));
            if direct {
                engine.show_direct();
            }
            Ok(engine)
        }),
        RETRY,
    ))
}

#[cfg(not(all(target_os = "linux", target_pointer_width = "64")))]
pub fn vaapi(_direct: bool) -> Result<Choice, String> {
    Err("VA-API is only in Linux".into())
}

/// The first path that works, or why none of them did.
#[cfg(any(target_os = "windows", target_os = "android", all(target_os = "linux", target_pointer_width = "64")))]
fn first(one: impl FnOnce() -> Result<Box<dyn Engine>, Fault>, other: impl FnOnce() -> Result<Box<dyn Engine>, Fault>) -> Result<Box<dyn Engine>, Fault> {
    let one = match one() {
        Ok(engine) => return Ok(engine),
        Err(fault) => fault,
    };
    let other = match other() {
        Ok(engine) => return Ok(engine),
        Err(fault) => fault,
    };
    let why = format!("{}, {}", one.why(), other.why());
    Err(match (one, other) {
        (Fault::Gone(_), _) | (_, Fault::Gone(_)) => Fault::Gone(why),
        (Fault::Missing(_), Fault::Missing(_)) => Fault::Missing(why),
        _ => Fault::Never(why),
    })
}

/// MediaCodec, which all phones have, and otherwise Vulkan.
#[cfg(target_os = "android")]
fn system(codec: Codec, any: bool, fresh: bool) -> Result<Box<dyn Engine>, Fault> {
    first(|| Ok(Box::new(super::mediacodec::open(codec, any)?)), || vulkan(codec, any, fresh))
}

#[cfg(all(target_os = "linux", not(target_pointer_width = "64")))]
fn system(codec: Codec, any: bool, fresh: bool) -> Result<Box<dyn Engine>, Fault> {
    vulkan(codec, any, fresh)
}

#[cfg(not(any(target_vendor = "apple", target_os = "linux", target_os = "android", target_os = "windows")))]
fn system(_codec: Codec, _any: bool, _fresh: bool) -> Result<Box<dyn Engine>, Fault> {
    Err(Fault::Missing("decoding on the GPU does not exist for this system yet".into()))
}

impl std::fmt::Debug for Choice {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str(match self {
            Self::No => "No",
            Self::Auto => "Auto",
            Self::Direct => "Direct",
            Self::Yes => "Yes",
            Self::Engine(..) => "Engine",
            Self::Only(..) => "Only",
        })
    }
}

impl PartialEq for Choice {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Engine(a, _), Self::Engine(b, _)) | (Self::Only(a), Self::Only(b)) => Arc::ptr_eq(a, b),
            _ => std::mem::discriminant(self) == std::mem::discriminant(other),
        }
    }
}

impl Eq for Choice {}

impl Choice {
    /// From "auto", "direct", "yes" or "no".
    pub fn parse(value: &str) -> Option<Self> {
        match value {
            "no" | "" => Some(Self::No),
            "auto" => Some(Self::Auto),
            "direct" => Some(Self::Direct),
            "yes" => Some(Self::Yes),
            _ => None,
        }
    }
}

/// Who decodes, and why it turned out that way.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Route {
    /// The name of the GPU, or `None` for software.
    pub card: Option<String>,
    /// Why it became software, or how the picture reaches the screen from the GPU.
    pub why: String,
}

impl std::fmt::Display for Route {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match &self.card {
            Some(_) if !self.why.is_empty() => f.write_str(&self.why),
            Some(name) => write!(f, "the picture is decoded on the GPU, {name}"),
            None => write!(f, "the picture is decoded in software: {}", self.why),
        }
    }
}
