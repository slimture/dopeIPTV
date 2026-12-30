//! Assembles pictures and audio frames from the RTP packets, the way they are stored in MPEG-TS.
use super::super::rtp::Packet;
use super::super::url::decode;
use super::sdp::Media;
use crate::audio::bits::Bits;

/// This is how large a picture may be.
const MOST: usize = 8 << 20;
const START: [u8; 4] = [0, 0, 0, 1];

/// How AAC is packed (RFC 3640): the number of bits for each field.
struct Fields {
    size: usize,
    /// The size, when all are the same.
    same: usize,
    index: usize,
    delta: usize,
    times: [usize; 2],
    random: bool,
    state: usize,
    extra: usize,
}

enum Format {
    /// RFC 6184, and `true` for HEVC (RFC 7798).
    Nal(bool),
    Aac(Fields),
    /// RFC 6416, with the description separate.
    Latm,
    /// The description is in the stream.
    LatmInside,
    /// RFC 2250.
    MpegSound,
    MpegPicture,
    /// RFC 4184 and 4598.
    Dolby(bool),
    Ts,
}

/// A picture, or one or more audio frames.
#[derive(Debug, PartialEq)]
pub struct Frame {
    /// The clock in RTP. Missing when it is a continuation.
    pub time: Option<u32>,
    pub data: Vec<u8>,
    /// Something before it is missing.
    pub lost: bool,
}

pub struct Unpack {
    format: Format,
    /// The type in MPEG-TS, and the description it needs.
    pub stream: (u8, Vec<u8>),
    /// What the decoder needs first, when the stream does not have it itself.
    sets: Vec<u8>,
    /// The header of the sound (ADTS): profile, rate and channels.
    sound: [u8; 3],
    buffer: Vec<u8>,
    time: u32,
    /// Where the NAL being assembled starts in `buffer`.
    part: Option<usize>,
    /// How long the audio frame being assembled will be.
    whole: usize,
    lost: bool,
    begun: bool,
}

/// Profile, rate and channels from an AudioSpecificConfig (ISO 14496-3, 1.6.2.1).
pub(crate) fn sound(bits: &mut Bits) -> Option<[u8; 3]> {
    const RATES: [u32; 13] = [96_000, 88_200, 64_000, 48_000, 44_100, 32_000, 24_000, 22_050, 16_000, 12_000, 11_025, 8000, 7350];
    let profile = |bits: &mut Bits| match bits.take(5) {
        31 => 32 + bits.take(6),
        kind => kind,
    };
    let rate = |bits: &mut Bits| match bits.take(4) {
        15 => {
            let rate = bits.take(24);
            RATES.iter().position(|&r| r == rate).map_or(15, |at| at as u32)
        }
        index => index,
    };
    let mut kind = profile(bits);
    let (rate_index, channels) = (rate(bits), bits.take(4));
    if kind == 5 || kind == 29 {
        // The high extension is noticed in the stream anyway.
        rate(bits);
        kind = profile(bits);
    }
    let ok = !bits.overrun() && (1..=4).contains(&kind) && rate_index < 13 && (1..=7).contains(&channels);
    ok.then_some([kind as u8 - 1, rate_index as u8, channels as u8])
}

fn hex(text: &str) -> Option<Vec<u8>> {
    if !text.is_ascii() || !text.len().is_multiple_of(2) || text.len() > 1 << 16 {
        return None;
    }
    (0..text.len() / 2).map(|i| u8::from_str_radix(&text[2 * i..2 * i + 2], 16).ok()).collect()
}

