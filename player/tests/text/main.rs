//! Subtitles, compared with FFmpeg and libzvbi where they can. They are only used as the reference. The
//! streams are written by hand from the standards.
#[path = "../common/mod.rs"]
mod common;
#[path = "../common/tid.rs"]
mod tid;

#[path = "../common/cc.rs"]
mod cc;

mod captions;
mod corrupt;
mod discs;
mod dvb;
mod files;
mod teletext;
mod timeline;
mod tools;
mod track;
mod writer;
mod zvbi;
