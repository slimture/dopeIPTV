//! Broken streams. Whatever comes in, we must not crash, hang
//! or grow without limit, and what comes out must be consistent.
use crate::random;
use crate::tools::{self, Output, Random};
use crate::writer;
use crate::x264;
use dopeplayer::demux::Packet;
use dopeplayer::video::h264::sps::Sps;
use dopeplayer::video::h264::{Decoder, Event, Frontend, Trust};
use std::collections::HashMap;
use std::sync::OnceLock;

const SEED: u64 = 0x5eed_0bad_f00d_2026;

/// Small streams from libx264, as NAL units without start codes.
fn encoded() -> &'static [Vec<Vec<u8>>] {
    static STREAMS: OnceLock<Vec<Vec<Vec<u8>>>> = OnceLock::new();
    STREAMS.get_or_init(|| {
        let pyramid = "b-pyramid=normal:open-gop=1:keyint=12:min-keyint=12:scenecut=0:ref=4:slices=2:weightp=2";
        let options: [&[&str]; 3] = [
            &["-bf", "3", "-x264-params", pyramid],
            &["-flags", "+ilme+ildct", "-x264-params", "bframes=2:ref=3:keyint=15"],
            &["-profile:v", "baseline", "-x264-params", "ref=3:keyint=20:slices=3"],
        ];
        let stream = |options: &&[&str]| {
            let packets = tools::packets(&tools::encode("testsrc2=size=64x64:rate=25", 40, options));
            let bytes: Vec<u8> = packets.iter().flat_map(|p| p.data.iter().copied()).collect();
            tools::units(&bytes).into_iter().map(<[u8]>::to_vec).collect()
        };
        options.iter().map(stream).collect()
    })
}

/// A stream to start from: encoded by libx264, with random headers, or
/// with random headers where the pictures still follow each other.
fn source(r: &mut Random) -> Vec<Vec<u8>> {
    match r.below(10) {
        0..=2 => encoded()[r.below(3)].clone(),
        3..=4 => {
            let groups = 1 + r.below(12);
            random::stream(r, groups).0
        }
        _ => {
            let mut nals = Vec::new();
            for _ in 0..1 + r.below(3) {
                let pictures = 1 + r.below(40);
                nals.extend(random::sequence(r, pictures));
            }
            nals
        }
    }
}

/// Damages the stream in one place.
fn damage(r: &mut Random, nals: &mut Vec<Vec<u8>>) {
    if nals.is_empty() {
        return;
    }
    let at = r.below(nals.len());
    let length = nals[at].len();
    match r.below(14) {
        // Bits flip, mostly at the start where the header is.
        0..=4 if length > 0 => {
            let reach = if r.below(4) > 0 { length.min(40) } else { length };
            for _ in 0..1 + r.below(3) {
                let bit = r.below(8 * reach);
                nals[at][bit / 8] ^= 0x80 >> (bit % 8);
            }
        }
        // A byte becomes anything.
        5 if length > 0 => nals[at][r.below(length.min(40))] = r.below(256) as u8,
        // The unit ends early.
        6 => nals[at].truncate(r.below(length + 1)),
        // The unit disappears, comes twice or changes place.
        7 => drop(nals.remove(at)),
        8 => nals.insert(at, nals[at].clone()),
        9 => {
            let other = r.below(nals.len());
            nals.swap(at, other);
        }
        // A unit from another stream.
        10 => {
            let from = &encoded()[r.below(3)];
            nals.insert(at, from[r.below(from.len())].clone());
        }
        // Other parameters than the stream's own.
        11 => {
            let (sps, lists) = random::sps(r);
            nals.insert(at, writer::sps(&sps, &lists));
        }
        12 => {
            let (sps, _) = random::sps(r);
            let (pps, lists, extension) = random::pps(r, &sps);
            nals.insert(at, writer::pps(&pps, &sps, &lists, extension));
        }
        // Garbage.
        _ => {
            let garbage = (0..r.below(60)).map(|_| r.below(256) as u8).collect();
            nals.insert(at, garbage);
        }
    }
}

fn packet(data: &[u8], pts: Option<u64>, discontinuity: bool) -> Packet {
    Packet { track: 0, pts, discontinuity, data: data.to_vec(), ..Packet::default() }
}

