//! Live TV: start in the middle of the stream, lose packets, change format. FFmpeg
//! is the reference for which pictures are right: a picture is right if it is
//! equal, pixel for pixel, to when the whole stream is decoded.
use crate::probe::{self, Pic, Script};
use crate::tools::{self, Output, Random};
use crate::writer;
use crate::x264;
use dopeplayer::demux::Packet;
use dopeplayer::video::h264::{Event, Frontend, Kind, Trust};
use std::collections::{HashMap, HashSet};

const SOURCE: &str = "testsrc2=size=320x240:rate=25";
/// An IDR picture every twelfth picture.
const CLOSED: &[&str] = &["-bf", "2", "-x264-params", "keyint=12:min-keyint=12:scenecut=0"];
/// I pictures with a recovery point instead, and B pictures before them
/// that fetch from the pictures earlier.
const OPEN: &[&str] = &["-bf", "2", "-refs", "3", "-x264-params", "keyint=12:min-keyint=12:scenecut=0:open-gop=1"];
/// No I pictures at all: one strip at a time is refreshed, and a
/// recovery point promises a whole picture eleven pictures later.
const REFRESH: &[&str] = &["-bf", "0", "-x264-params", "keyint=12:intra-refresh=1"];
const INTERLACED: &[&str] = &["-bf", "2", "-flags", "+ilme+ildct", "-x264-params", "keyint=12:min-keyint=12:scenecut=0"];
const ALL: [(&str, &[&str]); 4] = [("sluten", CLOSED), ("öppen", OPEN), ("uppfriskning", REFRESH), ("radsprång", INTERLACED)];

/// A stream as packets, and the content of each picture (as a checksum) when
/// everything is decoded, with the picture's time as the value.
struct Stream {
    packets: Vec<Packet>,
    truth: HashMap<String, u64>,
}

impl Stream {
    /// `ts` is the stream FFmpeg is to read the times from.
    fn new(packets: Vec<Packet>, ts: &[u8]) -> Stream {
        let probed = tools::probe(ts, "mpegts", &[]);
        let hashes = tools::hashes(&elementary(&packets), "h264", false);
        assert_eq!(hashes.len(), probed.len());
        let truth: HashMap<_, _> = hashes.into_iter().zip(probed.iter().map(|f| f.pts.unwrap())).collect();
        assert_eq!(truth.len(), probed.len(), "alla bilder ska vara olika");
        Stream { packets, truth }
    }

    fn encode(frames: u32, options: &[&str]) -> Stream {
        let ts = tools::encode(SOURCE, frames, options);
        let stream = Stream::new(tools::packets(&ts), &ts);
        assert_eq!(stream.truth.len(), frames as usize);
        stream
    }

    /// The times of the pictures FFmpeg gets right from these packets when
    /// it shows everything it can decode.
    fn right(&self, packets: &[Packet]) -> HashSet<u64> {
        self.times(&tools::hashes(&elementary(packets), "h264", true))
    }

    fn times(&self, hashes: &[String]) -> HashSet<u64> {
        hashes.iter().filter_map(|hash| self.truth.get(hash).copied()).collect()
    }
}

/// The contents of the packets in a row: a byte stream without times.
fn elementary(packets: &[Packet]) -> Vec<u8> {
    packets.iter().flat_map(|p| p.data.iter().copied()).collect()
}

/// The packets without the NAL units that `drop` points out. `drop` gets the packet's
/// number, the unit's number in the packet and the unit.
fn without(packets: &[Packet], drop: impl Fn(usize, usize, &[u8]) -> bool) -> Vec<Packet> {
    let filter = |(number, packet): (usize, &Packet)| {
        let units = tools::units(&packet.data);
        let kept = units.iter().enumerate().filter(|(n, unit)| !drop(number, *n, unit));
        let kept: Vec<Vec<u8>> = kept.map(|(_, unit)| unit.to_vec()).collect();
        Packet { data: writer::stream(&kept), ..packet.clone() }
    };
    packets.iter().enumerate().map(filter).collect()
}

