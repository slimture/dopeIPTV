//! Varför det inte gick att spara: orden, och en orsak som ett program kan välja efter.
use crate::net::{Cause, Error};
use std::io::ErrorKind;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Fail {
    pub cause: Cause,
    /// Aldrig någon adress, inte ens datorns namn.
    pub text: String,
}

impl Fail {
    pub fn new(cause: Cause, text: impl Into<String>) -> Self {
        Self { cause, text: text.into() }
    }

    /// En fil som skulle läsas gick inte att öppna.
    pub fn file(error: &std::io::Error) -> Self {
        let gone = matches!(
            error.kind(),
            ErrorKind::NotFound | ErrorKind::PermissionDenied | ErrorKind::IsADirectory | ErrorKind::NotADirectory | ErrorKind::InvalidFilename
        );
        // Annars är det något annat, till exempel för många öppna filer.
        Self::new(if gone { Cause::File } else { Cause::Other }, format!("filen: {error}"))
    }

    /// Från en disk.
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
