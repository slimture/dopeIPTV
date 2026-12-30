//! The parsing of tiles (src/video/av1/tile/) against real streams.
//!
//! The parsing does not touch any pixels, so there is no picture to compare with.
//! The test is instead that the symbol decoder stands exactly at the end of the tile when
//! the last block has been read (exit_symbol, 8.2.4). Every symbol moves
//! the decoder a distance that depends on all symbols before it and on the table
//! it was read with, so a single misread symbol or wrongly chosen table makes
//! the end not match. Pictures that build on other pictures also inherit
//! tables, motion vectors and segments, so an error there shows in the next picture.
//!
//! The tests make small streams with aomenc, SvtAv1EncApp, rav1e and FFmpeg (with
//! libaom, SVT-AV1 and rav1e) and parse every tile in every picture. `Driver`
//! is what is needed around the parsing without pixels: what 7.20 saves per
//! reference slot (the tables, 7.19 and the segments), 7.9 and 7.21.
//!
//! If AV1_STROMMAR is set to a folder the streams are saved there between the runs.
//! Otherwise they are made in memory every time and nothing is saved.
//!
//! The quick tests take less than a minute. The long ones are marked `#[ignore]`:
//!
//! ```text
//! cargo test --release --test av1 rutor -- --ignored --nocapture
//! ```
//!
//! The long ones are controlled with environment variables:
//!
//! * `AV1_MAPP`: a folder with .ivf files that are also to be parsed, and
//!   `AV1_TRASIGA`: the start of the names (separated by commas) of the files there that
//!   are broken already from the encoder.
//! * `AV1_VARV`: how many times each stream is broken, or measured.
//! * `AV1_FALL`, or `AV1_KODARE`, `AV1_BILDER` and `AV1_FLAGGOR`: a single
//!   stream, for `ett_fall` and `fart`.
use std::collections::HashMap;
use std::io::{Read, Write};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::time::{Duration, Instant};

use dopeplayer::video::av1::cdf::Cdfs;
use dopeplayer::video::av1::consts::*;
use dopeplayer::video::av1::header::FrameHeader;
use dopeplayer::video::av1::lf::Cell;
use dopeplayer::video::av1::lr::{LrUnit, count_units_in_frame};
use dopeplayer::video::av1::mvpred::{MfFrame, MfMv, MfRef, OrderInfo, SavedMv, motion_field_estimation, save_motion_field};
use dopeplayer::video::av1::obu::{self, Obu, Parser, TileGroup};
use dopeplayer::video::av1::rec::*;
use dopeplayer::video::av1::tables::{NUM_4X4_BLOCKS_HIGH, NUM_4X4_BLOCKS_WIDE, TX_HEIGHT, TX_WIDTH};
use dopeplayer::video::av1::tile::{TileParser, TileSetup, color_map_size, scatter};
use dopeplayer::video::av1::types::{MiGrid, GridMut, GridRef, Mi};

// ---------------------------------------------------------------------------
// Programs and streams (the same helpers as in huvuden.rs)
// ---------------------------------------------------------------------------

/// At most two programs run at a time, each with one thread. The heavy
/// computation in the tests themselves also takes a turn.
struct Turn;

static BUSY: Mutex<usize> = Mutex::new(0);
static FREE: Condvar = Condvar::new();

fn turn() -> Turn {
    let mut busy = BUSY.lock().unwrap_or_else(|e| e.into_inner());
    while *busy >= 2 {
        busy = FREE.wait(busy).unwrap_or_else(|e| e.into_inner());
    }
    *busy += 1;
    Turn
}

impl Drop for Turn {
    fn drop(&mut self) {
        *BUSY.lock().unwrap_or_else(|e| e.into_inner()) -= 1;
        FREE.notify_one();
    }
}

/// The thread's time on the processor. The wall clock says nothing about the parsing when
/// the machine is busy with something else. Where the thread's time cannot be read (other
/// than Linux) the clock has to do anyway.
fn cpu_time() -> Duration {
    static START: OnceLock<Instant> = OnceLock::new();
    // The first number in schedstat is the thread's time on the processor in nanoseconds.
    let on_cpu: Option<u64> = std::fs::read_to_string("/proc/thread-self/schedstat").ok().and_then(|stat| stat.split_whitespace().next()?.parse().ok());
    match on_cpu {
        Some(nanos) => Duration::from_nanos(nanos),
        None => START.get_or_init(Instant::now).elapsed(),
    }
}

/// This is how long a tile may take: a fixed part and a part per pixel. The work
/// grows at most with the area of the tile whatever the data looks like. Real and broken
/// tiles take at most some tens of nanoseconds per pixel, so the limit
/// only catches what has got stuck.
const TILE_TIME: Duration = Duration::from_secs(2);
const PIXEL_NANOS: u64 = 2000;

