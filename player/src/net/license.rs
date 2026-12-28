//! Nycklar från en licensserver, i W3C:s format för ClearKey (Encrypted Media Extensions,
//! "Clear Key License Format"): namnen på nycklarna skickas som JSON, och svaret är en
//! JWK Set (RFC 7517).
//!
//! För Widevine på Android är frågan och svaret systemets egna, och skickas som de är.
//!
//! Felen säger aldrig vart frågan gick, för adressen kan ge vem som helst nycklarna.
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

/// En licens för ClearKey är några hundra bytes.
const MOST: usize = 64 << 10;
/// En för Widevine kan vara större.
const MOST_SYSTEM: usize = 1 << 20;
const MOST_KEYS: usize = 1000;
/// Så länge får varje steg ta: bilden kan inte börja förrän svaret har kommit.
const TIME: Duration = Duration::from_secs(10);
/// Och när samma nyckel inte har gått att få förut: det andra i strömmen kan spela.
const SHORT: Duration = Duration::from_secs(3);
/// Så många gånger frågar vi när servern inte går att nå eller är trasig, och väntan emellan.
const TRIES: u32 = 3;
const WAIT: Duration = Duration::from_millis(500);

/// Frågan: `{"kids":[…],"type":"temporary"}`, med namnen i base64 för adresser utan utfyllnad.
fn question(ids: &[Id]) -> Vec<u8> {
    let mut out = String::from("{\"kids\":[");
    for (n, id) in ids.iter().enumerate() {
        let name = super::url::base64(id).replace('+', "-").replace('/', "_");
        let _ = write!(out, "{}\"{}\"", if n > 0 { "," } else { "" }, name.trim_end_matches('='));
    }
    out.push_str("],\"type\":\"temporary\"}");
    out.into_bytes()
}

/// Nycklarna i svaret. `None` när det inte är en licens.
fn answer(data: &[u8]) -> Option<Vec<(Id, Id)>> {
    let text = std::str::from_utf8(data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(data)).ok()?;
    let json = Json::parse(text)?;
    let Json::List(keys) = json.get("keys")? else { return None };
    let get = |key: &Json, name| key.get(name).and_then(Json::text).and_then(number);
    // Andra sorters nycklar ska hoppas över.
    let ours = keys.iter().filter(|k| k.get("kty").is_none_or(|t| t.text() == Some("oct")));
    Some(ours.filter_map(|k| Some((get(k, "kid")?, get(k, "k")?))).take(MOST_KEYS).collect())
}

/// Hämtar det som någon läsare väntar på, på den här förbindelsen. Bara ett avbrott är ett fel
/// här: hur det gick i övrigt står i `Vault`.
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
        // En stängd förbindelse betyder annars att kanalen inte sänder.
        _ => Outcome::Silent(Some(error.cause()).filter(|c| *c != Cause::Missing).unwrap_or(Cause::Down)),
    }
}

/// Det som hindrar en licens från systemet: ett svar att spara, eller ett avbrott.
enum Hinder {
    Outcome(Outcome),
    Cancelled,
    /// Enheten behöver ett certifikat först.
    Certificate,
    /// Alla sessioner är upptagna just nu.
    Busy,
}

/// `else_` är vad andra fel betyder.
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

/// En licens genom systemets Widevine. Bara ett avbrott är ett fel.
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
            // En gång räcker: hjälper det inte är det något annat som är fel.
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
            // En spelare som just stängdes kan ha den kvar en stund.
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

/// Hämtar enhetens certifikat, från adressen som systemet säger. Den är tillverkarens, så inget
/// av det som hör till leverantören följer med.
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
        // Det var inte licensservern som sade nej.
        Hinder::Outcome(Outcome::Refused(_) | Outcome::Wrong) => Hinder::Outcome(Outcome::Unsupported),
        other => other,
    })?;
    module.provisioned(answer, stop).map_err(|t| hinder(t, Outcome::Unsupported))
}

fn ask(client: &mut Client, url: &Url, body: &[u8], headers: &[(String, String)], most: usize, patient: bool) -> Result<Vec<u8>, Error> {
    // Allt tillsammans, med omdirigeringar och nya försök, får ta en uppkoppling och ett svar.
    client.limit = Some(Instant::now() + client.options.connect_timeout + client.options.response_timeout);
    let result = insist(client, url, body, headers, most, patient);
    client.limit = None;
    result
}

fn insist(client: &mut Client, url: &Url, body: &[u8], headers: &[(String, String)], most: usize, patient: bool) -> Result<Vec<u8>, Error> {
    let mut tries = 0;
    loop {
        tries += 1;
        let error = match client.post(url, body, headers, most, "licensen") {
            Ok(data) => return Ok(data),
            Err(error) => error,
        };
        client.close();
        // Ett nej är ett nej, och den som är tyst har redan fått lång tid.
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
        // Exemplen i W3C:s text.
        let id: Id = number("LwVHf8JLtPrv2GUXFW2v_A").unwrap();
        assert_eq!(question(&[id]), br#"{"kids":["LwVHf8JLtPrv2GUXFW2v_A"],"type":"temporary"}"#);
        let text = r#"{"keys":[{"kty":"oct","kid":"LwVHf8JLtPrv2GUXFW2v_A","k":"FmY0xnWCPCNaSpRG-tUuTQ"}],"type":"temporary"}"#;
        assert_eq!(answer(text.as_bytes()), Some(vec![(id, number("FmY0xnWCPCNaSpRG-tUuTQ").unwrap())]));
        assert_eq!(question(&[[0xff; 16], [0; 16]]), br#"{"kids":["_____________________w","AAAAAAAAAAAAAAAAAAAAAA"],"type":"temporary"}"#);
        // En nyckel av annan sort, en trasig och en rätt.
        let mixed = r#"{"keys":[{"kty":"RSA","kid":"LwVHf8JLtPrv2GUXFW2v_A","k":"x"},{"kty":"oct","kid":"kort","k":"a"},3,{"kid":"LwVHf8JLtPrv2GUXFW2v_A","k":"FmY0xnWCPCNaSpRG+tUuTQ=="}]}"#;
        assert_eq!(answer(mixed.as_bytes()).map(|k| k.len()), Some(1));
        for wrong in ["", "{", "[]", "{}", r#"{"keys":3}"#, "<html>", r#"{"keys":[{"kty":"oct""#, "\u{0}"] {
            assert_eq!(answer(wrong.as_bytes()), None, "{wrong}");
        }
        assert_eq!((answer(b"\xff\xfe"), answer(br#"{"keys":[]}"#)), (None, Some(Vec::new())));
    }
}
