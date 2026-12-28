//! Spellistorna (RFC 8216).
use crate::net::error::{Cause, Error, Kind};
use crate::net::url::{Url, decode};
use crate::protect::{Protection, System, Systems, id_of};
use std::sync::Arc;

pub const MAX: usize = 8 << 20;
const MAX_SEGMENTS: usize = 200_000;
const MAX_VARIANTS: usize = 1000;

#[derive(Debug, Clone, PartialEq)]
pub enum Playlist {
    Master(Master),
    Media(Media),
}

/// En lista över listor.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Master {
    pub variants: Vec<Variant>,
    pub renditions: Vec<Rendition>,
    pub captions: Vec<Caption>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Variant {
    pub uri: String,
    pub bandwidth: u64,
    pub codecs: String,
    pub height: u32,
    /// Grupperna av ljud och undertexter som hör till.
    pub audio: Option<String>,
    pub text: Option<String>,
    /// Gruppen av dold textning. "NONE" är ett löfte om att det inte finns någon.
    pub captions: Option<String>,
}

/// Dold textning som ligger i bilden (`TYPE=CLOSED-CAPTIONS`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Caption {
    pub group: String,
    /// Tjänst 1 till 63, annars CC1 till CC4.
    pub digital: bool,
    pub number: u8,
    pub language: Option<String>,
    pub name: String,
}

/// Ett ljud eller en undertext att välja på (`EXT-X-MEDIA`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Rendition {
    /// Annars ljud.
    pub text: bool,
    pub group: String,
    /// Saknas den ligger ljudet i variantens egna bitar.
    pub uri: Option<String>,
    pub name: String,
    pub language: Option<String>,
    pub default: bool,
    /// Får väljas av sig själv.
    pub auto: bool,
    pub forced: bool,
    /// Syntolkat ljud.
    pub described: bool,
    /// Ljud med objekt (Atmos).
    pub atmos: bool,
    pub hearing_impaired: bool,
    /// Bara i DASH. I HLS står det hos varianten.
    pub codecs: String,
}

impl Master {
    /// Ljuden i variantens grupp.
    pub fn sounds<'a>(&'a self, variant: &'a Variant) -> impl Iterator<Item = (usize, &'a Rendition)> {
        self.renditions.iter().enumerate().filter(|(_, r)| !r.text && Some(&r.group) == variant.audio.as_ref())
    }

    /// Ljudet som listan föreslår. Inget betyder det i variantens egna bitar.
    pub fn proposed(&self, variant: &Variant) -> Option<usize> {
        if self.sounds(variant).any(|(_, r)| r.uri.is_none()) {
            return None;
        }
        self.sounds(variant).min_by_key(|(_, r)| (!r.default, !r.auto)).map(|(at, _)| at)
    }
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Media {
    pub target: f64,
    /// Numret på den första biten.
    pub first: u64,
    pub segments: Vec<Segment>,
    /// Så många avbrott har varit före den första biten.
    pub breaks: u64,
    /// Inget mer kommer.
    pub ended: bool,
    /// Var uppspelningen helst börjar, negativt från slutet.
    pub start: Option<f64>,
    /// `date` är varje bits exakta plats i strömmens tid, som i DASH.
    pub placed: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Lock {
    pub uri: String,
    /// Saknas den är det bitens nummer.
    pub iv: Option<[u8; 16]>,
    /// Bara delar av varje bild och ljudram är låsta, inte hela biten.
    pub samples: bool,
}

/// Det som ska läsas före bitarna: huvudet i fMP4 (`EXT-X-MAP`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Map {
    pub uri: String,
    pub range: Option<(u64, u64)>,
    pub lock: Option<Arc<Lock>>,
    /// Vad `uri` räknas från, om det inte är listan.
    pub base: Option<Arc<Url>>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Segment {
    /// Så som den står i listan: allt annat vore slöseri i långa listor.
    pub uri: String,
    pub duration: f64,
    pub range: Option<(u64, u64)>,
    pub lock: Option<Arc<Lock>>,
    pub map: Option<Arc<Map>>,
    /// När den sändes, i sekunder från 1970, om listan säger det.
    pub date: Option<f64>,
    /// Tiderna eller formatet börjar om här.
    pub discontinuity: bool,
    /// Servern saknar den här biten.
    pub gap: bool,
    pub base: Option<Arc<Url>>,
    /// Så mycket ska läggas till tiderna i biten, i 90 kHz, om de är exakta.
    pub shift: Option<i64>,
}

/// `NAMN=värde,NAMN="värde, med komma"`.
fn attributes(text: &str) -> impl Iterator<Item = (&str, &str)> {
    let mut rest = text;
    std::iter::from_fn(move || {
        let (name, after) = rest.split_once('=')?;
        let (value, next) = match after.strip_prefix('"') {
            Some(quoted) => {
                let end = quoted.find('"').unwrap_or(quoted.len());
                (&quoted[..end], quoted.get(end + 1..).unwrap_or(""))
            }
            None => after.split_at(after.find(',').unwrap_or(after.len())),
        };
        rest = next.split_once(',').map_or("", |r| r.1);
        Some((name.trim(), value.trim()))
    })
}

fn get<'a>(text: &'a str, name: &str) -> Option<&'a str> {
    attributes(text).find(|a| a.0 == name).map(|a| a.1)
}

