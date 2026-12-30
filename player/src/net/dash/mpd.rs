//! The description of a DASH stream, MPD (ISO 23009-1), and which segments it gives.
use super::xml::{Node, parse as xml};
use crate::net::error::{Error, Kind};
use crate::net::hls::playlist::date;
use crate::net::url::{Url, decode};
use crate::protect::{Protection, System, id_of};
use std::sync::Arc;

const MOST_PERIODS: usize = 2000;
const MOST_CHOICES: usize = 2000;
/// This many segments at a time are included. In a live stream the newest ones.
pub const MOST_PIECES: u64 = 100_000;
/// How much text the addresses in a description may become. The same template applies to many
/// qualities and segments, so a few MB could otherwise become any amount.
const MOST_TEXT: usize = 64 << 20;
/// An address is never longer than this.
const MOST_ADDRESS: usize = 64 << 10;
/// This many ways to encrypt the same content are counted.
const MOST_PROTECTIONS: usize = 64;

#[derive(Debug, Default)]
pub struct Mpd {
    pub dynamic: bool,
    /// Seconds since 1970 when the time in the stream was zero.
    pub begun: f64,
    /// How often the description should be fetched again. If it is missing, the description is valid
    /// forever.
    pub update: Option<f64>,
    /// How far back the segments remain.
    pub depth: Option<f64>,
    pub delay: Option<f64>,
    pub location: Option<String>,
    /// Where the clock is: kind and value.
    pub clocks: Vec<(String, String)>,
    pub periods: Vec<Period>,
}

