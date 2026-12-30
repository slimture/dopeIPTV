//! Channel lists in M3U.
use std::path::Path;

/// More than this is not a list.
const MOST: usize = 500_000;

#[derive(Clone, Default, PartialEq, Eq)]
pub struct Channel {
    pub name: String,
    pub group: String,
    /// Often contains passwords: never shown or printed.
    pub address: String,
    /// What the service wants the player to call itself.
    pub agent: Option<String>,
}

impl std::fmt::Debug for Channel {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        write!(f, "{} ({})", self.name, self.group)
    }
}

/// An address that gives a list and not a broadcast?
pub fn is_list(address: &str) -> bool {
    let (path, query) = address.split_once('?').unwrap_or((address, ""));
    path.to_ascii_lowercase().ends_with(".m3u") || query.contains("type=m3u")
}

/// Are these the parts of an HLS broadcast and not channels?
pub fn is_hls(text: &str) -> bool {
    text.lines().take(50).any(|l| l.starts_with("#EXT-X-"))
}

/// `home` is the folder that the list's own files are relative to.
pub fn parse(text: &str, home: Option<&Path>) -> Vec<Channel> {
    let mut channels = Vec::new();
    let mut next = Channel::default();
    for line in text.trim_start_matches('\u{feff}').lines().map(str::trim) {
        if let Some(info) = line.strip_prefix("#EXTINF:") {
            let (fields, name) = split_name(info);
            next.name = name.trim().into();
            if let Some(group) = field(fields, "group-title") {
                next.group = group.into();
            }
            if next.name.is_empty() {
                next.name = field(fields, "tvg-name").unwrap_or_default().into();
            }
        } else if let Some(group) = line.strip_prefix("#EXTGRP:") {
            next.group = group.trim().into();
        } else if let Some(agent) = line.strip_prefix("#EXTVLCOPT:http-user-agent=") {
            next.agent = Some(agent.trim().into());
        } else if !line.is_empty() && !line.starts_with('#') {
            let mut channel = std::mem::take(&mut next);
            channel.address = match home {
                Some(home) if !line.contains("://") => home.join(line).to_string_lossy().into_owned(),
                _ => line.into(),
            };
            if channel.name.is_empty() {
                channel.name = title(&channel.address);
            }
            channels.push(channel);
            if channels.len() == MOST {
                break;
            }
        }
    }
    channels
}

/// The name comes after the first comma that is not within quotation marks.
fn split_name(info: &str) -> (&str, &str) {
    let mut quoted = false;
    for (at, c) in info.char_indices() {
        match c {
            '"' => quoted = !quoted,
            ',' if !quoted => return (&info[..at], &info[at + 1..]),
            _ => {}
        }
    }
    // One quotation mark too many: take the last comma instead.
    info.rsplit_once(',').unwrap_or((info, ""))
}

fn field<'a>(fields: &'a str, name: &str) -> Option<&'a str> {
    let start = fields.find(&format!("{name}=\""))? + name.len() + 2;
    fields[start..].split('"').next()
}

/// A name to show: that of the file, or only that of the host if it is an address.
pub fn title(address: &str) -> String {
    if address.contains("://") {
        return dopeplayer::net::url::Url::parse(address).map_or_else(|_| "Unknown address".into(), |url| url.host);
    }
    let name = Path::new(address).file_name().map(|n| n.to_string_lossy().into_owned());
    name.unwrap_or_else(|| "Unknown file".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kanaler_med_namn_och_grupper() {
        let text = "\u{feff}#EXTM3U\r\n\
            #EXTINF:-1 tvg-id=\"a\" group-title=\"Sverige, bas\",Ettan, HD\r\nhttp://u:hemligt@exempel.test/1.ts\r\n\
            #EXTINF:-1 tvg-name=\"Tvåan\",\n#EXTGRP:Nyheter\n#EXTVLCOPT:http-user-agent=Prov/1\nhttp://exempel.test/hemligt/2\n\
            \n#okänt\nhttp://exempel.test/hemligt/3\nfilmer/fyra.ts\n";
        let channels = parse(text, Some(Path::new("/tv")));
        let seen: Vec<_> = channels.iter().map(|c| (c.name.as_str(), c.group.as_str())).collect();
        assert_eq!(
            seen,
            [("Ettan, HD", "Sverige, bas"), ("Tvåan", "Nyheter"), ("exempel.test", ""), ("fyra.ts", "")]
        );
        assert_eq!(channels[1].agent.as_deref(), Some("Prov/1"));
        assert_eq!(channels[2].agent, None);
        assert_eq!(channels[3].address, "/tv/filmer/fyra.ts");
        assert!(!format!("{channels:?}").contains("hemligt"));
        assert!(is_list("http://a.test/get.php?username=x&type=m3u_plus") && is_list("http://a.test/L.M3U"));
        assert!(!is_list("http://a.test/live.m3u8") && is_hls("#EXTM3U\n#EXT-X-VERSION:3") && !is_hls(text));
    }
}
