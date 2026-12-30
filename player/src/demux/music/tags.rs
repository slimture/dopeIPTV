//! What a song is called, how loud it is to be played and the cover: ID3 (id3.org, 2.2 to 2.4),
//! Vorbis comments with pictures (RFC 9639, 8.6 and 8.8) and iTunes in MP4.
use crate::demux::mkv::ebml::{Elements, text, uint};
use std::sync::Arc;

/// Pictures larger than this are not covers, and longer texts not titles.
const MOST_COVER: usize = 16 << 20;
const MOST_TEXT: usize = 64 << 10;

/// Our names for the entries, and what they are called in Vorbis, ID3 and iTunes.
const NAMES: &[(&str, &[&str])] = &[
    ("title", &["TITLE", "TIT2", "TT2", "©nam", "INAM", "NAME"]),
    ("artist", &["ARTIST", "TPE1", "TP1", "©ART", "IART", "AUTH"]),
    ("album", &["ALBUM", "TALB", "TAL", "©alb", "IPRD"]),
    ("album-artist", &["ALBUMARTIST", "ALBUM ARTIST", "ALBUM_ARTIST", "TPE2", "TP2", "aART"]),
    ("composer", &["COMPOSER", "TCOM", "TCM", "©wrt"]),
    ("genre", &["GENRE", "TCON", "TCO", "©gen", "IGNR"]),
    ("date", &["DATE", "DATE_RELEASED", "YEAR", "TDRC", "TYER", "TYE", "©day", "ICRD"]),
    ("track", &["TRACKNUMBER", "TRACK", "PART_NUMBER", "TRCK", "TRK", "ITRK", "IPRT"]),
    ("disc", &["DISCNUMBER", "TPOS", "TPA"]),
    ("comment", &["COMMENT", "DESCRIPTION", "©cmt", "ICMT", "ANNO"]),
    ("lyrics", &["LYRICS", "UNSYNCEDLYRICS", "©lyr"]),
];

/// The genres in ID3v1. ID3v2 and iTunes refer to them by number.
const GENRES: [&str; 80] = [
    "Blues", "Classic Rock", "Country", "Dance", "Disco", "Funk", "Grunge", "Hip-Hop", "Jazz", "Metal", "New Age", "Oldies", "Other",
    "Pop", "R&B", "Rap", "Reggae", "Rock", "Techno", "Industrial", "Alternative", "Ska", "Death Metal", "Pranks", "Soundtrack",
    "Euro-Techno", "Ambient", "Trip-Hop", "Vocal", "Jazz+Funk", "Fusion", "Trance", "Classical", "Instrumental", "Acid", "House",
    "Game", "Sound Clip", "Gospel", "Noise", "Alternative Rock", "Bass", "Soul", "Punk", "Space", "Meditative", "Instrumental Pop",
    "Instrumental Rock", "Ethnic", "Gothic", "Darkwave", "Techno-Industrial", "Electronic", "Pop-Folk", "Eurodance", "Dream",
    "Southern Rock", "Comedy", "Cult", "Gangsta", "Top 40", "Christian Rap", "Pop/Funk", "Jungle", "Native US", "Cabaret", "New Wave",
    "Psychadelic", "Rave", "Showtunes", "Trailer", "Lo-Fi", "Tribal", "Acid Punk", "Acid Jazz", "Polka", "Retro", "Musical",
    "Rock & Roll", "Hard Rock",
];

/// ReplayGain: decibels, and the strongest sample where 1 is full scale.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Gains {
    pub track: Option<f32>,
    pub album: Option<f32>,
    pub track_peak: Option<f32>,
    pub album_peak: Option<f32>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Cover {
    /// For example "image/jpeg".
    pub mime: String,
    pub data: Vec<u8>,
}

