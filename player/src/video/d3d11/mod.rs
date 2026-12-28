//! Avkodning på grafikkortet i Windows, genom Direct3D 11 (D3D11VA). Det
//! gemensamma ligger i `card/surfaces.rs`. Se docs/grafikkort.md.
pub mod direct;
pub mod dxva;
#[cfg(windows)]
mod split;
#[cfg(windows)]
pub mod system;
