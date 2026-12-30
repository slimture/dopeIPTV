//! Secure connections. The encryption is always the system's, never our own: OpenSSL on Linux,
//! Schannel in Windows and Network.framework at Apple. On Android, or when the host program wants to,
//! the host program handles the encryption (`host`). All of them are behind `Tls`.
use super::error::Error;
use super::socket::{Socket, Stream};
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

#[cfg(any(windows, target_vendor = "apple", test))]
mod certificate;

#[cfg(any(target_vendor = "apple", all(test, unix)))]
mod pump;

#[cfg(target_os = "linux")]
mod openssl;
#[cfg(target_os = "linux")]
use openssl::OpenSsl as Native;

#[cfg(windows)]
mod schannel;
#[cfg(windows)]
use schannel::Schannel as Native;

#[cfg(target_vendor = "apple")]
mod apple;
#[cfg(target_vendor = "apple")]
use apple::Apple as Native;

pub mod host;
#[cfg(target_os = "android")]
use missing::Native;

/// Android has no encryption that can be reached from here.
#[cfg(target_os = "android")]
mod missing {
    use super::{Error, Instant, Socket, Stream, Tls};
    use crate::net::error::Kind;

    pub struct Native;

    impl Native {
        pub fn new(_: Option<&str>) -> Result<Self, Error> {
            Err(Kind::Tls("the app does not handle the encryption, see dope_set_tls".into()).into())
        }

        pub fn unchecked() -> Result<Self, Error> {
            Self::new(None)
        }
    }

    impl Tls for Native {
        fn connect(&self, _: Socket, _: &str, _: Instant) -> Result<Box<dyn Stream>, Error> {
            Self::new(None).map(|_| unreachable!())
        }
    }
}

pub trait Tls: Send + Sync {
    /// Must refuse one whose certificate is not issued by someone we trust, or is not valid for `host`.
    fn connect(&self, socket: Socket, host: &str, deadline: Instant) -> Result<Box<dyn Stream>, Error>;
}

/// The system's, loaded the first time it is needed.
struct Shared;

impl Tls for Shared {
    fn connect(&self, socket: Socket, host: &str, deadline: Instant) -> Result<Box<dyn Stream>, Error> {
        static SYSTEM: LazyLock<Result<Native, Error>> = LazyLock::new(|| Native::new(None));
        SYSTEM.as_ref().map_err(Clone::clone)?.connect(socket, host, deadline)
    }
}

/// Trusts the same issuers as the rest of the system.
pub fn system() -> Arc<dyn Tls> {
    Arc::new(Shared)
}

/// Trusts only the issuers in a file, in PEM format.
pub fn trusting(file: &str) -> Result<Arc<dyn Tls>, Error> {
    Ok(Arc::new(Native::new(Some(file))?))
}

/// Accepts any certificate. Only when the user has chosen it.
pub fn unchecked() -> Result<Arc<dyn Tls>, Error> {
    Ok(Arc::new(Native::unchecked()?))
}

/// How long the whole connect may take, if nothing else is said.
pub const CONNECT: Duration = Duration::from_secs(8);
