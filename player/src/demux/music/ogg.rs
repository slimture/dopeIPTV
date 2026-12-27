//! Ogg (RFC 3533) med Opus (RFC 7845), Vorbis eller FLAC. Webbradio skickar
//! låtar efter varandra som egna strömmar; här blir de en lång med samma klocka.
use super::flac::describe;
use super::{Reel, Search, samples, ticks};
use crate::audio::{flac, opus::packet as opus, vorbis};
use crate::demux::{AudioInfo, Codec, Demuxer, Packet, Tags, Track, VideoInfo, mp4::shorten};
use std::collections::VecDeque;
use std::ops::Range;
use std::sync::Arc;

/// Så stora får huvuden med omslag vara.
const MOST_PACKET: usize = 32 << 20;
/// Så mycket av slutet läses för att se hur lång filen är.
const TAIL: u64 = 128 << 10;
/// Med en film emellan ligger ljudets sidor glesare.
const TAIL_WITH_PICTURE: u64 = 1 << 20;

pub fn looks_like(data: &[u8]) -> bool {
    data.starts_with(b"OggS\0")
}

struct Page {
    /// Fortsätter från förra sidan, är den första, är den sista.
    continued: bool,
    first: bool,
    last: bool,
    /// Tiden där det sista hela paketet på sidan slutar, om något slutar här.
    time: Option<i64>,
    serial: u32,
    number: u32,
    /// Var paketen ligger, och om det sista är helt.
    parts: Vec<Range<usize>>,
    whole: bool,
    size: usize,
}

enum Found {
    Page(Page),
    More,
    /// Så många bytes är något annat.
    Junk(usize),
}

fn page(d: &[u8]) -> Found {
    if d.len() < 27 {
        return Found::More;
    }
    let junk = || Found::Junk(d[1..].windows(4).position(|w| w == b"OggS").map_or(d.len() - 4, |n| n + 1));
    if !looks_like(d) {
        return junk();
    }
    let sizes = 27..27 + usize::from(d[26]);
    let Some(lacing) = d.get(sizes.clone()) else { return Found::More };
    let size = sizes.end + lacing.iter().map(|&n| usize::from(n)).sum::<usize>();
    let Some(d) = d.get(..size) else { return Found::More };
    let long = |at: usize| u32::from_le_bytes([d[at], d[at + 1], d[at + 2], d[at + 3]]);
    if sum(&d[..22], &d[26..]) != long(22) {
        return junk();
    }
    let mut parts = Vec::new();
    let (mut from, mut to, mut whole) = (sizes.end, sizes.end, true);
    for &n in lacing {
        to += usize::from(n);
        whole = n < 255;
        if whole {
            parts.push(from..to);
            from = to;
        }
    }
    if !whole {
        parts.push(from..to);
    }
    let time = i64::from(long(6)) | i64::from(long(10)) << 32;
    let ends = parts.len() > usize::from(!whole);
    Found::Page(Page {
        continued: d[5] & 1 != 0,
        first: d[5] & 2 != 0,
        last: d[5] & 4 != 0,
        // Större än så är ingen tid, och hade inte gått att räkna med.
        time: Some(time).filter(|t| (0..1 << 56).contains(t) && ends),
        serial: long(14),
        number: long(18),
        parts,
        whole,
        size,
    })
}

/// Sidans summa, räknad som om fältet där den står vore noll.
fn sum(before: &[u8], after: &[u8]) -> u32 {
    const TABLE: [u32; 256] = {
        let mut table = [0; 256];
        let mut n = 0;
        while n < 256 {
            let mut c = (n as u32) << 24;
            let mut bit = 0;
            while bit < 8 {
                c = if c & 1 << 31 != 0 { c << 1 ^ 0x04c1_1db7 } else { c << 1 };
                bit += 1;
            }
            table[n] = c;
            n += 1;
        }
        table
    };
    let run = |crc: u32, data: &[u8]| data.iter().fold(crc, |crc, &b| crc << 8 ^ TABLE[usize::from((crc >> 24) as u8 ^ b)]);
    run(run(run(0, before), &[0; 4]), after)
}

