//! AV1 in software, written from the standard (AOMedia, AV1 Bitstream &
//! Decoding Process Specification). Except in `playback`, the only thing from
//! the rest of the player is the shape of a plane (`View`).
pub mod cdef;
pub mod cdf;
pub mod consts;
pub mod cpu;
mod decoder;
mod frame;
mod front;
pub mod grain;
pub mod header;
pub mod inter;
pub mod intra;
pub mod itx;
mod job;
pub mod lf;
pub mod lr;
#[cfg(target_arch = "x86_64")]
mod m256;
mod mask;
pub mod mvpred;
#[cfg(target_arch = "aarch64")]
mod neon;
pub mod obu;
pub mod plane;
mod playback;
mod post;
pub mod rec;
mod recon;
pub mod superres;
pub mod symbol;
pub mod tables;
pub mod tile;
pub mod types;
mod warp;
mod work;

pub use decoder::{Colour, ContentLight, Decoder, Frame, MasteringDisplay, Settings, Stats};
pub use front::{Coded, Frontend, Held, Shown};
pub use playback::Playback;
pub(crate) use playback::{out, shown};