/// Runs a program with `input` on stdin. Returns stdout.
fn run(program: &str, args: &[String], input: &[u8]) -> Vec<u8> {
    let _turn = turn();
    struct Running(Child);
    impl Drop for Running {
        fn drop(&mut self) {
            // Also when the test fails: no program is left behind.
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
    let mut command = Command::new(if cfg!(windows) { program } else { "nice" });
    if !cfg!(windows) {
        command.args(["-n", "15", program]);
    }
    let child = command
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap_or_else(|error| panic!("testerna behöver {program}: {error}"));
    let mut child = Running(child);
    let mut stdin = child.0.stdin.take().unwrap();
    let mut stdout = child.0.stdout.take().unwrap();
    let mut stderr = child.0.stderr.take().unwrap();
    let (out, err) = std::thread::scope(|scope| {
        scope.spawn(move || {
            let _ = stdin.write_all(input);
        });
        let out = scope.spawn(move || {
            let mut out = Vec::new();
            let _ = stdout.read_to_end(&mut out);
            out
        });
        let mut err = Vec::new();
        let _ = stderr.read_to_end(&mut err);
        (out.join().unwrap(), String::from_utf8_lossy(&err).into_owned())
    });
    let status = child.0.wait().unwrap();
    assert!(status.success(), "{program} {args:?} misslyckades:\n{err}");
    out
}

fn strings(args: &[&str]) -> Vec<String> {
    args.iter().map(|arg| arg.to_string()).collect()
}

/// What the pictures show.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
enum Scene {
    /// A surface that glides.
    Pan,
    /// Noise that changes every picture.
    Noise,
    /// Flat colors, sharp edges and characters that recur.
    Screen,
    /// Like Pan, but with a cut in the middle.
    Cut,
    /// A surface that turns and grows, over one that stands still.
    Turn,
    /// Like Screen but still, except for a window where the content scrolls by whole pixels.
    Window,
}

/// The pictures that are encoded.
#[derive(Clone, Copy, Debug, Hash)]
struct Clip {
    width: usize,
    height: usize,
    frames: usize,
    bit_depth: u8,
    /// 420, 422 or 444.
    layout: u16,
    scene: Scene,
}

const fn clip(width: usize, height: usize, frames: usize) -> Clip {
    Clip { width, height, frames, bit_depth: 8, layout: 420, scene: Scene::Pan }
}

impl Clip {
    const fn depth(self, bit_depth: u8) -> Clip {
        Clip { bit_depth, ..self }
    }

    const fn layout(self, layout: u16) -> Clip {
        Clip { layout, ..self }
    }

    const fn scene(self, scene: Scene) -> Clip {
        Clip { scene, ..self }
    }
}

fn hash(x: u32, y: u32, seed: u32) -> u32 {
    let mut h = x.wrapping_mul(0x9e37_79b1) ^ y.wrapping_mul(0x85eb_ca77) ^ seed.wrapping_mul(0xc2b2_ae3d);
    h ^= h >> 15;
    h = h.wrapping_mul(0x2c1b_3c6d);
    h ^= h >> 12;
    h = h.wrapping_mul(0x297a_2d39);
    h ^ (h >> 15)
}

/// A smooth surface with details in two sizes. `u` and `v` are in 1/256 pixel
/// and the answer is 0 to 1023.
fn texture(u: i64, v: i64, seed: u32) -> u32 {
    let layer = |shift: u32, seed: u32| -> i64 {
        let cell = 256i64 << shift;
        let (ix, fx) = (u.div_euclid(cell), u.rem_euclid(cell));
        let (iy, fy) = (v.div_euclid(cell), v.rem_euclid(cell));
        let corner = |dx: i64, dy: i64| i64::from(hash((ix + dx) as u32, (iy + dy) as u32, seed) & 1023);
        let top = corner(0, 0) * (cell - fx) + corner(1, 0) * fx;
        let bottom = corner(0, 1) * (cell - fx) + corner(1, 1) * fx;
        (top * (cell - fy) + bottom * fy) / (cell * cell)
    };
    ((layer(4, seed) * 3 + layer(2, seed + 1)) / 4) as u32
}

/// The value of a sample, 0 to 1023. `x` and `y` are in pixels of the luma plane.
fn sample(c: &Clip, plane: usize, x: i64, y: i64, t: i64) -> u32 {
    let seed = plane as u32 * 101;
    match c.scene {
        Scene::Pan => texture(x * 256 + t * 640, y * 256 + t * 320, seed),
        Scene::Cut => {
            let part = u32::from(t >= c.frames as i64 / 2);
            texture(x * 256 + t * 640, y * 256 + t * 320, seed + 7 * part)
        }
        Scene::Noise => hash(x as u32, y as u32, seed + 1000 + t as u32) & 1023,
        Scene::Screen | Scene::Window => {
            let (w, h) = (c.width as i64, c.height as i64);
            let inside = x >= w / 2 && x < w * 7 / 8 && y >= h / 4 && y < h * 5 / 8;
            let line = match c.scene {
                Scene::Screen => y + 2 * t,
                _ if inside => y + 3 * t,
                _ => y,
            };
            let glyph = hash((x / 8 % 5) as u32, (line / 8 % 3) as u32, 77);
            let ink = (glyph >> ((x % 8) + 8 * (line % 4))) & 1;
            let colours = [[940, 512, 512], [64, 512, 512], [400, 300, 700], [700, 650, 200]];
            colours[(ink + 2 * ((line / 32) as u32 & 1)) as usize][plane]
        }
        Scene::Turn => {
            // The center turns and grows a little for each picture; the edge stands still.
            let (cx, cy) = (c.width as i64 / 2, c.height as i64 / 2);
            let (dx, dy) = (x - cx, y - cy);
            let reach = (c.width.min(c.height) as i64 * 3) / 8;
            if dx * dx + dy * dy < reach * reach {
                let (cos, sin) = (256 - t * t / 2, 12 * t);
                let scale = 256 + 4 * t;
                let u = (dx * cos - dy * sin) * scale / 256;
                let v = (dx * sin + dy * cos) * scale / 256;
                texture(u + cx * 256, v + cy * 256, seed + 31)
            } else {
                texture(x * 256, y * 256, seed)
            }
        }
    }
}

/// The pictures as a y4m file.
fn y4m(c: &Clip) -> Vec<u8> {
    let tag = match (c.layout, c.bit_depth) {
        (420, 8) => "420jpeg".to_string(),
        (layout, 8) => format!("{layout}"),
        (layout, depth) => format!("{layout}p{depth}"),
    };
    let mut out = format!("YUV4MPEG2 W{} H{} F25:1 Ip A1:1 C{tag}\n", c.width, c.height).into_bytes();
    let (sub_x, sub_y) = match c.layout {
        444 => (0, 0),
        422 => (1, 0),
        _ => (1, 1),
    };
    for t in 0..c.frames {
        out.extend_from_slice(b"FRAME\n");
        for plane in 0..3 {
            let (sx, sy) = if plane == 0 { (0, 0) } else { (sub_x, sub_y) };
            for y in 0..(c.height + sy) >> sy {
                for x in 0..(c.width + sx) >> sx {
                    let value = sample(c, plane, (x << sx) as i64, (y << sy) as i64, t as i64);
                    match c.bit_depth {
                        8 => out.push((value >> 2) as u8),
                        10 => out.extend_from_slice(&(value as u16).to_le_bytes()),
                        _ => out.extend_from_slice(&((value << 2) as u16).to_le_bytes()),
                    }
                }
            }
        }
    }
    out
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
enum Prog {
    Aomenc,
    Svt,
    Rav1e,
    Ffmpeg,
}

/// A stream to make: encoder, pictures and flags.
#[derive(Clone, Copy, Debug, Hash)]
struct Case {
    name: &'static str,
    prog: Prog,
    clip: Clip,
    args: &'static [&'static str],
}

/// Encodes the pictures to an IVF file.
fn encode(case: &Case) -> Vec<u8> {
    let c = &case.clip;
    let frames = c.frames.to_string();
    let depth = c.bit_depth.to_string();
    let mut args: Vec<String> = Vec::new();
    // The speed is set here unless the case chooses its own.
    let given = |flag: &str| case.args.iter().any(|arg| arg.split('=').next() == Some(flag));
    let program = match case.prog {
        Prog::Aomenc => {
            args.extend(strings(&["--passes=1", "--threads=1", "--ivf", "-o", "-"]));
            if !given("--cpu-used") {
                args.push("--cpu-used=6".into());
            }
            args.push(format!("--limit={frames}"));
            if c.bit_depth > 8 {
                args.push(format!("--bit-depth={depth}"));
                args.push(format!("--input-bit-depth={depth}"));
            }
            match c.layout {
                444 => args.push("--i444".into()),
                422 => args.push("--i422".into()),
                _ => {}
            }
            args.extend(strings(case.args));
            args.push("-".into());
            "aomenc"
        }
        Prog::Svt => {
            args.extend(strings(&["-i", "stdin", "-b", "stdout", "--lp", "1", "-n", &frames]));
            if !given("--preset") {
                args.extend(strings(&["--preset", "10"]));
            }
            args.extend(strings(case.args));
            "SvtAv1EncApp"
        }
        Prog::Rav1e => {
            args.extend(strings(&["-", "-o", "-", "--threads", "1", "--limit", &frames]));
            if !given("--speed") {
                args.extend(strings(&["--speed", "10"]));
            }
            args.extend(strings(case.args));
            "rav1e"
        }
        Prog::Ffmpeg => {
            args.extend(strings(&["-hide_banner", "-loglevel", "error", "-f", "yuv4mpegpipe", "-i", "-", "-threads", "1"]));
            args.extend(strings(case.args));
            args.extend(strings(&["-f", "ivf", "-"]));
            "ffmpeg"
        }
    };
    let out = run(program, &args, &y4m(c));
    assert!(!out.is_empty(), "{}: kodaren gav ingenting", case.name);
    out
}

/// The packets in an IVF file: one per temporal unit. None if the file is not whole.
fn ivf_split(data: &[u8]) -> Option<Vec<Vec<u8>>> {
    if data.len() < 32 || &data[..4] != b"DKIF" {
        return None;
    }
    let mut pos = usize::from(u16::from_le_bytes([data[6], data[7]]));
    let mut packets = Vec::new();
    while pos + 12 <= data.len() {
        let size = u32::from_le_bytes(data[pos..pos + 4].try_into().unwrap()) as usize;
        packets.push(data.get(pos + 12..pos + 12 + size)?.to_vec());
        pos += 12 + size;
    }
    (pos == data.len()).then_some(packets)
}

fn ivf_packets(data: &[u8]) -> Vec<Vec<u8>> {
    ivf_split(data).expect("IVF-filen är inte hel")
}

/// The stream for a case, as packets. It is made once, however many tests
/// want it, and saved in AV1_STROMMAR if that is set.
fn packets(case: &Case) -> Arc<Vec<Vec<u8>>> {
    type Made = HashMap<u64, Arc<OnceLock<Arc<Vec<Vec<u8>>>>>>;
    static MADE: Mutex<Option<Made>> = Mutex::new(None);
    // Everything that controls the content is included, so two cases with the same name are not mixed up.
    use std::hash::{Hash, Hasher};
    let mut hasher = std::collections::hash_map::DefaultHasher::new();
    case.hash(&mut hasher);
    let key = hasher.finish();
    let cell = MADE.lock().unwrap_or_else(|e| e.into_inner()).get_or_insert_with(HashMap::new).entry(key).or_default().clone();
    cell.get_or_init(|| {
        // A changed line in the list gives a new file.
        let file = std::env::var_os("AV1_STROMMAR").map(|dir| std::path::PathBuf::from(dir).join(format!("{}-{key:016x}.ivf", case.name)));
        if let Some(data) = file.as_ref().and_then(|file| std::fs::read(file).ok()) {
            return Arc::new(ivf_packets(&data));
        }
        let data = encode(case);
        if let Some(file) = &file {
            // The folder may be missing: it is made the first time.
            if let Some(dir) = file.parent() {
                std::fs::create_dir_all(dir).unwrap_or_else(|error| panic!("kan inte göra {}: {error}", dir.display()));
            }
            std::fs::write(file, &data).unwrap_or_else(|error| panic!("kan inte spara {}: {error}", file.display()));
        }
        Arc::new(ivf_packets(&data))
    })
    .clone()
}

struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0.wrapping_mul(0x2545_f491_4f6c_dd1d)
    }

    fn below(&mut self, n: usize) -> usize {
        (self.next() >> 33) as usize % n.max(1)
    }
}

// ---------------------------------------------------------------------------
// What is needed around the parsing, without pixels
// ---------------------------------------------------------------------------

/// What 7.20 saves about a picture, of what the parsing of later pictures reads.
struct Saved {
    /// save_cdfs.
    cdfs: Box<Cdfs>,
    /// 7.19, `mi_cols >> 1` per row. Empty for pictures without motion vectors.
    saved_mvs: Vec<SavedMv>,
    /// SavedSegmentIds, `mi_cols` per row. None means only zeros.
    segment_ids: Option<Arc<Vec<u8>>>,
}

/// The mark in the grids for what no tile has written.
const UNWRITTEN: u8 = 255;

/// A picture being parsed: what applies when it starts, and the grids.
struct Picture {
    hdr: Arc<FrameHeader>,
    start: Box<Cdfs>,
    prev_segment_ids: Option<Arc<Vec<u8>>>,
    motion_field: Vec<MfMv>,
    grid_rows: usize,
    grid_cols: usize,
    mi: MiGrid,
    lf_cells: [Vec<Cell>; 3],
    cdef_idx: Vec<i8>,
    lr_units: [Vec<LrUnit>; 3],
    lr_dims: [(usize, usize); 3],
    /// The tables after the tile context_update_tile_id.
    final_cdfs: Option<Box<Cdfs>>,
    /// All tiles so far could be parsed.
    whole: bool,
}

/// What happened to the tiles in a stream.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
struct Tally {
    frames: usize,
    tiles: usize,
    /// Tiles that ended cleanly.
    clean: usize,
    /// Tiles where the parsing gave up.
    failed: usize,
    blocks: usize,
    txs: usize,
    coefs: usize,
    /// Bytes of tile data.
    bytes: usize,
}

impl Tally {
    fn add(&mut self, other: &Tally) {
        self.frames += other.frames;
        self.tiles += other.tiles;
        self.clean += other.clean;
        self.failed += other.failed;
        self.blocks += other.blocks;
        self.txs += other.txs;
        self.coefs += other.coefs;
        self.bytes += other.bytes;
    }
}

/// Which tools showed up in a stream, to see that the list tests what it should.
#[derive(Clone, Debug, Default)]
struct Seen {
    names: std::collections::BTreeSet<&'static str>,
}

impl Seen {
    fn mark(&mut self, name: &'static str, on: bool) {
        if on {
            self.names.insert(name);
        }
    }
}

struct Driver {
    parser: Parser,
    slots: [Option<Arc<Saved>>; NUM_REF_FRAMES],
    picture: Option<Picture>,
    rec: RowRec,
    tally: Tally,
    seen: Seen,
    /// The first tile that went wrong: picture, tile and why.
    first_bad: Option<String>,
    /// Go through what the parsing leaves behind and check that it is consistent.
    check: bool,
    /// Replace the data of the tile before it is parsed: (number of the picture, number of the tile, data).
    spoil: Option<Box<dyn FnMut(usize, usize, &[u8]) -> Option<Vec<u8>>>>,
    /// The time in the parsing itself, without what the test does around it.
    time: Duration,
    /// The first tile that took longer than it may.
    slow: Option<String>,
}

impl Driver {
    fn new() -> Self {
        Self {
            parser: Parser::new(),
            slots: Default::default(),
            picture: None,
            rec: RowRec::default(),
            tally: Tally::default(),
            seen: Seen::default(),
            first_bad: None,
            check: true,
            spoil: None,
            time: Duration::ZERO,
            slow: None,
        }
    }