/// Theoras första huvud: storleken, och formen på en punkt. Bilden går inte att avkoda, men
/// den som tittar ska få veta att den finns.
fn theora(d: &[u8]) -> Option<Track> {
    let d = d.strip_prefix(b"\x80theora")?;
    let number = |at: usize| Some(d.get(at..at + 3)?.iter().fold(0, |n, &b| n << 8 | u32::from(b)));
    let (width, height, across, down) = (number(7)?, number(10)?, number(23)?.max(1), number(26)?.max(1));
    let display = shorten(u64::from(width) * u64::from(across), u64::from(height) * u64::from(down))?;
    let video = Some(VideoInfo { width, height, display }).filter(|_| width > 0 && height > 0)?;
    Some(Track { video: Some(video), codec_id: "Theora".into(), ..Track::new(2, Codec::Unknown(0)) })
}

enum Kind {
    Opus,
    /// Och storleken på förra blocket, noll när det inte finns något.
    Vorbis(Box<vorbis::Decoder>, usize),
    Flac(flac::StreamInfo),
}

/// En ström, från sina huvuden till sitt slut.
struct Link {
    serial: u32,
    number: Option<u32>,
    headers: Vec<Vec<u8>>,
    /// Så många huvuden ska det vara.
    wanted: usize,
    kind: Option<Kind>,
    rate: u32,
    /// Prov i början som inte ska höras.
    skip: i64,
    /// Så mycket ska avkodas före det ställe man hoppar till.
    roll: i64,
    /// Byte där ljudet börjar, och tiden där.
    data: u64,
    origin: Option<i64>,
    /// Tiden för nästa paket.
    at: Option<i64>,
    /// Något är lämnat ut sedan början eller spolningen.
    begun: bool,
    /// Tiden i slutet av filen.
    end: Option<i64>,
}

impl Link {
    fn new(serial: u32, first: &[u8]) -> Option<Self> {
        let wanted = match first {
            [b'O', b'p', b'u', b's', b'H', b'e', b'a', b'd', ..] => 2,
            [1, b'v', b'o', b'r', b'b', b'i', b's', ..] => 3,
            // Antalet huvuden efter det första. Noll är okänt, men texten finns alltid.
            &[0x7f, b'F', b'L', b'A', b'C', _, _, a, b, ..] => usize::from(u16::from_be_bytes([a, b])).max(1) + 1,
            _ => return None,
        };
        Some(Self {
            serial, wanted, number: None, headers: Vec::new(), kind: None, rate: 48_000, skip: 0, roll: 0, data: 0, origin: None, at: None, begun: false, end: None,
        })
    }

    /// Alla huvuden har kommit.
    fn open(&mut self) -> Result<(Track, Tags), String> {
        let headers = std::mem::take(&mut self.headers);
        let mut tags = Tags::default();
        let (kind, codec, private, audio) = match headers[0][0] {
            b'O' => {
                let layout = opus::Layout::read(&headers[0])?;
                (self.skip, self.roll) = (layout.skip as i64, 3840);
                tags.comments(headers[1].get(8..).unwrap_or(&[]));
                let audio = AudioInfo { rate: 48_000, channels: layout.channels as u32, bits: 0 };
                (Kind::Opus, Codec::Opus, headers[0].clone(), audio)
            }
            1 => {
                tags.comments(headers[1].get(7..).unwrap_or(&[]));
                let mut private = vec![2];
                for header in &headers[..2] {
                    private.extend(std::iter::repeat_n(255, header.len() / 255));
                    private.push((header.len() % 255) as u8);
                }
                headers.iter().for_each(|h| private.extend_from_slice(h));
                let decoder = vorbis::Decoder::new(&private)?;
                let format = decoder.format();
                (self.rate, self.roll) = (format.rate, 8192);
                let audio = AudioInfo { rate: format.rate, channels: format.channels as u32, bits: 0 };
                (Kind::Vorbis(Box::new(decoder), 0), Codec::Vorbis, private, audio)
            }
            _ => {
                let mut private = headers[0].get(9..).unwrap_or(&[]).to_vec();
                let info = private.get(8..).and_then(flac::stream_info).filter(|i| i.rate > 0).ok_or("FLAC i Ogg saknar sitt första huvud")?;
                for block in &headers[1..] {
                    match block.first().map(|b| b & 0x7f) {
                        Some(4) => {
                            tags.comments(block.get(4..).unwrap_or(&[]));
                            private.extend_from_slice(block);
                        }
                        Some(6) => tags.picture(block.get(4..).unwrap_or(&[])),
                        _ => {}
                    }
                }
                self.rate = info.rate;
                (Kind::Flac(info), Codec::Flac, private, describe(info))
            }
        };
        self.kind = Some(kind);
        Ok((Track { audio: Some(audio), default: true, private, ..Track::new(1, codec) }, tags))
    }

