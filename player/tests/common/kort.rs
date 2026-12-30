//! A mock GPU that decodes in software, one picture at a time, and that can
//! break in every way. It only gets what a real GPU gets, and
//! objects when that is not enough.
#![allow(dead_code)]
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::video::card::{self, Choice, Engine, Fault, Reply, Route};
use dopeplayer::video::{Decoder, Memory, Picture, Pixels, Plane, Samples, View, h264, hevc};
use std::collections::VecDeque;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::atomic::{AtomicU32, AtomicUsize, Ordering};
use std::sync::mpsc::{Sender, channel};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

/// How the GPU breaks.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Break {
    /// The picture is not accepted.
    Refuse,
    /// The GPU cannot handle the stream.
    Never,
    /// The error comes as an answer.
    Answer,
    /// The answer disappears.
    Drop,
    /// The GPU never answers, neither for this picture nor for more.
    Hang,
    /// Our own code for the GPU breaks.
    Panic,
    /// A single pixel in the picture is wrong, and the GPU says nothing about it.
    Flip,
    /// The picture and those after it are right, but take 50 ms each.
    Slow,
    /// The picture and those after it take 15 ms on the GPU, and 15 to fetch from there.
    Fetch,
}

/// Takes its time the first time someone reads it.
struct Far {
    pixels: Pixels,
    here: OnceLock<()>,
}

impl Memory for Far {
    fn plane(&self, index: usize) -> View<'_> {
        self.here.get_or_init(|| std::thread::sleep(Duration::from_millis(15)));
        let Pixels::Memory { owner, .. } = &self.pixels else { unreachable!() };
        owner.plane(index)
    }
}

pub const BREAKS: [Break; 6] = [Break::Refuse, Break::Never, Break::Answer, Break::Drop, Break::Hang, Break::Panic];

/// What all engines from the same mock GPU share.
#[derive(Default)]
pub struct Log {
    /// Pictures that the GPU has decoded, and how many times it has been opened.
    pub decoded: AtomicUsize,
    pub opened: AtomicU32,
    /// Engines that exist now.
    pub alive: AtomicUsize,
    pub wrong: Mutex<Vec<String>>,
}

impl Log {
    fn wrong(&self, what: String) {
        self.wrong.lock().unwrap().push(what);
    }
}

struct Fake {
    h264: h264::Decoder,
    hevc: hevc::Decoder,
    /// The pictures that are on the GPU.
    held: Vec<u32>,
    count: usize,
    fails: Option<(usize, Break)>,
    answers: Option<Sender<(Reply, Answer)>>,
    kept: Vec<Reply>,
    /// The next picture must have one wrong pixel.
    flip: bool,
    far: bool,
    log: Arc<Log>,
}

enum Answer {
    Done(Pixels, bool),
    Fail(Fault),
    Drop,
}

/// The same picture, but the smallest bit in a pixel in the middle of it is different.
fn flipped(pixels: &Pixels) -> Pixels {
    let Pixels::Memory { owner, at } = pixels else { panic!("bilden är inte i minnet") };
    let views = [0, 1, 2].map(|n| owner.plane(n));
    macro_rules! changed {
        ($kind:ident) => {{
            let mut planes = views.map(|v| {
                let Samples::$kind(data) = v.samples else { panic!("planen är olika") };
                Plane { data: data.to_vec(), stride: v.stride }
            });
            let middle = views[0].height / 2 * views[0].stride + views[0].width / 2;
            planes[0].data[middle] ^= 1;
            let Pixels::Memory { owner, .. } = Pixels::from(planes) else { unreachable!() };
            Pixels::Memory { owner, at: *at }
        }};
    }
    if matches!(views[0].samples, Samples::U8(_)) { changed!(U8) } else { changed!(U16) }
}

impl Drop for Fake {
    fn drop(&mut self) {
        self.log.alive.fetch_sub(1, Ordering::Relaxed);
    }
}

