//! VP9 in software, following the "VP9 Bitstream & Decoding Process
//! Specification" version 0.6. Numbers like 8.5.1 in the comments are
//! sections in it.
pub(super) mod bits;
mod decoder;
mod filter;
mod front;
pub(super) mod frame;
mod header;
mod intra;
pub(super) mod motion;
mod mvref;
#[cfg(target_arch = "aarch64")]
mod neon;
pub(super) mod pool;
mod probs;
mod recon;
mod seam;
pub(super) mod simd;
mod steps;
mod tables;
mod tile;
mod transform;
mod work;
#[cfg(target_arch = "x86_64")]
pub(super) mod x86;

pub use decoder::{Decoder, describe, verdict};
pub use front::{Coded, Frontend, Shown};
pub use frame::{Format, Frame, Look, Plane, Samples};
pub use header::{ColourSpace, Header, Segment};
pub use simd::Simd;
#[cfg(all(not(target_vendor = "apple"), target_pointer_width = "64"))]
pub(super) use tile::Derived;
