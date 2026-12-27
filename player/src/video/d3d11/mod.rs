//! Avkodning på grafikkortet i Windows, genom Direct3D 11 (D3D11VA). Det
//! gemensamma ligger i `card/surfaces.rs`. Se docs/grafikkort.md.
pub mod dxva;
#[cfg(windows)]
pub mod system;
