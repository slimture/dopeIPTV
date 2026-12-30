#[path = "../common/kort.rs"]
mod common;
mod conformance;
mod corrupt;
#[path = "../../src/prov/direkt.rs"]
#[allow(dead_code)]
mod direkt;
#[cfg(all(feature = "prov", unix, not(target_vendor = "apple")))]
mod fran_direct3d;
#[cfg(feature = "prov")]
mod fran_kortet;
#[cfg(all(feature = "prov", target_os = "linux"))]
mod fran_ytan;
mod fields;
mod hand;
mod holes;
mod invented;
pub mod limits;
// Vulkan. On Apple it is VideoToolbox, with its own tests in the library.
#[cfg(not(target_vendor = "apple"))]
#[path = "../gpu/mod.rs"]
mod gpu;
mod kort;
mod live;
#[cfg(not(target_vendor = "apple"))]
mod omkodning;
mod pixels;
mod probe;
mod random;
#[path = "../../src/prov/rapport.rs"]
#[allow(dead_code)]
mod rapport;
mod speed;
#[cfg(all(feature = "prov", target_os = "linux"))]
mod telefon;
mod tools;
mod writer;
mod x264;
