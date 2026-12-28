//! Licensraden, så som spellistor skriver den för Kodi. Tre former ger samma sak:
//!
//! - `license_key`: `adress|rubriker|kropp|svar`, med systemet i `license_type`
//! - `drm_legacy`: `system|adress|rubriker`
//! - `drm`: `{"system":{"license":{"server_url":…,"req_headers":…}}}`
//!
//! Beskrivningen är Kodis egen, för `inputstream.adaptive`. Kräver raden något vi inte gör
//! blir den oläsbar, och då frågas licensservern aldrig.
use super::System;
use super::json::Json;
use crate::net::url::{Url, percent_decode};
use std::fmt;

const MOST: usize = 64 << 10;
const MOST_HEADERS: usize = 100;

/// Vem som ska frågas, och hur. Frågan är alltid systemets egen och svaret tas som det är:
/// det är det enda raden får be om.
#[derive(Clone, PartialEq, Eq)]
pub struct License {
    pub system: System,
    pub url: Url,
    /// Bara till `url`, aldrig till en adress ur strömmen.
    pub headers: Vec<(String, String)>,
}

/// Varken adressen eller rubrikerna får synas.
impl fmt::Debug for License {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        write!(f, "License({:?})", self.system)
    }
}

/// Raden är en licensrad, men vi kan inte göra som den säger.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Unreadable;

fn is_web(text: &str) -> bool {
    let start = |scheme: &str| text.get(..scheme.len()).is_some_and(|t| t.eq_ignore_ascii_case(scheme));
    start("http://") || start("https://")
}

/// `Namn=värde&Namn=värde`, kodat som i en adress.
fn headers(text: &str) -> Result<Vec<(String, String)>, Unreadable> {
    let plain = |text: &str| String::from_utf8(percent_decode(&text.replace('+', " "))).map_err(|_| Unreadable);
    let mut out = Vec::new();
    for part in text.split('&').map(str::trim).filter(|p| !p.is_empty()) {
        let (name, value) = part.split_once('=').ok_or(Unreadable)?;
        let (name, value) = (plain(name)?.trim().to_owned(), plain(value)?.trim().to_owned());
        // En radbrytning skulle kunna smyga in en egen rad i frågan.
        if name.is_empty() || out.len() >= MOST_HEADERS || [&name, &value].iter().any(|t| t.chars().any(|c| c.is_control() && c != '\t')) {
            return Err(Unreadable);
        }
        out.push((name, value));
    }
    Ok(out)
}

impl License {
    /// `system` är det som står i `license_type`, om något gör det. Inget betyder att texten inte
    /// är en licensrad alls, utan till exempel en nyckel.
    pub fn parse(system: Option<System>, text: &str) -> Option<Result<Self, Unreadable>> {
        let text = text.trim();
        if text.len() > MOST {
            return None;
        }
        if text.starts_with('{') {
            return Self::from_json(system, &Json::parse(text)?);
        }
        let (first, rest) = text.split_once('|').unwrap_or((text, ""));
        // Namnet först, och sedan en adress: annars är det en nyckel.
        if let Some(named) = System::named(first) {
            let wrong = system.is_some_and(|s| s != named);
            let mut parts = rest.split('|').map(str::trim);
            let address = parts.next().filter(|a| a.contains("://"))?;
            let lines = parts.next().unwrap_or("");
            // Kodi har också ett fjärde fält, för nycklar. Mer än så känner vi inte.
            let extra = parts.any(|p| !p.is_empty());
            return Some(if wrong || extra { Err(Unreadable) } else { Self::new(named, address, headers(lines)) });
        }
        if !first.contains("://") {
            return None;
        }
        let mut parts = rest.split('|').map(str::trim);
        let mut part = || parts.next().unwrap_or("");
        let (lines, body, answer) = (part(), part(), part());
        let known = matches!(body, "" | "R{SSM}") && matches!(answer, "" | "R") && parts.next().is_none();
        Some(if known { Self::new(system.unwrap_or(System::ClearKey), first, headers(lines)) } else { Err(Unreadable) })
    }

    fn new(system: System, address: &str, headers: Result<Vec<(String, String)>, Unreadable>) -> Result<Self, Unreadable> {
        let address = address.trim();
        let url = Url::parse(address).ok().filter(|_| is_web(address)).ok_or(Unreadable)?;
        Ok(Self { system, url, headers: headers? })
    }