impl Unpack {
    /// `None` when we do not support the format.
    pub fn new(media: &Media) -> Option<Self> {
        let mut own = [0; 3];
        let config = || media.get("config").and_then(hex);
        let (format, kind) = match media.codec.as_str() {
            // Mode 2 mixes the order, and nobody uses it.
            "H264" if media.number("packetization-mode") < 2 => (Format::Nal(false), 0x1b),
            "H265" | "HEVC" if media.number("sprop-max-don-diff") == 0 => (Format::Nal(true), 0x24),
            "MPEG4-GENERIC" => {
                own = sound(&mut Bits::new(&config()?))?;
                let n = |name| media.number(name).min(32);
                let fields = Fields {
                    size: n("sizelength"),
                    same: media.number("constantsize"),
                    index: n("indexlength"),
                    delta: n("indexdeltalength"),
                    times: [n("ctsdeltalength"), n("dtsdeltalength")],
                    random: n("randomaccessindication") > 0,
                    state: n("streamstateindication"),
                    extra: n("auxiliarydatasizelength"),
                };
                (Format::Aac(fields), 0x0f)
            }
            "MP4A-LATM" if media.get("cpresent") == Some("0") => {
                let config = config()?;
                let mut bits = Bits::new(&config);
                // One stream, one frame at a time and the simple variant.
                if bits.take(1) != 0 || bits.take(1) != 1 || bits.take(6) != 0 || bits.take(4) != 0 || bits.take(3) != 0 {
                    return None;
                }
                own = sound(&mut bits)?;
                (Format::Latm, 0x0f)
            }
            "MP4A-LATM" => (Format::LatmInside, 0x11),
            "MPA" => (Format::MpegSound, 0x03),
            "MPV" => (Format::MpegPicture, 0x02),
            "AC3" => (Format::Dolby(false), 0x81),
            "EAC3" => (Format::Dolby(true), 0x87),
            "MP2T" => (Format::Ts, 0),
            _ => return None,
        };
        let mut sets = Vec::new();
        for name in ["sprop-vps", "sprop-sps", "sprop-pps", "sprop-parameter-sets"] {
            for set in media.get(name).unwrap_or("").split(',').filter_map(|s| decode(s.trim())).filter(|s| !s.is_empty()) {
                sets.extend(START);
                sets.extend(set);
            }
        }
        let mut about = Vec::new();
        if let Some(language) = media.language.as_deref().filter(|l| l.len() == 3 && l.is_ascii()) {
            about.extend([0x0a, 4]);
            about.extend(language.bytes());
            about.push(0);
        }
        Some(Self {
            format, stream: (kind, about), sets, sound: own, buffer: Vec::new(), time: 0, part: None, whole: 0, lost: false, begun: false,
        })
    }

    /// The whole content is already MPEG-TS.
    pub fn is_ts(&self) -> bool {
        matches!(self.format, Format::Ts)
    }

    pub fn is_picture(&self) -> bool {
        matches!(self.format, Format::Nal(_) | Format::MpegPicture)
    }

    /// `lost`: packets before this one are gone.
    pub fn push(&mut self, packet: &Packet, lost: bool, out: &mut Vec<Frame>) {
        if lost {
            self.lost = true;
            if let Some(part) = self.part.take() {
                self.buffer.truncate(part);
            }
            if !self.is_picture() {
                self.buffer.clear();
            }
        }
        if !self.buffer.is_empty() && packet.time != self.time {
            // The picture has ended although nobody said so. Half a sound is worth nothing.
            if self.is_picture() { self.flush(out) } else { self.buffer.clear() }
        }
        self.time = packet.time;
        let ok = match self.format {
            Format::Nal(hevc) => self.nal(&packet.data, hevc),
            Format::MpegPicture => self.mpeg_picture(&packet.data),
            Format::Aac(_) => self.aac(&packet.data, packet.marker, out),
            Format::Latm => self.latm(&packet.data, packet.marker, out),
            Format::LatmInside => self.latm_inside(&packet.data, packet.marker, out),
            Format::MpegSound => self.mpeg_sound(&packet.data, out),
            Format::Dolby(extended) => self.dolby(&packet.data, packet.marker, extended, out),
            Format::Ts => {
                self.give(Some(packet.time), packet.data.clone(), out);
                Some(())
            }
        };
        if ok.is_none() || self.buffer.len() > MOST {
            (self.part, self.lost) = (None, true);
            self.buffer.clear();
        }
        if packet.marker && self.is_picture() {
            self.flush(out);
        }
    }

    fn give(&mut self, time: Option<u32>, data: Vec<u8>, out: &mut Vec<Frame>) {
        if !data.is_empty() {
            out.push(Frame { time, data, lost: std::mem::take(&mut self.lost) });
        }
    }