/// The packets without those from `at` and `length` onwards, with the gap reported.
fn hole(packets: &[Packet], at: usize, length: usize) -> Vec<Packet> {
    let mut left = packets[..at].to_vec();
    left.extend_from_slice(&packets[at + length..]);
    left[at].discontinuity = true;
    left
}

/// What we say about the shown pictures: the times of those with level `level`.
fn judged(output: &Output, level: Trust) -> HashSet<u64> {
    let of = output.shown().into_iter().filter(|s| s.trust == level);
    of.map(|s| s.pts.expect("bilden har ingen tid")).collect()
}

fn count(output: &Output, level: Trust) -> usize {
    output.shown().iter().filter(|s| s.trust == level).count()
}

#[test]
fn borjar_mitt_i_strommen() {
    for (name, options) in ALL {
        let stream = Stream::encode(48, options);
        let (mut safe, mut broken) = (0, 0);
        for start in 0..26 {
            let packets = &stream.packets[start..];
            let output = tools::decode(packets);
            x264::events(&output);
            let ours = judged(&output, Trust::Safe);
            // Everything we call certain is right, and everything that is right
            // we have called certain.
            assert_eq!(ours, stream.right(packets), "{name}, start {start}");
            // By default FFmpeg shows exactly those pictures.
            let chosen = stream.times(&tools::hashes(&elementary(packets), "h264", false));
            assert_eq!(ours, chosen, "{name}, start {start}");
            assert_eq!(ours.len(), count(&output, Trust::Safe));
            safe += ours.len();
            broken += count(&output, Trust::Broken);
            assert_eq!(output.shown().len(), ours.len() + count(&output, Trust::Broken), "{name}, start {start}");
        }
        eprintln!("{name}: 26 startpunkter, {safe} säkra och {broken} trasiga bilder");
        // The B pictures before an open I picture and the pictures before a
        // refresh is complete cannot be saved.
        assert_eq!(broken > 0, name == "öppen" || name == "uppfriskning", "{name}");
        assert!(safe > 26 * 12);
    }
}

#[test]
fn i_bilder_utan_loften() {
    // The same stream without SEI: now nothing says that it is possible to start
    // at the I pictures.
    let stream = unpromised();
    let (mut safe, mut probable) = (0, 0);
    for start in 1..26 {
        let packets = &stream.packets[start..];
        let output = tools::decode(packets);
        x264::events(&output);
        assert!(output.pictures().iter().all(|p| p.recovery_point.is_none() && !p.idr));
        // The I pictures themselves are certain. What follows them is a
        // guess, and here the guess is right.
        let intra: HashSet<u64> = output.shown().iter().filter(|s| s.kind == Kind::I).map(|s| s.pts.unwrap()).collect();
        assert_eq!(judged(&output, Trust::Safe), intra, "start {start}");
        let guessed = judged(&output, Trust::Probable);
        let both: HashSet<u64> = intra.union(&guessed).copied().collect();
        assert_eq!(both, stream.right(packets), "start {start}");
        assert_eq!(count(&output, Trust::Uncertain), 0);
        safe += intra.len();
        probable += guessed.len();
    }
    eprintln!("utan SEI: 25 startpunkter, {safe} säkra och {probable} troliga bilder");
    assert!(probable > 5 * safe);
}

