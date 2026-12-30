//! As much XML as an MPD needs: elements, attributes and text. No custom
//! entities, because a malicious file can grow with them.
use std::borrow::Cow;

const MOST_NODES: usize = 300_000;
const MOST_DEPTH: usize = 40;

#[derive(Debug, Default)]
pub struct Node<'a> {
    /// Without prefix.
    pub name: &'a str,
    attributes: Vec<(&'a str, &'a str)>,
    pub children: Vec<Node<'a>>,
    text: &'a str,
}

/// `&amp;` and the like. What cannot be understood is left as it is.
fn plain(text: &str) -> Cow<'_, str> {
    if !text.contains('&') {
        return Cow::Borrowed(text);
    }
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find('&') {
        out.push_str(&rest[..at]);
        rest = &rest[at..];
        let known = rest.find(';').filter(|end| *end < 12).and_then(|end| {
            let name = &rest[1..end];
            let number = |n: &str| match n.strip_prefix(['x', 'X']) {
                Some(hex) => u32::from_str_radix(hex, 16).ok(),
                None => n.parse().ok(),
            };
            let c = match name {
                "amp" => '&',
                "lt" => '<',
                "gt" => '>',
                "quot" => '"',
                "apos" => '\'',
                _ => char::from_u32(number(name.strip_prefix('#')?)?)?,
            };
            Some((c, end + 1))
        });
        let (c, length) = known.unwrap_or(('&', 1));
        out.push(c);
        rest = &rest[length..];
    }
    out.push_str(rest);
    Cow::Owned(out)
}

fn local(name: &str) -> &str {
    name.rsplit(':').next().unwrap_or(name)
}

impl<'a> Node<'a> {
    pub fn get(&self, name: &str) -> Option<Cow<'a, str>> {
        self.attributes.iter().find(|a| a.0 == name).map(|a| plain(a.1.trim()))
    }

    pub fn all<'n>(&'n self, name: &'n str) -> impl Iterator<Item = &'n Node<'a>> {
        self.children.iter().filter(move |c| c.name == name)
    }

    pub fn child(&self, name: &str) -> Option<&Node<'a>> {
        self.children.iter().find(|c| c.name == name)
    }

    pub fn text(&self) -> Cow<'a, str> {
        plain(self.text.trim())
    }
}

/// The name and the attributes in a tag.
fn tag(text: &str) -> Node<'_> {
    let end = text.find(|c: char| c.is_whitespace()).unwrap_or(text.len());
    let mut node = Node { name: local(&text[..end]), ..Node::default() };
    let mut rest = &text[end..];
    while let Some((name, after)) = rest.split_once('=') {
        let after = after.trim_start();
        let Some(quote) = after.chars().next().filter(|c| matches!(c, '"' | '\'')) else { break };
        let Some((value, next)) = after[1..].split_once(quote) else { break };
        node.attributes.push((local(name.trim()), value));
        rest = next;
    }
    node
}

/// The outermost element. `None` when it is not complete XML.
pub fn parse(text: &str) -> Option<Node<'_>> {
    let mut open: Vec<Node> = Vec::new();
    let (mut rest, mut count) = (text, 0);
    loop {
        let at = rest.find('<')?;
        if let Some(node) = open.last_mut() && node.text.trim().is_empty() {
            node.text = &rest[..at];
        }
        rest = &rest[at..];
        if let Some(after) = rest.strip_prefix("<!--") {
            rest = &after[after.find("-->")? + 3..];
            continue;
        }
        if let Some(after) = rest.strip_prefix("<![CDATA[") {
            rest = &after[after.find("]]>")? + 3..];
            continue;
        }
        if rest.starts_with("<!") || rest.starts_with("<?") {
            rest = &rest[rest.find('>')? + 1..];
            continue;
        }
        // A greater-than sign inside quotation marks belongs to the value.
        let mut quote = None;
        let end = rest.bytes().position(|b| match quote {
            Some(q) => {
                quote = Some(q).filter(|q| *q != b);
                false
            }
            None => {
                quote = Some(b).filter(|b| matches!(b, b'"' | b'\''));
                b == b'>'
            }
        })?;
        let inside = &rest[1..end];
        rest = &rest[end + 1..];
        let done = if inside.starts_with('/') {
            Some(open.pop()?)
        } else {
            count += 1;
            if count > MOST_NODES || open.len() >= MOST_DEPTH {
                return None;
            }
            let node = tag(inside.trim_end_matches('/'));
            if inside.ends_with('/') {
                Some(node)
            } else {
                open.push(node);
                None
            }
        };
        if let Some(node) = done {
            match open.last_mut() {
                Some(parent) => parent.children.push(node),
                None => return Some(node),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn element_attribut_och_text() {
        let text = "\u{feff}<?xml version='1.0'?><!DOCTYPE a [<!ENTITY x 'y'>]><!-- <b/> -->\n\
            <x:MPD a = \"1 &lt; 2\" x:href='b?c=1&amp;d=&#50;&okänd;' tom=''><P>\n <!-- hej -->t&amp;t </P><P i=\"a>b\"/></x:MPD><rest>";
        let node = parse(text).unwrap();
        assert_eq!((node.name, node.children.len()), ("MPD", 2));
        assert_eq!((node.get("a").unwrap(), node.get("href").unwrap()), ("1 < 2".into(), "b?c=1&d=2&okänd;".into()));
        assert_eq!((node.get("tom").unwrap(), node.get("b")), ("".into(), None));
        assert_eq!((node.child("P").unwrap().text(), node.all("P").nth(1).unwrap().get("i").unwrap()), ("t&t".into(), "a>b".into()));
        for bad in ["", "<", "<a>", "<a", "</a>", "<a b='></a>", "hej", "<!--"] {
            assert!(parse(bad).is_none(), "{bad}");
        }
        assert!(parse(&"<a>".repeat(100_000)).is_none() && parse(&format!("<a>{}</a>", "<b/>".repeat(400_000))).is_none());
    }
}