    /// The picture is complete.
    fn flush(&mut self, out: &mut Vec<Frame>) {
        if let Some(part) = self.part.take() {
            self.buffer.truncate(part);
            self.lost = true;
        }
        let mut data = std::mem::take(&mut self.buffer);
        if let Format::Nal(hevc) = self.format
            && !self.sets.is_empty()
            && !data.is_empty()
        {
            let kinds = data.windows(5).filter(|w| w[..4] == START).map(|w| if hevc { w[4] >> 1 & 63 } else { w[4] & 31 });
            let (mut key, mut has) = (!self.begun, false);
            for kind in kinds {
                key |= if hevc { (16..22).contains(&kind) } else { kind == 5 };
                has |= kind == if hevc { 33 } else { 7 };
            }
            if key && !has {
                data.splice(0..0, self.sets.iter().copied());
            }
            self.begun = true;
        }
        self.give(Some(self.time), data, out);
    }

    fn nal(&mut self, d: &[u8], hevc: bool) -> Option<()> {
        let head = if hevc { 2 } else { 1 };
        let kind = if hevc { d.first()? >> 1 & 63 } else { d.first()? & 31 };
        let body = d.get(head..)?;
        match (hevc, kind) {
            // Several small ones in the same packet.
            (false, 24) | (true, 48) => {
                let mut left = body;
                while let [high, low, rest @ ..] = left {
                    let (nal, rest) = rest.split_at_checked(usize::from(*high) << 8 | usize::from(*low))?;
                    if !nal.is_empty() {
                        self.buffer.extend(START);
                        self.buffer.extend_from_slice(nal);
                    }
                    left = rest;
                }
            }
            // A large one in several packets.
            (false, 28) | (true, 49) => {
                let (&about, body) = body.split_first()?;
                if about & 0x80 != 0 {
                    if let Some(part) = self.part.replace(self.buffer.len()) {
                        self.buffer.truncate(part);
                        self.part = Some(part);
                    }
                    self.buffer.extend(START);
                    if hevc {
                        self.buffer.extend([d[0] & 0x81 | (about & 63) << 1, d[1]]);
                    } else {
                        self.buffer.push(d[0] & 0xe0 | about & 31);
                    }
                }
                if self.part.is_some() {
                    self.buffer.extend_from_slice(body);
                    if about & 0x40 != 0 {
                        self.part = None;
                    }
                } else {
                    self.lost = true;
                }
            }
            (false, 1..=23) | (true, 0..=47) => {
                self.buffer.extend(START);
                self.buffer.extend_from_slice(d);
            }
            _ => {}
        }
        Some(())
    }

    fn mpeg_picture(&mut self, d: &[u8]) -> Option<()> {
        let head = if d.first()? & 4 != 0 { 8 } else { 4 };
        self.buffer.extend_from_slice(d.get(head..)?);
        Some(())
    }

    fn mpeg_sound(&mut self, d: &[u8], out: &mut Vec<Frame>) -> Option<()> {
        let first = d.get(2..4)? == [0, 0];
        self.give(first.then_some(self.time), d[4..].to_vec(), out);
        Some(())
    }

    /// A frame with an ADTS header (ISO 13818-7, 6.2).
    fn adts(&self, frame: &[u8], out: &mut Vec<u8>) {
        let [profile, rate, channels] = self.sound;
        let size = frame.len() + 7;
        if frame.is_empty() || size > 0x1fff {
            return;
        }
        out.extend([
            0xff, 0xf1, profile << 6 | rate << 2 | channels >> 2, (channels & 3) << 6 | (size >> 11) as u8, (size >> 3) as u8,
            (size << 5) as u8 | 0x1f, 0xfc,
        ]);
        out.extend_from_slice(frame);
    }

