//! Listor som bara pekar på strömmen: M3U utan huvud eller med bara adresser, PLS och ASX.
//! Webbradio och en del kanaler svarar med en sådan i stället för med själva strömmen.
use super::error::{Error, Kind};

/// Så många adresser ur en lista är det någon mening att prova.
pub const MOST: usize = 10;
/// Så djupt får listor peka på listor.
pub const DEPTH: usize = 5;
/// De här kan spelaren, när appen tillåter det.
const KNOWN: [&str; 9] = ["http", "https", "rtsp", "rtsps", "rtmp", "rtmps", "srt", "udp", "rtp"];

fn scheme(line: &str) -> Option<&str> {
    let (scheme, rest) = line.split_once("://")?;
    let ok = !rest.is_empty() && !scheme.is_empty() && scheme.len() < 12 && scheme.bytes().all(|b| b.is_ascii_alphanumeric() || b"+-.".contains(&b));
    ok.then_some(scheme)
}

/// Får adressen följas? `follow` är protokollen som appen tillåter.
pub fn allowed(address: &str, follow: &[String]) -> Result<(), Error> {
    let Some(scheme) = scheme(address) else { return Ok(()) }; // Räknas från listans adress.
    let known = KNOWN.into_iter().find(|k| k.eq_ignore_ascii_case(scheme)).ok_or(Kind::Denied("ett okänt protokoll"))?;
    if follow.iter().any(|f| f.eq_ignore_ascii_case(known)) { Ok(()) } else { Err(Kind::Denied(known).into()) }
}

fn starts(line: &str, word: &str) -> bool {
    line.get(..word.len()).is_some_and(|l| l.eq_ignore_ascii_case(word))
}

/// En lista med bitar, som HLS, men utan raden som ska stå först.
pub fn is_bare_hls(data: &[u8]) -> bool {
    let text = String::from_utf8_lossy(data);
    let first = text.trim_start_matches('\u{feff}').trim_start();
    starts(first, "#EXT") && !starts(first, "#EXTM3U") && text.lines().any(|l| l.starts_with("#EXT-X-TARGETDURATION"))
}

/// Adresserna i en sådan lista, i den ordning de ska provas. Inget när det är något
/// annat, som HLS. `listed`: servern säger att det är en spellista. `whole`: allt är läst.
pub fn entries(data: &[u8], listed: bool, whole: bool) -> Option<Vec<String>> {
    if data.contains(&0) {
        return None;
    }
    let text = String::from_utf8_lossy(data);
    let mut text = text.trim_start_matches('\u{feff}').trim_start();
    if !whole {
        text = &text[..text.rfind('\n')?]; // Den sista raden kan vara halv.
    }
    let first = text.lines().next()?.trim();
    let mut found = if starts(first, "[playlist]") {
        numbered(text, "file")
    } else if starts(first, "[reference]") {
        numbered(text, "ref")
    } else if starts(first, "<asx") {
        references(text)
    } else {
        lines(text, listed)?
    };
    found.truncate(MOST);
    Some(found)
}

/// En rad för varje adress, och resten är kommentarer.
fn lines(text: &str, listed: bool) -> Option<Vec<String>> {
    let lines = || text.lines().map(str::trim).filter(|l| !l.is_empty());
    let addresses = || lines().filter(|l| !l.starts_with('#'));
    let headed = lines().next().is_some_and(|l| starts(l, "#EXTM3U"));
    let titled = lines().any(|l| l.starts_with("#EXTINF"));
    if lines().any(|l| l.starts_with("#EXT-X-")) {
        return None;
    }
    let foreign = |l: &str| scheme(l).is_some_and(|s| !starts(s, "http"));
    if headed {
        // Med en längd på varje del kan det vara HLS av en slarvig server.
        let length = |l: &str| l.strip_prefix("#EXTINF:")?.split([',', ' ']).next()?.trim().parse::<f64>().ok();
        let parts = lines().filter_map(length).any(|l| l > 0.0);
        if parts && !addresses().any(foreign) {
            return None;
        }
    } else if !titled && !addresses().next().is_some_and(|a| scheme(a).is_some() || listed && !a.contains(' ')) {
        return None;
    }
    Some(addresses().map(str::to_owned).collect())
}

