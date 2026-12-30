//! A pretend VideoToolbox: a separate software decoder that is told only
//! what the system is told, and answers the same way. The reference is the same stream
//! through our usual decoder.
use super::*;
use crate::demux::{Demuxer, Packet, ts::TsDemuxer};
use crate::video::card::Choice;
use crate::video::{Picture, Samples, View, av1, vp9};
use std::collections::HashMap;
use std::sync::Mutex;

#[path = "../../../tests/common/mod.rs"]
mod common;
#[path = "../../../tests/common/kort.rs"]
mod kort;

/// How the pretend system behaves, and what has happened.
#[derive(Default)]
struct World {
    /// Hands out the whole coded picture, not just the visible one.
    whole: bool,
    /// Answers each picture immediately, as the real one should. Otherwise in
    /// display order, and the last ones when it is closed.
    prompt: bool,
    /// Cannot change parameters in an open decoder.
    stiff: bool,
    refuses: Option<i32>,
    /// Does not hand out hidden pictures.
    shy: bool,
    /// This many hidden pictures it has decoded.
    hidden: usize,
    /// Errors on the pictures with these numbers, immediately or in the answer.
    faults: HashMap<usize, (i32, bool)>,
    opened: Vec<bool>,
    described: usize,
    decoded: usize,
}

#[derive(Clone, Default)]
struct Fake(Arc<Mutex<World>>);

struct Block {
    size: (usize, usize),
    planes: [Vec<u8>; 2],
    stride: usize,
}

impl Buffer for Block {
    fn size(&self) -> (usize, usize) {
        self.size
    }

    fn read(&self, plane: usize, f: &mut dyn FnMut(&[u8], usize)) -> bool {
        f(&self.planes[plane], self.stride);
        true
    }
}

enum Soft {
    /// The front end says whether the picture is hidden, and where it goes in that case.
    Vp9(Box<(vp9::Frontend, vp9::Decoder)>),
    Av1(Box<(av1::Frontend, av1::Decoder)>),
    H264(Box<h264::Decoder>),
    Hevc(Box<hevc::Decoder>),
}

impl Soft {
    fn new(codec: Codec) -> Self {
        match codec {
            Codec::H264 => Self::H264(Box::new(h264::Decoder::with_threads(1))),
            Codec::Hevc => Self::Hevc(Box::default()),
            Codec::Vp9 => Self::Vp9(Box::default()),
            Codec::Av1 => Self::Av1(Box::new((Default::default(), av1::Decoder::new(av1::Settings { hidden: true, ..Default::default() })))),
        }
    }

    fn unit(&mut self, nals: &[&[u8]], time: u64) {
        for nal in nals {
            match self {
                Self::H264(d) => d.push_nal(nal, Some(time)),
                Self::Hevc(d) => d.push_nal(nal, Some(time)),
                _ => unreachable!("har inga NAL-enheter"),
            }
        }
        match self {
            Self::H264(d) => d.end_of_access_unit(),
            Self::Hevc(d) => d.end_of_access_unit(),
            _ => {}
        }
    }

    fn finish(&mut self) {
        match self {
            Self::H264(d) => d.finish(),
            Self::Hevc(d) => d.finish(),
            _ => {}
        }
    }

    /// A whole picture in VP9 or AV1, also when it is hidden.
    fn whole(&mut self, data: &[u8]) -> Option<(Picture, bool, bool)> {
        match self {
            Self::Vp9(d) => {
                d.0.push(data, None);
                let coded = std::iter::from_fn(|| d.0.next()).find_map(|e| if let crate::video::card::Event::Decode(c) = e { Some(c) } else { None })?;
                d.1.push(data, None);
                if !coded.header.show {
                    let h = &coded.header;
                    d.1.push(&[0x88 | (h.profile & 1) << 5 | (h.profile & 2) << 3 | h.refresh.trailing_zeros() as u8 & 7], None);
                }
                d.1.next().map(|f| (f.picture(), !f.damaged, !coded.header.show))
            }
            Self::Av1(d) => {
                d.1.push(data, None);
                d.0.push(data, None);
                let coded = std::iter::from_fn(|| d.0.next()).filter_map(|e| if let crate::video::card::Event::Decode(c) = e { Some(c) } else { None }).last()?;
                let hidden = !coded.header.show_frame;
                let frame = std::iter::from_fn(|| d.1.next()).last()?;
                let good = !frame.damaged;
                Some((av1::out(frame, None).picture?, good, hidden))
            }
            _ => unreachable!(),
        }
    }

