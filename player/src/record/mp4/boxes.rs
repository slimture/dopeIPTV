//! The boxes, one at a time.
use super::{Line, Runs};
use crate::demux::{Codec, ColourInfo, VideoInfo};
use crate::record::media::Setup;
use crate::record::shape::language;
use crate::record::timeline::SECOND;

/// The movie's own clock.
const SCALE: u32 = SECOND as u32;
/// The flag on samples that nothing else is needed for: sound and key frames.
const ALONE: u32 = 0x0200_0000;
const LEANS: u32 = 0x0101_0000;

pub fn boxed(out: &mut Vec<u8>, kind: &[u8; 4], fill: impl FnOnce(&mut Vec<u8>)) {
    let at = out.len();
    out.extend([0; 4]);
    out.extend(kind);
    fill(out);
    let size = (out.len() - at) as u32;
    out[at..at + 4].copy_from_slice(&size.to_be_bytes());
}

fn full(out: &mut Vec<u8>, kind: &[u8; 4], version: u8, flags: u32, fill: impl FnOnce(&mut Vec<u8>)) {
    boxed(out, kind, |out| {
        word(out, u32::from(version) << 24 | flags);
        fill(out);
    });
}

fn word(out: &mut Vec<u8>, value: u32) {
    out.extend(value.to_be_bytes());
}

fn half(out: &mut Vec<u8>, value: u32) {
    out.extend((value.min(0xffff) as u16).to_be_bytes());
}

fn long(out: &mut Vec<u8>, value: i64) {
    out.extend(value.to_be_bytes());
}

/// The whole table, or only the header when `pieces` are to follow.
pub fn moov(lines: &[&Line], pieces: bool, out: &mut Vec<u8>) {
    let there = |l: &&(usize, &Line)| if pieces { l.1.listed } else { !l.1.sizes.is_empty() };
    let all: Vec<(usize, &Line)> = lines.iter().copied().enumerate().collect();
    let lines: Vec<_> = all.iter().filter(there).collect();
    boxed(out, b"moov", |out| {
        let longest = lines.iter().map(|l| l.1.late() + shown(l.1)).max().unwrap_or(0);
        full(out, b"mvhd", 1, 0, |out| {
            out.extend([0; 16]);
            word(out, SCALE);
            long(out, if pieces { 0 } else { longest });
            word(out, 0x1_0000); // Normal speed.
            half(out, 0x100); // Full volume.
            out.extend([0; 10]);
            matrix(out, 0, 0, 0);
            out.extend([0; 24]);
            word(out, all.len() as u32 + 1);
        });
        let mut sounds = 0;
        for &&(at, line) in &lines {
            // Only one sound at a time.
            sounds += u32::from(!line.video);
            trak(at as u32 + 1, line, pieces, line.video || sounds == 1, out);
        }
        if pieces {
            boxed(out, b"mvex", |out| {
                for (at, _) in &lines {
                    full(out, b"trex", 0, 0, |out| [*at as u32 + 1, 1, 0, 0, 0].into_iter().for_each(|v| word(out, v)));
                }
            });
        }
    });
}

/// The track is shown or heard this long, in 90 kHz.
fn shown(line: &Line) -> i64 {
    let hidden = line.base.map_or(0, |b| b.1 - b.0);
    (line.until * SECOND / line.scale - if line.video { hidden } else { 0 }).max(0)
}

fn matrix(out: &mut Vec<u8>, turn: u8, width: u32, height: u32) {
    let (a, b, x, y) = match turn & 3 {
        0 => (1, 0, 0, 0),
        1 => (0, 1, height, 0),
        2 => (-1, 0, width, height),
        _ => (0, -1, 0, width),
    };
    for value in [a << 16, b << 16, 0, -b << 16, a << 16, 0, (x << 16) as i32, (y << 16) as i32, 1 << 30] {
        word(out, value as u32);
    }
}

