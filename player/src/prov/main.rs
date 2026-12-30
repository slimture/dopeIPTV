//! Program for testing the player. The player itself is the library.
mod app;
mod direkt;
mod rapport;
mod ui;
// The tests also read back the screen.
#[allow(dead_code)]
mod window;

use app::open;
use dopeplayer::audio::{Sink, output::{self, Control, Output, Wishes}, decoder::{self, Decoder}, mp2::Format};
use dopeplayer::demux::{Codec, Demuxer, auto::Auto, ts::TsDemuxer};
use dopeplayer::video;
use std::fs::File;
use std::io::{BufWriter, Read, Write};

const USAGE: &str = "dopeplayer [FILE...] [--device OUTPUT] [--hwdec auto|direct|yes|no]\n\
    dopeplayer FILE --wav OUT.wav | --picture OUT.y4m\n\
    dopeplayer --gpu [FILE] tests the GPU against the software\n\
    dopeplayer --vaapi PART TIMES tests one of the streams (from 1) or a file only through VA-API\n\
    dopeplayer --outputs shows what --device can be\n\
    FILE can be an address (http, https, HLS) or - to read from a pipe. TS,\n\
    MKV and MP4, or a channel list in M3U. Without FILE you choose in the window.\n\
    Space pauses, left and right seek, up and down change channel, F gives\n\
    full screen, L shows the list, I shows information, M mutes the sound, Q quits.";

fn main() {
    // As the player's own setting "message-language", from the language of the terminal.
    let language = ["LC_ALL", "LC_MESSAGES", "LANG"].iter().find_map(|name| std::env::var(name).ok().filter(|v| !v.is_empty()));
    dopeplayer::swedish::choose(language.is_some_and(|l| l.starts_with("sv")));
    if let Err(error) = run() {
        eprintln!("{}", dopeplayer::swedish::say(&error));
        std::process::exit(1);
    }
}

fn run() -> Result<(), String> {
    // The Swedish names of the flags came first, and still work.
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let [path, flag, out] = &args[..]
        && matches!(&flag[..], "--picture" | "--bild")
    {
        return write_pictures(path, out);
    }
    let mut args = args;
    let mut hwdec = video::card::Choice::No;
    if let Some(at) = args.iter().position(|a| a == "--hwdec") {
        hwdec = args.get(at + 1).and_then(|value| video::card::Choice::parse(value)).ok_or(USAGE)?;
        args.drain(at..at + 2);
    }
    match args.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        ["--gpu" | "--grafikkort"] => rapport::all(),
        ["--grafikkort-del", part] => rapport::part(part),
        ["--vaapi", part, times] => rapport::vaapi(part, times),
        ["--gpu" | "--grafikkort", path] => rapport::file(open(path)?),
        [path, "--wav", out] => write_sound(path, out),
        ["--outputs" | "--utgangar"] => {
            output::devices().iter().for_each(|d| println!("{}\t{} ({} kanaler)", d.id, d.name, d.channels));
            Ok(())
        }
        [ref paths @ .., "--device", device] if usable(paths) => app::run(paths, device, card, hwdec),
        ref paths if usable(paths) => app::run(paths, "default", card, hwdec),
        _ => Err(USAGE.into()),
    }
}

fn card(device: &str) -> Box<dyn Sink> {
    Box::new(Output::new(Control::new(Wishes { device: device.into(), ..Wishes::default() })))
}

fn usable(paths: &[&str]) -> bool {
    !paths.iter().any(|p| p.starts_with("--"))
}

fn write_sound(path: &str, wav: &str) -> Result<(), String> {
    let mut input = open(path)?;
    let mut format = None;
    let mut samples = Vec::new();
    let mut demuxer = TsDemuxer::new();
    let mut decoder = None;
    let mut chosen = None;
    let mut chunk = vec![0; 64 * 1024];
    loop {
        let count = input.read(&mut chunk).map_err(|e| e.to_string())?;
        if count == 0 {
            demuxer.finish();
        } else {
            demuxer.push(&chunk[..count]);
        }
        if chosen.is_none() {
            if let Some(track) = demuxer.tracks().iter().find(|t| decoder::can_play(t.codec)) {
                chosen = Some(track.id);
                decoder = Some(Decoder::new(track.codec, &track.private)?);
            }
        }
        while let Some(packet) = demuxer.next_packet() {
            let Some(decoder) = decoder.as_mut().filter(|_| Some(packet.track) == chosen) else { continue };
            if packet.discontinuity {
                decoder.reset();
            }
            decoder.push(&packet.data);
            while let Some(sound) = decoder.next_frame(false) {
                let sound = sound?;
                if *format.get_or_insert(sound.format) != sound.format {
                    return Err("The sound changes format midway, that does not work in a WAV file".into());
                }
                samples.extend(sound.pcm);
            }
        }
        if count == 0 {
            break;
        }
    }
    while let Some(sound) = decoder.as_mut().and_then(|d| d.next_frame(true)) {
        let sound = sound?;
        format.get_or_insert(sound.format);
        samples.extend(sound.pcm);
    }
    let Some(format) = format else {
        return Err(format!("No sound we can play. Tracks: {:?}", demuxer.tracks()));
    };
    write_wav(wav, format, &samples)?;
    let seconds = samples.len() as f64 / format.channels as f64 / f64::from(format.rate);
    eprintln!("{seconds:.2} s of sound, {} interruptions in the stream", demuxer.losses);
    Ok(())
}

