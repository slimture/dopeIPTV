//! Secure connections on macOS, iOS and tvOS: Network.framework, which handles TLS 1.3, and Secure
//! Transport as the fallback.
use super::Tls;
use super::certificate::pem;
use super::pump::{self, Refused};
use crate::apple::{Object, read, text};
use crate::net::error::{Error, Kind};
use crate::net::socket::{Socket, Stream};
use std::ffi::{c_long, c_void};
use std::ptr::null;
use std::sync::Arc;
use std::time::Instant;

mod network;
mod old;

#[link(name = "Security", kind = "framework")]
unsafe extern "C" {
    fn SecPolicyCreateSSL(server: u8, host: *const c_void) -> *const c_void;
    fn SecCertificateCreateWithData(allocator: *const c_void, data: *const c_void) -> *const c_void;
    fn SecTrustSetPolicies(trust: *const c_void, policies: *const c_void) -> i32;
    fn SecTrustSetAnchorCertificates(trust: *const c_void, certificates: *const c_void) -> i32;
    fn SecTrustSetAnchorCertificatesOnly(trust: *const c_void, only: u8) -> i32;
    fn SecTrustEvaluateWithError(trust: *const c_void, error: *mut *const c_void) -> bool;
    fn SecCopyErrorMessageString(status: i32, reserved: *const c_void) -> *const c_void;
}

#[link(name = "CoreFoundation", kind = "framework")]
unsafe extern "C" {
    static kCFTypeArrayCallBacks: c_void;
    fn CFArrayCreate(allocator: *const c_void, values: *const *const c_void, count: c_long, callbacks: *const c_void) -> *const c_void;
    fn CFDataCreate(allocator: *const c_void, data: *const u8, size: c_long) -> *const c_void;
    fn CFErrorCopyDescription(error: *const c_void) -> *const c_void;
}

const OK: i32 = 0;

/// The system's words for an error.
fn reason(status: i32) -> String {
    // SAFETY: gives a new text or null.
    let why = Object::new(unsafe { SecCopyErrorMessageString(status, null()) }).and_then(|t| read(&t));
    why.unwrap_or_else(|| format!("error {status}"))
}

fn failed(status: i32) -> Error {
    Kind::Tls(reason(status)).into()
}

fn array(objects: &[Object]) -> Option<Object> {
    let raw: Vec<_> = objects.iter().map(|o| o.0).collect();
    // SAFETY: the list holds its own references to the objects.
    Object::new(unsafe { CFArrayCreate(null(), raw.as_ptr(), raw.len() as c_long, &raw const kCFTypeArrayCallBacks) })
}

/// Which certificates are accepted.
struct Trust {
    /// The system's, if nothing is said.
    authorities: Option<Object>,
    verify: bool,
}

impl Trust {
    /// Can fetch issuers from the network, so it may take time.
    fn check(&self, trust: &Object, host: &str) -> Result<(), String> {
        let refused = || "the certificate can't be checked".to_owned();
        let name = text(host).ok_or_else(refused)?;
        // SAFETY: all objects live during the calls.
        unsafe {
            let policy = Object::new(SecPolicyCreateSSL(1, name.0)).ok_or_else(refused)?;
            let policies = array(&[policy]).ok_or_else(refused)?;
            if SecTrustSetPolicies(trust.0, policies.0) != OK {
                return Err(refused());
            }
            if let Some(authorities) = &self.authorities
                && (SecTrustSetAnchorCertificates(trust.0, authorities.0) != OK || SecTrustSetAnchorCertificatesOnly(trust.0, 1) != OK)
            {
                return Err(refused());
            }
            let mut error = null();
            if SecTrustEvaluateWithError(trust.0, &mut error) {
                return Ok(());
            }
            let why = Object::new(error).and_then(|e| read(&Object::new(CFErrorCopyDescription(e.0))?));
            Err(format!("the certificate is not accepted ({})", why.unwrap_or_else(|| "unknown why".into())))
        }
    }
}

pub struct Apple(Arc<Trust>);

impl Apple {
    /// Trusts the same issuers as the rest of the system, or only those in `authorities`.
    pub fn new(authorities: Option<&str>) -> Result<Self, Error> {
        let load = |file: &str| {
            let certificates: Option<Vec<Object>> = pem(&std::fs::read(file).ok()?)?
                .iter()
                .map(|one| {
                    // SAFETY: both copy what they are given.
                    unsafe {
                        let data = Object::new(CFDataCreate(null(), one.as_ptr(), one.len() as c_long))?;
                        Object::new(SecCertificateCreateWithData(null(), data.0))
                    }
                })
                .collect();
            array(&certificates?)
        };
        let authorities = match authorities {
            Some(file) => Some(load(file).ok_or_else(|| Kind::Tls("the issuers can't be read".into()))?),
            None => None,
        };
        Ok(Self(Arc::new(Trust { authorities, verify: true })))
    }

    /// Accepts any certificate. Only when the user has chosen it.
    pub fn unchecked() -> Result<Self, Error> {
        Ok(Self(Arc::new(Trust { authorities: None, verify: false })))
    }
}

impl Tls for Apple {
    fn connect(&self, socket: Socket, host: &str, deadline: Instant) -> Result<Box<dyn Stream>, Error> {
        match pump::open(socket, |mail| network::Network::start(mail, host, self.0.clone()), deadline) {
            Ok(stream) => Ok(stream),
            Err(Refused::Failed(error)) => Err(error),
            Err(Refused::Silent(socket)) => old::connect(&self.0, socket, host, deadline),
        }
    }
}
