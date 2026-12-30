//! Keys from a license server, in the W3C format for ClearKey (Encrypted Media Extensions,
//! "Clear Key License Format"): the names of the keys are sent as JSON, and the response is a
//! JWK Set (RFC 7517).
//!
//! For Widevine on Android the request and the response are the system's own, and are sent as they are.
//!
//! The errors never say where the request went, because the address can give anyone the keys.
use super::error::{Cause, Error, Kind};
use super::http::Client;
use crate::demux::keys::number;
use super::url::Url;
use crate::protect::vault::{Order, Outcome, Way};
use crate::protect::widevine::{Module, Session, Trouble, ndk};
use crate::protect::{Id, json::Json};
use std::fmt::Write;
use std::sync::Arc;
use std::time::{Duration, Instant};

/// A license for ClearKey is a few hundred bytes.
const MOST: usize = 64 << 10;
/// One for Widevine can be larger.
const MOST_SYSTEM: usize = 1 << 20;
const MOST_KEYS: usize = 1000;
/// How long each step may take: the picture cannot start until the response has arrived.
const TIME: Duration = Duration::from_secs(10);
/// And when the same key could not be obtained before: the rest of the stream can play.
const SHORT: Duration = Duration::from_secs(3);
/// How many times we ask when the server cannot be reached or is broken, and the wait in between.
const TRIES: u32 = 3;
const WAIT: Duration = Duration::from_millis(500);

/// The request: `{"kids":[…],"type":"temporary"}`, with the names in base64 for addresses without
/// padding.
fn question(ids: &[Id]) -> Vec<u8> {
    let mut out = String::from("{\"kids\":[");
    for (n, id) in ids.iter().enumerate() {
        let name = super::url::base64(id).replace('+', "-").replace('/', "_");
        let _ = write!(out, "{}\"{}\"", if n > 0 { "," } else { "" }, name.trim_end_matches('='));
    }
    out.push_str("],\"type\":\"temporary\"}");
    out.into_bytes()
}

/// The keys in the response. `None` when it is not a license.
fn answer(data: &[u8]) -> Option<Vec<(Id, Id)>> {
    let text = std::str::from_utf8(data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(data)).ok()?;
    let json = Json::parse(text)?;
    let Json::List(keys) = json.get("keys")? else { return None };
    let get = |key: &Json, name| key.get(name).and_then(Json::text).and_then(number);
    // Other kinds of keys are to be skipped.
    let ours = keys.iter().filter(|k| k.get("kty").is_none_or(|t| t.text() == Some("oct")));
    Some(ours.filter_map(|k| Some((get(k, "kid")?, get(k, "k")?))).take(MOST_KEYS).collect())
}

/// Fetches what some demuxer is waiting for, on this connection. Only a cancellation is an error
/// here: how it went otherwise is in `Vault`.
pub(super) fn fetch(client: &mut Client) -> Result<(), Error> {
    while let Some(order) = client.vault.take() {
        let usual = (client.options.connect_timeout, client.options.response_timeout);
        let most = if order.patient || matches!(order.way, Way::System { .. }) { TIME } else { SHORT };
        client.options.connect_timeout = most.min(usual.0);
        client.options.response_timeout = most.min(usual.1);
        let result = match &order.way {
            Way::Clear => ask(client, &order.url, &question(&order.ids), &order.headers, MOST, order.patient).map(Data::Keys),
            Way::System { pssh, session } => licensed(client, &order, pssh, session.clone()).map(Data::System),
        };
        (client.options.connect_timeout, client.options.response_timeout) = usual;
        let result = match result {
            Err(error) if error.is_cancelled() => {
                client.vault.give_back();
                return Err(Kind::Cancelled.into());
            }
            Ok(Data::Keys(data)) => answer(&data).ok_or(Outcome::Wrong),
            Ok(Data::System(result)) => {
                client.vault.answer_session(&order, result);
                continue;
            }
            Err(error) => Err(outcome(&error)),
        };
        client.vault.answer(&order.ids, result);
    }
    Ok(())
}

enum Data {
    Keys(Vec<u8>),
    System(Result<Arc<Session>, Outcome>),
}