    /// A packet: a temporal unit. What is not the business of the tiles (headers that
    /// cannot be read, missing references) is returned as an error.
    fn feed(&mut self, packet: &[u8]) -> Result<(), String> {
        let mut units = obu::split(packet);
        for unit in units.by_ref() {
            match self.parser.obu_whole(unit) {
                Ok(Obu::Frame(hdr, group)) => {
                    self.begin(hdr)?;
                    self.tiles(&group)?;
                }
                Ok(Obu::FrameHeader(hdr)) => {
                    if hdr.show_existing_frame {
                        self.show_existing(&hdr);
                    } else {
                        self.begin(hdr)?;
                    }
                }
                Ok(Obu::TileGroup(group)) => self.tiles(&group)?,
                Ok(_) => {}
                Err(error) => return Err(format!("en OBU gick inte att läsa: {error}")),
            }
        }
        if !units.remainder().is_empty() {
            return Err("paketet är inte en rad av OBU:er".into());
        }
        Ok(())
    }

    /// 7.21 and 7.20 for show_existing_frame: a key frame that is shown like this
    /// ends up in all slots.
    fn show_existing(&mut self, hdr: &FrameHeader) {
        if hdr.frame_type == KEY_FRAME {
            let shown = self.slots[hdr.frame_to_show_map_idx].clone();
            for slot in &mut self.slots {
                *slot = shown.clone();
            }
        }
    }

    fn order(hdr: &FrameHeader) -> OrderInfo {
        OrderInfo {
            enable_order_hint: hdr.seq.enable_order_hint,
            order_hint_bits: u32::from(hdr.seq.order_hint_bits),
            order_hint: hdr.order_hint,
            order_hints: hdr.order_hints,
        }
    }

    /// The picture starts: the tables, PrevSegmentIds and the motion field (7.9).
    fn begin(&mut self, hdr: Arc<FrameHeader>) -> Result<(), String> {
        let seq = hdr.seq.clone();
        let (mi_rows, mi_cols) = (hdr.mi_rows, hdr.mi_cols);
        let primary = if hdr.primary_ref_frame == PRIMARY_REF_NONE {
            None
        } else {
            let slot = hdr.ref_frame_idx[hdr.primary_ref_frame];
            Some((slot, self.slots[slot].clone().ok_or("bilden ärver från en plats som är tom")?))
        };
        let start = match &primary {
            // init_non_coeff_cdfs and init_coeff_cdfs
            None => Cdfs::new(hdr.base_q_idx),
            // load_cdfs
            Some((_, saved)) => {
                let mut cdfs = saved.cdfs.clone();
                cdfs.clear_counters();
                cdfs
            }
        };
        // load_previous_segment_ids (7.20 in the semantics for the frame header).
        let prev_segment_ids = primary.as_ref().and_then(|(slot, saved)| {
            let slot = &hdr.refs[*slot];
            let same = slot.ref_mi_rows == mi_rows && slot.ref_mi_cols == mi_cols;
            if hdr.segmentation_enabled && same { saved.segment_ids.clone() } else { None }
        });

        let mut motion_field = Vec::new();
        if hdr.use_ref_frame_mvs {
            motion_field = vec![MfMv::default(); (mi_rows >> 1) * (mi_cols >> 1)];
            let saved: [Option<Arc<Saved>>; 8] =
                std::array::from_fn(|ref_frame| ref_frame.checked_sub(1).and_then(|i| self.slots[hdr.ref_frame_idx[i]].clone()));
            let refs = std::array::from_fn(|ref_frame| {
                let slot = &hdr.refs[hdr.ref_frame_idx[ref_frame.checked_sub(1)?]];
                let saved = saved[ref_frame].as_ref()?;
                let (rows8, cols8) = (slot.ref_mi_rows >> 1, slot.ref_mi_cols >> 1);
                let whole = rows8 > 0 && saved.saved_mvs.len() == rows8 * cols8;
                Some(MfRef {
                    saved: if whole { GridRef::from_slice(&saved.saved_mvs, cols8, rows8, cols8) } else { GridRef::from_slice(&[], 0, 0, 0) },
                    first_row8: 0,
                    mi_rows: slot.ref_mi_rows,
                    mi_cols: slot.ref_mi_cols,
                    intra: matches!(slot.ref_frame_type, KEY_FRAME | INTRA_ONLY_FRAME),
                    order_hints: slot.saved_order_hints,
                })
            });
            let field = MfFrame { order: Self::order(&hdr), mi_rows, mi_cols, refs };
            motion_field_estimation(&field, 0..mi_rows >> 1, &mut motion_field);
        }

        let planes = seq.num_planes;
        let sub = |plane: usize| if plane == 0 { (0, 0) } else { (usize::from(seq.subsampling_x), usize::from(seq.subsampling_y)) };
        let grid_rows = mi_rows.div_ceil(32) * 32;
        let grid_cols = mi_cols.div_ceil(32) * 32;
        let lr_dims = std::array::from_fn(|plane| {
            if plane >= planes || hdr.frame_restoration_type[plane] == RESTORE_NONE {
                return (0, 0);
            }
            let (sx, sy) = sub(plane);
            let size = hdr.loop_restoration_size[plane];
            (count_units_in_frame(size, (hdr.frame_height + sy) >> sy), count_units_in_frame(size, (hdr.upscaled_width + sx) >> sx))
        });
        self.picture = Some(Picture {
            start,
            prev_segment_ids,
            motion_field,
            grid_rows,
            grid_cols,
            mi: MiGrid::new(grid_rows, grid_cols, Mi { mi_size: UNWRITTEN, ..Mi::default() }),
            lf_cells: std::array::from_fn(|plane| {
                let (sx, sy) = sub(plane);
                if plane < planes { vec![Cell::UNWRITTEN; (grid_rows >> sy) * (grid_cols >> sx)] } else { Vec::new() }
            }),
            cdef_idx: vec![-1; (grid_rows >> 4) * (grid_cols >> 4)],
            lr_units: std::array::from_fn(|plane| vec![LrUnit { kind: UNWRITTEN, ..LrUnit::default() }; lr_dims[plane].0 * lr_dims[plane].1]),
            lr_dims,
            final_cdfs: None,
            whole: true,
            hdr,
        });
        Ok(())
    }

    fn tiles(&mut self, group: &TileGroup<'_>) -> Result<(), String> {
        for (i, data) in group.tiles.iter().enumerate() {
            self.tile(group.tg_start + i, data)?;
        }
        if group.last {
            self.end();
        }
        Ok(())
    }

    /// A tile from start to end.
    fn tile(&mut self, index: usize, data: &[u8]) -> Result<(), String> {
        let cpu = cpu_time();
        let frame_no = self.tally.frames;
        let spoiled = self.spoil.as_mut().and_then(|spoil| spoil(frame_no, index, data));
        let data = spoiled.as_deref().unwrap_or(data);
        let pic = self.picture.as_mut().ok_or("rutor utan bild")?;
        let hdr = pic.hdr.clone();
        let seq = &hdr.seq;
        let planes = seq.num_planes;
        let (sx, sy) = (usize::from(seq.subsampling_x), usize::from(seq.subsampling_y));
        let (mi_rows, mi_cols) = (hdr.mi_rows, hdr.mi_cols);
        let (grid_rows, grid_cols) = (pic.grid_rows, pic.grid_cols);
        let [tx0, tx1, tx2] = &mut pic.lf_cells;
        let [lr0, lr1, lr2] = &mut pic.lr_units;
        let chroma = |on: bool, rows: usize, cols: usize| if on { (rows, cols) } else { (0, 0) };
        let (c_rows, c_cols) = chroma(planes > 1, grid_rows >> sy, grid_cols >> sx);
        let lr = pic.lr_dims;
        let setup = TileSetup {
            hdr: &hdr,
            data,
            tile_row: index / hdr.tile_cols,
            tile_col: index % hdr.tile_cols,
            cdfs: &pic.start,
            mi: pic.mi.view_mut(),
            lf_cells: [
                GridMut::from_slice(tx0, grid_cols, grid_rows, grid_cols),
                GridMut::from_slice(tx1, c_cols, c_rows, c_cols),
                GridMut::from_slice(tx2, c_cols, c_rows, c_cols),
            ],
            cdef_idx: GridMut::from_slice(&mut pic.cdef_idx, grid_cols >> 4, grid_rows >> 4, grid_cols >> 4),
            lr_units: [
                GridMut::from_slice(lr0, lr[0].1, lr[0].0, lr[0].1),
                GridMut::from_slice(lr1, lr[1].1, lr[1].0, lr[1].1),
                GridMut::from_slice(lr2, lr[2].1, lr[2].0, lr[2].1),
            ],
            prev_segment_ids: pic.prev_segment_ids.as_ref().map(|ids| GridRef::from_slice(ids, mi_cols, mi_rows, mi_cols)),
            motion_field: hdr.use_ref_frame_mvs.then(|| GridRef::from_slice(&pic.motion_field, mi_cols >> 1, mi_rows >> 1, mi_cols >> 1)),
        };
        let mut clock = Instant::now();
        let mut parser = TileParser::new(setup);
        let mut failed = None;
        for row in 0..parser.sb_rows() {
            let parsed = parser.parse_sb_row(&mut self.rec);
            self.time += clock.elapsed();
            if let Err(error) = parsed {
                failed = Some(format!("rad {row} av superblock: {error}"));
                clock = Instant::now();
                break;
            }
            self.tally.blocks += self.rec.blocks.len();
            self.tally.txs += self.rec.txs.len();
            self.tally.coefs += self.rec.txs.iter().map(|t| usize::from(t.eob)).sum::<usize>();
            if self.check
                && let Err(what) = check_row(&self.rec, &hdr)
            {
                failed = Some(format!("rad {row} av superblock hänger inte ihop: {what}"));
                clock = Instant::now();
                break;
            }
            note_tools(&mut self.seen, &self.rec);
            clock = Instant::now();
        }
        let (cdfs, clean) = parser.finish();
        self.time += clock.elapsed();
        self.tally.tiles += 1;
        self.tally.bytes += data.len();
        if failed.is_some() {
            self.tally.failed += 1;
        }
        if clean {
            self.tally.clean += 1;
        } else {
            pic.whole = false;
            let why = failed.unwrap_or_else(|| "slutet stämmer inte".to_string());
            self.first_bad.get_or_insert_with(|| {
                format!(
                    "bild {frame_no} (frame_type {}, show_frame {}, {}x{}), ruta {index}: {why}",
                    hdr.frame_type, hdr.show_frame, hdr.frame_width, hdr.frame_height
                )
            });
        }
        if index == hdr.context_update_tile_id {
            pic.final_cdfs = Some(cdfs);
        }
        let (row, col) = ((index / hdr.tile_cols).min(MAX_TILE_ROWS - 1), (index % hdr.tile_cols).min(MAX_TILE_COLS - 1));
        let pixels = 16 * (hdr.mi_row_starts[row + 1].saturating_sub(hdr.mi_row_starts[row])) * (hdr.mi_col_starts[col + 1].saturating_sub(hdr.mi_col_starts[col]));
        let spent = cpu_time().saturating_sub(cpu);
        if spent > TILE_TIME + Duration::from_nanos(PIXEL_NANOS * pixels as u64) {
            self.slow.get_or_insert_with(|| format!("bild {frame_no}, ruta {index} ({pixels} bildpunkter, {} byte): {spent:?}", data.len()));
        }
        Ok(())
    }