    fn aac(&mut self, d: &[u8], marker: bool, out: &mut Vec<Frame>) -> Option<()> {
        let Format::Aac(f) = &self.format else { return None };
        let (mut sizes, mut from) = (Vec::new(), 0);
        if f.size + f.index + f.delta + f.times[0] + f.times[1] + f.state > 0 || f.random {
            let length = usize::from(*d.first()?) << 8 | usize::from(*d.get(1)?);
            from = 2 + length.div_ceil(8);
            let mut bits = Bits::new(d.get(2..from)?);
            let mut used = 0;
            while used < length && !bits.overrun() {
                let first = sizes.is_empty();
                sizes.push(if f.size > 0 { bits.take(f.size as u32) as usize } else { f.same });
                let index = if first { f.index } else { f.delta };
                // Frames in mixed order are not supported.
                if bits.take(index as u32) != 0 {
                    return None;
                }
                used += f.size + index;
                for (n, &width) in f.times.iter().enumerate() {
                    if width > 0 && (n > 0 || !first) {
                        used += 1;
                        if bits.take(1) != 0 {
                            bits.take(width as u32);
                            used += width;
                        }
                    }
                }
                bits.take(u32::from(f.random) + f.state as u32);
                used += usize::from(f.random) + f.state;
                if used == 0 {
                    return None;
                }
            }
            if bits.overrun() {
                return None;
            }
        }
        if f.extra > 0 {
            let mut bits = Bits::new(d.get(from..)?);
            from += (f.extra + bits.take(f.extra as u32) as usize).div_ceil(8);
        }
        let mut left = d.get(from..)?;
        if sizes.is_empty() {
            sizes = if f.same > 0 { vec![f.same; (left.len() / f.same).max(1)] } else { vec![left.len()] };
        }
        if !self.buffer.is_empty() || matches!(sizes[..], [size] if size > left.len()) {
            // One frame in several packets.
            self.whole = sizes[0];
            self.buffer.extend_from_slice(left);
            if self.buffer.len() >= self.whole || marker {
                let frame = std::mem::take(&mut self.buffer);
                let mut data = Vec::new();
                if frame.len() == self.whole { self.adts(&frame, &mut data) } else { self.lost = true }
                self.give(Some(self.time), data, out);
            }
            return Some(());
        }
        let mut data = Vec::new();
        for size in sizes {
            let (frame, rest) = left.split_at_checked(size)?;
            self.adts(frame, &mut data);
            left = rest;
        }
        self.give(Some(self.time), data, out);
        Some(())
    }

    fn latm(&mut self, d: &[u8], marker: bool, out: &mut Vec<Frame>) -> Option<()> {
        self.buffer.extend_from_slice(d);
        if !marker {
            return Some(());
        }
        let whole = std::mem::take(&mut self.buffer);
        // The length is the sum of all bytes up to and including the first one that is not 255.
        let last = whole.iter().position(|&b| b != 255)?;
        let size = last * 255 + usize::from(whole[last]);
        let mut data = Vec::new();
        self.adts(whole.get(last + 1..last + 1 + size)?, &mut data);
        self.give(Some(self.time), data, out);
        Some(())
    }

    fn latm_inside(&mut self, d: &[u8], marker: bool, out: &mut Vec<Frame>) -> Option<()> {
        self.buffer.extend_from_slice(d);
        if marker {
            let whole = std::mem::take(&mut self.buffer);
            let size = Some(whole.len()).filter(|s| *s <= 0x1fff)?;
            let mut data = vec![0x56, 0xe0 | (size >> 8) as u8, size as u8];
            data.extend(whole);
            self.give(Some(self.time), data, out);
        }
        Some(())
    }

    fn dolby(&mut self, d: &[u8], marker: bool, extended: bool, out: &mut Vec<Frame>) -> Option<()> {
        let (head, body) = d.split_at_checked(2)?;
        // Complete frames have zero here, parts have something else.
        if head[0] & if extended { 1 } else { 3 } == 0 {
            self.give(Some(self.time), body.to_vec(), out);
            return Some(());
        }
        let more = !extended && head[0] & 3 == 3;
        if more && self.buffer.is_empty() {
            self.lost = true; // The start is gone.
            return Some(());
        }
        self.buffer.extend_from_slice(body);
        if marker {
            let data = std::mem::take(&mut self.buffer);
            self.give(Some(self.time), data, out);
        }
        Some(())
    }
}
