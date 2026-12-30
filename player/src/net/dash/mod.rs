//! MPEG-DASH (ISO 23009-1), converted to the same lists as HLS, so that the same
//! code fetches the segments. One description, MPD, covers everything.
pub mod mpd;
mod xml;

use super::error::{Error, Kind};
use super::hls::playlist::{self, Caption, Map, Master, Media, Rendition, Segment, Variant};
use super::http::Client;
use super::url::Url;
use mpd::{Form, Mpd, Part, Period, Pieces, Set, What};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime};

const TICKS: i128 = 90_000;
const MOST_INDEX: u64 = 8 << 20;
/// Indexes within indexes: this many are followed.
const MOST_NESTED: usize = 200;
/// How long the segments remain when the description does not say, in seconds.
const DEPTH: f64 = 6.0 * 3600.0;

/// What was chosen, so that it can be recognized in the next period.
struct Choice {
    what: What,
    set: Option<String>,
    form: String,
    language: Option<String>,
    described: bool,
    hearing_impaired: bool,
    forced: bool,
    label: String,
    family: String,
    bandwidth: u64,
}

pub struct Dash {
    /// The address we were given, and the one that applies now.
    url: Url,
    mpd: Mpd,
    loaded: Instant,
    /// The server's clock minus ours, in seconds.
    skew: f64,
    /// The end of what is in the description, when it lists every segment. Then
    /// the clock does not matter.
    edge: Option<f64>,
    /// The time in the stream that counts as zero.
    origin: f64,
    /// The periods we have seen, and which number the first of them had.
    seen: Vec<(Option<String>, f64)>,
    gone: u64,
    choices: Vec<Choice>,
}

/// Is this an MPD, if it is XML at all?
pub fn looks_like(data: &[u8]) -> bool {
    let data = &data[..data.len().min(16 << 10)];
    data.windows(4).any(|w| w == b"<MPD") || data.windows(5).any(|w| w == b":MPD ")
}

fn family(codecs: &str) -> &str {
    let first = codecs.split(',').next().unwrap_or("").trim();
    first.split('.').next().unwrap_or("")
}

fn local_time() -> f64 {
    SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).unwrap_or(Duration::ZERO).as_secs_f64()
}

fn playable(form: &Form) -> bool {
    ["mp4a", "ac-3", "ec-3", "opus", "flac", "dtsc", "dtse", "mp3", "vorbis", ""].contains(&family(&form.codecs))
}

impl Dash {
    pub fn new(client: &mut Client, url: Url, text: &[u8]) -> Result<Self, Error> {
        let loaded = Instant::now();
        let mpd = mpd::parse(text, &url).map_err(|e| e.at(&url))?;
        let mut this = Self {
            url, mpd, loaded, skew: 0.0, edge: None, origin: 0.0, seen: Vec::new(), gone: 0, choices: Vec::new(),
        };
        this.tell_protections(client);
        if this.mpd.dynamic {
            this.set_clock(client)?;
        }
        this.settle();
        this.origin = this.mpd.periods[0].start;
        if this.mpd.dynamic {
            // As far back as it is possible to seek now.
            this.origin = this.origin.max(this.now() - this.depth());
        }
        Ok(this)
    }

    /// The same stream from the beginning, with the same counting of time and periods.
    pub fn again(&mut self, client: &mut Client, url: Url, text: &[u8]) -> Result<(), Error> {
        let new = Self::new(client, url, text)?;
        (self.url, self.mpd, self.loaded, self.skew) = (new.url, new.mpd, new.loaded, new.skew);
        self.settle();
        Ok(())
    }

    /// Everyone who reads the stream is told how it is encrypted.
    fn tell_protections(&self, client: &Client) {
        let sets = self.mpd.periods.iter().flat_map(|p| &p.sets);
        client.vault.note(sets.flat_map(|s| &s.protections).cloned());
    }

    fn depth(&self) -> f64 {
        self.mpd.depth.unwrap_or(DEPTH)
    }

    /// Where in the time of the stream we are, according to the clock.
    fn now(&self) -> f64 {
        self.edge.unwrap_or_else(|| local_time() + self.skew - self.mpd.begun)
    }