impl Fake {
    /// `None` when the picture is to be decoded, otherwise how it went instead.
    fn broken(&mut self, reply: Reply) -> Result<Reply, Result<(), Fault>> {
        self.count += 1;
        let Some((at, how)) = self.fails.filter(|(at, _)| self.count > *at) else { return Ok(reply) };
        match how {
            Break::Slow => {
                std::thread::sleep(Duration::from_millis(50));
                return Ok(reply);
            }
            Break::Fetch => {
                std::thread::sleep(Duration::from_millis(15));
                self.far = true;
                return Ok(reply);
            }
            Break::Flip => {
                self.flip = self.count == at + 1;
                return Ok(reply);
            }
            _ => {}
        }
        if self.count > at + 1 && how != Break::Hang && how != Break::Answer && how != Break::Drop {
            self.log.wrong("kortet fick en bild efter felet".into());
        }
        let answer = match how {
            Break::Refuse => return Err(Err(Fault::Gone("låtsasfel".into()))),
            Break::Never => return Err(Err(Fault::Never("låtsasfel".into()))),
            Break::Panic => std::panic::resume_unwind(Box::new("låtsasfel")),
            Break::Hang => {
                self.kept.push(reply);
                return Err(Ok(()));
            }
            Break::Answer => Answer::Fail(Fault::Gone("låtsasfel".into())),
            Break::Drop => Answer::Drop,
            Break::Flip | Break::Slow | Break::Fetch => unreachable!(),
        };
        self.send(reply, answer);
        Err(Ok(()))
    }

    fn send(&mut self, reply: Reply, mut answer: Answer) {
        if let (Answer::Done(pixels, _), true) = (&mut answer, std::mem::take(&mut self.flip)) {
            *pixels = flipped(pixels);
        }
        if let (Answer::Done(pixels, _), true) = (&mut answer, self.far) {
            let Pixels::Memory { at, .. } = *pixels else { panic!("bilden är inte i minnet") };
            *pixels = Pixels::Memory { owner: Arc::new(Far { pixels: pixels.clone(), here: OnceLock::new() }), at };
        }
        self.answers.as_ref().unwrap().send((reply, answer)).unwrap();
    }

    /// Releases what is no longer a reference, and checks that the rest exists.
    fn keep(&mut self, id: u32, listed: &[u32], used: &[u32]) -> Vec<u32> {
        let (kept, gone) = self.held.iter().partition(|&&held| listed.contains(&held) && held != id);
        self.held = kept;
        for id in used.iter().filter(|used| **used != id && !self.held.contains(used)) {
            self.log.wrong(format!("bild {id} finns inte på kortet"));
        }
        self.held.push(id);
        gone
    }
}

impl Engine for Fake {
    fn name(&self) -> String {
        "låtsaskort".into()
    }

    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Result<(), Fault> {
        let reply = match self.broken(reply) {
            Ok(reply) => reply,
            Err(result) => return result,
        };
        let first = fields[0];
        let fitting = match fields {
            [one] => one.structure == h264::Structure::Frame,
            [a, b] => a.id == b.id && !a.second_field && b.second_field && a.structure != b.structure,
            _ => false,
        };
        if !fitting {
            self.log.wrong(format!("fälten hör inte ihop: {:?}", fields.iter().map(|f| (f.id, f.structure)).collect::<Vec<_>>()));
        }
        let listed: Vec<u32> = fields.iter().flat_map(|f| f.refs.iter().map(|r| r.id)).collect();
        let used: Vec<u32> = fields.iter().flat_map(|f| f.used_refs()).collect();
        let mut events: VecDeque<_> = self.keep(first.id, &listed, &used).into_iter().map(h264::Event::Free).collect();
        events.extend(fields.iter().map(|&f| h264::Event::Decode(Box::new(f.clone()))));
        events.push_back(h264::Event::Show(h264::Shown {
            id: first.id,
            pts: None,
            poc: first.poc.map(Some),
            trust: first.trust,
            idr: first.idr,
            key: first.idr,
            kind: first.kind,
            field_coded: fields.len() == 2,
            pic_struct: None,
            sps: first.sps.clone(),
        }));
        self.h264.resume(h264::Frontend::default(), events);
        let Some(output) = self.h264.next() else {
            let why = self.h264.stats().unsupported.unwrap_or("ingen bild");
            return Err(Fault::Never(why.into()));
        };
        self.log.decoded.fetch_add(1, Ordering::Relaxed);
        self.send(reply, Answer::Done(output.picture().pixels, !output.damaged));
        Ok(())
    }

    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Result<(), Fault> {
        let reply = match self.broken(reply) {
            Ok(reply) => reply,
            Err(result) => return result,
        };
        let used: Vec<u32> = picture.refs[..picture.curr_refs()].iter().filter_map(|r| r.id).collect();
        if used.len() != picture.curr_refs() {
            self.log.wrong("en referens saknas".into());
        }
        let listed: Vec<u32> = picture.refs.iter().filter_map(|r| r.id).collect();
        let mut events: VecDeque<_> = self.keep(picture.id, &listed, &used).into_iter().map(hevc::Event::Free).collect();
        events.push_back(hevc::Event::Decode(Box::new(picture.clone())));
        events.push_back(hevc::Event::Show(hevc::Shown {
            id: picture.id,
            pts: None,
            poc: picture.poc,
            trust: picture.trust,
            irap: picture.irap,
            key: picture.irap,
            kind: picture.kind,
            pic_timing: picture.pic_timing,
            colour: picture.colour.clone(),
            sps: picture.sps.clone(),
        }));
        self.hevc.resume(hevc::Frontend::new(), events);
        let Some(frame) = self.hevc.wait_frame() else {
            return Err(Fault::Never(self.hevc.unsupported.unwrap_or("ingen bild").into()));
        };
        self.log.decoded.fetch_add(1, Ordering::Relaxed);
        self.send(reply, Answer::Done(frame.picture().pixels, !frame.damaged));
        Ok(())
    }
}

