//! Draws text and shapes in memory, without help from the platform.
pub mod bidi;
pub mod canvas;
mod cff;
pub mod figure;
pub mod font;
pub mod fonts;
mod indic;
pub mod layout;
pub mod png;
pub mod script;
pub mod shape;
#[cfg(any(target_vendor = "apple", windows))]
pub(crate) mod signs;
pub mod still;
pub mod subtitles;
pub mod unicode;
#[cfg(any(target_vendor = "apple", windows, test))]
#[cfg_attr(test, allow(dead_code))]
pub(crate) mod values;
pub mod view;