/// Feeds the stream in one of several ways, with random times and gaps.
fn feed(r: &mut Random, nals: &[Vec<u8>]) -> Output {
    let mut frontend = Frontend::new();
    if r.below(4) == 0 {
        frontend.patience = r.below(4) as u32;
    }
    let mut events = Vec::new();
    let mut clock = 0;
    let mut time = |r: &mut Random| {
        clock += r.below(4000) as u64;
        (r.below(8) > 0).then_some(clock)
    };
    let mut drain = |frontend: &mut Frontend| events.extend(std::iter::from_fn(|| frontend.next()));
    match r.below(3) {
        // A byte stream, cut anywhere.
        0 => {
            let stream = writer::stream(nals);
            let mut rest = &stream[..];
            while !rest.is_empty() {
                let most = [8, 200, 4000][r.below(3)];
                let (data, after) = rest.split_at((1 + r.below(most)).min(rest.len()));
                frontend.push(&packet(data, time(r), r.below(40) == 0));
                drain(&mut frontend);
                rest = after;
            }
        }
        // Packets that end between two units, as in a transport stream.
        1 => {
            let mut rest = nals;
            while !rest.is_empty() {
                let (units, after) = rest.split_at((1 + r.below(4)).min(rest.len()));
                frontend.push(&packet(&writer::stream(units), time(r), r.below(20) == 0));
                drain(&mut frontend);
                rest = after;
            }
        }
        // Unit by unit.
        _ => {
            for nal in nals {
                match r.below(30) {
                    0 => frontend.discontinuity(),
                    1..=6 => frontend.end_of_access_unit(),
                    _ => {}
                }
                frontend.push_nal(nal, time(r));
                drain(&mut frontend);
            }
        }
    }
    frontend.finish();
    drain(&mut frontend);
    Output { events, frontend }
}

/// What the rounds gave, so that the test does not pass while idling.
#[derive(Debug, Default)]
struct Totals {
    pictures: usize,
    fields: usize,
    shown: usize,
    safe: usize,
    broken: usize,
    /// Most surfaces at once, and most beyond the size of the picture buffer.
    surfaces: usize,
    beyond: usize,
    dropped: u64,
    losses: u64,
    skipped: u64,
    overflows: u64,
}

/// What must hold whatever came in. `units` and `bytes` are how
/// much was fed in.
fn sane(output: &Output, units: usize, bytes: usize, totals: &mut Totals) {
    // The lives of the surfaces and the contents of the lists.
    x264::events(output);
    // The surfaces that exist: time, worst level and number of fields.
    let mut live: HashMap<u32, (Option<u64>, Trust, u32)> = HashMap::new();
    let (mut pictures, mut data) = (0, 0);
    for event in &output.events {
        match event {
            Event::Decode(p) => {
                assert!(!p.new_sequence || live.is_empty(), "en ny sekvens börjar med gamla ytor kvar");
                for frame in p.refs.iter().filter(|f| !f.non_existing) {
                    assert!(live.contains_key(&frame.id), "referensen {} har ingen yta", frame.id);
                }
                assert!(!p.slices.is_empty(), "a picture without slices");
                for slice in &p.slices {
                    let nal = &p.data[slice.nal.clone()];
                    assert_eq!(p.data[slice.nal.start - 3..slice.nal.start], [0, 0, 1]);
                    assert_eq!((nal[0] & 31, slice.header.idr), (if p.idr { 5 } else { 1 }, p.idr));
                    assert!(slice.header.same_picture(&p.slices[0].header, &p.sps), "skivor ur olika bilder");
                    // The header ends inside the unit.
                    let end = slice.header.header_bits + 8 * slice.header.header_escapes;
                    assert!(end as usize <= 8 * nal.len(), "huvudet slutar efter enheten");
                }
                let surface = live.entry(p.id).or_insert((p.pts, p.trust, 0));
                *surface = (surface.0, surface.1.min(p.trust), surface.2 + 1);
                assert!(surface.2 <= 2, "tre fält i en bild");
                // The picture buffer and the picture being decoded, never more.
                let size = p.sps.dpb_frames() as usize;
                assert!(live.len() <= size + 1, "{} ytor med ett bildminne på {size}", live.len());
                totals.surfaces = totals.surfaces.max(live.len());
                totals.beyond = totals.beyond.max(live.len().saturating_sub(size));
                totals.fields += usize::from(p.second_field);
                totals.safe += usize::from(p.trust == Trust::Safe);
                totals.broken += usize::from(p.trust == Trust::Broken);
                pictures += 1;
                data += p.data.len();
            }
            Event::Show(shown) => {
                let (pts, trust, fields) = live[&shown.id];
                assert_eq!((shown.pts, shown.trust), (pts, trust), "yta {}", shown.id);
                assert_eq!(shown.poc.iter().flatten().count() as u32, if shown.field_coded { fields } else { 2 });
                totals.shown += 1;
            }
            Event::Free(id) => drop(live.remove(id)),
        }
    }
    // Nothing comes out that did not come in.
    assert!(pictures <= units && data <= bytes + 3 * units, "{pictures} bilder om {data} byte ur {units} enheter om {bytes} byte");
    totals.pictures += pictures;
    totals.dropped += output.frontend.dropped;
    totals.losses += output.frontend.losses;
    totals.skipped += output.frontend.skipped;
    totals.overflows += output.frontend.overflows();
}

