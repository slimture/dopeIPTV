//! As much XML (1.0, fifth edition) as subtitles need, with mixed content and
//! spaces kept. Broken XML is read as far as possible. Custom entities are never expanded: they
//! stay as text, so a small file cannot grow into a large one.
use std::borrow::Cow;

/// Deeper than this the content is skipped.
const DEEPEST: usize = 64;
const MOST_NODES: usize = 400_000;
const MOST_ATTRIBUTES: usize = 64;

pub enum Child<'a> {
    Node(Node<'a>),
    Text(Cow<'a, str>),
}

/// The names are without prefix: `tts:color` is called `color`.
#[derive(Default)]
pub struct Node<'a> {
    pub name: &'a str,
    pub attributes: Vec<(&'a str, Cow<'a, str>)>,
    pub children: Vec<Child<'a>>,
}

impl<'a> Node<'a> {
    pub fn get(&self, name: &str) -> Option<&str> {
        self.attributes.iter().find(|a| a.0 == name).map(|a| a.1.trim())
    }

    pub fn nodes(&self) -> impl Iterator<Item = &Node<'a>> {
        self.children.iter().filter_map(|c| if let Child::Node(n) = c { Some(n) } else { None })
    }

    pub fn child(&self, name: &str) -> Option<&Node<'a>> {
        self.nodes().find(|n| n.name == name)
    }
}

fn local(name: &str) -> &str {
    name.rsplit(':').next().unwrap_or(name)
}

/// What begins with `&`, and how long it is.
fn entity(text: &str) -> Option<(char, usize)> {
    let end = text.bytes().take(12).position(|b| b == b';')?;
    let c = match &text[1..end] {
        "amp" => '&',
        "lt" => '<',
        "gt" => '>',
        "quot" => '"',
        "apos" => '\'',
        name => {
            let number = name.strip_prefix('#')?;
            let value = match number.strip_prefix('x') {
                Some(hex) => u32::from_str_radix(hex, 16).ok()?,
                None => number.parse().ok()?,
            };
            char::from_u32(value).filter(|c| !c.is_control() || matches!(c, '\n' | '\t' | '\r'))?
        }
    };
    Some((c, end + 1))
}

fn plain(text: &str) -> Cow<'_, str> {
    if !text.contains('&') {
        return Cow::Borrowed(text);
    }
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find('&') {
        out.push_str(&rest[..at]);
        let (c, used) = entity(&rest[at..]).unwrap_or(('&', 1));
        out.push(c);
        rest = &rest[at + used..];
    }
    out.push_str(rest);
    Cow::Owned(out)
}

/// Where the tag ends. A bracket inside quotation marks does not count.
fn close(tag: &str) -> Option<usize> {
    let mut quote = None;
    tag.bytes().position(|b| {
        match quote {
            Some(q) if q == b => quote = None,
            None if b == b'"' || b == b'\'' => quote = Some(b),
            None if b == b'>' => return true,
            _ => {}
        }
        false
    })
}

/// A DTD, with what is inside square brackets.
fn skip_doctype(text: &str) -> usize {
    let (mut quote, mut inside) = (None, 0usize);
    let end = text.bytes().position(|b| {
        match (quote, b) {
            (Some(q), _) if q == b => quote = None,
            (Some(_), _) => {}
            (None, b'"' | b'\'') => quote = Some(b),
            (None, b'[' | b'<') => inside += 1,
            (None, b']') => inside = inside.saturating_sub(1),
            (None, b'>') if inside <= 1 => return true,
            (None, b'>') => inside -= 1,
            _ => {}
        }
        false
    });
    end.map_or(text.len(), |e| e + 1)
}

fn attributes(mut text: &str) -> Vec<(&str, Cow<'_, str>)> {
    let mut out = Vec::new();
    while out.len() < MOST_ATTRIBUTES && let Some((name, rest)) = text.split_once('=') {
        let rest = rest.trim_start();
        let Some(quote) = rest.chars().next().filter(|c| matches!(c, '"' | '\'')) else { break };
        let Some((value, after)) = rest[1..].split_once(quote) else { break };
        let name = name.trim();
        if !name.starts_with("xmlns") {
            out.push((local(name), plain(value)));
        }
        text = after;
    }
    out
}

/// What is not content before the tag that `text` begins with: how long it is.
fn aside(text: &str) -> Option<usize> {
    let past = |end: &str| text.find(end).map_or(text.len(), |e| e + end.len());
    if text.starts_with("<!--") {
        Some(past("-->"))
    } else if text.starts_with("<?") {
        Some(past("?>"))
    } else if text.starts_with("<!") && !text.starts_with("<![CDATA[") {
        Some(skip_doctype(text))
    } else {
        None
    }
}

