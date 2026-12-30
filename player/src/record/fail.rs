//! Why it could not be saved: the words, and a cause that a program can act on.
use crate::net::{Cause, Error};
use std::io::ErrorKind;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Fail {
    pub cause: Cause,
    /// Never any address, not even the name of the host.
    pub text: String,
}

impl Fail {
    pub fn new(cause: Cause, text: impl Into<String>) -> Self {
        Self { cause, text: text.into() }
    }

    /// A file that was to be read could not be opened.
    pub fn file(error: &std::io::Error) -> Self {
        let gone = matches!(
            error.kind(),
            ErrorKind::NotFound | ErrorKind::PermissionDenied | ErrorKind::IsADirectory | ErrorKind::NotADirectory | ErrorKind::InvalidFilename
        );
        // Otherwise it is something else, for example too many open files.
        Self::new(if gone { Cause::File } else { Cause::Other }, format!("the file: {error}"))
    }

    /// From a disk.
    pub fn disk(error: &std::io::Error) -> Self {
        let cause = if matches!(error.kind(), ErrorKind::StorageFull | ErrorKind::QuotaExceeded) { Cause::DiskFull } else { Cause::Disk };
        Self::new(cause, super::explain(error))
    }
}

impl From<String> for Fail {
    fn from(text: String) -> Self {
        Self::new(Cause::Other, text)
    }
}

impl From<&str> for Fail {
    fn from(text: &str) -> Self {
        text.to_owned().into()
    }
}

impl From<&Error> for Fail {
    fn from(error: &Error) -> Self {
        Self::new(error.cause(), error.kind.to_string())
    }
}

impl std::fmt::Display for Fail {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str(&self.text)
    }
}