    fn settle(&mut self) {
        self.count_periods();
        let ends = |p: &Period| {
            let ends = p.sets.iter().flat_map(|s| &s.forms).map(|f| f.pieces.end());
            ends.collect::<Option<Vec<f64>>>().map(|e| e.into_iter().fold(p.start, |a, b| a.max(p.start + b)))
        };
        let all: Option<Vec<f64>> = self.mpd.periods.iter().map(ends).collect();
        self.edge = all.and_then(|e| e.into_iter().reduce(f64::max));
    }

    /// The server's clock, if it is needed to know which segments exist.
    fn set_clock(&mut self, client: &mut Client) -> Result<(), Error> {
        // The clock in the latest response, if the server has one.
        if let Some((date, when)) = client.date {
            self.skew = date + when.elapsed().as_secs_f64() - local_time();
        }
        let forms = self.mpd.periods.iter().flat_map(|p| &p.sets).flat_map(|s| &s.forms);
        if !forms.into_iter().any(|f| f.pieces.needs_clock()) {
            return Ok(());
        }
        for (scheme, value) in &self.mpd.clocks {
            let Some(name) = scheme.strip_prefix("urn:mpeg:dash:utc:").and_then(|s| s.split(':').next()) else { continue };
            if name == "direct" {
                if let Some(date) = playlist::date(value) {
                    self.skew = date + self.loaded.elapsed().as_secs_f64() - local_time();
                    return Ok(());
                }
            }
            if !matches!(name, "http-xsdate" | "http-iso" | "http-head") {
                continue;
            }
            let Some(address) = value.split_whitespace().next() else { continue };
            let Ok(url) = self.url.join(address) else { continue };
            client.date = None;
            match client.small(&url, 4 << 10, "the clock") {
                Err(e) if e.is_cancelled() => return Err(e),
                // A clock that does not answer must not stop the live stream.
                Err(_) => client.close(),
                Ok((text, _)) => {
                    let said = playlist::date(String::from_utf8_lossy(&text).trim()).filter(|_| name != "http-head");
                    if let Some(date) = said.or(client.date.map(|d| d.0)) {
                        self.skew = date - local_time();
                        return Ok(());
                    }
                }
            }
        }
        Ok(())
    }

    /// Each period keeps its number when the description arrives again.
    fn count_periods(&mut self) {
        let now: Vec<_> = self.mpd.periods.iter().map(|p| (p.id.clone(), p.start)).collect();
        let same = |a: &(Option<String>, f64), b: &(Option<String>, f64)| (a.1 - b.1).abs() < 0.5 || a.0.is_some() && a.0 == b.0;
        if let Some(first) = now.first() {
            let at = self.seen.iter().position(|s| same(s, first)).unwrap_or(self.seen.len());
            self.gone += at as u64;
        }
        self.seen = now;
    }

    /// Fetches the description again when it is time. `target` is the target duration of a segment.
    fn refresh(&mut self, client: &mut Client, target: f64) -> Result<(), Error> {
        let live = |p: &Period| p.sets.iter().flat_map(|s| &s.forms).any(|f| !f.pieces.needs_clock());
        // If everything is in the list, it must arrive again to become longer.
        let every = match self.mpd.update {
            Some(update) => update.max(target / 4.0).max(0.5),
            None if self.mpd.periods.last().is_some_and(live) => target / 2.0,
            None => return Ok(()),
        };
        if !self.mpd.dynamic || self.loaded.elapsed().as_secs_f64() < every {
            return Ok(());
        }
        let url = match &self.mpd.location {
            Some(location) => self.url.join(location)?,
            None => self.url.clone(),
        };
        let started = Instant::now();
        let (text, found) = client.small(&url, playlist::MAX, "MPD")?;
        self.mpd = mpd::parse(&text, &found).map_err(|e| e.at(&found))?;
        self.loaded = started;
        self.tell_protections(client);
        if self.mpd.location.is_some() {
            self.url = url;
        }
        self.settle();
        Ok(())
    }

    pub fn duration(&self) -> Option<f64> {
        let end = self.mpd.periods.last()?.end?;
        (!self.mpd.dynamic).then_some(end - self.origin)
    }

