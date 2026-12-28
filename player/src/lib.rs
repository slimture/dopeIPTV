//! En egen spelare: läsare, avkodare, takt och ljud ut. Från systemet
//! används bara ljudet och krypteringen, se `docs/plattformar.md`.
#[cfg(target_vendor = "apple")]
mod apple;
pub mod audio;
// Provens hjälpare säger `dopeplayer`, också när de används härinne.
#[cfg(test)]
extern crate self as dopeplayer;
#[cfg(any(target_vendor = "apple", test))]
#[cfg_attr(test, allow(dead_code))]
#[path = "apple/block.rs"]
mod block;
mod c;
pub mod demux;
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
pub mod text;
pub mod video;
