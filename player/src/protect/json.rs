//! JSON (RFC 8259), så mycket som en licens och en inställning behöver.
const MOST_DEPTH: usize = 16;

#[derive(Debug, Clone, PartialEq)]
pub enum Json {
    /// `null`, `true` och tal: inget av dem används.
    Other,
    Text(String),
    List(Vec<Json>),
    Map(Vec<(String, Json)>),
}

impl Json {
    /// `None` när det inte är hel JSON och inget mer.
    pub fn parse(text: &str) -> Option<Self> {
        let mut reader = Reader { rest: text.trim_start() };
        let value = reader.value(0)?;
        reader.rest.is_empty().then_some(value)
    }

    pub fn get(&self, name: &str) -> Option<&Self> {
        if let Self::Map(all) = self { all.iter().find(|p| p.0 == name).map(|p| &p.1) } else { None }
    }

    pub fn text(&self) -> Option<&str> {
        if let Self::Text(text) = self { Some(text) } else { None }
    }

    pub fn list(&self) -> &[Self] {
        if let Self::List(all) = self { all } else { &[] }
    }

    pub fn pairs(&self) -> &[(String, Self)] {
        if let Self::Map(all) = self { all } else { &[] }
    }
}

struct Reader<'a> {
    rest: &'a str,
}

impl Reader<'_> {
    fn take(&mut self, what: &str) -> Option<()> {
        self.rest = self.rest.strip_prefix(what)?.trim_start();
        Some(())
    }

    fn value(&mut self, depth: usize) -> Option<Json> {
        if depth > MOST_DEPTH {
            return None;
        }
        match self.rest.as_bytes().first()? {
            b'"' => self.string().map(Json::Text),
            b'[' => {
                self.take("[")?;
                let mut all = Vec::new();
                while !self.rest.starts_with(']') {
                    if !all.is_empty() {
                        self.take(",")?;
                    }
                    all.push(self.value(depth + 1)?);
                }
                self.take("]")?;
                Some(Json::List(all))
            }
            b'{' => {
                self.take("{")?;
                let mut all = Vec::new();
                while !self.rest.starts_with('}') {
                    if !all.is_empty() {
                        self.take(",")?;
                    }
                    let name = self.string()?;
                    self.take(":")?;
                    all.push((name, self.value(depth + 1)?));
                }
                self.take("}")?;
                Some(Json::Map(all))
            }
            _ => {
                let end = self.rest.find(|c: char| !c.is_ascii_alphanumeric() && !"+-.".contains(c)).unwrap_or(self.rest.len());
                let (word, rest) = self.rest.split_at(end);
                let known = matches!(word, "null" | "true" | "false") || word.parse::<f64>().is_ok_and(f64::is_finite) && !word.starts_with('+');
                self.rest = rest.trim_start();
                known.then_some(Json::Other)
            }
        }
    }

    fn string(&mut self) -> Option<String> {
        let mut rest = self.rest.strip_prefix('"')?;
        let mut out = String::new();
        loop {
            let at = rest.find(|c: char| c == '"' || c == '\\' || c < ' ')?;
            out.push_str(&rest[..at]);
            let mark = rest.as_bytes()[at];
            rest = &rest[at + 1..];
            match mark {
                b'"' => {
                    self.rest = rest.trim_start();
                    return Some(out);
                }
                b'\\' => {
                    let c = rest.chars().next()?;
                    rest = &rest[c.len_utf8()..];
                    out.push(match c {
                        '"' | '\\' | '/' => c,
                        'b' => '\u{8}',
                        'f' => '\u{c}',
                        'n' => '\n',
                        'r' => '\r',
                        't' => '\t',
                        'u' => {
                            let first = unit(&mut rest)?;
                            let code = match first {
                                0xd800..0xdc00 => {
                                    rest = rest.strip_prefix("\\u")?;
                                    let second = unit(&mut rest).filter(|c| (0xdc00..0xe000).contains(c))?;
                                    0x10000 + ((first - 0xd800) << 10) + (second - 0xdc00)
                                }
                                _ => first,
                            };
                            char::from_u32(code)?
                        }
                        _ => return None,
                    });
                }
                _ => return None,
            }
        }
    }
}

fn unit(rest: &mut &str) -> Option<u32> {
    let digits = rest.get(..4).filter(|d| d.bytes().all(|b| b.is_ascii_hexdigit()))?;
    *rest = &rest[4..];
    u32::from_str_radix(digits, 16).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn helt_och_trasigt() {
        let value = Json::parse(r#" { "a" : [1, -2.5e3, null, "x\n\u00e5\ud83d\ude00\/"], "b":{} , "c":"" } "#).unwrap();
        assert_eq!(value.get("a").unwrap().list()[3].text(), Some("x\nå😀/"));
        assert_eq!((value.get("b").unwrap().pairs().len(), value.get("c").unwrap().text(), value.get("d")), (0, Some(""), None));
        for bad in ["", "{", "[1,]", "[1 2]", "{\"a\"}", "{\"a\":}", "\"a", "\"\\x\"", "\"\\ud800\"", "\"\\u12\"", "nej", "[] []", "{'a':1}", "\"\n\"", "\"\\", "inf", "\"\\u12å\""] {
            assert_eq!(Json::parse(bad), None, "{bad}");
        }
        assert_eq!(Json::parse(&"[".repeat(1_000_000)), None);
        assert!(Json::parse(&format!("{}{}", "[".repeat(10), "]".repeat(10))).is_some());
    }
}