fn trak(id: u32, line: &Line, pieces: bool, enabled: bool, out: &mut Vec<u8>) {
    let track = &line.media.track;
    let video = line.setups().get(line.now).and_then(|s| s.video);
    boxed(out, b"trak", |out| {
        full(out, b"tkhd", 1, if enabled { 3 } else { 2 }, |out| {
            out.extend([0; 16]);
            word(out, id);
            word(out, 0);
            long(out, if pieces { 0 } else { line.late() + shown(line) });
            out.extend([0; 8]);
            half(out, 0);
            half(out, if line.video { 0 } else { 1 }); // The sounds are alternatives to each other.
            half(out, if line.video { 0 } else { 0x100 });
            half(out, 0);
            let (width, height) = video.map_or((0, 0), |v| {
                let (a, b) = v.display;
                ((u64::from(v.height) * u64::from(a) / u64::from(b.max(1))).min(0xffff) as u32, v.height)
            });
            matrix(out, track.turn, width, height);
            word(out, width << 16);
            word(out, height << 16);
        });
        // What is shown when: empty until the track starts, and without what is only decoded.
        let (late, media) = (line.late(), if line.video { line.base.map_or(0, |b| b.1 - b.0) } else { 0 });
        let mut edits = Vec::new();
        if late > SECOND / 1000 {
            edits.push((late, -1));
        }
        edits.push((if pieces { 0 } else { shown(line) }, media));
        if line.ahead.is_none() {
            boxed(out, b"edts", |out| {
                full(out, b"elst", 1, 0, |out| {
                    word(out, edits.len() as u32);
                    for (length, from) in edits {
                        long(out, length);
                        long(out, from);
                        word(out, 0x1_0000);
                    }
                });
            });
        }
        boxed(out, b"mdia", |out| {
            full(out, b"mdhd", 1, 0, |out| {
                out.extend([0; 16]);
                word(out, line.scale as u32);
                long(out, if pieces { 0 } else { line.end });
                let code = language(track.language.as_deref());
                half(out, code.iter().fold(0, |all, c| all << 5 | u32::from(c.wrapping_sub(0x60) & 31)));
                half(out, 0);
            });
            full(out, b"hdlr", 0, 0, |out| {
                word(out, 0);
                out.extend(if line.video { b"vide" } else { b"soun" });
                out.extend([0; 12]);
                out.extend(track.name.as_deref().unwrap_or_default().bytes().filter(|&b| b != 0));
                out.push(0);
            });
            boxed(out, b"minf", |out| {
                if line.video {
                    full(out, b"vmhd", 0, 1, |out| out.extend([0; 8]));
                } else {
                    full(out, b"smhd", 0, 0, |out| out.extend([0; 4]));
                }
                boxed(out, b"dinf", |out| {
                    full(out, b"dref", 0, 0, |out| {
                        word(out, 1);
                        full(out, b"url ", 0, 1, |_| {});
                    });
                });
                boxed(out, b"stbl", |out| table(line, pieces, out));
            });
        });
    });
}

fn runs<T: Copy>(out: &mut Vec<u8>, runs: &Runs<T>, value: impl Fn(T) -> u32) {
    word(out, runs.len() as u32);
    for run in runs {
        word(out, run.0);
        word(out, value(run.1));
    }
}