#[derive(Debug)]
pub struct Period {
    pub id: Option<String>,
    pub start: f64,
    pub end: Option<f64>,
    pub sets: Vec<Set>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum What {
    Video,
    Sound,
    Text,
}

/// The same content in one or more qualities.
#[derive(Debug)]
pub struct Set {
    pub what: What,
    pub id: Option<String>,
    pub language: Option<String>,
    pub label: String,
    pub main: bool,
    pub described: bool,
    /// Audio with objects (Atmos).
    pub atmos: bool,
    pub forced: bool,
    pub hearing_impaired: bool,
    /// Closed captions in the picture: whether they are digital, the number and the language.
    pub captions: Vec<(bool, u8, Option<String>)>,
    /// How the content is encrypted, in all qualities.
    pub protections: Vec<Protection>,
    pub forms: Vec<Form>,
}

#[derive(Debug)]
pub struct Form {
    pub id: String,
    pub bandwidth: u64,
    pub codecs: String,
    pub height: u32,
    pub base: Arc<Url>,
    pub pieces: Pieces,
}

/// A file or part of one: from, and up to but not including.
#[derive(Debug, Clone, PartialEq)]
pub struct Part {
    pub uri: String,
    pub range: Option<(u64, u64)>,
}

#[derive(Debug)]
pub enum Pieces {
    /// The whole file at once.
    Whole,
    /// An index in the file says where the segments are.
    Indexed { index: (u64, u64), init: Option<Part>, scale: Scale },
    Listed { init: Option<Part>, scale: Scale, first: u64, last: Option<u64>, length: Length, name: Name },
}

#[derive(Debug, Clone, Copy)]
pub struct Scale {
    /// Steps per second, and what the counter shows when the period begins.
    pub steps: u64,
    pub offset: u64,
}

#[derive(Debug)]
pub enum Length {
    Same(u64),
    /// Start, length and how many more. Below zero: as far as it goes.
    Each(Arc<Vec<(u64, u64, i64)>>),
}

#[derive(Debug)]
pub enum Name {
    Template(String),
    List(Arc<Vec<Part>>),
}

/// A segment and its time in steps.
#[derive(Debug, PartialEq)]
pub struct Piece {
    pub at: u64,
    pub length: u64,
    pub part: Part,
}

/// `PT1H2M3.5S` and the like, in seconds.
fn length(text: &str) -> Option<f64> {
    let (days, time) = text.strip_prefix('P')?.split_once('T').unwrap_or((text.strip_prefix('P')?, ""));
    let mut sum = 0.0;
    for (part, units) in [(days, &[('Y', 31_536_000.0), ('M', 2_592_000.0), ('W', 604_800.0), ('D', 86_400.0)][..]), (time, &[('H', 3600.0), ('M', 60.0), ('S', 1.0)])] {
        let mut rest = part;
        while !rest.is_empty() {
            let at = rest.find(|c: char| c.is_ascii_alphabetic())?;
            let unit = units.iter().find(|u| rest[at..].starts_with(u.0))?.1;
            sum += rest[..at].parse::<f64>().ok().filter(|n| n.is_finite() && *n >= 0.0)? * unit;
            rest = &rest[at + 1..];
        }
    }
    Some(sum).filter(|s| *s < 1e10)
}

/// `from-to`, where the last one is also included.
fn range(text: &str) -> Option<(u64, u64)> {
    let (from, to) = text.split_once('-')?;
    let (from, to) = (from.trim().parse::<u64>().ok()?, to.trim().parse::<u64>().ok()?.checked_add(1)?);
    (from < to).then_some((from, to))
}

/// Fills in `$Number%05d$` and the others.
pub fn fill(template: &str, id: &str, bandwidth: u64, number: u64, time: u64) -> String {
    let mut out = String::with_capacity(template.len() + 16);
    let mut rest = template;
    while let Some((before, after)) = rest.split_once('$') {
        out.push_str(before);
        let Some((name, next)) = after.split_once('$') else {
            rest = after;
            break;
        };
        let (name, format) = name.split_once('%').unwrap_or((name, ""));
        let width = format.trim_end_matches(['d', 'u', 'x', 'X', 'o']).trim_start_matches('0').parse::<usize>().unwrap_or(1).min(40);
        match name {
            "" => out.push('$'),
            "RepresentationID" => out.push_str(id),
            "Bandwidth" => out.push_str(&format!("{bandwidth:0width$}")),
            "Number" => out.push_str(&format!("{number:0width$}")),
            "Time" => out.push_str(&format!("{time:0width$}")),
            _ => {}
        }
        rest = next;
        if out.len() > MOST_ADDRESS {
            break;
        }
    }
    out.push_str(rest);
    if out.len() > MOST_ADDRESS {
        out.truncate(out.floor_char_boundary(MOST_ADDRESS));
        out.shrink_to_fit();
    }
    out
}

/// What is shared between the qualities in a period, and how much more text there is room for.
struct Known {
    runs: Vec<(*const u8, Arc<Vec<(u64, u64, i64)>>)>,
    lists: Vec<(*const u8, Arc<Vec<Part>>)>,
    room: usize,
}

impl Known {
    fn take(&mut self, bytes: usize) -> Result<(), Error> {
        self.room = self.room.checked_sub(bytes).ok_or(Kind::TooLarge("MPD"))?;
        Ok(())
    }
}

impl Pieces {
    /// The segments with an end after `from` and a start before `to`, in seconds from
    /// the beginning of the period. `ready`: how far a live stream has come.
    pub fn list(&self, form: &Form, from: f64, to: Option<f64>, ready: Option<f64>) -> Result<Vec<Piece>, Error> {
        let Self::Listed { scale, first, last, length, name, .. } = self else { return Ok(Vec::new()) };
        let steps = scale.steps as f64;
        // The counter, from seconds.
        let at = |time: f64| (time.max(0.0) * steps) as u64;
        let (from, to) = (scale.offset.saturating_add(at(from)), to.map(|t| scale.offset.saturating_add(at(t))));
        let ready = ready.map(|t| scale.offset.saturating_add(at(t)));
        let most = match name {
            Name::List(list) => list.len() as u64,
            Name::Template(_) => last.map_or(u64::MAX, |l| l.saturating_sub(*first).saturating_add(1)),
        };
        let mut out: Vec<Piece> = Vec::new();
        let mut room = MOST_TEXT;
        let mut add = |index: u64, at: u64, length: u64| -> Result<(), Error> {
            let part = match name {
                Name::Template(t) => Part { uri: fill(t, &form.id, form.bandwidth, first.saturating_add(index), at), range: None },
                Name::List(list) => list[index as usize].clone(),
            };
            room = room.checked_sub(part.uri.len()).ok_or(Kind::TooLarge("MPD"))?;
            out.push(Piece { at, length, part });
            Ok(())
        };
        match length {
            Length::Same(length) => {
                // Those that are completely finished.
                let done = ready.map(|r| (r - scale.offset) / length);
                let inside = to.map(|t| (t - scale.offset).div_ceil(*length));
                let Some(end) = [done, inside, Some(most).filter(|m| *m < u64::MAX)].into_iter().flatten().min() else {
                    return Err(Kind::Malformed("the length is missing in the MPD").into());
                };
                let mut start = (from - scale.offset) / length;
                if end.saturating_sub(start) > MOST_PIECES {
                    if ready.is_none() {
                        return Err(Kind::TooLarge("MPD").into());
                    }
                    start = end - MOST_PIECES;
                }
                for index in start..end {
                    let at = scale.offset.saturating_add(index.saturating_mul(*length));
                    add(index, at, to.map_or(*length, |to| (*length).min(to.saturating_sub(at)).max(1)))?;
                }
            }
            Length::Each(runs) => {
                let mut index = 0u64;
                for (n, &(start, length, more)) in runs.iter().enumerate() {
                    let limit = runs.get(n + 1).map(|r| r.0).or(match (to, ready) {
                        (Some(a), Some(b)) => Some(a.min(b)),
                        (a, b) => a.or(b),
                    });
                    let count = match (u64::try_from(more), limit) {
                        (Ok(more), _) => more.saturating_add(1),
                        (Err(_), Some(limit)) => limit.saturating_sub(start) / length,
                        (Err(_), None) => return Err(Kind::Malformed("the length is missing in the MPD").into()),
                    };
                    let count = count.min(most.saturating_sub(index));
                    let skip = from.saturating_sub(start) / length;
                    let end = to.map_or(count, |to| count.min(to.saturating_sub(start).div_ceil(length)));
                    if end.saturating_sub(skip) > MOST_PIECES {
                        return Err(Kind::TooLarge("MPD").into());
                    }
                    for n in skip..end {
                        add(index + n, start.saturating_add(n.saturating_mul(length)), length)?;
                    }
                    index = index.saturating_add(count);
                }
                if out.len() as u64 > 2 * MOST_PIECES {
                    return Err(Kind::TooLarge("MPD").into());
                }
            }
        }
        Ok(out)
    }

