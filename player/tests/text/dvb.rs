//! DVB subtitles against FFmpeg, pixel by pixel, and by hand where FFmpeg cannot.
use crate::common::{Temp, ffmpeg};
use crate::tools::{Random, bitmap, canvas, difference, pictures};
use crate::writer::{Region, Ts, clut, composition, dvb_pes, object, segment};
use dopeplayer::demux::{Codec, Demuxer, ts::TsDemuxer};
use dopeplayer::text::dvb::Dvb;
use dopeplayer::text::{Decoder, Event, SECOND};

const INFO: [u8; 10] = [0x59, 8, b's', b'w', b'e', 0x10, 0, 1, 0, 2];

/// Each set gets the next version number, which FFmpeg requires to read it again.
fn numbered(set: &[Vec<u8>], n: usize) -> Vec<Vec<u8>> {
    let mut set = set.to_vec();
    for part in &mut set {
        let at = match part[1] {
            0x11 | 0x12 | 0x10 => 7,
            0x13 => 8,
            0x14 => 6,
            _ => continue,
        };
        part[at] = part[at] & 0x0f | (n as u8 & 15) << 4;
    }
    set
}

pub fn broadcast(sets: &[Vec<Vec<u8>>]) -> Vec<u8> {
    let mut ts = Ts::new(&[(0x201, 6, INFO.to_vec())]);
    for (n, set) in sets.iter().enumerate() {
        ts.pes(0x201, 90_000 * (n as u64 + 1), &dvb_pes(&numbered(set, n)));
    }
    ts.data
}

/// All events through the whole chain from TS.
fn events(data: &[u8]) -> Vec<Event> {
    let mut demuxer = TsDemuxer::new();
    demuxer.push(data);
    demuxer.finish();
    let track = demuxer.tracks()[0].clone();
    assert_eq!(track.codec, Codec::DvbSubtitle);
    let mut decoder = Decoder::new(&track, 0).unwrap();
    std::iter::from_fn(|| demuxer.next_packet())
        .flat_map(|p| decoder.decode(&p, p.pts.map(|t| t as i64)))
        .collect()
}

fn end() -> Vec<u8> {
    segment(0x80, 1, &[])
}

fn display(width: u16, height: u16, window: Option<[u16; 4]>) -> Vec<u8> {
    let mut body = vec![if window.is_some() { 8 } else { 0 }];
    body.extend((width - 1).to_be_bytes());
    body.extend((height - 1).to_be_bytes());
    window.iter().flatten().for_each(|v| body.extend(v.to_be_bytes()));
    segment(0x14, 1, &body)
}

/// A picture with long and short runs of the same color, so that all codes are included.
pub fn picture(r: &mut Random, width: usize, height: usize, colors: usize) -> Vec<u8> {
    let mut dots = Vec::new();
    while dots.len() < width * height {
        let run = [1, 2, 3, 1 + r.below(12), 1 + r.below(30), 1 + r.below(300)][r.below(6)];
        let color = if r.below(3) == 0 { 0 } else { r.below(colors) as u8 };
        dots.extend(std::iter::repeat_n(color, run));
    }
    dots.truncate(width * height);
    dots
}

fn colors(r: &mut Random, count: usize) -> Vec<(u8, [u8; 4])> {
    (0..count)
        .map(|n| {
            let dot = |r: &mut Random| 16 + r.below(220) as u8;
            (n as u8, [dot(r), dot(r), dot(r), [0, 0, 64, 128, 192][r.below(5)]])
        })
        .collect()
}

fn compare(name: &str, data: &[u8], size: (u32, u32)) -> (usize, u8) {
    let mut ours: Vec<Vec<u8>> = events(data).iter().map(canvas).collect();
    ours.iter_mut().filter(|c| c.is_empty()).for_each(|c| *c = vec![0; (size.0 * size.1 * 4) as usize]);
    ours.dedup();
    // Otherwise FFmpeg guesses colors of its own when the broadcast has none.
    let mut theirs = pictures(&format!("{name}.ts"), data, size, &["-compute_clut", "0"]);
    // FFmpeg can start and end with an empty surface.
    let blank = |c: &Vec<u8>| c.iter().all(|&b| b == 0);
    for list in [&mut ours, &mut theirs] {
        while list.first().is_some_and(blank) {
            list.remove(0);
        }
        while list.last().is_some_and(blank) {
            list.pop();
        }
    }
    assert_eq!(ours.len(), theirs.len(), "{name}");
    let mut worst = 0;
    for (n, (a, b)) in ours.iter().zip(&theirs).enumerate() {
        let (most, count) = difference(a, b);
        if most > 3 {
            let bad: Vec<_> = a.chunks(4).zip(b.chunks(4)).enumerate().filter(|(_, (a, b))| difference(a, b).0 > 3).collect();
            for (at, (a, b)) in bad.iter().step_by(bad.len() / 12 + 1) {
                println!("{},{}: {a:?} {b:?}", at % size.0 as usize, at / size.0 as usize);
            }
        }
        assert!(most <= 3, "{name} {n}: {most}, {count} punkter");
        worst = worst.max(most);
    }
    (ours.len(), worst)
}