fn table(line: &Line, pieces: bool, out: &mut Vec<u8>) {
    let setups = if pieces { &line.setups()[line.now..=line.now] } else { line.setups() };
    full(out, b"stsd", 0, 0, |out| {
        word(out, setups.len() as u32);
        setups.iter().for_each(|s| describe(line, s, out));
    });
    if pieces {
        for kind in [b"stts", b"stsc", b"stco"] {
            full(out, kind, 0, 0, |out| word(out, 0));
        }
        return full(out, b"stsz", 0, 0, |out| out.extend([0; 8]));
    }
    full(out, b"stts", 0, 0, |out| runs(out, &line.lengths, |v| v));
    if line.shifts.iter().any(|s| s.1 != 0) {
        full(out, b"ctts", u8::from(line.shifts.iter().any(|s| s.1 < 0)), 0, |out| runs(out, &line.shifts, |v| v as u32));
    }
    if line.keys.len() < line.sizes.len() {
        full(out, b"stss", 0, 0, |out| {
            word(out, line.keys.len() as u32);
            line.keys.iter().for_each(|&k| word(out, k));
        });
    }
    full(out, b"stsz", 0, 0, |out| {
        word(out, 0);
        word(out, line.sizes.len() as u32);
        line.sizes.iter().for_each(|&s| word(out, s));
    });
    full(out, b"stsc", 0, 0, |out| {
        let mut rows = Vec::new();
        for (at, &(_, count, setup)) in line.chunks.iter().enumerate() {
            if rows.last().is_none_or(|&(_, c, s)| (c, s) != (count, setup)) {
                rows.push((at as u32, count, setup));
            }
        }
        word(out, rows.len() as u32);
        for (at, count, setup) in rows {
            [at + 1, count, setup + 1].into_iter().for_each(|v| word(out, v));
        }
    });
    let far = line.chunks.last().is_some_and(|c| c.0 > u32::MAX.into());
    full(out, if far { b"co64" } else { b"stco" }, 0, 0, |out| {
        word(out, line.chunks.len() as u32);
        for chunk in &line.chunks {
            if far { long(out, chunk.0 as i64) } else { word(out, chunk.0 as u32) }
        }
    });
}

fn describe(line: &Line, setup: &Setup, out: &mut Vec<u8>) {
    let codec = setup.codec.unwrap_or(line.media.track.codec);
    let kind = match codec {
        Codec::H264 => b"avc1",
        Codec::Hevc => b"hvc1",
        Codec::Mpeg2Video => b"mp4v",
        Codec::Ac3 => b"ac-3",
        Codec::Eac3 => b"ec-3",
        _ => b"mp4a",
    };
    // Bits per second, on average.
    let pace = (line.bytes as f64 * 8.0 * line.scale as f64 / line.end.max(1) as f64) as u32;
    boxed(out, kind, |out| {
        out.extend([0, 0, 0, 0, 0, 0, 0, 1]);
        if let Some(video) = setup.video {
            out.extend([0; 16]);
            half(out, video.width);
            half(out, video.height);
            word(out, 0x48_0000);
            word(out, 0x48_0000);
            word(out, 0);
            half(out, 1);
            out.extend([0; 32]);
            half(out, 24);
            half(out, 0xffff);
        } else {
            let audio = setup.audio.unwrap_or(crate::demux::AudioInfo { rate: 0, channels: 2, bits: 16 });
            out.extend([0; 8]);
            half(out, audio.channels);
            half(out, 16);
            word(out, 0);
            word(out, if audio.rate > 0xffff { 0 } else { audio.rate << 16 });
        }
        match codec {
            Codec::H264 => boxed(out, b"avcC", |out| out.extend(&setup.private)),
            Codec::Hevc => boxed(out, b"hvcC", |out| out.extend(&setup.private)),
            Codec::Ac3 => boxed(out, b"dac3", |out| out.extend(&setup.private)),
            Codec::Eac3 => boxed(out, b"dec3", |out| out.extend(&setup.private)),
            Codec::Mpeg2Video => {
                // Without the extension it is MPEG-1.
                let first = !setup.private.windows(4).any(|w| w == [0, 0, 1, 0xb5]);
                esds(out, if first { 0x6a } else { 0x61 }, 4, pace, &setup.private);
            }
            Codec::Aac => esds(out, 0x40, 5, pace, &setup.private),
            _ => esds(out, if setup.audio.is_some_and(|a| a.rate < 32_000) { 0x69 } else { 0x6b }, 5, pace, &[]),
        }
        if let Some(video) = setup.video {
            looks(video, setup.colour, out);
        }
    });
}