    /// Systemet som önskas, eller det första som vi känner igen.
    fn from_json(wanted: Option<System>, json: &Json) -> Option<Result<Self, Unreadable>> {
        let mut known = json.pairs().iter().filter_map(|(name, value)| Some((System::named(name)?, value)));
        let (system, value) = known.find(|(s, _)| wanted.is_none_or(|w| w == *s))?;
        let license = value.get("license")?;
        let address = license.get("server_url").and_then(Json::text).filter(|a| !a.is_empty())?;
        // Det här ändrar frågan eller svaret, och det gör vi inte.
        let empty = |v: &Json| matches!(v, Json::Text(t) if t.is_empty());
        let plain = ["req_data", "wrapper", "unwrapper", "unwrapper_params"].iter().all(|n| license.get(n).is_none_or(empty));
        let lines = match license.get("req_headers") {
            None => Ok(Vec::new()),
            Some(Json::Text(text)) => headers(text),
            Some(_) => Err(Unreadable),
        };
        Some(if plain { Self::new(system, address, lines) } else { Err(Unreadable) })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alla_former_av_licensraden() {
        let want = [("X-Namn".to_owned(), "a b=&c".to_owned()), ("Cookie".to_owned(), "k=1".to_owned())];
        let row = "X-Namn=a+b%3D%26c&Cookie=k%3D1";
        let json = format!(r#"{{"com.widevine.alpha":{{"license":{{"server_url":"https://server/väg?x=1","req_headers":"{row}"}}}}}}"#);
        for (system, text) in [
            (Some(System::Widevine), format!("https://server/väg?x=1|{row}|R{{SSM}}|R")),
            (Some(System::Widevine), format!("https://server/väg?x=1|{row}||")),
            (Some(System::Widevine), format!("https://server/väg?x=1|{row}")),
            (None, format!("com.widevine.alpha|https://server/väg?x=1|{row}")),
            (None, json),
        ] {
            let found = License::parse(system, &text).unwrap().unwrap();
            assert_eq!((found.system, &found.headers[..]), (System::Widevine, &want[..]), "{text}");
            assert_eq!((found.url.host.as_str(), found.url.target.as_str()), ("server", "/v%C3%A4g?x=1"));
            assert_eq!(format!("{found:?}"), "License(Widevine)");
        }
        assert_eq!(License::parse(None, "HTTPS://a").unwrap().unwrap().system, System::ClearKey);
        assert!(License::parse(Some(System::ClearKey), "org.w3.clearkey|http://a/b").unwrap().is_ok());
    }

    #[test]
    fn det_som_inte_gar_att_folja() {
        for text in [
            "https://a||b{SSM}|", "https://a||B{SSM}|", "https://a||D{SSM}|", "https://a||{\"x\":1}|", "https://a||R{SSM}|JBlicense", "https://a||R{SSM}|B", "https://a|||R|x",
            "ftp://a/b", "file:///etc/x||", "https://|", "https://a|utan likamed", "https://a|A=x%0d%0aB:y", "https://a|=x", "com.widevine.alpha|skd://a",
            "org.w3.clearkey|https://a|A=b|kid:nyckel",
            r#"{"com.widevine.alpha":{"license":{"server_url":"https://a","req_data":"x"}}}"#,
            r#"{"com.widevine.alpha":{"license":{"server_url":"https://a","wrapper":"base64"}}}"#,
            r#"{"com.widevine.alpha":{"license":{"server_url":"https://a","unwrapper":"json"}}}"#,
            r#"{"com.widevine.alpha":{"license":{"server_url":"https://a","req_headers":{"a":"b"}}}}"#,
            r#"{"com.widevine.alpha":{"license":{"server_url":"ftp://a"}}}"#,
        ] {
            assert_eq!(License::parse(None, text), Some(Err(Unreadable)), "{text}");
        }
        assert_eq!(License::parse(Some(System::ClearKey), "com.widevine.alpha|https://a"), Some(Err(Unreadable)));
        // Det här är inga licensrader.
        for text in ["", "00:11", "abc", "org.w3.clearkey|00:11", "{", "{}", r#"{"keys":[]}"#, r#"{"00":"11"}"#, r#"{"com.widevine.alpha":{}}"#] {
            assert_eq!(License::parse(None, text), None, "{text}");
        }
    }
}