    /// The last tile of the picture has come: 7.4 and 7.20 for what is not pixels.
    fn end(&mut self) {
        let Some(pic) = self.picture.take() else { return };
        let hdr = &pic.hdr;
        let (mi_rows, mi_cols) = (hdr.mi_rows, hdr.mi_cols);
        self.tally.frames += 1;
        note_header(&mut self.seen, hdr);
        if self.check && pic.whole {
            // Every 4x4 unit in the picture must have got its block and its transform size.
            let mi = pic.mi.view();
            for row in 0..mi_rows {
                for col in 0..mi_cols {
                    assert!(mi.at(row, col).mi_size != UNWRITTEN, "rutan ({row}, {col}) fick aldrig något block");
                }
            }
            for plane in 0..hdr.seq.num_planes {
                let (sx, sy) = if plane == 0 { (0, 0) } else { (usize::from(hdr.seq.subsampling_x), usize::from(hdr.seq.subsampling_y)) };
                let (rows, cols) = (pic.grid_rows >> sy, pic.grid_cols >> sx);
                let grid = GridRef::from_slice(&pic.lf_cells[plane], cols, rows, cols);
                // Planes that the deblocking filter does not touch get nothing written.
                let level = &hdr.loop_filter_level;
                let filtered = (level[0] != 0 || level[1] != 0) && (plane == 0 || level[plane + 1] != 0);
                for row in 0..if filtered { mi_rows >> sy } else { 0 } {
                    for col in 0..mi_cols >> sx {
                        assert!(*grid.at(row, col) != Cell::UNWRITTEN, "plan {plane}: rutan ({row}, {col}) fick aldrig någon transformstorlek");
                    }
                }
                if !hdr.allow_intrabc {
                    assert!(pic.lr_units[plane].iter().all(|unit| unit.kind <= RESTORE_SGRPROJ), "plan {plane}: en enhet för loop restoration lästes aldrig");
                }
            }
        }
        // Without disable_frame_end_update_cdf the tables from the tile
        // context_update_tile_id apply, otherwise those that the picture started with.
        let mut cdfs = match pic.final_cdfs {
            Some(cdfs) if !hdr.disable_frame_end_update_cdf => cdfs,
            _ => pic.start,
        };
        cdfs.clear_counters();
        let saved_mvs = if hdr.frame_is_intra {
            Vec::new()
        } else {
            let mut saved = vec![SavedMv::default(); (mi_rows >> 1) * (mi_cols >> 1)];
            let mi = pic.mi.view();
            save_motion_field(mi, mi_rows, mi_cols, &Self::order(hdr), 0..mi_rows >> 1, &mut saved);
            saved
        };
        let segment_ids = if !hdr.segmentation_enabled {
            None
        } else if !hdr.segmentation_update_map {
            // 7.4, step 7.
            pic.prev_segment_ids
        } else {
            let mut ids = Vec::with_capacity(mi_rows * mi_cols);
            for row in 0..mi_rows {
                ids.extend((0..mi_cols).map(|col| pic.mi.view().at(row, col).segment_id()));
            }
            Some(Arc::new(ids))
        };
        let saved = Arc::new(Saved { cdfs, saved_mvs, segment_ids });
        for (i, slot) in self.slots.iter_mut().enumerate() {
            if hdr.refresh_frame_flags >> i & 1 != 0 {
                *slot = Some(saved.clone());
            }
        }
    }
}

/// Goes through a row of superblocks as the reconstruction does, and checks that
/// the steps are exactly enough and that nothing points outside the picture.
fn check_row(rec: &RowRec, hdr: &FrameHeader) -> Result<(), String> {
    let seq = &hdr.seq;
    let (sub_x, sub_y) = (seq.subsampling_x, seq.subsampling_y);
    let top = 1i32 << (7 + seq.bit_depth);
    let (mut txs, mut coefs, mut colors, mut maps, mut warp) = (0, 0, 0, 0, 0);
    let mut residual = [0i32; 32 * 32];
    for b in &rec.blocks {
        let (row, col) = (usize::from(b.mi_row), usize::from(b.mi_col));
        if row >= hdr.mi_rows || col >= hdr.mi_cols || usize::from(b.mi_size) >= BLOCK_SIZES {
            return Err(format!("block ({row}, {col}) storlek {} ligger utanför", b.mi_size));
        }
        for (kind, &size) in b.palette_size.iter().enumerate() {
            if size == 0 {
                continue;
            }
            if !(2..=8).contains(&size) {
                return Err(format!("palett med {size} färger"));
            }
            let count = usize::from(size) * (1 + kind);
            let Some(own) = rec.palette_colors.get(colors..colors + count) else { return Err("färgerna tog slut".into()) };
            colors += count;
            if own.iter().any(|&c| u32::from(c) >> seq.bit_depth != 0) {
                return Err("en färg är större än bitdjupet".into());
            }
            // palette_colors_y and palette_colors_u are in ascending order.
            if own[..usize::from(size)].windows(2).any(|pair| pair[0] > pair[1]) {
                return Err("färgerna ligger inte i ordning".into());
            }
        }
        for (kind, &size) in b.palette_size.iter().enumerate() {
            if size == 0 {
                continue;
            }
            let (w, h) = color_map_size(b.mi_size, kind, sub_x, sub_y);
            let Some(map) = rec.color_maps.get(maps..maps + w * h) else { return Err("färgkartorna tog slut".into()) };
            maps += w * h;
            if map.iter().any(|&index| index >= size) {
                return Err("en plats i färgkartan pekar utanför paletten".into());
            }
        }
        if b.motion_mode == LOCALWARP {
            let count = usize::from(b.num_samples);
            if count == 0 || count > LEAST_SQUARES_SAMPLES_MAX || rec.warp.len() < warp + count {
                return Err(format!("LOCALWARP med {count} prov"));
            }
            warp += count;
        }
        let planes = if b.has(B_HAS_CHROMA) { 3 } else { 1 };
        let Some(own) = rec.txs.get(txs..txs + usize::from(b.tx_count)) else { return Err("transformblocken tog slut".into()) };
        txs += own.len();
        // The area of the block in each plane, in units of 4x4.
        let bw4 = usize::from(NUM_4X4_BLOCKS_WIDE[usize::from(b.mi_size)]);
        let bh4 = usize::from(NUM_4X4_BLOCKS_HIGH[usize::from(b.mi_size)]);
        for t in own {
            let plane = t.plane();
            if plane >= planes || usize::from(t.tx_size) >= TX_SIZES_ALL || t.tx_type() >= 16 {
                return Err(format!("transformblock i plan {plane} med storlek {} och sort {}", t.tx_size, t.tx_type()));
            }
            let (sx, sy) = if plane == 0 { (0, 0) } else { (usize::from(sub_x), usize::from(sub_y)) };
            let (x4, y4) = (usize::from(t.x4), usize::from(t.y4));
            let (w4, h4) = (usize::from(TX_WIDTH[usize::from(t.tx_size)]) / 4, usize::from(TX_HEIGHT[usize::from(t.tx_size)]) / 4);
            if x4 >= hdr.mi_cols >> sx || y4 >= hdr.mi_rows >> sy {
                return Err(format!("transformblock ({x4}, {y4}) i plan {plane} börjar utanför bilden"));
            }
            // It must be inside the block. The block of the chroma planes can start one unit
            // earlier (odd position) and is never narrower than one unit.
            let (x0, y0) = (col >> sx, row >> sy);
            let (x1, y1) = (x0 + (bw4 >> sx).max(1), y0 + (bh4 >> sy).max(1));
            if x4 < x0 || y4 < y0 || x4 + w4 > x1 || y4 + h4 > y1 {
                return Err(format!("transformblock ({x4}, {y4}) i plan {plane} ligger utanför sitt block ({col}, {row})"));
            }
            let eob = usize::from(t.eob);
            let (tw, th) = ((w4 * 4).min(32), (h4 * 4).min(32));
            if eob > tw * th {
                return Err(format!("eob {eob} i ett transformblock om {tw}x{th}"));
            }
            if b.has(B_SKIP) && eob != 0 {
                return Err("koefficienter i ett block med skip".into());
            }
            if eob > 0 {
                // The last coefficient is never zero before the requantization,
                // and scatter must put each one in its own place.
                let area = &mut residual[..tw * th];
                area.fill(i32::MIN);
                let Some((count, _)) = scatter(&rec.coefs[coefs..], area) else { return Err("koefficienterna tog slut".into()) };
                let values = &rec.coefs[coefs..coefs + count];
                coefs += count;
                if count > eob {
                    return Err(format!("{count} koefficienter med eob {eob}"));
                }
                if values.iter().any(|v| v.value() < -top || v.value() >= top) {
                    return Err("en koefficient är större än den får bli".into());
                }
                if area.iter().filter(|&&v| v != i32::MIN).count() != count {
                    return Err("scatter lade två koefficienter på samma plats".into());
                }
            }
        }
    }
    let used = (txs, coefs, colors, maps, warp);
    let have = (rec.txs.len(), rec.coefs.len(), rec.palette_colors.len(), rec.color_maps.len(), rec.warp.len());
    if used != have {
        return Err(format!("leden räcker inte precis: använt {used:?} av {have:?}"));
    }
    Ok(())
}

