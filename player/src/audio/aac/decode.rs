//! From a frame to audio: the elements, the coupling between them and the speakers.
use super::channel::{Broken, Channel, Grid, Info, Pairing, ZERO, unpair};
use super::config::{self, Config, Kind, Layout, Speaker, read_layout};
use super::filterbank::{Filterbank, Sequence};
use super::huffman::{Bits, books};
use super::notes::Notes;
use super::sbr::Sbr;
use super::tables;
use super::{FRAME_SAMPLES, Format, Unsupported};
use std::collections::HashMap;

/// A real frame has no more elements than this.
const MAX_ELEMENTS: usize = 64;

/// Audio to be added to other elements.
struct Coupling {
    independent: bool,
    after_tns: bool,
    /// (pair, number, list for left, list for right)
    targets: Vec<(bool, u8, [Option<usize>; 2])>,
    gains: Vec<Box<Grid<f32>>>,
}

struct Element {
    pair: bool,
    tag: u8,
    /// Which place in the layout. Missing for couplings and for what is left over.
    place: Option<usize>,
    channels: Vec<Channel>,
    pairing: Option<Pairing>,
    coupling: Option<Coupling>,
    /// What is stated about the high frequencies, and whether it has a checksum.
    sbr: Option<(Vec<u8>, bool)>,
}

pub struct Core {
    config: Config,
    rate_index: usize,
    /// One filterbank for each channel, in the same order as the layout.
    banks: Vec<Vec<Filterbank>>,
    coupled: HashMap<u8, Filterbank>,
    /// Where each channel in the layout goes among the interleaved ones.
    order: Vec<Vec<usize>>,
    /// One for each place in the layout, when the stream is HE-AAC.
    sbr: Vec<Sbr>,
    /// How many times more values SBR gives. Zero when it is not used.
    growth: usize,
    /// Frames in a row that look like they have SBR, before we trust it.
    hints: usize,
    /// The same for PS, which turns a single channel into two.
    stereo_hints: usize,
    stereo: bool,
    played: bool,
    seed: u32,
    pub notes: Notes,
    pub compression: bool,
}

/// Where each channel goes when the speakers are in order.
fn output_order(layout: &Layout) -> (Vec<Speaker>, Vec<Vec<usize>>) {
    let mut speakers: Vec<Speaker> = layout.iter().flat_map(|p| p.speakers.clone()).collect();
    speakers.sort_unstable();
    let order = layout
        .iter()
        .map(|p| p.speakers.iter().map(|s| speakers.binary_search(s).unwrap()).collect())
        .collect();
    // A single channel is just the audio, not a speaker in the center.
    (speakers, order)
}

impl Core {
    pub fn new(config: Config) -> Self {
        let rate_index = tables::rate_index(config.rate);
        let growth = match config.sbr {
            config::Sbr::Rate(out) => (out / config.rate) as usize,
            _ => 0,
        };
        let mut core = Self {
            config,
            rate_index,
            banks: Vec::new(),
            coupled: HashMap::new(),
            order: Vec::new(),
            sbr: Vec::new(),
            growth,
            hints: 0,
            stereo_hints: 0,
            stereo: false,
            played: false,
            seed: 1,
            notes: Notes::default(),
            compression: false,
        };
        core.stereo = core.config.ps && core.alone();
        core.reset();
        core
    }

    pub fn config(&self) -> &Config {
        &self.config
    }

    /// Forget the audio, but not what kind of stream it is.
    pub fn reset(&mut self) {
        self.coupled.clear();
        self.banks.clear();
        self.order.clear();
        self.sbr.clear();
        if let Some(layout) = &self.config.layout {
            self.banks = layout.iter().map(|p| vec![Filterbank::new(); p.speakers.len()]).collect();
            self.order = output_order(layout).1;
        }
        self.start_sbr();
    }

    fn start_sbr(&mut self) {
        if let Some(layout) = self.config.layout.as_ref().filter(|_| self.growth > 0) {
            let new = |p: &config::Place| Sbr::new(2 * self.config.rate, p.speakers.len(), 32 * self.growth);
            self.sbr = layout.iter().map(new).collect();
        }
    }

    /// The stream does not have to say that it is HE-AAC, it shows in the content.
    /// A bit error must not change the rate of a stream that is already playing.
    fn notice_sbr(&mut self, elements: &[Element]) {
        let real = |e: &Element| {
            let mut sbr = Sbr::new(2 * self.config.rate, e.channels.len(), 64);
            e.sbr.as_ref().is_some_and(|(data, checksum)| sbr.read(data, *checksum).is_ok())
        };
        self.hints = if elements.iter().any(real) { self.hints + 1 } else { 0 };
        if self.hints > usize::from(self.played) {
            self.growth = 2;
            self.start_sbr();
        }
    }