#[test]
fn vantar_inte_for_evigt() {
    // Without SEI a stream with refresh has nothing to start from.
    let ts = tools::encode(SOURCE, 48, REFRESH);
    let whole = Stream::new(tools::packets(&ts), &ts);
    let packets = without(&whole.packets[1..], |_, _, unit| unit[0] & 31 == 6);
    // The parameters come only with the twelfth picture: 36 can be read.
    let output = tools::decode(&packets);
    assert_eq!((output.frontend.skipped, output.events.len()), (36, 0));
    // With less patience the rest is decoded, but without promises.
    let mut frontend = Frontend::new();
    frontend.patience = 5;
    let output = tools::feed(frontend, &packets);
    x264::events(&output);
    assert_eq!((output.frontend.skipped, output.shown().len(), count(&output, Trust::Broken)), (5, 31, 31));
    // The pictures become right after one cycle, although no one can know it.
    let right = judged(&output, Trust::Broken).intersection(&whole.right(&packets)).count();
    eprintln!("utan startpunkt: 31 bilder visas som trasiga, FFmpeg får {right} av dem rätt");
    assert!(right > 10);
}

#[test]
fn vantar_inte_heller_pa_blandade_bilder() {
    // The pictures in a script begin with an I slice and continue with
    // P slices: they look like starting points until they are complete.
    let pics = std::iter::once(Pic::idr()).chain((1..=12).map(|n| Pic::p(n, 2 * n as i32, 1))).collect();
    let script = Script::new(probe::sps(false, 1, 0), pics);
    // Without the IDR picture there is nothing to start from.
    let nals: Vec<Vec<u8>> = script.nals().into_iter().filter(|(number, _)| *number != Some(0)).map(|(_, nal)| nal).collect();
    let packet = Packet { track: 0, pts: None, discontinuity: false, data: writer::stream(&nals), ..Packet::default() };
    let output = tools::decode(std::slice::from_ref(&packet));
    assert_eq!((output.frontend.skipped, output.events.len()), (12, 0));
    let mut frontend = Frontend::new();
    frontend.patience = 5;
    let output = tools::feed(frontend, &[packet]);
    x264::events(&output);
    assert_eq!((output.frontend.skipped, output.pictures().len(), count(&output, Trust::Broken)), (5, 7, 7));
}

/// Open GOP without SEI: I pictures about which nothing is promised.
fn unpromised() -> Stream {
    let ts = tools::encode(SOURCE, 48, OPEN);
    let whole = Stream::new(tools::packets(&ts), &ts);
    let packets = without(&whole.packets, |_, _, unit| unit[0] & 31 == 6);
    Stream { packets, truth: whole.truth }
}

#[test]
fn hal_i_strommen() {
    let mut streams: Vec<(&str, Stream)> = ALL.iter().map(|&(name, options)| (name, Stream::encode(48, options))).collect();
    streams.push(("utan SEI", unpromised()));
    for (name, stream) in streams {
        // Certain, probable, uncertain and broken pictures: how many were
        // right and wrong.
        let mut total = [[0usize; 2]; 4];
        for at in 1..40 {
            for length in 1..4 {
                let packets = hole(&stream.packets, at, length);
                let right = stream.right(&packets);
                let output = tools::decode(&packets);
                x264::events(&output);
                assert!(output.frontend.losses > 0);
                for (n, level) in [Trust::Safe, Trust::Probable, Trust::Uncertain, Trust::Broken].into_iter().enumerate() {
                    let ours = judged(&output, level);
                    let good = ours.intersection(&right).count();
                    total[n][0] += good;
                    total[n][1] += ours.len() - good;
                    // What is certain must be right. The probable and the uncertain are
                    // too in these streams, but that is measured and
                    // not a promise.
                    assert!(level == Trust::Broken || good == ours.len(), "{name}, hål {at}+{length}: {level:?} men fel");
                }
            }
        }
        let [safe, probable, uncertain, broken] = total;
        eprintln!("{name}: 117 hål, säkra {safe:?}, troliga {probable:?}, osäkra {uncertain:?}, trasiga {broken:?} (rätt, fel)");
        let right = safe[0] + probable[0] + uncertain[0] + broken[0];
        // Not idling: we also say that most of what is right can be
        // shown, and what is wrong is among the broken.
        assert!((safe[0] + probable[0]) * 10 > right * 9 && broken[0] * 20 < right && broken[1] > 100, "{name}");
        assert_eq!(probable[0] > 0, name == "utan SEI", "{name}");
    }
}