    /// Where the last segment ends, in seconds from the beginning of the period, when all are listed.
    pub fn end(&self) -> Option<f64> {
        let Self::Listed { scale, length: Length::Each(runs), .. } = self else { return None };
        let (start, length, more) = *runs.last()?;
        let end = start.saturating_add(length.saturating_mul(u64::try_from(more).ok()?.saturating_add(1)));
        Some(end.saturating_sub(scale.offset) as f64 / scale.steps as f64)
    }

    /// Does the clock say how far the live stream has come?
    pub fn needs_clock(&self) -> bool {
        match self {
            Self::Listed { length: Length::Same(_), .. } => true,
            Self::Listed { length: Length::Each(runs), .. } => runs.last().is_some_and(|r| r.2 < 0),
            _ => false,
        }
    }
}

/// From the innermost to the outermost: the nearest one applies.
type Chain<'n, 'a> = [&'n Node<'a>; 3];

fn attribute(chain: &Chain, name: &str) -> Option<String> {
    chain.iter().find_map(|n| n.get(name)).map(|v| v.into_owned())
}

/// Elements with this name, nearest first.
fn nearest<'n, 'a>(chain: &Chain<'n, 'a>, name: &'n str) -> Vec<&'n Node<'a>> {
    chain.iter().filter_map(|n| n.child(name)).collect()
}

fn number(nodes: &[&Node], name: &str) -> Option<u64> {
    nodes.iter().find_map(|n| n.get(name)).and_then(|v| v.parse().ok())
}

fn timeline(node: &Node) -> Option<Arc<Vec<(u64, u64, i64)>>> {
    let mut runs: Vec<(u64, u64, i64)> = Vec::new();
    let mut at = 0u64;
    for s in node.all("S") {
        let get = |name| s.get(name).and_then(|v| v.parse::<u64>().ok());
        let start = get("t").unwrap_or(at);
        let length = get("d").filter(|d| *d > 0)?;
        let more = s.get("r").and_then(|r| r.parse::<i64>().ok()).unwrap_or(0);
        // It is not possible to go back in time.
        if runs.last().is_some_and(|r| start <= r.0) {
            continue;
        }
        at = start.checked_add(length.checked_mul(more.max(0) as u64 + 1)?)?;
        runs.push((start, length, more));
    }
    (!runs.is_empty()).then(|| Arc::new(runs))
}

fn part(node: &Node, uri: &str, bytes: &str) -> Part {
    Part { uri: node.get(uri).unwrap_or_default().into_owned(), range: node.get(bytes).and_then(|r| range(&r)) }
}

fn pieces(chain: &Chain, id: &str, bandwidth: u64, known: &mut Known) -> Result<Pieces, Error> {
    let bad = || Error::from(Kind::Malformed("the segments in the MPD"));
    let (templates, lists, bases) = (nearest(chain, "SegmentTemplate"), nearest(chain, "SegmentList"), nearest(chain, "SegmentBase"));
    let nodes = if !templates.is_empty() { &templates } else if !lists.is_empty() { &lists } else { &bases };
    let scale = Scale {
        steps: number(nodes, "timescale").unwrap_or(1).clamp(1, 1 << 40),
        offset: number(nodes, "presentationTimeOffset").unwrap_or(0),
    };
    let init = nodes.iter().find_map(|n| n.child("Initialization")).map(|n| part(n, "sourceURL", "range"));
    if templates.is_empty() && lists.is_empty() {
        let index = nodes.iter().find_map(|n| n.get("indexRange")).and_then(|r| range(&r));
        return Ok(match index {
            Some(index) => Pieces::Indexed { index, init, scale },
            None => Pieces::Whole,
        });
    }
    let length = match nodes.iter().find_map(|n| n.child("SegmentTimeline")) {
        Some(node) => {
            // The same timeline is often used by many qualities.
            let place = node.name.as_ptr();
            let found = known.runs.iter().rev().find(|k| k.0 == place).map(|k| k.1.clone());
            let runs = match found {
                Some(runs) => runs,
                None => {
                    let runs = timeline(node).ok_or_else(bad)?;
                    known.runs.push((place, runs.clone()));
                    runs
                }
            };
            Length::Each(runs)
        }
        None => match number(nodes, "duration") {
            Some(0) => return Err(bad()),
            Some(length) => Length::Same(length),
            // A single segment may lack a length.
            None => Length::Same(scale.steps.saturating_mul(1 << 20)),
        },
    };
    let name = if templates.is_empty() {
        let list = nodes.iter().find(|n| n.child("SegmentURL").is_some()).ok_or_else(bad)?;
        let place = list.name.as_ptr();
        let found = known.lists.iter().rev().find(|k| k.0 == place).map(|k| k.1.clone());
        Name::List(found.unwrap_or_else(|| {
            let parts: Arc<Vec<Part>> = Arc::new(list.all("SegmentURL").map(|n| part(n, "media", "mediaRange")).collect());
            known.lists.push((place, parts.clone()));
            parts
        }))
    } else {
        let media = nodes.iter().find_map(|n| n.get("media")).ok_or_else(bad)?;
        known.take(media.len())?;
        Name::Template(media.into_owned())
    };
    let template = nodes.iter().find_map(|n| n.get("initialization"));
    let init = template.map(|t| Part { uri: fill(&t, id, bandwidth, 0, 0), range: None }).or(init);
    known.take(init.as_ref().map_or(0, |i| i.uri.len()))?;
    let first = number(nodes, "startNumber").unwrap_or(1);
    Ok(Pieces::Listed { init, scale, first, last: number(nodes, "endNumber"), length, name })
}

fn base(node: &Node, from: &Arc<Url>) -> Result<Arc<Url>, Error> {
    match node.child("BaseURL").map(|n| n.text()).filter(|t| !t.is_empty()) {
        Some(text) => Ok(Arc::new(from.join(&text)?)),
        None => Ok(from.clone()),
    }
}

/// Does the element have a description that starts like this, with one of the values?
fn described(node: &Node, name: &str, scheme: &str, values: &[&str]) -> bool {
    let value = |n: &Node| n.get("value").is_some_and(|v| values.contains(&v.as_ref()));
    node.all(name).any(|n| n.get("schemeIdUri").is_some_and(|s| s.starts_with(scheme)) && (values.is_empty() || value(n)))
}

/// The captions in the picture (SCTE 214-1): "CC1=eng;CC3=spa" or "eng;spa" for line 21, and
/// "1=lang:eng;2=lang:spa,er:1" or "eng;spa" for the digital ones.
fn captions(node: &Node) -> Vec<(bool, u8, Option<String>)> {
    let mut found = Vec::new();
    for n in node.all("Accessibility") {
        let digital = match n.get("schemeIdUri").as_deref() {
            Some("urn:scte:dash:cc:cea-608:2015") => false,
            Some("urn:scte:dash:cc:cea-708:2015") => true,
            _ => continue,
        };
        let value = n.get("value").unwrap_or_default();
        for (at, part) in value.split(';').map(str::trim).enumerate().take(if digital { 63 } else { 4 }).filter(|p| !p.1.is_empty()) {
            let (number, about) = match part.split_once('=') {
                Some((name, about)) => (name.trim().trim_start_matches("CC").parse().unwrap_or(0), about),
                None => (if digital { at as u8 + 1 } else { [1, 3, 2, 4][at] }, part),
            };
            let language = about.split(',').find_map(|p| p.trim().strip_prefix("lang:")).unwrap_or(about.split(',').next().unwrap_or("").trim());
            let known = (2..=8).contains(&language.len()) && !language.contains(':') && language != "und";
            if (1..=if digital { 63 } else { 4 }).contains(&number) {
                found.push((digital, number, known.then(|| language.to_owned())));
            }
        }
    }
    found
}

/// `ContentProtection` in any of the elements (ISO 23001-7, 11.2, and DASH-IF's guidelines).
/// The name of the key is often only in the general one, and then applies to all systems.
fn protections<'n>(nodes: impl Iterator<Item = &'n Node<'n>>, known: &mut Known) -> Result<Vec<Protection>, Error> {
    const GENERAL: &str = "urn:mpeg:dash:mp4protection:2011";
    let mut out: Vec<Protection> = Vec::new();
    for node in nodes {
        let all = || node.all("ContentProtection").take(MOST_PROTECTIONS);
        let ids = |n: &Node| n.get("default_KID").map(|v| v.split_whitespace().filter_map(id_of).collect::<Vec<_>>()).unwrap_or_default();
        let general: Vec<_> = all().filter(|n| n.get("schemeIdUri").is_some_and(|s| s.eq_ignore_ascii_case(GENERAL))).flat_map(ids).collect();
        for n in all() {
            let scheme = n.get("schemeIdUri").unwrap_or_default();
            let Some(system) = System::named(&scheme).filter(|_| scheme.contains(':')) else { continue };
            let bytes = |name| n.child(name).map(|c| c.text()).and_then(|t| decode(&t.split_whitespace().collect::<String>()));
            let pro = || {
                let id = id_of(scheme.rsplit(':').next()?)?;
                Some(Protection::from_data(system, id, &bytes("pro")?))
            };
            let mut found = bytes("pssh").and_then(|b| Protection::from_pssh(&b)).or_else(pro).unwrap_or(Protection::new(system));
            found.system = system;
            let own = ids(n);
            for id in if own.is_empty() { &general } else { &own } {
                if !found.ids.contains(id) {
                    found.ids.push(*id);
                }
            }
            // Dashif and ClearKey write the address as text, Microsoft as an attribute.
            let address = n.children.iter().filter(|c| c.name.eq_ignore_ascii_case("laurl")).find_map(|c| {
                let text = c.text();
                Some(if text.is_empty() { c.get("licenseUrl")? } else { text }).filter(|t| !t.is_empty())
            });
            found.address = address.map(|a| a.into_owned());
            known.take(found.pssh.len() + 16 * found.ids.len() + found.address.as_ref().map_or(0, String::len))?;
            if out.len() < MOST_PROTECTIONS && !out.contains(&found) {
                out.push(found);
            }
        }
    }
    Ok(out)
}

