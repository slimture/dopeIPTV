//! VP8 i programvara, efter RFC 6386: beskrivningen och tabellerna, inte
//! källkoden i den. Siffror som 9.3 i kommentarerna är avsnitt i den.
//!
//! Bilder, trådar, rörelsefilter och SIMD delas med VP9.
mod decoder;
mod filter;
mod header;
mod parse;
mod recon;
mod tables;
mod work;

pub use decoder::Decoder;
