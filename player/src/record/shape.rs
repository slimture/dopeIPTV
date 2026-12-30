//! The shape of each packet on its way to the file, which is the one MPEG-TS has, and how
//! the track is described there.
use super::container::Format;
use super::recode::Target;
use crate::audio::bits::Bits;
use crate::demux::annexb::AnnexB;
use crate::demux::ts_file::is_key;
use crate::demux::{Codec, Packet, PageKind, Track};
use crate::net::aac_header;

enum Form {
    /// As in TS already.
    Same,
    /// H.264 and HEVC. False when the picture is already as it should be, except that
    /// the parameters may be missing before a key frame.
    Nal(AnnexB, bool),
    /// What the decoder needs is only in the header of the file.
    Headed(Vec<u8>),
    Adts([u8; 3]),
    Opus,
}

pub struct Shape {
    pub codec: Codec,
    /// The type and the description in the broadcast's table.
    pub stream: (u8, Vec<u8>),
    form: Form,
}

fn add(about: &mut Vec<u8>, tag: u8, body: &[u8]) {
    // No more than this fit in a description. It is enough for 51 pages of teletext.
    let body = &body[..body.len().min(255)];
    about.extend([tag, body.len() as u8]);
    about.extend_from_slice(body);
}

/// Profile, sample rate and channels, when the sound can be written as in a broadcast.
pub fn adts(private: &[u8]) -> Option<[u8; 3]> {
    aac_header(&mut Bits::new(private))
}

/// Three letters, which broadcasts want.
pub fn language(name: Option<&str>) -> [u8; 3] {
    let three = name.and_then(crate::player::tracks::three_letters);
    three.and_then(|t| t.as_bytes().try_into().ok()).unwrap_or(*b"und")
}

fn about_text(track: &Track) -> Option<Vec<u8>> {
    let (mut out, mut body) = (Vec::new(), Vec::new());
    let mut tag = 0x56;
    for page in &track.pages {
        body.extend(language(page.language.as_deref()));
        match page.kind {
            PageKind::Teletext { magazine, page: number, subtitle } => {
                let kind = if page.hearing_impaired { 5 } else if subtitle { 2 } else { 1 };
                body.extend([kind << 3 | magazine & 7, number]);
            }
            PageKind::Dvb { composition, ancillary } => {
                tag = 0x59;
                body.push(if page.hearing_impaired { 0x20 } else { 0x10 });
                body.extend(composition.to_be_bytes());
                body.extend(ancillary.to_be_bytes());
            }
            PageKind::Caption { .. } => return None,
        }
    }
    if track.codec == Codec::DvbSubtitle && body.is_empty() {
        return None;
    }
    let whole = if tag == 0x56 { 255 } else { 248 };
    body.truncate(whole);
    add(&mut out, tag, &body);
    Some(out)
}

/// The closed captions in the picture (ATSC A/65, 6.9.2), the way they were read.
fn about_captions(track: &Track, about: &mut Vec<u8>) {
    let mut body = vec![0xe0];
    for page in track.pages.iter().take(31) {
        let PageKind::Caption { digital, number } = page.kind else { continue };
        body.extend(language(page.language.as_deref()));
        body.push(if digital { 0xc0 | number & 0x3f } else { 0x7e | u8::from(number > 2) });
        body.extend([0x3f, 0xff]);
        body[0] += 1;
    }
    if body.len() > 1 {
        add(about, 0x86, &body);
    }
}

/// The language, in the broadcast's table.
fn speaks(track: &Track, about: &mut Vec<u8>) {
    if track.language.is_some() && track.pages.is_empty() || track.described {
        let [a, b, c] = language(track.language.as_deref());
        add(about, 0x0a, &[a, b, c, if track.described { 3 } else { 0 }]);
    }
}

impl Shape {
    /// Sound to be converted: the decoder takes it as it is, but in the file it becomes something else.
    pub fn recoded(track: &Track, target: Target) -> Self {
        let stream = Self::new(&target.track(track), Format::Ts).map(|s| s.stream).unwrap_or_default();
        Self { codec: track.codec, stream, form: Form::Same }
    }

    /// Picture to be transcoded, or text to be burned in: only the decoder sees it.
    pub fn untouched(track: &Track) -> Self {
        Self { codec: track.codec, stream: Default::default(), form: Form::Same }
    }

