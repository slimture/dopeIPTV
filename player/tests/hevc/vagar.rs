//! The ways in: the same film as a byte stream, in a transport stream and in
//! Matroska must give the same pictures.
use crate::tools::{self, bytes, decode, differ, kind, packet, packets, raw, run, units};
use dopeplayer::demux::mkv::MkvDemuxer;
use dopeplayer::demux::{Codec, Demuxer, Packet};
use dopeplayer::video::hevc::{Decoder, Frame};

const SOURCE: &str = "testsrc2=size=320x240:rate=25";

/// The same coded pictures in another format, without transcoding.
pub fn remux(input: &[u8], from: &str, to: &str) -> Vec<u8> {
    run("ffmpeg", &["-hide_banner", "-loglevel", "error", "-f", from, "-i", "pipe:0", "-c", "copy", "-f", to, "pipe:1"], input).0
}

/// The video track from a Matroska file: the track's settings and the packets.
pub fn matroska(file: &[u8]) -> (Vec<u8>, Vec<Packet>) {
    let mut demuxer = MkvDemuxer::new();
    // In pieces, as from the network.
    for piece in file.chunks(1000) {
        demuxer.push(piece);
    }
    demuxer.finish();
    let mut found = Vec::new();
    while let Some(packet) = demuxer.next_packet() {
        found.push(packet);
    }
    let track = demuxer.tracks().iter().find(|track| track.codec == Codec::Hevc).expect("inget HEVC-spår");
    found.retain(|packet| packet.track == track.id);
    (track.private.clone(), found)
}

/// Decodes access units where each NAL unit has its length before it.
fn samples(private: &[u8], samples: &[(Vec<u8>, Option<u64>)]) -> (Vec<Frame>, Decoder) {
    let mut decoder = Decoder::new();
    decoder.set_threads(tools::threads());
    assert!(decoder.configure(private), "inställningarna gick inte att läsa");
    let mut frames = Vec::new();
    for (sample, pts) in samples {
        decoder.push_sample(sample, *pts);
        frames.extend(std::iter::from_fn(|| decoder.next_frame()));
    }
    decoder.finish();
    frames.extend(std::iter::from_fn(|| decoder.next_frame()));
    (frames, decoder)
}

fn contents(frames: &[Frame]) -> Vec<Vec<u8>> {
    frames.iter().map(bytes).collect()
}

fn times(frames: &[Frame]) -> Vec<u64> {
    frames.iter().map(|frame| frame.pts.expect("bilden har ingen tid")).collect()
}

#[test]
fn matroska_ts_och_bytestrom() {
    let settings: [(&[&str], &str); 3] =
        [(&[], "bframes=3:keyint=10:hash=1"), (&["-pix_fmt", "yuv420p10le"], "bframes=4:b-pyramid=1:open-gop=1:keyint=8"), (&[], "bframes=0:repeat-headers=1:aud=1")];
    for (options, params) in settings {
        let file = tools::encode_as(SOURCE, 24, options, params, "matroska");
        let (facit, complaints) = raw(&file, "matroska", false);
        assert!(complaints.is_empty(), "{params}: FFmpeg klagar: {complaints}");

        let (private, found) = matroska(&file);
        assert_eq!(found.len(), 24, "{params}");
        let list: Vec<_> = found.iter().map(|packet| (packet.data.clone(), packet.pts)).collect();
        let (from_mkv, decoder) = samples(&private, &list);
        assert_eq!(from_mkv.len(), 24, "{params}");
        if let Some(difference) = differ(&from_mkv, &facit) {
            panic!("{params}, Matroska: {difference}");
        }
        assert!(from_mkv.iter().all(|frame| !frame.damaged), "{params}");
        assert_eq!((decoder.hash_mismatches, decoder.refused), (0, 0), "{params}");
        // The times come in display order, one picture at a time.
        let shown = times(&from_mkv);
        assert!(shown.windows(2).all(|pair| pair[1] == pair[0] + 3600), "{params}: {shown:?}");

        let ts = remux(&file, "matroska", "mpegts");
        let (from_ts, _) = decode(&packets(&ts));
        assert_eq!(contents(&from_ts), contents(&from_mkv), "{params}, TS");
        let shown = times(&from_ts);
        assert!(shown.windows(2).all(|pair| pair[1] == pair[0] + 3600), "{params}: {shown:?}");

        let stream = remux(&file, "matroska", "hevc");
        let (from_stream, _) = decode(&[packet(&stream)]);
        assert_eq!(contents(&from_stream), contents(&from_mkv), "{params}, byteström");
    }
}

