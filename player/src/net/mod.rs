//! Everything that comes from the network: live in one piece, HLS, and files that can be seeked in.
//! At most one connection at a time, always.
pub mod aes;
pub mod backoff;
pub mod cancel;
pub mod dash;
pub mod error;
mod feed;
pub mod hls;
pub mod http;
mod icy;
mod license;
mod line;
mod login;
mod pair;
pub mod patience;
mod pointer;
mod rtmp;
mod rtp;
mod rtsp;
pub mod socket;
pub(crate) mod shift;
pub mod simulate;
mod srt;
mod start;
pub(crate) mod sum;
pub mod tls;
pub mod udp;
pub mod url;
mod wait;

pub use error::{Cause, Error};
pub use feed::Feed;
pub use hls::Listed;
pub use http::Options;
pub(crate) use rtsp::aac_header;

use crate::demux::keys::Secret;
use error::Kind;
use http::Client;
use patience::Patience;
use std::time::{Duration, Instant};

/// What a read gave.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Chunk {
    Data(usize),
    /// The picture or the sound has ended, but not the other.
    Done,
    /// Nothing new yet. Read again.
    Nothing,
    End,
    /// The connection broke and a new one is open. Something may be missing, or come again.
    Lost,
    /// Something was skipped.
    Skipped,
    /// Something else starts here. What came before is complete.
    New,
    /// The segment that is being read begins again, in another quality. The reader already has some of it,
    /// so that part is only for the decoder. What came before was cut off in the middle. Only for those who
    /// have said that they can handle it, with `Feed::redo`.
    Again,
    /// One segment ends and the next begins. They belong together.
    Segment,
    /// What follows starts at this time, in 90 kHz.
    At(i64),
    /// Add this to all times in the stream that comes now, in 90 kHz. They are then exact, and counted
    /// from the same point for picture, sound and text.
    Shift(i64),
    /// What follows is the picture (0), or separate sound or text with a number from `Feed::listed`,
    /// until something else is said.
    Lane(usize),
    /// The stream that comes now is this many pieces (`New`) behind the picture, until something else is
    /// said. What came before is complete. This happens when a sound track is chosen afterwards.
    Behind(usize),
    /// The name of what comes now, according to the radio station. The text is this many bytes.
    Title(usize),
    /// The picture and the sound that come now are encrypted separately, or no longer are.
    Key(Option<Secret>),
}

/// This little in this long is not a live stream, even if it drips.
const DRIP: usize = 10 * 188;

/// How often we ask whether it is still right to wait.
const ASK: Duration = Duration::from_millis(200);

/// Keeps track of when it has been silent for too long. Only the time we actually wait for the server
/// counts, not when the player is full.
pub struct Quiet {
    limit: Duration,
    /// Present until something has arrived: the first byte may take as long as a response.
    first: Option<Duration>,
    waited: Duration,
    bytes: usize,
    /// How long it was silent, when the silence then ended by itself.
    healed: Option<Duration>,
}

impl Quiet {
    pub fn new(options: &Options) -> Self {
        Self { limit: options.silence, first: Some(options.response_timeout), waited: Duration::ZERO, bytes: 0, healed: None }
    }

    fn read(&mut self, client: &mut Client, out: &mut [u8]) -> Result<usize, Error> {
        self.read_with(client, out, None)
    }

    fn read_with(&mut self, client: &mut Client, out: &mut [u8], patience: Option<&Patience>) -> Result<usize, Error> {
        let (start, before) = (Instant::now(), self.waited);
        loop {
            let now = Instant::now();
            self.waited = before + (now - start);
            let usual = || patience.map_or(self.limit, |p| Duration::from_secs_f64(p.limit(self.waited.as_secs_f64(), now)));
            let limit = self.first.unwrap_or_else(usual);
            let left = limit.saturating_sub(self.waited);
            let more = patience.is_some() && left > ASK;
            let Some(count) = client.read_until(out, now + if more { ASK } else { left }, more)? else { continue };
            self.waited = before + start.elapsed();
            self.bytes += count;
            if self.bytes >= DRIP {
                self.healed = Some(self.waited);
                (self.first, self.waited, self.bytes) = (None, Duration::ZERO, 0);
            } else if self.waited >= limit && count > 0 {
                client.close();
                return Err(Kind::Timeout.into());
            }
            return Ok(count);
        }
    }
}
