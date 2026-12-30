//! Streams with a protocol of their own: RTSP, SRT and RTMP. All of them reconnect when they break,
//! and hand over MPEG-TS or something else that the readers know.
use super::error::{Error, Kind};
use super::http::Client;
use super::{Chunk, backoff::Backoff};
use std::time::Instant;

const FIRST_TRIES: usize = 5;
/// This much must have arrived before something from a list counts as opened. An empty header is not
/// enough.
const OPENED: usize = 188;

/// A connection. It is closed when it is dropped.
pub trait Session: Send + Sized {
    type Address: Send;
    const SCHEME: &'static str;

    /// The host, for the errors.
    fn host(address: &Self::Address) -> &str;

    /// `from` is how far into a film we have already come, in seconds.
    fn open(client: &mut Client, address: &Self::Address, from: f64) -> Result<Self, Error>;

    /// Zero when the film is over. A live stream that ends is an error, because it can come back.
    fn read(&mut self, client: &Client, out: &mut [u8]) -> Result<usize, Error>;

    /// What the stream contains. If it is the same after an interruption, the reader can continue.
    fn streams(&self) -> Vec<(u8, Vec<u8>)> {
        Vec::new()
    }

    fn position(&self) -> f64 {
        0.0
    }
}

/// A channel or film that is reconnected when it breaks.
pub struct Line<S: Session> {
    address: S::Address,
    session: Option<S>,
    backoff: Backoff,
    begun: bool,
    done: bool,
    /// The streams from last time.
    streams: Vec<(u8, Vec<u8>)>,
    new: bool,
    /// This far into a film we have come. That is where we continue if it breaks.
    position: f64,
}

/// Any one of them.
pub trait Direct: Send {
    /// A single attempt, until the first data has arrived. For a caller that has something else to try if
    /// it fails.
    fn begin(&mut self, client: &mut Client) -> Result<Vec<u8>, Error>;
    fn read(&mut self, client: &mut Client, out: &mut [u8]) -> Result<Chunk, Error>;
    fn close(&mut self);
    fn name(&self) -> &'static str;
}

impl<S: Session> Line<S> {
    pub fn new(address: S::Address, waits: f32) -> Self {
        Self { address, session: None, backoff: Backoff::new(waits), begun: false, done: false, streams: Vec::new(), new: false, position: 0.0 }
    }

    fn place(&self, error: Error) -> Error {
        if error.is_cancelled() { error } else { error.from_place(&S::SCHEME.to_ascii_lowercase(), S::host(&self.address)) }
    }

    fn next(&mut self, client: &mut Client, out: &mut [u8]) -> Result<Chunk, Error> {
        loop {
            if self.done {
                return Ok(Chunk::End);
            }
            let Some(session) = &mut self.session else {
                self.connect(client)?;
                if std::mem::replace(&mut self.begun, true) {
                    return Ok(if std::mem::take(&mut self.new) { Chunk::New } else { Chunk::Lost });
                }
                continue;
            };
            let error = match session.read(client, out) {
                Ok(0) => {
                    (self.done, self.session) = (true, None);
                    return Ok(Chunk::End);
                }
                Ok(count) => return Ok(Chunk::Data(count)),
                Err(error) => error,
            };
            self.position = session.position();
            self.session = None;
            if client.gives_up(&error) {
                self.done = true;
                return Err(error);
            }
            client.tell(Some(self.place(error)));
            let wait = self.backoff.lost(Instant::now());
            client.cancel().sleep(wait)?;
        }
    }

    /// Tries until it works, or gives up if it has never worked.
    fn connect(&mut self, client: &mut Client) -> Result<(), Error> {
        loop {
            let error = match S::open(client, &self.address, self.position) {
                Ok(session) => {
                    let streams = session.streams();
                    self.new = self.begun && streams != self.streams;
                    (self.streams, self.session) = (streams, Some(session));
                    self.backoff.working(Instant::now());
                    client.tell(None);
                    return Ok(());
                }
                Err(error) => error,
            };
            let wait = self.backoff.refused(&error);
            let hopeless = error.is_final() || client.gives_up(&error) || self.backoff.is_enough(&error, FIRST_TRIES);
            if error.is_cancelled() || !self.begun && hopeless {
                return Err(error);
            }
            client.tell(Some(self.place(error)));
            client.cancel().sleep(wait)?;
        }
    }
}

impl<S: Session> Direct for Line<S> {
    fn begin(&mut self, client: &mut Client) -> Result<Vec<u8>, Error> {
        let result = S::open(client, &self.address, 0.0).and_then(|mut session| {
            let (mut data, mut part) = (Vec::new(), vec![0; 16 << 10]);
            while data.len() < OPENED {
                match session.read(client, &mut part)? {
                    0 if data.is_empty() => return Err(Kind::Closed.into()),
                    0 => break,
                    count => data.extend_from_slice(&part[..count]),
                }
            }
            (self.streams, self.session, self.begun) = (session.streams(), Some(session), true);
            self.backoff.working(Instant::now());
            Ok(data)
        });
        result.map_err(|e| self.place(e))
    }

    fn read(&mut self, client: &mut Client, out: &mut [u8]) -> Result<Chunk, Error> {
        self.next(client, out).map_err(|e| self.place(e))
    }

    fn close(&mut self) {
        self.session = None;
    }

    fn name(&self) -> &'static str {
        S::SCHEME
    }
}