    /// Så många prov ger nästa paket.
    fn count(&mut self, packet: &[u8]) -> i64 {
        (match &mut self.kind {
            Some(Kind::Opus) => opus::samples(packet),
            Some(Kind::Vorbis(decoder, before)) => match decoder.block(packet) {
                Some(size) => match std::mem::replace(before, size) {
                    0 => 0,
                    before => (before + size) / 4,
                },
                None => 0,
            },
            Some(Kind::Flac(info)) => flac::header(Some(*info), packet).map_or(0, |h| h.block),
            None => 0,
        }) as i64
    }

    /// Nästa paket hör inte ihop med det förra.
    fn part(&mut self) {
        if let Some(Kind::Vorbis(_, before)) = &mut self.kind {
            *before = 0;
        }
    }

    /// Här börjar det som hörs.
    fn zero(&self) -> i64 {
        self.origin.unwrap_or(0) + self.skip
    }

    fn ticks(&self, time: i64) -> u64 {
        ticks((time - self.zero()).max(0) as u64, self.rate)
    }
}

enum Out {
    Packet(Packet),
    /// Från nästa paket är det en ny ström.
    Begin(Vec<Track>, Option<Arc<Tags>>),
}

pub struct OggDemuxer {
    reel: Reel,
    link: Option<Link>,
    /// Bilden som ljudet hör ihop med.
    picture: Option<Track>,
    /// Paketet som fortsätter på nästa sida.
    partial: Option<Vec<u8>>,
    /// Där den här strömmen börjar i den långa, i 90 kHz.
    base: u64,
    lost: bool,
    /// Läser slutet, för längden.
    tail: bool,
    /// Flera strömmar efter varandra i samma fil: då går det inte att spola.
    chained: bool,
    search: Option<Search>,
    from: i64,
    out: VecDeque<Out>,
    tracks: Vec<Track>,
    tags: Option<Arc<Tags>>,
    error: Option<String>,
}

impl OggDemuxer {
    pub fn new(length: Option<u64>) -> Self {
        Self {
            reel: Reel::new(length),
            link: None,
            picture: None,
            partial: None,
            base: 0,
            lost: false,
            tail: false,
            chained: false,
            search: None,
            from: i64::MIN,
            out: VecDeque::new(),
            tracks: Vec::new(),
            tags: None,
            error: None,
        }
    }

    fn process(&mut self) {
        loop {
            match page(self.reel.data()) {
                Found::More => break,
                Found::Junk(size) => {
                    // Det kan vara början på en sida som inte har kommit än.
                    self.reel.pass(size.max(1) as u64);
                    self.lose();
                }
                Found::Page(page) => {
                    let data = self.reel.take(page.size);
                    self.page(&page, &data);
                }
            }
        }
        self.settle();
    }

    fn lose(&mut self) {
        (self.partial, self.lost) = (None, true);
        if let Some(link) = &mut self.link {
            link.part();
        }
    }

