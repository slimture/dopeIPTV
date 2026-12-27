#[path = "../common/kort.rs"]
mod common;
mod conformance;
mod corrupt;
#[path = "../../src/prov/direkt.rs"]
#[allow(dead_code)]
mod direkt;
#[cfg(feature = "prov")]
mod fran_kortet;
mod fields;
mod hand;
mod holes;
mod invented;
pub mod limits;
// Vulkan. På Apple är det VideoToolbox, med egna prov i biblioteket.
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
mod tools;
mod writer;
mod x264;
