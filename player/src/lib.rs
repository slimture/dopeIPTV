//! A player of our own: demuxers, decoders, pace and audio output. From the system
//! only the audio and the encryption are used, see `docs/plattformar.md`.
#[cfg(target_vendor = "apple")]
mod apple;
pub mod audio;
// The tests' helpers say `dopeplayer`, also when they are used in here.
#[cfg(test)]
extern crate self as dopeplayer;
#[cfg(any(target_vendor = "apple", test))]
#[cfg_attr(test, allow(dead_code))]
#[path = "apple/block.rs"]
mod block;
mod c;
pub mod demux;
#[cfg(windows)]
pub mod direct3d;
pub mod draw;
pub mod gl;
#[cfg(any(target_os = "linux", target_os = "android", target_vendor = "apple"))]
mod library;
#[cfg(windows)]
#[path = "library_windows.rs"]
mod library;
pub mod look;
#[cfg(target_vendor = "apple")]
pub mod metal;
pub mod net;
pub mod player;
pub mod protect;
pub mod record;
#[doc(hidden)]
pub mod show;
pub mod swedish;
pub mod text;
pub mod video;
