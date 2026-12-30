//! Keys that the user has been given and enters, or whom to ask for them: ClearKey. They are never
//! printed, not even when debugging.
use crate::net::url::decode;
use crate::protect::vault::Device;
use crate::protect::widevine::{Maker, Session};
use crate::protect::{License, System, Vault, json::Json, license::Unreadable};
use std::fmt;
use std::sync::Arc;

type Key = [u8; 16];

#[derive(Clone, Default)]
pub struct Keys {
    given: Vec<(Option<Key>, Key)>,
    /// The license server, when one is given.
    line: Option<Result<License, Unreadable>>,
    /// Widevine, where the system has the keys.
    device: Device,
    /// What is known about the protection of the stream. Shared by everyone who reads it.
    vault: Vault,
}

/// Only what was given counts.
impl PartialEq for Keys {
    fn eq(&self, other: &Self) -> bool {
        (&self.given, &self.line, &self.device.line) == (&other.given, &other.line, &other.device.line)
    }
}

impl From<Vec<(Option<Key>, Key)>> for Keys {
    fn from(given: Vec<(Option<Key>, Key)>) -> Self {
        Self { given, ..Self::default() }
    }
}

impl fmt::Debug for Keys {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        write!(f, "Keys({})", self.given.len())
    }
}

/// The key to the segment being read, and what the decryption starts from (HLS, SAMPLE-AES).
#[derive(Clone, Copy, PartialEq, Eq)]
pub struct Secret {
    pub key: Key,
    pub iv: Key,
}

impl fmt::Debug for Secret {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("Secret")
    }
}

impl Keys {
    /// Recognizes what playlists usually have: `kid:key` with hex digits, several separated by commas, a
    /// single key, and JSON as in W3C's ClearKey or `{"kid":"key"}`. `KODIPROP` can have the name of the
    /// system first. If it is an address, the license server has the keys, see `License`.
    pub fn parse(text: &str) -> Option<Self> {
        const MOST: usize = 1000;
        let text = text.trim();
        let kodi = text.starts_with('{').then(|| Json::parse(text)).flatten().and_then(|json| named(&json));
        // A line for another system does not belong here.
        let line = License::parse(Some(System::ClearKey).filter(|_| text.starts_with('{')), text);
        if line.as_ref().is_some_and(|l| l.as_ref().is_ok_and(|l| l.system != System::ClearKey)) {
            return None;
        }
        if line.is_some() || kodi.is_some() {
            let given = kodi.unwrap_or_default();
            return Some(Self { given, line, ..Self::default() }).filter(|k| k.given.len() <= MOST);
        }
        let text = text.strip_prefix("org.w3.clearkey|").or(text.strip_prefix("clearkey|")).unwrap_or(text).trim();
        if text.is_empty() {
            return Some(Self::default());
        }
        let keys: Option<Vec<_>> = if text.starts_with('{') {
            json(text)
        } else {
            let pair = |part: &str| match part.trim().split_once(':') {
                Some((id, key)) => Some((Some(number(id)?), number(key)?)),
                None => Some((None, number(part)?)),
            };
            text.split(',').map(pair).collect()
        };
        keys.filter(|k| (1..=MOST).contains(&k.len())).map(Self::from)
    }

    /// Lets the system unlock Widevine. `line` is the license line, and empty when the stream's own
    /// address applies.
    pub fn with_widevine(mut self, line: Option<Result<License, Unreadable>>, system: Option<Maker>) -> Self {
        self.device = Device { line, system };
        self
    }

    /// Without the system's keys: what only they can open must not be saved.
    pub fn own_only(&self) -> Self {
        Self { device: Device::default(), ..self.clone() }
    }

    /// The same keys, for the stream that `vault` belongs to.
    pub fn within(&self, vault: &Vault) -> Self {
        vault.equip(&self.given, self.line.clone());
        if self.device.system.is_some() {
            vault.equip_device(self.device.clone());
        }
        Self { vault: vault.clone(), ..self.clone() }
    }

    pub fn vault(&self) -> &Vault {
        &self.vault
    }

    /// The same stream, but with a key that applies whatever the file says.
    pub fn listed(&self, key: Key) -> Self {
        Self { given: vec![(None, key)], vault: self.vault.clone(), ..Self::default() }
    }

    pub fn is_empty(&self) -> bool {
        self.given.is_empty()
    }

    /// The session that has the key, when it is the system that decrypts.
    pub fn session(&self, id: &Key) -> Option<Arc<Session>> {
        self.device.system.as_ref().and_then(|_| self.vault.session(id))
    }