/// `File2=…` i ordning efter numret.
fn numbered(text: &str, word: &str) -> Vec<String> {
    let mut found: Vec<(u32, String)> = text.lines().filter_map(|line| {
        let (name, value) = line.split_once('=')?;
        let name = name.trim();
        let number = name.get(word.len()..).filter(|_| starts(name, word))?.parse().ok()?;
        Some((number, value.trim().to_owned())).filter(|v| !v.1.is_empty())
    }).collect();
    found.sort_by_key(|f| f.0);
    found.into_iter().map(|f| f.1).collect()
}

/// `<ref href="…">` i ASX, som sällan är riktig XML.
fn references(text: &str) -> Vec<String> {
    let lower = text.to_ascii_lowercase();
    let mut found = Vec::new();
    for (at, _) in lower.match_indices("<ref").chain(lower.match_indices("<entryref")) {
        let end = lower[at..].find('>').map_or(lower.len(), |e| at + e);
        let Some(from) = lower[at..end].find("href").map(|h| at + h + 4) else { continue };
        let value = text[from..end].trim_start().strip_prefix('=').map(str::trim_start).unwrap_or_default();
        let Some(quote) = value.chars().next().filter(|q| "\"'".contains(*q)) else { continue };
        if let Some(value) = value[1..].split(quote).next().filter(|v| !v.is_empty()) {
            found.push((at, value.trim().replace("&amp;", "&")));
        }
    }
    found.sort_by_key(|f| f.0);
    found.into_iter().map(|f| f.1).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bara_det_som_ar_en_lista() {
        let all = |text: &str| entries(text.as_bytes(), false, true).map(|v| v.join(" "));
        for (text, right) in [
            ("http://a/b", Some("http://a/b")),
            ("#x\nrtsp://a/b\nc\n", Some("rtsp://a/b c")),
            ("#EXTM3U\n#EXTINF:-1,x\na/b\n", Some("a/b")),
            ("#EXTM3U\n#EXTINF:5,x\na\n", None),
            ("#EXTM3U\n#EXTINF:5,x\nsrt://a:1\n", Some("srt://a:1")),
            ("#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:5,x\nhttp://a/b\n", None),
            ("[Playlist]\nFile10=c\nfile2=b\nFile1=a\nFileX=d\n", Some("a b c")),
            ("[playlist]\n", Some("")),
            ("hej på dig", None), ("", None), ("<html>http://a</html>", None), ("{\"a\":\"http://b\"}", None), ("http://", None), ("://a", None),
        ] {
            assert_eq!(all(text).as_deref(), right, "{text}");
        }
        assert_eq!(entries(b"http://a/b\nhttp://a/c", false, false), Some(vec!["http://a/b".into()]));
        assert_eq!(entries(b"a.mp3", true, true), Some(vec!["a.mp3".into()]));
        assert_eq!(entries(b"nekad, prova senare", true, true), None);
        assert_eq!(entries("http://å\n".repeat(99).as_bytes(), false, true).unwrap().len(), MOST);
        assert!(is_bare_hls(b"#EXTINF:1,\na\n#EXT-X-TARGETDURATION:1") && !is_bare_hls(b"#EXTINF:1,\na\n"));
    }

    #[test]
    fn skrap_gor_ingen_skada() {
        let text = "[playlist]\nFile1=å\n<asx><ref href='å'/><ENTRYREF HREF=\"b\">[Reference]\nRef1=ö#EXTM3U\n#EXTINF:-1,å\nrtsp://ä\n";
        let mut seed = 7u32;
        for _ in 0..20_000 {
            seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12_345);
            let (from, to) = ((seed >> 8) as usize % text.len(), (seed >> 16) as usize % text.len());
            let mut data = text.as_bytes()[from.min(to)..from.max(to)].to_vec();
            if let Some(byte) = data.get_mut(seed as usize % 7) {
                *byte = (seed >> 20) as u8;
            }
            let _ = (entries(&data, seed & 1 == 0, seed & 2 == 0), is_bare_hls(&data));
        }
    }
}
