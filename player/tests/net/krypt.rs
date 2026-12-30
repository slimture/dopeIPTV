//! SAMPLE-AES in TS and plain audio. Encrypted here according to Apple's description, and ffmpeg is the
//! reference for it being done right.
use super::common::{Temp, ffmpeg};
use super::server::{Server, file, respond};
use super::hasty;
use dopeplayer::demux::{Codec, Demuxer, Packet, auto::Auto, ts::TsDemuxer, ts_write::TsWriter};
use dopeplayer::net::{Chunk, Feed, aes::Aes};
use std::collections::HashMap;

const KEY: [u8; 16] = *b"en nyckel, 16 b!";

/// Encrypts one block and skips `skip`, as long as more than `least` remains.
fn lock(iv: u128, data: &mut [u8], skip: usize, least: usize) {
    let (aes, mut before, mut at) = (Aes::new(&KEY), iv.to_be_bytes(), 0);
    while data.len() - at > least {
        let mixed: [u8; 16] = std::array::from_fn(|i| data[at + i] ^ before[i]);
        before = aes.lock(&mixed);
        data[at..at + 16].copy_from_slice(&before);
        at = (at + 16 + skip).min(data.len());
    }
}

fn picture(iv: u128, data: &[u8]) -> Vec<u8> {
    let starts: Vec<usize> = (0..data.len() - 3).filter(|&i| data[i..i + 3] == [0, 0, 1]).collect();
    let mut out = data[..starts[0]].to_vec();
    for (n, &from) in starts.iter().enumerate() {
        let to = starts.get(n + 1).map_or(data.len(), |&t| t - usize::from(data[t - 1] == 0));
        let mut nal = data[from + 3..to].to_vec();
        out.extend([0, 0, 1]);
        if matches!(nal[0] & 31, 1 | 5) && nal.len() > 48 {
            lock(iv, &mut nal[32..], 144, 16);
            let mut zeros = 0;
            for byte in nal {
                if zeros == 2 && byte <= 3 {
                    out.push(3);
                    zeros = 0;
                }
                zeros = if byte == 0 { zeros + 1 } else { 0 };
                out.push(byte);
            }
        } else {
            out.extend(nal);
        }
        out.extend_from_slice(&data[to..starts.get(n + 1).copied().unwrap_or(data.len())]);
    }
    out
}

fn sound(iv: u128, codec: Codec, data: &[u8]) -> Vec<u8> {
    let (mut out, mut at) = (data.to_vec(), 0);
    while at < out.len() {
        let (size, clear) = match codec {
            Codec::Aac => (usize::from(out[at + 3] & 3) << 11 | usize::from(out[at + 4]) << 3 | usize::from(out[at + 5] >> 5), 23),
            _ => (768, 16), // 192 kbit/s at 48 kHz.
        };
        lock(iv, &mut out[at + clear..at + size], 0, 15);
        at += size;
    }
    out
}

fn drain(demuxer: &mut dyn Demuxer) -> Vec<Packet> {
    std::iter::from_fn(|| demuxer.next_packet()).collect()
}