    /// A given key goes before one from the license server.
    pub fn get(&self, id: &Key) -> Option<Key> {
        let exact = self.given.iter().find(|k| k.0.as_ref() == Some(id));
        exact.or_else(|| self.given.iter().find(|k| k.0.is_none())).map(|k| k.1).or_else(|| self.vault.key(id))
    }
}

/// Sixteen bytes as hex digits, with or without dashes, or as base64.
pub(crate) fn number(text: &str) -> Option<Key> {
    let text = text.trim().trim_matches('"');
    let digits: Vec<u8> = text.bytes().filter(|&b| b != b'-').collect();
    if digits.len() == 32 && digits.iter().all(u8::is_ascii_hexdigit) {
        let digit = |b: u8| char::from(b).to_digit(16).unwrap_or(0) as u8;
        return Some(std::array::from_fn(|i| digit(digits[2 * i]) << 4 | digit(digits[2 * i + 1])));
    }
    let text = text.trim_end_matches('=');
    if text.len() != 22 {
        return None;
    }
    decode(text)?.try_into().ok()
}

/// The keys in Kodi's `drm`: `{"org.w3.clearkey":{"license":{"keyids":{"kid":"key"}}}}`.
fn named(json: &Json) -> Option<Vec<(Option<Key>, Key)>> {
    let ours = json.pairs().iter().find(|(name, _)| System::named(name) == Some(System::ClearKey))?;
    let keys = ours.1.get("license")?.get("keyids")?.pairs().iter();
    keys.map(|(id, key)| Some((Some(number(id)?), number(key.text()?)?))).collect::<Option<Vec<_>>>().filter(|k| !k.is_empty())
}

/// Enough for a flat list: the strings in turn, not all of JSON.
fn json(text: &str) -> Option<Vec<(Option<Key>, Key)>> {
    let mut parts = text.split('"');
    let mut words = Vec::new();
    while let Some(between) = parts.next() {
        words.extend(between.contains('{').then_some("{"));
        words.extend(parts.next());
    }
    if !words.contains(&"keys") {
        let words: Vec<&str> = words.into_iter().filter(|w| *w != "{").collect();
        return words.chunks(2).map(|p| Some((Some(number(p[0])?), number(p.get(1)?)?))).collect();
    }
    let objects = words.split(|w| *w == "{").filter(|o| o.contains(&"k"));
    let after = |object: &[&str], name| object.iter().position(|w| *w == name).and_then(|at| number(object.get(at + 1)?));
    objects.map(|o| Some((Some(after(o, "kid")?), after(o, "k")?))).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alla_satt_att_skriva_nycklar() {
        let (id, key) = (std::array::from_fn(|i| i as u8), std::array::from_fn(|i| 0xf0 | i as u8));
        let one = Keys::from(vec![(Some(id), key)]);
        for text in [
            "000102030405060708090a0b0c0d0e0f:f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff",
            " org.w3.clearkey|00010203-0405-0607-0809-0a0b0c0d0e0f:F0F1F2F3F4F5F6F7F8F9FAFBFCFDFEFF ",
            "AAECAwQFBgcICQoLDA0ODw:8PHy8_T19vf4-fr7_P3-_w",
            r#"{"000102030405060708090a0b0c0d0e0f": "f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff"}"#,
            r#"{"org.w3.clearkey":{"license":{"keyids":{"000102030405060708090a0b0c0d0e0f":"f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff"}}}}"#,
            r#"{"keys":[{"kty":"oct","k":"8PHy8/T19vf4+fr7/P3+/w==","kid":"AAECAwQFBgcICQoLDA0ODw"}],"type":"temporary"}"#,
        ] {
            assert!(Keys::parse(text) == Some(one.clone()), "{text}");
        }
        assert_eq!(one.get(&id), Some(key));
        assert_eq!(one.get(&key), None);
        let alone = Keys::parse("f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff").unwrap();
        assert_eq!(alone.get(&id), Some(key));
        assert_eq!(Keys::parse(""), Some(Keys::default()));
        for wrong in ["{", "{}", "abc", "com.widevine.alpha|https://a/b", "00:11", r#"{"keys":[{"k":"x","kid":"y"}]}"#, r#"{"keys":"#, "å:ä", ","] {
            assert_eq!(Keys::parse(wrong), None, "{wrong}");
        }
        for line in ["https://a/b", "http://a/b|X=1|R{SSM}|R", "org.w3.clearkey|https://a/b|X=1", "https://a||b{SSM}|"] {
            let keys = Keys::parse(line).unwrap();
            assert!(keys.is_empty() && keys != Keys::default() && keys.get(&id).is_none(), "{line}");
            assert_eq!(format!("{keys:?}"), "Keys(0)");
        }
        assert_eq!(format!("{one:?} {:?}", Secret { key, iv: id }), "Keys(1) Secret");
    }
}