fn seconds(text: &str) -> f64 {
    text.trim().parse::<f64>().ok().filter(|s| s.is_finite()).unwrap_or(0.0).clamp(0.0, 3600.0)
}

/// `2024-05-01T12:00:00.5+02:00` (ISO 8601) som sekunder från 1970.
pub fn date(text: &str) -> Option<f64> {
    let (day, time) = text.trim().split_once(['T', 't', ' '])?;
    let mut day = day.splitn(3, '-').map(|n| n.parse::<i64>().ok());
    let (year, month, day) = (day.next()??, day.next()??, day.next()??);
    if !((1970..10_000).contains(&year) && (1..=12).contains(&month) && (1..=31).contains(&day)) {
        return None;
    }
    let (time, zone) = time.split_at(time.find(['Z', 'z', '+', '-']).unwrap_or(time.len()));
    let clock = |text: &str| {
        let mut parts = text.splitn(3, ':').map(|n| n.parse::<f64>().ok().filter(|n| (0.0..61.0).contains(n)));
        Some(parts.next()?? * 3600.0 + parts.next()?? * 60.0 + parts.next().unwrap_or(Some(0.0))?)
    };
    let zone = match zone.split_at_checked(1) {
        Some((sign @ ("+" | "-"), text)) => {
            let text = if text.contains(':') { text.into() } else { format!("{}:{}", text.get(..2)?, text.get(2..4).unwrap_or("0")) };
            if sign == "+" { clock(&text)? } else { -clock(&text)? }
        }
        _ => 0.0,
    };
    // Dagar från 1970, med året räknat från mars så att skottdagen är sist.
    let (y, m) = if month > 2 { (year, month - 3) } else { (year - 1, month + 9) };
    let days = y * 365 + y / 4 - y / 100 + y / 400 + (m * 153 + 2) / 5 + day - 1 - 719_468;
    Some(days as f64 * 86_400.0 + clock(time)? - zone)
}

/// `längd@plats`. Platsen får saknas.
fn byte_range(text: &str) -> Result<(u64, Option<u64>), Error> {
    let number = |text: &str| text.trim().parse().map_err(|_| Error::from(Kind::Malformed("bitens plats")));
    match text.split_once('@') {
        Some((length, from)) => Ok((number(length)?, Some(number(from)?))),
        None => Ok((number(text)?, None)),
    }
}

fn part(from: u64, length: u64) -> Result<(u64, u64), Error> {
    let end = from.checked_add(length).filter(|_| length > 0);
    Ok((from, end.ok_or(Error::from(Kind::Malformed("bitens plats")))?))
}

fn iv(text: &str) -> Option<[u8; 16]> {
    let digits = text.strip_prefix("0x").or(text.strip_prefix("0X"))?;
    let ok = (1..=32).contains(&digits.len()) && digits.bytes().all(|b| b.is_ascii_hexdigit());
    if ok { u128::from_str_radix(digits, 16).ok().map(u128::to_be_bytes) } else { None }
}

/// Så många olika skydd ur en lista. De sista gäller när en sändning byter.
const MOST_PROTECTIONS: usize = 64;

