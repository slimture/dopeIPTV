//! `moov`: the tracks, their tables and edit lists (ISO 14496-12, section 8).
use super::boxes::{Boxes, Fields, find};
use super::codec::{self, Medium};
use crate::demux::keys::Keys;
use super::fragment::Defaults;
use super::table::Table;
use super::{MAX_MOVIE, Stream, TICKS, chapters};
use crate::demux::music::tags::Silence;
use crate::demux::{Chapter, Codec, Tags, Track, inflate};

const MAX_TRACKS: usize = 512;
/// This many samples of uncompressed audio become one packet.
const GROUP: u32 = 1024;

#[derive(Default)]
pub struct Movie {
    pub tracks: Vec<Track>,
    pub streams: Vec<Stream>,
    pub duration: Option<u64>,
    /// The rest of the sample tables come in fragments, in `moof`.
    pub fragmented: bool,
    pub encrypted: Vec<Medium>,
    pub chapters: Vec<Chapter>,
    pub tags: Tags,
}

/// A part of the track that is to be played.
#[derive(Debug, Clone, Copy)]
pub struct Edit {
    /// When it starts, in the steps of the film.
    pub out: u64,
    /// Where in the track it starts and how long it is, in the steps of the track.
    pub media: i64,
    pub length: Option<i64>,
    /// The samples needed, up to but not including `last`.
    pub first: u32,
    pub last: u32,
}

/// With `going`, a track counts if it can be played once the key is there.
pub fn movie(data: &[u8], keys: &Keys, going: bool) -> Option<Movie> {
    if let Some(packed) = find(data, b"cmov") {
        // Old QuickTime files can have the whole header packed.
        let data = find(packed, b"cmvd")?.get(4..)?;
        let whole = inflate::zlib(data, MAX_MOVIE)?;
        let moov = find(&whole, b"moov")?;
        return if find(moov, b"cmov").is_some() { None } else { movie(moov, keys, going) };
    }
    let mut movie = Movie::default();
    let (version, _, mut header) = Fields::full(find(data, b"mvhd")?)?;
    header.time(version)?;
    header.time(version)?;
    let timescale = header.u32().filter(|&t| t > 0)?;
    let ticks = |time: u64| u64::try_from(u128::from(time) * TICKS as u128 / u128::from(timescale)).ok();
    let known = |time: &u64| *time > 0 && *time != u64::from(u32::MAX) && *time != u64::MAX;
    movie.duration = header.time(version).filter(known).and_then(ticks);
    let (mut defaults, mut extended) = (Vec::new(), false);
    if let Some(extends) = find(data, b"mvex") {
        movie.fragmented = true;
        for (kind, d) in Boxes(extends) {
            let Some((version, _, mut fields)) = Fields::full(d) else { continue };
            match &kind {
                b"mehd" => {
                    let length = fields.time(version).filter(known).and_then(ticks);
                    extended = length.is_some();
                    movie.duration = length.or(movie.duration);
                }
                b"trex" => defaults.extend(Defaults::extends(fields)),
                _ => {}
            }
        }
    }
    movie.tags.movie(data);
    let mut chapters = Vec::new();
    for (_, trak) in Boxes(data).filter(|b| &b.0 == b"trak").take(MAX_TRACKS) {
        let Some((track, mut stream, encrypted)) = read_track(trak, timescale, movie.fragmented, movie.tags.silence, (keys, going)) else { continue };
        if movie.tracks.iter().any(|t| t.id == track.id) {
            continue;
        }
        if let Some(found) = defaults.iter().find(|d: &&(u32, Defaults)| d.0 == track.id) {
            stream.defaults = found.1;
        }
        let chap = find(trak, b"tref").and_then(|t| find(t, b"chap")).unwrap_or(&[]);
        chapters.extend(chap.chunks_exact(4).filter_map(|id| Fields(id).u32()));
        if encrypted {
            movie.encrypted.push(stream.medium);
        }
        movie.tracks.push(track);
        movie.streams.push(stream);
    }
    if movie.fragmented && movie.streams.iter().any(|s| s.table.count > 0) && !extended {
        movie.duration = None; // Only applies to what is in `moov`.
    }
    // A track with chapter names is not a subtitle.
    for (track, stream) in movie.tracks.iter_mut().zip(&mut movie.streams) {
        if chapters.contains(&track.id) {
            let text = stream.medium == Medium::Text && stream.guard.is_none();
            (track.codec, track.codec_id) = (Codec::Unknown(0), String::new());
            (stream.medium, stream.known, stream.readable) = (Medium::Other, false, false);
            if text && movie.chapters.is_empty() {
                let (found, near) = chapters::tracked(stream);
                (movie.chapters, stream.titles, stream.readable) = (found, Some(near), true);
            }
        }
    }
    let list = find(data, b"udta").and_then(|u| find(u, b"chpl")).map(chapters::listed).unwrap_or_default();
    if movie.chapters.len() <= list.len() {
        // The list already has the names, so the track does not need to be read.
        for (chapter, named) in movie.chapters.iter_mut().zip(&list) {
            chapter.title = named.title.clone();
        }
        if movie.chapters.is_empty() {
            movie.chapters = list;
        }
        movie.streams.iter_mut().filter(|s| s.titles.is_some()).for_each(|s| s.readable = false);
    }
    Some(movie)
}