    /// Everything that can be chosen, as in a master playlist in HLS. `uri` is the position in `choices`.
    pub fn master(&mut self) -> Master {
        self.choices.clear();
        let mut master = Master::default();
        // The period that is played first: the first in a film, the last in a live stream.
        let now = self.now();
        let periods = &self.mpd.periods;
        let started = |p: &&Period| !self.mpd.dynamic || p.start <= now;
        let period = if self.mpd.dynamic { periods.iter().rev().find(started) } else { None }.unwrap_or(&periods[0]);
        let sets = |what: What| period.sets.iter().filter(move |s| s.what == what);
        let mut add = |set: &Set, form: &Form| {
            self.choices.push(Choice {
                what: set.what,
                set: set.id.clone(),
                form: form.id.clone(),
                language: set.language.clone(),
                described: set.described,
                hearing_impaired: set.hearing_impaired,
                forced: set.forced,
                label: set.label.clone(),
                family: family(&form.codecs).into(),
                bandwidth: form.bandwidth,
            });
            (self.choices.len() - 1).to_string()
        };
        let variant = |uri: String, form: &Form| Variant {
            uri,
            bandwidth: form.bandwidth,
            codecs: form.codecs.clone(),
            height: form.height,
            audio: None,
            text: Some("text".into()),
            captions: None,
        };
        let picture = sets(What::Video).next().is_some();
        // AC-4 can't be played, but if there is no other sound it must come along, so that the
        // player can say why it is silent.
        let silent = !sets(What::Sound).flat_map(|s| &s.forms).any(playable);
        for set in sets(What::Video) {
            // Other cameras and sign language interpretation are not the same picture.
            if sets(What::Video).any(|s| s.main) && !set.main {
                continue;
            }
            for (digital, number, language) in &set.captions {
                if !master.captions.iter().any(|c| (c.digital, c.number) == (*digital, *number)) {
                    master.captions.push(Caption { group: String::new(), digital: *digital, number: *number, language: language.clone(), name: String::new() });
                }
            }
            for form in &set.forms {
                let uri = add(set, form);
                let audio = sets(What::Sound).next().map(|_| "ljud".to_owned());
                master.variants.push(Variant { audio, ..variant(uri, form) });
            }
        }
        for (at, set) in sets(What::Sound).chain(sets(What::Text)).enumerate() {
            let sound = set.what == What::Sound;
            if sound && !picture {
                // Only audio: then that is the main thing.
                if at == 0 {
                    set.forms.iter().filter(|f| playable(f)).for_each(|form| {
                        let uri = add(set, form);
                        master.variants.push(variant(uri, form));
                    });
                }
                continue;
            }
            let best = set.forms.iter().filter(|f| !sound || playable(f) || silent && family(&f.codecs) == "ac-4").max_by_key(|f| f.bandwidth);
            let Some(form) = best else { continue };
            master.renditions.push(Rendition {
                text: !sound,
                group: if sound { "ljud" } else { "text" }.into(),
                uri: Some(add(set, form)),
                name: set.label.clone(),
                language: set.language.clone(),
                default: sound && set.main,
                auto: true,
                forced: set.forced,
                described: set.described,
                atmos: set.atmos,
                hearing_impaired: set.hearing_impaired,
                codecs: form.codecs.clone(),
            });
        }
        master
    }

