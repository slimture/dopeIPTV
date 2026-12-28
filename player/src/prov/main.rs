//! Program för att prova spelaren. Själva spelaren är biblioteket.
mod app;
mod direkt;
mod rapport;
mod ui;
// Testerna läser också av skärmen.
#[allow(dead_code)]
mod window;

use app::open;
use dopeplayer::audio::{Sink, output::{self, Control, Output, Wishes}, decoder::{self, Decoder}, mp2::Format};
use dopeplayer::demux::{Codec, Demuxer, auto::Auto, ts::TsDemuxer};
use dopeplayer::video;
use std::fs::File;
use std::io::{BufWriter, Read, Write};

const USAGE: &str = "dopeplayer [FIL...] [--device UTGÅNG] [--hwdec auto|direct|yes|no]\n\
    dopeplayer FIL --wav UT.wav | --bild UT.y4m\n\
    dopeplayer --grafikkort [FIL] provar grafikkortet mot programvaran\n\
    dopeplayer --vaapi DEL GÅNGER provar en av strömmarna (från 1) eller en fil bara genom VA-API\n\
    dopeplayer --utgangar visar vad --device kan vara\n\
    FIL kan vara en adress (http, https, HLS) eller - för att läsa från ett rör. TS,\n\
    MKV och MP4, eller en kanallista i M3U. Utan FIL väljer du i fönstret.\n\
    Mellanslag pausar, vänster och höger spolar, upp och ner byter kanal, F ger\n\
    helskärm, L visar listan, I visar information, M stänger av ljudet, Q avslutar.";

fn main() {
    if let Err(error) = run() {
        eprintln!("{error}");
        std::process::exit(1);
    }
}

fn run() -> Result<(), String> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let [path, flag, out] = &args[..]
        && flag == "--bild"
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
        ["--grafikkort"] => rapport::all(),
        ["--grafikkort-del", part] => rapport::part(part),
        ["--vaapi", part, times] => rapport::vaapi(part, times),
        ["--grafikkort", path] => rapport::file(open(path)?),
        [path, "--wav", out] => write_sound(path, out),
        ["--utgangar"] => {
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
                    return Err("Ljudets format byts mitt i, det går inte i en WAV-fil".into());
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
        return Err(format!("Inget ljud vi kan spela. Spår: {:?}", demuxer.tracks()));
    };
    write_wav(wav, format, &samples)?;
    let seconds = samples.len() as f64 / format.channels as f64 / f64::from(format.rate);
    eprintln!("{seconds:.2} s ljud, {} avbrott i strömmen", demuxer.losses);
    Ok(())
}

/// Skriver bilden okomprimerad, till exempel för att visa den i mpv.
/// MPEG-2 och H.264, ur TS, MKV eller MP4. Av H.264 skrivs också bilder som
/// är märkta som skadade när inget helt har kommit på länge.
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
                // Bildens form anges som formen på en bildpunkt.
                let (w, h) = (f.aspect.0 as usize * f.height, f.aspect.1 as usize * f.width);
                writeln!(output, "YUV4MPEG2 W{} H{} F{}:{} A{w}:{h} C420mpeg2", f.width, f.height, f.rate.0, f.rate.1)
                    .map_err(|e| e.to_string())?;
            }
            if format != Some(f) {
                return Err("Bildens format byts mitt i, det går inte i en Y4M-fil".into());
            }
            output.write_all(b"FRAME\n").and_then(|()| picture.write(&mut output)).map_err(|e| format!("{out}: {e}"))?;
            count += 1;
            damaged += usize::from(picture.damaged);
        }
    }
    let Some(f) = format else {
        let tracks: Vec<Codec> = demuxer.tracks().iter().map(|t| t.codec).collect();
        return Err(format!("Ingen bild vi kan avkoda hittades. Spår: {tracks:?}"));
    };
    output.flush().map_err(|e| format!("{out}: {e}"))?;
    eprintln!("{count} bilder i {}x{}, {damaged} skadade", f.width, f.height);
    Ok(())
}

fn write_wav(path: &str, format: Format, samples: &[f32]) -> Result<(), String> {
    let bytes = samples.len() as u32 * 4;
    let frame = format.channels as u32 * 4;
    let mut data = Vec::with_capacity(44 + bytes as usize);
    data.extend_from_slice(b"RIFF");
    data.extend_from_slice(&(36 + bytes).to_le_bytes());
    data.extend_from_slice(b"WAVEfmt \x10\0\0\0\x03\0"); // 3: flyttal
    data.extend_from_slice(&(format.channels as u16).to_le_bytes());
    data.extend_from_slice(&format.rate.to_le_bytes());
    data.extend_from_slice(&(format.rate * frame).to_le_bytes());
    data.extend_from_slice(&(frame as u16).to_le_bytes());
    data.extend_from_slice(b"\x20\0data");
    data.extend_from_slice(&bytes.to_le_bytes());
    data.extend(samples.iter().flat_map(|s| s.to_le_bytes()));
    std::fs::write(path, data).map_err(|e| format!("{path}: {e}"))
}
