//! How the system waits for a connection and a signal at the same time.
#[cfg(unix)]
mod unix;
#[cfg(unix)]
pub use unix::{Signal, Source, source, wait};

#[cfg(windows)]
mod windows;
#[cfg(windows)]
pub use windows::{Signal, Source, source, wait};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum For {
    Reading,
    Writing,
}

pub enum Other<'a> {
    /// Any of them.
    Sockets(&'a [Source<'a>], For),
    Signal(&'a Signal),
}