fn outcome(error: &Error) -> Outcome {
    match error.kind {
        Kind::Status { code, .. } => Outcome::Refused(code),
        Kind::TooLarge(_) | Kind::Malformed(_) | Kind::Unsupported(_) | Kind::Redirects | Kind::Address(_) => Outcome::Wrong,
        // A closed connection otherwise means that the channel is not broadcasting.
        _ => Outcome::Silent(Some(error.cause()).filter(|c| *c != Cause::Missing).unwrap_or(Cause::Down)),
    }
}

/// What prevents a license from the system: an answer to save, or a cancellation.
enum Hinder {
    Outcome(Outcome),
    Cancelled,
    /// The device needs a certificate first.
    Certificate,
    /// All sessions are busy right now.
    Busy,
}

/// `else_` is what other errors mean.
fn hinder(trouble: Trouble, else_: Outcome) -> Hinder {
    match trouble {
        Trouble::Cancelled => Hinder::Cancelled,
        Trouble::Code(ndk::NOT_PROVISIONED) => Hinder::Certificate,
        Trouble::Code(ndk::BUSY) => Hinder::Busy,
        Trouble::Code(ndk::REVOKED) | Trouble::Missing | Trouble::Silent => Hinder::Outcome(Outcome::Unsupported),
        Trouble::Code(_) => Hinder::Outcome(else_),
    }
}

fn hindered(error: &Error) -> Hinder {
    if error.is_cancelled() { Hinder::Cancelled } else { Hinder::Outcome(outcome(error)) }
}

/// A license through the system's Widevine. Only a cancellation is an error.
fn licensed(client: &mut Client, order: &Order, pssh: &[u8], old: Option<Arc<Session>>) -> Result<Result<Arc<Session>, Outcome>, Error> {
    let cancel = client.cancel().clone();
    let stop = || cancel.is_cancelled();
    let module = match client.vault.module(&stop) {
        Ok(module) => module,
        Err(Trouble::Cancelled) => return Err(Kind::Cancelled.into()),
        Err(_) => return Ok(Err(Outcome::Unsupported)),
    };
    let mut tries = 0;
    let mut certified = false;
    loop {
        tries += 1;
        let hinder = match exchange(client, order, pssh, old.clone(), &module, &stop) {
            Ok(session) => return Ok(Ok(session)),
            // Once is enough: if it does not help, something else is wrong.
            Err(Hinder::Certificate) if !certified => {
                certified = true;
                match certify(client, &module, &stop) {
                    Ok(()) => continue,
                    Err(hinder) => hinder,
                }
            }
            Err(hinder) => hinder,
        };
        match hinder {
            Hinder::Outcome(outcome) => return Ok(Err(outcome)),
            Hinder::Cancelled => return Err(Kind::Cancelled.into()),
            // A player that was just closed may keep it for a while.
            Hinder::Busy if tries < TRIES => client.rest_for((WAIT * tries).mul_f32(client.options.waits))?,
            Hinder::Busy | Hinder::Certificate => return Ok(Err(Outcome::Unsupported)),
        }
    }
}

fn exchange(client: &mut Client, order: &Order, pssh: &[u8], old: Option<Arc<Session>>, module: &Arc<Module>, stop: &dyn Fn() -> bool) -> Result<Arc<Session>, Hinder> {
    let session = match old {
        Some(session) => session,
        None => Session::open(module, pssh.to_vec(), stop).map_err(|t| hinder(t, Outcome::Unsupported))?,
    };
    let body = session.request(stop).map_err(|t| hinder(t, Outcome::Unsupported))?;
    let mut headers = order.headers.clone();
    if !headers.iter().any(|h| h.0.eq_ignore_ascii_case("Content-Type")) {
        headers.push(("Content-Type".into(), "application/octet-stream".into()));
    }
    let answer = ask(client, &order.url, &body, &headers, MOST_SYSTEM, order.patient).map_err(|e| hindered(&e))?;
    session.provide(answer, stop).map_err(|t| hinder(t, Outcome::Wrong))?;
    Ok(session)
}

