//! AV1 in the player: packets in, pictures to show out.
use crate::video::hold::{Hold, Holding};
use super::{Decoder, Frame, Settings, Shown};
use crate::demux::{ColourInfo, Mastering, Packet};
use crate::video::card::{Av1, Choice, Fault, Hybrid, Out, Route, Whole};
use crate::video::budget::Budget;
use crate::video::vpx::Pace;
use crate::video::{Colour, Kind, Memory, Picture, Pixels, Sampling, VideoFormat, View};
use std::sync::Arc;

enum Core {
    Soft(Box<Decoder>),
    /// On the GPU, with software as the reserve.
    Card(Box<Hybrid<Whole<Av1>>>),
}

pub struct Playback {
    core: Core,
    /// The description of the track.
    private: Vec<u8>,
    pace: Pace,
    /// As for the other formats: the time of the last picture shown,
    /// and of the first one held back since then.
    holding: Holding,
    /// What the file says about the colors.
    described: Option<ColourInfo>,
}

impl Playback {
    /// `private` is the description of the track (av1C) from Matroska or MP4, empty
    /// for a transport stream.
    pub fn new(private: &[u8], threads: usize) -> Self {
        let mut core = Decoder::new(Settings { threads, ..Settings::default() });
        if !private.is_empty() {
            core.configure(private);
        }
        Self { core: Core::Soft(Box::new(core)), private: private.to_vec(), pace: Pace::default(), holding: Holding::default(), described: None }
    }

    /// Decodes on the GPU from here on, if possible.
    pub fn use_card(&mut self, choice: &Choice) {
        let mut card: Hybrid<Whole<Av1>> = Hybrid::new(Default::default());
        card.soft.budget().most = self.budget().most;
        card.use_card(choice);
        card.described = self.described;
        if !self.private.is_empty() {
            card.feed(|front: &mut super::Frontend| front.configure(&self.private));
        }
        self.core = Core::Card(Box::new(card));
    }

    pub fn news(&mut self) -> Option<Route> {
        if let Core::Card(card) = &mut self.core { card.news() } else { None }
    }

    pub fn lost(&self) -> Option<Fault> {
        if let Core::Card(card) = &self.core { card.lost.clone() } else { None }
    }

    pub fn describe(&mut self, colour: Option<ColourInfo>) {
        self.described = colour;
        if let Core::Card(card) = &mut self.core {
            card.described = colour;
        }
    }

    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        match &mut self.core {
            Core::Soft(core) => core.set_waker(waker),
            Core::Card(card) => card.set_waker(waker),
        }
    }

    pub fn budget(&mut self) -> &mut Budget {
        match &mut self.core {
            Core::Soft(core) => &mut core.budget,
            Core::Card(card) => card.soft.budget(),
        }
    }

    pub fn push(&mut self, packet: &Packet) {
        match &mut self.core {
            Core::Soft(core) => {
                if packet.discontinuity {
                    core.discontinuity();
                }
                core.push(&packet.data, packet.pts);
            }
            Core::Card(card) => card.feed(|front| {
                if packet.discontinuity {
                    front.discontinuity();
                }
                front.push(&packet.data, packet.pts);
            }),
        }
    }

    pub fn finish(&mut self) {
        match &mut self.core {
            Core::Soft(core) => core.finish(),
            Core::Card(card) => card.finish(|_| {}),
        }
    }

    pub fn ready(&self) -> bool {
        match &self.core {
            Core::Soft(core) => core.ready(),
            Core::Card(card) => card.ready(),
        }
    }

    pub fn next_picture(&mut self, wait: bool) -> Option<Arc<Picture>> {
        loop {
            let out = match &mut self.core {
                Core::Soft(core) => out(if wait { core.next() } else { core.poll() }?, self.described),
                Core::Card(card) => card.next(wait)?,
            };
            let paced = self.pace.of(out.time);
            if let Core::Card(card) = &mut self.core
                && card.moved()
            {
                self.holding.cut();
            }
            match self.holding.next(out.time, out.broken, out.torn) {
                Hold::Show => {}
                Hold::Wait => continue,
                Hold::Late => {
                    if let Core::Card(card) = &mut self.core
                        && card.give_up()
                    {
                        continue;
                    }
                }
            }
            if let Some(mut picture) = out.picture {
                if out.rate.0 == 0 {
                    picture.format.rate = paced;
                }
                return Some(Arc::new(picture));
            }
        }
    }
}

impl Memory for Frame {
    fn plane(&self, index: usize) -> View<'_> {
        Frame::plane(self, index)
    }
}