/// The silence that the encoder added, and the length of the audio without it, in samples.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Silence {
    pub start: u64,
    pub end: u64,
    /// Zero when it is not stated.
    pub length: u64,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Tags {
    texts: Vec<(&'static str, String)>,
    pub gains: Gains,
    pub cover: Option<Arc<Cover>>,
    front: bool,
    pub silence: Option<Silence>,
}

impl Tags {
    /// `name` is one of the names above. The one that came first applies.
    pub fn get(&self, name: &str) -> Option<&str> {
        self.texts.iter().find(|t| t.0 == name).map(|t| &*t.1)
    }

    pub fn is_empty(&self) -> bool {
        *self == Self::default()
    }

    /// The same entries with one replaced, or gone when it is empty.
    pub fn with(&self, name: &'static str, value: &str) -> Self {
        let mut new = self.clone();
        new.texts.retain(|t| t.0 != name);
        new.text(name, value);
        new
    }

    fn text(&mut self, name: &'static str, value: &str) {
        let value = value.trim_matches(|c: char| c.is_whitespace() || c == '\0');
        if value.is_empty() || value.len() > MOST_TEXT {
            return;
        }
        match self.texts.iter_mut().find(|t| t.0 == name) {
            // Several artists come separately in Vorbis.
            Some(old) if matches!(name, "artist" | "genre" | "composer") && old.1.len() < 1000 && !old.1.split("; ").any(|o| o == value) => {
                old.1.push_str("; ");
                old.1.push_str(value);
            }
            Some(_) => {}
            None => self.texts.push((name, value.into())),
        }
    }

    /// An entry with the name that the file has.
    pub fn add(&mut self, key: &str, value: &str) {
        if let Some((name, _)) = NAMES.iter().find(|n| n.1.iter().any(|k| k.eq_ignore_ascii_case(key))) {
            return self.text(name, value);
        }
        let value = value.trim_matches(|c: char| c.is_whitespace() || c == '\0');
        let number = || {
            let text = value.trim_end_matches(|c: char| c.is_ascii_alphabetic() || c == ' ');
            text.replace(',', ".").parse::<f32>().ok().filter(|v| v.is_finite())
        };
        let gain = || number().filter(|g| g.abs() <= 60.0);
        let peak = || number().filter(|p| *p > 0.0 && *p < 100.0);
        // Opus counts from -23 LUFS in 256ths, ReplayGain from -18 (RFC 7845, 5.2.1).
        let opus = || value.parse::<i16>().ok().map(|v| f32::from(v) / 256.0 + 5.0);
        let g = &mut self.gains;
        match key.to_ascii_uppercase().as_str() {
            "REPLAYGAIN_TRACK_GAIN" => g.track = gain().or(g.track),
            "REPLAYGAIN_ALBUM_GAIN" => g.album = gain().or(g.album),
            "REPLAYGAIN_TRACK_PEAK" => g.track_peak = peak().or(g.track_peak),
            "REPLAYGAIN_ALBUM_PEAK" => g.album_peak = peak().or(g.album_peak),
            "R128_TRACK_GAIN" => g.track = g.track.or(opus()),
            "R128_ALBUM_GAIN" => g.album = g.album.or(opus()),
            "ITUNSMPB" => self.silence = smpb(value).or(self.silence),
            "METADATA_BLOCK_PICTURE" if value.len() < MOST_COVER / 3 * 4 => {
                if let Some(data) = crate::net::url::decode(value) {
                    self.picture(&data);
                }
            }
            _ => {}
        }
    }

    /// The front cover goes before other pictures.
    fn cover(&mut self, kind: u32, mime: &str, data: &[u8]) {
        let front = kind == 3;
        if data.is_empty() || data.len() > MOST_COVER || self.cover.is_some() && (self.front || !front) {
            return;
        }
        // What is stated is sometimes wrong, but the picture always starts the same way.
        let mime = match data {
            [0xff, 0xd8, 0xff, ..] => "image/jpeg",
            [0x89, b'P', b'N', b'G', ..] => "image/png",
            [b'G', b'I', b'F', b'8', ..] => "image/gif",
            [b'R', b'I', b'F', b'F', _, _, _, _, b'W', b'E', b'B', b'P', ..] => "image/webp",
            [b'B', b'M', ..] => "image/bmp",
            _ if mime.starts_with("image/") => mime,
            _ => return,
        };
        (self.cover, self.front) = (Some(Arc::new(Cover { mime: mime.into(), data: data.to_vec() })), front);
    }

    /// The comments in Vorbis, Opus and FLAC, without what comes before.
    pub fn comments(&mut self, data: &[u8]) {
        fn part<'a>(rest: &mut &'a [u8]) -> Option<&'a [u8]> {
            let (size, after) = rest.split_first_chunk::<4>()?;
            let (part, after) = after.split_at_checked(u32::from_le_bytes(*size) as usize)?;
            *rest = after;
            Some(part)
        }
        let mut rest = data;
        if part(&mut rest).is_none() {
            return;
        }
        let Some((_, mut rest)) = rest.split_first_chunk::<4>() else { return };
        while let Some(line) = part(&mut rest) {
            let at = line.iter().position(|b| *b == b'=').unwrap_or(line.len());
            if let (Ok(key), Some(value)) = (std::str::from_utf8(&line[..at]), line.get(at + 1..)) {
                self.add(key, &String::from_utf8_lossy(value));
            }
        }
    }

    /// A picture the way FLAC has it.
    pub fn picture(&mut self, data: &[u8]) {
        let mut rest = data;
        let mut take = |count: usize| {
            let (part, after) = rest.split_at_checked(count)?;
            rest = after;
            Some(part)
        };
        let number = |part: Option<&[u8]>| part.and_then(|p| Some(u32::from_be_bytes(p.try_into().ok()?)));
        let Some(kind) = number(take(4)) else { return };
        let Some(mime) = number(take(4)).and_then(|size| take(size as usize)) else { return };
        if number(take(4)).and_then(|size| take(size as usize)).and_then(|_| take(16)).is_none() {
            return;
        }
        // The length can be wrong in large pictures; then the rest applies.
        let _ = take(4);
        self.cover(kind, &String::from_utf8_lossy(mime), rest);
    }

    /// A whole ID3v2 tag, with the header.
    pub fn id3(&mut self, tag: &[u8]) {
        let &[b'I', b'D', b'3', version @ 2..=4, _, flags, _, _, _, _, ref body @ ..] = tag else { return };
        let whole;
        let mut body = body;
        if flags & 0x80 != 0 && version < 4 {
            whole = unsync(body);
            body = &whole;
        }
        if flags & 0x40 != 0 && version > 2 {
            // One more header. In 2.3 the length itself is not counted.
            let Some((size, _)) = body.split_first_chunk::<4>() else { return };
            let size = if version == 4 { synchsafe(size).unwrap_or(0) } else { u32::from_be_bytes(*size) as usize + 4 };
            body = body.get(size..).unwrap_or(&[]);
        }
        while let Some((name, data, after)) = id3_frame(version, body) {
            body = after;
            if let Some(data) = data {
                self.id3_field(name, &data);
            }
        }
    }

    fn id3_field(&mut self, name: &str, data: &[u8]) {
        let Some((&code, rest)) = data.split_first() else { return };
        match name {
            "TXXX" | "TXX" => {
                let (key, value) = split(code, rest);
                self.add(&decode(code, key), &decode(code, value));
            }
            "COMM" | "COM" | "USLT" | "ULT" => {
                let Some(rest) = rest.get(3..) else { return };
                let (key, value) = split(code, rest);
                let (key, value) = (decode(code, key), decode(code, value));
                if key.eq_ignore_ascii_case("iTunSMPB") {
                    self.add(&key, &value);
                } else if name.starts_with('U') {
                    self.text("lyrics", &value);
                } else if key.is_empty() {
                    self.text("comment", &value);
                }
            }
            "APIC" => {
                let end = rest.iter().position(|b| *b == 0).unwrap_or(rest.len());
                if let Some((&kind, after)) = rest.get(end + 1..).and_then(<[u8]>::split_first) {
                    self.cover(kind.into(), &String::from_utf8_lossy(&rest[..end]), split(code, after).1);
                }
            }
            "PIC" => {
                if let Some((&kind, after)) = rest.get(3..).and_then(<[u8]>::split_first) {
                    self.cover(kind.into(), "", split(code, after).1);
                }
            }
            "TCON" | "TCO" => decode(code, rest).split('\0').for_each(|one| self.text("genre", &genre(one))),
            _ if name.starts_with('T') => decode(code, rest).split('\0').for_each(|one| self.add(name, one)),
            _ => {}
        }
    }

    /// The last 128 bytes in an older file.
    pub fn id3v1(&mut self, d: &[u8]) {
        let Some(d) = d.strip_prefix(b"TAG").filter(|d| d.len() >= 125) else { return };
        let text = |part: &[u8]| decode(0, part.split(|b| *b == 0).next().unwrap_or(&[]));
        for (name, part) in [("title", &d[..30]), ("artist", &d[30..60]), ("album", &d[60..90]), ("date", &d[90..94]), ("comment", &d[94..122])] {
            self.text(name, &text(part));
        }
        if d[122] == 0 && d[123] != 0 {
            self.text("track", &d[123].to_string());
        }
        if let Some(genre) = GENRES.get(usize::from(d[124])) {
            self.text("genre", genre);
        }
    }

    /// The APE tag at the end of the file, where mp3gain writes the loudness. The result is how long it
    /// is. Everything after it must have been removed.
    pub fn ape(&mut self, end: &[u8]) -> Option<usize> {
        let foot = end.len().checked_sub(32).map(|at| &end[at..]).filter(|f| f.starts_with(b"APETAGEX"))?;
        let number = |d: &[u8], at: usize| Some(u32::from_le_bytes(*d.get(at..)?.first_chunk()?));
        let (size, flags) = (number(foot, 12)? as usize, number(foot, 20)?);
        let mut rest = end.get(end.len().checked_sub(size.max(32))?..end.len() - 32)?;
        while let (Some(size), Some(kind)) = (number(rest, 0), number(rest, 4)) {
            let Some(name) = rest[8..].iter().position(|b| *b == 0).map(|n| &rest[8..8 + n]) else { break };
            let Some((value, after)) = rest[9 + name.len()..].split_at_checked(size as usize) else { break };
            rest = after;
            let name = String::from_utf8_lossy(name);
            if kind >> 1 & 3 == 0 {
                String::from_utf8_lossy(value).split('\0').for_each(|one| self.add(&name, one));
            } else if name.eq_ignore_ascii_case("Cover Art (Front)") {
                self.cover(3, "", split(0, value).1);
            }
        }
        Some(size.max(32) + if flags >> 31 != 0 { 32 } else { 0 })
    }

    /// `ilst` in MP4: a box for each entry, with the value in one more box.
    pub fn itunes(&mut self, ilst: &[u8]) {
        for (kind, item) in super::boxes(ilst) {
            let mut own = [None, None]; // Who has written it, and the name.
            for (part, data) in super::boxes(item) {
                match &part {
                    b"mean" | b"name" => own[usize::from(&part == b"name")] = data.get(4..),
                    b"data" => {
                        let (Some(head), Some(value)) = (data.get(..4), data.get(8..)) else { continue };
                        let sort = u32::from_be_bytes([0, head[1], head[2], head[3]]);
                        self.itunes_field(&kind, own[1], sort, value);
                    }
                    _ => {}
                }
            }
        }
    }

    /// `moov` in MP4, where the entries are in `udta/meta/ilst`.
    pub fn movie(&mut self, moov: &[u8]) {
        let find = |data, kind: &[u8; 4]| super::boxes(data).find(|b| b.0 == *kind).map(|b| b.1);
        // In QuickTime, `meta` lacks its version.
        let list = find(moov, b"udta").and_then(|u| find(u, b"meta")).and_then(|m| find(m.get(4..)?, b"ilst").or_else(|| find(m, b"ilst")));
        if let Some(list) = list {
            self.itunes(list);
        }
    }

    /// `Tags` in Matroska. What only applies to one track is not about the song.
    pub fn matroska(&mut self, data: &[u8]) {
        for (_, tag) in Elements(data).filter(|e| e.0 == 0x7373) {
            if Elements(tag).any(|(id, d)| id == 0x63c0 && Elements(d).any(|e| e.0 == 0x63c5 && uint(e.1) != Some(0))) {
                continue;
            }
            for (_, one) in Elements(tag).filter(|e| e.0 == 0x67c8) {
                let part = |id: u32| Elements(one).find(|e| e.0 == id).and_then(|e| text(e.1));
                if let (Some(name), Some(value)) = (part(0x45a3), part(0x4487)) {
                    self.add(&name, &value);
                }
            }
        }
    }

    fn itunes_field(&mut self, kind: &[u8; 4], own: Option<&[u8]>, sort: u32, value: &[u8]) {
        match (kind, value) {
            (b"covr", _) => self.cover(3, "", value),
            (b"trkn" | b"disk", &[_, _, a, b, c, d, ..]) => {
                let (at, of) = (u16::from_be_bytes([a, b]), u16::from_be_bytes([c, d]));
                let text = if of > 0 { format!("{at}/{of}") } else { at.to_string() };
                if at > 0 {
                    self.text(if kind == b"trkn" { "track" } else { "disc" }, &text);
                }
            }
            (b"gnre", &[a, b, ..]) => {
                let known = usize::from(u16::from_be_bytes([a, b])).checked_sub(1).and_then(|n| GENRES.get(n));
                self.text("genre", known.unwrap_or(&""));
            }
            (b"----", _) => self.add(&String::from_utf8_lossy(own.unwrap_or(&[])), &String::from_utf8_lossy(value)),
            // The text is UTF-8, and the names often start with © as one byte.
            _ if sort <= 1 => self.add(&decode(0, kind), &String::from_utf8_lossy(value)),
            _ => {}
        }
    }
}

