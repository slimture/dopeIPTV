//! The header: one list per stream, with times, format and where the index is.
use super::index::Index;
use super::{AviDemuxer, Name, Stream, u16_at, u32_at};
use crate::demux::order::Order;
use crate::demux::windows::{self, Bitmap, Wave};
use crate::demux::{Codec, Packet, Track, VideoInfo};

/// More do not fit in the names of the chunks.
const MOST_STREAMS: usize = 100;

/// The chunks in a list: name and content.
struct Chunks<'a>(&'a [u8]);

impl<'a> Iterator for Chunks<'a> {
    type Item = (Name, &'a [u8]);

    fn next(&mut self) -> Option<Self::Item> {
        let name = *self.0.first_chunk()?;
        let size = u32_at(self.0, 4)? as usize;
        let rest = &self.0[8..];
        // A list with the wrong length ends where the list it is in does.
        let (content, _) = rest.split_at(size.min(rest.len()));
        self.0 = rest.get(size.saturating_add(size % 2)..).unwrap_or(&[]);
        Some((name, content))
    }
}

/// What comes before the picture in a packet and describes the whole stream.
pub fn front(codec: Codec, data: &[u8]) -> &[u8] {
    let picture = |kind: u8| match codec {
        Codec::Mpeg4 => matches!(kind, 0xb3 | 0xb6),
        Codec::H264 => matches!(kind & 0x1f, 1..=5),
        _ => true,
    };
    let starts = || data.windows(4).enumerate().filter(|(_, w)| w[..3] == [0, 0, 1]);
    match (starts().next(), starts().find(|(_, w)| picture(w[3]))) {
        (Some((from, _)), Some((to, _))) => &data[from..to],
        _ => &[],
    }
}

/// AVI says it in the index, but the picture itself knows best.
pub fn is_key(track: &Track, packet: &Packet) -> bool {
    match windows::kind(track.codec, &track.private, &packet.data) {
        Some(kind) => kind == 0,
        None => crate::demux::ts_file::is_key(track.codec, packet),
    }
}

impl AviDemuxer {
    pub(super) fn header(&mut self, data: &[u8]) {
        for (name, content) in Chunks(data) {
            if &name == b"LIST" && content.starts_with(b"strl") && self.streams.len() < MOST_STREAMS {
                // A stream we do not understand also has a number.
                let (stream, track) = self.stream(&content[4..]);
                self.streams.push(stream);
                self.tracks.push(track);
            }
        }
        // The positions of the picture subtitles are counted in the picture of the film.
        if let Some(v) = self.main().and_then(|m| self.tracks[m].video) {
            let size = [v.width as u16, v.height as u16].map(u16::to_be_bytes).concat();
            self.tracks.iter_mut().filter(|t| t.codec == Codec::Xsub).for_each(|t| t.private.extend(&size));
        }
        let end = |s: &Stream| if s.length > 0 { s.time(s.length) } else { 0 };
        self.duration = self.longest(end).filter(|&d| d > 0);
    }

    fn stream(&mut self, data: &[u8]) -> (Stream, Track) {
        let number = self.streams.len();
        let mut track = Track::new(number as u32 + 1, Codec::Unknown(0));
        track.default = true;
        let mut stream = Stream {
            scale: 1, rate: 25, first: 0, length: 0, size: 0, block: 1, count: 0, gate: 0, lost: false, video: false, head: None,
            order: Order::new(Codec::Unknown(0), &[]), index: Index::default(), texts: None,
        };
        let mut kind = Name::default();
        for (name, d) in Chunks(data) {
            match &name {
                b"strh" => {
                    let get = |at| u32_at(d, at).unwrap_or(0);
                    kind = d.first_chunk().copied().unwrap_or_default();
                    if get(20) > 0 && get(24) > 0 {
                        (stream.scale, stream.rate) = (get(20), get(24));
                    }
                    (stream.first, stream.length, stream.size) = (get(28).into(), get(32).into(), get(44));
                    stream.video = &kind == b"vids";
                    stream.texts = (&kind == b"txts").then(Default::default);
                }
                b"strf" if &kind == b"vids" => {
                    if let Some(b) = Bitmap::parse(d) {
                        (track.codec, track.private) = (b.codec, b.private);
                        track.codec_id = b.name.escape_ascii().to_string();
                        if let b"DXSB" | b"DXSA" = &b.name {
                            // A stream of pictures, but the pictures are texts.
                            stream.video = false;
                            (track.codec, track.private) = (Codec::Xsub, vec![u8::from(&b.name == b"DXSA")]);
                            continue;
                        }
                        track.video = (b.width > 0 && b.height > 0)
                            .then_some(VideoInfo { width: b.width, height: b.height, display: (b.width, b.height) });
                    }
                }
                b"strf" if &kind == b"auds" => {
                    if let Some(w) = Wave::parse(d) {
                        track.codec_id = format!("0x{:04x}", w.tag);
                        (track.codec, track.private, track.audio) = (w.codec, w.private, Some(w.info));
                        stream.block = w.block;
                    }
                }
                b"strn" => {
                    let text = String::from_utf8_lossy(d);
                    track.name = Some(text.trim_matches(['\0', ' ']).to_owned()).filter(|n| !n.is_empty());
                }
                b"vprp" => {
                    // The shape of the picture on the screen, with the height first.
                    let shape = u16_at(d, 22).zip(u16_at(d, 20)).filter(|&(w, h)| w > 0 && h > 0);
                    if let (Some(v), Some((w, h))) = (&mut track.video, shape) {
                        let whole = (u64::from(v.width) * u64::from(h), u64::from(v.height) * u64::from(w));
                        // Rounded numbers for a picture without a shape of its own say nothing.
                        if whole.0.abs_diff(whole.1) * 50 > whole.1 {
                            v.display = (v.height * w / h, v.height);
                        }
                    }
                }
                b"indx" => self.super_index(number, d),
                _ => {}
            }
        }
        stream.order = Order::new(track.codec, &track.private);
        (stream, track)
    }
}
