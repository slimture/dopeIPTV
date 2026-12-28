//! Nycklar från en licensserver, i W3C:s format för ClearKey (Encrypted Media Extensions,
//! "Clear Key License Format"): namnen på nycklarna skickas som JSON, och svaret är en
//! JWK Set (RFC 7517).
//!
//! Felen säger aldrig vart frågan gick, för adressen kan ge vem som helst nycklarna.
use super::error::{Cause, Error, Kind};
use super::http::Client;
use crate::demux::keys::number;
use crate::protect::vault::{Order, Outcome};
use crate::protect::{Id, json::Json};
use std::fmt::Write;
use std::time::{Duration, Instant};

/// En licens för ClearKey är några hundra bytes.
const MOST: usize = 64 << 10;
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
        let most = if order.patient { TIME } else { SHORT };
        client.options.connect_timeout = most.min(usual.0);
        client.options.response_timeout = most.min(usual.1);
        // Allt tillsammans, med omdirigeringar och nya försök, får ta en uppkoppling och ett svar.
        client.limit = Some(Instant::now() + client.options.connect_timeout + client.options.response_timeout);
        let result = ask(client, &order);
        client.limit = None;
        (client.options.connect_timeout, client.options.response_timeout) = usual;
        let result = match result {
            Err(error) if error.is_cancelled() => {
                client.vault.give_back();
                return Err(Kind::Cancelled.into());
            }
            Ok(data) => answer(&data).ok_or(Outcome::Wrong),
            Err(Error { kind: Kind::Status { code, .. }, .. }) => Err(Outcome::Refused(code)),
            Err(error) if matches!(error.kind, Kind::TooLarge(_) | Kind::Malformed(_) | Kind::Unsupported(_) | Kind::Redirects | Kind::Address(_)) => Err(Outcome::Wrong),
            // En stängd förbindelse betyder annars att kanalen inte sänder.
            Err(error) => Err(Outcome::Silent(Some(error.cause()).filter(|c| *c != Cause::Missing).unwrap_or(Cause::Down))),
        };
        client.vault.answer(&order.ids, result);
    }
    Ok(())
}

fn ask(client: &mut Client, order: &Order) -> Result<Vec<u8>, Error> {
    let body = question(&order.ids);
    let mut tries = 0;
    loop {
        tries += 1;
        let error = match client.post(&order.url, &body, &order.headers, MOST, "licensen") {
            Ok(data) => return Ok(data),
            Err(error) => error,
        };
        client.close();
        // Ett nej är ett nej, och den som är tyst har redan fått lång tid.
        let passing = match error.kind {
            Kind::Status { code, .. } => code >= 500 || code == 429,
            _ => !error.is_final() && matches!(error.cause(), Cause::Down | Cause::Missing | Cause::Unreachable),
        };
        if !passing || !order.patient || tries >= TRIES || client.limit.is_some_and(|l| l <= Instant::now()) || client.gives_up(&error) {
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