/// One round: a stream, damaged and fed in a random way.
fn round(n: u64, totals: &mut Totals) {
    let mut r = Random::round(SEED, n);
    let mut nals = source(&mut r);
    // Every eighth stream may stay as it is.
    if r.below(8) > 0 {
        for _ in 0..1 + r.below(6) {
            damage(&mut r, &mut nals);
        }
    }
    let output = feed(&mut r, &nals);
    let stream = writer::stream(&nals);
    let units = tools::units(&stream).len().max(nals.len());
    sane(&output, units, stream.len(), totals);
    // The same bytes must give the same pictures however they are cut, when nothing in
    // the packets tells them apart.
    if n % 4 == 0 {
        let whole = tools::decode(&[packet(&stream, None, false)]);
        let mut pieces = Vec::new();
        let mut rest = &stream[..];
        while !rest.is_empty() {
            let (data, after) = rest.split_at((1 + r.below(300)).min(rest.len()));
            pieces.push(packet(data, None, false));
            rest = after;
        }
        let split = tools::decode(&pieces);
        assert_eq!(format!("{:?}", split.events), format!("{:?}", whole.events), "styckningen ändrade något");
        assert_eq!(split.frontend.dropped, whole.frontend.dropped);
    }
}

#[test]
fn trasiga_strommar() {
    // With H264_ROUND set only that round is run, for debugging, and with
    // H264_ROUNDS as many rounds as it says.
    let number = |name: &str| std::env::var(name).ok().map(|n| n.parse().expect("a number"));
    let rounds = number("H264_ROUNDS").unwrap_or(if cfg!(debug_assertions) { 1500 } else { 6000 });
    let only = number("H264_ROUND");
    let mut totals = Totals::default();
    for n in only.map_or(0..rounds, |n| n..n + 1) {
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| round(n, &mut totals)));
        if let Err(panic) = result {
            eprintln!("omgång {n} gick fel");
            std::panic::resume_unwind(panic);
        }
    }
    eprintln!("trasiga strömmar, {rounds} omgångar: {totals:?}");
    if only.is_none() && rounds >= 6000 {
        assert!(totals.pictures > 50_000 && totals.fields > 1000 && totals.safe > 10_000 && totals.broken > 10_000);
        assert!(totals.dropped > 5000 && totals.losses > 5000 && totals.skipped > 1000);
    }
}

