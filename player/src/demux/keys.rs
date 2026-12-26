//! Nycklar som användaren själv har fått och anger: ClearKey. De skrivs aldrig
//! ut, inte ens i felsökning.
use crate::net::url::decode;
use std::fmt;

type Key = [u8; 16];

#[derive(Clone, Default, PartialEq, Eq)]
pub struct Keys(Vec<(Option<Key>, Key)>);

impl fmt::Debug for Keys {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        write!(f, "Keys({})", self.0.len())
    }
}

/// Nyckeln till biten som läses, och det upplåsningen börjar från (HLS, SAMPLE-AES).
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
    /// Känner igen det som spellistor brukar ha: `kid:nyckel` med hexsiffror,
    /// flera med komma mellan, en ensam nyckel, och JSON som i W3C:s ClearKey
    /// eller `{"kid":"nyckel"}`. `KODIPROP` kan ha systemets namn först.
    pub fn parse(text: &str) -> Option<Self> {
        const MOST: usize = 1000;
        let text = text.trim();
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
        keys.filter(|k| (1..=MOST).contains(&k.len())).map(Self)
    }

    /// En nyckel som gäller vad som än står i filen.
    pub fn any(key: Key) -> Self {
        Self(vec![(None, key)])
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    pub fn get(&self, id: &Key) -> Option<&Key> {
        let exact = self.0.iter().find(|k| k.0.as_ref() == Some(id));
        exact.or_else(|| self.0.iter().find(|k| k.0.is_none())).map(|k| &k.1)
    }
}

/// Sexton bytes som hexsiffror, med eller utan streck, eller som base64.
fn number(text: &str) -> Option<Key> {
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

/// Räcker för en platt lista: strängarna i tur och ordning, inte hela JSON.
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
        let one = Keys(vec![(Some(id), key)]);
        for text in [
            "000102030405060708090a0b0c0d0e0f:f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff",
            " org.w3.clearkey|00010203-0405-0607-0809-0a0b0c0d0e0f:F0F1F2F3F4F5F6F7F8F9FAFBFCFDFEFF ",
            "AAECAwQFBgcICQoLDA0ODw:8PHy8_T19vf4-fr7_P3-_w",
            r#"{"000102030405060708090a0b0c0d0e0f": "f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff"}"#,
            r#"{"keys":[{"kty":"oct","k":"8PHy8/T19vf4+fr7/P3+/w==","kid":"AAECAwQFBgcICQoLDA0ODw"}],"type":"temporary"}"#,
        ] {
            assert!(Keys::parse(text) == Some(one.clone()), "{text}");
        }
        assert_eq!(one.get(&id), Some(&key));
        assert_eq!(one.get(&key), None);
        let alone = Keys::parse("f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff").unwrap();
        assert_eq!(alone.get(&id), Some(&key));
        assert_eq!(Keys::parse(""), Some(Keys::default()));
        for wrong in ["{", "{}", "abc", "https://a/b", "00:11", r#"{"keys":[{"k":"x","kid":"y"}]}"#, r#"{"keys":"#, "å:ä", ","] {
            assert_eq!(Keys::parse(wrong), None, "{wrong}");
        }
        assert_eq!(format!("{one:?} {:?}", Secret { key, iv: id }), "Keys(1) Secret");
    }
}
