//! Tracks we cannot play, so that the log can say why picture or sound is missing.
use super::pulse::{Event, Journal};
use super::{can_show, decoder, text};
use crate::demux::{AC4, Codec, ENHANCEMENT, Track};
use std::time::{Duration, Instant};

/// The content gets this long to show what a track is.
const SURE: Duration = Duration::from_secs(1);
/// A broken file can have any number of them.
const MOST: usize = 16;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    Picture,
    Sound,
    Text,
    /// Ad markers and other things not meant for the viewer.
    Data,
    Unknown,
}

/// What the stream type in TS is, among those we do not play.
fn stream_type(number: u8) -> (Role, &'static str) {
    match number {
        0x05 => (Role::Data, "private tables"),
        0x0a..=0x0d => (Role::Data, "DSM-CC"),
        0x15 => (Role::Data, "metadata"),
        0x1c => (Role::Sound, "AAC without a frame"),
        0x1f | 0x20 => (Role::Picture, "H.264 in several layers"),
        0x21 => (Role::Picture, "JPEG 2000"),
        0x2d | 0x2e => (Role::Sound, "MPEG-H"),
        0x33 => (Role::Picture, "VVC"),
        0x34 => (Role::Picture, "extra layers for VVC"),
        0x35 => (Role::Picture, "EVC"),
        0x36 => (Role::Picture, "LCEVC"),
        0x42 => (Role::Picture, "AVS"),
        0x86 => (Role::Data, "SCTE-35"),
        0xd1 => (Role::Picture, "Dirac"),
        0xd2 => (Role::Picture, "AVS2"),
        0xd4 => (Role::Picture, "AVS3"),
        _ => (Role::Unknown, ""),
    }
}

/// Is there a picture in the track, even one that cannot be shown?
pub(crate) fn is_picture(track: &Track) -> bool {
    role(track) == Role::Picture
}

fn role(track: &Track) -> Role {
    match track.codec {
        codec if codec.is_video() => Role::Picture,
        _ if track.codec_id == ENHANCEMENT => Role::Data,
        codec if decoder::can_play(codec) => Role::Sound,
        Codec::Wma(_) => Role::Sound,
        Codec::Unknown(_) if is_ac4(track) => Role::Sound,
        Codec::Unknown(number) if track.codec_id.starts_with("0x") => stream_type(number).0,
        Codec::Unknown(_) => match track.codec_id.get(..2) {
            _ if track.video.is_some() => Role::Picture,
            _ if track.audio.is_some() => Role::Sound,
            Some("V_") => Role::Picture,
            Some("A_") => Role::Sound,
            Some("S_") => Role::Text,
            _ => Role::Unknown,
        },
        _ => Role::Text,
    }
}

/// The sound AC-4 is recognized but can't be played. MP4 writes the name in lower case.
fn is_ac4(track: &Track) -> bool {
    track.codec_id.trim_end().rsplit('/').next().is_some_and(|name| name.eq_ignore_ascii_case(AC4))
}

/// The name comes from the file, so only what belongs in a format name is let out.
pub(crate) fn name(track: &Track) -> String {
    if is_ac4(track) {
        return AC4.into();
    }
    let plain = |c: char| if c.is_ascii_alphanumeric() || "/_-+ ()".contains(c) { c } else { '?' };
    let mut name: String = track.codec_id.trim_end().chars().take(48).map(plain).collect();
    match track.codec {
        Codec::Unknown(number) if name.starts_with("0x") => match stream_type(number).1 {
            "" => {}
            known => name += &format!(" ({known})"),
        },
        Codec::Unknown(0) if matches!(&*name, "apch" | "apcn" | "apcs" | "apco" | "ap4h" | "ap4x") => name += " (ProRes)",
        Codec::Unknown(0) => {}
        Codec::Unknown(number) => name += &format!(" 0x{number:02x}"),
        Codec::Wma(5) => name += " (WMA Voice)",
        _ if name.is_empty() => name = format!("{:?}", track.codec),
        _ => {}
    }
    name
}

#[derive(Debug, Default)]
pub struct Unplayable {
    since: Option<Instant>,
    told: Vec<(Role, String)>,
    only_sound: bool,
    done: bool,
}

impl Unplayable {
    /// The tracks are other than a moment ago.
    pub fn changed(&mut self) {
        (self.since, self.done) = (None, false);
    }

