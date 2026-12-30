//! VP8 and VP9 in the player: packets in, pictures to show out.
use crate::video::hold::{Hold, Holding};
use super::card::{Choice, Fault, Hybrid, Route, Vp9, Whole};
use super::budget::Budget;
use super::{Picture, vp8, vp9};
use crate::demux::{ColourInfo, Packet};
use std::sync::Arc;

enum Core {
    Vp8(vp8::Decoder),
    Vp9(vp9::Decoder),
    /// VP9 on the GPU, with software as the fallback.
    Card(Box<Hybrid<Whole<Vp9>>>),
}

macro_rules! both {
    ($core:expr, $d:ident => $what:expr, $card:ident => $other:expr) => {
        match $core {
            Core::Vp8($d) => $what,
            Core::Vp9($d) => $what,
            Core::Card($card) => $other,
        }
    };
}

pub struct Playback {
    core: Core,
    pace: Pace,
    /// As for H.264: the time of the latest picture that was shown, and of the
    /// first one held back since then.
    holding: Holding,
}

impl Playback {
    pub fn vp8(threads: usize) -> Self {
        Self::new(Core::Vp8(vp8::Decoder::new()), threads)
    }

    pub fn vp9(threads: usize) -> Self {
        Self::new(Core::Vp9(vp9::Decoder::new()), threads)
    }

    fn new(mut core: Core, threads: usize) -> Self {
        both!(&mut core, d => d.set_threads(threads), _c => {});
        Self { core, pace: Pace::default(), holding: Holding::default() }
    }

    /// Decodes VP9 on the GPU from here on, if possible. VP8 never goes there.
    pub fn use_card(&mut self, choice: &Choice) -> bool {
        let vp9 = matches!(self.core, Core::Vp9(_));
        if vp9 {
            let mut card: Hybrid<Whole<Vp9>> = Hybrid::new(Default::default());
            card.soft.budget().most = self.budget().most;
            card.use_card(choice);
            self.core = Core::Card(Box::new(card));
        }
        vp9
    }

    pub fn news(&mut self) -> Option<Route> {
        if let Core::Card(card) = &mut self.core { card.news() } else { None }
    }

    pub fn lost(&self) -> Option<Fault> {
        if let Core::Card(card) = &self.core { card.lost.clone() } else { None }
    }

    pub fn describe(&mut self, colour: Option<ColourInfo>) {
        both!(&mut self.core, d => d.described = colour, c => c.described = colour);
    }

    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        both!(&mut self.core, d => d.set_waker(waker), c => c.set_waker(waker));
    }

    pub fn budget(&mut self) -> &mut Budget {
        both!(&mut self.core, d => &mut d.budget, c => c.soft.budget())
    }

    pub fn push(&mut self, packet: &Packet) {
        both!(&mut self.core, d => {
            if packet.discontinuity {
                d.discontinuity();
            }
            d.push(&packet.data, packet.pts);
        }, c => c.feed(|front| {
            if packet.discontinuity {
                front.discontinuity();
            }
            front.push(&packet.data, packet.pts);
        }));
    }

    pub fn finish(&mut self) {
        both!(&mut self.core, d => d.finish(), c => c.finish(|_| {}));
    }

    pub fn ready(&self) -> bool {
        both!(&self.core, d => d.ready(), c => c.ready())
    }

    pub fn next_picture(&mut self, wait: bool) -> Option<Arc<Picture>> {
        loop {
            let (time, broken, picture) = match &mut self.core {
                Core::Card(card) => {
                    let out = card.next(wait)?;
                    (out.time, out.broken, out.picture)
                }
                core => {
                    let frame = both!(core, d => if wait { d.next() } else { d.poll() }, _c => None)?;
                    (frame.pts, frame.damaged, Some(frame.picture()))
                }
            };
            let rate = self.pace.of(time);
            if let Core::Card(card) = &mut self.core
                && card.moved()
            {
                self.holding.cut();
            }
            match self.holding.next(time, broken, false) {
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
            if let Some(mut picture) = picture {
                picture.format.rate = rate;
                return Some(Arc::new(picture));
            }
        }
    }
}

/// The stream does not say how many pictures it has per second, so that is computed
/// from the times of the first pictures.
#[derive(Default)]
pub(super) struct Pace {
    first: Option<u64>,
    count: u64,
    rate: Option<(u32, u32)>,
}

impl Pace {
    pub(super) fn of(&mut self, pts: Option<u64>) -> (u32, u32) {
        const ENOUGH: u64 = 24;
        const USUAL: [(u32, u32); 8] =
            [(24_000, 1001), (24, 1), (25, 1), (30_000, 1001), (30, 1), (50, 1), (60_000, 1001), (60, 1)];
        if let (None, Some(pts)) = (self.rate, pts) {
            let first = *self.first.get_or_insert(pts);
            if self.count == ENOUGH && pts > first {
                let rate = 90_000.0 * ENOUGH as f64 / (pts - first) as f64;
                let apart = |r: &(u32, u32)| (f64::from(r.0) / f64::from(r.1) / rate - 1.0).abs();
                let near = USUAL.into_iter().min_by(|a, b| apart(a).total_cmp(&apart(b))).filter(|r| apart(r) < 0.01);
                self.rate = near.or(Some(((rate * 1000.0).clamp(1.0, 1e6) as u32, 1000)));
            }
            self.count += 1;
        }
        self.rate.unwrap_or((25, 1))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn takten_raknas_ur_tiderna() {
        // Matroska rounds the times to whole milliseconds.
        for (rate, right) in [(29.97, (30_000, 1001)), (50.0, (50, 1)), (12.0, (12_000, 1000))] {
            let mut pace = Pace::default();
            let last = (0..100).map(|n| pace.of(Some((f64::from(n) * 1000.0 / rate).round() as u64 * 90))).last().unwrap();
            assert!((f64::from(last.0) / f64::from(last.1) - f64::from(right.0) / f64::from(right.1)).abs() < 0.03, "{last:?}");
        }
    }
}