/// Tools that show in the frame header.
fn note_header(seen: &mut Seen, hdr: &FrameHeader) {
    let seq = &hdr.seq;
    seen.mark("sb128", seq.use_128x128_superblock);
    seen.mark("flera rutor", hdr.tile_cols * hdr.tile_rows > 1);
    seen.mark("segment", hdr.segmentation_enabled);
    seen.mark("segment temporal", hdr.segmentation_enabled && hdr.segmentation_temporal_update);
    seen.mark("segment utan karta", hdr.segmentation_enabled && !hdr.segmentation_update_map);
    seen.mark("delta_q", hdr.delta_q_present);
    seen.mark("delta_lf", hdr.delta_lf_present);
    seen.mark("delta_lf_multi", hdr.delta_lf_present && hdr.delta_lf_multi);
    seen.mark("qmatrix", hdr.using_qmatrix);
    seen.mark("superres", hdr.use_superres);
    seen.mark("cdef", seq.enable_cdef && hdr.cdef_bits > 0);
    seen.mark("lr", hdr.frame_restoration_type.iter().any(|&kind| kind != RESTORE_NONE));
    seen.mark("lr switchable", hdr.frame_restoration_type.contains(&RESTORE_SWITCHABLE));
    seen.mark("intrabc", hdr.allow_intrabc);
    seen.mark("screen content", hdr.allow_screen_content_tools);
    seen.mark("reduced_tx_set", hdr.reduced_tx_set);
    seen.mark("tx select", hdr.tx_mode == TX_MODE_SELECT);
    seen.mark("tx largest", hdr.tx_mode == TX_MODE_LARGEST);
    seen.mark("inter", !hdr.frame_is_intra);
    seen.mark("intra only", hdr.frame_type == INTRA_ONLY_FRAME);
    seen.mark("reference_select", hdr.reference_select);
    seen.mark("skip_mode", hdr.skip_mode_present);
    seen.mark("ref_frame_mvs", hdr.use_ref_frame_mvs);
    seen.mark("switchable interp", !hdr.frame_is_intra && hdr.interpolation_filter == SWITCHABLE);
    seen.mark("dual filter", !hdr.frame_is_intra && seq.enable_dual_filter);
    seen.mark("force_integer_mv", !hdr.frame_is_intra && hdr.force_integer_mv);
    seen.mark("high precision mv", hdr.allow_high_precision_mv);
    seen.mark("global motion", hdr.gm_type.iter().any(|&kind| kind != IDENTITY));
    seen.mark("cdf update off", hdr.disable_cdf_update);
    seen.mark("frame end update off", hdr.disable_frame_end_update_cdf);
    seen.mark("lossless", hdr.coded_lossless);
    seen.mark("primary ref", hdr.primary_ref_frame != PRIMARY_REF_NONE);
    seen.mark("error resilient", hdr.error_resilient_mode);
    seen.mark("mono", seq.mono_chrome);
    seen.mark("444", !seq.mono_chrome && seq.subsampling_x == 0 && seq.subsampling_y == 0);
    seen.mark("422", !seq.mono_chrome && seq.subsampling_x == 1 && seq.subsampling_y == 0);
    seen.mark("10 bitar", seq.bit_depth == 10);
    seen.mark("12 bitar", seq.bit_depth == 12);
}

/// Tools that show in the blocks.
fn note_tools(seen: &mut Seen, rec: &RowRec) {
    let mut txs = rec.txs.iter();
    for b in &rec.blocks {
        seen.mark("palett luma", b.palette_size[0] > 0);
        seen.mark("palett krominans", b.palette_size[1] > 0);
        seen.mark("intrabc block", b.has(B_INTRABC));
        seen.mark("filter intra", b.has(B_FILTER_INTRA));
        seen.mark("cfl", !b.has(B_INTER) && b.has(B_HAS_CHROMA) && b.uv_mode == UV_CFL_PRED);
        seen.mark("angle delta", !b.has(B_INTER) && b.angle_delta != [0, 0]);
        seen.mark("interintra", b.has(B_INTER_INTRA));
        seen.mark("interintra wedge", b.has(B_WEDGE_INTER_INTRA));
        seen.mark("obmc", b.motion_mode == OBMC);
        seen.mark("localwarp", b.motion_mode == LOCALWARP);
        let compound = b.has(B_INTER) && !b.has(B_INTRABC) && b.y_mode >= NEAREST_NEARESTMV;
        seen.mark("compound", compound);
        seen.mark("compound wedge", compound && b.compound_type == COMPOUND_WEDGE);
        seen.mark("compound diffwtd", compound && b.compound_type == COMPOUND_DIFFWTD);
        seen.mark("compound distance", compound && b.compound_type == COMPOUND_DISTANCE);
        seen.mark("newmv", b.has(B_INTER) && !b.has(B_INTRABC) && matches!(b.y_mode, NEWMV | NEW_NEWMV));
        seen.mark("globalmv", b.has(B_INTER) && !b.has(B_INTRABC) && matches!(b.y_mode, GLOBALMV | GLOBAL_GLOBALMV));
        seen.mark("block 128", b.mi_size >= BLOCK_64X128 && b.mi_size <= BLOCK_128X128);
        seen.mark("block 4:1", b.mi_size >= BLOCK_4X16);
        seen.mark("lossless block", b.has(B_LOSSLESS));
        for t in txs.by_ref().take(usize::from(b.tx_count)) {
            seen.mark("tx 64", matches!(t.tx_size, TX_64X64 | TX_32X64 | TX_64X32 | TX_16X64 | TX_64X16));
            seen.mark("tx 4:1", matches!(t.tx_size, TX_4X16 | TX_16X4 | TX_8X32 | TX_32X8));
            if t.eob > 0 {
                seen.mark("tx sort annan än DCT", t.tx_type() != DCT_DCT);
                seen.mark("tx IDTX", t.tx_type() == IDTX);
                seen.mark("tx ett håll", t.tx_type() > IDTX);
                seen.mark("eob över 256", t.eob > 256);
            }
        }
    }
}

/// Parses a whole stream. Answers with what happened and the first tile that went wrong.
fn parse_stream(packets: &[Vec<u8>]) -> (Tally, Seen, Option<String>) {
    let (tally, seen, first_bad, unreadable) = parse_foreign(packets);
    (tally, seen, first_bad.or(unreadable))
}

/// Like parse_stream, for streams that perhaps cannot be read at all. The
/// last answer is why the stream ended early, when the error was not in
/// a tile.
fn parse_foreign(packets: &[Vec<u8>]) -> (Tally, Seen, Option<String>, Option<String>) {
    let _turn = turn();
    let mut driver = Driver::new();
    let mut unreadable = None;
    for (n, packet) in packets.iter().enumerate() {
        if let Err(error) = driver.feed(packet) {
            unreadable = Some(format!("paket {n}: {error}"));
            break;
        }
    }
    let slow = driver.slow.map(|slow| format!("en ruta tog för lång tid: {slow}"));
    (driver.tally, driver.seen, driver.first_bad.or(slow), unreadable)
}

// ---------------------------------------------------------------------------
// The streams
// ---------------------------------------------------------------------------