    /// Byter spår när allt före bytet är hämtat.
    fn settle(&mut self) {
        while let Some(Out::Begin(..)) = self.out.front() {
            if let Some(Out::Begin(tracks, tags)) = self.out.pop_front() {
                (self.tracks, self.tags) = (tracks, tags);
            }
        }
    }

    fn page(&mut self, page: &Page, data: &[u8]) {
        if self.tail {
            self.chained |= page.first && self.link.as_ref().is_some_and(|l| l.serial != page.serial);
            if let Some(link) = self.link.as_mut().filter(|l| l.serial == page.serial) {
                link.end = page.time.max(link.end);
            }
            return;
        }
        let first = page.parts.first().map_or(&[][..], |p| &data[p.clone()]);
        if page.first && let Some(track) = theora(first) {
            self.picture = Some(track);
            return;
        }
        if !page.first && self.link.is_none() && let Some(track) = self.picture.take() {
            // Alla strömmar säger till före innehållet, så det finns inget ljud.
            self.out.push_back(Out::Begin(vec![track], None));
            return self.settle();
        }
        if page.first && self.link.as_ref().is_none_or(|l| l.origin.is_some() || l.kind.is_some() && l.serial != page.serial) {
            if let Some(link) = Link::new(page.serial, first) {
                if let Some(old) = &self.link {
                    self.base += old.at.map_or(0, |at| old.ticks(at));
                }
                (self.link, self.partial, self.search, self.from) = (Some(link), None, None, i64::MIN);
            }
        }
        let after = self.reel.at;
        let Some(link) = self.link.as_mut().filter(|l| l.serial == page.serial) else { return };
        if link.number.replace(page.number).is_some_and(|n| n.wrapping_add(1) != page.number) {
            self.lost |= link.kind.is_some();
            self.partial = None;
            link.part();
        }
        // Hela paket på sidan. Det första kan ha börjat tidigare.
        let mut packets: Vec<Vec<u8>> = Vec::new();
        for (n, part) in page.parts.iter().enumerate() {
            let part = &data[part.clone()];
            let begun = self.partial.take();
            let packet = match begun {
                Some(mut packet) if n == 0 && page.continued => {
                    packet.extend_from_slice(part);
                    packet
                }
                // Början är borta.
                _ if n == 0 && page.continued => continue,
                _ => part.to_vec(),
            };
            if n + 1 == page.parts.len() && !page.whole {
                self.partial = Some(packet).filter(|p| p.len() <= MOST_PACKET);
            } else {
                packets.push(packet);
            }
        }
        if let Some(search) = &mut self.search {
            let Some(time) = page.time else { return };
            if let Some(offset) = search.found(after, time as u64) {
                return self.go(offset);
            }
            self.search = None;
            link.at = Some(time);
            return;
        }
        if link.kind.is_none() {
            link.headers.append(&mut packets);
            if link.headers.len() < link.wanted {
                return;
            }
            link.data = after;
            match link.open() {
                Ok((track, tags)) => {
                    let tags = Some(Arc::new(tags)).filter(|t| !t.is_empty());
                    let tracks = [Some(track), self.picture.take()].into_iter().flatten().collect();
                    self.out.push_back(Out::Begin(tracks, tags));
                    self.settle_first();
                }
                Err(error) => {
                    self.error = Some(error);
                    self.link = None;
                }
            }
            return;
        }
        self.sound(page, packets);
    }

    /// Den första strömmens spår ska synas genast, och slutet läsas.
    fn settle_first(&mut self) {
        self.settle();
        let (Some(link), Some(length)) = (&self.link, self.reel.length) else { return };
        if self.base == 0 && link.data < length && !self.chained {
            self.tail = true;
            let tail = if self.tracks.len() > 1 { TAIL_WITH_PICTURE } else { TAIL };
            self.reel.go(length.saturating_sub(tail).max(link.data));
        }
    }