/// Streams with real content for the whole decoder: both ways of
/// coding, fields and frames in the same picture, 8x8, ten bits and 4:2:2.
fn rich() -> &'static [Vec<Vec<u8>>] {
    static STREAMS: OnceLock<Vec<Vec<Vec<u8>>>> = OnceLock::new();
    STREAMS.get_or_init(|| {
        let options: [&[&str]; 5] = [
            &["-profile:v", "high", "-bf", "3", "-x264-params", "b-pyramid=normal:keyint=12:ref=4:slices=2:weightp=2:direct=temporal"],
            &["-profile:v", "high", "-flags", "+ilme+ildct", "-x264-params", "bframes=2:ref=3:keyint=15"],
            &["-profile:v", "main", "-coder", "0", "-flags", "+ilme+ildct", "-x264-params", "bframes=2:keyint=10:partitions=all"],
            &["-pix_fmt", "yuv422p10le", "-profile:v", "high422", "-flags", "+ilme+ildct", "-x264-params", "bframes=1:keyint=10"],
            &["-profile:v", "baseline", "-x264-params", "ref=3:keyint=20:slices=3:partitions=all"],
        ];
        let stream = |options: &&[&str]| {
            let packets = tools::packets(&tools::encode("testsrc2=size=96x80:rate=50,interlace", 30, options));
            let bytes: Vec<u8> = packets.iter().flat_map(|p| p.data.iter().copied()).collect();
            tools::units(&bytes).into_iter().map(<[u8]>::to_vec).collect()
        };
        options.iter().map(stream).collect()
    })
}

/// Damages the content of a slice, past the header.
fn deep(r: &mut Random, nals: &mut [Vec<u8>]) {
    let slices: Vec<usize> = (0..nals.len()).filter(|&i| nals[i].len() > 8 && matches!(nals[i][0] & 31, 1 | 5)).collect();
    if slices.is_empty() {
        return;
    }
    let nal = &mut nals[slices[r.below(slices.len())]];
    let length = nal.len();
    match r.below(6) {
        // Bits flip anywhere.
        0..=2 => {
            for _ in 0..1 + r.below(8) {
                let bit = r.below(8 * length);
                nal[bit / 8] ^= 0x80 >> (bit % 8);
            }
        }
        // A piece becomes zeros, ones or garbage.
        3 | 4 => {
            let from = r.below(length);
            let fill = r.below(3);
            for byte in &mut nal[from..(from + 1 + r.below(24)).min(length)] {
                *byte = [0, 0xff, r.below(256) as u8][fill];
            }
        }
        // The slice ends in the middle.
        _ => nal.truncate(4 + r.below(length - 4)),
    }
}

/// A sequence that has become huge is replaced by something small.
fn restrain(nals: &mut [Vec<u8>], untouched: &[Vec<u8>]) {
    for (at, nal) in nals.iter_mut().enumerate() {
        if nal.first().is_some_and(|b| b & 31 == 7) && Sps::parse(nal).is_ok_and(|sps| sps.mb_width() * sps.mb_height() > LARGEST) {
            *nal = untouched.get(at).filter(|n| n.first().is_some_and(|b| b & 31 == 7)).cloned().unwrap_or_default();
        }
    }
}

/// A stream with real content, damaged in a few places.
pub fn broken(r: &mut Random) -> Vec<Vec<u8>> {
    let mut nals = rich()[r.below(3)].clone();
    let untouched = nals.clone();
    for _ in 0..1 + r.below(4) {
        if r.below(3) == 0 { damage(r, &mut nals) } else { deep(r, &mut nals) }
    }
    restrain(&mut nals, &untouched);
    nals
}

/// A damaged sequence may not ask for larger pictures than this here: they
/// cost time and memory that belong in the test of the limits.
const LARGEST: u32 = 2048;

#[derive(Debug, Default)]
struct Decoded {
    streams: usize,
    pictures: usize,
    damaged: usize,
    concealed: u64,
    unsupported: usize,
    peak: usize,
}

