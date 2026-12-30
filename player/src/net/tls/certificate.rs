//! The little that needs to be read from certificates where the system does not do it itself.
#[cfg(any(windows, test))]
use std::net::IpAddr;

fn base64(text: &[u8]) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(text.len() * 3 / 4);
    let (mut bits, mut count) = (0u32, 0);
    for &c in text.iter().filter(|c| !c.is_ascii_whitespace()) {
        let value = match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            b'=' => break,
            _ => return None,
        };
        bits = bits << 6 | u32::from(value);
        count += 6;
        if count >= 8 {
            count -= 8;
            out.push((bits >> count) as u8);
        }
    }
    Some(out)
}

/// All certificates in a file in PEM format, or nothing if anything is broken.
pub fn pem(text: &[u8]) -> Option<Vec<Vec<u8>>> {
    const BEGIN: &[u8] = b"-----BEGIN CERTIFICATE-----";
    const END: &[u8] = b"-----END CERTIFICATE-----";
    let find = |text: &[u8], what: &[u8]| text.windows(what.len()).position(|w| w == what);
    let (mut rest, mut all) = (text, Vec::new());
    while let Some(at) = find(rest, BEGIN) {
        rest = &rest[at + BEGIN.len()..];
        let end = find(rest, END)?;
        all.push(base64(&rest[..end]).filter(|c| !c.is_empty())?);
        rest = &rest[end + END.len()..];
    }
    Some(all).filter(|a| !a.is_empty())
}

/// The next part in DER: kind, content and the rest.
#[cfg(any(windows, test))]
fn part(data: &[u8]) -> Option<(u8, &[u8], &[u8])> {
    let (&[kind, first], rest) = data.split_first_chunk()?;
    let (length, rest) = match first {
        0..=0x7f => (usize::from(first), rest),
        0x81..=0x84 => {
            let (size, rest) = rest.split_at_checked(usize::from(first & 0x7f))?;
            (size.iter().fold(0, |n, &b| n << 8 | usize::from(b)), rest)
        }
        _ => return None,
    };
    let (inside, rest) = rest.split_at_checked(length)?;
    Some((kind, inside, rest))
}

/// Is the address among the names, or any host name when no address is given? `names` is the
/// extension subjectAltName.
#[cfg(any(windows, test))]
pub fn names_match(names: &[u8], address: Option<IpAddr>) -> bool {
    const HOST: u8 = 0x82;
    const ADDRESS: u8 = 0x87;
    let Some((0x30, mut names, _)) = part(names) else { return false };
    while let Some((kind, name, rest)) = part(names) {
        let same = match address {
            None => kind == HOST,
            Some(IpAddr::V4(a)) => kind == ADDRESS && name == a.octets(),
            Some(IpAddr::V6(a)) => kind == ADDRESS && name == a.octets(),
        };
        if same {
            return true;
        }
        names = rest;
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn laser_pem() {
        let one = "skräp\n-----BEGIN CERTIFICATE-----\nAQID\r\nBAU=\n-----END CERTIFICATE-----\n";
        assert_eq!(pem(one.as_bytes()), Some(vec![vec![1, 2, 3, 4, 5]]));
        assert_eq!(pem(one.repeat(3).as_bytes()).unwrap().len(), 3);
        for bad in ["", "AQID", &one.replace("AQ", "?Q"), &one.replace("END", "SLUT"), &one.replace("AQID\r\nBAU=", "")] {
            assert_eq!(pem(bad.as_bytes()), None, "{bad}");
        }
    }

    #[test]
    fn hittar_adressen_bland_namnen() {
        let v6 = "::1".parse::<std::net::Ipv6Addr>().unwrap();
        let names = [&[0x30, 29, 0x82, 3][..], b"a.b", &[0x87, 4, 127, 0, 0, 1, 0x87, 16], &v6.octets()].concat();
        let has = |names: &[u8], address: &str| names_match(names, Some(address.parse().unwrap()));
        assert!(has(&names, "127.0.0.1") && has(&names, "::1") && names_match(&names, None));
        assert!(!has(&names, "127.0.0.2"));
        // A name with the same bytes is not an address.
        assert!(!has(&[0x30, 6, 0x82, 4, 127, 0, 0, 1], "127.0.0.1"));
        // And an address is not a host name.
        assert!(!names_match(&[0x30, 6, 0x87, 4, 127, 0, 0, 1], None));
        for end in 0..names.len() {
            has(&names[..end], "9.9.9.9");
        }
    }
}
