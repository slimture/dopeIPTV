//! Säkra förbindelser. Krypteringen är alltid systemets, aldrig vår egen:
//! OpenSSL på Linux, Schannel i Windows och Network.framework hos Apple. På
//! Android, eller när värdprogrammet vill, sköter det krypteringen (`host`).
//! Alla ligger bakom `Tls`.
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

/// Android har ingen kryptering som går att nå härifrån.
#[cfg(target_os = "android")]
mod missing {
    use super::{Error, Instant, Socket, Stream, Tls};
    use crate::net::error::Kind;

    pub struct Native;

    impl Native {
        pub fn new(_: Option<&str>) -> Result<Self, Error> {
            Err(Kind::Tls("appen sköter inte krypteringen, se dope_set_tls".into()).into())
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
    /// Ska neka den vars certifikat inte är utfärdat av någon vi litar på,
    /// eller inte gäller för `host`.
    fn connect(&self, socket: Socket, host: &str, deadline: Instant) -> Result<Box<dyn Stream>, Error>;
}

/// Systemets, inläst första gången den behövs.
struct Shared;

impl Tls for Shared {
    fn connect(&self, socket: Socket, host: &str, deadline: Instant) -> Result<Box<dyn Stream>, Error> {
        static SYSTEM: LazyLock<Result<Native, Error>> = LazyLock::new(|| Native::new(None));
        SYSTEM.as_ref().map_err(Clone::clone)?.connect(socket, host, deadline)
    }
}

/// Litar på samma utfärdare som resten av systemet.
pub fn system() -> Arc<dyn Tls> {
    Arc::new(Shared)
}

/// Litar bara på utfärdarna i en fil, i formatet PEM.
pub fn trusting(file: &str) -> Result<Arc<dyn Tls>, Error> {
    Ok(Arc::new(Native::new(Some(file))?))
}

/// Godtar vilket certifikat som helst. Bara när användaren har valt det.
pub fn unchecked() -> Result<Arc<dyn Tls>, Error> {
    Ok(Arc::new(Native::unchecked()?))
}

/// Så länge får hela uppkopplingen ta, om inget annat sägs.
pub const CONNECT: Duration = Duration::from_secs(8);
