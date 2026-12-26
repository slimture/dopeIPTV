//! Texter i AVI. Hela textfilen ligger i en enda bit, först bland bilderna.
//! Den delas upp i paket som lämnas ut i takt med bilden.
use super::{AviDemuxer, u16_at, u32_at};
use crate::demux::{Packet, Track};

/// Så långt i förväg lämnas en text ut.
const EARLY: u64 = 90_000;

#[derive(Default)]
pub struct Texts {
    /// Biten är läst.
    pub read: bool,
    /// Den har letats efter.
    sought: bool,
    packets: Vec<Packet>,
    next: usize,
}

/// Namnet och textfilen i en bit av slaget GAB2.
fn unpack(d: &[u8]) -> Option<(String, &[u8])> {
    let mut rest = d.strip_prefix(b"GAB2\0")?;
    let mut name = String::new();
    // Delar med nummer och längd: 2 är namnet, 4 är filen.
    loop {
        let (kind, size) = (u16_at(rest, 0)?, u32_at(rest, 2)? as usize);
        let content = &rest[6..rest.len().min(size.saturating_add(6))];
        match kind {
            2 => {
                let words = content.chunks_exact(2).map(|w| u16::from_le_bytes([w[0], w[1]])).take_while(|&w| w != 0);
                name = char::decode_utf16(words).map(|c| c.unwrap_or('\u{fffd}')).collect();
            }
            4 => return Some((name, content)),
            _ => {}
        }
        rest = rest.get(size.checked_add(6)?..)?;
    }
}

impl Texts {
    pub fn read(&mut self, track: &mut Track, data: &[u8]) {
        let Some((name, file)) = unpack(data) else { return };
        let Some((codec, private, parts)) = crate::text::packets(file) else { return };
        (self.read, track.codec, track.private) = (true, codec, private);
        track.codec_id = "GAB2".into();
        track.name = track.name.take().or(Some(name.trim().to_owned()).filter(|n| !n.is_empty()));
        self.packets = parts
            .into_iter()
            .map(|(start, end, text)| Packet {
                track: track.id,
                pts: Some(start as u64),
                duration: Some((end - start) as u64),
                data: text.into_bytes(),
                keyframe: true,
                ..Packet::default()
            })
            .collect();
    }

    /// Efter ett hopp till `time` ska också det som redan visas komma.
    pub fn seek(&mut self, time: u64) {
        let over = |p: &Packet| p.pts.unwrap_or(0) + p.duration.unwrap_or(0) <= time;
        self.next = self.packets.iter().position(|p| !over(p)).unwrap_or(self.packets.len());
    }

    fn next(&mut self, time: u64) -> Option<Packet> {
        let packet = self.packets.get(self.next).filter(|p| p.pts.unwrap_or(0) <= time)?;
        self.next += 1;
        Some(packet.clone())
    }
}

impl AviDemuxer {
    /// Lämnar ut texterna fram till strax efter `time`.
    pub(super) fn say(&mut self, time: u64) {
        for stream in &mut self.streams {
            if let Some(texts) = &mut stream.texts {
                self.out.extend(std::iter::from_fn(|| texts.next(time.saturating_add(EARLY))));
            }
        }
    }

    /// Textfiler som har passerats olästa: ström och plats.
    pub(super) fn unread(&mut self) -> Option<(usize, u64)> {
        for (n, stream) in self.streams.iter_mut().enumerate() {
            if let Some(texts) = stream.texts.as_mut().filter(|t| !t.read && !t.sought)
                && let Some(at) = stream.index.place(0)
            {
                texts.sought = true;
                return Some((n, at));
            }
        }
        None
    }
}

/// En bildtext börjar med sina tider: `[HH:MM:SS.mmm-HH:MM:SS.mmm]`.
pub fn timed(packet: &mut Packet) {
    let times = packet.data.get(..27).and_then(|d| std::str::from_utf8(d).ok()).and_then(|t| {
        let (start, end) = t.strip_prefix('[')?.strip_suffix(']')?.split_once('-')?;
        Some((crate::text::srt::time(start)? as u64, crate::text::srt::time(end)? as u64))
    });
    (packet.pts, packet.duration) = (times.map(|t| t.0), times.and_then(|t| t.1.checked_sub(t.0)));
}