/// The shape of the pixels, and the colors.
fn looks(video: VideoInfo, colour: Option<ColourInfo>, out: &mut Vec<u8>) {
    let (a, b) = (u64::from(video.display.0) * u64::from(video.height), u64::from(video.display.1) * u64::from(video.width));
    if let Some((a, b)) = crate::demux::mp4::shorten(a, b).filter(|s| s.0 != s.1) {
        boxed(out, b"pasp", |out| {
            word(out, a);
            word(out, b);
        });
    }
    let Some(colour) = colour else { return };
    boxed(out, b"colr", |out| {
        out.extend(b"nclx");
        [colour.primaries, colour.transfer, colour.matrix].into_iter().for_each(|v| half(out, v.into()));
        out.push(if colour.full_range == Some(true) { 0x80 } else { 0 });
    });
    if let Some(m) = colour.mastering {
        boxed(out, b"mdcv", |out| {
            let [red, green, blue] = m.primaries;
            for (x, y) in [green, blue, red, m.white] {
                half(out, x.into());
                half(out, y.into());
            }
            word(out, m.brightest);
            word(out, m.darkest);
        });
    }
    if let Some((most, average)) = colour.light {
        boxed(out, b"clli", |out| {
            half(out, most.into());
            half(out, average.into());
        });
    }
}

/// What `mp4a` and `mp4v` really are (ISO 14496-1, 7.2.6).
fn esds(out: &mut Vec<u8>, object: u8, stream: u8, pace: u32, private: &[u8]) {
    let part = |tag: u8, body: Vec<u8>| {
        let size = body.len() as u32;
        let mut part = vec![tag, 0x80 | (size >> 21) as u8, 0x80 | (size >> 14) as u8, 0x80 | (size >> 7) as u8, (size & 127) as u8];
        part.extend(body);
        part
    };
    full(out, b"esds", 0, 0, |out| {
        let mut decoder = vec![object, stream << 2 | 1, 0, 0, 0];
        decoder.extend(pace.to_be_bytes());
        decoder.extend(pace.to_be_bytes());
        if !private.is_empty() {
            decoder.extend(part(5, private.to_vec()));
        }
        out.extend(part(3, [vec![0, 0, 0], part(4, decoder), part(6, vec![2])].concat()));
    });
}

/// The table of one fragment. The content lies right after, track by track.
pub fn moof(count: u32, lines: &[&Line], out: &mut Vec<u8>) {
    if !lines.iter().any(|l| l.listed && !l.ready.is_empty()) {
        return;
    }
    let from = out.len();
    // Where each track writes where the content is, and how far into it.
    let mut places = Vec::new();
    boxed(out, b"moof", |out| {
        full(out, b"mfhd", 0, 0, |out| word(out, count));
        let mut inside = 0;
        for (at, line) in lines.iter().enumerate() {
            if line.listed && !line.ready.is_empty() {
                boxed(out, b"traf", |out| {
                    full(out, b"tfhd", 0, 0x02_0020, |out| {
                        word(out, at as u32 + 1);
                        word(out, ALONE);
                    });
                    full(out, b"tfdt", 1, 0, |out| long(out, line.begins + line.ahead.unwrap_or(0) * line.scale / SECOND));
                    let flags = 0x301 | if line.video { 0xc00 } else { 0 };
                    full(out, b"trun", 1, flags, |out| {
                        word(out, line.ready.len() as u32);
                        places.push((out.len(), inside));
                        word(out, 0);
                        for e in &line.ready {
                            word(out, e.length);
                            word(out, e.size);
                            if line.video {
                                word(out, if e.key { ALONE } else { LEANS });
                                word(out, e.shift as u32);
                            }
                        }
                    });
                });
            }
            inside += line.data.len();
        }
    });
    let size = out.len() - from + 8;
    for (place, inside) in places {
        out[place..place + 4].copy_from_slice(&((size + inside) as u32).to_be_bytes());
    }
}