    /// The time, the picture, and whether it is whole.
    fn next(&mut self) -> Option<(u64, Picture, bool)> {
        match self {
            Self::H264(d) => d.next().map(|o| (o.shown.pts.unwrap(), o.picture(), o.trust != h264::Trust::Broken && !o.damaged)),
            Self::Hevc(d) => d.wait_frame().map(|f| (f.pts.unwrap(), f.picture(), f.trust != hevc::Trust::Broken && !f.damaged)),
            _ => None,
        }
    }
}

fn block(picture: &Picture, whole: bool) -> Block {
    let Pixels::Memory { owner, .. } = &picture.pixels else { panic!() };
    let planes = [0, 1, 2].map(|n| if whole { owner.plane(n) } else { picture.plane(n) });
    let stride = (planes[0].width * 2).next_multiple_of(64);
    let shift = 16 - picture.format.depth.0;
    let put = |out: &mut Vec<u8>, view: &View, at: usize| match view.samples {
        Samples::U8(s) => out.push(s[at]),
        Samples::U16(s) => out.extend((s[at] << shift).to_le_bytes()),
    };
    let lay = |views: &[View]| {
        let mut out = Vec::new();
        for y in 0..views[0].height {
            for x in 0..views[0].width {
                views.iter().for_each(|v| put(&mut out, v, y * v.stride + x));
            }
            out.resize((y + 1) * stride, 0xee);
        }
        out
    };
    Block { size: (planes[0].width, planes[0].height), planes: [lay(&planes[..1]), lay(&planes[1..])], stride }
}

struct Session {
    inner: Mutex<(Soft, Vec<Vec<u8>>, Vec<usize>)>,
    heard: Heard<Block>,
    whole: bool,
    /// Everything since the beginning, when the answers are to come immediately.
    all: Option<Mutex<Vec<(Vec<Vec<u8>>, usize)>>>,
}

impl Session {
    fn drain(&self, inner: &mut (Soft, Vec<Vec<u8>>, Vec<usize>)) {
        while let Some((time, picture, good)) = inner.0.next() {
            inner.2.retain(|&n| n as u64 != time);
            (self.heard)(time as usize, if good { Ok(block(&picture, self.whole)) } else { Err(BAD_DATA) });
        }
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        let mut inner = std::mem::replace(self.inner.get_mut().unwrap(), (Soft::new(Codec::H264), Vec::new(), Vec::new()));
        inner.0.finish();
        self.drain(&mut inner);
        // What the decoder never showed.
        inner.2.iter().rev().for_each(|&number| (self.heard)(number, Err(DROPPED)));
    }
}

impl System for Fake {
    type Buffer = Block;
    type Description = (Codec, Vec<Vec<u8>>);
    type Session = Session;

    fn describe(&self, codec: Codec, shape: &Shape, sets: &[&[u8]]) -> Result<Self::Description, i32> {
        self.0.lock().unwrap().described += 1;
        if matches!(codec, Codec::Vp9 | Codec::Av1) {
            let deep = if codec == Codec::Vp9 { sets[0][..4] == [1, 0, 0, 0] && sets[0][6] >> 4 == 10 } else { sets[0][0] == 0x81 && sets[0][2] & 0x40 != 0 };
            assert!(sets.len() == 1 && deep == (shape.depth == 10), "{:?}", sets[0]);
            return Ok((codec, vec![sets[0].to_vec()]));
        }
        let kinds: Vec<u8> = sets.iter().map(|s| if codec == Codec::H264 { s[0] & 31 } else { s[0] >> 1 & 63 }).collect();
        let right: &[u8] = if codec == Codec::H264 { &[7, 8] } else { &[32, 33, 34] };
        assert!(right.iter().all(|kind| kinds.contains(kind)) && kinds.iter().filter(|k| **k != right[right.len() - 1]).count() == right.len() - 1, "{kinds:?}");
        Ok((codec, sets.iter().map(|s| s.to_vec()).collect()))
    }

    fn open(&self, description: &Self::Description, _: &Shape, card: bool, heard: Heard<Block>) -> Result<Session, i32> {
        let mut world = self.0.lock().unwrap();
        if let Some(code) = world.refuses {
            return Err(code);
        }
        world.opened.push(card);
        Ok(Session { inner: Mutex::new((Soft::new(description.0), Vec::new(), Vec::new())), heard, whole: world.whole, all: world.prompt.then(Mutex::default) })
    }

