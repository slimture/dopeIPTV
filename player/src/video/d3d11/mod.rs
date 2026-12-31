//! Decoding on the GPU in Windows, through Direct3D 11 (D3D11VA). The
//! common parts are in `card/surfaces.rs`. See docs/grafikkort.md.
pub mod direct;
pub mod dxva;
#[cfg(windows)]
mod split;
#[cfg(windows)]
pub(crate) use split::compile;
#[cfg(windows)]
pub mod system;