/// A GPU that breaks after this many pictures. `fails` is told which
/// time in order it is opened. A lost GPU is tried again after `retry`.
pub fn choice(log: &Arc<Log>, retry: Duration, fails: impl Fn(u32) -> Option<(usize, Break)> + Send + Sync + 'static) -> Choice {
    let log = log.clone();
    let make = move |_: card::Codec| {
        let time = log.opened.fetch_add(1, Ordering::Relaxed);
        let fails = fails(time);
        match fails {
            Some((usize::MAX, Break::Never)) => return Err(Fault::Never("finns inte".into())),
            Some((usize::MAX, Break::Panic)) => std::panic::resume_unwind(Box::new("låtsasfel")),
            Some((usize::MAX, _)) => return Err(Fault::Gone("upptaget".into())),
            _ => {}
        }
        let (answers, queue) = channel::<(Reply, Answer)>();
        // The answers come from another thread, sometimes late.
        std::thread::spawn(move || {
            for (n, (reply, answer)) in queue.into_iter().enumerate() {
                if n % 5 == 0 {
                    std::thread::sleep(Duration::from_micros(300));
                }
                match answer {
                    Answer::Done(pixels, sound) => reply.done(pixels, sound),
                    Answer::Fail(fault) => reply.fail(fault),
                    Answer::Drop => drop(reply),
                }
            }
        });
        log.alive.fetch_add(1, Ordering::Relaxed);
        let mut software = hevc::Decoder::new();
        software.verify_hash = false;
        software.survive = true;
        Ok(Box::new(Fake {
            h264: h264::Decoder::with_threads(0),
            hevc: software,
            held: Vec::new(),
            count: 0,
            fails,
            answers: Some(answers),
            kept: Vec::new(),
            flip: false,
            far: false,
            log: log.clone(),
        }) as Box<dyn Engine>)
    };
    Choice::Engine(Arc::new(make), retry)
}

/// A shown picture: the time, whether it is damaged, the shape and the pixels.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Seen {
    pub time: Option<u64>,
    pub damaged: bool,
    pub size: (usize, usize),
    pub sum: u64,
}

pub fn seen(picture: &Picture) -> Seen {
    let mut sum = DefaultHasher::new();
    for plane in 0..3 {
        let view = picture.plane(plane);
        for y in 0..view.height {
            match view.samples {
                Samples::U8(s) => s[y * view.stride..][..view.width].hash(&mut sum),
                Samples::U16(s) => s[y * view.stride..][..view.width].hash(&mut sum),
            }
        }
    }
    let format = format!("{:?} {:?} {} {} {}", picture.format, picture.kind, picture.progressive, picture.top_first, picture.repeat_first);
    format.hash(&mut sum);
    Seen { time: picture.pts, damaged: picture.damaged, size: (picture.format.width, picture.format.height), sum: sum.finish() }
}

/// Plays the stream as the player's thread does. With `pause` that much time passes
/// between the packets.
pub fn play(codec: Codec, private: &[u8], packets: &[Packet], choice: &Choice, pause: Duration) -> (Vec<Seen>, Vec<Route>) {
    let mut decoder = Decoder::new(codec, private).unwrap();
    let early = decoder.use_card(choice);
    let (mut pictures, mut routes) = (Vec::new(), Vec::new());
    assert_eq!(early.is_some(), matches!(choice, Choice::No));
    routes.extend(std::iter::from_fn(|| decoder.news()));
    for packet in packets {
        decoder.push(packet);
        loop {
            let next = decoder.next_picture(false);
            routes.extend(std::iter::from_fn(|| decoder.news()));
            let Some(picture) = next else { break };
            pictures.push(seen(&picture));
        }
        if !pause.is_zero() {
            std::thread::sleep(pause);
        }
    }
    decoder.finish();
    loop {
        let next = decoder.next_picture(true);
        routes.extend(std::iter::from_fn(|| decoder.news()));
        let Some(picture) = next else { break };
        pictures.push(seen(&picture));
    }
    (pictures, routes)
}