fn read_track(trak: &[u8], movie_scale: u32, fragmented: bool, silence: Option<Silence>, keys: (&Keys, bool)) -> Option<(Track, Stream, bool)> {
    let (header_version, flags, mut header) = Fields::full(find(trak, b"tkhd")?)?;
    header.time(header_version)?;
    header.time(header_version)?;
    let id = header.u32().filter(|&id| id > 0)?;
    let mut track = Track::new(id, Codec::Unknown(0));
    track.default = flags & 1 != 0;
    let mdia = find(trak, b"mdia")?;
    let (version, _, mut fields) = Fields::full(find(mdia, b"mdhd")?)?;
    fields.time(version)?;
    fields.time(version)?;
    let timescale = fields.u32().filter(|&t| t > 0)?;
    fields.time(version)?;
    track.language = fields.u16().and_then(language);
    if let Some(tag) = find(mdia, b"elng").and_then(|e| e.get(4..)) {
        let tag = tag.split(|&b| b == 0).next().unwrap_or(&[]);
        track.language = Some(String::from_utf8_lossy(tag).into_owned()).filter(|t| !t.is_empty()).or(track.language);
    }
    track.name = find(trak, b"udta").and_then(|u| find(u, b"name")).and_then(|n| {
        let name = n.split(|&b| b == 0).next()?;
        (!name.is_empty()).then(|| String::from_utf8_lossy(name).into_owned())
    });
    let medium = match find(mdia, b"hdlr").and_then(|h| h.get(8..12))? {
        b"vide" => Medium::Video,
        b"soun" => Medium::Audio,
        b"text" | b"subt" | b"sbtl" | b"subp" => Medium::Text,
        _ => Medium::Other,
    };
    let stbl = find(find(mdia, b"minf")?, b"stbl")?;
    let stsd = find(stbl, b"stsd")?;
    let blank = track.clone();
    let mut notes = codec::describe(&mut track, medium, (stsd, 0), timescale, keys)?;
    track.turn = turn(header, header_version);
    size(&mut track, header, header_version);
    let table = Table::new(stbl, notes.raw.map(|bytes| (bytes, GROUP)));
    let nanos = |steps: u64| (u128::from(steps) * 1_000_000_000 / u128::from(timescale)) as u64;
    if medium != Medium::Audio || notes.raw.is_none() {
        track.frame_duration = table.step().map(|s| nanos(s.into()));
    }
    if medium == Medium::Audio && let Some(packets) = roll(stbl) {
        track.seek_pre_roll = track.seek_pre_roll.max(nanos(u64::from(packets) * table.step().unwrap_or(0) as u64));
    }
    let edits = find(trak, b"edts").and_then(|e| find(e, b"elst")).unwrap_or(&[]);
    // Without a list, iTunes' own entry says what the encoder added.
    let silence = silence.filter(|s| edits.is_empty() && s.length > 0 && medium == Medium::Audio);
    let edits = edit_list(edits, &table, medium, movie_scale, timescale, (fragmented, silence));
    let readable = !notes.encrypted;
    let raw = notes.raw.map(|_| GROUP);
    if let Some(guard) = &mut notes.guard {
        guard.tables(stbl, table.count);
    }
    let mut stream = Stream::new(&track, medium, (timescale, movie_scale), table, edits, readable, raw);
    if matches!(medium, Medium::Video | Medium::Audio) && notes.raw.is_none() && notes.guard.is_none() && readable && !fragmented {
        stream.setups = (0..codec::count(stsd)).map(|n| {
            let mut other = blank.clone();
            let notes = codec::describe(&mut other, medium, (stsd, n), timescale, keys)?;
            other.turn = track.turn;
            size(&mut other, header, header_version);
            (other.frame_duration, other.seek_pre_roll) = (track.frame_duration, track.seek_pre_roll);
            // What is encrypted or uncompressed cannot be switched to midway.
            (!notes.encrypted && notes.guard.is_none() && notes.raw.is_none()).then_some(other)
        }).collect();
    }
    (stream.guard, stream.signed) = (notes.guard, notes.signed);
    Some((track, stream, notes.encrypted))
}

