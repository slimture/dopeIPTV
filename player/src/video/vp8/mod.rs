//! VP8 in software, following RFC 6386: the description and the tables, not
//! the source code in it. Numbers like 9.3 in the comments are sections in it.
//!
//! Pictures, threads, motion filters and SIMD are shared with VP9.
mod decoder;
mod filter;
mod header;
mod parse;
mod recon;
mod tables;
mod work;

pub use decoder::Decoder;