/// " 00000000 00000840 000001CA 00000000003F31F6 ...": the start, the end and the length.
fn smpb(text: &str) -> Option<Silence> {
    let mut words = text.split_whitespace().skip(1).map(|w| u64::from_str_radix(w, 16).ok());
    let (start, end, length) = (words.next()??, words.next()??, words.next()??);
    (start < 1 << 20 && end < 1 << 20 && length < 1 << 48).then_some(Silence { start, end, length })
}

/// "(17)" and "17" are numbers, "(17)Hard rock" also has the name.
fn genre(text: &str) -> String {
    let text = text.trim();
    let (number, name) = text.strip_prefix('(').and_then(|t| t.split_once(')')).unwrap_or((text, ""));
    match number.parse::<usize>().ok().and_then(|n| GENRES.get(n)) {
        Some(known) if name.is_empty() => known.to_string(),
        Some(_) => name.into(),
        None => text.into(),
    }
}

fn synchsafe(size: &[u8; 4]) -> Option<usize> {
    size.iter().try_fold(0, |v, &b| (b < 128).then_some(v << 7 | usize::from(b)))
}

/// Removes the zeros that distinguish the tag from audio.
fn unsync(data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(data.len());
    for (n, &byte) in data.iter().enumerate() {
        if byte != 0 || n == 0 || data[n - 1] != 0xff {
            out.push(byte);
        }
    }
    out
}