/// Hur strömmen är låst, enligt `EXT-X-KEY` och `EXT-X-SESSION-KEY` med ett annat system än
/// HLS egna nycklar.
pub fn protections(data: &[u8]) -> Vec<Protection> {
    const NAME: &[u8] = b"KEYFORMAT=";
    let mut out: Vec<Protection> = Vec::new();
    let mut last: &[u8] = &[];
    for line in data.split(|&b| b == b'\n') {
        let line = line.trim_ascii();
        let known = line.strip_prefix(b"#EXT-X-KEY:").or(line.strip_prefix(b"#EXT-X-SESSION-KEY:"));
        // Samma rad kommer ofta igen och igen.
        let Some(value) = known.filter(|v| *v != last && v.windows(NAME.len()).any(|w| w == NAME)) else { continue };
        last = value;
        let value = String::from_utf8_lossy(value);
        let format = get(&value, "KEYFORMAT").unwrap_or("identity");
        let Some(system) = System::named(format).filter(|_| get(&value, "METHOD") != Some("NONE")) else { continue };
        let uri = get(&value, "URI").unwrap_or("");
        let inside = uri.strip_prefix("data:").and_then(|d| d.split_once(";base64,")).and_then(|d| decode(d.1));
        let mut found = match &inside {
            Some(data) => Protection::from_pssh(data).or_else(|| {
                // PlayReady ligger ofta utan låda.
                let id = id_of(format.trim_start_matches("urn:uuid:")).or((system == System::PlayReady).then_some(PLAYREADY))?;
                Some(Protection::from_data(system, id, data))
            }),
            None => None,
        }.unwrap_or(Protection::new(system));
        found.system = system;
        if let Some(id) = get(&value, "KEYID").and_then(|k| id_of(k.trim_start_matches("0x").trim_start_matches("0X"))) && !found.ids.contains(&id) {
            found.ids.push(id);
        }
        found.address = Some(uri).filter(|u| !u.is_empty() && !u.starts_with("data:")).map(str::to_owned);
        if !out.contains(&found) {
            if out.len() >= MOST_PROTECTIONS {
                out.remove(0);
            }
            out.push(found);
        }
    }
    out
}

const PLAYREADY: [u8; 16] = 0x9a04f079_9840_4286_ab92_e65be0885f95_u128.to_be_bytes();