    /// The same choice in another period, or the one that is most similar.
    fn same<'p>(period: &'p Period, choice: &Choice) -> Option<&'p Form> {
        let sets = period.sets.iter().filter(|s| s.what == choice.what);
        if choice.what == What::Video {
            let away = |f: &Form| (f.bandwidth.max(1) as f64 / choice.bandwidth.max(1) as f64).ln().abs();
            let score = |f: &Form| (f.id == choice.form, family(&f.codecs) == choice.family);
            return sets.flat_map(|s| &s.forms).min_by(|a, b| score(b).cmp(&score(a)).then(away(a).total_cmp(&away(b))));
        }
        let score = |s: &Set| {
            (s.language == choice.language && s.forced == choice.forced && s.hearing_impaired == choice.hearing_impaired,
             s.described == choice.described, s.label == choice.label, s.id == choice.set)
        };
        let set = sets.max_by_key(|s| score(s)).filter(|s| choice.what == What::Sound || score(s).0)?;
        let best = |f: &&Form| (f.id == choice.form, family(&f.codecs) == choice.family, playable(f), f.bandwidth);
        set.forms.iter().max_by_key(best)
    }

    /// The segments in one of the choices, as it looks now.
    pub fn list(&mut self, client: &mut Client, uri: &str, target: f64) -> Result<(Media, Url, Instant), Error> {
        self.refresh(client, target)?;
        let bad = |what| Error::from(Kind::Malformed(what));
        let choice = uri.parse::<usize>().ok().and_then(|n| self.choices.get(n)).ok_or(bad("MPD"))?;
        let mut media = Media { placed: true, ended: !self.mpd.dynamic, ..Media::default() };
        let now = self.now();
        let oldest = now - self.depth();
        let mut first_period = None;
        for (n, period) in self.mpd.periods.iter().enumerate() {
            let length = period.end.map(|e| e - period.start);
            if self.mpd.dynamic && (period.end.is_some_and(|e| e < oldest) || period.start > now) {
                continue;
            }
            let Some(form) = Self::same(period, choice) else { continue };
            let from = if self.mpd.dynamic { (oldest - period.start).max(0.0) } else { 0.0 };
            let ready = self.mpd.dynamic.then_some(now - period.start);
            let number = self.gone + n as u64;
            let mut segments = pieces(client, form, period, (from, length, ready), self.origin)?;
            let Some(head) = segments.first_mut() else { continue };
            // Only if it is the beginning of the period, and not where the segments have already disappeared.
            let begins = head.date.is_none_or(|d| d < period.start - self.origin + head.duration / 2.0);
            head.discontinuity = number > 0 && begins;
            if first_period.is_none() {
                media.breaks = number.saturating_sub(u64::from(head.discontinuity));
                first_period = Some(n);
            }
            media.segments.extend(segments);
            if media.segments.len() as u64 > 2 * mpd::MOST_PIECES {
                return Err(Kind::TooLarge("MPD").into());
            }
        }
        // The median is a better target duration than the longest, because the last one can be odd.
        let mut lengths: Vec<f64> = media.segments.iter().rev().take(100).map(|s| s.duration).collect();
        lengths.sort_by(f64::total_cmp);
        media.target = lengths.get(lengths.len() / 2).copied().unwrap_or(2.0);
        if self.mpd.dynamic {
            // If the live stream has ended, nothing more will come.
            let end = self.mpd.periods.last().and_then(|p| p.end);
            media.ended = end.is_some_and(|e| e + media.target < now) && self.mpd.update.is_none();
            media.start = self.mpd.delay.map(|d| -d.clamp(1.5 * media.target, 60.0));
        }
        // If the clock says when the next segment exists, no other wait is needed.
        let mut loaded = self.loaded;
        if self.edge.is_none() && let Some(last) = media.segments.last() {
            let next = last.date.unwrap_or(0.0) + last.duration + media.target + self.origin - now;
            let early = Duration::from_secs_f64((media.target - next).clamp(0.0, media.target));
            loaded = Instant::now().checked_sub(early).unwrap_or(loaded);
        }
        Ok((media, self.url.clone(), loaded))
    }
}

/// The segments in a period. `span`: from, the length of the period and how far a live stream
/// has come, in seconds from the beginning of the period.
fn pieces(client: &mut Client, form: &Form, period: &Period, span: (f64, Option<f64>, Option<f64>), origin: f64) -> Result<Vec<Segment>, Error> {
    let (from, length, ready) = span;
    let start = period.start - origin;
    let empty = Segment {
        uri: String::new(),
        duration: length.unwrap_or(0.0),
        range: None,
        lock: None,
        map: None,
        date: Some(start),
        discontinuity: false,
        gap: false,
        base: Some(form.base.clone()),
        shift: Some((start * TICKS as f64).round() as i64),
    };
    let (init, scale, list) = match &form.pieces {
        Pieces::Whole => return Ok(vec![empty]),
        Pieces::Indexed { index, init, scale } => {
            let (list, inside) = indexed(client, form, *index)?;
            let init = init.clone().unwrap_or(Part { uri: String::new(), range: Some((0, index.0)) });
            // The time in the index is counted in its own steps.
            (Some(init), mpd::Scale { steps: inside, offset: rescale(scale.offset, scale.steps, inside) }, list)
        }
        Pieces::Listed { init, scale, .. } => (init.clone(), *scale, form.pieces.list(form, from, length, ready).map_err(|e| e.at(&form.base))?),
    };
    let map = init.map(|part| Arc::new(Map { uri: part.uri, range: part.range, lock: None, base: Some(form.base.clone()) }));
    let steps = i128::from(scale.steps);
    let shift = (start * TICKS as f64).round() as i64 - ((i128::from(scale.offset) * TICKS + steps / 2) / steps) as i64;
    let seconds = |at: u64| (i128::from(at) - i128::from(scale.offset)) as f64 / scale.steps as f64;
    Ok(list
        .into_iter()
        .filter(|p| p.at.saturating_add(p.length) > scale.offset)
        .map(|p| Segment {
            uri: p.part.uri,
            range: p.part.range,
            duration: p.length as f64 / scale.steps as f64,
            map: map.clone(),
            date: Some(start + seconds(p.at)),
            shift: Some(shift),
            ..empty.clone()
        })
        .collect())
}