    fn sound(&mut self, page: &Page, packets: Vec<Vec<u8>>) {
        let Some(link) = &mut self.link else { return };
        let counts: Vec<i64> = packets.iter().map(|p| link.count(p)).collect();
        let whole: i64 = counts.iter().sum();
        // Den sista sidan säger var ljudet slutar, de andra var de själva gör det.
        let mut at = match (link.at, page.time) {
            (Some(at), Some(time)) if at + whole == time || page.last && at + whole > time => at,
            (None, Some(time)) if page.last && time < whole => 0,
            (_, Some(time)) => time - whole,
            (at, None) => at.unwrap_or(0),
        };
        if packets.is_empty() {
            return;
        }
        link.origin.get_or_insert(at.max(0));
        let end = page.time.filter(|_| page.last).unwrap_or(i64::MAX);
        let nanos = |samples: i64| (samples.max(0) as u128 * 1_000_000_000 / u128::from(link.rate)) as u64;
        for (data, count) in packets.into_iter().zip(counts) {
            let (start, stop) = (at, at + count);
            at = stop.min(end.max(start));
            if stop < self.from || data.is_empty() {
                continue;
            }
            // Det som ska kastas tas från det första paketet och framåt.
            let trim = if link.begun { 0 } else { (link.zero() - start).max(0) };
            let inside = link.begun && start < link.zero();
            let pts = link.ticks(start + trim);
            link.begun = true;
            self.out.push_back(Out::Packet(Packet {
                track: 1,
                pts: Some(self.base + pts).filter(|_| !inside),
                duration: Some(link.ticks(at).saturating_sub(pts)),
                keyframe: true,
                trim_start: nanos(trim),
                trim_end: nanos(stop - at),
                discontinuity: std::mem::take(&mut self.lost),
                data,
                ..Packet::default()
            }));
        }
        link.at = Some(at);
    }

    /// Fortsätter från en annan plats i samma ström.
    fn go(&mut self, offset: u64) {
        self.reel.go(offset);
        self.lose();
        self.lost = false;
        let Some(link) = &mut self.link else { return };
        (link.number, link.begun, link.at) = (None, false, None);
        if offset == link.data {
            self.search = None;
        }
    }
}

impl Demuxer for OggDemuxer {
    fn push(&mut self, data: &[u8]) {
        self.reel.push(data);
        self.process();
    }

    fn finish(&mut self) {
        self.process();
        if std::mem::take(&mut self.tail) {
            let Some(link) = &self.link else { return };
            self.chained |= link.end.is_none();
            self.go(link.data);
        } else if let Some(offset) = self.search.as_mut().and_then(Search::missed) {
            self.go(offset);
        }
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.settle();
        match self.out.pop_front()? {
            Out::Packet(packet) => Some(packet),
            Out::Begin(..) => None,
        }
    }

    fn tracks(&self) -> &[Track] {
        &self.tracks
    }

    fn discontinuity(&mut self) {
        self.reel.clear();
        self.lose();
    }

    fn duration(&self) -> Option<u64> {
        let link = self.link.as_ref().filter(|l| l.origin.is_some() && !self.chained)?;
        link.end.map(|end| link.ticks(end))
    }

    fn tags(&self) -> Option<&Arc<Tags>> {
        self.tags.as_ref()
    }

    fn error(&self) -> Option<&str> {
        self.error.as_deref()
    }

    fn can_seek(&self) -> bool {
        self.duration().is_some() && !self.tail
    }

    fn seek(&mut self, time: u64, _: Option<u64>) {
        let (Some(link), Some(length)) = (self.link.as_ref().filter(|_| self.can_seek()), self.reel.length) else { return };
        let origin = link.origin.unwrap_or(0);
        self.from = link.zero() + samples(time, link.rate) as i64 - link.roll;
        let goal = self.from.max(origin) as u64;
        let end = link.end.map(|e| e as u64).filter(|e| *e > goal);
        let (search, offset) = Search::new(goal, (link.data, origin as u64), (length, end), link.rate.into());
        self.out.clear();
        self.search = Some(search);
        self.go(offset);
    }

    fn jump(&mut self) -> Option<u64> {
        self.reel.jump.take()
    }
}