    fn accepts(&self, _: &Session, _: &Self::Description) -> bool {
        !self.0.lock().unwrap().stiff
    }

    fn decode(&self, session: &Session, description: &Self::Description, sample: &[u8], number: usize) -> Result<(), i32> {
        let mut world = self.0.lock().unwrap();
        world.decoded += 1;
        let fault = world.faults.get(&number).copied();
        drop(world);
        match fault {
            Some((code, true)) => return Err(code),
            Some((code, false)) => {
                (session.heard)(number, Err(code));
                return Ok(());
            }
            None => {}
        }
        let mut inner = session.inner.lock().unwrap();
        if matches!(description.0, Codec::Vp9 | Codec::Av1) {
            let made = inner.0.whole(sample);
            drop(inner);
            let mut world = self.0.lock().unwrap();
            world.hidden += usize::from(made.as_ref().is_some_and(|m| m.2));
            let shy = world.shy;
            drop(world);
            (session.heard)(number, match made {
                Some((_, _, true)) if shy => Err(DROPPED),
                Some((picture, true, _)) => Ok(block(&picture, session.whole)),
                _ => Err(BAD_DATA),
            });
            return Ok(());
        }
        let mut nals: Vec<&[u8]> = Vec::new();
        if inner.1 != description.1 {
            inner.1 = description.1.clone();
            nals.extend(description.1.iter().map(|s| &s[..]));
        }
        let mut rest = sample;
        while let Some((length, more)) = rest.split_first_chunk() {
            let (nal, next) = more.split_at(u32::from_be_bytes(*length) as usize);
            nals.push(nal);
            rest = next;
        }
        if let Some(all) = &session.all {
            // Decodes everything again, and takes the last one.
            let mut all = all.lock().unwrap();
            all.push((nals.iter().map(|n| n.to_vec()).collect(), number));
            let mut soft = Soft::new(description.0);
            all.iter().for_each(|(nals, number)| soft.unit(&nals.iter().map(|n| &n[..]).collect::<Vec<_>>(), *number as u64));
            soft.finish();
            let found = std::iter::from_fn(|| soft.next()).find(|o| o.0 == number as u64);
            let result = found.filter(|o| o.2).map(|o| block(&o.1, session.whole)).ok_or(BAD_DATA);
            drop((all, inner));
            (session.heard)(number, result);
            return Ok(());
        }
        inner.2.push(number);
        inner.0.unit(&nals, number as u64);
        session.drain(&mut inner);
        Ok(())
    }
}

/// The pictures in decoding order, and what each one should become.
struct Film {
    codec: Codec,
    packets: Vec<Packet>,
    h264: Vec<h264::Picture>,
    hevc: Vec<hevc::Picture>,
    right: HashMap<u32, (Picture, bool)>,
}

type Result3 = Result<(Pixels, bool), Fault>;