/// Writes the picture uncompressed, for example to show it in mpv.
/// MPEG-2 and H.264, from TS, MKV or MP4. For H.264, pictures marked as
/// damaged are also written when nothing whole has come for a long time.
fn write_pictures(path: &str, out: &str) -> Result<(), String> {
    let mut input = open(path)?;
    let mut output = BufWriter::new(File::create(out).map_err(|e| format!("{out}: {e}"))?);
    let mut demuxer = Auto::new(None, Default::default());
    let mut decoder: Option<(u32, video::Decoder)> = None;
    let mut format = None;
    let (mut count, mut damaged) = (0, 0);
    let mut chunk = vec![0; 64 * 1024];
    let mut end = false;
    while !end {
        let size = input.read(&mut chunk).map_err(|e| e.to_string())?;
        end = size == 0;
        if end {
            demuxer.finish();
        }
        demuxer.push(&chunk[..size]);
        while let Some(packet) = demuxer.next_packet() {
            if decoder.is_none() {
                let track = demuxer.tracks().iter().find(|t| video::Decoder::can_play(t.codec));
                decoder = track.and_then(|t| Some((t.id, video::Decoder::new(t.codec, &t.private)?)));
            }
            if let Some((track, decoder)) = &mut decoder
                && *track == packet.track
            {
                decoder.push(&packet);
            }
        }
        if end && let Some((_, decoder)) = &mut decoder {
            decoder.finish();
        }
        while let Some(picture) = decoder.as_mut().and_then(|(_, d)| d.next_picture(end)) {
            let f = picture.format;
            if format.is_none() {
                format = Some(f);
                // The shape of the picture is given as the shape of a pixel.
                let (w, h) = (f.aspect.0 as usize * f.height, f.aspect.1 as usize * f.width);
                writeln!(output, "YUV4MPEG2 W{} H{} F{}:{} A{w}:{h} C420mpeg2", f.width, f.height, f.rate.0, f.rate.1)
                    .map_err(|e| e.to_string())?;
            }
            if format != Some(f) {
                return Err("The picture changes format midway, that does not work in a Y4M file".into());
            }
            output.write_all(b"FRAME\n").and_then(|()| picture.write(&mut output)).map_err(|e| format!("{out}: {e}"))?;
            count += 1;
            damaged += usize::from(picture.damaged);
        }
    }
    let Some(f) = format else {
        let tracks: Vec<Codec> = demuxer.tracks().iter().map(|t| t.codec).collect();
        return Err(format!("No picture we can decode was found. Tracks: {tracks:?}"));
    };
    output.flush().map_err(|e| format!("{out}: {e}"))?;
    eprintln!("{count} pictures of {}x{}, {damaged} damaged", f.width, f.height);
    Ok(())
}

fn write_wav(path: &str, format: Format, samples: &[f32]) -> Result<(), String> {
    let bytes = samples.len() as u32 * 4;
    let frame = format.channels as u32 * 4;
    let mut data = Vec::with_capacity(44 + bytes as usize);
    data.extend_from_slice(b"RIFF");
    data.extend_from_slice(&(36 + bytes).to_le_bytes());
    data.extend_from_slice(b"WAVEfmt \x10\0\0\0\x03\0"); // 3: floating point
    data.extend_from_slice(&(format.channels as u16).to_le_bytes());
    data.extend_from_slice(&format.rate.to_le_bytes());
    data.extend_from_slice(&(format.rate * frame).to_le_bytes());
    data.extend_from_slice(&(frame as u16).to_le_bytes());
    data.extend_from_slice(b"\x20\0data");
    data.extend_from_slice(&bytes.to_le_bytes());
    data.extend(samples.iter().flat_map(|s| s.to_le_bytes()));
    std::fs::write(path, data).map_err(|e| format!("{path}: {e}"))
}