#[test]
fn tappat_paket_i_transportstrommen() {
    let ts = tools::encode(SOURCE, 48, CLOSED);
    let whole = tools::packets(&ts);
    let stream = Stream::new(whole.clone(), &ts);
    let video = whole[0].track;
    let pid = |packet: &[u8]| u32::from(packet[1] & 0x1f) << 8 | u32::from(packet[2]);
    let (mut tried, mut safe) = (0, 0);
    // Only packets that carry some of the picture, and not those of the last picture.
    let carries = |at: &usize| pid(&ts[188 * at..]) == video && ts[188 * at + 3] & 0x10 != 0;
    for at in (20..ts.len() / 188 - 40).step_by(7).filter(carries) {
        let mut damaged = ts[..188 * at].to_vec();
        damaged.extend_from_slice(&ts[188 * (at + 1)..]);
        let packets = tools::packets(&damaged);
        // The picture that the packet belonged to bears the mark and keeps the rest. If it was
        // the picture's first packet the picture is gone, and the one before bears the mark.
        assert!(whole.len() - packets.len() <= 1, "paket {at}");
        assert_eq!(packets.iter().filter(|p| p.torn).count(), 1, "paket {at}");
        assert!(!packets.iter().any(|p| p.discontinuity), "paket {at}");
        let output = tools::decode(&packets);
        x264::events(&output);
        assert_eq!(output.frontend.losses, 1 + output.pictures().iter().filter(|p| p.gap > 0).count() as u64);
        // FFmpeg reads the same damaged stream and decodes the half picture too.
        let right = stream.times(&tools::hashes(&damaged, "mpegts", true));
        let ours = judged(&output, Trust::Safe);
        assert!(ours.is_subset(&right), "paket {at}");
        tried += 1;
        safe += ours.len();
    }
    eprintln!("tappade paket: {tried} försök, {safe} säkra bilder");
    assert!(tried >= 10 && safe > 30 * tried);
}

/// Two streams one after the other, the second in another format and with
/// times that start after those of the first.
fn spliced() -> (Vec<Packet>, Vec<Packet>, Stream) {
    let first = tools::encode(SOURCE, 24, CLOSED);
    let options = [CLOSED, &["-output_ts_offset", "2"]].concat();
    let second = tools::encode("testsrc2=size=480x272:rate=25", 24, &options);
    let (a, b) = (tools::packets(&first), tools::packets(&second));
    let stream = Stream::new([&a[..], &b[..]].concat(), &[&first[..], &second[..]].concat());
    (a, b, stream)
}

/// The surfaces that are decoded but not released when picture number `picture`
/// is to be decoded, and how many pictures have been shown by then.
fn before(output: &Output, picture: usize) -> (HashSet<u32>, usize) {
    let (mut live, mut shown, mut decoded) = (HashSet::new(), 0, 0);
    for event in &output.events {
        match event {
            Event::Decode(_) if decoded == picture => break,
            Event::Decode(p) => {
                live.insert(p.id);
                decoded += 1;
            }
            Event::Show(_) => shown += 1,
            Event::Free(id) => {
                live.remove(id);
            }
        }
    }
    (live, shown)
}