/// Name, content if it can be read, and the rest of the tag.
type Id3Frame<'a> = (&'a str, Option<Vec<u8>>, &'a [u8]);

fn id3_frame(version: u8, d: &[u8]) -> Option<Id3Frame<'_>> {
    let named = |d: &[u8], count: usize| d.get(..count).is_some_and(|n| n.iter().all(|b| b.is_ascii_uppercase() || b.is_ascii_digit()));
    if version == 2 {
        let (head, rest) = d.split_at_checked(6).filter(|_| named(d, 3))?;
        let size = usize::from(head[3]) << 16 | usize::from(head[4]) << 8 | usize::from(head[5]);
        let (data, after) = rest.split_at_checked(size)?;
        return Some((std::str::from_utf8(&head[..3]).ok()?, Some(data.to_vec()), after));
    }
    let (head, rest) = d.split_at_checked(10).filter(|_| named(d, 4))?;
    let size: &[u8; 4] = head[4..8].try_into().ok()?;
    let plain = u32::from_be_bytes(*size) as usize;
    let ends = |size: usize| rest.get(size..).is_some_and(|r| r.is_empty() || r[0] == 0 || named(r, 4));
    // Old iTunes wrote the length as in 2.3 also in 2.4.
    let size = match synchsafe(size).filter(|_| version == 4) {
        Some(safe) if ends(safe) || !ends(plain) => safe,
        _ => plain,
    };
    let (data, after) = rest.split_at_checked(size)?;
    let (packed, split, longer) = if version == 4 { (head[9] & 0x0c, head[9] & 2, head[9] & 1) } else { (head[9] & 0xc0, 0, 0) };
    let data = data.get(if longer != 0 { 4 } else { 0 }..).filter(|_| packed == 0);
    let data = data.map(|d| if split != 0 { unsync(d) } else { d.to_vec() });
    Some((std::str::from_utf8(&head[..4]).ok()?, data, after))
}