fn set(node: &Node, period: &Node, from: &Arc<Url>, known: &mut Known) -> Result<Option<Set>, Error> {
    // Trick mode pictures are nothing to show.
    if described(node, "EssentialProperty", "http://dashif.org/guidelines/trickmode", &[]) {
        return Ok(None);
    }
    let from = base(node, from)?;
    let mut what = None;
    let mut forms = Vec::new();
    for form in node.all("Representation") {
        let chain = [form, node, period];
        let codecs = attribute(&chain, "codecs").unwrap_or_default().to_ascii_lowercase();
        let mime = attribute(&chain, "mimeType").unwrap_or_default().to_ascii_lowercase();
        let kind = node.get("contentType").unwrap_or_default().into_owned();
        let family = codecs.split('.').next().unwrap_or("");
        let found = match mime.split('/').next().unwrap_or("") {
            // Texts that are only pictures (IMSC Image) we cannot show.
            _ if family == "stpp" && ["im1i", "im2i"].iter().any(|i| codecs.contains(i)) => continue,
            _ if matches!(family, "wvtt" | "stpp") || mime == "text/vtt" || mime.contains("ttml") => What::Text,
            "video" => What::Video,
            "audio" => What::Sound,
            _ if kind == "video" => What::Video,
            _ if kind == "audio" => What::Sound,
            _ => continue,
        };
        if *what.get_or_insert(found) != found {
            continue;
        }
        // As a file of its own, only the type says it.
        let codecs = if codecs.is_empty() && mime.contains("ttml") { "stpp".into() } else { codecs };
        let id = form.get("id").unwrap_or_default().into_owned();
        if forms.len() >= MOST_CHOICES {
            return Err(Kind::TooLarge("MPD").into());
        }
        let base = base(form, &from)?;
        let own = if Arc::ptr_eq(&base, &from) { 0 } else { base.to_string().len() };
        known.take(id.len() + codecs.len() + own)?;
        let bandwidth = form.get("bandwidth").and_then(|b| b.parse().ok()).unwrap_or(0);
        forms.push(Form {
            bandwidth,
            codecs,
            height: attribute(&chain, "height").and_then(|h| h.parse().ok()).unwrap_or(0),
            base,
            pieces: pieces(&chain, &id, bandwidth, known)?,
            id,
        });
    }
    let Some(what) = what.filter(|_| !forms.is_empty()) else { return Ok(None) };
    const ROLE: &str = "urn:mpeg:dash:role:2011";
    const JOC: &str = "tag:dolby.com,2018:dash:EC3_ExtensionType:2018";
    const PURPOSE: &str = "urn:tva:metadata:cs:AudioPurposeCS:2007";
    Ok(Some(Set {
        what,
        id: node.get("id").map(|i| i.into_owned()),
        language: node.get("lang").map(|l| l.into_owned()).filter(|l| !l.is_empty() && l != "und"),
        label: node.child("Label").map(|l| l.text().into_owned()).or(node.get("label").map(|l| l.into_owned())).unwrap_or_default(),
        main: described(node, "Role", ROLE, &["main"]),
        described: described(node, "Accessibility", PURPOSE, &["1"]) || described(node, "Role", ROLE, &["description"])
            || described(node, "Accessibility", ROLE, &["description"]),
        atmos: std::iter::once(node).chain(node.all("Representation")).any(|n| described(n, "SupplementalProperty", JOC, &["JOC"])),
        forced: described(node, "Role", ROLE, &["forced-subtitle", "forced_subtitle"]),
        hearing_impaired: described(node, "Accessibility", PURPOSE, &["2"]) || described(node, "Role", ROLE, &["caption"])
            || described(node, "Accessibility", ROLE, &["caption"]),
        captions: if what == What::Video { captions(node) } else { Vec::new() },
        protections: protections([period, node].into_iter().chain(node.all("Representation")), known)?,
        forms,
    }))
}

