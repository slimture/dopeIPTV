use crate::common::ffmpeg;
use dopeplayer::audio::decoder::Decoder;
use dopeplayer::audio::mp2::Format;
use dopeplayer::demux::{Demuxer, Packet, Track, mkv::MkvDemuxer, mp4::Mp4Demuxer, ts::TsDemuxer};

/// Sweeps and noise, different in each channel, as the source for FFmpeg.
pub fn source(rate: u32, layout: &str, seconds: f32) -> String {
    let channels = match layout {
        "mono" => 1,
        "stereo" => 2,
        "2.1" | "3.0" | "3.0(back)" => 3,
        "4.0" | "quad" | "2.2" | "quad(side)" => 4,
        "5.0" | "5.0(side)" => 5,
        "5.1" | "5.1(side)" => 6,
        "6.1" | "7.0" => 7,
        "7.1" => 8,
        _ => panic!("{layout}"),
    };
    let one = |c: u32| {
        let sweep = rate / 8 / (c + 1);
        format!("0.4*sin(2*PI*({}*t+{sweep}*t*t))+0.15*(random({c})-0.5)*(1+sin(5*t))", 100 + 170 * c)
    };
    let sound: Vec<String> = (0..channels).map(one).collect();
    format!("aevalsrc={}:s={rate}:d={seconds}:c={layout}", sound.join("|"))
}

/// Sound from FFmpeg, in the format that `args` says.
pub fn encode(source: &str, args: &str) -> Vec<u8> {
    let args: Vec<&str> = args.split_whitespace().collect();
    ffmpeg(&[&["-f", "lavfi", "-i", source], &args[..]].concat(), &[])
}

pub fn doubles(raw: &[u8]) -> Vec<f64> {
    raw.chunks_exact(8).map(|b| f64::from_le_bytes(b.try_into().unwrap())).collect()
}

pub fn floats(raw: &[u8]) -> Vec<f32> {
    raw.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect()
}

#[allow(dead_code)]
pub fn ints(raw: &[u8]) -> Vec<i32> {
    raw.chunks_exact(4).map(|b| i32::from_le_bytes(b.try_into().unwrap())).collect()
}

/// The file's only track and its packets.
pub fn demux(file: &[u8], chunk: usize) -> (Track, Vec<Packet>) {
    let mut demuxer: Box<dyn Demuxer> = match file {
        [0x1a, 0x45, ..] => Box::new(MkvDemuxer::new()),
        [_, _, _, _, b'f', b't', b'y', b'p', ..] => Box::new(Mp4Demuxer::new()),
        _ => Box::new(TsDemuxer::new()),
    };
    let mut packets = Vec::new();
    for part in file.chunks(chunk) {
        demuxer.push(part);
        packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
    }
    demuxer.finish();
    packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
    (demuxer.tracks()[0].clone(), packets)
}

pub struct Played {
    pub format: Option<Format>,
    pub pcm: Vec<f32>,
    /// Where each frame started, and how many samples it had per channel.
    pub frames: Vec<(u64, usize)>,
    pub errors: Vec<String>,
}

/// As the player does: one packet at a time, and stereo out.
pub fn play_packets(track: &Track, packets: &[Packet]) -> Played {
    let mut decoder = Decoder::new(track.codec, &track.private).unwrap();
    let mut played = Played { format: None, pcm: Vec::new(), frames: Vec::new(), errors: Vec::new() };
    let mut take = |decoder: &mut Decoder, end: bool| {
        while let Some(sound) = decoder.next_frame(end) {
            match sound {
                Ok(sound) => {
                    played.frames.push((sound.position, sound.pcm.len() / sound.format.channels));
                    played.format = Some(sound.format);
                    played.pcm.extend(sound.pcm);
                }
                Err(error) => played.errors.push(error),
            }
        }
    };
    for packet in packets {
        if packet.discontinuity {
            decoder.reset();
        }
        decoder.push(&packet.data);
        take(&mut decoder, false);
    }
    take(&mut decoder, true);
    played
}

pub fn play(file: &[u8], chunk: usize) -> Played {
    let (track, packets) = demux(file, chunk);
    play_packets(&track, &packets)
}

/// The largest difference between two sounds.
#[allow(dead_code)]

pub fn worst(a: &[f32], b: &[f32]) -> f32 {
    a.iter().zip(b).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max)
}

pub struct Random(pub u32);

impl Random {
    pub fn next(&mut self) -> usize {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 17;
        self.0 ^= self.0 << 5;
        self.0 as usize
    }
}

/// Damages the packets but not the file around them. Gives at most as much sound as may come.
pub fn damage(track: &Track, packets: &[Packet], rounds: usize, most_per_packet: usize) {
    let mut random = Random(track.private.len() as u32 + 7);
    for round in 0..rounds {
        let mut broken = packets.to_vec();
        for packet in &mut broken {
            if random.next().is_multiple_of(3) || packet.data.is_empty() {
                continue;
            }
            for _ in 0..1 + random.next() % 8 {
                let at = random.next() % packet.data.len();
                // Often early in the frame, where it does the most damage.
                let at = if random.next().is_multiple_of(2) { at % 24.min(packet.data.len()) } else { at };
                packet.data[at] = random.next() as u8;
            }
            if random.next().is_multiple_of(10) {
                packet.data.truncate(random.next() % packet.data.len());
            }
        }
        let mut track = track.clone();
        if round % 4 == 3 && !track.private.is_empty() {
            let at = random.next() % track.private.len();
            track.private[at] ^= 1 << (random.next() % 8);
            if Decoder::new(track.codec, &track.private).is_err() {
                continue;
            }
        }
        let played = play_packets(&track, &broken);
        assert!(played.pcm.len() <= packets.len() * most_per_packet * 2, "{}", played.pcm.len());
        assert!(played.pcm.iter().all(|v| v.is_finite()));
    }
}

/// Writes bits with the most significant first.
#[derive(Default)]
pub struct Writer {
    pub data: Vec<u8>,
    pub bits: usize,
}

impl Writer {
    pub fn put(&mut self, value: u64, count: usize) {
        for n in (0..count).rev() {
            if self.bits.is_multiple_of(8) {
                self.data.push(0);
            }
            *self.data.last_mut().unwrap() |= ((value >> n & 1) as u8) << (7 - self.bits % 8);
            self.bits += 1;
        }
    }
}
