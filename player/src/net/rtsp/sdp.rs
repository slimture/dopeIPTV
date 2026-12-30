//! SDP (RFC 8866): which streams the server has, and how they are packed.
use super::super::error::{Error, Kind};

const MOST: usize = 64;

#[derive(Debug, Default, Clone)]
pub struct Media {
    /// "video", "audio" or something else.
    pub what: String,
    pub payload: u8,
    /// In upper case.
    pub codec: String,
    pub clock: u32,
    pub control: Option<String>,
    pub language: Option<String>,
    format: Vec<(String, String)>,
}

#[derive(Debug, Default)]
pub struct Sdp {
    pub control: Option<String>,
    /// The length of the film, in seconds. Missing for a live stream.
    pub length: Option<f64>,
    pub media: Vec<Media>,
}

impl Media {
    pub fn get(&self, name: &str) -> Option<&str> {
        self.format.iter().find(|f| f.0 == name).map(|f| f.1.as_str())
    }

    pub fn number(&self, name: &str) -> usize {
        self.get(name).and_then(|v| v.parse().ok()).unwrap_or(0)
    }
}

pub fn parse(data: &[u8]) -> Result<Sdp, Error> {
    let text = String::from_utf8_lossy(data);
    let mut sdp = Sdp::default();
    if !text.trim_start().starts_with("v=") {
        return Err(Kind::Malformed("the description of the streams").into());
    }
    for line in text.lines().map(str::trim) {
        let Some((kind, value)) = line.split_once('=') else { continue };
        if kind == "m" {
            let words: Vec<&str> = value.split_whitespace().collect();
            let Some(payload) = words.get(3).and_then(|p| p.parse().ok()) else { continue };
            if sdp.media.len() >= MOST {
                return Err(Kind::TooLarge("the description of the streams").into());
            }
            // These numbers mean the same thing everywhere (RFC 3551).
            let codec = match payload {
                14 => "MPA",
                32 => "MPV",
                33 => "MP2T",
                _ => "",
            };
            sdp.media.push(Media { what: words[0].into(), payload, codec: codec.into(), clock: 90_000, ..Media::default() });
            continue;
        }
        if kind != "a" {
            continue;
        }
        let (name, value) = value.split_once(':').unwrap_or((value, ""));
        let value = value.trim();
        let Some(media) = sdp.media.last_mut() else {
            match name {
                "control" => sdp.control = Some(value.into()),
                "range" => sdp.length = range(value),
                _ => {}
            }
            continue;
        };
        // What applies to a certain packing has the number first.
        let own = || value.split_once(char::is_whitespace).filter(|v| v.0.parse() == Ok(media.payload)).map(|v| v.1.trim());
        match name {
            "control" => media.control = Some(value.into()),
            "range" if sdp.length.is_none() => sdp.length = range(value),
            "lang" => media.language = Some(value.into()),
            "rtpmap" => {
                if let Some(map) = own() {
                    let mut parts = map.split('/');
                    media.codec = parts.next().unwrap_or("").to_ascii_uppercase();
                    media.clock = parts.next().and_then(|c| c.parse().ok()).filter(|c| (1000..=1_000_000).contains(c)).unwrap_or(90_000);
                }
            }
            "fmtp" => {
                if let Some(format) = own() {
                    let pairs = format.split(';').filter_map(|p| p.split_once('='));
                    let pairs = pairs.map(|(n, v)| (n.trim().to_ascii_lowercase(), v.trim().to_owned())).take(100);
                    media.format = pairs.collect();
                }
            }
            _ => {}
        }
    }
    Ok(sdp)
}

/// `npt=0-12.5`, or `npt=00:00:00-01:30:00`. `None` when the end is not known.
fn range(value: &str) -> Option<f64> {
    let (_, end) = value.strip_prefix("npt=")?.split_once('-')?;
    let seconds = end.trim().split(':').try_fold(0.0, |sum, part| Some(sum * 60.0 + part.parse::<f64>().ok()?))?;
    (seconds.is_finite() && seconds > 0.0).then_some(seconds)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strommar_och_langd() {
        let sdp = parse(
            b"v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\na=control:*\r\na=range:npt=0-01:02.5\r\nm=video 0 RTP/AVP 96 97\r\n\
              a=rtpmap:97 VP8/90000\r\na=rtpmap:96 h264/90000\r\na=fmtp:96 packetization-mode=1; Sprop-Parameter-Sets=Z0==,aO4=\r\na=control:trackID=0\r\n\
              m=audio 0 RTP/AVP 14\na=lang:sv\nm=audio 0 RTP/AVP 98\na=rtpmap:98 mpeg4-generic/48000/2\nm=trasig\nm=data 0 x y\n",
        )
        .unwrap();
        assert_eq!((sdp.control.as_deref(), sdp.length, sdp.media.len()), (Some("*"), Some(62.5), 3));
        let video = &sdp.media[0];
        assert_eq!((video.codec.as_str(), video.get("sprop-parameter-sets"), video.number("packetization-mode")), ("H264", Some("Z0==,aO4="), 1));
        assert_eq!((sdp.media[1].codec.as_str(), sdp.media[1].language.as_deref()), ("MPA", Some("sv")));
        assert_eq!((sdp.media[2].codec.as_str(), sdp.media[2].clock), ("MPEG4-GENERIC", 48_000));
        assert_eq!(range("npt=now-"), None);
        assert!(parse(b"<html>").is_err());
    }
}