/// What the outermost tag is called, when the text is XML.
pub fn root(text: &str) -> Option<&str> {
    let mut rest = text.trim_start_matches('\u{feff}').trim_start();
    while let Some(size) = aside(rest) {
        rest = rest[size..].trim_start();
    }
    let rest = rest.strip_prefix('<')?;
    let end = rest.find(|c: char| c.is_whitespace() || matches!(c, '>' | '/'))?;
    Some(local(&rest[..end])).filter(|n| !n.is_empty())
}

/// The outermost tag with everything in it.
pub fn parse(text: &str) -> Option<Node<'_>> {
    let mut open: Vec<Node> = Vec::new();
    // How many tags deeper than we read.
    let mut below = 0usize;
    let mut count = 0;
    let mut rest = text.trim_start_matches('\u{feff}');
    let put = |open: &mut Vec<Node<'_>>| -> Option<()> {
        let node = open.pop()?;
        open.last_mut()?.children.push(Child::Node(node));
        Some(())
    };
    while !rest.is_empty() && count < MOST_NODES {
        let at = rest.find('<').unwrap_or(rest.len());
        if at > 0 {
            if let Some(node) = open.last_mut().filter(|_| below == 0) {
                node.children.push(Child::Text(plain(&rest[..at])));
                count += 1;
            }
            rest = &rest[at..];
            continue;
        }
        if let Some(size) = aside(rest) {
            rest = &rest[size..];
            continue;
        }
        if let Some(inside) = rest.strip_prefix("<![CDATA[") {
            let (text, after) = inside.split_once("]]>").unwrap_or((inside, ""));
            if let Some(node) = open.last_mut().filter(|_| below == 0) {
                node.children.push(Child::Text(Cow::Borrowed(text)));
                count += 1;
            }
            rest = after;
            continue;
        }
        let Some(end) = close(rest) else { break };
        let tag = &rest[1..end];
        rest = &rest[end + 1..];
        if let Some(name) = tag.strip_prefix('/') {
            if below > 0 {
                below -= 1;
                continue;
            }
            // A missing end tag is closed by the one outside it.
            let Some(at) = open.iter().rposition(|n| n.name == local(name.trim())) else { continue };
            while open.len() > at.max(1) {
                put(&mut open);
            }
            if at == 0 {
                break;
            }
            continue;
        }
        let (tag, empty) = tag.strip_suffix('/').map_or((tag, false), |t| (t, true));
        if open.len() >= DEEPEST {
            below += usize::from(!empty);
            continue;
        }
        let (name, extra) = tag.split_once(char::is_whitespace).unwrap_or((tag, ""));
        count += 1;
        open.push(Node { name: local(name), attributes: attributes(extra), children: Vec::new() });
        if empty {
            if open.len() == 1 {
                break;
            }
            put(&mut open);
        }
    }
    while open.len() > 1 {
        put(&mut open);
    }
    open.pop()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn show(node: &Node) -> String {
        let attributes: String = node.attributes.iter().map(|a| format!(" {}={}", a.0, a.1)).collect();
        let inside: String = node.children.iter().map(|c| match c { Child::Node(n) => show(n), Child::Text(t) => t.to_string() }).collect();
        format!("({}{attributes}|{inside})", node.name)
    }

    #[test]
    fn helt_och_trasigt() {
        for (text, wanted) in [
            ("\u{feff}<?xml version='1.0'?>\n<!-- a > b --><a:tt x:id = 'e\"n' b=\"&lt;&#65;&#x42;\"> hej <b/>å<![CDATA[<c>&amp;]]></a:tt> efter", "(tt id=e\"n b=<AB| hej (b|)å<c>&amp;)"),
            ("<!DOCTYPE t [<!ENTITY a \"]>\"> <!ENTITY b '&a;&a;'>]><t>&b;&amp;&nej</t>", "(t|&b;&&nej)"),
            ("<a><b>x<c>y</b>z</q></a>", "(a|(b|x(c|y))z)"),
            ("<a><b>x", "(a|(b|x))"),
            ("<a x='1", ""),
            ("<a x=1 y='>'>t</a>", "(a|t)"),
            ("inget", ""),
        ] {
            assert_eq!(parse(text).map(|n| show(&n)).unwrap_or_default(), wanted, "{text}");
        }
        assert_eq!((root("<?xml?>\n<!--x-->\n<tt:tt xml:lang='sv'>"), root("<html>"), root("1\n00:"), root("<")), (Some("tt"), Some("html"), None, None));
    }

    #[test]
    fn djupt_och_mycket() {
        let deep = format!("{}x{}y", "<a>".repeat(100_000), "</a>".repeat(99_999));
        let node = parse(&deep).unwrap();
        assert_eq!(show(&node).matches('(').count(), DEEPEST);
        assert!(show(&node).ends_with("y)"));
        let wide = "<a>".to_string() + &"<b/>".repeat(1_000_000);
        assert!(parse(&wide).unwrap().children.len() <= MOST_NODES);
    }
}