/// `url` is where the description was.
pub fn parse(data: &[u8], url: &Url) -> Result<Mpd, Error> {
    let bad = |what| Error::from(Kind::Malformed(what));
    let text = String::from_utf8_lossy(data);
    let root = xml(&text).filter(|n| n.name == "MPD").ok_or(bad("MPD"))?;
    let seconds = |node: &Node, name: &str| node.get(name).and_then(|v| length(&v));
    let mut mpd = Mpd {
        dynamic: root.get("type").is_some_and(|t| t == "dynamic"),
        begun: root.get("availabilityStartTime").and_then(|d| date(&d)).unwrap_or(0.0),
        update: seconds(&root, "minimumUpdatePeriod"),
        depth: seconds(&root, "timeShiftBufferDepth"),
        delay: seconds(&root, "suggestedPresentationDelay"),
        location: root.child("Location").map(|l| l.text().into_owned()).filter(|l| !l.is_empty()),
        clocks: root.all("UTCTiming").take(10).map(|n| (n.get("schemeIdUri").unwrap_or_default().into_owned(), n.get("value").unwrap_or_default().into_owned())).collect(),
        periods: Vec::new(),
    };
    let from = base(&root, &Arc::new(url.clone()))?;
    let total = seconds(&root, "mediaPresentationDuration");
    let mut known = Known { runs: Vec::new(), lists: Vec::new(), room: MOST_TEXT };
    let mut choices = 0;
    let mut at = Some(0.0);
    for node in root.all("Period") {
        if mpd.periods.len() >= MOST_PERIODS {
            return Err(Kind::TooLarge("MPD").into());
        }
        // Without a start it is only promised.
        let Some(start) = seconds(node, "start").or(at) else { continue };
        if let Some(last) = mpd.periods.last_mut() {
            last.end = Some(last.end.map_or(start, |e: f64| e.min(start)));
        }
        at = seconds(node, "duration").map(|d| start + d);
        let from = base(node, &from)?;
        let mut sets = Vec::new();
        for child in node.all("AdaptationSet") {
            sets.extend(set(child, node, &from, &mut known)?);
        }
        choices += sets.iter().map(|s| s.forms.len()).sum::<usize>();
        if choices > MOST_CHOICES * 10 || sets.iter().map(|s| s.forms.len()).sum::<usize>() > MOST_CHOICES {
            return Err(Kind::TooLarge("MPD").into());
        }
        known.runs.clear();
        known.lists.clear();
        mpd.periods.push(Period { id: node.get("id").map(|i| i.into_owned()), start, end: at, sets });
    }
    if let Some(last) = mpd.periods.last_mut() {
        last.end = last.end.or(total);
    }
    mpd.periods.retain(|p| !p.sets.is_empty() && p.end.is_none_or(|e| e > p.start));
    if mpd.periods.is_empty() {
        return Err(bad("nothing to play in the MPD"));
    }
    Ok(mpd)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tider_delar_och_mallar() {
        assert_eq!((length("PT1H2M3.5S"), length("P1DT2S"), length("PT0S")), (Some(3723.5), Some(86_402.0), Some(0.0)));
        assert!(["", "1S", "PT", "PT5", "PTS", "PT-1S", "P1S"].iter().all(|t| length(t).is_none_or(|l| *t == "PT" && l == 0.0)));
        assert_eq!((range("5-9"), range("9-5"), range("x-1"), range("0-18446744073709551615")), (Some((5, 10)), None, None, None));
        assert_eq!(fill("$RepresentationID$/$Number%05d$-$Time$_$Bandwidth$$$.m4s$", "a", 9, 42, 7), "a/00042-7_9$.m4s");
    }

    fn mpd(text: &str) -> Result<Mpd, Error> {
        parse(text.as_bytes(), &Url::parse("http://a/b/c.mpd?x=1").unwrap())
    }

    #[test]
    fn skydden_med_nyckel_pssh_och_adress() {
        // A pssh for Widevine with three bytes in it.
        let pssh = "AAAAI3Bzc2gAAAAA7e+LqXnWSs6jyCfc1R0h7QAAAANhYmM=";
        let text = format!(r#"<MPD xmlns:cenc="urn:mpeg:cenc:2013"><Period>
            <AdaptationSet mimeType="video/mp4">
              <ContentProtection schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc" cenc:default_KID="01234567-89ab-cdef-0123-456789abcdef"/>
              <ContentProtection schemeIdUri="urn:uuid:EDEF8BA9-79D6-4ACE-A3C8-27DCD51D21ED"><cenc:pssh> {pssh}
              </cenc:pssh><ms:laurl licenseUrl="https://a/w?x=1&amp;y=2"/></ContentProtection>
              <ContentProtection schemeIdUri="urn:uuid:9a04f079-9840-4286-ab92-e65be0885f95"><mspr:pro>YWJj</mspr:pro></ContentProtection>
              <ContentProtection schemeIdUri="urn:uuid:e2719d58-a985-b3c9-781a-b030af78d30e" value="ClearKey1.0"><dashif:Laurl licenseType="EME-1.0">https://a/c</dashif:Laurl></ContentProtection>
              <Representation id="v"><BaseURL>v.mp4</BaseURL></Representation>
              <Representation id="w"><BaseURL>w.mp4</BaseURL><ContentProtection schemeIdUri="urn:uuid:94ce86fb-07ff-4f43-adb8-93d2fa968ca2" cenc:default_KID="ffffffffffffffffffffffffffffffff trasig"/></Representation>
            </AdaptationSet>
            <AdaptationSet mimeType="audio/mp4"><Representation id="a"/></AdaptationSet></Period></MPD>"#);
        let mpd = mpd(&text).unwrap();
        assert!(mpd.periods[0].sets[1].protections.is_empty());
        let [widevine, playready, clear, fairplay] = &mpd.periods[0].sets[0].protections[..] else { panic!() };
        let id = id_of("0123456789abcdef0123456789abcdef").unwrap();
        assert_eq!((widevine.system, &widevine.ids[..], widevine.pssh.len()), (System::Widevine, &[id][..], 35));
        assert_eq!(widevine.address.as_deref(), Some("https://a/w?x=1&y=2"));
        assert_eq!((playready.system, playready.pssh.len(), playready.ids[0]), (System::PlayReady, 35, id));
        assert_eq!((clear.system, clear.address.as_deref(), clear.ids[0]), (System::ClearKey, Some("https://a/c"), id));
        assert_eq!((fairplay.system, fairplay.ids[0]), (System::FairPlay, [255; 16]));
    }

    fn uris(mpd: &Mpd, from: f64, ready: Option<f64>) -> Vec<(String, u64, u64)> {
        let period = &mpd.periods[0];
        let form = &period.sets[0].forms[0];
        let list = form.pieces.list(form, from, period.end.map(|e| e - period.start), ready).unwrap();
        list.into_iter().map(|p| (p.part.uri, p.at, p.length)).collect()
    }

    #[test]
    fn atmos_i_beskrivningen() {
        let mark = "<SupplementalProperty schemeIdUri='tag:dolby.com,2018:dash:EC3_ExtensionType:2018' value='JOC'/>";
        let of = |set: &str, form: &str| {
            let all = mpd(&format!("<MPD mediaPresentationDuration='PT7S'><Period><AdaptationSet mimeType='audio/mp4' codecs='ec-3'>{set}<SegmentTemplate media='$Number$' duration='1'/><Representation id='a' bandwidth='5'>{form}</Representation></AdaptationSet></Period></MPD>"));
            all.unwrap().periods[0].sets[0].atmos
        };
        assert!(of(mark, "") && of("", mark) && !of("", ""));
    }

    #[test]
    fn textningen_i_bilden() {
        let of = |kind: &str, value: &str| {
            let about = format!("<Accessibility schemeIdUri='urn:scte:dash:cc:cea-{kind}:2015' value='{value}'/>");
            let all = mpd(&format!("<MPD mediaPresentationDuration='PT7S'><Period><AdaptationSet mimeType='video/mp4'>{about}<SegmentTemplate media='$Number$' duration='1'/><Representation id='v' bandwidth='5'/></AdaptationSet></Period></MPD>"));
            let text = |c: &(bool, u8, Option<String>)| format!("{}{}{}", if c.0 { "S" } else { "CC" }, c.1, c.2.as_deref().unwrap_or("?"));
            all.unwrap().periods[0].sets[0].captions.iter().map(text).collect::<Vec<_>>().join(" ")
        };
        assert_eq!(of("608", "CC1=eng;CC3=spa"), "CC1eng CC3spa");
        assert_eq!(of("608", "eng;spa"), "CC1eng CC3spa");
        assert_eq!(of("708", "1=lang:eng;2=lang:spa,er:1"), "S1eng S2spa");
        assert_eq!(of("708", "eng;und"), "S1eng S2?");
        assert_eq!(["", ";;", "CC9=eng", "=", "a;b;c;d;e;f"].map(|v| of("608", v)), ["", "", "", "", "CC1? CC3? CC2? CC4?"]);
    }

    #[test]
    fn bitar_med_nummer_tid_och_lista() {
        let of = |inner: &str| {
            mpd(&format!("<MPD mediaPresentationDuration='PT7S'><Period><AdaptationSet mimeType='video/mp4'>{inner}<Representation id='v' bandwidth='5'/></AdaptationSet></Period></MPD>")).unwrap()
        };
        let same = of("<SegmentTemplate media='$Number$' duration='20' timescale='10' startNumber='5' presentationTimeOffset='100'/>");
        let all = [("5", 100, 20), ("6", 120, 20), ("7", 140, 20), ("8", 160, 10)].map(|p| (p.0.to_owned(), p.1, p.2));
        assert_eq!(uris(&same, 0.0, None), all);
        assert_eq!(uris(&same, 2.5, Some(5.9)), all[1..2]);
        let each = of("<SegmentTemplate media='$Time$/$Number$'><SegmentTimeline><S t='0' d='2' r='1'/><S d='1'/><S t='5' d='1' r='-1'/></SegmentTimeline></SegmentTemplate>");
        assert_eq!(uris(&each, 0.0, None), [("0/1", 0, 2), ("2/2", 2, 2), ("4/3", 4, 1), ("5/4", 5, 1), ("6/5", 6, 1)].map(|p| (p.0.to_owned(), p.1, p.2)));
        assert_eq!(uris(&each, 4.5, None).len(), 3);
        let listed = of("<SegmentList duration='4'><Initialization sourceURL='i'/><SegmentURL media='a'/><SegmentURL media='b' mediaRange='1-2'/><SegmentURL media='c'/></SegmentList>");
        assert_eq!(uris(&listed, 0.0, None), [("a", 0, 4), ("b", 4, 3)].map(|p| (p.0.to_owned(), p.1, p.2)));
    }

    #[test]
    fn orimliga_langder_tar_slut() {
        for inner in [
            "<SegmentTemplate media='$Number$' duration='1' timescale='1000000'/>",
            "<SegmentTemplate media='$Number$'><SegmentTimeline><S t='0' d='1' r='9223372036854775807'/></SegmentTimeline></SegmentTemplate>",
            "<SegmentTemplate media='$Number$' timescale='1000000'><SegmentTimeline><S t='0' d='1' r='-1'/></SegmentTimeline></SegmentTemplate>",
        ] {
            let text = format!("<MPD mediaPresentationDuration='PT99H'><Period><AdaptationSet mimeType='video/mp4'>{inner}<Representation id='v'/></AdaptationSet></Period></MPD>");
            if let Ok(mpd) = mpd(&text) {
                let form = &mpd.periods[0].sets[0].forms[0];
                assert!(form.pieces.list(form, 0.0, mpd.periods[0].end, None).is_err(), "{inner}");
            }
        }
        for text in ["", "<MPD/>", "<MPD><Period/></MPD>", "<html></html>"] {
            assert!(mpd(text).is_err());
        }
    }
}