/// Quarter turns clockwise, from the matrix that places the picture on the canvas.
fn turn(mut header: Fields, version: u8) -> u8 {
    let matrix = (|| {
        header.take(4)?;
        header.time(version)?;
        header.take(16)?;
        Some((header.u32()? as i32, header.u32()? as i32))
    })();
    let (a, b) = matrix.unwrap_or((1, 0));
    match (a.unsigned_abs() >= b.unsigned_abs(), a >= 0, b >= 0) {
        (true, true, _) => 0,
        (false, _, true) => 1,
        (true, false, _) => 2,
        (false, _, false) => 3,
    }
}

/// The shape the picture is shown in can be stated in the header of the track instead of with the
/// picture.
fn size(track: &mut Track, mut header: Fields, version: u8) {
    let shown = (|| {
        header.take(4)?;
        header.time(version)?;
        header.take(16 + 36)?;
        Some((header.u32()?, header.u32()?))
    })();
    let Some((width, height)) = shown.filter(|&(w, h)| w > 0 && h > 0) else { return };
    match &mut track.video {
        Some(video) if video.display == (video.width, video.height) => {
            // Differences below one pixel are rounding.
            let near = |a: u32, b: u32| a.abs_diff(b.saturating_mul(1 << 16)) < 1 << 16;
            // Only the size counts: a rotated picture has the same shape here.
            let same = u64::from(width) * u64::from(video.height) == u64::from(height) * u64::from(video.width);
            if !same && !(near(width, video.width) && near(height, video.height)) {
                video.display = codec::shorten(width.into(), height.into()).unwrap_or(video.display);
            }
        }
        None if track.codec == Codec::VobSub => {
            let size = format!("size: {}x{}\n", width >> 16, height >> 16);
            track.private.splice(0..0, size.bytes());
        }
        _ => {}
    }
}

/// Three letters of five bits each, or a number from old Macintosh.
fn language(code: u16) -> Option<String> {
    const OLD: [&str; 24] = [
        "eng", "fra", "deu", "ita", "nld", "swe", "spa", "dan", "por", "nor", "heb", "jpn", "ara", "fin", "ell", "isl",
        "mlt", "tur", "hrv", "zho", "urd", "hin", "tha", "kor",
    ];
    if code < 0x400 {
        return OLD.get(usize::from(code)).map(|l| l.to_string());
    }
    let letters = [code >> 10 & 31, code >> 5 & 31, code & 31];
    let text: String = letters.iter().map(|&l| char::from(l as u8 + 0x60)).collect();
    (letters.iter().all(|l| (1..=26).contains(l)) && text != "und").then_some(text)
}

