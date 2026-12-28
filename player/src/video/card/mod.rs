//! Avkodning på grafikkortet: det som är lika för alla kort, och bytet till
//! programvaran när kortet inte räcker till.
//!
//! Strömmen tolkas här, en gång, och en `Engine` avkodar bara bilderna.
//! `Hybrid` väljer mellan kortet och programvaran.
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

/// Vilka strömmar som kan avkodas på ett kort.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Codec {
    H264,
    Hevc,
    Vp9,
    Av1,
}

/// Varför kortet inte avkodar.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Fault {
    /// Kortet klarar inte strömmen, eller finns inte.
    Never(String),
    /// Kortet är förlorat, upptaget eller hänger. Det kan gå bättre senare.
    Gone(String),
    /// Datorn har inget kort, eller inget som går att nå.
    Missing(String),
}

/// Fel som provet av kortet känner igen.
pub(super) const SILENT: &str = "kortet svarar inte";
const TIRED: &str = "för många trasiga bilder";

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

/// En avkodare på ett kort.
///
/// Den får en bild i taget, i avkodningsordning, och bara bilder vars
/// referenser den redan har fått. Svaren lämnas i samma ordning, från vilken
/// tråd som helst. Ordningen som bilderna visas i sköts utanför.
///
/// Ett fel, direkt eller i svaret, betyder att kortet inte används mer:
/// programvaran avkodar då om allt som inte har visats.
pub trait Engine: Send {
    /// Kortets namn, för journalen.
    fn name(&self) -> String;
    /// Drivrutinen och dess version, så långt systemet säger den.
    fn driver(&self) -> String {
        String::new()
    }
    /// En helbild, eller båda fälten i en bild.
    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Result<(), Fault>;
    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Result<(), Fault>;

    fn vp9(&mut self, _picture: &vp9::Coded, _reply: Reply) -> Result<(), Fault> {
        Err(Fault::Never("VP9 avkodas inte på kortet".into()))
    }

    fn av1(&mut self, _picture: &av1::Coded, _reply: Reply) -> Result<(), Fault> {
        Err(Fault::Never("AV1 avkodas inte på kortet".into()))
    }

    /// Bilderna ska ritas direkt ur kortets minne, om motorn kan det. Kan den
    /// inte för en bild lämnar den punkterna i datorns minne i stället.
    fn show_direct(&mut self) {}

    /// Hur den senaste bilden når skärmen, för journalen. `None` när det är som vanligt.
    fn path(&self) -> Option<String> {
        None
    }

    /// Så många färdiga bilder får vänta på att hämtas.
    fn waiting(&self) -> usize {
        WAITING
    }

    /// Hela strömmen går in, och bilderna kommer ut när kretsen vill: först när den har
    /// fått flera, eller efter `finish`.
    fn streams(&self) -> bool {
        false
    }

    /// Så många bilder får kortet ha på gång.
    fn busy(&self) -> usize {
        track::BUSY
    }

    /// Strömmen är slut, eller gör ett uppehåll.
    fn finish(&mut self) {}

    /// Någon vill ha nästa bild och den är inte klar, eller så är den det nu.
    fn hurry(&mut self, _late: bool) {}

    /// En bild som redan är avkodad ska visas igen. Bara för den som får hela strömmen;
    /// `data` är det som bad om den.
    fn again(&mut self, _data: &[u8], _reply: Reply) -> Result<(), Fault> {
        Err(Fault::Never("bilden visas inte igen på kortet".into()))
    }
}

/// Så många färdiga bilder får annars vänta på att hämtas.
pub(super) const WAITING: usize = 32;

/// Öppnar ett kort för en ström. Anropas igen när ett kort som försvann ska
/// provas på nytt.
pub type Maker = Arc<dyn Fn(Codec) -> Result<Box<dyn Engine>, Fault> + Send + Sync>;

/// Första väntan innan ett förlorat kort provas igen. Den dubblas varje gång.
const RETRY: Duration = Duration::from_secs(10);

/// Ska kortet användas? Valet "hwdec" i C-gränssnittet.
#[derive(Clone, Default)]
pub enum Choice {
    #[default]
    No,
    /// När det finns ett riktigt grafikkort som klarar strömmen.
    Auto,
    /// Som `Auto`, och bilden ritas direkt ur kortets minne när det går.
    Direct,
    /// Som `Auto`, och också när drivrutinen räknar på processorn.
    Yes,
    /// Ett visst kort, och så länge vi väntar innan ett förlorat provas igen.
    /// För proven.
    Engine(Maker, Duration),
    /// Ett visst kort, utan att programvaran tar över: då är det slut. För `trial`.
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

/// Systemets väg till kortet, för det som ska visas.
fn open(codec: Codec, any: bool) -> Result<Box<dyn Engine>, Fault> {
    if trial::is_stuck() {
        return Err(Fault::Gone(SILENT.into()));
    }
    system(codec, any, false)
}

/// Samma väg som "auto", men kortet öppnas för sig och stängs efteråt. För `trial`.
pub fn fresh() -> Maker {
    Arc::new(|codec| system(codec, false, true))
}

/// Kortets och drivrutinens namn, också när det inte avkodar formatet. För `trial`.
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

/// Direct3D 11, som alla drivrutiner i Windows har, och annars Vulkan.
#[cfg(target_os = "windows")]
fn system(codec: Codec, any: bool, fresh: bool) -> Result<Box<dyn Engine>, Fault> {
    use super::d3d11::system::Direct3d;
    first(|| Ok(Box::new(surfaces::Card::new(if fresh { Direct3d::fresh(codec)? } else { Direct3d::new(codec)? }))), || vulkan(codec, any, fresh))
}

/// Vulkan, som också kan visa bilden direkt, och annars VA-API, som äldre kort från Intel
/// och AMD har.
#[cfg(all(target_os = "linux", target_pointer_width = "64"))]
fn system(codec: Codec, any: bool, fresh: bool) -> Result<Box<dyn Engine>, Fault> {
    first(|| vulkan(codec, any, fresh), || Ok(Box::new(surfaces::Card::new(super::vaapi::system::Device::new(codec)?))))
}

/// Kan någon rita direkt från kortet som `auto` väljer för `codec`? För den som provar.
pub fn reachable(codec: Codec) -> Result<(), String> {
    #[cfg(all(target_os = "linux", target_pointer_width = "64"))]
    if super::gpu::Device::get(codec, false).is_err() {
        return super::vaapi::system::reachable(codec);
    }
    super::gpu::reachable(codec)
}

/// Bara VA-API, också på ett kort som Vulkan annars tar. För den som provar.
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
    Err("VA-API finns bara i Linux".into())
}

/// Den första vägen som går, eller varför ingen av dem gjorde det.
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

/// MediaCodec, som alla telefoner har, och annars Vulkan.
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
    Err(Fault::Missing("avkodning på grafikkortet finns inte för det här systemet än".into()))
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
    /// Ur "auto", "direct", "yes" eller "no".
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

/// Vem som avkodar, och varför det blev så.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Route {
    /// Kortets namn, eller `None` för programvaran.
    pub card: Option<String>,
    /// Varför det blev programvaran, eller hur bilden når skärmen från kortet.
    pub why: String,
}

impl std::fmt::Display for Route {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match &self.card {
            Some(_) if !self.why.is_empty() => f.write_str(&self.why),
            Some(name) => write!(f, "bilden avkodas på grafikkortet, {name}"),
            None => write!(f, "bilden avkodas i programvara: {}", self.why),
        }
    }
}
