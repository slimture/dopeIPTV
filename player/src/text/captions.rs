//! Closed captions from the picture: picks one of the many that are interleaved, and takes
//! the old kind when the digital one is missing, or the other way around.
use super::cea608::{self, Channel, Field, Pair};
use super::cea708::{Packets, Service, speaks};
use super::{Content, Cue, Event, SECOND, Text};
use crate::demux::{PageKind, TextPage};

/// How long a text on line 21 is shown when nothing more comes in the channel.
const LINE_LIMIT: i64 = 16 * SECOND;
/// The digital one has no limit in the standard, but the broadcast may have lost the end.
const DIGITAL_LIMIT: i64 = 30 * SECOND;
/// How long the chosen one must have been silent before the other kind may take over.
const SILENT: i64 = 60 * SECOND;

/// Line 21 is sent in two fields with two channels each, from 1 to 4.
fn number(second: bool, channel: usize) -> u8 {
    1 + 2 * u8::from(second) + channel as u8
}

struct Analog {
    number: u8,
    field: Field,
    channel: Channel,
}

struct Digital {
    number: u8,
    packets: Packets,
    service: Service,
}

/// What one of the kinds has to show.
#[derive(Default)]
struct Voice {
    text: Option<Text>,
    /// When anything at all last came, and when something was last shown.
    heard: Option<i64>,
    shown: Option<i64>,
}

impl Voice {
    fn says(&mut self, text: Option<Text>, time: i64) {
        if text.is_some() {
            self.shown = Some(time);
        }
        self.text = text;
    }
}

/// The decoder for a track with closed captions.
pub struct Captions {
    analog: Option<Analog>,
    digital: Option<Digital>,
    voices: [Voice; 2],
    /// The digital one is chosen, and the old one is only a reserve.
    first: usize,
    /// What the timeline has been told, and how long it applies.
    told: Option<(Text, i64)>,
    last: Option<i64>,
}

impl Captions {
    /// `page` is one of `all`.
    pub fn new(all: &[TextPage], page: &TextPage) -> Option<Self> {
        let PageKind::Caption { digital, number } = page.kind else { return None };
        // This is how they belong together in broadcasts: the main language first, and then the other.
        let other = match (digital, number) {
            (_, 1) => Some(1),
            (true, 2) => Some(3),
            (false, 3) => Some(2),
            _ => None,
        };
        // If the broadcast says that they are in different languages they do not belong together.
        let language = |digital, number| {
            let found = all.iter().find(|p| p.kind == PageKind::Caption { digital, number });
            found.and_then(|p| p.language.as_deref())
        };
        let other = other.filter(|&other| page.language.as_deref().zip(language(!digital, other)).is_none_or(|(a, b)| a == b));
        let (line, service) = if digital { (other, Some(number)) } else { (Some(number), other) };
        Some(Self {
            analog: line.map(|number| Analog { number, field: Field::default(), channel: Channel::default() }),
            digital: service.map(|number| Digital { number, packets: Packets::default(), service: Service::default() }),
            voices: Default::default(),
            first: usize::from(digital),
            told: None,
            last: None,
        })
    }

    pub fn reset(&mut self) {
        if let Some(a) = &mut self.analog {
            (a.field, a.channel) = Default::default();
        }
        if let Some(d) = &mut self.digital {
            (d.packets, d.service) = Default::default();
        }
        (self.voices, self.told, self.last) = Default::default();
    }

    /// `data` is three bytes at a time, as `demux::captions` gives them.
    pub fn decode(&mut self, data: &[u8], time: i64, lost: bool) -> Vec<Event> {
        let mut out = Vec::new();
        if lost || self.last.is_some_and(|last| time < last) {
            self.analog.iter_mut().for_each(|a| a.field.lost());
            self.digital.iter_mut().for_each(|d| d.packets.lost());
        }
        // A pause may have ended since last time. If the clock has jumped it is over too.
        let back = self.last.is_some_and(|last| time < last - SECOND);
        while let Some(d) = &mut self.digital
            && let Some(until) = d.service.until().filter(|&u| u <= time || back)
        {
            let at = until.min(time);
            if d.service.go_on(at) {
                self.voices[1].says(d.service.text(), at);
                self.tell(at, &mut out);
            }
        }
        if back {
            // The times from the previous clock are ahead, and would keep the text on screen.
            for voice in &mut self.voices {
                voice.heard = voice.heard.map(|h| h.min(time));
                voice.shown = voice.shown.map(|s| s.min(time));
            }
            self.told = None;
        }
        self.last = Some(time);
        self.expire(time);
        let mut changed = [false; 2];
        for bytes in data.chunks_exact(3) {
            let second = bytes[0] == 1;
            if bytes[0] < 2 {
                let Some(a) = self.analog.as_mut().filter(|a| second == (a.number > 2)) else { continue };
                if let Some((channel, pair)) = a.field.take(second, bytes[1], bytes[2])
                    && number(second, channel) == a.number
                {
                    self.voices[0].heard = Some(time);
                    changed[0] |= a.channel.take(pair);
                }
            } else if let Some(Digital { number, packets, service }) = &mut self.digital {
                packets.take(bytes[0] == 3, [bytes[1], bytes[2]], |block| {
                    if block.service == *number {
                        self.voices[1].heard = Some(time);
                        changed[1] |= service.take(&block, time);
                    }
                });
            }
        }
        if let Some(a) = self.analog.as_ref().filter(|_| changed[0]) {
            self.voices[0].says(a.channel.text(), time);
        }
        if let Some(d) = self.digital.as_ref().filter(|_| changed[1]) {
            self.voices[1].says(d.service.text(), time);
        }
        self.tell(time, &mut out);
        out
    }

