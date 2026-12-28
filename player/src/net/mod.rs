//! Allt som kommer från nätet: direktsänt i ett stycke, HLS, och filer som
//! det går att spola i. Högst en förbindelse åt gången, alltid.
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

/// Vad som kom vid en läsning.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Chunk {
    Data(usize),
    /// Bilden eller ljudet är slut, men inte det andra.
    Done,
    /// Inget nytt än. Läs igen.
    Nothing,
    End,
    /// Förbindelsen bröts och en ny är öppnad. Något kan saknas, eller komma igen.
    Lost,
    /// Något hoppades över.
    Skipped,
    /// Här börjar något annat. Det som kom före är helt.
    New,
    /// En bit är slut och nästa börjar. De hör ihop.
    Segment,
    /// Det som följer börjar vid den här tiden, i 90 kHz.
    At(i64),
    /// Lägg det här till alla tider i strömmen som kommer nu, i 90 kHz. De är
    /// sedan exakta, och räknas från samma ställe för bild, ljud och text.
    Shift(i64),
    /// Det som följer är bilden (0), eller ljud eller text för sig med ett
    /// nummer från `Feed::listed`, tills något annat sägs.
    Lane(usize),
    /// Strömmen som kommer nu är så många stycken (`New`) efter bilden, tills något annat
    /// sägs. Det som kom före är helt. Så blir det när ett ljud väljs i efterhand.
    Behind(usize),
    /// Så här heter det som kommer nu, enligt radion. Texten är så många bytes.
    Title(usize),
    /// Bilden och ljudet som kommer nu är låsta var för sig, eller inte längre.
    Key(Option<Secret>),
}

/// Så lite på så lång tid är inte en sändning, även om det droppar.
const DRIP: usize = 10 * 188;

/// Så ofta frågar vi om det fortfarande är rätt att vänta.
const ASK: Duration = Duration::from_millis(200);

/// Håller reda på när det har varit tyst för länge. Bara tiden vi faktiskt
/// väntar på servern räknas, inte när spelaren är mätt.
pub struct Quiet {
    limit: Duration,
    /// Finns tills något har kommit: första biten får dröja lika länge som ett svar.
    first: Option<Duration>,
    waited: Duration,
    bytes: usize,
    /// Så länge var det tyst, när det sedan gick över av sig själv.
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