/// At the first zero, which is two bytes in UTF-16.
fn split(code: u8, data: &[u8]) -> (&[u8], &[u8]) {
    let width = if matches!(code, 1 | 2) { 2 } else { 1 };
    match data.chunks_exact(width).position(|c| c.iter().all(|b| *b == 0)) {
        Some(at) => (&data[..at * width], &data[(at + 1) * width..]),
        None => (data, &[]),
    }
}

fn decode(code: u8, data: &[u8]) -> String {
    match code {
        1 | 2 => {
            let (big, data) = match data {
                [0xff, 0xfe, rest @ ..] => (false, rest),
                [0xfe, 0xff, rest @ ..] => (true, rest),
                _ => (code == 2, data),
            };
            let units = data.chunks_exact(2).map(|c| if big { u16::from_be_bytes([c[0], c[1]]) } else { u16::from_le_bytes([c[0], c[1]]) });
            char::decode_utf16(units.filter(|u| *u != 0xfeff)).map(|c| c.unwrap_or('\u{fffd}')).collect()
        }
        3 => String::from_utf8_lossy(data).into_owned(),
        _ => data.iter().map(|&b| char::from(b)).collect(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn udda_marken() {
        let frame = |name: &[u8], data: &[u8]| [name, &(data.len() as u32).to_be_bytes(), &[0, 0], data].concat();
        let tag = |version: u8, frames: Vec<u8>| {
            let size = frames.len();
            [&[b'I', b'D', b'3', version, 0, 0, 0, (size >> 14) as u8, (size >> 7 & 127) as u8, (size & 127) as u8][..], &frames].concat()
        };
        let mut tags = Tags::default();
        let long = "å".repeat(200);
        // ISO-8859-1, UTF-16 with a byte order mark, a long text with the wrong kind of length, and digits
        // for the genre.
        let frames = [
            frame(b"TIT2", b"\x00H\xe4st"), frame(b"TPE1", &[1, 0xff, 0xfe, b'A', 0, 0, 0, b'B', 0]), frame(b"TALB", &[&[3][..], long.as_bytes()].concat()),
            frame(b"TCON", b"\x00(17)"), frame(b"TXXX", b"\x00replaygain_track_gain\0-7,25 dB\0"), frame(b"APIC", b"\x00image/png\0\x04x\0\x89PNG1"),
            frame(b"APIC", b"\x00image/png\0\x03\0\x89PNG2"), frame(b"COMM", b"\x00engiTunSMPB\0 00000000 00000840 000001CA 0000000000001000"),
        ];
        tags.id3(&tag(4, frames.concat()));
        assert_eq!((tags.get("title"), tags.get("artist"), tags.get("genre")), (Some("Häst"), Some("A; B"), Some("Rock")));
        assert_eq!((tags.get("album"), tags.gains.track), (Some(&*long), Some(-7.25)));
        assert_eq!(tags.cover.as_ref().unwrap().data, b"\x89PNG2");
        assert_eq!(tags.silence, Some(Silence { start: 0x840, end: 0x1ca, length: 0x1000 }));
        let mut old = Tags::default();
        old.id3(&tag(2, [&b"TT2\0\0\x04\0abc"[..], b"PIC\0\0\x0a\0JPG\x03\0\xff\xd8\xff\xe0"].concat()));
        assert_eq!((old.get("title"), &*old.cover.as_ref().unwrap().mime), (Some("abc"), "image/jpeg"));
        let mut opus = Tags::default();
        opus.add("R128_TRACK_GAIN", "-512");
        assert_eq!(opus.gains.track, Some(3.0));
        assert_eq!(opus.with("title", "Ny").get("title"), Some("Ny"));
    }

    #[test]
    fn skrap_kraschar_inte() {
        let mut seed = 5u32;
        let mut next = || {
            seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12_345);
            (seed >> 16) as u8
        };
        for round in 0..20_000 {
            let mut data: Vec<u8> = (0..next()).map(|_| next()).collect();
            let start: &[u8] = [&b"ID3\x04\0\0\0\0\x01\x01TXXX\0\0\0"[..], b"ID3\x03\0\xc0\0\0\x01\x01APIC\0\0\0", b"\0\0\0\0\xff\0\0\0\x05\0\0\0TITLE=", b"\0\0\0\x20\xa9nam\0\0\0\x18data"][round % 4];
            data.splice(0..0, start.iter().copied());
            let mut tags = Tags::default();
            tags.id3(&data);
            tags.comments(&data);
            tags.picture(&data);
            tags.itunes(&data);
            tags.matroska(&data);
            tags.movie(&data);
            tags.id3v1(&data);
            let size = data.len() as u32 + 32;
            tags.ape(&[&data, &b"APETAGEX\0\0\0\0"[..], &size.to_le_bytes(), &[0; 16]].concat());
        }
    }
}