#[test]
fn slumpade_bilder_som_ffmpeg() {
    let mut r = Random(11);
    let (mut total, mut worst) = (0, 0);
    for round in 0..24 {
        let depth = [2u8, 4, 8][round % 3];
        let hd = round % 4 == 3;
        let size = if hd { (1280, 720) } else { (720, 576) };
        let mut sets = Vec::new();
        for n in 0..4 {
            let mut set = if hd { vec![display(1280, 720, None)] } else { Vec::new() };
            let count = 1 + r.below(3);
            let mut regions = Vec::new();
            for id in 0..count as u8 {
                let width = 16 + r.below(400);
                let height = 2 * (2 + r.below(30));
                regions.push(Region {
                    id,
                    width: width as u16,
                    height: height as u16,
                    depth,
                    clut: id,
                    fill: Some(r.below(1 << depth) as u8),
                    objects: vec![(u16::from(id) * 2, 0, 0), (u16::from(id) * 2 + 1, width as u16 / 2, 2)],
                });
            }
            let places: Vec<_> =
                (0..count).map(|n| (n as u8, r.below(200) as u16, 100 + 150 * n as u16)).collect();
            set.push(composition(1, 30, 2, &places));
            set.extend(regions.iter().map(|r| r.write(1)));
            for region in &regions {
                // Every fourth region uses the colors that exist from the start.
                if r.below(4) > 0 {
                    // FFmpeg misses the last color when it is written short, so it may come twice.
                    let mut list = colors(&mut r, (1 << depth).min(60));
                    list.push(list[list.len() - 1]);
                    set.push(clut(1, region.clut, depth, r.flag(), &list));
                }
                for id in [region.id * 2, region.id * 2 + 1] {
                    let width = usize::from(region.width) / 2 - r.below(4);
                    let height = usize::from(region.height) - 4;
                    let dots = picture(&mut r, width, height, 1 << depth);
                    // Narrower colors in a wider region, with and without a table of their own.
                    let narrow = [depth, 2, 4][r.below(3)].min(depth);
                    let dots: Vec<u8> = dots.iter().map(|d| d & ((1u16 << narrow) - 1) as u8).collect();
                    let map: Vec<u8> = match (narrow, depth, r.below(2)) {
                        (2, 4, 0) => vec![0x20, 0x3a, 0xf1],
                        (2, 8, 0) => vec![0x21, 9, 200, 3, 77],
                        (4, 8, 0) => [&[0x22][..], &(0..16).map(|n| n * 5 + 1).collect::<Vec<u8>>()].concat(),
                        _ => Vec::new(),
                    };
                    let mut dots = dots;
                    let keep_one = n == 3 && map.is_empty() && narrow == depth;
                    if keep_one {
                        // FFmpeg moves the rest of the row when color 1 is skipped, so here it may only be last. The rest is
                        // tested by hand below.
                        for line in dots.chunks_mut(width) {
                            line.iter_mut().filter(|d| **d == 1).for_each(|d| *d = 2);
                            line[width - 5..].fill(1);
                        }
                    }
                    set.push(object(1, id.into(), width, &dots, narrow, &map, keep_one));
                }
            }
            set.push(end());
            sets.push(set);
        }
        let (count, most) = compare(&format!("dvb{round}"), &broadcast(&sets), size);
        assert!(count >= 3);
        (total, worst) = (total + count, worst.max(most));
    }
    println!("{total} bilder, störst skillnad {worst} av 255");
}

fn region(id: u8, width: u16, height: u16, depth: u8, fill: Option<u8>, objects: &[u16]) -> Region {
    Region { id, width, height, depth, clut: 0, fill, objects: objects.iter().map(|&o| (o, 0, 0)).collect() }
}

const RED: (u8, [u8; 4]) = (1, [81, 240, 90, 0]);
const BLUE: (u8, [u8; 4]) = (2, [41, 110, 240, 0]);