    /// Why it does not work, when the track cannot be in the file.
    pub fn new(track: &Track, format: Format) -> Result<Self, String> {
        let no = || format!("{:?} can't be saved in {}", track.codec, format.name());
        let private = &track.private;
        if !format.takes(track) {
            return Err(no());
        }
        let mut about = Vec::new();
        let mut form = Form::Same;
        let kind = match track.codec {
            Codec::Mpeg2Video | Codec::Mpeg4 => {
                if !private.is_empty() {
                    form = Form::Headed(private.clone());
                }
                if track.codec == Codec::Mpeg4 { 0x10 } else { 2 }
            }
            Codec::H264 | Codec::Hevc => {
                let sized = !private.is_empty() && !private.starts_with(&[0, 0, 1]) && !private.starts_with(&[0, 0, 0, 1]);
                form = Form::Nal(AnnexB::new(track.codec, private).ok_or_else(no)?, sized);
                if track.codec == Codec::H264 { 0x1b } else { 0x24 }
            }
            Codec::MpegAudio => 3,
            Codec::Aac => {
                if !private.is_empty() {
                    form = match adts(private) {
                        Some(head) => Form::Adts(head),
                        None if format == Format::Ts => return Err("AAC with unusual channels can't be saved in TS".into()),
                        None => Form::Same,
                    };
                }
                0x0f
            }
            Codec::AacLatm => 0x11,
            Codec::Ac3 => {
                add(&mut about, 5, b"AC-3");
                0x81
            }
            Codec::Eac3 => {
                add(&mut about, 5, b"EAC3");
                0x87
            }
            Codec::Dts => {
                add(&mut about, 5, b"DTS1");
                0x82
            }
            Codec::Opus if format == Format::Ts => {
                let code = match private[..] {
                    [code] => code,
                    // OpusHead: the channels, and then in which order they lie.
                    [_, _, _, _, _, _, _, _, _, channels, .., family] if private.len() == 19 && family == 0 => channels,
                    [_, _, _, _, _, _, _, _, _, channels @ 1..=8, ..] if private.get(18) == Some(&1) => channels,
                    _ => return Err(no()),
                };
                if private.len() > 1 {
                    form = Form::Opus;
                }
                add(&mut about, 5, b"Opus");
                add(&mut about, 0x7f, &[0x80, code]);
                6
            }
            Codec::Teletext | Codec::DvbSubtitle if format == Format::Ts => {
                about = about_text(track).ok_or_else(no)?;
                6
            }
            _ => 0,
        };
        if track.codec.is_video() {
            about_captions(track, &mut about);
        }
        speaks(track, &mut about);
        Ok(Self { codec: track.codec, stream: (kind, about), form })
    }

    /// The way it is to be in the file, and whether decoding can start here. A picture in
    /// H.264 and HEVC will do only if the parameters are included.
    pub fn convert(&mut self, packet: &mut Packet) -> bool {
        // If the length lies before each part it can look like a start code. Then we wait with looking.
        let told = matches!(self.codec, Codec::Vp8 | Codec::Vp9) || matches!(self.form, Form::Nal(_, true));
        let mut key = packet.keyframe || !told && is_key(self.codec, packet);
        match &mut self.form {
            Form::Same => return key,
            Form::Nal(sets, sized) => {
                let hevc = self.codec == Codec::Hevc;
                let kinds = |data: &[u8], wanted: u8| {
                    data.windows(4).any(|w| w[..3] == [0, 0, 1] && if hevc { w[3] >> 1 & 0x3f } else { w[3] & 0x1f } == wanted)
                };
                let (sps, divider) = if hevc { (33, 35) } else { (7, 9) };
                if *sized {
                    packet.data = sets.convert(&packet.data, key);
                    // Now what the file forgot to mark can also be seen.
                    key |= is_key(self.codec, packet);
                    if !kinds(&packet.data[..packet.data.len().min(8)], divider) {
                        let first: &[u8] = if hevc { &[0, 0, 0, 1, 0x46, 1, 0x50] } else { &[0, 0, 0, 1, 9, 0xf0] };
                        packet.data.splice(0..0, first.iter().copied());
                    }
                } else if key || kinds(&packet.data, if hevc { 34 } else { 8 }) {
                    // This way it also learns the parameters for later.
                    let whole = sets.convert(&packet.data, key);
                    if key && !kinds(&packet.data, sps) {
                        packet.data = whole;
                    }
                }
                return key && kinds(&packet.data, sps);
            }
            Form::Headed(head) => {
                let start = |data: &[u8]| data.windows(4).any(|w| w[..3] == [0, 0, 1] && matches!(w[3], 0xb3 | 0x20..=0x2f));
                if key && !start(&packet.data) {
                    packet.data.splice(0..0, head.iter().copied());
                }
            }
            &mut Form::Adts([profile, rate, channels]) => {
                let size = packet.data.len() + 7;
                let head = [
                    0xff, 0xf1, profile << 6 | rate << 2 | channels >> 2, (channels & 3) << 6 | (size >> 11) as u8 & 3, (size >> 3) as u8,
                    (size << 5) as u8 | 0x1f, 0xfc,
                ];
                packet.data.splice(0..0, head);
            }
            Form::Opus => {
                let mut head = vec![0x7f, 0xe0];
                head.extend(std::iter::repeat_n(0xff, packet.data.len() / 255));
                head.push((packet.data.len() % 255) as u8);
                packet.data.splice(0..0, head);
            }
        }
        key
    }
}
