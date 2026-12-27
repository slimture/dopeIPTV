//! H.264 fram till avkodningen: allt en grafikkrets behöver få veta om
//! varje bild, och i vilken ordning bilderna sedan ska visas. Skrivet
//! efter ITU-T H.264 (08/2021).
pub mod bits;
mod decode;
mod dpb;
pub mod encode;
mod frontend;
mod nal;
pub mod picture;
pub mod pps;
pub mod sei;
pub mod slice;
pub mod sps;

#[cfg_attr(target_vendor = "apple", allow(unused_imports))]
pub(super) use decode::{SCAN_4X4, SCAN_8X8};
pub use decode::{COVERAGE_NAMES, Coverage, Decoder, Output, Planes, Stats, plain};
#[doc(hidden)]
pub use dpb::lists_from;
pub use frontend::Frontend;
pub use picture::{Event, Kind, Mark, Picture, RefField, RefFrame, RefPic, Shown, Slice, Structure, Trust};
pub use pps::Pps;
pub use sps::Sps;