/// What the software alone shows.
pub fn alone(codec: Codec, private: &[u8], packets: &[Packet]) -> Vec<Seen> {
    let (pictures, routes) = play(codec, private, packets, &Choice::No, Duration::ZERO);
    assert!(routes.is_empty());
    pictures
}

/// The GPU must not have seen anything it cannot handle, and all engines are gone.
pub fn sound(log: &Log) {
    assert_eq!(*log.wrong.lock().unwrap(), Vec::<String>::new());
    assert_eq!(log.alive.load(Ordering::Relaxed), 0, "en motor finns kvar");
}

pub fn same(card: &[Seen], software: &[Seen], what: &str) {
    if let Some(at) = (0..card.len().max(software.len())).find(|&at| card.get(at) != software.get(at)) {
        panic!("{what}: bild {at} skiljer, {} mot {} bilder\n{:?}\n{:?}", card.len(), software.len(), card.get(at), software.get(at));
    }
}

/// Tests a stream on everything: all the way on the GPU, every kind of error in various
/// places, a GPU that cannot be opened, and one that comes back.
/// `open` is whether pictures can build on what is before a starting point.
pub fn all(codec: Codec, private: &[u8], packets: &[Packet], name: &str, open: bool) {
    let software = alone(codec, private, packets);
    assert!(software.len() > 5, "{name}: bara {} bilder", software.len());
    let long = Duration::from_secs(600);
    let log = Arc::new(Log::default());
    let (pictures, routes) = play(codec, private, packets, &choice(&log, long, |_| None), Duration::ZERO);
    same(&pictures, &software, name);
    assert!(routes.len() == 1 && routes[0].card.is_some(), "{name}: {routes:?}");
    sound(&log);
    let count = log.decoded.load(Ordering::Relaxed);
    assert!(count >= software.len() / 2, "{name}: kortet avkodade bara {count}");

    for how in BREAKS {
        // Waiting for a GPU that hangs takes two seconds.
        let places = if how == Break::Hang { vec![count / 2] } else { vec![0, 1, 2, count / 3, count / 2, count - 2, count - 1] };
        for at in places {
            let what = format!("{name}, {how:?} vid bild {at} av {count}");
            let log = Arc::new(Log::default());
            let (pictures, routes) = play(codec, private, packets, &choice(&log, long, move |_| Some((at, how))), Duration::ZERO);
            same(&pictures, &software, &what);
            assert!(routes.len() == 2 && routes[1].card.is_none() && !routes[1].why.is_empty(), "{what}: {routes:?}");
            sound(&log);
        }
    }
    for how in [Break::Never, Break::Refuse, Break::Panic] {
        let log = Arc::new(Log::default());
        let (pictures, routes) = play(codec, private, packets, &choice(&log, long, move |_| Some((usize::MAX, how))), Duration::ZERO);
        same(&pictures, &software, name);
        assert!(routes.len() == 1 && routes[0].card.is_none(), "{name}: {routes:?}");
    }
    // The GPU breaks every seventh picture and comes back at once, at the next
    // picture that it is possible to start on.
    let log = Arc::new(Log::default());
    let (pictures, routes) = play(codec, private, packets, &choice(&log, Duration::from_micros(1), |_| Some((7, Break::Answer))), Duration::ZERO);
    // The pictures shown before it, but that build on pictures from before the switch, are
    // the splice. Everything else is the same.
    let mut rest = software.iter();
    for picture in &pictures {
        assert!(rest.any(|other| other == picture), "{name}, fram och tillbaka: en bild som inte finns i programvaran");
    }
    let (back, lost) = (routes[1..].iter().filter(|r| r.card.is_some()).count(), software.len() - pictures.len());
    assert!(back > 0 && lost <= if open { 4 * back } else { 0 }, "{name}: {lost} bilder borta på {back} byten tillbaka");
    sound(&log);
    println!("{name}: {} bilder, {count} på kortet, {back} byten tillbaka, {lost} bilder borta i dem", software.len());
}

/// The whole pictures must be the same. After two seconds without a whole picture
/// the software shows a damaged one, and there the GPU switches to it: then there is one fewer,
/// and the answer is true.
pub fn whole_same(card: &[Seen], software: &[Seen], what: &str) -> bool {
    let whole = |all: &[Seen]| all.iter().copied().filter(|p| !p.damaged).collect::<Vec<_>>();
    let (card, software) = (whole(card), whole(software));
    let mut rest = software.iter();
    assert!(card.iter().all(|picture| rest.any(|other| other == picture)), "{what}: en bild som inte finns i programvaran");
    assert!(software.len() - card.len() <= 1, "{what}: {} mot {} bilder", card.len(), software.len());
    software.len() > card.len()
}
