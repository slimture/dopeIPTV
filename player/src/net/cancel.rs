//! Avbryter det som väntar på nätet, på en gång och från vilken tråd som helst.
use super::error::{Error, Kind};
use super::wait::{self, Other, Signal, Source};
use std::slice::from_ref;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, mpsc};
use std::time::{Duration, Instant};

pub use super::wait::For;

struct Inner {
    cancelled: AtomicBool,
    signal: Signal,
}

#[derive(Clone)]
pub struct Cancel(Arc<Inner>);

/// Säger till även om tråden går sönder.
struct Finished(Arc<Signal>);

impl Drop for Finished {
    fn drop(&mut self) {
        self.0.set();
    }
}

impl Cancel {
    pub fn new() -> std::io::Result<Self> {
        Ok(Self(Arc::new(Inner { cancelled: AtomicBool::new(false), signal: Signal::new()? })))
    }

    pub fn cancel(&self) {
        if !self.0.cancelled.swap(true, Ordering::SeqCst) {
            self.0.signal.set();
        }
    }

    pub fn is_cancelled(&self) -> bool {
        self.0.cancelled.load(Ordering::SeqCst)
    }

    pub fn check(&self) -> Result<(), Error> {
        if self.is_cancelled() { Err(Kind::Cancelled.into()) } else { Ok(()) }
    }

    /// Väntar tills `source` är redo. Falskt när tiden gick ut.
    pub fn wait(&self, source: Source, what: For, deadline: Option<Instant>) -> Result<bool, Error> {
        self.poll(|| Some(Other::Sockets(from_ref(&source), what)), deadline)
    }

    /// Väntar tills någon av dem har något att läsa. Falskt när tiden gick ut.
    pub fn wait_any(&self, sources: &[Source], deadline: Instant) -> Result<bool, Error> {
        self.poll(|| Some(Other::Sockets(sources, For::Reading)), Some(deadline))
    }

    pub fn sleep(&self, time: Duration) -> Result<(), Error> {
        self.poll(|| None, Some(Instant::now() + time)).map(|_| ())
    }

    /// Kör något som systemet inte låter någon avbryta i en egen tråd. Blir vi
    /// avbrutna lever tråden kvar en stund, så den får inte hålla en förbindelse.
    pub fn outside<T: Send + 'static>(&self, deadline: Instant, run: impl FnOnce() -> T + Send + 'static) -> Result<T, Error> {
        let signal = Arc::new(Signal::new().map_err(|e| Kind::Io(e.kind()))?);
        let finished = Finished(signal.clone());
        let (send, receive) = mpsc::channel();
        std::thread::spawn(move || {
            let _finished = finished;
            let _ = send.send(run());
        });
        if !self.poll(|| Some(Other::Signal(&signal)), Some(deadline))? {
            return Err(Kind::Timeout.into());
        }
        receive.recv().map_err(|_| Kind::Closed.into())
    }

    fn poll<'a>(&self, other: impl Fn() -> Option<Other<'a>>, deadline: Option<Instant>) -> Result<bool, Error> {
        loop {
            self.check()?;
            let left = deadline.map(|deadline| deadline.saturating_duration_since(Instant::now()));
            let ready = wait::wait(&self.0.signal, other(), left).map_err(|e| Kind::Io(e.kind()))?;
            self.check()?;
            if ready {
                return Ok(true);
            }
            if deadline.is_some_and(|d| Instant::now() >= d) {
                return Ok(false);
            }
        }
    }
}

/// Ett rör eller en annan källa vars läsning går att avbryta.
#[cfg(unix)]
pub struct Pipe<T> {
    input: T,
    cancel: Cancel,
}

#[cfg(unix)]
impl<T: std::io::Read + std::os::fd::AsFd> Pipe<T> {
    pub fn new(input: T) -> std::io::Result<Self> {
        Ok(Self { input, cancel: Cancel::new()? })
    }

    pub fn cancel(&self) -> Cancel {
        self.cancel.clone()
    }
}

#[cfg(unix)]
impl<T: std::io::Read + std::os::fd::AsFd> std::io::Read for Pipe<T> {
    fn read(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
        self.cancel.wait(self.input.as_fd(), For::Reading, None).map_err(std::io::Error::other)?;
        self.input.read(out)
    }
}