impl Film {
    fn new(codec: Codec, source: &str, encoder: &[&str], lose: &[usize]) -> Self {
        let mut args = vec!["-f", "lavfi", "-i", source, "-c:v"];
        args.extend(encoder);
        args.extend(["-f", "mpegts"]);
        let mut demuxer = TsDemuxer::new();
        demuxer.push(&common::ffmpeg(&args, &[]));
        demuxer.finish();
        let mut soft = Soft::new(codec);
        let (mut front, mut other) = (h264::Frontend::new(), hevc::Frontend::default());
        let mut film = Self { codec, packets: Vec::new(), h264: Vec::new(), hevc: Vec::new(), right: HashMap::new() };
        let packets: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).enumerate().filter(|(n, _)| !lose.contains(n)).map(|(_, p)| p).collect();
        for packet in &packets {
            match &mut soft {
                Soft::H264(d) => (d.push(packet), front.push(packet)),
                Soft::Hevc(d) => (d.push(packet), other.push(packet)),
                _ => unreachable!("se `whole_films`"),
            };
        }
        (front.finish(), other.finish(), soft.finish());
        film.packets = packets;
        let mut shown = Vec::new();
        while let Some(event) = front.next() {
            match event {
                h264::Event::Decode(picture) => film.h264.push(*picture),
                h264::Event::Show(s) => shown.push(s.id),
                h264::Event::Free(_) => {}
            }
        }
        while let Some(event) = other.next() {
            match event {
                hevc::Event::Decode(picture) => film.hevc.push(*picture),
                hevc::Event::Show(s) => shown.push(s.id),
                hevc::Event::Free(_) => {}
            }
        }
        for id in shown {
            let Some((_, picture, good)) = soft.next() else { break };
            assert!(film.right.insert(id, (picture, good)).is_none(), "numren är unika");
        }
        film
    }

    /// Runs everything through the engine. Returns the answers in the order they came.
    fn run(&self, fake: &Fake) -> (Vec<(u32, Result3)>, Option<Fault>) {
        self.through(Engine::new(fake.clone(), self.codec, true))
    }

    fn through<S: System>(&self, mut engine: Engine<S>) -> (Vec<(u32, Result3)>, Option<Fault>) {
        let answers: Arc<Mutex<Vec<(u32, Result3)>>> = Arc::default();
        let answer = |id: u32| -> Answer {
            let to = answers.clone();
            Box::new(move |result| to.lock().unwrap().push((id, result)))
        };
        // Only one of the lists has anything in it. Two fields belong to the same picture.
        let fault = (self.h264.chunk_by(|a, b| a.id == b.id))
            .find_map(|fields| engine.h264(&fields.iter().collect::<Vec<_>>(), answer(fields[0].id)).err())
            .or_else(|| self.hevc.iter().find_map(|p| engine.hevc(p, answer(p.id)).err()));
        drop(engine);
        (Arc::try_unwrap(answers).ok().unwrap().into_inner().unwrap(), fault)
    }

    fn same(&self, id: u32, pixels: &Pixels) -> bool {
        let right = &self.right[&id].0;
        let (Pixels::Memory { at, .. } | Pixels::Card { at, .. }) = right.pixels;
        let mut ours = right.clone();
        ours.pixels = match pixels {
            Pixels::Memory { owner, .. } => Pixels::Memory { owner: owner.clone(), at },
            Pixels::Card { owner, .. } => Pixels::Card { owner: owner.clone(), at },
        };
        (0..3).all(|n| points(ours.plane(n)) == points(right.plane(n)))
    }
}

fn points(view: View) -> Vec<u16> {
    let row = |y: usize| y * view.stride..y * view.stride + view.width;
    (0..view.height)
        .flat_map(|y| match view.samples {
            Samples::U8(s) => s[row(y)].iter().map(|&v| v.into()).collect::<Vec<u16>>(),
            Samples::U16(s) => s[row(y)].to_vec(),
        })
        .collect()
}

const SMALL: &str = "testsrc2=size=360x202:rate=25:duration=2";