#[test]
fn sample_aes_i_ts_och_rent_ljud() {
    for (name, codec, given) in [("aac", Codec::Aac, true), ("ac3", Codec::Ac3, false), ("rent", Codec::Aac, true)] {
        let bare = name == "rent";
        let film = ffmpeg(
            &["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=6", "-f", "lavfi", "-i", "sine=duration=6:r=48000", "-g", "25",
                "-c:v", "libx264", "-preset", "veryfast", "-bf", "0", "-c:a", if codec == Codec::Aac { "aac" } else { "ac3" }, "-b:a", "192k", "-f", "mpegts"],
            &[],
        );
        let mut demuxer = TsDemuxer::new();
        demuxer.push(&film);
        demuxer.finish();
        let packets = drain(&mut demuxer);
        let (video, audio) = (demuxer.tracks()[0].id, demuxer.tracks()[1].id);
        // Three segments of two seconds, with the picture and the sound encrypted separately.
        let mut files = HashMap::from([("k".to_string(), KEY.to_vec())]);
        let line = if given { ",IV=0x000000000000000000000000000000ab" } else { "" };
        let mut list = format!("#EXTM3U\n#EXT-X-VERSION:5\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:7\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"k\"{line}\n");
        let start = packets.iter().filter_map(|p| p.pts).min().unwrap();
        let kind = if codec == Codec::Aac { 0xcf } else { 0xc1 };
        let mut writer = TsWriter::new(vec![(0xdb, Vec::new()), (kind, Vec::new())]);
        let mut want = Vec::new();
        for n in 0..3u64 {
            let iv = if given { 0xab } else { 7 + u128::from(n) };
            let mut out = Vec::new();
            if bare {
                out = [&b"ID3\x04\0\0\0\0\0\x3f"[..], b"PRIV\0\0\0\x35\0\0com.apple.streaming.transportStreamTimestamp\0", &(start + n * 180_000).to_be_bytes()].concat();
            } else {
                writer.tables(&mut out);
            }
            let keys: Vec<u64> = packets.iter().filter(|p| p.track == video).step_by(50).map(|p| p.pts.unwrap()).collect();
            for packet in &packets {
                // The pictures in decoding order, from one key frame to the next.
                let place = packets.iter().filter(|p| p.track == packet.track).position(|p| std::ptr::eq(p, packet)).unwrap() as u64;
                let mine = if packet.track == video { place / 50 == n } else { (packet.pts.unwrap() - start) / 180_000 == n };
                if !mine || bare && packet.track == video {
                    continue;
                }
                assert_eq!(keys.len(), 3);
                want.push(packet.clone());
                let data = if packet.track == video { picture(iv, &packet.data) } else { sound(iv, codec, &packet.data) };
                if bare { out.extend(data) } else { writer.packet((packet.track == audio) as usize, packet.pts, &data, &mut out) }
            }
            files.insert(format!("{n}"), out);
            list += &format!("#EXTINF:2,\n{n}\n");
        }
        list += "#EXT-X-ENDLIST\n";
        files.insert("m".into(), list.into_bytes());

        // The sound is split differently into packets, so the content is compared in one piece.
        let join = |packets: &[Packet], sound: bool| -> Vec<u8> {
            packets.iter().filter(|p| (p.track == audio || bare) == sound).flat_map(|p| p.data.clone()).collect()
        };
        let folder = Temp::new(&format!("sample-{name}"));
        std::fs::create_dir_all(&folder.0).unwrap();
        for (file, data) in &files {
            let ending = if file == "m" { ".m3u8" } else if file == "k" { "" } else if bare { ".aac" } else { ".ts" };
            let text = String::from_utf8(data.clone()).unwrap_or_default();
            let data = if file == "m" { (0..3).fold(text, |t, n| t.replace(&format!("\n{n}\n"), &format!("\n{n}{}\n", if bare { ".aac" } else { ".ts" }))).into_bytes() } else { data.clone() };
            std::fs::write(format!("{}/{file}{ending}", folder.0), data).unwrap();
        }
        let path = format!("{}/m.m3u8", folder.0);
        let theirs = |map: &str, format: &str| ffmpeg(&["-loglevel", "fatal", "-allowed_extensions", "ALL", "-i", &path, "-map", map, "-c", "copy", "-f", format], &[]);
        let format = if codec == Codec::Aac { "adts" } else { "ac3" };
        // Around the ends of the segments ffmpeg changes key too early, so only the first is compared.
        for (map, format, sound) in [("0:a", format, true), ("0:v", "h264", false)].into_iter().take(2 - usize::from(bare)) {
            let first: Vec<Packet> = want.iter().filter(|p| p.pts.unwrap() < start + 150_000).cloned().collect();
            let right = join(&first, sound);
            assert!(right.len() > 10_000 && theirs(map, format).starts_with(&right), "{name}: ffmpeg {map}");
        }
        std::fs::remove_dir_all(&folder.0).unwrap();

        let server = Server::single(move |r, s| match files.get(&r.path[1..]) {
            Some(data) => file(r, s, data),
            None => respond(s, "404 Not Found", "", b""),
        });
        let mut feed = Feed::new(&server.url("/m"), hasty()).unwrap();
        let mut demuxer = Auto::new(None, Default::default());
        let (mut ours, mut part) = (Vec::new(), vec![0; 10_000]);
        loop {
            match feed.read(&mut part).unwrap() {
                Chunk::Data(count) => demuxer.push(&part[..count]),
                Chunk::Key(secret) => {
                    assert_eq!(format!("{secret:?}"), "Some(Secret)");
                    demuxer.unlock(secret);
                }
                Chunk::Segment => demuxer.boundary(),
                Chunk::End => break demuxer.finish(),
                _ => {}
            }
            ours.extend(drain(&mut demuxer));
        }
        ours.extend(drain(&mut demuxer));
        let ours: Vec<Packet> = ours.into_iter().map(|p| Packet { track: if p.track == TsWriter::id(0) { video } else { audio }, ..p }).collect();
        assert!(join(&ours, true) == join(&want, true), "{name}: ljudet");
        assert!(bare || join(&ours, false) == join(&want, false), "{name}: bilden");
        assert!(ours.iter().all(|p| !p.discontinuity) && (server.most_open(), server.refused()) == (1, 0));
    }
}
