//! Decoding on the GPU in Linux through VA-API, for GPUs that lack Vulkan Video.
//! The shared parts are in `card/surfaces.rs`. See docs/grafikkort.md.
pub mod params;
#[cfg(target_os = "linux")]
pub mod share;
#[cfg(target_os = "linux")]
pub mod system;
