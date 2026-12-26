//! Säkra förbindelser på macOS, iOS och tvOS: Network.framework, som klarar TLS
//! 1.3, och Secure Transport i reserv.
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

/// Systemets ord för ett fel.
fn reason(status: i32) -> String {
    // SAFETY: ger en ny text eller noll.
    let why = Object::new(unsafe { SecCopyErrorMessageString(status, null()) }).and_then(|t| read(&t));
    why.unwrap_or_else(|| format!("fel {status}"))
}

fn failed(status: i32) -> Error {
    Kind::Tls(reason(status)).into()
}

fn array(objects: &[Object]) -> Option<Object> {
    let raw: Vec<_> = objects.iter().map(|o| o.0).collect();
    // SAFETY: listan håller egna referenser till objekten.
    Object::new(unsafe { CFArrayCreate(null(), raw.as_ptr(), raw.len() as c_long, &raw const kCFTypeArrayCallBacks) })
}

/// Vilka certifikat som godtas.
struct Trust {
    /// Systemets, om inget sägs.
    authorities: Option<Object>,
    verify: bool,
}

impl Trust {
    /// Kan hämta utfärdare från nätet, så det kan ta tid.
    fn check(&self, trust: &Object, host: &str) -> Result<(), String> {
        let refused = || "certifikatet går inte att kontrollera".to_owned();
        let name = text(host).ok_or_else(refused)?;
        // SAFETY: alla objekt lever under anropen.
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
            Err(format!("certifikatet godkänns inte ({})", why.unwrap_or_else(|| "okänt varför".into())))
        }
    }
}

pub struct Apple(Arc<Trust>);

impl Apple {
    /// Litar på samma utfärdare som resten av systemet, eller bara på dem i `authorities`.
    pub fn new(authorities: Option<&str>) -> Result<Self, Error> {
        let load = |file: &str| {
            let certificates: Option<Vec<Object>> = pem(&std::fs::read(file).ok()?)?
                .iter()
                .map(|one| {
                    // SAFETY: båda kopierar det de får.
                    unsafe {
                        let data = Object::new(CFDataCreate(null(), one.as_ptr(), one.len() as c_long))?;
                        Object::new(SecCertificateCreateWithData(null(), data.0))
                    }
                })
                .collect();
            array(&certificates?)
        };
        let authorities = match authorities {
            Some(file) => Some(load(file).ok_or_else(|| Kind::Tls("utfärdarna går inte att läsa".into()))?),
            None => None,
        };
        Ok(Self(Arc::new(Trust { authorities, verify: true })))
    }

    /// Godtar vilket certifikat som helst. Bara när användaren har valt det.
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