const fn aom(name: &'static str, clip: Clip, args: &'static [&'static str]) -> Case {
    Case { name, prog: Prog::Aomenc, clip, args }
}

const fn svt(name: &'static str, clip: Clip, args: &'static [&'static str]) -> Case {
    Case { name, prog: Prog::Svt, clip, args }
}

const fn rav1e(name: &'static str, clip: Clip, args: &'static [&'static str]) -> Case {
    Case { name, prog: Prog::Rav1e, clip, args }
}

const fn ffmpeg(name: &'static str, clip: Clip, args: &'static [&'static str]) -> Case {
    Case { name, prog: Prog::Ffmpeg, clip, args }
}

const SMALL: Clip = clip(64, 64, 6);
const MID: Clip = clip(176, 144, 8);
const WIDE: Clip = clip(256, 128, 6);
/// Dimensions that are not a multiple of eight.
const ODD: Clip = clip(202, 118, 6);

/// Those that are run every time: a few per encoder, chosen so that most of the
/// tools show up.
const QUICK: &[Case] = &[
    aom("aom-nyckel", clip(96, 80, 1), &[]),
    aom("aom", MID, &["--cpu-used=3"]),
    aom("aom-skarm", clip(192, 128, 2).scene(Scene::Screen), &["--allintra", "--tune-content=screen", "--enable-palette=1", "--enable-intrabc=1", "--cpu-used=4"]),
    aom("aom-444-10", clip(96, 64, 4).layout(444).depth(10), &["--cpu-used=4"]),
    aom("aom-rutor-sb128", clip(320, 192, 4), &["--sb-size=128", "--tile-columns=1", "--tile-rows=1", "--enable-restoration=1"]),
    aom("aom-forlustfri", clip(64, 64, 3), &["--lossless=1"]),
    svt("svt", clip(128, 96, 8), &[]),
    rav1e("rav1e", clip(128, 96, 6), &[]),
];

/// All: the whole list of tools in the task, for the long tests.
const ALL: &[Case] = &[
    // aomenc: speeds, bit depths and chroma resolution
    aom("aom-cpu1", clip(128, 96, 6), &["--cpu-used=1"]),
    aom("aom-cpu2-turn", clip(176, 144, 10).scene(Scene::Turn), &["--cpu-used=2", "--enable-global-motion=1", "--enable-warped-motion=1"]),
    aom("aom-cpu3", MID, &["--cpu-used=3"]),
    aom("aom-cpu4-cut", MID.scene(Scene::Cut), &["--cpu-used=4"]),
    aom("aom-cpu8", MID, &["--cpu-used=8"]),
    aom("aom-rt9", MID, &["--rt", "--cpu-used=9", "--lag-in-frames=0", "--aq-mode=3"]),
    aom("aom-rt10-brus", clip(128, 128, 6).scene(Scene::Noise), &["--rt", "--cpu-used=10", "--lag-in-frames=0"]),
    aom("aom-good-brus", clip(128, 128, 5).scene(Scene::Noise), &["--cpu-used=3", "--end-usage=q", "--cq-level=10"]),
    aom("aom-q63", MID, &["--cpu-used=4", "--end-usage=q", "--cq-level=63"]),
    aom("aom-q0-nastan", clip(96, 96, 4), &["--cpu-used=4", "--end-usage=q", "--cq-level=1"]),
    aom("aom-10", MID.depth(10), &["--cpu-used=4"]),
    aom("aom-12", SMALL.depth(12), &["--cpu-used=4"]),
    aom("aom-444", MID.layout(444), &["--cpu-used=4"]),
    aom("aom-422", MID.layout(422), &["--cpu-used=4"]),
    aom("aom-422-12", SMALL.layout(422).depth(12), &[]),
    aom("aom-444-12", SMALL.layout(444).depth(12), &[]),
    aom("aom-mono", MID, &["--monochrome", "--cpu-used=4"]),
    aom("aom-mono-10", SMALL.depth(10), &["--monochrome"]),
    aom("aom-udda", ODD, &["--cpu-used=4"]),
    aom("aom-udda-444", ODD.layout(444), &["--cpu-used=5"]),
    aom("aom-udda-422", clip(98, 54, 5).layout(422), &["--cpu-used=4"]),
    aom("aom-liten", clip(16, 16, 5), &["--cpu-used=3"]),
    aom("aom-smal", clip(8, 200, 4), &["--cpu-used=3"]),
    aom("aom-lag", clip(200, 8, 4), &["--cpu-used=3"]),
    // screen content: palette and intrabc
    aom("aom-skarm", clip(192, 128, 5).scene(Scene::Screen), &["--tune-content=screen", "--enable-palette=1", "--enable-intrabc=1", "--cpu-used=3"]),
    aom("aom-skarm-444", clip(128, 96, 4).scene(Scene::Screen).layout(444), &["--tune-content=screen", "--enable-palette=1", "--enable-intrabc=1", "--cpu-used=4"]),
    aom("aom-skarm-10", clip(128, 96, 4).scene(Scene::Screen).depth(10), &["--tune-content=screen", "--enable-palette=1", "--enable-intrabc=1", "--cpu-used=4"]),
    aom("aom-skarm-12-422", clip(96, 96, 3).scene(Scene::Screen).depth(12).layout(422), &["--tune-content=screen", "--enable-palette=1", "--enable-intrabc=1"]),
    aom("aom-skarm-allintra", clip(192, 128, 3).scene(Scene::Screen), &["--allintra", "--tune-content=screen", "--enable-palette=1", "--enable-intrabc=1", "--cpu-used=4"]),
    aom("aom-skarm-sb128", clip(320, 192, 3).scene(Scene::Screen), &["--tune-content=screen", "--enable-palette=1", "--enable-intrabc=1", "--sb-size=128", "--tile-columns=1", "--cpu-used=4"]),
    aom("aom-skarm-udda", ODD.scene(Scene::Screen), &["--tune-content=screen", "--enable-palette=1", "--enable-intrabc=1", "--cpu-used=4"]),
    aom("aom-palett-pan", MID, &["--enable-palette=1", "--tune-content=screen", "--cpu-used=4"]),
    // lossless
    aom("aom-forlustfri", clip(96, 80, 4), &["--lossless=1"]),
    aom("aom-forlustfri-444-10", clip(64, 64, 3).layout(444).depth(10), &["--lossless=1"]),
    aom("aom-forlustfri-skarm", clip(96, 96, 3).scene(Scene::Screen), &["--lossless=1", "--tune-content=screen", "--enable-palette=1", "--enable-intrabc=1"]),
    // superblocks and tiles
    aom("aom-sb128", clip(320, 192, 5), &["--sb-size=128", "--enable-restoration=1", "--cpu-used=4"]),
    aom("aom-sb64", clip(320, 192, 5), &["--sb-size=64", "--cpu-used=4"]),
    aom("aom-sb128-udda", clip(298, 170, 4), &["--sb-size=128", "--cpu-used=4"]),
    aom("aom-rutor", WIDE, &["--tile-columns=2", "--tile-rows=1"]),
    aom("aom-rutor-grupper", WIDE, &["--tile-columns=2", "--tile-rows=1", "--num-tile-groups=3"]),
    aom("aom-rutor-sb128", clip(384, 256, 4), &["--sb-size=128", "--tile-columns=1", "--tile-rows=1", "--enable-restoration=1"]),
    aom("aom-rutor-manga", clip(512, 256, 3), &["--tile-columns=3", "--tile-rows=2", "--cpu-used=7"]),
    // segments and quantizers
    aom("aom-aq1", MID, &["--aq-mode=1", "--cpu-used=4"]),
    aom("aom-aq2", MID, &["--aq-mode=2", "--cpu-used=4"]),
    aom("aom-aq3", MID, &["--aq-mode=3", "--cpu-used=4"]),
    aom("aom-deltaq1", MID, &["--deltaq-mode=1", "--cpu-used=4"]),
    aom("aom-deltaq3-lf", MID, &["--deltaq-mode=3", "--delta-lf-mode=1"]),
    aom("aom-deltaq-allintra", clip(192, 128, 3), &["--allintra", "--deltaq-mode=3", "--delta-lf-mode=1", "--cpu-used=4"]),
    aom("aom-deltaq-sb128-444", clip(256, 128, 3).layout(444), &["--deltaq-mode=1", "--delta-lf-mode=1", "--sb-size=128", "--cpu-used=5"]),
    aom("aom-deltaq-mono", clip(128, 128, 4), &["--deltaq-mode=1", "--delta-lf-mode=1", "--monochrome"]),
    aom("aom-qm", MID, &["--enable-qm=1", "--qm-min=2", "--qm-max=10", "--enable-chroma-deltaq=1", "--cpu-used=4"]),
    aom("aom-qm-444", SMALL.layout(444), &["--enable-qm=1", "--qm-min=0", "--qm-max=15"]),
    aom("aom-qm-flat", MID, &["--enable-qm=1", "--qm-min=5", "--qm-max=9", "--cpu-used=5"]),
    // superres and picture sizes that change
    aom("aom-superres", MID, &["--superres-mode=1", "--superres-denominator=11", "--superres-kf-denominator=13", "--enable-restoration=1"]),
    aom("aom-superres-16", clip(256, 128, 4), &["--superres-mode=1", "--superres-denominator=16", "--superres-kf-denominator=16", "--enable-restoration=1"]),
    aom("aom-superres-slump", MID, &["--superres-mode=2"]),
    aom("aom-resize", MID, &["--resize-mode=1", "--resize-denominator=12", "--resize-kf-denominator=10"]),
    aom("aom-resize-slump", MID, &["--resize-mode=2", "--lag-in-frames=0"]),
    // transforms
    aom("aom-tx64-av", clip(256, 128, 4), &["--enable-tx64=0", "--cpu-used=4"]),
    aom("aom-reduced-tx", MID, &["--reduced-tx-type-set=1", "--cpu-used=4"]),
    aom("aom-tx-fa", MID, &["--enable-flip-idtx=0", "--enable-rect-tx=0", "--cpu-used=4"]),
    aom("aom-tx-largest", MID, &["--enable-tx-size-search=0", "--cpu-used=4"]),
    aom("aom-intra-tx-default", MID, &["--use-intra-default-tx-only=1", "--use-inter-dct-only=1", "--cpu-used=4"]),
    // filters
    aom("aom-utan-filter", MID, &["--enable-cdef=0", "--enable-restoration=0"]),
    aom("aom-lr", clip(256, 192, 4), &["--enable-restoration=1", "--cpu-used=3"]),
    aom("aom-lr-444", clip(192, 128, 4).layout(444), &["--enable-restoration=1", "--cpu-used=4"]),
    aom("aom-lr-422-10", clip(192, 128, 3).layout(422).depth(10), &["--enable-restoration=1", "--cpu-used=4"]),
    // tools within the picture
    aom("aom-allintra", clip(192, 128, 3), &["--allintra", "--cpu-used=3"]),
    aom("aom-allintra-9", MID, &["--allintra", "--cpu-used=9"]),
    aom("aom-intra-utan", MID, &["--enable-cfl-intra=0", "--enable-filter-intra=0", "--enable-smooth-intra=0", "--enable-paeth-intra=0", "--enable-angle-delta=0", "--cpu-used=4"]),
    aom("aom-utan-kanter", MID, &["--enable-intra-edge-filter=0", "--cpu-used=4"]),
    aom("aom-delningar", MID, &["--enable-ab-partitions=0", "--enable-1to4-partitions=0", "--cpu-used=4"]),
    aom("aom-min-8", MID, &["--min-partition-size=8", "--max-partition-size=32", "--cpu-used=4"]),
    // tools between pictures
    aom("aom-obmc", clip(176, 144, 10), &["--enable-obmc=1", "--cpu-used=2"]),
    aom("aom-utan-obmc-warp", MID, &["--enable-obmc=0", "--enable-warped-motion=0", "--enable-global-motion=0", "--cpu-used=4"]),
    aom("aom-compound", clip(176, 144, 12), &["--cpu-used=2", "--lag-in-frames=19", "--enable-masked-comp=1", "--enable-interintra-comp=1", "--enable-dist-wtd-comp=1", "--enable-diff-wtd-comp=1", "--enable-interinter-wedge=1", "--enable-interintra-wedge=1", "--enable-smooth-interintra=1"]),
    aom("aom-utan-compound", MID, &["--cpu-used=4", "--enable-masked-comp=0", "--enable-interintra-comp=0", "--enable-dist-wtd-comp=0", "--enable-onesided-comp=0"]),
    aom("aom-dual-filter-av", MID, &["--enable-dual-filter=0", "--cpu-used=4"]),
    aom("aom-ref-mvs-av", MID, &["--enable-ref-frame-mvs=0", "--cpu-used=4"]),
    aom("aom-ref-mvs", clip(176, 144, 12), &["--enable-ref-frame-mvs=1", "--cpu-used=3", "--lag-in-frames=19"]),
    aom("aom-reduced-refs", MID, &["--reduced-reference-set=1", "--cpu-used=4"]),
    aom("aom-utan-order-hint", MID, &["--enable-order-hint=0"]),
    aom("aom-error-resilient", MID, &["--error-resilient=1"]),
    aom("aom-sframe", clip(64, 64, 12), &["--sframe-dist=3", "--sframe-mode=2", "--kf-max-dist=100"]),
    aom("aom-lag0", MID, &["--lag-in-frames=0", "--cpu-used=4"]),
    aom("aom-lag5", clip(176, 144, 12), &["--lag-in-frames=5", "--cpu-used=4"]),
    aom("aom-lag35", clip(128, 96, 40), &["--lag-in-frames=35", "--cpu-used=5"]),
    aom("aom-kf3", clip(128, 96, 12).scene(Scene::Cut), &["--kf-max-dist=3", "--kf-min-dist=3"]),
    aom("aom-kf1", clip(128, 96, 5), &["--kf-max-dist=1"]),
    aom("aom-kf-auto-av", clip(128, 96, 12), &["--kf-max-dist=5", "--kf-min-dist=5", "--auto-alt-ref=0", "--lag-in-frames=0"]),
    aom("aom-fwd-kf", clip(128, 96, 14), &["--enable-fwd-kf=1", "--kf-max-dist=7", "--kf-min-dist=7", "--lag-in-frames=19"]),
    aom("aom-cdf-av", MID, &["--cdf-update-mode=0"]),
    aom("aom-cdf-2", MID, &["--cdf-update-mode=2"]),
    aom("aom-frame-parallel", MID, &["--frame-parallel=1"]),
    aom("aom-frame-parallel-rutor", WIDE, &["--frame-parallel=1", "--tile-columns=1", "--tile-rows=1"]),
    aom("aom-integer-mv", clip(128, 96, 6).scene(Scene::Screen), &["--tune-content=screen", "--cpu-used=3"]),
    aom("aom-kvadrater", clip(128, 96, 4), &["--cpu-used=4", "--enable-rect-partitions=0"]),
    // Here aomenc chooses COMPOUND_DISTANCE, and in the next one wedges in interintra.
    aom("aom-cpu0-lag", clip(176, 144, 12), &["--cpu-used=0", "--lag-in-frames=19"]),
    aom("aom-cpu1-turn-lag0", clip(176, 144, 10).scene(Scene::Turn), &["--cpu-used=1", "--lag-in-frames=0"]),
    // SVT-AV1
    svt("svt", clip(176, 144, 10), &[]),
    svt("svt-p4", clip(176, 144, 10), &["--preset", "4"]),
    svt("svt-p6-turn", clip(176, 144, 10).scene(Scene::Turn), &["--preset", "6"]),
    svt("svt-p8", clip(256, 128, 8), &["--preset", "8"]),
    svt("svt-p12", clip(256, 128, 8), &["--preset", "12"]),
    svt("svt-10", clip(128, 96, 8).depth(10), &["--preset", "8"]),
    svt("svt-udda", ODD, &["--preset", "8"]),
    svt("svt-rutor", clip(512, 256, 4), &["--tile-columns", "2", "--tile-rows", "1", "--preset", "9"]),
    svt("svt-skarm", clip(192, 128, 6).scene(Scene::Screen), &["--scm", "1", "--preset", "6"]),
    // Large enough for SVT to use intrabc in the blocks.
    svt("svt-skarm-stor", clip(352, 288, 8).scene(Scene::Screen), &["--scm", "1", "--preset", "6"]),
    svt("svt-low-delay", clip(128, 96, 10), &["--pred-struct", "1", "--preset", "8"]),
    svt("svt-crf10", clip(128, 96, 6).scene(Scene::Noise), &["--crf", "10", "--preset", "8"]),
    svt("svt-crf60", clip(176, 144, 8), &["--crf", "60", "--preset", "8"]),
    svt("svt-aq", clip(176, 144, 8), &["--aq-mode", "1", "--preset", "8"]),
    svt("svt-resize", clip(128, 128, 8), &["--resize-mode", "2"]),
    svt("svt-superres", clip(128, 128, 8), &["--superres-mode", "1", "--superres-denom", "12", "--superres-kf-denom", "10"]),
    svt("svt-open-gop", clip(64, 64, 12), &["--irefresh-type", "1", "--keyint", "4"]),
    svt("svt-sframe", clip(64, 64, 16), &["--sframe-dist", "4", "--sframe-mode", "2", "--pred-struct", "1"]),
    svt("svt-qm", clip(176, 144, 6), &["--enable-qm", "1", "--qm-min", "2", "--qm-max", "12", "--preset", "8"]),
    svt("svt-brus", clip(128, 128, 6).scene(Scene::Noise), &["--preset", "8"]),
    // rav1e
    rav1e("rav1e", clip(176, 144, 8), &[]),
    rav1e("rav1e-s2", clip(128, 96, 5), &["--speed", "2"]),
    rav1e("rav1e-s5", clip(176, 144, 6), &["--speed", "5"]),
    rav1e("rav1e-s6-turn", clip(176, 144, 6).scene(Scene::Turn), &["--speed", "6"]),
    rav1e("rav1e-low-latency", MID, &["--low-latency"]),
    rav1e("rav1e-rutor", WIDE, &["--tile-cols", "2", "--tile-rows", "2"]),
    rav1e("rav1e-444", SMALL.layout(444), &[]),
    rav1e("rav1e-422-10", SMALL.layout(422).depth(10), &[]),
    rav1e("rav1e-12", SMALL.depth(12), &["--speed", "6"]),
    rav1e("rav1e-udda", ODD, &["--speed", "6"]),
    rav1e("rav1e-skarm", clip(128, 96, 4).scene(Scene::Screen), &["--speed", "5"]),
    rav1e("rav1e-q20", clip(128, 96, 4).scene(Scene::Noise), &["--quantizer", "20", "--speed", "6"]),
    rav1e("rav1e-q255", clip(128, 96, 4), &["--quantizer", "255", "--speed", "6"]),
    rav1e("rav1e-still", clip(64, 64, 1), &["--still-picture"]),
    rav1e("rav1e-switch", clip(64, 64, 12), &["--low-latency", "--switch-frame-interval", "3"]),
    // FFmpeg with the three libraries
    ffmpeg("ffmpeg-aom", MID, &["-c:v", "libaom-av1", "-cpu-used", "6"]),
    ffmpeg("ffmpeg-aom-rutor", WIDE, &["-c:v", "libaom-av1", "-cpu-used", "6", "-tiles", "3x2"]),
    ffmpeg("ffmpeg-aom-crf", MID, &["-c:v", "libaom-av1", "-cpu-used", "5", "-crf", "20", "-b:v", "0"]),
    ffmpeg("ffmpeg-svt", MID, &["-c:v", "libsvtav1", "-preset", "10"]),
    ffmpeg("ffmpeg-svt-p5", MID, &["-c:v", "libsvtav1", "-preset", "5"]),
    ffmpeg("ffmpeg-rav1e", MID, &["-c:v", "librav1e", "-speed", "10"]),
    ffmpeg("ffmpeg-rav1e-s4", clip(128, 96, 5), &["-c:v", "librav1e", "-speed", "4"]),
];

/// Parses every stream in the list and prints one line per stream. Answers with
/// the sum and everything that showed up.
fn run_cases(cases: &[Case], print: bool) -> (Tally, Seen, Vec<String>) {
    let mut total = Tally::default();
    let mut seen = Seen::default();
    let mut bad = Vec::new();
    // Two encoders at a time make the streams in advance.
    std::thread::scope(|scope| {
        for worker in 0..2 {
            scope.spawn(move || {
                for case in cases.iter().skip(worker).step_by(2) {
                    packets(case);
                }
            });
        }
    });
    for case in cases {
        let packets = packets(case);
        let (tally, tools, first_bad) = parse_stream(&packets);
        if print {
            println!("{:28} {:3} bilder {:4} rutor {:4} rena  {:7} block {:8} koefficienter", case.name, tally.frames, tally.tiles, tally.clean, tally.blocks, tally.coefs);
        }
        if let Some(first_bad) = first_bad {
            bad.push(format!("{}: {} av {} rutor slutade rent; {first_bad}", case.name, tally.clean, tally.tiles));
        }
        total.add(&tally);
        seen.names.extend(tools.names);
    }
    (total, seen, bad)
}

// ---------------------------------------------------------------------------
// The tests
// ---------------------------------------------------------------------------

/// Every tile in the quick streams ends cleanly.
#[test]
fn rutorna_slutar_rent() {
    let (total, seen, bad) = run_cases(QUICK, false);
    assert!(bad.is_empty(), "rutor som inte slutade rent:\n{}", bad.join("\n"));
    assert_eq!(total.clean, total.tiles);
    assert!(total.tiles >= 40 && total.coefs > 10_000, "strömmarna prövar för lite: {total:?}");
    // The streams must test what they are meant for.
    for tool in ["inter", "compound", "palett luma", "intrabc block", "flera rutor", "sb128", "lossless", "444", "10 bitar", "lr", "cdef", "tx 64"] {
        assert!(seen.names.contains(tool), "ingen ström har {tool}; det som syntes: {:?}", seen.names);
    }
}

/// The whole list. Prints one line per stream and which tools showed up.
#[test]
#[ignore = "kör alla kodare över hela listan; tar flera minuter"]
fn alla_strommar_slutar_rent() {
    let (total, seen, bad) = run_cases(ALL, true);
    println!("summa: {} strömmar, {} bilder, {} rutor, {} rena, {} block, {} koefficienter", ALL.len(), total.frames, total.tiles, total.clean, total.blocks, total.coefs);
    println!("verktyg som syntes: {:?}", seen.names);
    for prog in [Prog::Aomenc, Prog::Svt, Prog::Rav1e, Prog::Ffmpeg] {
        let own: Vec<Case> = ALL.iter().filter(|case| case.prog == prog).copied().collect();
        let (tally, _, _) = run_cases(&own, false);
        println!("{prog:?}: {} strömmar, {} bilder, {} av {} rutor rena", own.len(), tally.frames, tally.clean, tally.tiles);
    }
    assert!(bad.is_empty(), "rutor som inte slutade rent:\n{}", bad.join("\n"));
}

/// A stream to debug with. AV1_FALL=name takes one from the list. With AV1_KODARE
/// (aom, svt, rav1e or ffmpeg), AV1_BILDER (width x height x count, and
/// after a colon scene, bit depth and chroma resolution: 128x96x4:screen:10:444) and
/// AV1_FLAGGOR one of your own is made.
#[test]
#[ignore = "felsökning: AV1_FALL=namn, eller AV1_KODARE, AV1_BILDER och AV1_FLAGGOR"]
fn ett_fall() {
    let Some(case) = chosen_case() else { return };
    let packets = packets(&case);
    let (tally, seen, first_bad) = parse_stream(&packets);
    println!("{tally:?}\n{:?}\n{first_bad:?}", seen.names);
    assert!(first_bad.is_none());
}

/// The case that AV1_FALL or AV1_KODARE, AV1_BILDER and AV1_FLAGGOR point out.
fn chosen_case() -> Option<Case> {
    let case = if let Ok(name) = std::env::var("AV1_FALL") {
        *ALL.iter().chain(QUICK).find(|case| case.name == name).unwrap_or_else(|| panic!("inget fall heter {name}"))
    } else if let Ok(prog) = std::env::var("AV1_KODARE") {
        let prog = match prog.as_str() {
            "aom" => Prog::Aomenc,
            "svt" => Prog::Svt,
            "rav1e" => Prog::Rav1e,
            _ => Prog::Ffmpeg,
        };
        let spec = std::env::var("AV1_BILDER").unwrap_or_else(|_| "128x96x4".into());
        let mut parts = spec.split(':');
        let size: Vec<usize> = parts.next().unwrap().split('x').map(|n| n.parse().unwrap()).collect();
        let mut clip = clip(size[0], size[1], size[2]);
        for part in parts {
            clip = match part {
                "screen" => clip.scene(Scene::Screen),
                "noise" => clip.scene(Scene::Noise),
                "cut" => clip.scene(Scene::Cut),
                "turn" => clip.scene(Scene::Turn),
                "window" => clip.scene(Scene::Window),
                "10" => clip.depth(10),
                "12" => clip.depth(12),
                "444" => clip.layout(444),
                "422" => clip.layout(422),
                other => panic!("okänd del i AV1_BILDER: {other}"),
            };
        }
        let args: Vec<&'static str> =
            std::env::var("AV1_FLAGGOR").unwrap_or_default().split_whitespace().map(|arg| &*Box::leak(arg.to_string().into_boxed_str())).collect();
        Case { name: "eget", prog, clip, args: Box::leak(args.into_boxed_slice()) }
    } else {
        return None;
    };
    Some(case)
}

/// How fast the tiles are parsed on one core: megabytes of tile data per
/// second. The stream is chosen as in ett_fall, and AV1_VARV is the number of
/// runs; the fastest counts. The time is that in the parsing itself.
///
/// ```text
/// AV1_KODARE=svt AV1_BILDER=1920x1080x10 AV1_FLAGGOR="--preset 8 --crf 30" \
///     cargo test --release --test av1 rutor::fart -- --ignored --nocapture
/// ```
#[test]
#[ignore = "mäter farten; välj ström som i ett_fall och kör med --release"]
fn fart() {
    let Some(case) = chosen_case() else { return };
    let packets = packets(&case);
    let rounds: usize = std::env::var("AV1_VARV").ok().and_then(|n| n.parse().ok()).unwrap_or(5);
    let _turn = turn();
    let mut best: Option<(Duration, Tally)> = None;
    for _ in 0..rounds.max(1) {
        let mut driver = Driver::new();
        driver.check = false;
        for packet in packets.iter() {
            driver.feed(packet).unwrap_or_else(|error| panic!("{}: {error}", case.name));
        }
        assert_eq!(driver.tally.clean, driver.tally.tiles, "{:?}", driver.first_bad);
        if best.is_none_or(|(time, _)| driver.time < time) {
            best = Some((driver.time, driver.tally));
        }
    }
    let (time, tally) = best.unwrap();
    let seconds = time.as_secs_f64();
    println!(
        "{}: {} bilder, {} rutor, {} byte i rutorna, {} block, {} koefficienter",
        case.name, tally.frames, tally.tiles, tally.bytes, tally.blocks, tally.coefs
    );
    println!(
        "tolkningen tog {:.1} ms: {:.1} MB/s, {:.1} ms per bild, {:.1} miljoner koefficienter i sekunden",
        seconds * 1e3,
        tally.bytes as f64 / 1e6 / seconds,
        seconds * 1e3 / tally.frames.max(1) as f64,
        tally.coefs as f64 / 1e6 / seconds
    );
}

/// Parses the stream `rounds` times with tiles that have been broken in various
/// ways, and the rest of the stream is parsed on with what came out. Answers with
/// the number of tiles and how many of them did not end cleanly.
fn spoil_stream(name: &str, packets: &[Vec<u8>], seed: u64, rounds: usize) -> (usize, usize) {
    let _turn = turn();
    let (mut tiles, mut rejected) = (0, 0);
    for round in 0..rounds {
        let driver = spoil_round(name, packets, seed, round);
        assert!(driver.slow.is_none(), "{name}, varv {round}: en trasig ruta tog för lång tid: {}", driver.slow.unwrap_or_default());
        tiles += driver.tally.tiles;
        rejected += driver.tally.tiles - driver.tally.clean;
    }
    (tiles, rejected)
}

/// One round in spoil_stream: the way to break is `round % 8`.
fn spoil_round(name: &str, packets: &[Vec<u8>], seed: u64, round: usize) -> Driver {
    let mut rng = Rng(0x9e37_79b9_7f4a_7c15 ^ (seed << 32) ^ round as u64);
    let mut driver = Driver::new();
    // What is left after a broken tile does not need to be consistent.
    driver.check = false;
    let kind = round % 8;
    // The data of the previous tile, to swap in where it does not belong.
    let mut other: Vec<u8> = Vec::new();
    driver.spoil = Some(Box::new(move |_, _, data: &[u8]| {
        let before = std::mem::replace(&mut other, data.to_vec());
        if rng.below(3) == 0 {
            return None;
        }
        let mut data = data.to_vec();
        match kind {
            // Some bits are flipped.
            0 => {
                for _ in 0..1 + rng.below(4) {
                    let at = rng.below(data.len());
                    data[at] ^= 1 << rng.below(8);
                }
            }
            // The tile is cut off.
            1 => data.truncate(1 + rng.below(data.len())),
            // The end is replaced with random data.
            2 => {
                let from = rng.below(data.len());
                for byte in &mut data[from..] {
                    *byte = rng.next() as u8;
                }
            }
            // Only random data, sometimes much longer than the tile was.
            3 => data = (0..1 + rng.below(4 * data.len() + 64)).map(|_| rng.next() as u8).collect(),
            // The data of another tile: real symbols in the wrong place.
            4 if !before.is_empty() => data = before,
            // A piece in the middle is replaced with zeros, ones or random data.
            5 => {
                let from = rng.below(data.len());
                let to = (from + 1 + rng.below(16)).min(data.len());
                let fill = [0x00, 0xff, rng.next() as u8][rng.below(3)];
                data[from..to].fill(fill);
            }
            // Only zeros always give the first symbol, only ones the
            // last: the largest values everywhere.
            6 => data.fill(if rng.below(2) == 0 { 0x00 } else { 0xff }),
            // The start is whole and then one and the same byte is repeated.
            _ => {
                let from = rng.below(data.len());
                let fill = rng.next() as u8;
                data[from..].fill(fill);
                data.resize(data.len() + rng.below(256), fill);
            }
        }
        Some(data)
    }));
    for packet in packets {
        // The headers are whole, so only the tiles can go wrong.
        driver.feed(packet).unwrap_or_else(|error| panic!("{name}: {error}"));
    }
    driver
}

/// Broken tiles must never panic or hang, and a tile that cannot
/// be parsed must give up quickly. Real tiles get bit errors, are cut off, are replaced
/// with random data or with the data of another tile.
#[test]
fn trasiga_rutor_ger_aldrig_panik() {
    let (mut tiles, mut rejected) = (0, 0);
    for (n, case) in QUICK.iter().enumerate() {
        let (seen, bad) = spoil_stream(case.name, &packets(case), n as u64, 160);
        tiles += seen;
        rejected += bad;
    }
    assert!(tiles >= 5000, "för få rutor prövades: {tiles}");
    assert!(rejected * 4 >= tiles, "trasiga rutor ska märkas: {rejected} av {tiles}");
}

/// The same thing over the whole list, and over the folder AV1_MAPP if it is set.
/// AV1_VARV is the number of rounds per stream (500 if nothing is said).
#[test]
#[ignore = "gör sönder rutorna i alla strömmar; tar flera minuter"]
fn trasiga_rutor_i_alla_strommar() {
    let rounds = std::env::var("AV1_VARV").ok().and_then(|n| n.parse().ok()).unwrap_or(500);
    let (mut tiles, mut rejected) = (0, 0);
    for (n, case) in ALL.iter().enumerate() {
        let (seen, bad) = spoil_stream(case.name, &packets(case), 1000 + n as u64, rounds);
        tiles += seen;
        rejected += bad;
    }
    println!("listan: {tiles} rutor, {rejected} slutade inte rent");
    for (n, (name, packets)) in folder_streams().into_iter().enumerate() {
        // Only those that can be read in full: the errors must be in the tiles.
        if parse_foreign(&packets).3.is_some() {
            continue;
        }
        let (seen, bad) = spoil_stream(&name, &packets, 100_000 + n as u64, rounds.div_ceil(10));
        tiles += seen;
        rejected += bad;
    }
    println!("allt: {tiles} rutor, {rejected} slutade inte rent");
}

/// The streams in the folder AV1_MAPP: name and packets for each whole .ivf.
fn folder_streams() -> Vec<(String, Vec<Vec<u8>>)> {
    let Some(dir) = std::env::var_os("AV1_MAPP") else { return Vec::new() };
    let mut files: Vec<std::path::PathBuf> = std::fs::read_dir(&dir)
        .unwrap_or_else(|error| panic!("kan inte läsa AV1_MAPP: {error}"))
        .filter_map(|entry| Some(entry.ok()?.path()))
        .filter(|path| path.extension().is_some_and(|ext| ext == "ivf"))
        .collect();
    files.sort();
    let mut streams = Vec::new();
    for file in files {
        let name = file.file_stem().map(|name| name.to_string_lossy().into_owned()).unwrap_or_default();
        if let Some(packets) = std::fs::read(&file).ok().and_then(|data| ivf_split(&data)) {
            streams.push((name, packets));
        }
    }
    streams
}

/// Every .ivf in the folder AV1_MAPP, for example streams that other tests have
/// made. Streams that cannot be read (annex B inside IVF, headers that
/// are rejected) are listed separately and are not an error here. AV1_TRASIGA is the start
/// of the names, separated by commas, of streams that are broken already from
/// the encoder: they do not count.
#[test]
#[ignore = "AV1_MAPP=mapp med .ivf-filer"]
fn mappens_strommar_slutar_rent() {
    let broken = std::env::var("AV1_TRASIGA").unwrap_or_default();
    let broken: Vec<&str> = broken.split(',').filter(|name| !name.is_empty()).collect();
    let mut streams = folder_streams();
    streams.retain(|(name, _)| !broken.iter().any(|prefix| name.starts_with(prefix)));
    let mut total = Tally::default();
    let mut seen = Seen::default();
    let (mut bad, mut skipped) = (Vec::new(), Vec::new());
    for (name, packets) in &streams {
        let (tally, tools, first_bad, unreadable) = parse_foreign(packets);
        println!("{name:44} {:3} bilder {:4} rutor {:4} rena  {:7} block {:8} koefficienter", tally.frames, tally.tiles, tally.clean, tally.blocks, tally.coefs);
        if let Some(why) = unreadable {
            skipped.push(format!("{name}: efter {} bilder: {why}", tally.frames));
        }
        if let Some(first_bad) = first_bad {
            bad.push(format!("{name}: {} av {} rutor slutade rent; {first_bad}", tally.clean, tally.tiles));
        }
        total.add(&tally);
        seen.names.extend(tools.names);
    }
    println!("summa: {} strömmar, {} bilder, {} rutor, {} rena, {} block, {} koefficienter", streams.len(), total.frames, total.tiles, total.clean, total.blocks, total.coefs);
    println!("verktyg som syntes: {:?}", seen.names);
    println!("{} strömmar gick inte att läsa till slutet:\n{}", skipped.len(), skipped.join("\n"));
    assert!(bad.is_empty(), "rutor som inte slutade rent:\n{}", bad.join("\n"));
}
