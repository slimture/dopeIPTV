//! Waiting with poll. The signal is a pipe, which poll can also wait for.
use super::{For, Other};
use std::ffi::{c_int, c_short};
use std::io::{PipeReader, PipeWriter, Write};
use std::os::fd::{AsFd, AsRawFd, BorrowedFd};
use std::time::Duration;

#[repr(C)]
struct PollFd {
    fd: c_int,
    events: c_short,
    happened: c_short,
}

#[cfg(target_os = "linux")]
type Count = std::ffi::c_ulong;
#[cfg(not(target_os = "linux"))]
type Count = std::ffi::c_uint;

unsafe extern "C" {
    fn poll(fds: *mut PollFd, count: Count, ms: c_int) -> c_int;
}

const IN: c_short = 1;
const OUT: c_short = 4;

pub type Source<'a> = BorrowedFd<'a>;

pub fn source(of: &impl AsFd) -> Source<'_> {
    of.as_fd()
}

pub struct Signal {
    /// Never drained: anyone who waits afterwards is woken too.
    reader: PipeReader,
    writer: PipeWriter,
}

impl Signal {
    pub fn new() -> std::io::Result<Self> {
        let (reader, writer) = std::io::pipe()?;
        Ok(Self { reader, writer })
    }

    /// Done at most once.
    pub fn set(&self) {
        let _ = (&self.writer).write_all(&[1]);
    }
}

/// Waits for `other` or `stop`. True if it was `other`. Can also return without anything having
/// happened.
pub fn wait(stop: &Signal, other: Option<Other>, left: Option<Duration>) -> std::io::Result<bool> {
    let mut fds = vec![PollFd { fd: stop.reader.as_raw_fd(), events: IN, happened: 0 }];
    match other {
        None => {}
        Some(Other::Sockets(sources, what)) => {
            let events = if what == For::Writing { OUT } else { IN };
            fds.extend(sources.iter().map(|s| PollFd { fd: s.as_raw_fd(), events, happened: 0 }));
        }
        Some(Other::Signal(signal)) => fds.push(PollFd { fd: signal.reader.as_raw_fd(), events: IN, happened: 0 }),
    }
    // Upwards, otherwise we spin during the last millisecond.
    let ms = left.map_or(-1, |left| left.as_micros().div_ceil(1000).min(1 << 30) as c_int);
    // SAFETY: `fds` is valid during the call and all are open for that long.
    let count = unsafe { poll(fds.as_mut_ptr(), fds.len() as Count, ms) };
    if count < 0 {
        let error = std::io::Error::last_os_error();
        return if error.kind() == std::io::ErrorKind::Interrupted { Ok(false) } else { Err(error) };
    }
    Ok(count > 0 && fds[1..].iter().any(|f| f.happened != 0))
}
