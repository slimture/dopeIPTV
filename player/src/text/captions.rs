//! Dold textning ur bilden: väljer ut en av de många som ligger blandade, och tar
//! den gamla sorten när den digitala saknas, eller tvärtom.
use super::cea608::{self, Channel, Field, Pair};
use super::cea708::{Packets, Service, speaks};
use super::{Content, Cue, Event, SECOND, Text};
use crate::demux::{PageKind, TextPage};

/// Så länge syns en text på rad 21 när inget mer kommer i kanalen.
const LINE_LIMIT: i64 = 16 * SECOND;
/// Den digitala har ingen gräns i standarden, men sändningen kan ha tappat slutet.
const DIGITAL_LIMIT: i64 = 30 * SECOND;
/// Så länge ska den valda ha varit tyst innan den andra sorten får ta över.
const SILENT: i64 = 60 * SECOND;

/// Rad 21 går i två fält med två kanaler var, från 1 till 4.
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

/// Det en av sorterna har att visa.
#[derive(Default)]
struct Voice {
    text: Option<Text>,
    /// När det senast kom något alls, och när något senast syntes.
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

/// Avkodaren för ett spår med dold textning.
pub struct Captions {
    analog: Option<Analog>,
    digital: Option<Digital>,
    voices: [Voice; 2],
    /// Den digitala är vald, och den gamla bara i reserv.
    first: usize,
    /// Det som är sagt till tidslinjen, och hur länge det gäller.
    told: Option<(Text, i64)>,
    last: Option<i64>,
}

impl Captions {
    /// `page` är en av `all`.
    pub fn new(all: &[TextPage], page: &TextPage) -> Option<Self> {
        let PageKind::Caption { digital, number } = page.kind else { return None };
        // Så här hör de ihop i sändningar: huvudspråket först, och sedan det andra.
        let other = match (digital, number) {
            (_, 1) => Some(1),
            (true, 2) => Some(3),
            (false, 3) => Some(2),
            _ => None,
        };
        // Säger sändningen att de är på olika språk hör de inte ihop.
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

    /// `data` är tre bytes i taget, som `demux::captions` ger dem.
    pub fn decode(&mut self, data: &[u8], time: i64, lost: bool) -> Vec<Event> {
        let mut out = Vec::new();
        if lost || self.last.is_some_and(|last| time < last) {
            self.analog.iter_mut().for_each(|a| a.field.lost());
            self.digital.iter_mut().for_each(|d| d.packets.lost());
        }
        // En paus kan ha tagit slut sedan sist. Har klockan hoppat är den också slut.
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
            // Tiderna från den förra klockan ligger framåt, och skulle hålla kvar texten.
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

    /// Glömmer det som sändningen inte har sagt något om på länge.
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
                // Samma text gäller längre när kanalen lever, men det sägs bara ibland.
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

/// Lyssnar efter vilka textningar som finns i en ström som inte berättar det.
#[derive(Default)]
pub struct Finder {
    fields: [Field; 2],
    /// CC1 till CC4: har någon börjat med textning?
    begun: [bool; 4],
    packets: Packets,
    /// Vilka tjänster som har beskrivit ett fönster, en bit för varje.
    opened: u64,
    found: Vec<PageKind>,
}

impl Finder {
    pub fn lost(&mut self) {
        self.fields.iter_mut().for_each(Field::lost);
        self.packets.lost();
    }

    /// Ger de som inte har synts förut.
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