    fn notice_ps(&mut self) {
        let there = self.alone() && self.sbr.first().is_some_and(Sbr::has_stereo);
        self.stereo_hints = if there { self.stereo_hints + 1 } else { 0 };
        self.stereo |= self.stereo_hints > usize::from(self.played);
    }

    /// Is it a single channel, which PS can make stereo from?
    fn alone(&self) -> bool {
        self.config.layout.as_ref().is_some_and(|l| l.len() == 1 && l[0].kind == Kind::Single)
    }

    pub fn speakers(&self) -> Vec<Speaker> {
        if self.stereo {
            return vec![Speaker::FrontLeft, Speaker::FrontRight];
        }
        self.config.layout.as_ref().map(|l| output_order(l).0).unwrap_or_default()
    }

    /// One frame. Broken frames give silence of the right length, so that the pace is kept.
    /// `None` before the number of channels is known.
    pub fn frame(&mut self, bits: &mut Bits, damaged: &mut u64) -> Result<Option<(Format, Vec<f32>)>, Unsupported> {
        self.notes.next();
        let elements = match self.read(bits)? {
            Ok(elements) => elements,
            Err(Broken) => {
                *damaged += 1;
                Vec::new()
            }
        };
        Ok(self.render(elements, damaged))
    }

    /// See `Decoder::dynamics`. With SBR the bands only reach half of the audio, so then
    /// everything is done afterwards.
    pub fn dynamics(&self) -> f32 {
        if self.compression { self.notes.whole(self.growth == 0) } else { 0.0 }
    }

    pub fn silence(&mut self) -> Option<(Format, Vec<f32>)> {
        self.render(Vec::new(), &mut 0)
    }

    fn read(&mut self, bits: &mut Bits) -> Result<Result<Vec<Element>, Broken>, Unsupported> {
        let start = bits.position();
        let mut elements: Vec<Element> = Vec::new();
        loop {
            let id = bits.take(3);
            if bits.overrun() || elements.len() > MAX_ELEMENTS {
                return Ok(Err(Broken));
            }
            let result = match id {
                0..=3 => self.read_element(bits, id, &elements).map(|e| elements.push(e)),
                4 => {
                    bits.skip(4);
                    let align = bits.flag();
                    let mut size = bits.take(8) as usize;
                    if size == 255 {
                        size += bits.take(8) as usize;
                    }
                    if align {
                        bits.align(start);
                    }
                    let data = bits.copy(8 * size);
                    self.notes.read_data(&data);
                    Ok(())
                }
                5 => match read_layout(bits, start) {
                    Err(Broken) => Err(Broken),
                    // If it is in the header too, the header applies.
                    Ok(_) if self.config.layout.as_ref().is_some_and(|l| l.iter().all(|p| p.tag.is_none())) => Ok(()),
                    Ok(None) => return Err(Unsupported::Channels),
                    Ok(layout) => {
                        if self.config.layout != layout && elements.is_empty() {
                            self.config.layout = layout;
                            self.reset();
                        }
                        Ok(())
                    }
                },
                6 => {
                    let mut size = bits.take(4) as usize;
                    if size == 15 {
                        size = 14 + bits.take(8) as usize;
                    }
                    self.read_fill(bits, 8 * size, elements.last_mut());
                    Ok(())
                }
                _ => {
                    bits.align(start);
                    let used = elements.iter().any(|e| e.place.is_some());
                    // A frame without any of the promised elements is broken.
                    return Ok(if bits.overrun() || !used { Err(Broken) } else { Ok(elements) });
                }
            };
            if result.is_err() {
                return Ok(Err(Broken));
            }
        }
    }

    /// Padding, which can also be SBR for the element before.
    fn read_fill(&mut self, bits: &mut Bits, size: usize, element: Option<&mut Element>) {
        let kind = if size > 4 { bits.clone().take(4) } else { 0 };
        let known = self.config.sbr != config::Sbr::Absent && self.config.rate <= 48_000;
        if let (13 | 14, true, Some(element)) = (kind, known, element) {
            bits.skip(4);
            element.sbr = Some((bits.copy(size - 4), kind == 14));
        } else if kind == 11 {
            let data = bits.copy(size);
            let mut inner = Bits::new(&data);
            inner.skip(4);
            self.notes.read_range(&mut inner);
        } else {
            bits.skip(size);
        }
    }