pub fn parse(data: &[u8]) -> Result<Playlist, Error> {
    let bad = |what| Error::from(Kind::Malformed(what));
    let data = data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(data);
    let text = String::from_utf8_lossy(data);
    let mut lines = text.lines().map(str::trim).filter(|l| !l.is_empty());
    if !lines.next().is_some_and(|l| l.starts_with("#EXTM3U")) {
        return Err(bad("spellistan"));
    }
    let mut master = Master::default();
    let mut variant: Option<&str> = None;
    let mut media = Media::default();
    let mut is_media = false;
    let mut duration = None;
    let mut range: Option<(u64, Option<u64>)> = None;
    let (mut lock, mut map, mut dated) = (None, None, None);
    let (mut discontinuity, mut gap, mut foreign) = (false, false, false);
    // Var den förra biten slutade i sin fil.
    let mut last: Option<(&str, u64)> = None;
    for line in lines {
        let Some(tag) = line.strip_prefix('#') else {
            if let Some(info) = variant.take() {
                if master.variants.len() >= MAX_VARIANTS {
                    return Err(Kind::TooLarge("spellistan").into());
                }
                let number = |name| get(info, name).and_then(|v| v.parse::<u64>().ok());
                let height = get(info, "RESOLUTION").and_then(|r| r.split_once('x')).and_then(|r| r.1.parse().ok());
                let group = |name| get(info, name).map(str::to_owned);
                master.variants.push(Variant {
                    uri: line.into(),
                    bandwidth: number("BANDWIDTH").unwrap_or(0),
                    codecs: get(info, "CODECS").unwrap_or("").to_ascii_lowercase(),
                    height: height.unwrap_or(0),
                    audio: group("AUDIO"),
                    text: group("SUBTITLES"),
                    captions: group("CLOSED-CAPTIONS"),
                });
                continue;
            }
            if media.segments.len() >= MAX_SEGMENTS {
                return Err(Kind::TooLarge("spellistan").into());
            }
            // I fMP4 står det i filen vilken nyckel som behövs, och den kan vara given.
            if foreign && lock.is_none() && map.is_none() {
                return Err(protected(data));
            }
            let range = match range.take() {
                Some((length, from)) => {
                    let from = from.or(last.filter(|l| l.0 == line).map(|l| l.1)).ok_or(bad("bitens plats"))?;
                    Some(part(from, length)?)
                }
                None => None,
            };
            last = range.map(|r| (line, r.1));
            media.segments.push(Segment {
                uri: line.into(),
                duration: duration.take().unwrap_or(0.0),
                range,
                lock: lock.clone(),
                map: map.clone(),
                date: dated.take(),
                discontinuity: std::mem::take(&mut discontinuity),
                gap: std::mem::take(&mut gap),
                base: None,
                shift: None,
            });
            is_media = true;
            continue;
        };
        let (name, value) = tag.split_once(':').unwrap_or((tag, ""));
        match name {
            "EXTINF" => duration = Some(seconds(value.split(',').next().unwrap_or(""))),
            "EXT-X-TARGETDURATION" => {
                media.target = seconds(value);
                is_media = true;
            }
            "EXT-X-MEDIA-SEQUENCE" => {
                media.first = value.trim().parse::<u64>().ok().filter(|n| *n < 1 << 62).ok_or(bad("bitarnas nummer"))?;
                is_media = true;
            }
            "EXT-X-ENDLIST" => {
                media.ended = true;
                is_media = true;
            }
            "EXT-X-DISCONTINUITY-SEQUENCE" => media.breaks = value.trim().parse().unwrap_or(0),
            "EXT-X-DISCONTINUITY" => discontinuity = true,
            "EXT-X-GAP" => gap = true,
            "EXT-X-BYTERANGE" => range = Some(byte_range(value)?),
            "EXT-X-PROGRAM-DATE-TIME" => dated = date(value),
            "EXT-X-KEY" => {
                // Samma bit kan ha nycklar för flera system. Vi kan bara det enkla.
                let ours = get(value, "KEYFORMAT").is_none_or(|f| f == "identity");
                match get(value, "METHOD") {
                    Some("NONE") => (lock, foreign) = (None, false),
                    Some(method @ ("AES-128" | "SAMPLE-AES")) if ours => {
                        let iv = match get(value, "IV") {
                            Some(text) => Some(iv(text).ok_or(bad("nyckeln"))?),
                            None => None,
                        };
                        let uri = get(value, "URI").ok_or(bad("nyckeln"))?.into();
                        lock = Some(Arc::new(Lock { uri, iv, samples: method != "AES-128" }));
                    }
                    Some(_) if !ours => foreign = true,
                    _ => return Err(protected(data)),
                }
            }
            "EXT-X-MAP" => {
                let uri = get(value, "URI").ok_or(bad("filhuvudet"))?.into();
                let range = match get(value, "BYTERANGE").map(byte_range).transpose()? {
                    Some((length, from)) => Some(part(from.unwrap_or(0), length)?),
                    None => None,
                };
                map = Some(Arc::new(Map { uri, range, lock: lock.clone(), base: None }));
            }
            "EXT-X-START" => {
                media.start = get(value, "TIME-OFFSET").and_then(|t| t.parse::<f64>().ok()).filter(|t| t.is_finite());
            }
            "EXT-X-DEFINE" => return Err(Kind::Unsupported("variabler i spellistan").into()),
            "EXT-X-I-FRAMES-ONLY" => return Err(Kind::Unsupported("listor med bara nyckelbilder").into()),
            "EXT-X-STREAM-INF" => variant = Some(value),
            "EXT-X-MEDIA" => {
                let text = match get(value, "TYPE") {
                    Some("AUDIO") => false,
                    Some("SUBTITLES") => true,
                    Some("CLOSED-CAPTIONS") if master.captions.len() < MAX_VARIANTS => {
                        master.captions.extend(caption(value));
                        continue;
                    }
                    _ => continue,
                };
                if master.renditions.len() >= MAX_VARIANTS {
                    return Err(Kind::TooLarge("spellistan").into());
                }
                let yes = |name| get(value, name) == Some("YES");
                let is = |what| get(value, "CHARACTERISTICS").is_some_and(|c| c.contains(what));
                let Some(group) = get(value, "GROUP-ID") else { continue };
                master.renditions.push(Rendition {
                    text,
                    group: group.into(),
                    uri: get(value, "URI").map(str::to_owned),
                    name: get(value, "NAME").unwrap_or("").into(),
                    language: get(value, "LANGUAGE").filter(|l| !l.is_empty()).map(str::to_owned),
                    default: yes("DEFAULT"),
                    auto: yes("AUTOSELECT"),
                    forced: yes("FORCED"),
                    described: is("describes-video"),
                    atmos: get(value, "CHANNELS").is_some_and(|c| c.split(['/', ',']).skip(1).any(|c| c == "JOC")),
                    hearing_impaired: is("describes-music-and-sound") || is("transcribes-spoken-dialog"),
                    codecs: String::new(),
                });
            }
            _ => {}
        }
    }
    if !master.variants.is_empty() {
        return Ok(Playlist::Master(master));
    }
    if !is_media {
        return Err(bad("spellistan är tom"));
    }
    Ok(Playlist::Media(media))
}