#[test]
fn byter_format_mitt_i_strommen() {
    let (_, _, stream) = spliced();
    let output = tools::decode(&stream.packets);
    let es = elementary(&stream.packets);
    let mut checked = x264::Checked::default();
    x264::headers(&output, &tools::trace(&es, "h264"), &mut checked);
    x264::memory(&output, &tools::debug(&es, "h264"), &mut checked);
    x264::events(&output);
    eprintln!("byte av format: {checked:?}");
    assert_eq!((checked.sps, checked.slices, checked.dpb), (4, 48, 48));
    let pictures = output.pictures();
    let sizes: Vec<_> = pictures.iter().map(|p| p.sps.coded_size()).collect();
    assert!(sizes[..24].iter().all(|&s| s == (320, 240)) && sizes[24..].iter().all(|&s| s == (480, 272)));
    // Only the first picture in each format says that something is new, and
    // then everything old is shown and released.
    let new: Vec<usize> = (0..48).filter(|&n| pictures[n].new_sequence).collect();
    assert_eq!(new, [0, 24]);
    assert_eq!(before(&output, 24), (HashSet::new(), 24));
    // The display order does not cross the change.
    let times: Vec<u64> = output.shown().iter().map(|s| s.pts.unwrap()).collect();
    assert!(times.is_sorted() && times.len() == 48);
    assert_eq!(judged(&output, Trust::Safe), stream.right(&stream.packets));
    assert_eq!(count(&output, Trust::Safe), 48);
}

#[test]
fn nytt_format_utan_idr_bild() {
    // The first picture of the second stream is lost, but not the parameters.
    let (a, _, whole) = spliced();
    let packets = without(&whole.packets, |packet, _, unit| packet == a.len() && unit[0] & 31 == 5);
    let stream = Stream { packets, truth: whole.truth };
    let output = tools::decode(&stream.packets);
    x264::events(&output);
    // The new format cannot be decoded until the next IDR picture: eleven
    // pictures are skipped, and none of them is given out in the wrong format.
    let pictures = output.pictures();
    assert_eq!((pictures.len(), output.frontend.skipped, output.frontend.losses), (36, 11, 1));
    let new: Vec<usize> = (0..36).filter(|&n| pictures[n].new_sequence).collect();
    assert_eq!(new, [0, 24]);
    assert!(pictures[24].idr && pictures[24].sps.coded_size() == (480, 272));
    assert_eq!(before(&output, 24), (HashSet::new(), 24));
    let ours = judged(&output, Trust::Safe);
    assert_eq!((ours.len(), count(&output, Trust::Safe), output.shown().len()), (36, 36, 36));
    assert_eq!(ours, stream.right(&stream.packets));
}

/// Everything that comes out, as text to compare.
fn text(output: &Output) -> String {
    format!("{:?}", output.events)
}

#[test]
fn styckningen_spelar_ingen_roll() {
    let ts = tools::encode(SOURCE, 30, &["-bf", "2", "-flags", "+ilme+ildct", "-x264-params", "slices=3"]);
    let packets = tools::packets(&ts);
    let expected = tools::decode(&packets);
    assert_eq!((expected.pictures().len(), expected.shown().len()), (30, 30));
    // Each packet in two pieces after the first start code, where only the
    // first piece carries the time.
    let mut random = Random(0x9e3779b97f4a7c15);
    for _ in 0..5 {
        let mut pieces = Vec::new();
        for packet in &packets {
            let at = 4 + random.below(packet.data.len() - 3);
            pieces.push(Packet { data: packet.data[..at].to_vec(), ..packet.clone() });
            pieces.push(Packet { data: packet.data[at..].to_vec(), pts: None, ..packet.clone() });
        }
        assert!(text(&tools::decode(&pieces)) == text(&expected), "delade paket ger något annat");
    }
    // A byte stream without times, in pieces of all sizes.
    let es = elementary(&packets);
    let chunked = |size: usize| -> Vec<Packet> {
        es.chunks(size).map(|data| Packet { track: 0, pts: None, discontinuity: false, data: data.to_vec(), ..Packet::default() }).collect()
    };
    let plain = text(&tools::decode(&chunked(es.len())));
    for size in [1, 2, 3, 5, 188, 1000, 4096] {
        assert!(text(&tools::decode(&chunked(size))) == plain, "bitar om {size} byte ger något annat");
    }
}

