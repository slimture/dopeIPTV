//! Avkodning på grafikkortet i Linux genom VA-API, för kort som saknar Vulkan Video.
//! Det gemensamma ligger i `card/surfaces.rs`. Se docs/grafikkort.md.
pub mod params;
#[cfg(target_os = "linux")]
pub mod share;
#[cfg(target_os = "linux")]
pub mod system;
