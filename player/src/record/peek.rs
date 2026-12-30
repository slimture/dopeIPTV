//! Reads what a track is from its own packets, in the same way as when it is saved.
use super::Unit;
use super::container::Format;
use super::media::Media;
use super::shape::Shape;
use crate::demux::{AudioInfo, Codec, ColourInfo, Packet, Track, VideoInfo};

pub struct Peek {
    media: Media,
    shape: Shape,
    pub video: Option<VideoInfo>,
    pub colour: Option<ColourInfo>,
    pub audio: Option<AudioInfo>,
    /// The way browsers write it (RFC 6381).
    pub format: Option<String>,
    /// 1, 2 or 3 in MPEG sound, otherwise 0.
    pub layer: u8,
}

impl Peek {
    /// Nothing for tracks that can only be understood by decoding them.
    pub fn new(track: &Track) -> Option<Self> {
        let shape = Shape::new(track, Format::Mp4).ok()?;
        Some(Self { media: Media::new(track), shape, video: None, colour: None, audio: None, format: None, layer: 0 })
    }

    pub fn take(&mut self, mut packet: Packet) {
        let key = self.shape.convert(&mut packet);
        let pts = packet.pts.map(|t| t as i64);
        self.media.take(Unit { pts, order: pts.unwrap_or(0), key, data: packet.data, ..Unit::default() }, &mut Vec::new());
        if let Some(setup) = self.media.setups.first() {
            (self.video, self.colour, self.audio) = (setup.video, setup.colour, setup.audio);
            if self.media.track.codec == Codec::MpegAudio {
                self.layer = setup.private.first().copied().unwrap_or(0);
            }
            self.format = setup.format(self.media.track.codec);
        }
    }
}