#[test]
fn enheter_en_och_en() {
    let ts = tools::encode(SOURCE, 36, OPEN);
    let packets = tools::packets(&ts);
    let expected = tools::decode(&packets);
    // The same thing NAL unit by NAL unit, as from a file with one packet per
    // picture. Then no picture needs to wait for the next.
    let mut frontend = Frontend::new();
    let mut events = Vec::new();
    for (n, packet) in packets.iter().enumerate() {
        for unit in tools::units(&packet.data) {
            frontend.push_nal(unit, packet.pts);
        }
        frontend.end_of_access_unit();
        events.extend(std::iter::from_fn(|| frontend.next()));
        let decoded = events.iter().filter(|e| matches!(e, Event::Decode(_))).count();
        assert_eq!(decoded, n + 1, "bilden kommer när dess paket är slut");
    }
    frontend.finish();
    events.extend(std::iter::from_fn(|| frontend.next()));
    let output = Output { events, frontend };
    assert!(text(&output) == text(&expected), "push_nal ger något annat än push");
    // A gap is reported with `discontinuity` and gives the same judgments as
    // the packet's mark.
    let (mut uncertain, mut broken) = (0, 0);
    for (at, length) in [(13, 1), (14, 1), (15, 1), (16, 2)] {
        let expected = tools::decode(&hole(&packets, at, length));
        let mut frontend = Frontend::new();
        let mut events = Vec::new();
        for (n, packet) in packets.iter().enumerate().filter(|(n, _)| !(at..at + length).contains(n)) {
            if n == at + length {
                frontend.discontinuity();
            }
            for unit in tools::units(&packet.data) {
                frontend.push_nal(unit, packet.pts);
            }
            frontend.end_of_access_unit();
            events.extend(std::iter::from_fn(|| frontend.next()));
        }
        frontend.finish();
        events.extend(std::iter::from_fn(|| frontend.next()));
        let output = Output { events, frontend };
        assert!(text(&output) == text(&expected), "discontinuity ger något annat än paketets märke, hål {at}+{length}");
        uncertain += count(&output, Trust::Uncertain);
        broken += count(&output, Trust::Broken);
    }
    eprintln!("anmälda hål: {uncertain} osäkra och {broken} trasiga bilder");
    assert!(uncertain > 0 && broken > 0);
}

#[test]
fn tappade_skivor() {
    // Four slices per picture. The units in a packet: delimiter, SEI and
    // then the slices.
    let ts = tools::encode(SOURCE, 24, &["-bf", "0", "-x264-params", "slices=4:keyint=12:min-keyint=12:scenecut=0"]);
    let whole = Stream::new(tools::packets(&ts), &ts);
    let slices = |packet: &Packet| tools::units(&packet.data).iter().filter(|u| u[0] & 31 == 1).count();
    assert!(whole.packets[1..12].iter().all(|p| slices(p) == 4));
    let time = whole.packets[5].pts.unwrap();
    let fifth = tools::units(&whole.packets[5].data);
    let fifth: Vec<Vec<u8>> = fifth.into_iter().filter(|u| u[0] & 31 == 1).map(<[u8]>::to_vec).collect();
    // first_mb_in_slice is zero in the first slice and only there.
    assert!(fifth[0][1] & 0x80 != 0 && fifth[1..].iter().all(|u| u[1] & 0x80 == 0));
    for lost in 0..4 {
        // The slice disappears from picture 5 without anything being reported.
        let packets = without(&whole.packets, |packet, _, unit| packet == 5 && unit == &fifth[lost][..]);
        let right = whole.right(&packets);
        let output = tools::decode(&packets);
        x264::events(&output);
        let pictures = output.pictures();
        assert_eq!((pictures.len(), pictures[5].slices.len(), pictures[4].slices.len()), (24, 3, 4));
        assert_eq!(pictures[5].pts, Some(time), "bilden behåller sin tid");
        let safe = judged(&output, Trust::Safe);
        if lost == 0 {
            // Without the first slice it shows that the picture is not whole: it and
            // everything that builds on it is broken until the next IDR picture.
            assert_eq!(pictures[5].trust, Trust::Broken);
            assert_eq!((safe.len(), count(&output, Trust::Broken)), (17, 7));
            assert_eq!(safe, right);
        } else {
            // Known gap: a slice that disappears without a trace later in the picture
            // is not noticed without decoding the macroblocks. The picture is called certain
            // although FFmpeg gets it wrong.
            assert_eq!(safe.len(), 24);
            assert!(right.len() < 24 && !right.contains(&time));
        }
    }
    // A slice that arrives but cannot be read is always noticed.
    let mut damaged = whole.packets.clone();
    let mut units: Vec<Vec<u8>> = tools::units(&damaged[5].data).into_iter().map(<[u8]>::to_vec).collect();
    let third = units.iter().position(|u| u[0] & 31 == 1).unwrap() + 2;
    units[third][0] |= 0x80;
    damaged[5].data = writer::stream(&units);
    let output = tools::decode(&damaged);
    assert_eq!((output.pictures()[5].trust, output.pictures()[5].slices.len(), output.frontend.dropped), (Trust::Broken, 3, 1));
    assert_eq!(judged(&output, Trust::Safe).len(), 17);
}

