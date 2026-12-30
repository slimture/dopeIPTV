//! The decoder as the player uses it: packets in, and out the picture that all decoders
//! deliver.
use std::collections::VecDeque;
use std::sync::Arc;

use super::Decoder;
use crate::demux::{ColourInfo, Packet};
use crate::video::card::{self, Hybrid};
use crate::video::Picture;
use crate::video::hold::{Hold, Holding};

/// Which pictures are shown follows the same rules as for H.264, see `crate::video::Decoder`.
/// Damaged here means a picture that the stream parsing calls `Broken`, or where the decoder
/// itself found errors.
pub struct Playback {
    decoder: Hybrid<card::Hevc>,
    /// Matroska and MP4 store the NAL units with a length instead of a start code.
    lengths: bool,
    /// Every packet so far has started at a new access unit, so that the picture is whole when the
    /// packet ends.
    aligned: bool,
    holding: Holding,
    /// The time of the next picture when the stream does not say it.
    next: Option<u64>,
    /// The first field of two, and whether it is the top one, when the stream stores the fields
    /// separately.
    field: Option<(bool, Picture)>,
    /// Pictures that are ready to hand out.
    out: VecDeque<Picture>,
    /// The stream is over: nothing more is coming.
    ended: bool,
}

/// The picture's format when a field has become a whole frame: twice the height and half as
/// many per second. The pixel shape in the stream applies to the whole frame, not the field.
fn tall(picture: &mut Picture) {
    let format = &mut picture.format;
    format.height *= 2;
    let (a, b) = format.aspect;
    format.aspect = if a % 2 == 0 { (a / 2, b) } else { (a, b.saturating_mul(2)) };
    format.rate.1 = format.rate.1.saturating_mul(2);
}

/// Two fields are woven together into an interlaced frame. `first` is shown first.
fn weave(mut first: Picture, top_first: bool, second: &Picture) -> Picture {
    first.pixels = if top_first { first.weave(second) } else { second.weave(&first) };
    tall(&mut first);
    first.progressive = false;
    first.top_first = top_first;
    first.damaged |= second.damaged;
    first
}

/// A field without a partner is shown with every row twice. The format is the same as for the
/// whole frames, so that it does not change midway.
fn double(mut lone: Picture) -> Picture {
    lone.pixels = lone.weave(&lone);
    tall(&mut lone);
    lone
}

impl Playback {
    /// At most this many threads decode. With more, the pictures come later without it going much
    /// faster.
    pub const THREADS: usize = 8;

    /// `private` is the track's description (hvcC) in Matroska and MP4, and empty for a byte
    /// stream.
    pub fn new(private: &[u8], threads: usize) -> Self {
        let mut decoder = Decoder::new();
        decoder.set_threads(threads);
        // The checksums cost time, and are rarely sent.
        decoder.verify_hash = false;
        // Better a damaged picture than no picture at all after it.
        decoder.survive = true;
        // A description that is not a byte stream means lengths, even when it cannot be read: the
        // parameters can be in the stream too.
        let stream = private.starts_with(&[0, 0, 1]) || private.starts_with(&[0, 0, 0, 1]);
        let lengths = !private.is_empty() && !stream;
        if !private.is_empty() {
            decoder.configure(private);
        }
        let decoder = Hybrid::new(decoder);
        Self { decoder, lengths, aligned: true, holding: Holding::default(), next: None, field: None, out: VecDeque::new(), ended: false }
    }

    pub fn use_card(&mut self, choice: &card::Choice) {
        self.decoder.use_card(choice);
    }

    pub fn news(&mut self) -> Option<card::Route> {
        self.decoder.news()
    }

    pub fn lost(&self) -> Option<card::Fault> {
        self.decoder.lost.clone()
    }

    /// What the file says about the colors.
    pub fn describe(&mut self, colour: Option<ColourInfo>) {
        self.decoder.described = colour;
    }

    /// Called from another thread when a picture is finished.
    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        self.decoder.set_waker(waker);
    }

    pub fn push(&mut self, packet: &Packet) {
        self.ended = false;
        if self.lengths {
            // A packet in Matroska and MP4 is a whole access unit.
            self.decoder.feed(|front| {
                if packet.discontinuity {
                    front.discontinuity();
                }
                front.push_sample(&packet.data, packet.pts);
            });
            return;
        }
        // In a transport stream each PES packet usually holds a whole access unit and starts with its
        // delimiter. As long as that holds, the picture is whole when the packet ends, and does not
        // have to wait for the next packet to be decoded.
        let zeros = packet.data.iter().take_while(|&&b| b == 0).count();
        let delimiter = zeros >= 2 && packet.data.get(zeros) == Some(&1) && packet.data.get(zeros + 1).is_some_and(|b| b >> 1 & 63 == 35);
        self.aligned &= delimiter;
        let aligned = self.aligned;
        self.decoder.feed(|front| {
            front.push(packet);
            if aligned {
                front.end_of_access_unit();
            }
        });
    }

    pub fn finish(&mut self) {
        self.decoder.finish(|front| front.finish());
        self.ended = true;
    }

    pub fn useless(&self) -> bool {
        self.holding.useless()
    }

    /// Is there a picture to fetch without waiting?
    pub fn ready(&self) -> bool {
        !self.out.is_empty() || self.decoder.ready()
    }

    /// The software underneath, for those who want to know more than the pictures say.
    pub fn decoder(&mut self) -> &mut Decoder {
        &mut self.decoder.soft
    }

    /// The next picture in display order. With `wait` it waits for pictures that are on the way,
    /// otherwise it only gives those that are finished.
    pub fn next_picture(&mut self, wait: bool) -> Option<Arc<Picture>> {
        loop {
            if let Some(picture) = self.out.pop_front() {
                return Some(Arc::new(picture));
            }
            let Some(frame) = self.decoder.next(wait) else {
                // After the end the field never gets its partner.
                let lone = if self.ended { self.field.take() } else { None };
                return lone.map(|(_, lone)| Arc::new(double(lone)));
            };
            // The time is counted on over pictures that are not shown too.
            let (count, per) = frame.rate;
            let length = 90_000 * u64::from(per) / u64::from(count.max(1));
            let time = frame.time.or(self.next);
            self.next = time.map(|t| t.saturating_add(length));
            if self.decoder.moved() {
                self.holding.cut();
            }
            match self.holding.next(time, frame.broken, frame.torn) {
                Hold::Show => {}
                Hold::Wait => continue,
                Hold::Late if self.decoder.give_up() => continue,
                Hold::Late => {}
            }
            let Some(picture) = frame.picture else { continue };
            let fits = |lone: &Picture| lone.format == picture.format;
            match (frame.field, self.field.take()) {
                (Some(top), Some((first, lone))) if first != top && fits(&lone) => self.out.push_back(weave(lone, first, &picture)),
                (field, lone) => {
                    self.out.extend(lone.map(|(_, lone)| double(lone)));
                    match field {
                        Some(top) => self.field = Some((top, picture)),
                        None => self.out.push_back(picture),
                    }
                }
            }
        }
    }
}