#[test]
fn andrade_delar_pa_samma_sida_som_ffmpeg() {
    let mut r = Random(12);
    let table = colors(&mut r, 17);
    let show = |state, places: &[(u8, u16, u16)]| composition(1, 30, state, places);
    let mut dots = || picture(&mut r, 100, 20, 16);
    let window = Some([100, 611, 300, 499]);
    let sets = [
        vec![
            display(720, 576, window),
            show(2, &[(0, 10, 20), (1, 200, 100)]),
            region(0, 120, 20, 4, Some(3), &[1]).write(1),
            region(1, 100, 24, 4, Some(5), &[2]).write(1),
            clut(1, 0, 4, true, &table),
            object(1, 1, 100, &dots(), 4, &[], false),
            object(1, 2, 100, &dots(), 4, &[], false),
            end(),
        ],
        // Only a new picture, on top of what is already in the region.
        vec![
            show(0, &[(0, 10, 20), (1, 200, 100)]),
            region(1, 100, 24, 4, None, &[2]).write(1),
            object(1, 2, 100, &dots()[..600], 4, &[], false),
            end(),
        ],
        // The regions are moved.
        vec![show(0, &[(0, 30, 90), (1, 150, 10)]), end()],
        // One of them disappears.
        vec![show(0, &[(1, 150, 10)]), end()],
        // New colors.
        vec![show(0, &[(1, 150, 10)]), clut(1, 0, 4, true, &table.iter().map(|c| (15 - c.0.min(15), c.1)).collect::<Vec<_>>()), end()],
        // The fill empties the region first.
        vec![
            show(0, &[(1, 150, 10)]),
            region(1, 100, 24, 4, Some(9), &[2]).write(1),
            object(1, 2, 50, &dots()[..500], 4, &[], false),
            end(),
        ],
        // New page without a window.
        vec![
            display(720, 576, None),
            show(1, &[(2, 0, 0)]),
            region(2, 110, 20, 4, Some(0), &[3]).write(1),
            clut(1, 0, 4, true, &table),
            object(1, 3, 100, &dots(), 4, &[], false),
            end(),
        ],
    ];
    let (count, worst) = compare("uppdatering", &broadcast(&sets), (720, 576));
    assert_eq!(count, sets.len());
    println!("{count} lägen, störst skillnad {worst}");
}

#[test]
fn ffmpegs_egen_kodare_i_ts_och_matroska() {
    let mut r = Random(13);
    let mut sets = Vec::new();
    for _ in 0..6 {
        let mut set = vec![composition(1, 2, 2, &[(0, 100, 400)]), region(0, 200, 40, 4, Some(0), &[1]).write(1)];
        set.push(clut(1, 0, 4, true, &colors(&mut r, 17)));
        set.push(object(1, 1, 200, &picture(&mut r, 200, 40, 16), 4, &[], false));
        set.push(end());
        sets.push(set);
    }
    let source = Temp::with("kodare-in.ts", &broadcast(&sets));
    for format in ["mpegts", "matroska"] {
        let data = ffmpeg(&["-i", &source.0, "-c:s", "dvbsub", "-f", format], &[]);
        let file = Temp::with(&format!("kodare.{format}"), &data);
        let theirs = pictures("kodare-igen", &file.read(), (720, 576), &["-compute_clut", "0"]);
        let ours = crate::tools::decode(&data);
        let shown: Vec<_> = ours.iter().map(canvas).filter(|c| !c.is_empty()).collect();
        let theirs: Vec<_> = theirs.into_iter().filter(|c| c.iter().any(|&b| b != 0)).collect();
        assert!(shown.len() >= 5, "{format}: {}", shown.len());
        assert_eq!(shown.len(), theirs.len(), "{format}");
        for (a, b) in shown.iter().zip(&theirs) {
            assert!(difference(a, b).0 <= 1, "{format}: {:?}", difference(a, b));
        }
    }
}

fn one(set: &[Vec<u8>]) -> Vec<Event> {
    Dvb::new(Some((1, 2))).decode(&set.concat(), Some(SECOND))
}

fn dots(event: &Event) -> &[u8] {
    let Event::Page(cue) = event else { panic!("{event:?}") };
    &bitmap(cue).parts[0].pixels
}

