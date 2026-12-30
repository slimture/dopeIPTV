//! The network against servers on this computer, kind and nasty.
#[path = "../common/mod.rs"]
mod common;
#[path = "../common/cenc.rs"]
mod cenc;
#[path = "../common/rtsp.rs"]
mod rtsp_server;
#[path = "../common/server.rs"]
mod server;
#[path = "../common/tid.rs"]
mod tid;

mod dash;
mod digest;
mod filer;
mod garbage;
mod genom;
mod hls;
mod http;
mod krypt;
mod langdlos;
mod licens;
mod licensval;
mod pekare;
mod live;
mod resa;
mod tls;
mod rtmp;
mod rtsp;
mod srt;
mod val;
mod vilja;
#[cfg(feature = "prov")]
mod vard;

use dopeplayer::net::{Chunk, Error, Feed, Options};
use std::time::Duration;

/// Short time limits, so that the tests run fast.
fn hasty() -> Options {
    Options {
        connect_timeout: Duration::from_secs(2),
        response_timeout: Duration::from_millis(600),
        silence: Duration::from_millis(300),
        ..Options::default()
    }
}

/// Everything that comes, and what happened on the way.
fn everything(feed: &mut Feed) -> Result<(Vec<u8>, Vec<Chunk>), Error> {
    let (mut data, mut events) = (Vec::new(), Vec::new());
    let mut part = vec![0; 64 << 10];
    loop {
        match feed.read(&mut part)? {
            Chunk::Data(count) => data.extend_from_slice(&part[..count]),
            Chunk::Nothing => {}
            Chunk::End => return Ok((data, events)),
            event => events.push(event),
        }
    }
}

/// Packets that look like TS, all different.
fn packets(count: usize) -> Vec<u8> {
    (0..count)
        .flat_map(|i| {
            let mut packet = vec![0xff; 188];
            packet[..4].copy_from_slice(&[0x47, 0x1f, 0xff, 0x10]);
            packet[4..12].copy_from_slice(&(i as u64).to_be_bytes());
            packet
        })
        .collect()
}