    /// Forgets what the broadcast has said nothing about for a long time.
    fn expire(&mut self, time: i64) {
        let old = |v: &Voice, limit: i64| v.heard.is_some_and(|h| time.saturating_sub(h) > limit);
        if let Some(a) = self.analog.as_mut().filter(|_| old(&self.voices[0], LINE_LIMIT)) {
            a.channel = Channel::default();
            (self.voices[0].text, self.voices[0].heard) = (None, None);
        }
        if let Some(d) = self.digital.as_mut().filter(|_| old(&self.voices[1], DIGITAL_LIMIT)) {
            d.service = Service::default();
            (self.voices[1].text, self.voices[1].heard) = (None, None);
        }
    }

    fn tell(&mut self, time: i64, out: &mut Vec<Event>) {
        let lately = |v: &Voice| v.shown.is_some_and(|s| (time - s).abs() < SILENT);
        let [chosen, other] = [self.first, 1 - self.first].map(|n| lately(&self.voices[n]));
        let which = if chosen || !other { self.first } else { 1 - self.first };
        let limit = [LINE_LIMIT, DIGITAL_LIMIT][which];
        let voice = &self.voices[which];
        match (&voice.text, &mut self.told) {
            (None, None) => {}
            (None, told) => {
                *told = None;
                out.push(Event::Clear(time));
            }
            (Some(text), told) => {
                let least = voice.heard.unwrap_or(time).saturating_add(limit);
                // The same text applies longer when the channel is alive, but that is said only now and then.
                if told.as_ref().is_some_and(|(old, until)| old == text && *until >= least) {
                    return;
                }
                let end = least.saturating_add(limit / 4);
                *told = Some((text.clone(), end));
                out.push(Event::Page(Cue { start: time, end: Some(end), content: Content::Text(text.clone()) }));
            }
        }
    }
}

/// Listens for which captions exist in a stream that does not tell.
#[derive(Default)]
pub struct Finder {
    fields: [Field; 2],
    /// CC1 to CC4: has any of them begun with captions?
    begun: [bool; 4],
    packets: Packets,
    /// Which services have described a window, one bit for each.
    opened: u64,
    found: Vec<PageKind>,
}

impl Finder {
    pub fn lost(&mut self) {
        self.fields.iter_mut().for_each(Field::lost);
        self.packets.lost();
    }

    /// Gives the ones that have not been seen before.
    pub fn look(&mut self, data: &[u8]) -> Vec<PageKind> {
        let mut new = Vec::new();
        let mut add = |kind: PageKind| {
            if !self.found.contains(&kind) {
                self.found.push(kind);
                new.push(kind);
            }
        };
        for bytes in data.chunks_exact(3) {
            let second = bytes[0] == 1;
            if bytes[0] > 1 {
                self.packets.take(bytes[0] == 3, [bytes[1], bytes[2]], |block| {
                    let bit = 1u64 << (block.service & 63);
                    let mut opened = self.opened & bit != 0;
                    if speaks(block.data, &mut opened) {
                        add(PageKind::Caption { digital: true, number: block.service });
                    }
                    self.opened |= if opened { bit } else { 0 };
                });
            } else if let Some((channel, pair)) = self.fields[usize::from(second)].take(second, bytes[1], bytes[2]) {
                let number = number(second, channel);
                let begun = &mut self.begun[usize::from(number) - 1];
                *begun = cea608::begins(pair).unwrap_or(*begun);
                if *begun && matches!(pair, Pair::Letters(a, b) if a > 0x20 || b > 0x20) {
                    add(PageKind::Caption { digital: false, number });
                }
            }
        }
        new
    }
}