/// Textning som ligger i bilden: vilken det är, språket och namnet.
fn caption(value: &str) -> Option<Caption> {
    let id = get(value, "INSTREAM-ID")?;
    let (digital, number) = match id.strip_prefix("SERVICE") {
        Some(number) => (true, number.parse().ok().filter(|n| (1..=63).contains(n))?),
        None => (false, id.strip_prefix("CC")?.parse().ok().filter(|n| (1..=4).contains(n))?),
    };
    Some(Caption {
        group: get(value, "GROUP-ID")?.into(),
        digital,
        number,
        language: get(value, "LANGUAGE").filter(|l| !l.is_empty()).map(str::to_owned),
        name: get(value, "NAME").unwrap_or("").into(),
    })
}

/// Ett lås vi inte kan, och ingen nyckel är given.
fn protected(list: &[u8]) -> Error {
    let systems: Systems = protections(list).iter().map(|p| p.system).collect();
    if !systems.foreign().is_empty() && !systems.has(System::ClearKey) {
        return Kind::Locked(systems.foreign()).into();
    }
    Error::from(Kind::Unsupported("det här kopieringsskyddet")).because(Some(Cause::Key))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn media(text: &str) -> Media {
        match parse(text.as_bytes()).unwrap() {
            Playlist::Media(media) => media,
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn skydden_i_listan() {
        let pssh = "AAAAI3Bzc2gAAAAA7e+LqXnWSs6jyCfc1R0h7QAAAANhYmM=";
        let widevine = "urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed";
        let text = format!("#EXTM3U\r\n#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,URI=\"data:text/plain;base64,{pssh}\",KEYID=0x0123456789ABCDEF0123456789ABCDEF,KEYFORMAT=\"{widevine}\"\r\n\
             #EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"skd://hemlig\",KEYFORMAT=\"com.apple.streamingkeydelivery\",KEYFORMATVERSIONS=\"1\"\r\n\
             #EXT-X-SESSION-KEY:METHOD=SAMPLE-AES,URI=\"data:text/plain;charset=UTF-16;base64,YWJj\",KEYFORMAT=\"com.microsoft.playready\"\r\n\
             #EXT-X-KEY:METHOD=AES-128,URI=\"k\"\r\n#EXT-X-KEY:METHOD=AES-128,URI=\"k\",KEYFORMAT=\"identity\"\r\n");
        let [widevine, fairplay, playready] = &protections(text.as_bytes())[..] else { panic!() };
        assert_eq!((widevine.system, widevine.ids.len(), widevine.pssh.len(), &widevine.address), (System::Widevine, 1, 35, &None));
        assert_eq!((fairplay.system, fairplay.address.as_deref()), (System::FairPlay, Some("skd://hemlig")));
        assert_eq!((playready.system, playready.pssh.len()), (System::PlayReady, 35));
        let many: String = (0..500).map(|n| format!("#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"skd://{n}\",KEYFORMAT=\"com.apple.streamingkeydelivery\"\n")).collect();
        let many = protections(many.as_bytes());
        assert_eq!((many.len(), many[63].address.as_deref()), (64, Some("skd://499")));
    }

    #[test]
    fn bitar_nycklar_och_delar() {
        let list = media(
            "#EXTM3U\r\n#EXT-X-VERSION:4\r\n#EXT-X-TARGETDURATION:10\r\n#EXT-X-MEDIA-SEQUENCE:7\r\n\
             #EXTINF:9.5,Namn, med komma\r\na.ts\r\n\
             #EXT-X-KEY:METHOD=AES-128,URI=\"k?a=1,2\",IV=0x10\r\n#EXTINF:10\r\n#EXT-X-BYTERANGE:100@50\r\nb.ts\r\n\
             #EXT-X-BYTERANGE:30\r\n#EXTINF:3,\r\nb.ts\r\n\
             #EXT-X-KEY:METHOD=NONE\r\n#EXT-X-DISCONTINUITY\r\n#EXT-X-GAP\r\n#EXTINF:1e999,\r\nc.ts\r\n#EXT-X-ENDLIST\r\n",
        );
        assert_eq!((list.target, list.first, list.ended, list.segments.len()), (10.0, 7, true, 4));
        let [a, b, c, d] = &list.segments[..] else { panic!() };
        assert_eq!((a.uri.as_str(), a.duration, a.range, a.lock.is_none()), ("a.ts", 9.5, None, true));
        let lock = b.lock.as_ref().unwrap();
        assert_eq!((lock.uri.as_str(), lock.iv.unwrap()[14..].to_vec()), ("k?a=1,2", vec![0, 16]));
        assert_eq!((b.range, c.range, &c.lock), (Some((50, 150)), Some((150, 180)), &b.lock));
        assert!(d.discontinuity && d.gap && d.lock.is_none() && d.duration == 0.0);
        assert!(!a.discontinuity && !a.gap);
    }

    #[test]
    fn atmos_i_listan() {
        let of = |channels: &str| {
            let text = format!("#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"en\",URI=\"a.m3u8\"{channels}\n#EXT-X-STREAM-INF:BANDWIDTH=5,AUDIO=\"a\"\nb.m3u8\n");
            let Playlist::Master(master) = parse(text.as_bytes()).unwrap() else { panic!() };
            master.renditions[0].atmos
        };
        assert!(of(",CHANNELS=\"16/JOC\"") && !of(",CHANNELS=\"6\"") && !of(""));
    }

    #[test]
    fn varianter() {
        let text = "#EXTM3U\n\
            #EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"eget\",NAME=\"sv\",URI=\"ljud.m3u8\"\n\
            #EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"med\",NAME=\"sv\",DEFAULT=YES\n\
            #EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"med\",NAME=\"en\",URI=\"en.m3u8\"\n\
            #EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080,CODECS=\"avc1.640028,mp4a.40.2\",AUDIO=\"eget\"\nstor.m3u8\n\
            #EXT-X-STREAM-INF:BANDWIDTH=1000000,AUDIO=\"med\"\nliten.m3u8\n";
        let Playlist::Master(master) = parse(text.as_bytes()).unwrap() else { panic!() };
        let variants = &master.variants;
        assert_eq!(variants.len(), 2);
        assert_eq!((variants[0].bandwidth, variants[0].height), (5_000_000, 1080));
        assert_eq!(variants[0].codecs, "avc1.640028,mp4a.40.2");
        assert_eq!((master.proposed(&variants[0]), master.proposed(&variants[1])), (Some(0), None));
    }

    #[test]
    fn textning_i_bilden() {
        let text = "#EXTM3U\n\
            #EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID=\"cc\",NAME=\"English\",LANGUAGE=\"en\",INSTREAM-ID=\"CC1\",DEFAULT=YES\n\
            #EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID=\"cc\",NAME=\"Español\",LANGUAGE=\"es\",INSTREAM-ID=\"SERVICE2\"\n\
            #EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID=\"cc\",NAME=\"fel\",INSTREAM-ID=\"CC5\"\n\
            #EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID=\"cc\",NAME=\"fel\",INSTREAM-ID=\"SERVICE0\"\n\
            #EXT-X-STREAM-INF:BANDWIDTH=2,CLOSED-CAPTIONS=\"cc\"\na.m3u8\n\
            #EXT-X-STREAM-INF:BANDWIDTH=1,CLOSED-CAPTIONS=NONE\nb.m3u8\n";
        let Playlist::Master(master) = parse(text.as_bytes()).unwrap() else { panic!() };
        let of = |digital, number, language: &str, name: &str| Caption {
            group: "cc".into(), digital, number, language: Some(language.into()), name: name.into(),
        };
        assert_eq!(master.captions, [of(false, 1, "en", "English"), of(true, 2, "es", "Español")]);
        assert!(master.renditions.is_empty());
        let groups: Vec<_> = master.variants.iter().map(|v| v.captions.as_deref()).collect();
        assert_eq!(groups, [Some("cc"), Some("NONE")]);
    }

    #[test]
    fn valet_av_ljud() {
        let choice = |lines: &[&str]| {
            let media: String = lines.iter().map(|l| format!("#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",{l}\n")).collect();
            let text = format!("#EXTM3U\n{media}#EXT-X-STREAM-INF:BANDWIDTH=1,AUDIO=\"a\"\nx\n");
            let Playlist::Master(master) = parse(text.as_bytes()).unwrap() else { panic!() };
            master.proposed(&master.variants[0]).and_then(|at| master.renditions[at].uri.clone())
        };
        let (one, two, three) = ("URI=\"1\"", "URI=\"2\",AUTOSELECT=YES", "URI=\"3\",AUTOSELECT=YES,DEFAULT=YES");
        assert_eq!(choice(&[one, two, three]).as_deref(), Some("3"));
        assert_eq!(choice(&[one, two]).as_deref(), Some("2"));
        assert_eq!(choice(&[one]).as_deref(), Some("1"));
        assert_eq!(choice(&[one, "NAME=\"inuti\""]), None);
    }

    #[test]
    fn huvuden_och_klockslag() {
        let list = media(
            "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MAP:URI=\"a.mp4\",BYTERANGE=\"700@20\"\n\
             #EXT-X-PROGRAM-DATE-TIME:2024-02-29T23:59:59.500+01:00\n#EXTINF:2,\n1.m4s\n#EXTINF:2,\n2.m4s\n\
             #EXT-X-KEY:METHOD=AES-128,URI=\"k\",IV=0x1\n#EXT-X-MAP:URI=\"b.mp4\",BYTERANGE=\"5\"\n#EXTINF:2,\n3.m4s\n",
        );
        let maps: Vec<_> = list.segments.iter().map(|s| s.map.as_deref().unwrap()).collect();
        assert_eq!((maps[0].uri.as_str(), maps[0].range, &maps[0].lock), ("a.mp4", Some((20, 720)), &None));
        assert_eq!(maps[0], maps[1]);
        assert_eq!((maps[2].uri.as_str(), maps[2].range, maps[2].lock.is_some()), ("b.mp4", Some((0, 5)), true));
        // Facit från `date -u -d ... +%s`.
        assert_eq!((list.segments[0].date, list.segments[1].date), (Some(1_709_247_599.5), None));
        for (text, seconds) in [
            ("1970-01-01T00:00:00Z", Some(0.0)),
            ("2026-12-24T15:00:00-0330", Some(1_798_137_000.0)),
            ("2000-03-01 00:00", Some(951_868_800.0)),
            ("2000-13-01T00:00:00Z", None),
            ("i dag", None),
            ("2000-01-01T+å", None),
        ] {
            assert_eq!(date(text), seconds, "{text}");
        }
    }

    #[test]
    fn det_som_inte_gar_sags_tydligt() {
        for (text, why) in [
            ("#EXT-X-MAP:BYTERANGE=\"5@5\"\n#EXTINF:1,\na.mp4", "filhuvudet"),
            ("#EXT-X-MAP:URI=\"i\",BYTERANGE=\"0@5\"\n#EXTINF:1,\na.mp4", "plats"),
            ("#EXT-X-KEY:METHOD=SAMPLE-AES,KEYFORMAT=\"y\",URI=\"x\"\n#EXTINF:1,\na.ts", "kopieringsskyddet"),
            ("#EXT-X-DEFINE:NAME=\"a\",VALUE=\"b\"", "variabler"),
            ("#EXT-X-BYTERANGE:5\n#EXTINF:1,\na.ts", "plats"),
            ("#EXT-X-BYTERANGE:18446744073709551615@5\n#EXTINF:1,\na.ts", "plats"),
            ("#EXT-X-MEDIA-SEQUENCE:-1", "nummer"),
            ("#EXT-X-KEY:METHOD=AES-128,URI=\"k\",IV=0x\n", "nyckeln"),
            ("hej", "tom"),
        ] {
            let text = if text == "hej" { "#EXTM3U\n#hej".into() } else { format!("#EXTM3U\n{text}\n") };
            let error = parse(text.as_bytes()).unwrap_err().to_string();
            assert!(error.contains(why), "{error}");
        }
        assert!(parse(b"<html>").is_err() && parse(b"").is_err());
    }
}