    fn read_element(&self, bits: &mut Bits, id: u32, before: &[Element]) -> Result<Element, Broken> {
        let tag = bits.take(4) as u8;
        let kind = [Kind::Single, Kind::Pair, Kind::Single, Kind::Lfe][id as usize];
        let taken = |at: usize| before.iter().any(|e| e.place == Some(at));
        let place = self.config.layout.as_ref().filter(|_| id != 2).and_then(|layout| {
            layout
                .iter()
                .enumerate()
                .position(|(at, p)| p.kind == kind && p.tag.is_none_or(|t| t == tag) && !taken(at))
        });
        let mut element = Element { pair: id == 1, tag, place, channels: Vec::new(), pairing: None, coupling: None, sbr: None };
        match id {
            1 => {
                let mut info = None;
                if bits.flag() {
                    let shared = Info::read(bits, self.rate_index)?;
                    let mode = bits.take(2);
                    if mode == 3 {
                        return Err(Broken);
                    }
                    let mut pairing = Pairing { used: [[mode == 2; _]; 8], all: mode == 2 };
                    if mode == 1 {
                        for (g, b) in shared.cells() {
                            pairing.used[g][b] = bits.flag();
                        }
                    }
                    element.pairing = Some(pairing);
                    info = Some(shared);
                }
                element.channels.push(Channel::read(bits, self.rate_index, info.clone())?);
                element.channels.push(Channel::read(bits, self.rate_index, info)?);
            }
            2 => {
                let (coupling, channel) = self.read_coupling(bits)?;
                element.coupling = Some(coupling);
                element.channels.push(channel);
            }
            _ => element.channels.push(Channel::read(bits, self.rate_index, None)?),
        }
        Ok(element)
    }

    fn read_coupling(&self, bits: &mut Bits) -> Result<(Coupling, Channel), Broken> {
        let independent = bits.flag();
        let count = bits.take(3) + 1;
        let mut lists = 0;
        let mut next = || {
            lists += 1;
            Some(lists - 1)
        };
        let mut targets = Vec::new();
        for _ in 0..count {
            let pair = bits.flag();
            let tag = bits.take(4) as u8;
            let sides = if pair { (bits.flag(), bits.flag()) } else { (true, false) };
            let sides = match sides {
                (false, false) => {
                    let both = next();
                    [both, both]
                }
                (left, right) => [if left { next() } else { None }, if right { next() } else { None }],
            };
            targets.push((pair, tag, sides));
        }
        let after_tns = bits.flag();
        let signed = bits.flag();
        let step = [0.125, 0.25, 0.5, 1.0][bits.take(2) as usize];
        let channel = Channel::read(bits, self.rate_index, None)?;
        let mut gains = vec![Box::new([[1.0; _]; 8])];
        let book = &books().factors;
        for _ in 1..lists {
            let mut list: Box<Grid<f32>> = Box::new([[0.0; _]; 8]);
            let common = independent || bits.flag();
            let mut value = if common { book.read(bits) as i32 - 60 } else { 0 };
            for (g, b) in channel.info.cells() {
                if !common {
                    if channel.books[g][b] == ZERO {
                        continue;
                    }
                    value += book.read(bits) as i32 - 60;
                }
                let (sign, size) = if signed { (1 - 2 * (value & 1), value >> 1) } else { (1, value) };
                list[g][b] = sign as f32 * (-step * size as f32).clamp(-60.0, 60.0).exp2();
            }
            if common {
                // The whole channel, including bands that are not sent.
                let (sign, size) = if signed { (1 - 2 * (value & 1), value >> 1) } else { (1, value) };
                list.iter_mut().for_each(|r| r.fill(sign as f32 * (-step * size as f32).clamp(-60.0, 60.0).exp2()));
            }
            gains.push(list);
        }
        if bits.overrun() { Err(Broken) } else { Ok((Coupling { independent, after_tns, targets, gains }, channel)) }
    }