/// The colors in the player's units for light and color.
fn colour_info(colour: &super::Colour) -> ColourInfo {
    let silent = (colour.primaries, colour.transfer, colour.matrix, colour.full_range) == (2, 2, 2, false);
    // From 1/65536 to 1/50000, and from 1/256 and 1/16384 to 1/10000.
    let place = |[x, y]: [u16; 2]| {
        let one = |v: u16| ((u32::from(v) * 50_000 + 32_768) >> 16) as u16;
        (one(x), one(y))
    };
    let light = |v: u32, bits: u32| u32::try_from((u64::from(v) * 10_000 + (1 << bits >> 1)) >> bits).unwrap_or(u32::MAX);
    ColourInfo {
        primaries: colour.primaries,
        transfer: colour.transfer,
        matrix: colour.matrix,
        full_range: (!silent).then_some(colour.full_range),
        mastering: colour.mastering_display.map(|m| Mastering {
            primaries: m.primaries.map(place),
            white: place(m.white_point),
            brightest: light(m.luminance_max, 8),
            darkest: light(m.luminance_min, 14),
        }),
        light: colour.content_light.map(|l| (l.max_cll, l.max_fall)),
    }
}

/// What is the same whoever decoded the picture.
struct Look<'a> {
    size: (usize, usize),
    render: (usize, usize),
    sampling: Sampling,
    depth: u8,
    colour: &'a super::Colour,
    rate: Option<(u32, u32)>,
    key: bool,
    pts: Option<u64>,
    broken: bool,
}

impl Look<'_> {
    /// The frame rate is (0, 1) when the stream does not state it.
    fn out(&self, pixels: Option<Pixels>, file: Option<ColourInfo>) -> Out {
        let ((width, height), render) = (self.size, self.render);
        let aspect = if render == self.size || render.0 == 0 || render.1 == 0 { (0, 0) } else { (render.0 as u32, render.1 as u32) };
        let place = if self.colour.chroma_position == 2 { 2 } else { 0 };
        let colour = Colour::new(colour_info(self.colour).or(file), place);
        let rate = self.rate.unwrap_or((0, 1));
        let format = VideoFormat { width, height, aspect, rate, progressive: true, sampling: self.sampling, depth: (self.depth, self.depth), colour };
        let picture = pixels.map(|pixels| Picture {
            format,
            kind: if self.key { Kind::I } else { Kind::P },
            pts: self.pts,
            progressive: true,
            top_first: false,
            repeat_first: false,
            damaged: self.broken,
            pixels,
            dolby: None,
        });
        Out { time: self.pts, rate, picture, broken: self.broken, torn: false, field: None }
    }
}

fn sampling(monochrome: bool, subsampling: (u8, u8)) -> Sampling {
    match subsampling {
        _ if monochrome => Sampling::Mono,
        (0, 0) => Sampling::C444,
        (1, 0) => Sampling::C422,
        _ => Sampling::C420,
    }
}

/// A picture from the software.
pub(crate) fn out(frame: Frame, file: Option<ColourInfo>) -> Out {
    let look = Look {
        size: (frame.width, frame.height),
        render: frame.render,
        sampling: sampling(frame.monochrome, frame.subsampling),
        depth: frame.bit_depth,
        colour: &frame.colour.clone(),
        rate: frame.rate,
        key: frame.key,
        pts: frame.pts,
        broken: frame.damaged,
    };
    look.out(Some(Pixels::Memory { owner: Arc::new(frame), at: (0, 0) }), file)
}

/// A picture from the GPU.
pub(crate) fn shown(shown: &Shown, pixels: Option<Pixels>, broken: bool, file: Option<ColourInfo>) -> Out {
    let (h, seq) = (&shown.header, &shown.header.seq);
    let look = Look {
        size: (h.upscaled_width, h.frame_height),
        render: (h.render_width, h.render_height),
        sampling: sampling(seq.mono_chrome, (seq.subsampling_x, seq.subsampling_y)),
        depth: seq.bit_depth,
        colour: &shown.colour,
        rate: seq.rate(),
        key: h.frame_type == super::consts::KEY_FRAME,
        pts: shown.pts,
        broken: broken || shown.broken,
    };
    look.out(pixels, file)
}

#[cfg(test)]
mod tests {
    use super::super::{ContentLight, MasteringDisplay};
    use super::*;

    #[test]
    fn ljuset_far_spelarens_matt() {
        let display = MasteringDisplay {
            primaries: [[44564, 20972], [17367, 45220], [9830, 3932]],
            white_point: [20493, 21561],
            luminance_max: 1000 << 8,
            luminance_min: 82,
        };
        let light = ContentLight { max_cll: 1000, max_fall: 400 };
        let strom = super::super::Colour { mastering_display: Some(display), content_light: Some(light), transfer: 16, ..Default::default() };
        let info = colour_info(&strom);
        let right = Mastering { primaries: [(34000, 16000), (13250, 34500), (7500, 3000)], white: (15635, 16450), brightest: 10_000_000, darkest: 50 };
        assert_eq!((info.mastering, info.light), (Some(right), Some((1000, 400))));
        assert_eq!(colour_info(&super::super::Colour::default()).full_range, None, "filen får avgöra");
    }
}