    /// Records what is new. With `last`, nothing more will be read. Returns the format
    /// when there is picture but none that can be shown.
    pub fn tell(&mut self, tracks: &[Track], last: bool, journal: &mut Journal, now: Instant) -> Option<String> {
        if self.done || tracks.is_empty() || !last && now.duration_since(*self.since.get_or_insert(now)) < SURE {
            return None;
        }
        self.done = true;
        let plays = |t: &Track| can_show(t.codec) || decoder::can_play(t.codec) || text::can_decode(t.codec);
        // The track with chapter names has no format, and has already been read.
        for track in tracks.iter().filter(|t| !plays(t) && !(t.codec == Codec::Unknown(0) && t.codec_id.is_empty())) {
            let what = (role(track), name(track));
            if self.told.len() < MOST && !self.told.contains(&what) {
                journal.add(Event::Unplayable { role: what.0, format: what.1.clone() }, now);
                self.told.push(what);
            }
        }
        let only = tracks.iter().any(|t| decoder::can_play(t.codec))
            && !tracks.iter().any(|t| matches!(role(t), Role::Picture | Role::Unknown));
        if only && !self.only_sound {
            journal.add(Event::OnlySound, now);
        }
        self.only_sound = only;
        lost_picture(tracks, can_show)
    }
}

/// The format of the picture when the stream has picture, but none that `can` handles.
pub(crate) fn lost_picture(tracks: &[Track], can: impl Fn(Codec) -> bool) -> Option<String> {
    let picture = tracks.iter().find(|t| role(t) == Role::Picture)?;
    (!tracks.iter().any(|t| can(t.codec))).then(|| name(picture))
}

/// The format of the sound when it is AC-4 or Windows Media and no sound can be played.
pub(crate) fn lost_sound(tracks: &[Track]) -> Option<String> {
    let sound = tracks.iter().find(|t| matches!(t.codec, Codec::Wma(5..)) || is_ac4(t))?;
    (!tracks.iter().any(|t| decoder::can_play(t.codec))).then(|| name(sound))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn track(codec: Codec, id: &str) -> Track {
        Track { codec_id: id.into(), ..Track::new(1, codec) }
    }

    fn told(tracks: &[Track], last: bool) -> Vec<String> {
        let (mut journal, mut unplayable, now) = (Journal::default(), Unplayable::default(), Instant::now());
        for after in [0, 500, 1000, 2000] {
            unplayable.tell(tracks, last, &mut journal, now + Duration::from_millis(after));
        }
        let mut lines = Vec::new();
        let mut at = 0;
        while let Some((number, _, event)) = journal.next(at) {
            (at, _) = (*number, lines.push(event.to_string()));
        }
        lines
    }

    #[test]
    fn bara_ljud_skiljs_fran_okand_bild() {
        let sound = track(Codec::Aac, "");
        assert_eq!(told(&[sound.clone()], false), ["the stream has only sound"]);
        let line = "can't play the picture: format 0xd2 (AVS2)";
        assert_eq!(told(&[track(Codec::Unknown(0xd2), "0xd2"), sound.clone()], false), [line]);
        let line = "can't play an unknown track: format 0x06 HEVX";
        assert_eq!(told(&[sound.clone(), track(Codec::Unknown(6), "0x06 HEVX")], true), [line]);
        let ads = track(Codec::Unknown(0x86), "0x86 CUEI");
        let line = "skips data: format 0x86 CUEI (SCTE-35)";
        assert_eq!(told(&[sound, ads.clone(), ads], false), [line, "the stream has only sound"]);
        assert_eq!(told(&[track(Codec::H264, "")], false), [""; 0]);
        let voice = [track(Codec::Wmv(2), "WMV2"), track(Codec::Wma(5), "0x000a")];
        assert_eq!(told(&voice, false), ["can't play a sound: format 0x000a (WMA Voice)"]);
        // This is its name from TS and from MP4, clear and encrypted.
        for (codec, id) in [(Codec::Unknown(6), "AC-4"), (Codec::Unknown(0), "ac-4"), (Codec::Unknown(0), "enca/ac-4")] {
            let mut tracks = vec![track(Codec::Hevc, ""), track(codec, id)];
            assert_eq!(told(&tracks, false), ["can't play a sound: format AC-4"]);
            assert_eq!(lost_sound(&tracks).as_deref(), Some("AC-4"));
            tracks.push(track(Codec::Aac, ""));
            assert_eq!(lost_sound(&tracks), None, "det finns ett ljud att spela");
        }
    }

    #[test]
    fn namnet_slapper_inte_ut_adresser_och_blir_inte_for_langt() {
        let lines = told(&[track(Codec::Unknown(0), "V_http://a.b/c?d=e")], true);
        assert_eq!(lines, ["can't play the picture: format V_http?//a?b/c?d?e"]);
        assert!(told(&[track(Codec::Unknown(0), &"å".repeat(5000))], true)[0].len() < 100);
        let many: Vec<_> = (0..200).map(|n| track(Codec::Unknown(0), &format!("V_{n}"))).collect();
        assert_eq!(told(&many, true).len(), MOST);
        assert_eq!(told(&[track(Codec::Unknown(0), "")], true), [""; 0]);
    }
}