fn x264(extra: &'static str) -> Vec<&'static str> {
    vec!["libx264", "-preset", "fast", "-pix_fmt", "yuv420p", "-x264-params", extra]
}

fn films() -> [Film; 4] {
    [
        Film::new(Codec::H264, SMALL, &x264("keyint=20:bframes=3:slices=3"), &[]),
        Film::new(Codec::H264, "testsrc2=size=360x204:rate=25:duration=2", &x264("keyint=20:bframes=3:open-gop=1:tff=1"), &[]),
        Film::new(Codec::Hevc, SMALL, &["libx265", "-pix_fmt", "yuv420p", "-x265-params", "keyint=20:log-level=error"], &[]),
        Film::new(Codec::Hevc, SMALL, &["libx265", "-pix_fmt", "yuv420p10le", "-x265-params", "keyint=20:open-gop=1:log-level=error"], &[]),
    ]
}

#[test]
fn varje_bild_blir_som_i_programvaran() {
    for (n, film) in films().iter().enumerate() {
        for whole in [false, true] {
            let fake = Fake::default();
            fake.0.lock().unwrap().whole = whole;
            let (answers, fault) = film.run(&fake);
            assert_eq!(fault, None);
            assert_eq!(answers.len(), 50);
            let order: Vec<u32> = film.h264.iter().map(|p| p.id).chain(film.hevc.iter().map(|p| p.id)).collect();
            assert!(answers.iter().map(|a| a.0).eq(order), "svaren kommer i avkodningsordning");
            for (id, result) in &answers {
                let (pixels, good) = result.as_ref().unwrap();
                assert!(*good && film.same(*id, pixels), "film {n}, bild {id}");
            }
            assert_eq!(fake.0.lock().unwrap().opened, [true]);
        }
    }
}

#[test]
fn efter_ett_hal_borjar_en_ny_avkodare_vid_nasta_startpunkt() {
    for (codec, encoder) in [
        (Codec::H264, x264("keyint=15:scenecut=0:bframes=2:open-gop=1")),
        (Codec::Hevc, vec!["libx265", "-pix_fmt", "yuv420p", "-x265-params", "keyint=15:scenecut=0:open-gop=1:log-level=error"]),
    ] {
        let film = Film::new(codec, SMALL, &encoder, &[20]);
        let fake = Fake::default();
        let (answers, fault) = film.run(&fake);
        assert_eq!(fault, None);
        assert_eq!(answers.len(), film.h264.len() + film.hevc.len());
        let opened = fake.0.lock().unwrap().opened.len();
        assert!(opened == 2, "{codec:?}: {opened}");
        let mut good = 0;
        for (id, result) in &answers {
            let (pixels, whole) = result.as_ref().unwrap();
            if *whole && film.right.get(id).is_some_and(|r| r.1) {
                assert!(film.same(*id, pixels), "{codec:?}: bild {id}");
                good += 1;
            }
        }
        println!("{codec:?}: {good} hela av {}, {opened} avkodare", answers.len());
        assert!(good >= 40, "{good}");
        assert!(answers.iter().rev().take(5).all(|a| a.1.as_ref().unwrap().1), "hel igen på slutet");
    }
}

#[test]
fn felen_betyder_olika_saker() {
    let film = Film::new(Codec::H264, SMALL, &x264("keyint=10:bframes=0"), &[]);
    let with = |faults: &[(usize, i32, bool)]| {
        let fake = Fake::default();
        fake.0.lock().unwrap().faults = faults.iter().map(|&(n, code, now)| (n, (code, now))).collect();
        film.run(&fake)
    };
    // A broken picture is replaced by the previous one, but is not counted as whole.
    for now in [true, false] {
        let (answers, fault) = with(&[(4, NO_REFERENCE, now)]);
        assert_eq!((fault, answers.len()), (None, 50));
        let (pixels, whole) = answers[3].1.as_ref().unwrap();
        assert!(!whole && film.same(answers[2].0, pixels) && !film.same(answers[3].0, pixels));
    }
    // If there is no picture yet, it becomes gray.
    let (answers, _) = with(&[(1, BAD_DATA, true)]);
    let (Pixels::Memory { owner, .. }, false) = answers[0].1.as_ref().unwrap() else { panic!() };
    assert!(matches!(owner.plane(1), View { samples: Samples::U8(s), .. } if s.iter().all(|&v| v == 128)));
    // The rest is over for good, for all that are waiting too.
    for (code, never) in [(-12910, true), (-12903, false), (-1, false)] {
        let (answers, fault) = with(&[(4, code, false)]);
        assert_eq!(matches!(fault, Some(Fault::Never(_))), never, "{code}");
        assert!(fault.is_some() && answers.len() == 4 && answers[3].1.as_ref().err() == fault.as_ref());
    }
    // Two starting points in a row that fail: then it is not the stream's fault.
    let (_, fault) = with(&[(11, BAD_DATA, true), (21, BAD_DATA, true)].into_iter().chain((12..21).map(|n| (n, BAD_DATA, true))).collect::<Vec<_>>());
    assert!(matches!(fault, Some(Fault::Gone(_))));
}

#[test]
fn det_som_inte_gar_nekas_genast() {
    let film = Film::new(Codec::H264, SMALL, &x264("keyint=50:bframes=0"), &[]);
    let fake = Fake::default();
    fake.0.lock().unwrap().refuses = Some(-12906);
    let (answers, fault) = film.run(&fake);
    assert!(answers.is_empty() && matches!(fault, Some(Fault::Never(_))));
    let full = Film::new(Codec::H264, SMALL, &["libx264", "-pix_fmt", "yuv444p"], &[]);
    let fake = Fake::default();
    assert!(matches!(full.run(&fake).1, Some(Fault::Never(_))));
    assert_eq!(fake.0.lock().unwrap().described, 0);
}

#[test]
fn nya_parametrar_mitt_i_byter_bara_om_det_gar() {
    let mut film = Film::new(Codec::H264, SMALL, &x264("keyint=20:bframes=0:scenecut=0"), &[]);
    // The same PPS with a different number is also in the stream, from picture 5.
    let extra = Raw::from(&[0x68, 0b0101_1111, 0x80][..]);
    for picture in &mut film.h264[5..] {
        picture.known = picture.known.iter().cloned().chain([extra.clone()]).collect();
    }
    let run = |film: &Film, stiff: bool| {
        let fake = Fake::default();
        fake.0.lock().unwrap().stiff = stiff;
        let (_, fault) = film.run(&fake);
        let world = fake.0.lock().unwrap();
        (fault, world.opened.len(), world.described)
    };
    // Just a parameter no one uses: waits for the next IDR picture.
    assert_eq!(run(&film, false), (None, 1, 2));
    assert_eq!(run(&film, true), (None, 2, 2));
    // The picture needs it: then it must go in at once.
    for picture in &mut film.h264[5..] {
        let mut pps = (*picture.pps).clone();
        pps.raw = extra.clone();
        picture.pps = Arc::new(pps);
    }
    assert_eq!(run(&film, false), (None, 1, 2));
    assert!(matches!(run(&film, true), (Some(Fault::Gone(_)), 1, 2)));
}

impl Film {
    /// Through the player's decoder, as with any GPU. Returns how many
    /// pictures the GPU managed, and who decoded.
    fn played(&self, choice: &Choice, what: &str) -> Vec<crate::video::card::Route> {
        let codec = if self.codec == Codec::H264 { crate::demux::Codec::H264 } else { crate::demux::Codec::Hevc };
        let software = kort::alone(codec, &[], &self.packets);
        let (pictures, routes) = kort::play(codec, &[], &self.packets, choice, std::time::Duration::ZERO);
        println!("{what}: {} bilder, {routes:?}", pictures.len());
        kort::whole_same(&pictures, &software, what);
        if software.iter().all(|p| !p.damaged) {
            kort::same(&pictures, &software, what);
        }
        routes
    }
}

#[test]
fn som_ett_kort_i_spelaren() {
    let fake = Fake::default();
    fake.0.lock().unwrap().prompt = true;
    let maker = move |codec| Ok(Box::new(Card::new(fake.clone(), codec, false)) as Box<dyn crate::video::card::Engine>);
    let choice = Choice::Engine(Arc::new(maker), std::time::Duration::from_secs(600));
    let lossy = Film::new(Codec::H264, SMALL, &x264("keyint=15:scenecut=0:bframes=2:open-gop=1"), &[20]);
    for (n, film) in films().iter().chain([&lossy]).enumerate() {
        let routes = film.played(&choice, &format!("film {n}"));
        assert!(routes.len() == 1 && routes[0].card.as_deref() == Some("VideoToolbox"), "{routes:?}");
    }
}

/// VP9 and AV1 with eight and ten bits, odd dimensions, hidden pictures and a new size midway.
fn whole_films() -> Vec<(String, crate::demux::Codec, Vec<Packet>)> {
    use crate::demux::{Codec::*, mkv::MkvDemuxer};
    let packets = |file: &[u8]| -> Vec<Packet> {
        let mut demuxer = MkvDemuxer::new();
        demuxer.push(file);
        demuxer.finish();
        std::iter::from_fn(|| demuxer.next_packet()).collect()
    };
    let one = |codec: crate::demux::Codec, size: &str, encoder: &[&str]| {
        let source = format!("testsrc2=size={size}:rate=25:duration=2");
        let args = [&["-f", "lavfi", "-i", &source, "-c:v"], encoder, &["-f", "matroska"]].concat();
        (format!("{codec:?} {size}"), codec, packets(&common::ffmpeg(&args, &[])))
    };
    // It makes hidden pictures only when it encodes in two passes.
    let vp9 = |size, format| {
        let log = common::Temp::unique("-varv");
        let source = format!("testsrc2=size={size}:rate=25:duration=2");
        let turn = |pass: &str, to: &str| {
            let args = ["-f", "lavfi", "-i", &source, "-c:v", "libvpx-vp9", "-auto-alt-ref", "1", "-lag-in-frames", "25", "-deadline", "good", "-cpu-used", "4", "-g", "40", "-b:v", "300k", "-pix_fmt", format];
            common::ffmpeg(&[&args[..], &["-passlogfile", &log.0, "-pass", pass, "-f", to]].concat(), &[])
        };
        turn("1", "null");
        let film = packets(&turn("2", "matroska"));
        let _ = std::fs::remove_file(format!("{}-0.log", log.0));
        (format!("Vp9 {size}"), Vp9, film)
    };
    let av1 = |size, format| one(Av1, size, &["libsvtav1", "-preset", "10", "-g", "24", "-pix_fmt", format]);
    let mut films = vec![vp9("360x202", "yuv420p"), vp9("322x182", "yuv420p10le"), vp9("353x201", "yuv420p"), av1("360x202", "yuv420p"), av1("322x182", "yuv420p10le")];
    let (mut joined, next) = (vp9("360x202", "yuv420p"), vp9("480x270", "yuv420p"));
    joined.0 += " och större";
    joined.2.extend(next.2);
    films.push(joined);
    films
}

fn fake_choice(fake: &Fake) -> Choice {
    let fake = fake.clone();
    Choice::Engine(Arc::new(move |codec| Ok(Box::new(Card::new(fake.clone(), codec, false)) as Box<dyn crate::video::card::Engine>)), std::time::Duration::from_secs(600))
}

#[test]
fn vp9_och_av1_blir_som_i_programvaran() {
    for (name, codec, packets) in whole_films() {
        let fake = Fake::default();
        let software = kort::alone(codec, &[], &packets);
        let (pictures, routes) = kort::play(codec, &[], &packets, &fake_choice(&fake), std::time::Duration::ZERO);
        let hidden = fake.0.lock().unwrap().hidden;
        println!("{name}: {} bilder i {} paket, {hidden} dolda, {routes:?}", pictures.len(), packets.len());
        assert!(hidden > 0, "{name}: inga dolda bilder");
        assert!(pictures.len() >= 50 && routes.len() == 1 && routes[0].card.is_some(), "{name}: {routes:?}");
        kort::same(&pictures, &software, &name);
    }
}

#[test]
fn programvaran_tar_over_nar_dolda_bilder_inte_lamnas_ut() {
    let (name, codec, packets) = whole_films().swap_remove(0);
    let fake = Fake::default();
    fake.0.lock().unwrap().shy = true;
    let software = kort::alone(codec, &[], &packets);
    let (pictures, routes) = kort::play(codec, &[], &packets, &fake_choice(&fake), std::time::Duration::ZERO);
    assert!(routes.len() == 2 && routes[1].card.is_none() && routes[1].why.contains("hidden"), "{routes:?}");
    kort::same(&pictures, &software, &name);
}

/// The real GPU. Which formats it handles depends on the hardware: the report says which, and then
/// every picture must be right.
#[cfg(target_vendor = "apple")]
#[test]
fn videotoolbox_vp9_och_av1() {
    let choice = if std::env::var_os("DOPE_NO_CARD").is_some() { Choice::Yes } else { Choice::Auto };
    for (name, codec, packets) in whole_films() {
        let software = kort::alone(codec, &[], &packets);
        let (pictures, routes) = kort::play(codec, &[], &packets, &choice, std::time::Duration::ZERO);
        println!("{name}: {} bilder, {routes:?}", pictures.len());
        kort::same(&pictures, &software, &name);
    }
}

/// The real system, which prints every error it gives and every decoder
/// that is opened. If something crashes, it prints where.
#[cfg(target_vendor = "apple")]
struct Telling(system::VideoToolbox);

#[cfg(target_vendor = "apple")]
impl Telling {
    fn new() -> Self {
        extern "C" fn crashed(signal: i32) {
            let trace = std::backtrace::Backtrace::force_capture().to_string();
            let trace: Vec<_> = trace.lines().filter(|l| !l.contains(" at ")).take(25).collect();
            println!("KRASCH, signal {signal}, i {:?}\n{}", std::thread::current().name(), trace.join("\n"));
            std::process::exit(128 + signal);
        }
        unsafe extern "C" {
            fn signal(signal: i32, handler: extern "C" fn(i32)) -> usize;
        }
        // SAFETY: only in tests, and the process is over anyway.
        [4, 5, 10, 11].into_iter().for_each(|n| _ = unsafe { signal(n, crashed) });
        Self(system::VideoToolbox)
    }
}

#[cfg(target_vendor = "apple")]
impl System for Telling {
    type Buffer = system::Image;
    type Description = crate::apple::Object;
    type Session = system::Session;

    fn describe(&self, codec: Codec, shape: &Shape, sets: &[&[u8]]) -> Result<Self::Description, i32> {
        self.0.describe(codec, shape, sets).inspect_err(|code| println!("parametrarna: {code}"))
    }

    fn open(&self, description: &Self::Description, shape: &Shape, card: bool, heard: Heard<Self::Buffer>) -> Result<Self::Session, i32> {
        let told: Heard<Self::Buffer> = Arc::new(move |number, result| heard(number, result.inspect_err(|code| println!("bild {number}: {code}"))));
        let session = self.0.open(description, shape, card, told).inspect_err(|code| println!("öppnas inte: {code}"))?;
        println!("öppnad för {shape:?}, krets: {}", session.card());
        Ok(session)
    }

    fn accepts(&self, session: &Self::Session, description: &Self::Description) -> bool {
        self.0.accepts(session, description)
    }

    fn decode(&self, session: &Self::Session, description: &Self::Description, sample: &[u8], number: usize) -> Result<(), i32> {
        self.0.decode(session, description, sample, number).inspect_err(|code| println!("bild {number}, genast: {code}"))
    }
}

/// The real GPU in the player, the way "hwdec=auto" chooses it.
#[cfg(target_vendor = "apple")]
#[test]
fn videotoolbox_i_spelaren() {
    let choice = if std::env::var_os("DOPE_NO_CARD").is_some() { Choice::Yes } else { Choice::Auto };
    for (n, film) in films().iter().enumerate() {
        let routes = film.played(&choice, &format!("film {n}"));
        assert!(n == 1 || (routes.len() == 1 && routes[0].card.is_some()), "{routes:?}");
    }
}

/// The real one. The reference is our own software, bit for bit. Fields are the only thing
/// the hardware may refuse.
#[cfg(target_vendor = "apple")]
#[test]
fn videotoolbox_ger_samma_bilder() {
    let any = std::env::var_os("DOPE_NO_CARD").is_some();
    for (n, film) in films().iter().enumerate() {
        let started = std::time::Instant::now();
        let (answers, fault) = film.through(Engine::new(Telling::new(), film.codec, !any));
        println!("film {n}, {:?}: {} svar på {:?}, {fault:?}", film.codec, answers.len(), started.elapsed());
        if n == 1 && fault.is_some() {
            assert!(matches!(fault, Some(Fault::Never(_))), "ska inte provas igen: {fault:?}");
            continue;
        }
        assert_eq!((fault, answers.len()), (None, 50));
        for (id, result) in &answers {
            let (pixels, whole) = result.as_ref().unwrap();
            assert!(*whole && film.same(*id, pixels), "film {n}, bild {id}, hel: {whole}");
        }
    }
}

/// Does it come back after a gap, and does it survive the broken parts without crashing?
#[cfg(target_vendor = "apple")]
#[test]
fn videotoolbox_hamtar_sig_efter_ett_hal() {
    let any = std::env::var_os("DOPE_NO_CARD").is_some();
    let film = Film::new(Codec::H264, SMALL, &x264("keyint=15:scenecut=0:bframes=2:open-gop=1"), &[20]);
    let (answers, fault) = film.through(Engine::new(Telling::new(), film.codec, !any));
    let good = answers.iter().filter(|(id, r)| r.as_ref().is_ok_and(|(p, whole)| *whole && film.right.get(id).is_some_and(|r| r.1) && film.same(*id, p))).count();
    println!("{good} rätta av {}, {fault:?}", answers.len());
    for (id, result) in &answers {
        let whole = result.as_ref().is_ok_and(|r| r.1);
        let same = film.right.contains_key(id) && result.as_ref().is_ok_and(|r| film.same(*id, &r.0));
        print!("{id}:{}{}{} ", if whole { "hel" } else { "-" }, if same { "=" } else { "" }, if film.right.get(id).is_some_and(|r| r.1) { "" } else { "(facit skadat)" });
    }
    println!();
    assert!(fault.is_none() && good >= 38, "{good}");
}

/// A channel in 4:2:0 that claims to be RGB: the system must be told the truth.
#[cfg(target_vendor = "apple")]
#[test]
fn felmarkt_rgb_marks_om() {
    let film = Film::new(Codec::H264, SMALL, &[&x264("keyint=20:bframes=0")[..], &["-bsf:v", "h264_metadata=matrix_coefficients=0"]].concat(), &[]);
    let any = std::env::var_os("DOPE_NO_CARD").is_some();
    let (answers, fault) = film.through(Engine::new(Telling::new(), film.codec, !any));
    assert_eq!((fault, answers.len()), (None, 50));
    let right = &film.right[&answers[0].0].0;
    assert_eq!(right.format.colour.matrix, crate::video::Matrix::Rgb, "märkningen kom inte med");
    let card = Picture { pixels: answers[0].1.as_ref().unwrap().0.clone(), ..right.clone() };
    assert!(matches!(card.pixels, Pixels::Card { .. }));
    for picture in [card, right.clone()] {
        assert!(crate::apple::pixels::marked_601(&crate::apple::pixels::buffer(&Arc::new(picture)).unwrap()));
    }
}