/// The pictures on `threads` threads, as luma row by row.
fn luma(packets: &[Packet], threads: usize) -> Vec<(Option<u64>, Vec<u8>)> {
    use dopeplayer::video::{Decoder, Samples};
    let mut decoder = Decoder::with_threads(dopeplayer::demux::Codec::H264, &[], threads).unwrap();
    for packet in packets {
        decoder.push(packet);
    }
    decoder.finish();
    let mut out = Vec::new();
    while let Some(picture) = decoder.next_picture(true) {
        let (width, height) = picture.format.plane(0);
        let view = picture.plane(0);
        let Samples::U8(samples) = view.samples else { panic!("eight bits") };
        out.push((picture.pts, (0..height).flat_map(|y| &samples[y * view.stride..][..width]).copied().collect()));
    }
    out
}

/// A camera that pans, and a slice in the middle of the picture that did not arrive: what
/// is borrowed from the adjacent picture follows the pan instead of standing still.
#[test]
fn det_som_saknas_foljer_rorelsen() {
    let sweep = "mandelbrot=size=640x480:rate=1:start_scale=0.3:end_pts=1,trim=end_frame=1,loop=-1:1,setpts=N/25/TB,fps=25,crop=320:256:4*n:64";
    for (name, extra) in [("helbild", &[][..]), ("radsprång", &["-flags", "+ilme+ildct"][..])] {
        let mut options = vec!["-bf", "0", "-x264-params", "slices=4:keyint=30:min-keyint=30:scenecut=0"];
        options.extend(extra);
        let packets = tools::packets(&tools::encode(sweep, 24, &options));
        let whole = luma(&packets, 1);
        let third = tools::units(&packets[12].data).into_iter().filter(|u| u[0] & 31 == 1).nth(2).unwrap().to_vec();
        let lost = without(&packets, |packet, _, unit| packet == 12 && unit == &third[..]);
        let mended = luma(&lost, 1);
        assert!(mended == luma(&lost, 8), "{name}: antalet trådar ändrar bilden");
        assert_eq!(whole.len(), mended.len());
        let noise = |a: &[u8], b: &[u8]| a.iter().zip(b).map(|(a, b)| f64::from(a.abs_diff(*b)).powi(2)).sum::<f64>() / a.len() as f64;
        let hurt = noise(&whole[12].1, &mended[12].1);
        // This is how wrong the same rows are if they stay as in the picture before.
        let rows = 320 * 128..320 * 192;
        let still = noise(&whole[12].1[rows.clone()], &whole[11].1[rows]) / 4.0;
        eprintln!("{name}: {hurt:.1} med rörelsen, {still:.1} om det stod still");
        assert!(hurt > 0.0 && hurt < still / 4.0, "{name}: {hurt} mot {still}");
    }
}