/// HEVCDecoderConfigurationRecord (ISO/IEC 14496-15, 8.3.3.1) with one
/// list for each kind of parameters.
pub fn record(parameters: &[&[u8]], length: usize) -> Vec<u8> {
    let mut out = vec![1, 1, 0x60, 0, 0, 0, 0x90, 0, 0, 0, 0, 0, 93, 0xf0, 0, 0xfc, 0xfd, 0xf8, 0xf8, 0, 0];
    out.push(0x0c | (length as u8 - 1));
    let kinds: Vec<u8> = [32, 33, 34].into_iter().filter(|&wanted| parameters.iter().any(|unit| kind(unit) == wanted)).collect();
    out.push(kinds.len() as u8);
    for wanted in kinds {
        let of: Vec<_> = parameters.iter().filter(|unit| kind(unit) == wanted).collect();
        out.push(0x80 | wanted);
        out.extend((of.len() as u16).to_be_bytes());
        for unit in of {
            out.extend((unit.len() as u16).to_be_bytes());
            out.extend(*unit);
        }
    }
    out
}

#[test]
fn langder_om_en_tva_och_fyra_byte() {
    // Pictures so small that each NAL unit fits in a length of one byte.
    let ts = tools::encode("testsrc2=size=32x32:rate=25", 12, &[], "bframes=2:keyint=6:qp=45:info=0");
    let found = packets(&ts);
    let (whole, _) = decode(&found);
    assert_eq!(whole.len(), 12);
    let all: Vec<&[u8]> = found.iter().flat_map(|packet| units(&packet.data)).collect();
    assert!(all.iter().all(|unit| unit.len() < 256), "bilderna är för stora för provet");
    let parameters: Vec<&[u8]> = all.iter().copied().filter(|unit| (32..=34).contains(&kind(unit))).collect();
    assert!(parameters.len() >= 3);
    for length in [1, 2, 4] {
        // The parameters are only in the track's settings.
        let sample = |packet: &Packet| {
            let mut out = Vec::new();
            for unit in units(&packet.data).into_iter().filter(|unit| !(32..=34).contains(&kind(unit))) {
                out.extend(&(unit.len() as u32).to_be_bytes()[4 - length..]);
                out.extend(unit);
            }
            (out, packet.pts)
        };
        let list: Vec<_> = found.iter().map(sample).collect();
        let (frames, mut decoder) = samples(&record(&parameters, length), &list);
        assert_eq!(contents(&frames), contents(&whole), "längd {length}");
        assert_eq!(times(&frames), times(&whole), "längd {length}");
        assert_eq!(decoder.frontend().dropped, 0, "längd {length}");
    }
}

#[test]
fn en_enhet_i_taget() {
    // As when something other than us splits the stream: the NAL units come
    // one by one, and no one says where the pictures end.
    let ts = tools::encode(SOURCE, 16, &[], "bframes=3:keyint=8:slices=2");
    let found = packets(&ts);
    let (whole, _) = decode(&found);
    assert_eq!(whole.len(), 16);
    for told in [false, true] {
        let mut decoder = Decoder::new();
        let mut frames = Vec::new();
        for packet in &found {
            for unit in units(&packet.data) {
                decoder.push_nal(unit, packet.pts);
                frames.extend(std::iter::from_fn(|| decoder.next_frame()));
            }
            if told {
                decoder.end_of_access_unit();
                frames.extend(std::iter::from_fn(|| decoder.next_frame()));
            }
        }
        decoder.finish();
        frames.extend(std::iter::from_fn(|| decoder.next_frame()));
        assert_eq!(contents(&frames), contents(&whole), "slut utsagt: {told}");
        assert_eq!(times(&frames), times(&whole), "slut utsagt: {told}");
    }
}

#[test]
fn paket_som_ar_hela_bilder() {
    // In a transport stream each packet usually holds a whole picture. Whoever
    // knows it says so, and then the picture does not wait for the next packet.
    for (params, reordered) in [("bframes=0:keyint=8:slices=2", false), ("bframes=3:keyint=8", true)] {
        let found = packets(&tools::encode(SOURCE, 16, &[], params));
        let (whole, _) = decode(&found);
        assert_eq!((found.len(), whole.len()), (16, 16), "{params}");
        let mut decoder = Decoder::new();
        let mut frames = Vec::new();
        for (number, packet) in found.iter().enumerate() {
            decoder.push(packet);
            decoder.end_of_access_unit();
            frames.extend(std::iter::from_fn(|| decoder.next_frame()));
            // Without reordered pictures the picture comes at once.
            assert!(reordered || frames.len() == number + 1, "{params}: {} bilder efter paket {number}", frames.len());
        }
        decoder.finish();
        frames.extend(std::iter::from_fn(|| decoder.next_frame()));
        assert_eq!(contents(&frames), contents(&whole), "{params}");
        assert_eq!(times(&frames), times(&whole), "{params}");
        assert!(frames.iter().all(|frame| !frame.damaged), "{params}");
        assert_eq!(decoder.frontend().dropped, 0, "{params}");
    }
}

#[test]
fn paketens_granser_spelar_ingen_roll() {
    let stream = tools::encode_as(SOURCE, 12, &[], "bframes=2:keyint=6", "hevc");
    let (whole, _) = decode(&[packet(&stream)]);
    assert_eq!(whole.len(), 12);
    for size in [1, 2, 3, 5, 188, 4096] {
        let pieces: Vec<Packet> = stream.chunks(size).map(packet).collect();
        let (frames, _) = decode(&pieces);
        assert_eq!(contents(&frames), contents(&whole), "bitar om {size} byte");
    }
}