    fn render(&mut self, mut elements: Vec<Element>, damaged: &mut u64) -> Option<(Format, Vec<f32>)> {
        if self.growth == 0 {
            self.notice_sbr(&elements);
        }
        self.config.layout.as_ref()?;
        for (at, sbr) in self.sbr.iter_mut().enumerate() {
            let sent = elements.iter_mut().find(|e| e.place == Some(at)).and_then(|e| e.sbr.take());
            if sent.is_some_and(|(data, checksum)| sbr.read(&data, checksum).is_err()) {
                *damaged += 1;
            }
        }
        if !self.stereo {
            self.notice_ps();
        }
        self.played |= !elements.is_empty();
        let total = self.speakers().len();
        for element in &mut elements {
            for channel in &mut element.channels {
                channel.add_noise(&mut self.seed);
            }
            if let Some(pairing) = &element.pairing {
                let [left, right] = &mut element.channels[..] else { unreachable!() };
                unpair(left, right, pairing);
            }
            if element.coupling.is_some() {
                element.channels[0].shape_noise();
            }
        }
        let (couplings, mut elements): (Vec<_>, Vec<_>) = elements.into_iter().partition(|e| e.coupling.is_some());
        couple(&couplings, &mut elements, false);
        elements.iter_mut().flat_map(|e| &mut e.channels).for_each(Channel::shape_noise);
        couple(&couplings, &mut elements, true);

        if self.compression && self.growth == 0 {
            let channels = elements.iter_mut().filter(|e| e.place.is_some()).flat_map(|e| &mut e.channels);
            channels.enumerate().for_each(|(number, channel)| self.notes.shape(number, channel));
        }

        let mut extra = Vec::new();
        for element in couplings {
            let coupling = element.coupling.unwrap();
            if coupling.independent {
                let bank = self.coupled.entry(element.tag).or_insert_with(Filterbank::new);
                let mut pcm = vec![0.0; FRAME_SAMPLES];
                let [mut channel] = <[Channel; 1]>::try_from(element.channels).ok().unwrap();
                bank.run(&mut channel.spectrum, channel.info.sequence, channel.info.shape, &mut pcm);
                extra.push((coupling, pcm));
            }
        }

        let growth = self.growth.max(1);
        let mut out = vec![0.0; FRAME_SAMPLES * growth * total];
        let both = [vec![0, 1]];
        let order = if self.stereo { &both[..] } else { &self.order };
        for (at, (banks, order)) in self.banks.iter_mut().zip(order).enumerate() {
            let mut element = elements.iter_mut().find(|e| e.place == Some(at));
            let mut sound = vec![vec![0.0; FRAME_SAMPLES]; banks.len()];
            for (side, (bank, pcm)) in banks.iter_mut().zip(&mut sound).enumerate() {
                let Some(element) = &mut element else {
                    bank.run(&mut [0.0; FRAME_SAMPLES], Sequence::Long, 0, pcm);
                    continue;
                };
                let channel = &mut element.channels[side];
                bank.run(&mut channel.spectrum, channel.info.sequence, channel.info.shape, pcm);
                for (coupling, extra) in &extra {
                    for (_, _, lists) in coupling.targets.iter().filter(|t| (t.0, t.1) == (element.pair, element.tag)) {
                        if let Some(list) = lists[side] {
                            let gain = coupling.gains[list][0][0];
                            pcm.iter_mut().zip(extra).for_each(|(p, s)| *p += gain * s);
                        }
                    }
                }
            }
            if let Some(sbr) = self.sbr.get_mut(at) {
                let count = if self.stereo { 2 } else { sound.len() };
                let mut grown = vec![vec![0.0; FRAME_SAMPLES * growth]; count];
                sbr.run(&sound, &mut grown);
                sound = grown;
            }
            for (pcm, &target) in sound.iter().zip(order) {
                for (out, value) in out[target..].iter_mut().step_by(total).zip(pcm) {
                    *out = *value;
                }
            }
        }
        Some((Format { rate: self.config.rate * growth as u32, channels: total }, out))
    }
}

/// Adds the dependent couplings, before or after TNS.
fn couple(couplings: &[Element], elements: &mut [Element], after_tns: bool) {
    for source in couplings {
        let coupling = source.coupling.as_ref().unwrap();
        if coupling.independent || coupling.after_tns != after_tns {
            continue;
        }
        let from = &source.channels[0];
        for (pair, tag, lists) in &coupling.targets {
            let Some(target) = elements.iter_mut().find(|e| (e.pair, e.tag) == (*pair, *tag)) else { continue };
            for (channel, list) in target.channels.iter_mut().zip(lists) {
                let Some(list) = list else { continue };
                for (g, b) in from.info.cells().filter(|&(g, b)| from.books[g][b] != ZERO) {
                    for range in from.info.ranges(g, b) {
                        let gain = coupling.gains[*list][g][b];
                        for (to, from) in channel.spectrum[range.clone()].iter_mut().zip(&from.spectrum[range]) {
                            *to += gain * from;
                        }
                    }
                }
            }
        }
    }
}