/// One round through the whole decoder: a stream with real content,
/// damaged in a few places.
fn decoded_round(n: u64, totals: &mut Decoded) {
    let mut r = Random::round(SEED ^ 0xdec0de, n);
    let whole = r.below(10) == 0;
    let (mut nals, real) = match r.below(10) {
        0..=5 => (rich()[r.below(5)].clone(), true),
        6 | 7 => (encoded()[r.below(3)].clone(), true),
        _ => (source(&mut r), false),
    };
    let untouched = nals.clone();
    if !whole {
        for _ in 0..1 + r.below(6) {
            if r.below(3) == 0 { damage(&mut r, &mut nals) } else { deep(&mut r, &mut nals) }
        }
    }
    restrain(&mut nals, &untouched);
    let threads = [0, 0, 2, 5][r.below(4)];
    let stream = writer::stream(&nals);
    let ((pictures, damaged, stats), peak) = crate::limits::measured(|| {
        let mut decoder = Decoder::with_threads(threads);
        let (mut pictures, mut damaged) = (0, 0);
        let mut take = |output: dopeplayer::video::h264::Output| {
            pictures += 1;
            damaged += usize::from(output.damaged);
            // It must be possible to get the picture out whatever happened to it.
            let planes = output.planes();
            assert_eq!(planes.data[0].len(), planes.width * planes.height);
            if pictures % 7 == 0 {
                let picture = output.picture();
                let (light, (width, height)) = (picture.plane(0), picture.format.plane(0));
                assert_eq!((light.width, light.height), (width, height));
                let mut shown = Vec::new();
                picture.write(&mut shown).unwrap();
                assert_eq!(shown.len(), width * height + 2 * width.div_ceil(2) * height.div_ceil(2));
            }
        };
        let mut rest = &stream[..];
        while !rest.is_empty() {
            let most = [64, 1500, 20000][r.below(3)];
            let (data, after) = rest.split_at((1 + r.below(most)).min(rest.len()));
            decoder.push(&packet(data, None, !whole && r.below(200) == 0));
            while let Some(output) = decoder.poll() {
                take(output);
            }
            rest = after;
        }
        decoder.finish();
        while let Some(output) = decoder.next() {
            take(output);
        }
        assert_eq!(decoder.panics(), 0, "avkodaren gick sönder");
        (pictures, damaged, decoder.stats())
    });
    assert!(pictures <= nals.len(), "fler bilder än enheter");
    if whole && real {
        assert_eq!((damaged, stats.damaged, stats.unsupported), (0, 0, None), "en hel ström blev märkt som skadad: {:?}", stats.first_fault);
        assert!(pictures >= 30);
    }
    // The memory: the waiting pictures, the picture buffer and those in progress, and
    // nothing that grows with the length of the stream. A surface of this size
    // fits with a good margin in 4 kB per macroblock.
    let bound = 80 * LARGEST as usize * 4096 + 8 * stream.len();
    assert!(peak < bound, "{peak} byte som mest");
    totals.streams += 1;
    totals.pictures += pictures;
    totals.damaged += damaged;
    totals.concealed += stats.coverage.counts[37];
    totals.unsupported += usize::from(stats.unsupported.is_some());
    totals.peak = totals.peak.max(peak);
}

/// Runs `work` in its own thread and gives up if it does not finish: a
/// test that hangs must turn red, not stay there.
fn within(seconds: u64, work: impl FnOnce() + Send + 'static) {
    let (done, wait) = std::sync::mpsc::channel();
    let thread = std::thread::spawn(move || {
        work();
        let _ = done.send(());
    });
    match wait.recv_timeout(std::time::Duration::from_secs(seconds)) {
        Ok(()) => thread.join().unwrap(),
        Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => std::panic::resume_unwind(thread.join().unwrap_err()),
        Err(std::sync::mpsc::RecvTimeoutError::Timeout) => panic!("inte klar efter {seconds} sekunder: avkodaren hänger sig"),
    }
}

#[test]
fn trasiga_strommar_genom_avkodaren() {
    // H264_ROUND and H264_ROUNDS as in the test above.
    let number = |name: &str| std::env::var(name).ok().map(|n| n.parse().expect("a number"));
    let rounds = number("H264_ROUNDS").unwrap_or(400);
    let only = number("H264_ROUND");
    within(600, move || {
        let mut totals = Decoded::default();
        for n in only.map_or(0..rounds, |n| n..n + 1) {
            if std::env::var("H264_VERBOSE").is_ok() {
                eprintln!("omgång {n}");
            }
            let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| decoded_round(n, &mut totals)));
            if let Err(panic) = result {
                eprintln!("omgång {n} gick fel");
                std::panic::resume_unwind(panic);
            }
        }
        eprintln!("trasiga strömmar genom avkodaren, {rounds} omgångar: {totals:?}");
        if only.is_none() && rounds >= 400 {
            assert!(totals.pictures > 5000 && totals.damaged > 1000 && totals.concealed > 5000, "{totals:?}");
        }
    });
}