fn rescale(value: u64, from: u64, to: u64) -> u64 {
    (u128::from(value) * u128::from(to) / u128::from(from)).min(u128::from(u64::MAX)) as u64
}

/// The index in the file (`sidx`, ISO 14496-12, 8.16.3), and the steps per second.
fn indexed(client: &mut Client, form: &Form, index: (u64, u64)) -> Result<(Vec<mpd::Piece>, u64), Error> {
    let mut waiting = vec![index];
    let (mut out, mut steps, mut asked) = (Vec::new(), 0, 0);
    let bad = || Error::from(Kind::Malformed("the index in the file")).at(&form.base);
    while let Some((from, to)) = waiting.pop() {
        asked += 1;
        if to - from > MOST_INDEX || asked > MOST_NESTED {
            return Err(Error::from(Kind::TooLarge("the index in the file")).at(&form.base));
        }
        let (head, url) = super::hls::ask(client, &form.base, Some((from, to)))?;
        let data = client.rest(&head, Vec::new(), MOST_INDEX as usize, "the index in the file").map_err(|e| e.at(&url))?;
        let (own, entries) = sidx(&data, from).ok_or_else(bad)?;
        if steps != 0 && own != steps || own == 0 {
            return Err(bad());
        }
        steps = own;
        let mut nested = Vec::new();
        for (at, length, range, is_index) in entries {
            if is_index {
                nested.push(range);
            } else {
                out.push(mpd::Piece { at, length, part: Part { uri: String::new(), range: Some(range) } });
            }
        }
        // The first is fetched first, because the times must increase.
        waiting.extend(nested.into_iter().rev());
        if out.len() as u64 > mpd::MOST_PIECES {
            return Err(Error::from(Kind::TooLarge("the index in the file")).at(&form.base));
        }
    }
    Ok((out, steps))
}

/// Time, length, position in the file, and whether it is another index.
type Entry = (u64, u64, (u64, u64), bool);

/// `from` is where in the file `data` is.
fn sidx(data: &[u8], from: u64) -> Option<(u64, Vec<Entry>)> {
    let mut at = 0;
    // Something else can come before it.
    let (body, end) = loop {
        let head = data.get(at..at + 8)?;
        let size = u32::from_be_bytes(head[..4].try_into().ok()?) as usize;
        let end = at.checked_add(size).filter(|e| size >= 8 && *e <= data.len())?;
        if &head[4..] == b"sidx" {
            break (&data[at + 8..end], end);
        }
        at = end;
    };
    let word = |at: usize| Some(u64::from(u32::from_be_bytes(body.get(at..at + 4)?.try_into().ok()?)));
    let steps = word(8)?;
    let (mut time, first, mut at) = match body.first()? {
        0 => (word(12)?, word(16)?, 20),
        _ => (word(12)? << 32 | word(16)?, word(20)? << 32 | word(24)?, 28),
    };
    let count = word(at)? & 0xffff;
    at += 4;
    let mut place = from.checked_add(end as u64)?.checked_add(first)?;
    let mut entries = Vec::new();
    for _ in 0..count {
        let (size, length) = (word(at)?, word(at + 4)?);
        at += 12;
        let to = place.checked_add(size & 0x7fff_ffff)?;
        if to > place {
            entries.push((time, length, (place, to), size >> 31 == 1));
        }
        (place, time) = (to, time.checked_add(length)?);
    }
    Some((steps, entries))
}