/// Fetches the device's certificate, from the address that the system says. It is the manufacturer's,
/// so nothing that belongs to the provider follows along.
fn certify(client: &mut Client, module: &Arc<Module>, stop: &dyn Fn() -> bool) -> Result<(), Hinder> {
    let (request, address) = module.provision(stop).map_err(|t| hinder(t, Outcome::Unsupported))?;
    let mark = if address.contains('?') { '&' } else { '?' };
    let url = Url::parse(&format!("{address}{mark}signedRequest={}", String::from_utf8_lossy(&request)));
    let url = url.map_err(|_| Hinder::Outcome(Outcome::Unsupported))?;
    let headers = std::mem::take(&mut client.options.headers);
    let agent = std::mem::replace(&mut client.options.user_agent, concat!("dopeplayer/", env!("CARGO_PKG_VERSION")).into());
    let answer = ask(client, &url, &[], &[("Content-Type".into(), "application/json".into())], MOST_SYSTEM, true);
    (client.options.headers, client.options.user_agent) = (headers, agent);
    let answer = answer.map_err(|error| match hindered(&error) {
        // It was not the license server that said no.
        Hinder::Outcome(Outcome::Refused(_) | Outcome::Wrong) => Hinder::Outcome(Outcome::Unsupported),
        other => other,
    })?;
    module.provisioned(answer, stop).map_err(|t| hinder(t, Outcome::Unsupported))
}

fn ask(client: &mut Client, url: &Url, body: &[u8], headers: &[(String, String)], most: usize, patient: bool) -> Result<Vec<u8>, Error> {
    // Everything together, with redirects and new attempts, may take one connection and one response.
    client.limit = Some(Instant::now() + client.options.connect_timeout + client.options.response_timeout);
    let result = insist(client, url, body, headers, most, patient);
    client.limit = None;
    result
}

fn insist(client: &mut Client, url: &Url, body: &[u8], headers: &[(String, String)], most: usize, patient: bool) -> Result<Vec<u8>, Error> {
    let mut tries = 0;
    loop {
        tries += 1;
        let error = match client.post(url, body, headers, most, "the license") {
            Ok(data) => return Ok(data),
            Err(error) => error,
        };
        client.close();
        // A no is a no, and one that is silent has already had a long time.
        let passing = match error.kind {
            Kind::Status { code, .. } => code >= 500 || code == 429,
            _ => !error.is_final() && matches!(error.cause(), Cause::Down | Cause::Missing | Cause::Unreachable),
        };
        if !passing || !patient || tries >= TRIES || client.limit.is_some_and(|l| l <= Instant::now()) || client.gives_up(&error) {
            return Err(error);
        }
        client.rest_for((WAIT * tries).mul_f32(client.options.waits))?;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fraga_och_svar_som_i_beskrivningen() {
        // The examples in the W3C text.
        let id: Id = number("LwVHf8JLtPrv2GUXFW2v_A").unwrap();
        assert_eq!(question(&[id]), br#"{"kids":["LwVHf8JLtPrv2GUXFW2v_A"],"type":"temporary"}"#);
        let text = r#"{"keys":[{"kty":"oct","kid":"LwVHf8JLtPrv2GUXFW2v_A","k":"FmY0xnWCPCNaSpRG-tUuTQ"}],"type":"temporary"}"#;
        assert_eq!(answer(text.as_bytes()), Some(vec![(id, number("FmY0xnWCPCNaSpRG-tUuTQ").unwrap())]));
        assert_eq!(question(&[[0xff; 16], [0; 16]]), br#"{"kids":["_____________________w","AAAAAAAAAAAAAAAAAAAAAA"],"type":"temporary"}"#);
        // A key of another kind, a broken one and a correct one.
        let mixed = r#"{"keys":[{"kty":"RSA","kid":"LwVHf8JLtPrv2GUXFW2v_A","k":"x"},{"kty":"oct","kid":"kort","k":"a"},3,{"kid":"LwVHf8JLtPrv2GUXFW2v_A","k":"FmY0xnWCPCNaSpRG+tUuTQ=="}]}"#;
        assert_eq!(answer(mixed.as_bytes()).map(|k| k.len()), Some(1));
        for wrong in ["", "{", "[]", "{}", r#"{"keys":3}"#, "<html>", r#"{"keys":[{"kty":"oct""#, "\u{0}"] {
            assert_eq!(answer(wrong.as_bytes()), None, "{wrong}");
        }
        assert_eq!((answer(b"\xff\xfe"), answer(br#"{"keys":[]}"#)), (None, Some(Vec::new())));
    }
}