/// The audio needs this many packets before a seek, according to `sgpd` with the name `roll`.
fn roll(stbl: &[u8]) -> Option<u32> {
    for (_, d) in Boxes(stbl).filter(|b| &b.0 == b"sgpd") {
        let (version, _, mut fields) = Fields::full(d)?;
        if fields.take(4)? != b"roll" {
            continue;
        }
        fields.take(if version >= 1 { 4 } else { 0 })?;
        fields.u32().filter(|&count| count > 0)?;
        let distance = fields.u16()? as i16;
        return (-64..0).contains(&distance).then_some(u32::from(distance.unsigned_abs()));
    }
    None
}

fn edit_list(
    elst: &[u8], table: &Table, medium: Medium, movie_scale: u32, timescale: u32, (fragmented, silence): (bool, Option<Silence>),
) -> Vec<Edit> {
    let mut edits: Vec<Edit> = Vec::new();
    let mut out = 0u64;
    if let Some((version, _, mut fields)) = Fields::full(elst) {
        let count = fields.u32().unwrap_or(0);
        for _ in 0..count {
            let entry = (|| Some((fields.time(version)?, fields.time(version)?, fields.u32()?)))();
            let Some((length, media, rate)) = entry else { break };
            let media = if version == 0 { i64::from(media as u32 as i32) } else { media as i64 };
            let own = (u128::from(length) * u128::from(timescale) + u128::from(movie_scale) / 2) / u128::from(movie_scale);
            let own = i64::try_from(own).ok().filter(|&l| l > 0 && l < 1 << 60);
            // Below zero is an empty space, and speed zero a still picture: nothing new is played there.
            if (0..1 << 60).contains(&media) && (rate >> 16 != 0 || count == 1) {
                match edits.last_mut() {
                    // Continues where the previous one ended.
                    Some(e) if e.length.is_some_and(|l| e.media + l == media) => {
                        e.length = own.zip(e.length).map(|(a, b)| a + b);
                    }
                    _ => edits.push(Edit { out, media, length: own, first: 0, last: 0 }),
                }
            }
            out = out.saturating_add(length);
            if out > 1 << 62 {
                break;
            }
        }
    }
    if edits.is_empty() {
        let (media, length) = silence.map_or((0, None), |s| (s.start as i64, Some(s.length as i64)));
        edits.push(Edit { out: 0, media, length, first: 0, last: 0 });
    }
    if fragmented {
        // Then the list was written before anyone knew how long the film would be.
        edits.truncate(1);
        edits[0].length = None;
    }
    let single = edits.len() == 1;
    // The same sample may come several times, but not without limit.
    let mut room = u64::from(table.count) * 8 + 1000;
    for edit in &mut edits {
        edit.first = match medium {
            _ if single && medium != Medium::Audio && edit.media == 0 => 0,
            // With B-frames the key frame can be shown after the sample that is decoded at the same time.
            Medium::Video => key_shown_by(table, edit.media, 0),
            // The audio needs a little that is decoded before.
            Medium::Audio => table.at(edit.media - i64::from(timescale) / 10),
            _ => table.at(edit.media),
        };
        let end = edit.length.map(|l| edit.media.saturating_add(l).saturating_sub(table.least_shift.into()));
        edit.last = end.map_or(table.count, |end| {
            if table.time(table.count.saturating_sub(1)) < end { table.count } else { table.at(end - 1) + 1 }
        });
        let used = u64::from(edit.last.saturating_sub(edit.first));
        if used > room {
            edit.last = edit.first;
        }
        room = room.saturating_sub(used);
    }
    edits
}

/// The last key frame shown at or before `time`, or `least`.
pub fn key_shown_by(table: &Table, time: i64, least: u32) -> u32 {
    let mut sample = table.at(time.saturating_sub(table.least_shift.into()));
    while let Some(key) = table.key_before(sample).filter(|&k| k > least) {
        if table.show(key) <= time {
            return key;
        }
        sample = key - 1;
    }
    least
}