#[test]
fn farg_ett_lamnar_det_som_ligger_under() {
    for depth in [2, 4, 8] {
        let line = [1, 2, 1, 1, 1, 3, 1, 1, 1, 1, 1, 1, 1, 1, 0, 1, 2, 2, 2, 1];
        let set = [
            composition(1, 5, 2, &[(0, 0, 0)]),
            region(0, 20, 2, depth, Some(3), &[1]).write(1),
            object(1, 1, 20, &[line, line].concat(), depth, &[], true),
        ];
        let expected: Vec<u8> = [line, line].concat().iter().map(|&d| if d == 1 { 3 } else { d }).collect();
        assert_eq!(dots(&one(&set)[0]), expected);
    }
}

#[test]
fn delade_delar_kommer_fran_den_andra_sidan() {
    let set = [
        composition(1, 5, 2, &[(0, 0, 0)]),
        region(0, 4, 2, 2, Some(0), &[7]).write(1),
        clut(2, 0, 2, true, &[RED, BLUE]),
        object(2, 7, 4, &[1, 2, 1, 2, 2, 1, 2, 1], 2, &[], false),
        // Another language in the same stream.
        composition(3, 5, 2, &[(0, 50, 50)]),
        object(3, 7, 4, &[3; 8], 2, &[], false),
    ];
    let events = one(&set);
    let [Event::Page(cue)] = &events[..] else { panic!("{events:?}") };
    assert_eq!((cue.start, cue.end), (SECOND, Some(6 * SECOND)));
    let part = &bitmap(cue).parts[0];
    assert_eq!(part.pixels, [1, 2, 1, 2, 2, 1, 2, 1]);
    let near = |a: [u8; 4], b: [u8; 4]| a.iter().zip(b).all(|(a, b)| a.abs_diff(b) <= 2);
    assert!(near(part.palette[1], [255, 0, 0, 255]), "{:?}", part.palette);
    assert!(near(part.palette[2], [0, 0, 255, 255]), "{:?}", part.palette);
}

#[test]
fn en_tom_sida_tar_bort_texten_och_en_tappad_bild_visas_inte() {
    let start = [composition(1, 5, 2, &[(0, 0, 0)]), region(0, 4, 2, 2, Some(3), &[1]).write(1)];
    let whole = [&start[..], &[object(1, 1, 4, &[1; 8], 2, &[], false)]].concat();
    let mut decoder = Dvb::new(Some((1, 1)));
    assert!(matches!(decoder.decode(&start.concat(), Some(0))[..], [Event::Clear(0)]));
    assert!(matches!(decoder.decode(&whole.concat(), Some(SECOND))[..], [Event::Page(_)]));
    let empty = composition(1, 5, 0, &[]);
    assert!(matches!(decoder.decode(&empty, Some(2 * SECOND))[..], [Event::Clear(t)] if t == 2 * SECOND));
    // In the middle of the stream: a page that points to regions we have never seen.
    let mut late = Dvb::new(Some((1, 1)));
    let normal = composition(1, 5, 0, &[(0, 0, 0)]);
    assert!(matches!(late.decode(&normal, Some(0))[..], [Event::Clear(0)]));
}

/// FFmpeg writes PNG, which packs the pixels in the same way. Without another reference.
#[test]
fn hela_bilder_packade_som_png() {
    let (width, height) = (160usize, 90usize);
    let source = "testsrc2=s=160x90:r=1,format=gray";
    let args = ["-f", "lavfi", "-i", source, "-frames:v", "1", "-f", "image2pipe"];
    let raw = ffmpeg(&[&args[..], &["-c:v", "rawvideo", "-pix_fmt", "gray"]].concat(), &[]);
    for filter in ["none", "sub", "up", "avg", "paeth", "mixed"] {
        let png = ffmpeg(&[&args[..], &["-c:v", "png", "-pred", filter]].concat(), &[]);
        let (mut packed, mut rest) = (Vec::<u8>::new(), &png[8..]);
        while rest.len() >= 12 {
            let size = u32::from_be_bytes(rest[..4].try_into().unwrap()) as usize;
            if &rest[4..8] == b"IDAT" {
                packed.extend(&rest[8..8 + size]);
            }
            rest = &rest[12 + size..];
        }
        let mut body = vec![0, 1, 2 << 2];
        [width, height, packed.len()].iter().for_each(|&v| body.extend((v as u16).to_be_bytes()));
        body.extend(packed);
        let set = [
            composition(1, 5, 2, &[(0, 0, 0)]),
            region(0, width as u16, height as u16, 8, Some(0), &[1]).write(1),
            segment(0x13, 1, &body),
        ];
        assert_eq!(dots(&one(&set)[0]), raw, "{filter}");
    }
}
