//! OBU-lagret och huvudena (obu.rs och header.rs) mot facit.
//!
//! FFmpegs filter trace_headers skriver ut varje syntaxelement det läser ur en
//! AV1-ström, med namn, bitläge och värde. Testerna gör små strömmar med
//! aomenc, SvtAv1EncApp, rav1e och FFmpeg, läser dem med vår tolk och går
//! igenom utskriften element för element: varje namn ska finnas hos oss och
//! ha samma värde. Ett namn som testet inte känner till är ett fel.
//!
//! Det som inte står i utskriften prövas på andra sätt: referensplatserna
//! räknas om för sig ur huvudena, storlek och filmkorn per visad bild jämförs
//! med ffprobe (libdav1d), och strömmar som kodarna inte gör byggs av riktiga
//! strömmar bit för bit och ges till dav1d och libaom. Bitar vänds i huvudena
//! och resultatet jämförs med FFmpeg, och trasiga strömmar får aldrig ge
//! en krasch.
//!
//! Programmen som behövs är ffmpeg och ffprobe (med libaom, SVT-AV1, rav1e och
//! libdav1d), aomenc, SvtAv1EncApp och rav1e. Inget laddas ner och inget
//! sparas: strömmarna görs i minnet varje gång.
use std::collections::{BTreeMap, HashMap};
use std::io::{Read, Write};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Condvar, Mutex, OnceLock};

use dopeplayer::video::av1::consts::*;
use dopeplayer::video::av1::header::{FrameHeader, MAX_HEIGHT, MAX_WIDTH, Metadata, RefSlot, SequenceHeader};
use dopeplayer::video::av1::obu::{self, Error, Obu, Parser, TileGroup};

// ---------------------------------------------------------------------------
// Program och strömmar
// ---------------------------------------------------------------------------

/// Högst två program går åt gången, vart och ett med en tråd, så det blir
/// högst två kärnor hur många tester som än startas. Det tunga räknandet i
/// testerna själva tar också en tur.
struct Turn;

static BUSY: Mutex<usize> = Mutex::new(0);
static FREE: Condvar = Condvar::new();

fn turn() -> Turn {
    let mut busy = BUSY.lock().unwrap();
    while *busy >= 2 {
        busy = FREE.wait(busy).unwrap();
    }
    *busy += 1;
    Turn
}

impl Drop for Turn {
    fn drop(&mut self) {
        *BUSY.lock().unwrap() -= 1;
        FREE.notify_one();
    }
}

/// Kör ett program med `input` på stdin. Ger stdout och stderr.
fn run(program: &str, args: &[String], input: &[u8]) -> (Vec<u8>, String) {
    let (ok, out, err) = run_any(program, args, input);
    assert!(ok, "{program} {args:?} misslyckades:\n{err}");
    (out, err)
}

/// Som `run`, men programmet får misslyckas. Först i svaret står om det gick bra.
fn run_any(program: &str, args: &[String], input: &[u8]) -> (bool, Vec<u8>, String) {
    let _turn = turn();
    struct Running(Child);
    impl Drop for Running {
        fn drop(&mut self) {
            // Också när testet faller: inget program blir kvar.
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
    let child = Command::new(program)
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
    (status.success(), out, err)
}

fn strings(args: &[&str]) -> Vec<String> {
    args.iter().map(|arg| arg.to_string()).collect()
}

/// Vad bilderna föreställer.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Scene {
    /// En yta som glider.
    Pan,
    /// Brus som byts varje bild.
    Noise,
    /// Platta färger, skarpa kanter och tecken som återkommer.
    Screen,
    /// Som Pan, men med ett klipp i mitten.
    Cut,
}

/// Bilderna som kodas.
#[derive(Clone, Copy, Debug)]
struct Clip {
    width: usize,
    height: usize,
    frames: usize,
    bit_depth: u8,
    /// 420, 422 eller 444.
    layout: u16,
    scene: Scene,
    /// Färgpunkterna ligger som i MPEG-2 (y4m-taggen 420mpeg2).
    mpeg2: bool,
}

const fn clip(width: usize, height: usize, frames: usize) -> Clip {
    Clip { width, height, frames, bit_depth: 8, layout: 420, scene: Scene::Pan, mpeg2: false }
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

    const fn mpeg2(self) -> Clip {
        Clip { mpeg2: true, ..self }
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

/// En mjuk yta med detaljer i två storlekar. `u` och `v` är i 1/256 bildpunkt
/// och svaret är 0 till 1023.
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

/// Värdet i en punkt, 0 till 1023. `x` och `y` är i ljusplanets bildpunkter.
fn sample(c: &Clip, plane: usize, x: i64, y: i64, t: i64) -> u32 {
    let seed = plane as u32 * 101;
    match c.scene {
        Scene::Pan => texture(x * 256 + t * 640, y * 256 + t * 320, seed),
        Scene::Cut => {
            let part = u32::from(t >= c.frames as i64 / 2);
            texture(x * 256 + t * 640, y * 256 + t * 320, seed + 7 * part)
        }
        Scene::Noise => hash(x as u32, y as u32, seed + 1000 + t as u32) & 1023,
        Scene::Screen => {
            let line = y + 2 * t;
            let glyph = hash((x / 8 % 5) as u32, (line / 8 % 3) as u32, 77);
            let ink = (glyph >> ((x % 8) + 8 * (line % 4))) & 1;
            let colours = [[940, 512, 512], [64, 512, 512], [400, 300, 700], [700, 650, 200]];
            colours[(ink + 2 * ((line / 32) as u32 & 1)) as usize][plane]
        }
    }
}

/// Bilderna som en y4m-fil.
fn y4m(c: &Clip) -> Vec<u8> {
    let tag = match (c.layout, c.bit_depth) {
        (420, 8) if c.mpeg2 => "420mpeg2".to_string(),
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

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Prog {
    Aomenc,
    Svt,
    Rav1e,
    Ffmpeg,
}

/// En ström att göra: kodare, bilder och flaggor.
#[derive(Clone, Copy, Debug)]
struct Case {
    name: &'static str,
    prog: Prog,
    clip: Clip,
    args: &'static [&'static str],
    /// Element som ska ha haft ett annat värde än noll. Annars prövar
    /// strömmen inte det den är till för.
    shows: &'static [&'static str],
}

/// Kodar bilderna. Svaret är det kodaren skrev: en IVF-fil om inte flaggorna
/// säger annat.
fn encode(case: &Case) -> Vec<u8> {
    let c = &case.clip;
    let frames = c.frames.to_string();
    let depth = c.bit_depth.to_string();
    let mut args: Vec<String> = Vec::new();
    let program = match case.prog {
        Prog::Aomenc => {
            args.extend(strings(&["--passes=1", "--threads=1", "--cpu-used=6", "--ivf", "-o", "-"]));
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
            args.extend(strings(&["-i", "stdin", "-b", "stdout", "--lp", "1", "--preset", "10", "-n", &frames]));
            args.extend(strings(case.args));
            "SvtAv1EncApp"
        }
        Prog::Rav1e => {
            args.extend(strings(&["-", "-o", "-", "--threads", "1", "--speed", "10", "--limit", &frames]));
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
    let (out, _) = run(program, &args, &y4m(c));
    assert!(!out.is_empty(), "{}: kodaren gav ingenting", case.name);
    out
}

/// Paketen i en IVF-fil: ett per temporal unit.
fn ivf_packets(data: &[u8]) -> Vec<Vec<u8>> {
    assert!(data.len() >= 32 && &data[..4] == b"DKIF", "inte en IVF-fil");
    let mut pos = usize::from(u16::from_le_bytes([data[6], data[7]]));
    let mut packets = Vec::new();
    while pos + 12 <= data.len() {
        let size = u32::from_le_bytes(data[pos..pos + 4].try_into().unwrap()) as usize;
        packets.push(data[pos + 12..pos + 12 + size].to_vec());
        pos += 12 + size;
    }
    assert_eq!(pos, data.len(), "IVF-filen är avklippt");
    packets
}

/// Paket som en IVF-fil, så att FFmpeg kan läsa dem.
fn ivf_file(packets: &[Vec<u8>]) -> Vec<u8> {
    let mut out = Vec::new();
    out.extend_from_slice(b"DKIF\0\0\x20\0AV01");
    out.extend_from_slice(&[64, 0, 64, 0, 25, 0, 0, 0, 1, 0, 0, 0]);
    out.extend_from_slice(&(packets.len() as u32).to_le_bytes());
    out.extend_from_slice(&[0; 4]);
    for (n, packet) in packets.iter().enumerate() {
        out.extend_from_slice(&(packet.len() as u32).to_le_bytes());
        out.extend_from_slice(&(n as u64).to_le_bytes());
        out.extend_from_slice(packet);
    }
    out
}

// ---------------------------------------------------------------------------
// Utskriften från trace_headers
// ---------------------------------------------------------------------------

/// Ett syntaxelement som FFmpeg läste.
#[derive(Clone, Debug)]
struct Element {
    /// Bitläget räknat från OBU:ns början.
    pos: usize,
    /// Namnet utan index.
    name: String,
    index: Vec<usize>,
    /// Antal bitar. Noll för värden som FFmpeg räknade fram.
    bits: usize,
    value: i64,
}

impl Element {
    fn end(&self) -> usize {
        self.pos + self.bits
    }
}

/// En OBU i utskriften: huvudet och sedan en eller flera delar med rubrik.
#[derive(Clone, Debug, Default)]
struct TraceObu {
    header: Vec<Element>,
    parts: Vec<(String, Vec<Element>)>,
}

impl TraceObu {
    fn part(&self, name: &str) -> Option<&[Element]> {
        self.parts.iter().find(|(part, _)| part == name).map(|(_, elements)| elements.as_slice())
    }
}

#[derive(Clone, Debug, Default)]
struct TracePacket {
    size: usize,
    obus: Vec<TraceObu>,
    /// Satt när FFmpeg gav upp någonstans i paketet. Sista OBU:n är då ofullständig.
    error: Option<String>,
}

fn parse_element(line: &str) -> Option<Element> {
    let words: Vec<&str> = line.split_whitespace().collect();
    let (pos, name, bits, value) = match words[..] {
        [pos, name, bits, "=", value] if bits.bytes().all(|b| b == b'0' || b == b'1') => (pos, name, bits.len(), value),
        [pos, name, "=", value] => (pos, name, 0, value),
        _ => return None,
    };
    let mut index = Vec::new();
    let mut base = String::new();
    let mut rest = name;
    while let Some(open) = rest.find('[') {
        let close = rest[open..].find(']')? + open;
        base.push_str(&rest[..open]);
        index.push(rest[open + 1..close].parse().ok()?);
        rest = &rest[close + 1..];
    }
    base.push_str(rest);
    Some(Element { pos: pos.parse().ok()?, name: base, index, bits, value: value.parse().ok()? })
}

/// Läser det trace_headers skrev på stderr. Det som hör till Extradata tas
/// inte med: det är sekvenshuvudet en gång till.
fn parse_trace(stderr: &str) -> Vec<TracePacket> {
    let mut packets: Vec<TracePacket> = Vec::new();
    let mut extradata = false;
    for line in stderr.split(['\n', '\r']) {
        // Ett felmeddelande utan radslut kan stå före nästa pakets rubrik.
        let (before, packet) = match line.find("Packet: ") {
            Some(at) => (&line[..at], Some(&line[at..])),
            None => (line, None),
        };
        let own = before.strip_prefix("[trace_headers @ ").and_then(|rest| rest.split_once("] ")).map(|(_, text)| text.trim_end());
        if before.contains("Error applying bitstream filters") {
            if let Some(last) = packets.last_mut() {
                last.error.get_or_insert_with(|| before.to_string());
            }
        } else if let Some(text) = own.filter(|text| !text.is_empty()) {
            if text == "Extradata" {
                extradata = true;
            } else if extradata {
                // Hoppas över fram till första paketet.
            } else if let Some(last) = packets.last_mut() {
                if text == "OBU header" {
                    last.obus.push(TraceObu::default());
                } else if let Some(element) = text.starts_with(|c: char| c.is_ascii_digit()).then(|| parse_element(text)).flatten() {
                    let obu = last.obus.last_mut().expect("element utan OBU");
                    match obu.parts.last_mut() {
                        Some((_, elements)) => elements.push(element),
                        None => obu.header.push(element),
                    }
                } else if text.bytes().all(|b| b.is_ascii_alphabetic() || b == b' ') {
                    last.obus.last_mut().expect("rubrik utan OBU").parts.push((text.to_string(), Vec::new()));
                } else {
                    last.error.get_or_insert_with(|| text.to_string());
                }
            }
        }
        if let Some(packet) = packet {
            let size = packet["Packet: ".len()..].split(' ').next().and_then(|n| n.parse().ok()).expect("paketets storlek");
            packets.push(TracePacket { size, ..TracePacket::default() });
            extradata = false;
        }
    }
    packets
}

/// Kör trace_headers på en IVF-fil.
fn trace(ivf: &[u8]) -> Vec<TracePacket> {
    // -nostats: annars hamnar lägesraden mitt i utskriften. -copyinkf: annars
    // släpper FFmpeg inget förrän det har sett något det känner igen som en key frame.
    let args = strings(&["-hide_banner", "-nostats", "-threads", "1", "-f", "ivf", "-i", "-", "-c:v", "copy", "-copyinkf", "-bsf:v", "trace_headers", "-f", "null", "-"]);
    let (_, stderr) = run("ffmpeg", &args, ivf);
    let packets = parse_trace(&stderr);
    let other: Vec<&str> = stderr.lines().filter(|line| !line.starts_with("[trace_headers")).take(30).collect();
    assert!(!packets.is_empty(), "FFmpeg skrev inte ut något paket:\n{}", other.join("\n"));
    packets
}

// ---------------------------------------------------------------------------
// Jämförelsen
// ---------------------------------------------------------------------------

/// Tal ur våra fält, i den form utskriften har dem.
trait Tal {
    fn tal(&self) -> i64;
}

macro_rules! tal {
    ($($t:ty),*) => {$(
        impl Tal for $t {
            fn tal(&self) -> i64 {
                i64::try_from(*self).unwrap()
            }
        }
    )*};
}

tal!(bool, u8, i8, u16, u32, i32, usize);

/// Slår upp ett fält efter namn: först de enkla, sedan de med ett index.
macro_rules! field {
    ($s:expr, $e:expr, [$($plain:ident),* $(,)?], [$($indexed:ident),* $(,)?]) => {
        match $e.name.as_str() {
            $(stringify!($plain) if $e.index.is_empty() => Some($s.$plain.tal()),)*
            $(stringify!($indexed) if $e.index.len() == 1 => $s.$indexed.get($e.index[0]).map(|v| v.tal()),)*
            _ => None,
        }
    };
}

/// Vad jämförelsen kom fram till för ett element.
enum Verdict {
    /// Vi har det här värdet för elementet.
    Ours(i64),
    /// Elementet har inget eget fält hos oss: det styr bara läsningen.
    Reading,
    Unknown,
}

fn seq_field(s: &SequenceHeader, e: &Element) -> Verdict {
    let found = field!(
        s,
        e,
        [
            seq_profile,
            still_picture,
            reduced_still_picture_header,
            timing_info_present_flag,
            num_units_in_display_tick,
            time_scale,
            equal_picture_interval,
            num_ticks_per_picture_minus_1,
            decoder_model_info_present_flag,
            buffer_delay_length_minus_1,
            num_units_in_decoding_tick,
            buffer_removal_time_length_minus_1,
            frame_presentation_time_length_minus_1,
            initial_display_delay_present_flag,
            operating_points_cnt_minus_1,
            frame_width_bits_minus_1,
            frame_height_bits_minus_1,
            max_frame_width_minus_1,
            max_frame_height_minus_1,
            frame_id_numbers_present_flag,
            delta_frame_id_length_minus_2,
            additional_frame_id_length_minus_1,
            use_128x128_superblock,
            enable_filter_intra,
            enable_intra_edge_filter,
            enable_interintra_compound,
            enable_masked_compound,
            enable_warped_motion,
            enable_dual_filter,
            enable_order_hint,
            enable_jnt_comp,
            enable_ref_frame_mvs,
            seq_choose_screen_content_tools,
            seq_force_screen_content_tools,
            seq_choose_integer_mv,
            seq_force_integer_mv,
            order_hint_bits_minus_1,
            enable_superres,
            enable_cdef,
            enable_restoration,
            high_bitdepth,
            twelve_bit,
            mono_chrome,
            color_description_present_flag,
            color_primaries,
            transfer_characteristics,
            matrix_coefficients,
            color_range,
            subsampling_x,
            subsampling_y,
            chroma_sample_position,
            separate_uv_delta_q,
            film_grain_params_present,
        ],
        [
            operating_point_idc,
            seq_level_idx,
            seq_tier,
            decoder_model_present_for_this_op,
            decoder_buffer_delay,
            encoder_buffer_delay,
            low_delay_mode_flag,
            initial_display_delay_present_for_this_op,
            initial_display_delay_minus_1,
        ]
    );
    match (found, e.name.as_str()) {
        (Some(value), _) => Verdict::Ours(value),
        (None, "trailing_one_bit") => Verdict::Ours(1),
        (None, "trailing_zero_bit") => Verdict::Ours(0),
        _ => Verdict::Unknown,
    }
}

/// 5.9.25 till 5.9.29 utan bitläsningen: vad gm_params blir av talet som
/// decode_subexp gav. FFmpeg skriver ut just det talet.
fn gm_param(h: &FrameHeader, ref_frame: usize, idx: usize, v: i64) -> i64 {
    let (mut abs_bits, mut prec_bits) = (i64::from(GM_ABS_ALPHA_BITS), i64::from(GM_ALPHA_PREC_BITS));
    if idx < 2 {
        if h.gm_type[ref_frame] == TRANSLATION {
            abs_bits = i64::from(GM_ABS_TRANS_ONLY_BITS) - i64::from(!h.allow_high_precision_mv);
            prec_bits = i64::from(GM_TRANS_ONLY_PREC_BITS) - i64::from(!h.allow_high_precision_mv);
        } else {
            abs_bits = i64::from(GM_ABS_TRANS_BITS);
            prec_bits = i64::from(GM_TRANS_PREC_BITS);
        }
    }
    let prec_diff = i64::from(WARPEDMODEL_PREC_BITS) - prec_bits;
    let diagonal = idx % 3 == 2;
    let round = if diagonal { 1i64 << WARPEDMODEL_PREC_BITS } else { 0 };
    let sub = if diagonal { 1i64 << prec_bits } else { 0 };
    let mx = 1i64 << abs_bits;
    let r = (i64::from(h.prev_gm_params[ref_frame][idx]) >> prec_diff) - sub;
    let inverse_recenter = |r: i64, v: i64| {
        if v > 2 * r {
            v
        } else if v & 1 != 0 {
            r - ((v + 1) >> 1)
        } else {
            r + (v >> 1)
        }
    };
    // decode_signed_subexp_with_ref( -mx, mx + 1, r )
    let (low, high) = (-mx, mx + 1);
    let (mx, r) = (high - low, r - low);
    let x = if (r << 1) <= mx { inverse_recenter(r, v) } else { mx - 1 - inverse_recenter(mx - 1 - r, v) };
    ((x + low) << prec_diff) + round
}

fn frame_field(h: &FrameHeader, e: &Element) -> Verdict {
    use Verdict::*;
    let found = field!(
        h,
        e,
        [
            show_existing_frame,
            frame_to_show_map_idx,
            frame_presentation_time,
            display_frame_id,
            frame_type,
            show_frame,
            showable_frame,
            error_resilient_mode,
            disable_cdf_update,
            allow_screen_content_tools,
            current_frame_id,
            frame_size_override_flag,
            order_hint,
            primary_ref_frame,
            buffer_removal_time_present_flag,
            allow_high_precision_mv,
            use_ref_frame_mvs,
            allow_intrabc,
            refresh_frame_flags,
            frame_refs_short_signaling,
            last_frame_idx,
            gold_frame_idx,
            frame_width_minus_1,
            frame_height_minus_1,
            use_superres,
            coded_denom,
            render_and_frame_size_different,
            render_width_minus_1,
            render_height_minus_1,
            is_filter_switchable,
            interpolation_filter,
            is_motion_mode_switchable,
            disable_frame_end_update_cdf,
            uniform_tile_spacing_flag,
            tile_cols_log2,
            tile_rows_log2,
            context_update_tile_id,
            base_q_idx,
            diff_uv_delta,
            using_qmatrix,
            qm_y,
            qm_u,
            qm_v,
            segmentation_enabled,
            segmentation_update_map,
            segmentation_temporal_update,
            segmentation_update_data,
            delta_q_present,
            delta_q_res,
            delta_lf_present,
            delta_lf_res,
            delta_lf_multi,
            loop_filter_sharpness,
            loop_filter_delta_enabled,
            loop_filter_delta_update,
            cdef_damping_minus_3,
            cdef_bits,
            lr_uv_shift,
            reference_select,
            skip_mode_present,
            allow_warped_motion,
            reduced_tx_set,
        ],
        [
            buffer_removal_time,
            ref_order_hint,
            ref_frame_idx,
            loop_filter_level,
            loop_filter_ref_deltas,
            loop_filter_mode_deltas,
            cdef_y_pri_strength,
            cdef_uv_pri_strength,
            lr_type,
        ]
    );
    if let Some(value) = found {
        return Ours(value);
    }
    let i = |n: usize| e.index.get(n).copied().unwrap_or(usize::MAX);
    let g = &h.film_grain_params;
    let grain = field!(
        g,
        e,
        [
            grain_seed,
            num_y_points,
            chroma_scaling_from_luma,
            num_cb_points,
            num_cr_points,
            grain_scaling_minus_8,
            ar_coeff_lag,
            ar_coeff_shift_minus_6,
            grain_scale_shift,
            cb_mult,
            cb_luma_mult,
            cb_offset,
            cr_mult,
            cr_luma_mult,
            cr_offset,
            overlap_flag,
            clip_to_restricted_range,
        ],
        [
            point_y_value,
            point_y_scaling,
            point_cb_value,
            point_cb_scaling,
            point_cr_value,
            point_cr_scaling,
            ar_coeffs_y_plus_128,
            ar_coeffs_cb_plus_128,
            ar_coeffs_cr_plus_128,
        ]
    );
    if let Some(value) = grain {
        return Ours(value);
    }
    let delta = |name: &str| match name {
        "delta_q_y_dc" => Some(h.delta_q_y_dc),
        "delta_q_u_dc" => Some(h.delta_q_u_dc),
        "delta_q_u_ac" => Some(h.delta_q_u_ac),
        "delta_q_v_dc" => Some(h.delta_q_v_dc),
        "delta_q_v_ac" => Some(h.delta_q_v_ac),
        _ => None,
    };
    if let Some(ours) = e.name.strip_suffix(".delta_coded").and_then(delta) {
        // Flaggan sparas inte. Är den noll ska värdet vara noll.
        return if e.value == 0 { Ours(i64::from(ours != 0)) } else { Reading };
    }
    if let Some(ours) = e.name.strip_suffix(".delta_q").and_then(delta) {
        return Ours(ours.into());
    }
    let sec = |strength: i32| i64::from(if strength == 4 { 3 } else { strength });
    match e.name.as_str() {
        "trailing_one_bit" => Ours(1),
        "trailing_zero_bit" | "zero_bit" => Ours(0),
        "delta_frame_id_minus1" if i(0) < REFS_PER_FRAME => Ours(h.delta_frame_id_minus_1[i(0)].into()),
        "found_ref" if i(0) < REFS_PER_FRAME => Ours(h.found_ref[i(0)].into()),
        "tile_size_bytes_minus1" => Ours(h.tile_size_bytes_minus_1.into()),
        "golden_frame_idx" => Ours(h.gold_frame_idx as i64),
        // Som läst. I bilder utan inter sätts den sedan till 1.
        "force_integer_mv" if h.frame_is_intra => Reading,
        "force_integer_mv" => Ours(h.force_integer_mv.into()),
        "feature_enabled" if i(0) < MAX_SEGMENTS && i(1) < SEG_LVL_MAX => Ours(h.feature_enabled[i(0)][i(1)].into()),
        "feature_value" if i(0) < MAX_SEGMENTS && i(1) < SEG_LVL_MAX => {
            // Utskriften har värdet före klippningen.
            let limit = i64::from(dopeplayer::video::av1::tables::SEGMENTATION_FEATURE_MAX[i(1)]);
            let signed = dopeplayer::video::av1::tables::SEGMENTATION_FEATURE_SIGNED[i(1)] == 1;
            let clipped = e.value.clamp(if signed { -limit } else { 0 }, limit);
            if clipped == i64::from(h.feature_data[i(0)][i(1)]) { Ours(e.value) } else { Ours(h.feature_data[i(0)][i(1)].into()) }
        }
        "update_ref_delta" | "update_mode_delta" => Reading,
        "cdef_y_sec_strength" if i(0) < 8 => Ours(sec(h.cdef_y_sec_strength[i(0)])),
        "cdef_uv_sec_strength" if i(0) < 8 => Ours(sec(h.cdef_uv_sec_strength[i(0)])),
        "lr_unit_shift" => Ours(h.lr_unit_shift.into()),
        "lr_unit_extra_shift" => Ours(h.lr_unit_extra_shift.into()),
        "tx_mode" => Ours(h.tx_mode.into()),
        "is_global" if i(0) < NUM_REF_FRAMES => Ours((h.gm_type[i(0)] != IDENTITY).into()),
        "is_rot_zoom" if i(0) < NUM_REF_FRAMES => Ours((h.gm_type[i(0)] == ROTZOOM).into()),
        "is_translation" if i(0) < NUM_REF_FRAMES => Ours((h.gm_type[i(0)] == TRANSLATION).into()),
        "subexp_more_bits" | "subexp_bits" | "subexp_final_bits" => Reading,
        "gm_params" if i(0) < NUM_REF_FRAMES && i(1) < 6 => {
            if gm_param(h, i(0), i(1), e.value) == i64::from(h.gm_params[i(0)][i(1)]) {
                Ours(e.value)
            } else {
                // Visar vårt färdiga värde i felmeddelandet.
                Ours(i64::from(h.gm_params[i(0)][i(1)]) + (1 << 40))
            }
        }
        "width_in_sbs_minus_1" | "height_in_sbs_minus_1" if i(0) < MAX_TILE_COLS => {
            let sb = if h.seq.use_128x128_superblock { 32 } else { 16 };
            let starts = if e.name.starts_with('w') { &h.mi_col_starts } else { &h.mi_row_starts };
            Ours(((starts[i(0) + 1] - starts[i(0)]).div_ceil(sb) as i64) - 1)
        }
        // Som lästa: efter load_grain_params gäller platsens värden.
        "apply_grain" if h.film_grain_params_ref_idx.is_some() => Ours(1),
        "apply_grain" => Ours(g.apply_grain.into()),
        "update_grain" => Ours(i64::from(h.film_grain_params_ref_idx.is_none() && g.update_grain)),
        "film_grain_params_ref_idx" => Ours(h.film_grain_params_ref_idx.map_or(-1, i64::from)),
        _ => Unknown,
    }
}

fn metadata_type(metadata: &Metadata) -> i64 {
    match metadata {
        Metadata::HdrCll { .. } => METADATA_TYPE_HDR_CLL.into(),
        Metadata::HdrMdcv { .. } => METADATA_TYPE_HDR_MDCV.into(),
        Metadata::Scalability => METADATA_TYPE_SCALABILITY.into(),
        Metadata::ItutT35(_) => METADATA_TYPE_ITUT_T35.into(),
        Metadata::Timecode => METADATA_TYPE_TIMECODE.into(),
        Metadata::Unknown(metadata_type) => i64::from(*metadata_type),
    }
}

fn metadata_field(metadata: &Metadata, title: &str, e: &Element) -> Verdict {
    use Verdict::*;
    let i = e.index.first().copied().unwrap_or(usize::MAX);
    match (e.name.as_str(), title, metadata) {
        ("trailing_one_bit", ..) => Ours(1),
        ("trailing_zero_bit", ..) => Ours(0),
        ("max_cll", "HDR CLL Metadata", Metadata::HdrCll { max_cll, .. }) => Ours((*max_cll).into()),
        ("max_fall", "HDR CLL Metadata", Metadata::HdrCll { max_fall, .. }) => Ours((*max_fall).into()),
        (name, "HDR MDCV Metadata", Metadata::HdrMdcv { primary_chromaticity_x, primary_chromaticity_y, white_point_chromaticity_x, white_point_chromaticity_y, luminance_max, luminance_min }) => {
            match name {
                "primary_chromaticity_x" if i < 3 => Ours(primary_chromaticity_x[i].into()),
                "primary_chromaticity_y" if i < 3 => Ours(primary_chromaticity_y[i].into()),
                "white_point_chromaticity_x" => Ours((*white_point_chromaticity_x).into()),
                "white_point_chromaticity_y" => Ours((*white_point_chromaticity_y).into()),
                "luminance_max" => Ours((*luminance_max).into()),
                "luminance_min" => Ours((*luminance_min).into()),
                _ => Unknown,
            }
        }
        _ => Unknown,
    }
}

/// Vilka element som har förekommit, och om de någon gång var annat än noll.
#[derive(Clone, Debug, Default)]
struct Seen(BTreeMap<String, bool>);

impl Seen {
    fn add(&mut self, e: &Element) {
        *self.0.entry(e.name.clone()).or_default() |= e.value != 0;
    }

    fn merge(&mut self, other: &Seen) {
        for (name, nonzero) in &other.0 {
            *self.0.entry(name.clone()).or_default() |= nonzero;
        }
    }

    /// Sant när elementet har haft ett värde som inte är noll.
    fn set(&self, name: &str) -> bool {
        self.0.get(name).copied().unwrap_or(false)
    }
}

/// Jämför elementen i en del av utskriften med våra värden.
fn compare_part(what: &str, elements: &[Element], seen: &mut Seen, problems: &mut Vec<String>, field: impl Fn(&Element) -> Verdict) {
    for e in elements {
        seen.add(e);
        match field(e) {
            Verdict::Ours(value) if value == e.value => {}
            Verdict::Ours(value) => problems.push(format!("{what}: {}{:?} är {} i facit men {value} hos oss (bit {})", e.name, e.index, e.value, e.pos)),
            Verdict::Reading => {}
            Verdict::Unknown => problems.push(format!("{what}: okänt element {}{:?} = {} (bit {})", e.name, e.index, e.value, e.pos)),
        }
    }
}

/// Tile group-delen: flaggan, numren och var första rutan börjar.
fn compare_tiles(what: &str, unit: &[u8], h: &FrameHeader, tg: &TileGroup, elements: &[Element], seen: &mut Seen, problems: &mut Vec<String>) {
    let split = tg.tg_start != 0 || tg.tg_end != h.num_tiles() - 1;
    compare_part(what, elements, seen, problems, |e| match e.name.as_str() {
        // Flaggan får vara satt också när gruppen har alla rutor.
        "tile_start_and_end_present_flag" if e.value == 0 => Verdict::Ours(split.into()),
        "tile_start_and_end_present_flag" => Verdict::Reading,
        "tg_start" => Verdict::Ours(tg.tg_start as i64),
        "tg_end" => Verdict::Ours(tg.tg_end as i64),
        "zero_bit" => Verdict::Ours(0),
        _ => Verdict::Unknown,
    });
    if tg.tiles.len() != tg.tg_end - tg.tg_start + 1 {
        problems.push(format!("{what}: {} rutor för {}..={}", tg.tiles.len(), tg.tg_start, tg.tg_end));
    }
    // Där utskriften slutar börjar första rutan, med sin storlek framför sig
    // om den inte är gruppens sista.
    let Some(end) = elements.last().map(Element::end) else { return };
    let start = tg.tiles[0].as_ptr() as usize - unit.as_ptr() as usize;
    let size_field = if tg.tiles.len() > 1 { h.tile_size_bytes } else { 0 };
    if end % 8 != 0 || start != end / 8 + size_field {
        problems.push(format!("{what}: första rutan börjar på byte {start}, facit slutar på bit {end} (+ {size_field} byte storlek)"));
    }
    let last = tg.tiles[tg.tiles.len() - 1];
    if last.as_ptr() as usize + last.len() != unit.as_ptr() as usize + unit.len() {
        problems.push(format!("{what}: sista rutan slutar inte där OBU:n slutar"));
    }
}

/// Jämför en OBU som både vi och FFmpeg har läst. `open` är bilden som
/// väntade på rutor innan den här OBU:n lästes.
fn compare_obu(what: &str, unit: &[u8], obu: &Obu, open: Option<&Arc<FrameHeader>>, t: &TraceObu, seen: &mut Seen, problems: &mut Vec<String>) {
    let hdr = obu::obu_header(unit).expect("OBU:n är redan läst");
    compare_part(what, &t.header, seen, problems, |e| match e.name.as_str() {
        "obu_forbidden_bit" => Verdict::Ours(0),
        "obu_type" => Verdict::Ours(hdr.obu_type.into()),
        "obu_extension_flag" => Verdict::Ours(hdr.obu_extension_flag.into()),
        "obu_has_size_field" => Verdict::Ours(hdr.obu_has_size_field.into()),
        "temporal_id" => Verdict::Ours(hdr.temporal_id.into()),
        "spatial_id" => Verdict::Ours(hdr.spatial_id.into()),
        "obu_size" => Verdict::Ours(hdr.obu_size as i64),
        "obu_reserved_1bit" | "extension_header_reserved_3bits" => Verdict::Reading,
        // Står före rubriken i utskriften.
        "metadata_type" => match obu {
            Obu::Metadata(metadata) => Verdict::Ours(metadata_type(metadata)),
            _ => Verdict::Unknown,
        },
        _ => Verdict::Unknown,
    });
    let part = |name: &str, problems: &mut Vec<String>| match t.part(name) {
        Some(elements) => elements,
        None => {
            problems.push(format!("{what}: facit har {:?}, inte {name}", t.parts.iter().map(|(part, _)| part).collect::<Vec<_>>()));
            &[]
        }
    };
    match obu {
        Obu::TemporalDelimiter => {
            part("Temporal Delimiter", problems);
        }
        Obu::SequenceHeader(s, _) => compare_part(what, part("Sequence Header", problems), seen, problems, |e| seq_field(s, e)),
        Obu::FrameHeader(h) => compare_part(what, part("Frame Header", problems), seen, problems, |e| frame_field(h, e)),
        Obu::Frame(h, tg) => {
            compare_part(what, part("Frame Header", problems), seen, problems, |e| frame_field(h, e));
            compare_tiles(what, unit, h, tg, part("Tile Group", problems), seen, problems);
        }
        Obu::TileGroup(tg) => match open {
            Some(h) => compare_tiles(what, unit, h, tg, part("Tile Group", problems), seen, problems),
            None => problems.push(format!("{what}: rutor utan bild")),
        },
        Obu::Metadata(metadata) => {
            for (title, elements) in &t.parts {
                compare_part(what, elements, seen, problems, |e| metadata_field(metadata, title, e));
            }
        }
        Obu::Ignored => {}
    }
}

/// En kodad ström, läst av både oss och FFmpeg och jämförd.
struct Stream {
    packets: Vec<Vec<u8>>,
    trace: Vec<TracePacket>,
    seen: Seen,
    /// Bildhuvudena i den ordning de kom, också show_existing_frame.
    headers: Vec<Arc<FrameHeader>>,
}

/// Stället där bara en av oss och FFmpeg tog emot en OBU.
#[derive(Debug)]
enum Parted {
    /// Vi gav upp där FFmpeg läste: var, och vårt fel.
    Stricter(String, obu::Error),
    /// Vi läste där FFmpeg gav upp: var, FFmpegs fel och det första som
    /// skilde sig i det FFmpeg hann skriva ut.
    Lenient(String, String, Option<String>),
    /// Båda gav upp.
    Both,
}

/// Det en jämförelse gav.
#[derive(Default)]
struct Compared {
    seen: Seen,
    /// Bildhuvudena i den ordning de kom, också show_existing_frame.
    headers: Vec<Arc<FrameHeader>>,
    /// Det som skilde sig från facit.
    problems: Vec<String>,
    /// Första stället där bara en av oss och FFmpeg tog emot en OBU. Efter
    /// det går det inte att jämföra: referensplatserna är inte längre lika.
    parted: Option<Parted>,
    /// Antal OBU:er som jämfördes.
    obus: usize,
}

/// Läser paketen med vår tolk och jämför varje OBU med utskriften.
fn compare_stream(name: &str, packets: &[Vec<u8>], trace: &[TracePacket]) -> Compared {
    let mut c = Compared::default();
    let mut parser = Parser::new();
    if packets.len() != trace.len() {
        c.problems.push(format!("{name}: {} paket men {} i facit", packets.len(), trace.len()));
    }
    for (n, (packet, traced)) in packets.iter().zip(trace).enumerate() {
        // Ger FFmpeg upp är det i den sista OBU:n som kom med i utskriften.
        let whole = traced.obus.len() - usize::from(traced.error.is_some() && !traced.obus.is_empty());
        let mut units = obu::split(packet);
        let mut count = 0;
        for (k, unit) in units.by_ref().enumerate() {
            count += 1;
            let what = format!("{name} paket {n} OBU {k}");
            let open = parser.frame_header().cloned();
            let ours = parser.obu_whole(unit);
            match (ours, traced.obus.get(k).filter(|_| k < whole)) {
                (Ok(obu), Some(t)) => {
                    c.obus += 1;
                    compare_obu(&what, unit, &obu, open.as_ref(), t, &mut c.seen, &mut c.problems);
                    if let Obu::FrameHeader(h) | Obu::Frame(h, _) = &obu {
                        c.headers.push(h.clone());
                    }
                }
                (Err(error), Some(_)) => {
                    c.parted = Some(Parted::Stricter(what, error));
                    return c;
                }
                (ours, None) => {
                    let Some(error) = &traced.error else {
                        c.problems.push(format!("{what}: finns inte i facit"));
                        continue;
                    };
                    c.parted = match ours {
                        Ok(obu) => {
                            // Det FFmpeg hann skriva ut ska ändå stämma.
                            let mut partial = Vec::new();
                            if let Some(t) = traced.obus.get(k) {
                                compare_obu(&what, unit, &obu, open.as_ref(), t, &mut Seen::default(), &mut partial);
                            }
                            partial.retain(|problem| !problem.contains("första rutan") && !problem.contains("inte Tile Group"));
                            Some(Parted::Lenient(what, error.clone(), partial.into_iter().next()))
                        }
                        Err(_) => Some(Parted::Both),
                    };
                    return c;
                }
            }
        }
        if !units.remainder().is_empty() || count != traced.obus.len() || packet.len() != traced.size {
            c.problems.push(format!("{name} paket {n}: {count} OBU:er och {} byte över, facit har {} OBU:er", units.remainder().len(), traced.obus.len()));
        }
    }
    c
}

fn stream_of(case: &Case) -> Stream {
    let packets = ivf_packets(&encode(case));
    let trace = trace(&ivf_file(&packets));
    let Compared { seen, headers, mut problems, parted, .. } = compare_stream(case.name, &packets, &trace);
    problems.extend(parted.map(|parted| format!("{parted:?}")));
    problems.extend(case.shows.iter().filter(|name| !seen.set(name)).map(|name| format!("{}: {name} blev aldrig annat än noll", case.name)));
    assert!(problems.is_empty(), "{} fel, de första:\n{}", problems.len(), problems[..problems.len().min(40)].join("\n"));
    Stream { packets, trace, seen, headers }
}

/// Strömmen till ett fall. Den görs och jämförs en gång, hur många tester som
/// än vill ha den.
fn stream(name: &str) -> Arc<Stream> {
    static MADE: Mutex<Option<HashMap<&'static str, Arc<OnceLock<Arc<Stream>>>>>> = Mutex::new(None);
    let case = CASES.iter().find(|case| case.name == name).unwrap_or_else(|| panic!("inget fall heter {name}"));
    let cell = MADE.lock().unwrap().get_or_insert_with(HashMap::new).entry(case.name).or_default().clone();
    cell.get_or_init(|| Arc::new(stream_of(case))).clone()
}

const fn aom(name: &'static str, clip: Clip, args: &'static [&'static str], shows: &'static [&'static str]) -> Case {
    Case { name, prog: Prog::Aomenc, clip, args, shows }
}

const fn svt(name: &'static str, clip: Clip, args: &'static [&'static str], shows: &'static [&'static str]) -> Case {
    Case { name, prog: Prog::Svt, clip, args, shows }
}

const fn rav1e(name: &'static str, clip: Clip, args: &'static [&'static str], shows: &'static [&'static str]) -> Case {
    Case { name, prog: Prog::Rav1e, clip, args, shows }
}

const fn ffmpeg(name: &'static str, clip: Clip, args: &'static [&'static str], shows: &'static [&'static str]) -> Case {
    Case { name, prog: Prog::Ffmpeg, clip, args, shows }
}

const SMALL: Clip = clip(64, 64, 8);
const WIDE: Clip = clip(256, 128, 6);
const MDCV: &str = "G(0.265,0.69)B(0.15,0.06)R(0.68,0.32)WP(0.3127,0.329)L(1000,0.005)";

const CASES: &[Case] = &[
    aom("aom", clip(176, 144, 10), &[], &["show_existing_frame"]),
    aom("aom-rt", SMALL, &["--rt", "--cpu-used=9", "--lag-in-frames=0", "--aq-mode=3"], &["segmentation_update_data", "segmentation_temporal_update"]),
    aom("aom-10", SMALL.depth(10), &[], &["high_bitdepth"]),
    aom("aom-12", SMALL.depth(12), &[], &["twelve_bit", "subsampling_x", "subsampling_y"]),
    aom("aom-444", SMALL.layout(444), &[], &["seq_profile"]),
    aom("aom-422", SMALL.layout(422), &[], &["seq_profile"]),
    aom("aom-422-12", SMALL.layout(422).depth(12), &[], &["twelve_bit", "subsampling_x"]),
    aom("aom-444-12", SMALL.layout(444).depth(12), &[], &["twelve_bit"]),
    aom("aom-mono", SMALL, &["--monochrome"], &["mono_chrome"]),
    aom("aom-colour", SMALL.mpeg2(), &["--color-primaries=bt2020", "--transfer-characteristics=smpte2084", "--matrix-coefficients=bt2020ncl", "--chroma-sample-position=vertical"], &["chroma_sample_position", "color_primaries", "matrix_coefficients", "transfer_characteristics"]),
    aom("aom-srgb", SMALL.layout(444), &["--color-primaries=bt709", "--transfer-characteristics=srgb", "--matrix-coefficients=identity"], &["color_description_present_flag"]),
    aom("aom-tiles", WIDE, &["--tile-columns=2", "--tile-rows=1"], &["tile_cols_log2", "tile_rows_log2", "context_update_tile_id", "tile_size_bytes_minus1"]),
    aom("aom-tile-groups", WIDE, &["--tile-columns=2", "--tile-rows=1", "--num-tile-groups=3"], &["tile_start_and_end_present_flag", "tg_start", "tg_end"]),
    aom("aom-sb128", WIDE, &["--sb-size=128", "--enable-restoration=1", "--tile-columns=1"], &["use_128x128_superblock"]),
    aom("aom-superres", SMALL, &["--superres-mode=1", "--superres-denominator=11", "--superres-kf-denominator=13"], &["enable_superres", "use_superres", "coded_denom"]),
    aom("aom-superres-random", SMALL, &["--superres-mode=2"], &["use_superres", "coded_denom"]),
    aom("aom-resize", SMALL, &["--resize-mode=1", "--resize-denominator=12", "--resize-kf-denominator=10"], &["frame_size_override_flag", "found_ref", "render_and_frame_size_different"]),
    aom("aom-resize-random", SMALL, &["--resize-mode=2", "--lag-in-frames=0"], &["frame_size_override_flag", "found_ref"]),
    aom("aom-deltaq", SMALL, &["--deltaq-mode=3", "--delta-lf-mode=1"], &["delta_q_present", "delta_lf_present"]),
    aom("aom-aq2", SMALL, &["--aq-mode=2"], &["segmentation_enabled"]),
    aom("aom-qm", SMALL, &["--enable-qm=1", "--qm-min=2", "--qm-max=10", "--enable-chroma-deltaq=1"], &["using_qmatrix", "qm_y", "qm_u"]),
    aom("aom-lossless", SMALL, &["--lossless=1"], &[]),
    aom("aom-no-filters", SMALL, &["--enable-cdef=0", "--enable-restoration=0"], &[]),
    aom("aom-screen", SMALL.scene(Scene::Screen), &["--tune-content=screen"], &["allow_screen_content_tools"]),
    aom("aom-allintra", SMALL, &["--allintra", "--cpu-used=9"], &["enable_dual_filter"]),
    aom("aom-cdf-off", SMALL, &["--cdf-update-mode=0"], &["disable_cdf_update"]),
    aom("aom-frame-parallel", SMALL, &["--frame-parallel=1"], &["disable_frame_end_update_cdf"]),
    aom("aom-kf", SMALL.scene(Scene::Cut), &["--kf-max-dist=3", "--kf-min-dist=3"], &[]),
    aom("aom-no-order-hint", SMALL, &["--enable-order-hint=0"], &[]),
    aom("aom-timing", SMALL, &["--timing-info=model", "--lag-in-frames=0"], &["decoder_model_info_present_flag", "buffer_removal_time_present_flag", "frame_presentation_time"]),
    aom("aom-timing-constant", SMALL, &["--timing-info=constant"], &["equal_picture_interval"]),
    aom("aom-error-resilient", SMALL, &["--error-resilient=1"], &["error_resilient_mode", "frame_id_numbers_present_flag", "delta_frame_id_minus1", "ref_order_hint"]),
    aom("aom-sframe", clip(64, 64, 12), &["--sframe-dist=3", "--sframe-mode=2", "--kf-max-dist=100"], &["frame_width_minus_1"]),
    aom("aom-still", clip(64, 64, 1), &[], &["reduced_still_picture_header"]),
    aom("aom-still-full", clip(64, 64, 1), &["--full-still-picture-hdr"], &["still_picture"]),
    aom("aom-grain1", SMALL, &["--film-grain-test=1"], &["apply_grain", "update_grain", "clip_to_restricted_range", "num_cb_points"]),
    aom("aom-grain5", SMALL, &["--film-grain-test=5"], &["film_grain_params_ref_idx", "overlap_flag"]),
    aom("aom-grain9", SMALL.layout(444), &["--film-grain-test=9"], &["film_grain_params_ref_idx", "num_cr_points"]),
    aom("aom-grain16", SMALL, &["--film-grain-test=16", "--monochrome"], &["grain_scale_shift", "mono_chrome"]),
    aom("aom-denoise", clip(128, 128, 6).scene(Scene::Noise), &["--denoise-noise-level=30"], &["update_grain", "point_cb_value"]),
    svt("svt", clip(176, 144, 10), &[], &["show_existing_frame"]),
    svt("svt-sframe", clip(64, 64, 16), &["--sframe-dist", "4", "--sframe-mode", "2", "--pred-struct", "1"], &["found_ref", "ref_order_hint"]),
    svt("svt-resize", clip(128, 128, 8), &["--resize-mode", "2"], &["found_ref", "render_and_frame_size_different"]),
    svt("svt-superres", clip(128, 128, 8), &["--superres-mode", "1", "--superres-denom", "12", "--superres-kf-denom", "10"], &["use_superres"]),
    svt("svt-grain", clip(128, 128, 8).scene(Scene::Noise), &["--film-grain", "30"], &["update_grain", "num_cb_points"]),
    svt("svt-hdr", SMALL.depth(10), &["--mastering-display", MDCV, "--content-light", "1000,400"], &["max_cll", "luminance_max", "primary_chromaticity_x"]),
    svt("svt-open-gop", clip(64, 64, 12), &["--irefresh-type", "1", "--keyint", "4"], &[]),
    rav1e("rav1e", clip(176, 144, 8), &[], &["show_existing_frame"]),
    rav1e("rav1e-low-latency", SMALL, &["--low-latency"], &[]),
    rav1e("rav1e-switch", clip(64, 64, 12), &["--low-latency", "--switch-frame-interval", "3"], &["ref_order_hint", "frame_width_minus_1"]),
    rav1e("rav1e-still", clip(64, 64, 1), &["--still-picture"], &["reduced_still_picture_header", "force_integer_mv"]),
    rav1e("rav1e-tiles", WIDE, &["--tile-cols", "2", "--tile-rows", "2"], &["tile_cols_log2", "tile_rows_log2"]),
    rav1e("rav1e-hdr", SMALL.depth(10), &["--mastering-display", MDCV, "--content-light", "1000,400"], &["max_cll", "chroma_sample_position"]),
    rav1e("rav1e-grain", SMALL, &["--photon-noise", "20"], &["update_grain", "clip_to_restricted_range"]),
    rav1e("rav1e-444", SMALL.layout(444), &[], &["seq_profile"]),
    rav1e("rav1e-422", SMALL.layout(422).depth(10), &[], &["seq_profile", "high_bitdepth"]),
    ffmpeg("ffmpeg-aom", clip(64, 64, 6), &["-c:v", "libaom-av1", "-cpu-used", "6"], &[]),
    ffmpeg("ffmpeg-aom-tiles", WIDE, &["-c:v", "libaom-av1", "-cpu-used", "6", "-tiles", "3x2"], &["width_in_sbs_minus_1"]),
    ffmpeg("ffmpeg-aom-range", clip(64, 64, 4), &["-c:v", "libaom-av1", "-cpu-used", "6", "-color_range", "pc", "-colorspace", "bt709"], &["color_range"]),
    ffmpeg("ffmpeg-svt", clip(64, 64, 4), &["-c:v", "libsvtav1", "-preset", "10"], &[]),
    ffmpeg("ffmpeg-rav1e", clip(64, 64, 6), &["-c:v", "librav1e", "-speed", "10"], &[]),
];

// ---------------------------------------------------------------------------
// Varje ström mot facit, element för element
// ---------------------------------------------------------------------------

/// Gör strömmarna och jämför dem med facit.
fn streams(prefix: &str, from: usize, to: usize) -> Vec<(&'static str, Arc<Stream>)> {
    let names: Vec<&str> = CASES.iter().map(|case| case.name).filter(|name| name.starts_with(prefix)).collect();
    names[from.min(names.len())..to.min(names.len())].iter().map(|name| (*name, stream(name))).collect()
}

fn types(s: &Stream) -> String {
    s.headers.iter().map(|h| if h.show_existing_frame { 'x' } else { ['K', 'P', 'I', 'S'][usize::from(h.frame_type)] }).collect()
}

#[test]
fn aomenc_format_och_farg_stammer_med_facit() {
    assert_eq!(streams("aom", 0, 11).len(), 11);
    assert!(stream("aom-12").headers.iter().all(|h| h.seq.bit_depth == 12 && h.seq.seq_profile == 2));
    assert!(stream("aom-422").headers.iter().all(|h| (h.seq.subsampling_x, h.seq.subsampling_y) == (1, 0)));
    assert!(stream("aom-444-12").headers.iter().all(|h| (h.seq.subsampling_x, h.seq.subsampling_y, h.seq.bit_depth) == (0, 0, 12)));
    assert!(stream("aom-mono").headers.iter().all(|h| h.seq.num_planes == 1));
    assert!(stream("aom-srgb").headers.iter().all(|h| h.seq.matrix_coefficients == MC_IDENTITY));
}

#[test]
fn aomenc_verktyg_stammer_med_facit() {
    assert_eq!(streams("aom", 11, 27).len(), 16);
    assert!(stream("aom-lossless").headers.iter().all(|h| h.show_existing_frame || (h.coded_lossless && h.all_lossless)));
    assert!(stream("aom-no-filters").headers.iter().all(|h| !h.seq.enable_cdef && !h.seq.enable_restoration));
    assert!(stream("aom-allintra").headers.iter().all(|h| h.frame_is_intra));
    let s = stream("aom-superres");
    assert!(s.headers.iter().any(|h| h.use_superres && h.frame_width < h.upscaled_width && h.superres_denom == 11), "{}", types(&s));
    let s = stream("aom-tile-groups");
    assert!(s.headers.iter().all(|h| h.show_existing_frame || h.num_tiles() == 8), "åtta rutor i varje bild");
}

#[test]
fn aomenc_bildtyper_och_tider_stammer_med_facit() {
    assert_eq!(streams("aom", 27, 35).len(), 8);
    assert!(types(&stream("aom-kf")).matches('K').count() >= 2);
    assert!(types(&stream("aom-sframe")).contains('S'));
    assert!(stream("aom-no-order-hint").headers.iter().all(|h| !h.seq.enable_order_hint && h.order_hint == 0));
    assert!(stream("aom-still").headers[0].seq.reduced_still_picture_header);
    assert!(!stream("aom-still-full").headers[0].seq.reduced_still_picture_header);
}

#[test]
fn aomenc_filmkorn_stammer_med_facit() {
    assert_eq!(streams("aom-grain", 0, 9).len(), 4);
    for (name, s) in streams("aom-grain", 0, 9).into_iter().chain([("aom-denoise", stream("aom-denoise"))]) {
        assert!(s.headers.iter().all(|h| h.seq.film_grain_params_present) && s.headers.iter().any(|h| h.film_grain_params.apply_grain), "{name}");
    }
    // Värden som hämtas från en referens i stället för att läsas.
    assert!(stream("aom-grain5").headers.iter().any(|h| h.film_grain_params_ref_idx.is_some() && h.film_grain_params.num_y_points > 0));
}

#[test]
fn svt_av1_stammer_med_facit() {
    assert_eq!(streams("svt", 0, 9).len(), 7);
    assert!(types(&stream("svt-sframe")).contains('S'));
    assert!(types(&stream("svt-open-gop")).contains('I'));
}

#[test]
fn rav1e_stammer_med_facit() {
    assert_eq!(streams("rav1e", 0, 9).len(), 9);
    assert!(types(&stream("rav1e-switch")).contains('S'));
}

#[test]
fn ffmpegs_kodare_stammer_med_facit() {
    assert_eq!(streams("ffmpeg", 0, 9).len(), 5);
    let s = stream("ffmpeg-aom-tiles");
    assert!(s.headers.iter().all(|h| h.show_existing_frame || (!h.uniform_tile_spacing_flag && h.tile_cols == 3 && h.tile_rows == 2)), "3 x 2 rutor som inte är jämnt delade");
}

/// Varje namn i facit ska vara känt (det sköter jämförelsen). Här: att
/// strömmarna tillsammans når det mesta, så att jämförelsen betyder något.
#[test]
fn strommarna_visar_tillsammans_det_mesta_i_huvudena() {
    let mut all = Seen::default();
    for case in CASES {
        all.merge(&stream(case.name).seen);
    }
    let wanted = [
        "show_existing_frame", "showable_frame", "error_resilient_mode", "disable_cdf_update", "allow_screen_content_tools", "force_integer_mv", "frame_size_override_flag", "primary_ref_frame", "refresh_frame_flags", "ref_order_hint", "ref_frame_idx", "delta_frame_id_minus1", "found_ref", "use_superres", "coded_denom", "render_and_frame_size_different", "allow_high_precision_mv", "is_filter_switchable", "is_motion_mode_switchable", "use_ref_frame_mvs", "disable_frame_end_update_cdf", "uniform_tile_spacing_flag", "width_in_sbs_minus_1", "context_update_tile_id", "base_q_idx", "diff_uv_delta", "using_qmatrix", "segmentation_enabled", "segmentation_update_map", "segmentation_temporal_update", "feature_enabled", "feature_value", "delta_q_present", "delta_q_res", "delta_lf_present", "loop_filter_level", "loop_filter_delta_enabled", "cdef_bits", "cdef_y_pri_strength", "cdef_uv_sec_strength", "lr_type", "lr_unit_shift", "reference_select", "skip_mode_present", "allow_warped_motion", "reduced_tx_set", "is_global", "is_rot_zoom", "gm_params", "apply_grain", "update_grain", "film_grain_params_ref_idx", "num_y_points", "point_y_value", "ar_coeff_lag", "ar_coeffs_y_plus_128", "cb_mult", "overlap_flag", "clip_to_restricted_range", "tile_start_and_end_present_flag", "tg_start", "still_picture", "reduced_still_picture_header", "timing_info_present_flag", "equal_picture_interval", "decoder_model_info_present_flag", "buffer_removal_time", "frame_presentation_time", "frame_id_numbers_present_flag", "use_128x128_superblock", "enable_superres", "high_bitdepth", "twelve_bit", "mono_chrome", "color_range", "subsampling_x", "chroma_sample_position", "separate_uv_delta_q", "film_grain_params_present", "max_cll", "luminance_max",
    ];
    let missing: Vec<&str> = wanted.iter().copied().filter(|name| !all.set(name)).collect();
    let zero: Vec<&str> = all.0.iter().filter(|(_, set)| !**set).map(|(name, _)| name.as_str()).collect();
    assert!(missing.is_empty(), "aldrig annat än noll: {missing:?}\nalla som bara var noll: {zero:?}");
    assert!(all.0.len() >= 190, "bara {} olika element i facit", all.0.len());
}

/// Slumptal som blir lika varje gång.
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

/// Var varje OBU i ett paket börjar.
fn obu_offsets(packet: &[u8]) -> Vec<usize> {
    obu::split(packet).map(|unit| unit.as_ptr() as usize - packet.as_ptr() as usize).collect()
}

/// En ström med några bitar vända i ett huvud: paketen fram till det ändrade
/// och några till efter det.
struct Mutant {
    what: String,
    packets: Vec<Vec<u8>>,
}

fn mutant(name: &str, s: &Stream, rng: &mut Rng) -> Option<Mutant> {
    // Var fjärde gång sekvenshuvudet: det ändrar hur allt efter det läses.
    let sequence = rng.below(4) == 0;
    let n = if sequence { 0 } else { rng.below(s.packets.len()) };
    let offsets = obu_offsets(&s.packets[n]);
    let k = if sequence { 1 } else { rng.below(offsets.len()) };
    let t = &s.trace[n].obus[k];
    // Bara bitar i det FFmpeg skrev ut: huvudena, inte rutornas data.
    let elements: Vec<&Element> = t.parts.iter().flat_map(|(_, elements)| elements).filter(|e| e.bits > 0).collect();
    if elements.is_empty() {
        return None;
    }
    let mut packet = s.packets[n].clone();
    let mut what = format!("{name} paket {n} OBU {k}:");
    for _ in 0..1 + rng.below(3) / 2 {
        let e = elements[rng.below(elements.len())];
        let bit = e.pos + rng.below(e.bits);
        packet[offsets[k] + bit / 8] ^= 0x80 >> (bit % 8);
        what.push_str(&format!(" {}{:?} bit {bit}", e.name, e.index));
    }
    let end = (n + 1 + rng.below(4)).min(s.packets.len());
    let mut packets = s.packets[..end].to_vec();
    packets[n] = packet;
    Some(Mutant { what, packets })
}

// ---------------------------------------------------------------------------
// Egna OBU:er
// ---------------------------------------------------------------------------

/// Skriver bitar, mest betydande först.
#[derive(Default)]
struct BitWriter {
    bytes: Vec<u8>,
    bits: usize,
}

impl BitWriter {
    fn bit(&mut self, bit: bool) {
        if self.bits % 8 == 0 {
            self.bytes.push(0);
        }
        if bit {
            *self.bytes.last_mut().unwrap() |= 0x80 >> (self.bits % 8);
        }
        self.bits += 1;
    }

    /// f(n)
    fn f(&mut self, n: u32, value: impl Tal) {
        let value = value.tal();
        assert!(n == 64 || (0..1i64 << n).contains(&value), "{value} ryms inte i {n} bitar");
        for i in (0..n).rev() {
            self.bit((value >> i) & 1 != 0);
        }
    }

    /// uvlc()
    fn uvlc(&mut self, value: u32) {
        let coded = u64::from(value) + 1;
        let n = 64 - coded.leading_zeros();
        self.f(n - 1, 0u32);
        for i in (0..n).rev() {
            self.bit((coded >> i) & 1 != 0);
        }
    }

    /// Bitarna `from..to` ur `data`.
    fn copy(&mut self, data: &[u8], from: usize, to: usize) {
        for bit in from..to {
            self.bit(data[bit / 8] & (0x80 >> (bit % 8)) != 0);
        }
    }

    fn align(&mut self) {
        while self.bits % 8 != 0 {
            self.bit(false);
        }
    }

    /// trailing_bits(): en etta och nollor till nästa hela byte.
    fn trailing(mut self) -> Vec<u8> {
        self.bit(true);
        self.align();
        self.bytes
    }
}

fn leb128(mut value: usize) -> Vec<u8> {
    let mut out = Vec::new();
    loop {
        let byte = (value & 0x7f) as u8;
        value >>= 7;
        out.push(byte | if value != 0 { 0x80 } else { 0 });
        if value == 0 {
            return out;
        }
    }
}

/// En OBU med storleksfält. `layer` är temporal_id och spatial_id i en förlängning.
fn make_obu(obu_type: u8, layer: Option<(u8, u8)>, payload: &[u8]) -> Vec<u8> {
    let mut out = vec![(obu_type << 3) | (u8::from(layer.is_some()) << 2) | 2];
    if let Some((temporal_id, spatial_id)) = layer {
        out.push((temporal_id << 5) | (spatial_id << 3));
    }
    out.extend(leb128(payload.len()));
    out.extend_from_slice(payload);
    out
}

/// 5.5: nyttolasten i en sekvenshuvud-OBU med de här värdena.
fn write_sequence_header(s: &SequenceHeader) -> Vec<u8> {
    let mut w = BitWriter::default();
    w.f(3, s.seq_profile);
    w.f(1, s.still_picture);
    w.f(1, s.reduced_still_picture_header);
    if s.reduced_still_picture_header {
        w.f(5, s.seq_level_idx[0]);
    } else {
        w.f(1, s.timing_info_present_flag);
        if s.timing_info_present_flag {
            w.f(32, s.num_units_in_display_tick);
            w.f(32, s.time_scale);
            w.f(1, s.equal_picture_interval);
            if s.equal_picture_interval {
                w.uvlc(s.num_ticks_per_picture_minus_1);
            }
            w.f(1, s.decoder_model_info_present_flag);
            if s.decoder_model_info_present_flag {
                w.f(5, s.buffer_delay_length_minus_1);
                w.f(32, s.num_units_in_decoding_tick);
                w.f(5, s.buffer_removal_time_length_minus_1);
                w.f(5, s.frame_presentation_time_length_minus_1);
            }
        }
        w.f(1, s.initial_display_delay_present_flag);
        w.f(5, s.operating_points_cnt_minus_1);
        for i in 0..=usize::from(s.operating_points_cnt_minus_1) {
            w.f(12, s.operating_point_idc[i]);
            w.f(5, s.seq_level_idx[i]);
            if s.seq_level_idx[i] > 7 {
                w.f(1, s.seq_tier[i]);
            }
            if s.decoder_model_info_present_flag {
                w.f(1, s.decoder_model_present_for_this_op[i]);
                if s.decoder_model_present_for_this_op[i] {
                    let n = u32::from(s.buffer_delay_length_minus_1) + 1;
                    w.f(n, s.decoder_buffer_delay[i]);
                    w.f(n, s.encoder_buffer_delay[i]);
                    w.f(1, s.low_delay_mode_flag[i]);
                }
            }
            if s.initial_display_delay_present_flag {
                w.f(1, s.initial_display_delay_present_for_this_op[i]);
                if s.initial_display_delay_present_for_this_op[i] {
                    w.f(4, s.initial_display_delay_minus_1[i]);
                }
            }
        }
    }
    w.f(4, s.frame_width_bits_minus_1);
    w.f(4, s.frame_height_bits_minus_1);
    w.f(u32::from(s.frame_width_bits_minus_1) + 1, s.max_frame_width_minus_1);
    w.f(u32::from(s.frame_height_bits_minus_1) + 1, s.max_frame_height_minus_1);
    if !s.reduced_still_picture_header {
        w.f(1, s.frame_id_numbers_present_flag);
    }
    if s.frame_id_numbers_present_flag {
        w.f(4, s.delta_frame_id_length_minus_2);
        w.f(3, s.additional_frame_id_length_minus_1);
    }
    w.f(1, s.use_128x128_superblock);
    w.f(1, s.enable_filter_intra);
    w.f(1, s.enable_intra_edge_filter);
    if !s.reduced_still_picture_header {
        w.f(1, s.enable_interintra_compound);
        w.f(1, s.enable_masked_compound);
        w.f(1, s.enable_warped_motion);
        w.f(1, s.enable_dual_filter);
        w.f(1, s.enable_order_hint);
        if s.enable_order_hint {
            w.f(1, s.enable_jnt_comp);
            w.f(1, s.enable_ref_frame_mvs);
        }
        w.f(1, s.seq_choose_screen_content_tools);
        if !s.seq_choose_screen_content_tools {
            w.f(1, s.seq_force_screen_content_tools);
        }
        if s.seq_force_screen_content_tools > 0 {
            w.f(1, s.seq_choose_integer_mv);
            if !s.seq_choose_integer_mv {
                w.f(1, s.seq_force_integer_mv);
            }
        }
        if s.enable_order_hint {
            w.f(3, s.order_hint_bits_minus_1);
        }
    }
    w.f(1, s.enable_superres);
    w.f(1, s.enable_cdef);
    w.f(1, s.enable_restoration);
    // color_config()
    w.f(1, s.high_bitdepth);
    if s.seq_profile == 2 && s.high_bitdepth {
        w.f(1, s.twelve_bit);
    }
    if s.seq_profile != 1 {
        w.f(1, s.mono_chrome);
    }
    w.f(1, s.color_description_present_flag);
    if s.color_description_present_flag {
        w.f(8, s.color_primaries);
        w.f(8, s.transfer_characteristics);
        w.f(8, s.matrix_coefficients);
    }
    if s.mono_chrome {
        w.f(1, s.color_range);
    } else {
        if !(s.color_primaries == CP_BT_709 && s.transfer_characteristics == TC_SRGB && s.matrix_coefficients == MC_IDENTITY) {
            w.f(1, s.color_range);
            if s.seq_profile == 2 && s.bit_depth == 12 {
                w.f(1, s.subsampling_x);
                if s.subsampling_x != 0 {
                    w.f(1, s.subsampling_y);
                }
            }
            if s.subsampling_x != 0 && s.subsampling_y != 0 {
                w.f(2, s.chroma_sample_position);
            }
        }
        w.f(1, s.separate_uv_delta_q);
    }
    w.f(1, s.film_grain_params_present);
    w.trailing()
}

/// Ett sekvenshuvud med slumpade värden som standarden tillåter. Utgår från
/// ett riktigt, så att varje fält har ett värde.
fn random_sequence_header(base: &SequenceHeader, rng: &mut Rng) -> SequenceHeader {
    let mut s = base.clone();
    let mut bits = |n: u32| (rng.next() >> (64 - n.max(1))) as u32 * u32::from(n > 0);
    let coin = |bits: &mut dyn FnMut(u32) -> u32| bits(1) != 0;
    s.seq_profile = bits(2).min(2) as u8;
    s.still_picture = coin(&mut bits);
    s.reduced_still_picture_header = s.still_picture && coin(&mut bits);
    // Allt som beror på valen nollställs till det tolken har när inget läses.
    s.timing_info_present_flag = false;
    s.num_units_in_display_tick = 0;
    s.time_scale = 0;
    s.equal_picture_interval = false;
    s.num_ticks_per_picture_minus_1 = 0;
    s.decoder_model_info_present_flag = false;
    s.buffer_delay_length_minus_1 = 0;
    s.num_units_in_decoding_tick = 0;
    s.buffer_removal_time_length_minus_1 = 0;
    s.frame_presentation_time_length_minus_1 = 0;
    s.initial_display_delay_present_flag = false;
    s.operating_points_cnt_minus_1 = 0;
    s.operating_point_idc = [0; 32];
    s.seq_level_idx = [0; 32];
    s.seq_tier = [0; 32];
    s.decoder_model_present_for_this_op = [false; 32];
    s.decoder_buffer_delay = [0; 32];
    s.encoder_buffer_delay = [0; 32];
    s.low_delay_mode_flag = [false; 32];
    s.initial_display_delay_present_for_this_op = [false; 32];
    s.initial_display_delay_minus_1 = [9; 32];
    if s.reduced_still_picture_header {
        s.seq_level_idx[0] = bits(5) as u8;
    } else {
        s.timing_info_present_flag = coin(&mut bits);
        if s.timing_info_present_flag {
            s.num_units_in_display_tick = bits(32).max(1);
            s.time_scale = bits(32).max(1);
            s.equal_picture_interval = coin(&mut bits);
            if s.equal_picture_interval {
                let size = bits(5);
                s.num_ticks_per_picture_minus_1 = bits(size).min(u32::MAX - 1);
            }
            s.decoder_model_info_present_flag = coin(&mut bits);
            if s.decoder_model_info_present_flag {
                s.buffer_delay_length_minus_1 = bits(5) as u8;
                s.num_units_in_decoding_tick = bits(32).max(1);
                s.buffer_removal_time_length_minus_1 = bits(5) as u8;
                s.frame_presentation_time_length_minus_1 = bits(5) as u8;
            }
        }
        s.initial_display_delay_present_flag = coin(&mut bits);
        s.operating_points_cnt_minus_1 = if coin(&mut bits) { bits(5) as u8 } else { 0 };
        for i in 0..=usize::from(s.operating_points_cnt_minus_1) {
            s.operating_point_idc[i] = bits(12) as u16;
            s.seq_level_idx[i] = bits(5) as u8;
            if s.seq_level_idx[i] > 7 {
                s.seq_tier[i] = bits(1) as u8;
            }
            if s.decoder_model_info_present_flag {
                s.decoder_model_present_for_this_op[i] = coin(&mut bits);
                if s.decoder_model_present_for_this_op[i] {
                    let n = u32::from(s.buffer_delay_length_minus_1) + 1;
                    s.decoder_buffer_delay[i] = bits(n);
                    s.encoder_buffer_delay[i] = bits(n);
                    s.low_delay_mode_flag[i] = coin(&mut bits);
                }
            }
            if s.initial_display_delay_present_flag {
                s.initial_display_delay_present_for_this_op[i] = coin(&mut bits);
                if s.initial_display_delay_present_for_this_op[i] {
                    s.initial_display_delay_minus_1[i] = bits(4) as u8;
                }
            }
        }
    }
    s.operating_point = 0;
    s.operating_point_idc_selected = s.operating_point_idc[0];
    s.frame_width_bits_minus_1 = bits(4) as u8;
    s.frame_height_bits_minus_1 = bits(4) as u8;
    s.max_frame_width_minus_1 = bits(u32::from(s.frame_width_bits_minus_1) + 1);
    s.max_frame_height_minus_1 = bits(u32::from(s.frame_height_bits_minus_1) + 1);
    s.frame_id_numbers_present_flag = !s.reduced_still_picture_header && coin(&mut bits);
    s.delta_frame_id_length_minus_2 = 0;
    s.additional_frame_id_length_minus_1 = 0;
    if s.frame_id_numbers_present_flag {
        s.additional_frame_id_length_minus_1 = bits(3) as u8;
        // idLen får vara högst 16.
        s.delta_frame_id_length_minus_2 = (bits(4) as u8).min(13 - s.additional_frame_id_length_minus_1);
    }
    s.use_128x128_superblock = coin(&mut bits);
    s.enable_filter_intra = coin(&mut bits);
    s.enable_intra_edge_filter = coin(&mut bits);
    s.enable_interintra_compound = false;
    s.enable_masked_compound = false;
    s.enable_warped_motion = false;
    s.enable_dual_filter = false;
    s.enable_order_hint = false;
    s.enable_jnt_comp = false;
    s.enable_ref_frame_mvs = false;
    s.seq_choose_screen_content_tools = false;
    s.seq_force_screen_content_tools = SELECT_SCREEN_CONTENT_TOOLS as u8;
    s.seq_choose_integer_mv = false;
    s.seq_force_integer_mv = SELECT_INTEGER_MV as u8;
    s.order_hint_bits_minus_1 = 0;
    s.order_hint_bits = 0;
    if !s.reduced_still_picture_header {
        s.enable_interintra_compound = coin(&mut bits);
        s.enable_masked_compound = coin(&mut bits);
        s.enable_warped_motion = coin(&mut bits);
        s.enable_dual_filter = coin(&mut bits);
        s.enable_order_hint = coin(&mut bits);
        if s.enable_order_hint {
            s.enable_jnt_comp = coin(&mut bits);
            s.enable_ref_frame_mvs = coin(&mut bits);
        }
        s.seq_choose_screen_content_tools = coin(&mut bits);
        if !s.seq_choose_screen_content_tools {
            s.seq_force_screen_content_tools = bits(1) as u8;
        }
        if s.seq_force_screen_content_tools > 0 {
            s.seq_choose_integer_mv = coin(&mut bits);
            if !s.seq_choose_integer_mv {
                s.seq_force_integer_mv = bits(1) as u8;
            }
        }
        if s.enable_order_hint {
            s.order_hint_bits_minus_1 = bits(3) as u8;
            s.order_hint_bits = s.order_hint_bits_minus_1 + 1;
        }
    }
    s.enable_superres = coin(&mut bits);
    s.enable_cdef = coin(&mut bits);
    s.enable_restoration = coin(&mut bits);
    s.high_bitdepth = coin(&mut bits);
    s.twelve_bit = s.seq_profile == 2 && s.high_bitdepth && coin(&mut bits);
    s.bit_depth = if s.twelve_bit { 12 } else if s.high_bitdepth { 10 } else { 8 };
    s.mono_chrome = s.seq_profile != 1 && coin(&mut bits);
    s.num_planes = if s.mono_chrome { 1 } else { 3 };
    s.color_description_present_flag = coin(&mut bits);
    (s.color_primaries, s.transfer_characteristics, s.matrix_coefficients) = (CP_UNSPECIFIED, TC_UNSPECIFIED, MC_UNSPECIFIED);
    if s.color_description_present_flag {
        // Var fjärde gång sRGB, som har en egen gren.
        if bits(2) == 0 && s.seq_profile == 1 {
            (s.color_primaries, s.transfer_characteristics, s.matrix_coefficients) = (CP_BT_709, TC_SRGB, MC_IDENTITY);
        } else {
            s.color_primaries = bits(8) as u8;
            s.transfer_characteristics = bits(8) as u8;
            s.matrix_coefficients = bits(8) as u8;
        }
    }
    s.chroma_sample_position = CSP_UNKNOWN;
    s.separate_uv_delta_q = false;
    if s.mono_chrome {
        s.color_range = coin(&mut bits);
        (s.subsampling_x, s.subsampling_y) = (1, 1);
    } else {
        if s.color_primaries == CP_BT_709 && s.transfer_characteristics == TC_SRGB && s.matrix_coefficients == MC_IDENTITY {
            s.color_range = true;
            (s.subsampling_x, s.subsampling_y) = (0, 0);
        } else {
            s.color_range = coin(&mut bits);
            (s.subsampling_x, s.subsampling_y) = match (s.seq_profile, s.bit_depth) {
                (0, _) => (1, 1),
                (1, _) => (0, 0),
                (_, 12) => [(0, 0), (1, 0), (1, 1)][bits(2).min(2) as usize],
                _ => (1, 0),
            };
            if s.subsampling_x != 0 && s.subsampling_y != 0 {
                s.chroma_sample_position = bits(2).min(2) as u8;
            }
        }
        s.separate_uv_delta_q = coin(&mut bits);
    }
    // Med MC_IDENTITY ska färgplanen vara lika stora som ljusplanet.
    if s.matrix_coefficients == MC_IDENTITY && (s.subsampling_x != 0 || s.subsampling_y != 0) {
        s.matrix_coefficients = MC_UNSPECIFIED;
    }
    s.film_grain_params_present = coin(&mut bits);
    s
}

#[test]
fn slumpade_sekvenshuvuden_las_som_de_skrevs_och_som_ffmpeg_laser_dem() {
    let base = stream("aom-rt");
    let Some(Obu::SequenceHeader(first, true)) = Parser::new().obu_whole(obu::split(&base.packets[0]).nth(1).unwrap()).ok() else { panic!("sekvenshuvudet") };
    let mut rng = Rng(77);
    let headers: Vec<SequenceHeader> = (0..400).map(|_| random_sequence_header(&first, &mut rng)).collect();
    // Varje huvud i ett eget paket efter ett riktigt första paket.
    let mut packets = vec![base.packets[0].clone()];
    for s in &headers {
        let mut packet = make_obu(OBU_TEMPORAL_DELIMITER, None, &[]);
        packet.extend(make_obu(OBU_SEQUENCE_HEADER, None, &write_sequence_header(s)));
        packets.push(packet);
    }
    let traced = trace(&ivf_file(&packets));
    assert_eq!(traced.len(), packets.len());
    let mut parser = Parser::new();
    let mut seen = Seen::default();
    let mut problems = Vec::new();
    let mut refused = BTreeMap::new();
    for (n, s) in headers.iter().enumerate() {
        let unit = obu::split(&packets[n + 1]).nth(1).unwrap();
        let obu = parser.obu_whole(unit).unwrap_or_else(|error| panic!("huvud {n}: {error}\n{s:?}"));
        let Obu::SequenceHeader(read, _) = &obu else { panic!("huvud {n} blev {obu:?}") };
        assert_eq!(**read, *s, "huvud {n}");
        match &traced[n + 1].error {
            None => compare_obu(&format!("huvud {n}"), unit, &obu, None, &traced[n + 1].obus[1], &mut seen, &mut problems),
            Some(error) => *refused.entry(error.chars().map(|c| if c.is_ascii_digit() { '#' } else { c }).collect::<String>()).or_insert(0) += 1,
        }
    }
    assert!(problems.is_empty(), "{} fel, de första:\n{}", problems.len(), problems[..problems.len().min(40)].join("\n"));
    assert!(refused.is_empty(), "FFmpeg tog inte emot: {refused:?}");
    // Det som bara slumpade huvuden når.
    for name in ["operating_points_cnt_minus_1", "operating_point_idc", "seq_tier", "decoder_model_present_for_this_op", "initial_display_delay_minus_1", "low_delay_mode_flag", "num_ticks_per_picture_minus_1", "seq_force_screen_content_tools", "seq_force_integer_mv", "additional_frame_id_length_minus_1"] {
        assert!(seen.set(name), "{name} blev aldrig annat än noll");
    }
}

fn find<'a>(elements: &'a [Element], name: &str, index: &[usize]) -> Option<&'a Element> {
    elements.iter().find(|e| e.name == name && e.index == index)
}

/// Bygger om en OBU med bildhuvud: `rewrite` får originalets bitar och
/// utskriften och skriver det nya huvudet. Rutorna följer med oförändrade.
fn rebuild_frame(unit: &[u8], t: &TraceObu, rewrite: impl FnOnce(&mut BitWriter, &[u8], &[Element], usize)) -> Vec<u8> {
    let hdr = obu::obu_header(unit).unwrap();
    let elements = t.part("Frame Header").expect("ett bildhuvud");
    // Huvudet slutar före bitarna som fyller ut till hel byte.
    let filler = ["zero_bit", "trailing_one_bit", "trailing_zero_bit"];
    let end = elements.iter().filter(|e| !filler.contains(&e.name.as_str())).map(Element::end).max().unwrap();
    let mut w = BitWriter::default();
    rewrite(&mut w, unit, elements, end);
    let payload = if i16::from(hdr.obu_type) == i16::from(OBU_FRAME) {
        w.align();
        let mut payload = w.bytes;
        payload.extend_from_slice(&unit[end.div_ceil(8)..]);
        payload
    } else {
        w.trailing()
    };
    make_obu(hdr.obu_type, hdr.obu_extension_flag.then_some((hdr.temporal_id, hdr.spatial_id)), &payload)
}

/// En kontrollsumma per bild som avkodaren ger.
fn decoded(decoder: &str, packets: &[Vec<u8>]) -> Vec<String> {
    let args = strings(&["-hide_banner", "-loglevel", "error", "-threads", "1", "-c:v", decoder, "-f", "ivf", "-i", "-", "-f", "framemd5", "-"]);
    let (_, out, _) = run_any("ffmpeg", &args, &ivf_file(packets));
    String::from_utf8_lossy(&out).lines().filter(|line| !line.starts_with('#')).filter_map(|line| line.rsplit(',').next()).map(|sum| sum.trim().to_string()).collect()
}

/// 7.8 mot avkodare: samma ström skrivs två gånger, en gång med
/// frame_refs_short_signaling (då räknar avkodaren ut referenserna) och en
/// gång med referenserna vi räknade ut utskrivna. Väljer avkodaren som vi
/// blir bilderna lika. Bilderna blir skräp när kodaren hade valt annorlunda,
/// men samma skräp.
fn short_signaling_pair(s: &Stream, rng: &mut Option<Rng>) -> (Vec<Vec<u8>>, Vec<Vec<u8>>, usize) {
    let mut parser = Parser::new();
    let (mut short_packets, mut explicit_packets, mut rewritten) = (Vec::new(), Vec::new(), 0);
    'stream: for (packet, traced) in s.packets.iter().zip(&s.trace) {
        let (mut short_packet, mut explicit_packet) = (Vec::new(), Vec::new());
        for (unit, t) in obu::split(packet).zip(&traced.obus) {
            let elements = t.part("Frame Header").unwrap_or(&[]);
            let flag = find(elements, "frame_refs_short_signaling", &[]).filter(|_| find(elements, "delta_frame_id_minus1", &[0]).is_none());
            let Some(flag) = flag else {
                if parser.obu_whole(unit).is_err() {
                    break 'stream;
                }
                short_packet.extend_from_slice(unit);
                explicit_packet.extend_from_slice(unit);
                continue;
            };
            let payload = obu::obu_header(unit).unwrap().header_len * 8;
            let (last, gold) = match rng {
                Some(rng) => (rng.below(8), rng.below(8)),
                None => (find(elements, "ref_frame_idx", &[0]).unwrap().value as usize, find(elements, "ref_frame_idx", &[3]).unwrap().value as usize),
            };
            let short = rebuild_frame(unit, t, |w, unit, _, end| {
                w.copy(unit, payload, flag.pos);
                w.f(1, true);
                w.f(3, last);
                w.f(3, gold);
                w.copy(unit, flag.pos + 1 + 3 * REFS_PER_FRAME, end);
            });
            let Ok(Obu::Frame(h, _) | Obu::FrameHeader(h)) = parser.obu_whole(&short) else { break 'stream };
            assert!(h.frame_refs_short_signaling && h.last_frame_idx == last && h.gold_frame_idx == gold);
            let explicit = rebuild_frame(unit, t, |w, unit, _, end| {
                w.copy(unit, payload, flag.pos);
                w.f(1, false);
                for idx in h.ref_frame_idx {
                    w.f(3, idx);
                }
                w.copy(unit, flag.pos + 1 + 3 * REFS_PER_FRAME, end);
            });
            short_packet.extend(short);
            explicit_packet.extend(explicit);
            rewritten += 1;
        }
        short_packets.push(short_packet);
        explicit_packets.push(explicit_packet);
    }
    (short_packets, explicit_packets, rewritten)
}


// ---------------------------------------------------------------------------
// Det som inte står i facit: referensplatserna och det som räknas ur dem
// ---------------------------------------------------------------------------

/// 7.10.2 (get_relative_dist), skriven för sig här.
fn relative_dist(s: &SequenceHeader, a: i32, b: i32) -> i32 {
    if !s.enable_order_hint {
        return 0;
    }
    let m = 1 << (s.order_hint_bits - 1);
    let diff = a - b;
    (diff & (m - 1)) - (diff & m)
}

/// 5.9.22: SkipModeFrame ur referensernas ordningstal, eller inget när
/// skipModeAllowed är 0.
fn skip_mode_frames(h: &FrameHeader, hints: &[i32; REFS_PER_FRAME]) -> Option<[i8; 2]> {
    let s = &h.seq;
    if h.frame_is_intra || !h.reference_select || !s.enable_order_hint {
        return None;
    }
    let (mut forward, mut backward): (Option<(usize, i32)>, Option<(usize, i32)>) = (None, None);
    for (i, &hint) in hints.iter().enumerate() {
        let dist = relative_dist(s, hint, h.order_hint);
        if dist < 0 && forward.is_none_or(|(_, best)| relative_dist(s, hint, best) > 0) {
            forward = Some((i, hint));
        } else if dist > 0 && backward.is_none_or(|(_, best)| relative_dist(s, hint, best) < 0) {
            backward = Some((i, hint));
        }
    }
    let (first, first_hint) = forward?;
    let second = match backward {
        Some((second, _)) => second,
        None => {
            let mut second: Option<(usize, i32)> = None;
            for (i, &hint) in hints.iter().enumerate() {
                if relative_dist(s, hint, first_hint) < 0 && second.is_none_or(|(_, best)| relative_dist(s, hint, best) > 0) {
                    second = Some((i, hint));
                }
            }
            second?.0
        }
    };
    Some([LAST_FRAME + first.min(second) as i8, LAST_FRAME + first.max(second) as i8])
}

/// 7.20 efter varje bild och det huvudet hämtar ur platserna (7.21, 5.9.2,
/// load_previous), räknat för sig ur bildhuvudena i den ordning de kom.
fn check_reference_state(name: &str, s: &Stream) {
    // Bilden på varje plats, och om den har visats som key frame med
    // show_existing_frame.
    let mut slots: [Option<(Arc<FrameHeader>, bool)>; NUM_REF_FRAMES] = Default::default();
    let identity = [0, 0, 1 << WARPEDMODEL_PREC_BITS, 0, 0, 1 << WARPEDMODEL_PREC_BITS];
    for (n, h) in s.headers.iter().enumerate() {
        let what = format!("{name} bild {n}");
        // 5.9.2: en key frame som visas gör först alla platser ogiltiga.
        if h.frame_type == KEY_FRAME && h.show_frame && !h.show_existing_frame {
            slots = Default::default();
        }
        // Ögonblicksbilden i huvudet är platserna före bildens egen uppdatering.
        for (i, slot) in slots.iter().enumerate() {
            let r = &h.refs[i];
            assert_eq!(r.ref_valid, slot.is_some(), "{what}: plats {i}");
            let Some((f, shown)) = slot else { continue };
            assert_eq!(
                (r.ref_frame_id, r.ref_upscaled_width, r.ref_frame_width, r.ref_frame_height, r.ref_render_width, r.ref_render_height, r.ref_mi_cols, r.ref_mi_rows),
                (f.current_frame_id, f.upscaled_width, f.frame_width, f.frame_height, f.render_width, f.render_height, f.mi_cols, f.mi_rows),
                "{what}: plats {i}, storlek"
            );
            assert_eq!(
                (r.ref_frame_type, r.ref_order_hint, r.ref_bit_depth, r.ref_subsampling_x, r.ref_subsampling_y, r.mono_chrome, r.seq_profile, r.showable_frame),
                (f.frame_type, f.order_hint, f.seq.bit_depth, f.seq.subsampling_x, f.seq.subsampling_y, f.seq.mono_chrome, f.seq.seq_profile, f.showable_frame && !shown),
                "{what}: plats {i}, sort"
            );
            assert_eq!(
                (r.saved_order_hints, r.saved_gm_params[1..].to_vec(), r.loop_filter_ref_deltas, r.loop_filter_mode_deltas, r.feature_enabled, r.feature_data),
                (f.order_hints, f.gm_params[1..].to_vec(), f.loop_filter_ref_deltas, f.loop_filter_mode_deltas, f.feature_enabled, f.feature_data),
                "{what}: plats {i}, sparat"
            );
            if f.seq.film_grain_params_present {
                assert_eq!(r.film_grain_params, f.film_grain_params, "{what}: plats {i}, filmkorn");
            }
        }
        if h.show_existing_frame {
            let (f, shown) = slots[h.frame_to_show_map_idx].clone().unwrap_or_else(|| panic!("{what}: platsen som visas är tom"));
            assert!(f.showable_frame && !shown && h.show_frame, "{what}");
            assert_eq!((h.frame_type, h.upscaled_width, h.frame_width, h.frame_height, h.render_width, h.render_height, h.order_hint), (f.frame_type, f.upscaled_width, f.frame_width, f.frame_height, f.render_width, f.render_height, f.order_hint), "{what}");
            if h.seq.film_grain_params_present {
                assert_eq!(h.film_grain_params, f.film_grain_params, "{what}: filmkorn");
            }
            assert_eq!(h.refresh_frame_flags, if f.frame_type == KEY_FRAME { 0xff } else { 0 }, "{what}");
            if f.frame_type == KEY_FRAME {
                slots = std::array::from_fn(|_| Some((f.clone(), true)));
            }
            continue;
        }
        let prev = (h.primary_ref_frame != PRIMARY_REF_NONE).then(|| slots[h.ref_frame_idx[h.primary_ref_frame]].clone().unwrap_or_else(|| panic!("{what}: primary_ref_frame pekar på en tom plats")).0);
        assert!(prev.is_none() || !(h.frame_is_intra || h.error_resilient_mode), "{what}: primary_ref_frame");
        let gm = prev.as_ref().map_or([identity; NUM_REF_FRAMES], |f| f.gm_params);
        assert_eq!(h.prev_gm_params[1..], gm[1..], "{what}: PrevGmParams");
        if !h.loop_filter_delta_update {
            let deltas = match &prev {
                Some(f) if !(h.coded_lossless || h.allow_intrabc) => (f.loop_filter_ref_deltas, f.loop_filter_mode_deltas),
                _ => ([1, 0, 0, 0, -1, 0, -1, -1], [0, 0]),
            };
            assert_eq!((h.loop_filter_ref_deltas, h.loop_filter_mode_deltas), deltas, "{what}: loop filter-deltan");
        }
        if !h.segmentation_enabled {
            assert_eq!((h.feature_enabled, h.feature_data), ([[false; 8]; 8], [[0; 8]; 8]), "{what}: segmentering av");
        } else if !h.segmentation_update_data {
            let f = prev.as_ref().unwrap_or_else(|| panic!("{what}: segmentering utan föregångare"));
            assert_eq!((h.feature_enabled, h.feature_data), (f.feature_enabled, f.feature_data), "{what}: segmentering från föregångaren");
        }
        if !h.frame_is_intra {
            let hints: [i32; REFS_PER_FRAME] = std::array::from_fn(|i| slots[h.ref_frame_idx[i]].as_ref().unwrap_or_else(|| panic!("{what}: referens {i} är tom")).0.order_hint);
            for (i, &hint) in hints.iter().enumerate() {
                assert_eq!(h.order_hints[i + 1], hint, "{what}: OrderHints[{}]", i + 1);
                assert_eq!(h.ref_frame_sign_bias[i + 1], relative_dist(&h.seq, hint, h.order_hint) > 0, "{what}: RefFrameSignBias[{}]", i + 1);
            }
            let skip = skip_mode_frames(h, &hints);
            assert_eq!(h.skip_mode_allowed, skip.is_some(), "{what}: skipModeAllowed");
            if let Some(skip) = skip {
                assert_eq!(h.skip_mode_frame, skip, "{what}: SkipModeFrame");
            }
        }
        assert!(h.skip_mode_allowed || !h.skip_mode_present, "{what}");
        for (i, slot) in slots.iter_mut().enumerate() {
            if (h.refresh_frame_flags >> i) & 1 != 0 {
                *slot = Some((h.clone(), false));
            }
        }
    }
}

#[test]
fn referensplatserna_ar_de_som_bilderna_fore_lamnade() {
    for case in CASES {
        check_reference_state(case.name, &stream(case.name));
    }
}

/// Bildhuvudena och rutornas byte i den ordning de kom.
#[derive(Default, PartialEq)]
struct Parsed {
    headers: Vec<Arc<FrameHeader>>,
    tiles: Vec<Vec<u8>>,
    ignored: usize,
}

impl Parsed {
    fn add(&mut self, obu: &Obu) {
        match obu {
            Obu::FrameHeader(h) => self.headers.push(h.clone()),
            Obu::Frame(h, tg) => {
                self.headers.push(h.clone());
                self.tiles.extend(tg.tiles.iter().map(|tile| tile.to_vec()));
            }
            Obu::TileGroup(tg) => self.tiles.extend(tg.tiles.iter().map(|tile| tile.to_vec())),
            Obu::Ignored => self.ignored += 1,
            _ => {}
        }
    }
}

/// Läser paketen. Allt ska gå att läsa.
fn feed(parser: &mut Parser, packets: &[Vec<u8>]) -> Parsed {
    let mut parsed = Parsed::default();
    for (n, packet) in packets.iter().enumerate() {
        let mut units = obu::split(packet);
        for (k, unit) in units.by_ref().enumerate() {
            parsed.add(&parser.obu_whole(unit).unwrap_or_else(|error| panic!("paket {n} OBU {k}: {error}")));
        }
        assert!(units.remainder().is_empty(), "paket {n}: skräp efter sista OBU:n");
    }
    parsed
}

/// OBU:erna i ett paket, var för sig.
fn units(s: &Stream, n: usize) -> Vec<Vec<u8>> {
    obu::split(&s.packets[n]).map(<[u8]>::to_vec).collect()
}

/// Jämför en egen ström med FFmpegs utskrift. Inget får skilja.
fn agrees_with_ffmpeg(name: &str, packets: &[Vec<u8>]) -> Seen {
    let c = compare_stream(name, packets, &trace(&ivf_file(packets)));
    assert!(c.problems.is_empty() && c.parted.is_none(), "{name}: {:?}\n{}", c.parted, c.problems[..c.problems.len().min(20)].join("\n"));
    c.seen
}

#[test]
fn vanda_bitar_i_huvudena_lases_som_ffmpeg_laser_dem() {
    // Krav i standarden som vi håller på och FFmpeg inte ser efter.
    const STRICTER: &[&str] = &["context_update_tile_id", "film_grain_params_ref_idx", "frame_width_minus_1", "frame_height_minus_1", "idLen", "matrix_coefficients", "num_y_points", "num_cb_points", "num_cr_points", "point_y_value", "point_cb_value", "point_cr_value", "reduced_still_picture_header", "showable_frame", "show_existing_frame", "tg_start", "tg_end", "tile_start_and_end_present_flag"];
    // Det FFmpeg håller på och vi släpper igenom: det reserverade värdet 3 i
    // chroma_sample_position och de avslutande bitarna i metadata.
    const LENIENT: &[&str] = &["chroma_sample_position", "trailing_one_bit", "trailing_zero_bit"];
    const NAMES: &[&str] = &["aom-rt", "aom-tile-groups", "aom-superres", "aom-resize", "aom-12", "aom-error-resilient", "aom-grain5", "aom-timing", "aom-sframe", "aom-still", "aom-deltaq", "aom-qm", "rav1e-switch", "rav1e-hdr"];
    let streams: Vec<(&str, Arc<Stream>)> = NAMES.iter().map(|name| (*name, stream(name))).collect();
    let mut rng = Rng(0x1234_5678_9abc_def1);
    let mut mutants = Vec::new();
    while mutants.len() < 500 {
        let (name, s) = &streams[rng.below(streams.len())];
        mutants.extend(mutant(name, s, &mut rng));
    }
    // FFmpeg tar sina grunduppgifter ur första paketet, så det ska vara helt.
    let mut packets = vec![streams[0].1.packets[0].clone()];
    packets.extend(mutants.iter().flat_map(|m| m.packets.iter().cloned()));
    let traced = trace(&ivf_file(&packets));
    assert_eq!(traced.len(), packets.len());
    let (mut at, mut agreed, mut obus) = (1, 0, 0);
    let mut problems = Vec::new();
    for m in &mutants {
        let c = compare_stream(&m.what, &m.packets, &traced[at..at + m.packets.len()]);
        at += m.packets.len();
        obus += c.obus;
        problems.extend(c.problems);
        match c.parted {
            None | Some(Parted::Both) => agreed += 1,
            Some(Parted::Stricter(what, error)) => {
                let known = match error {
                    Error::Truncated | Error::MissingReference(_) | Error::ReferenceScale(_) | Error::ReferenceFormat(_) | Error::Unsupported(_) => true,
                    Error::Invalid(name) => STRICTER.contains(&name),
                    Error::NoSequenceHeader => false,
                };
                if !known {
                    problems.push(format!("{what}: vi gav upp ({error}) där FFmpeg läste"));
                }
            }
            Some(Parted::Lenient(what, error, differs)) => {
                // Det enda som får skilja i det FFmpeg hann skriva ut är just det värdet.
                let known = LENIENT.iter().any(|text| error.contains(text) && differs.as_ref().is_none_or(|differs| differs.contains(text)));
                if !known {
                    problems.push(format!("{what}: vi läste där FFmpeg gav upp ({error}) {differs:?}"));
                }
            }
        }
    }
    assert!(problems.is_empty(), "{} fel, de första:\n{}", problems.len(), problems[..problems.len().min(40)].join("\n"));
    assert!(agreed * 10 >= mutants.len() * 9 && obus > 2000, "{agreed} av {} lästes lika hela vägen, {obus} OBU:er", mutants.len());
}

// ---------------------------------------------------------------------------
// Trasiga strömmar
// ---------------------------------------------------------------------------

/// Det som kommer ut ur tolken håller sig inom gränserna, vad som än gick in.
fn check_bounds(obu: &Obu, unit: &[u8]) {
    let (h, tg) = match obu {
        Obu::Frame(h, tg) => (Some(h), Some(tg)),
        Obu::FrameHeader(h) => (Some(h), None),
        Obu::TileGroup(tg) => (None, Some(tg)),
        _ => (None, None),
    };
    if let Some(h) = h {
        assert!((1..=MAX_WIDTH).contains(&h.upscaled_width) && (1..=MAX_HEIGHT).contains(&h.frame_height) && (1..=h.upscaled_width).contains(&h.frame_width));
        if !h.show_existing_frame {
            assert!((1..=MAX_TILE_COLS).contains(&h.tile_cols) && (1..=MAX_TILE_ROWS).contains(&h.tile_rows));
            assert!(h.mi_col_starts[h.tile_cols] == h.mi_cols && h.mi_row_starts[h.tile_rows] == h.mi_rows);
            assert!(h.mi_col_starts[..=h.tile_cols].windows(2).all(|w| w[0] < w[1]) && h.mi_row_starts[..=h.tile_rows].windows(2).all(|w| w[0] < w[1]));
            assert!(h.ref_frame_idx.iter().all(|idx| *idx < NUM_REF_FRAMES) && h.tile_size_bytes <= 4 && (h.num_tiles() == 1 || h.tile_size_bytes >= 1));
        }
    }
    if let Some(tg) = tg {
        assert!(tg.tg_start <= tg.tg_end && tg.tiles.len() == tg.tg_end - tg.tg_start + 1);
        let whole = unit.as_ptr_range();
        assert!(tg.tiles.iter().all(|tile| !tile.is_empty() && whole.contains(&tile.as_ptr()) && tile.as_ptr_range().end <= whole.end));
    }
}

/// Läser en byteskiva på alla sätt som finns. Ger antalet OBU:er som gick att
/// läsa.
fn read_anything(data: &[u8]) -> usize {
    let mut parser = Parser::new();
    let mut read = 0;
    for unit in obu::split(data) {
        if let Ok(obu) = parser.obu_whole(unit) {
            check_bounds(&obu, unit);
            read += 1;
        }
    }
    // obu() tar själv reda på längden. Efter ett fel går det vidare med obu_length().
    let mut parser = Parser::new();
    let mut pos = 0;
    while pos < data.len() {
        let used = match parser.obu(&data[pos..]) {
            Ok((obu, used)) => {
                check_bounds(&obu, &data[pos..pos + used]);
                used
            }
            Err(_) => match obu::obu_length(&data[pos..]) {
                Ok(length) => length,
                Err(_) => break,
            },
        };
        assert!(used > 0 && used <= data.len() - pos);
        pos += used;
    }
    // Samma byte som bilaga B och som av1C.
    for temporal_unit in obu::annexb_units(data) {
        let mut parser = Parser::new();
        for unit in obu::annexb_obus(temporal_unit) {
            if let Ok(obu) = parser.obu_whole(unit) {
                check_bounds(&obu, unit);
            }
        }
    }
    if let Ok(record) = obu::av1c(data) {
        assert_eq!(record.config_obus.len() + 4, data.len());
    }
    read
}

/// Varje huvud avklippt efter varje antal byte, med en OBU-längd som stämmer
/// med det som finns kvar: det ska bli ett fel, inte en krasch och inte ett
/// huvud med påhittade värden.
#[test]
fn avklippta_huvuden_ger_fel() {
    let mut cuts = 0;
    for name in ["aom", "aom-tile-groups", "aom-error-resilient", "aom-grain1", "aom-timing", "aom-sframe", "aom-resize", "svt-hdr", "rav1e-switch", "ffmpeg-aom-tiles"] {
        let s = stream(name);
        let mut parser = Parser::new();
        for (packet, traced) in s.packets.iter().zip(&s.trace) {
            for (unit, t) in obu::split(packet).zip(&traced.obus) {
                let hdr = obu::obu_header(unit).unwrap();
                let payload = &unit[hdr.header_len..];
                // Så många byte av nyttolasten tar huvudet, enligt facit.
                let bits = t.parts.iter().filter(|(title, _)| title != "Tile Group").flat_map(|(_, elements)| elements).map(Element::end).max().unwrap_or(0);
                let end = bits.div_ceil(8).saturating_sub(hdr.header_len).min(payload.len());
                if hdr.obu_type != OBU_TEMPORAL_DELIMITER && hdr.obu_type != OBU_TILE_GROUP {
                    for len in 0..end {
                        let cut = make_obu(hdr.obu_type, None, &payload[..len]);
                        let result = parser.clone().obu_whole(&cut);
                        // I metadata ser vi inte efter de avslutande bitarna: där
                        // räcker det att alla värden finns.
                        let values_missing = hdr.obu_type != OBU_METADATA || len + 1 < end;
                        assert!(result.is_err() || !values_missing, "{name}: {len} byte av {end} gick att läsa som sort {}", hdr.obu_type);
                        cuts += 1;
                    }
                }
                parser.obu_whole(unit).unwrap();
            }
        }
    }
    assert!(cuts > 1500, "bara {cuts} avklippta huvuden");
}

#[test]
fn trasiga_strommar_ger_fel_men_aldrig_krasch() {
    const NAMES: &[&str] = &["aom", "aom-tile-groups", "aom-superres", "aom-resize", "aom-12", "aom-error-resilient", "aom-grain5", "aom-timing", "aom-sframe", "aom-still", "svt-hdr", "svt-sframe", "rav1e-switch", "ffmpeg-aom-tiles"];
    let streams: Vec<Vec<u8>> = NAMES.iter().map(|name| stream(name).packets.concat()).collect();
    let _turn = turn();
    let mut rng = Rng(99);
    let mut read = 0;
    for round in 0..4000 {
        let mut data = streams[rng.below(streams.len())].clone();
        let flip = |data: &mut [u8], bit: usize| data[bit / 8] ^= 0x80 >> (bit % 8);
        match round % 5 {
            // Avklippt.
            0 => data.truncate(rng.below(data.len())),
            // Bitar vända var som helst.
            1 => {
                for _ in 0..1 + rng.below(8) {
                    let bit = rng.below(data.len() * 8);
                    flip(&mut data, bit);
                }
            }
            // Bitar vända i början av en OBU, där huvudena står.
            2 => {
                let offsets = obu_offsets(&data);
                let at = offsets[rng.below(offsets.len())];
                for _ in 0..1 + rng.below(4) {
                    let bit = at * 8 + rng.below(8 * (data.len() - at).min(48));
                    flip(&mut data, bit);
                }
            }
            // En bit borta.
            3 => {
                let from = rng.below(data.len());
                data.drain(from..(from + 1 + rng.below(40)).min(data.len()));
            }
            // Skräp över en bit.
            _ => {
                let from = rng.below(data.len());
                let len = 1 + rng.below(16);
                for byte in data.iter_mut().skip(from).take(len) {
                    *byte = rng.next() as u8;
                }
            }
        }
        read += read_anything(&data);
    }
    assert!(read > 20_000, "bara {read} OBU:er gick att läsa");
}

// ---------------------------------------------------------------------------
// Strömmar som kodarna inte gör: byggda av riktiga, bit för bit
// ---------------------------------------------------------------------------

#[test]
fn kort_referenslista_ger_referenserna_som_avkodarna_valjer() {
    // Kodarens egen lista skriven kort: bilderna ska bli som förut.
    let s = stream("aom-kf");
    let (short, _, rewritten) = short_signaling_pair(&s, &mut None);
    assert!(rewritten >= 4 && short.len() == s.packets.len(), "{rewritten} huvuden, {} paket", short.len());
    let shown = s.headers.iter().filter(|h| h.show_frame).count();
    for decoder in ["libdav1d", "libaom-av1"] {
        let original = decoded(decoder, &s.packets);
        assert_eq!(original.len(), shown, "{decoder}");
        assert_eq!(decoded(decoder, &short), original, "{decoder}");
    }
    // Slumpade last_frame_idx och gold_frame_idx: bilderna blir skräp, men
    // samma skräp som när listan vi räknade ut står utskriven.
    for (name, seed) in [("aom-kf", 5), ("aom-screen", 7)] {
        let s = stream(name);
        let (short, explicit, _) = short_signaling_pair(&s, &mut Some(Rng(seed)));
        let (a, b) = (decoded("libdav1d", &short), decoded("libdav1d", &explicit));
        assert!(a.len() >= 4 && a == b, "{name}: dav1d gav {} och {} bilder", a.len(), b.len());
        // libaom håller dessutom på kravet att LAST och GOLDEN ligger bakåt i
        // tiden, och slutar där det bryts.
        let (a, b) = (decoded("libaom-av1", &short), decoded("libaom-av1", &explicit));
        assert!(!a.is_empty() && a.len() <= b.len() && a[..] == b[..a.len()], "{name}: libaom gav {} och {} bilder", a.len(), b.len());
        // Resten av varje huvud läser FFmpeg som vi.
        let seen = agrees_with_ffmpeg(name, &short);
        assert!(seen.set("frame_refs_short_signaling"));
    }
}

#[test]
fn dold_key_frame_som_visas_senare_fyller_alla_platser() {
    let s = stream("aom-kf");
    // Andra key frame i strömmen: den görs om till en dold bild som visas med
    // show_existing_frame direkt efter.
    let is_key = |t: &TraceObu| t.part("Frame Header").is_some_and(|e| find(e, "frame_type", &[]).is_some_and(|e| e.value == 0));
    let n = (1..s.packets.len()).find(|&n| s.trace[n].obus.iter().any(is_key)).expect("en key frame till");
    let mut parser = Parser::new();
    let before_packets = feed(&mut parser, &s.packets[..n]).headers.len();
    let before = parser.refs().clone();
    let slot = 6;
    let mut packet = Vec::new();
    for (unit, t) in obu::split(&s.packets[n]).zip(&s.trace[n].obus) {
        if !is_key(t) {
            parser.obu_whole(unit).unwrap();
            packet.extend_from_slice(unit);
            continue;
        }
        let seq = parser.sequence_header().unwrap().clone();
        assert!(!seq.decoder_model_info_present_flag && !seq.frame_id_numbers_present_flag && !seq.reduced_still_picture_header);
        let elements = t.part("Frame Header").unwrap();
        let payload = obu::obu_header(unit).unwrap().header_len * 8;
        let show = find(elements, "show_frame", &[]).unwrap();
        assert_eq!(show.value, 1);
        // refresh_frame_flags står precis före frame_size().
        let size = ["frame_width_minus_1", "use_superres", "render_and_frame_size_different"].iter().filter_map(|name| find(elements, name, &[])).map(|e| e.pos).min().unwrap();
        let hidden = rebuild_frame(unit, t, |w, unit, _, end| {
            w.copy(unit, payload, show.pos);
            w.f(1, false); // show_frame
            w.f(1, true); // showable_frame
            w.f(1, true); // error_resilient_mode, som en visad key frame har underförstått
            w.copy(unit, show.pos + 1, size);
            w.f(8, 1u8 << slot); // refresh_frame_flags
            if seq.enable_order_hint {
                for r in &before {
                    w.f(seq.order_hint_bits.into(), r.ref_order_hint);
                }
            }
            w.copy(unit, size, end);
        });
        let mut w = BitWriter::default();
        w.f(1, true); // show_existing_frame
        w.f(3, slot); // frame_to_show_map_idx
        let show_existing = make_obu(OBU_FRAME_HEADER, None, &w.trailing());

        let Ok(Obu::Frame(h, tg)) = parser.obu_whole(&hidden) else { panic!("den dolda bilden gick inte att läsa") };
        assert!(tg.last && !h.show_frame && h.showable_frame && h.frame_type == KEY_FRAME && h.refresh_frame_flags == 1 << slot);
        for (i, r) in parser.refs().iter().enumerate() {
            if i == slot {
                assert!(r.ref_valid && r.showable_frame && r.ref_frame_type == KEY_FRAME && r.ref_order_hint == h.order_hint);
            } else {
                assert!(*r == before[i], "plats {i} ska vara orörd");
            }
        }
        let Ok(Obu::FrameHeader(x)) = parser.obu_whole(&show_existing) else { panic!("show_existing_frame gick inte att läsa") };
        assert!(x.show_existing_frame && x.show_frame && x.frame_to_show_map_idx == slot && x.frame_type == KEY_FRAME && x.refresh_frame_flags == 0xff);
        assert_eq!((x.upscaled_width, x.frame_height, x.order_hint), (h.upscaled_width, h.frame_height, h.order_hint));
        // 7.21 och 7.20: varje plats är nu den visade bilden.
        for r in parser.refs() {
            assert!(r.ref_valid && !r.showable_frame && r.ref_frame_type == KEY_FRAME && r.ref_order_hint == h.order_hint && r.ref_frame_width == h.frame_width);
        }
        // En key frame får visas så här en enda gång.
        assert_eq!(parser.clone().obu_whole(&show_existing).err(), Some(Error::Invalid("showable_frame")));
        packet.extend(hidden);
        packet.extend(show_existing);
    }
    let mut packets = s.packets.clone();
    packets[n] = packet;
    // Bilderna efter ser precis samma platser som i originalet.
    let ours = feed(&mut Parser::new(), &packets);
    let original = feed(&mut Parser::new(), &s.packets);
    let after = original.headers.len() - before_packets - 1;
    assert!(after >= 2 && ours.headers.len() == original.headers.len() + 1 && ours.tiles == original.tiles);
    // En sak får skilja: OrderHints som en intra-bild sparar är de som råkade
    // stå kvar (5.9.2 nollar dem bara för en key frame som visas direkt), och
    // de används aldrig.
    let comparable = |h: &Arc<FrameHeader>| {
        let mut h = (**h).clone();
        h.refs = h.refs.map(|r| Arc::new(RefSlot { saved_order_hints: if r.ref_frame_type == KEY_FRAME { [0; NUM_REF_FRAMES] } else { r.saved_order_hints }, ..(*r).clone() }));
        h
    };
    let (a, b) = (&ours.headers[ours.headers.len() - after..], &original.headers[original.headers.len() - after..]);
    assert!(a.iter().map(comparable).eq(b.iter().map(comparable)));
    // Avkodarna ger samma bilder som för originalet, och FFmpeg läser som vi.
    for decoder in ["libdav1d", "libaom-av1"] {
        let (a, b) = (decoded(decoder, &packets), decoded(decoder, &s.packets));
        assert!(!a.is_empty() && a == b, "{decoder}: {} och {} bilder", a.len(), b.len());
    }
    agrees_with_ffmpeg("dold key frame", &packets);
}

#[test]
fn show_existing_frame_med_bildnummer_och_tid() {
    for name in ["aom-error-resilient", "aom-timing"] {
        let s = stream(name);
        let mut parser = Parser::new();
        feed(&mut parser, &s.packets);
        let seq = parser.sequence_header().unwrap().clone();
        let idx = (0..NUM_REF_FRAMES).rev().find(|&i| parser.refs()[i].ref_valid && parser.refs()[i].showable_frame).expect("en bild som får visas igen");
        let slot = parser.refs()[idx].clone();
        let timed = seq.decoder_model_info_present_flag && !seq.equal_picture_interval;
        let id_len = u32::from(seq.additional_frame_id_length_minus_1) + u32::from(seq.delta_frame_id_length_minus_2) + 3;
        assert!(timed || seq.frame_id_numbers_present_flag, "{name}");
        let build = |id: u32| {
            let mut w = BitWriter::default();
            w.f(1, true); // show_existing_frame
            w.f(3, idx); // frame_to_show_map_idx
            if timed {
                w.f(u32::from(seq.frame_presentation_time_length_minus_1) + 1, 5u8); // frame_presentation_time
            }
            if seq.frame_id_numbers_present_flag {
                w.f(id_len, id); // display_frame_id
            }
            let mut packet = make_obu(OBU_TEMPORAL_DELIMITER, None, &[]);
            packet.extend(make_obu(OBU_FRAME_HEADER, None, &w.trailing()));
            packet
        };
        let mut packets = s.packets.clone();
        packets.push(build(slot.ref_frame_id));
        let mut shown = parser.clone();
        let read = feed(&mut shown, &packets[s.packets.len()..]);
        let h = &read.headers[0];
        assert!(h.show_existing_frame && h.show_frame && h.frame_to_show_map_idx == idx && h.frame_type == slot.ref_frame_type && h.refresh_frame_flags == 0, "{name}");
        assert_eq!((h.display_frame_id, h.frame_presentation_time), (if seq.frame_id_numbers_present_flag { slot.ref_frame_id } else { 0 }, if timed { 5 } else { 0 }), "{name}");
        assert_eq!((h.upscaled_width, h.frame_height, h.order_hint), (slot.ref_upscaled_width, slot.ref_frame_height, slot.ref_order_hint), "{name}");
        // En bild som inte är key frame ändrar ingenting när den visas igen.
        assert!(shown.refs() == parser.refs(), "{name}");
        let seen = agrees_with_ffmpeg(name, &packets);
        assert!(seen.set("show_existing_frame") && (!seq.frame_id_numbers_present_flag || seen.0.contains_key("display_frame_id")), "{name}");
        // Fel bildnummer: bilden på platsen är inte den som menas.
        if seq.frame_id_numbers_present_flag {
            let bad = build(slot.ref_frame_id ^ 1);
            assert_eq!(parser.clone().obu_whole(obu::split(&bad).nth(1).unwrap()).err(), Some(Error::MissingReference(idx)), "{name}");
        }
    }
}

#[test]
fn upprepade_bildhuvuden_hoppas_over() {
    let s = stream("aom-tile-groups");
    let original = feed(&mut Parser::new(), &s.packets);
    // Mellan två tile groups får huvudet komma igen (5.9.1, frame_header_copy).
    // Med sorten OBU_FRAME_HEADER är det emot 6.8.1, men samma bitar en gång
    // till tar vi emot ändå. FFmpeg gör det inte.
    for types in [&[OBU_REDUNDANT_FRAME_HEADER][..], &[OBU_REDUNDANT_FRAME_HEADER, OBU_FRAME_HEADER]] {
        let mut parser = Parser::new();
        let mut packets = Vec::new();
        let mut added = 0;
        for packet in &s.packets {
            let mut out = Vec::new();
            let mut header: &[u8] = &[];
            for unit in obu::split(packet) {
                let hdr = obu::obu_header(unit).unwrap();
                out.extend_from_slice(unit);
                if hdr.obu_type == OBU_FRAME_HEADER {
                    header = &unit[hdr.header_len..];
                }
                if matches!(parser.obu_whole(unit), Ok(Obu::TileGroup(tg)) if !tg.last) {
                    for obu_type in types {
                        out.extend(make_obu(*obu_type, None, header));
                        added += 1;
                    }
                }
            }
            packets.push(out);
        }
        assert!(added >= 8, "{added} upprepade huvuden");
        let read = feed(&mut Parser::new(), &packets);
        assert!(read.headers == original.headers && read.tiles == original.tiles);
        assert_eq!(read.ignored, original.ignored + added);
        if types.len() == 1 {
            agrees_with_ffmpeg("upprepade huvuden", &packets);
        }
    }
    // Ett huvud med andra bitar mitt i en bild är inte en kopia.
    let all = units(&s, 1);
    let mut parser = Parser::new();
    feed(&mut parser, &s.packets[..1]);
    let other = units(&s, 2);
    let other = other.iter().find(|unit| obu::obu_header(unit).unwrap().obu_type == OBU_FRAME_HEADER).expect("ett bildhuvud");
    for unit in &all {
        let open = parser.frame_header().cloned();
        if matches!(parser.obu_whole(unit), Ok(Obu::TileGroup(tg)) if !tg.last) {
            let open = open.expect("en bild som väntar på rutor");
            assert!(open.refresh_frame_flags != 0);
            let mut p = parser.clone();
            let _ = p.obu_whole(other);
            assert!(!p.frame_header().is_some_and(|now| Arc::ptr_eq(now, &open)), "den gamla bilden är övergiven");
            assert!((0..NUM_REF_FRAMES).filter(|i| (open.refresh_frame_flags >> i) & 1 != 0).all(|i| !p.refs()[i].ref_valid));
            break;
        }
    }
}

#[test]
fn lager_utanfor_arbetspunkten_hoppas_over() {
    let s = stream("aom-rt");
    let original = feed(&mut Parser::new(), &s.packets);
    let seq = original.headers[0].seq.clone();
    // Två arbetspunkter. Den första, som är den vi tar, har bara lagret
    // `kept` (tid, rum) i sig.
    let layered = |kept: (u8, u8)| {
        let mut layered = (*seq).clone();
        layered.operating_points_cnt_minus_1 = 1;
        layered.operating_point_idc[0] = (1 << kept.0) | (0x100 << kept.1);
        layered.operating_point_idc[1] = 0x303;
        layered.seq_level_idx[1] = layered.seq_level_idx[0];
        layered.seq_tier[1] = layered.seq_tier[0];
        make_obu(OBU_SEQUENCE_HEADER, None, &write_sequence_header(&layered))
    };
    // Varje OBU i `layers`, den ena efter den andra.
    let rebuilt = |kept: (u8, u8), layers: &[(u8, u8)]| -> Vec<Vec<u8>> {
        let rebuild = |packet: &Vec<u8>| {
            let mut out = Vec::new();
            for unit in obu::split(packet) {
                let hdr = obu::obu_header(unit).unwrap();
                match hdr.obu_type {
                    OBU_TEMPORAL_DELIMITER => out.extend_from_slice(unit),
                    OBU_SEQUENCE_HEADER => out.extend(layered(kept)),
                    obu_type => layers.iter().for_each(|layer| out.extend(make_obu(obu_type, Some(*layer), &unit[hdr.header_len..]))),
                }
            }
            out
        };
        s.packets.iter().map(rebuild).collect()
    };
    // Lagret (1, 1) är det som är med: inget hoppas över, och lagret står i huvudena.
    let packets = rebuilt((1, 1), &[(1, 1)]);
    let read = feed(&mut Parser::new(), &packets);
    assert!(read.tiles == original.tiles && read.ignored == original.ignored && read.headers.len() == original.headers.len());
    assert!(read.headers.iter().all(|h| (h.temporal_id, h.spatial_id) == (1, 1) && h.seq.operating_point_idc_selected == 0x202));
    let seen = agrees_with_ffmpeg("lager", &packets);
    assert!(seen.set("temporal_id") && seen.set("spatial_id") && seen.set("operating_points_cnt_minus_1") && seen.set("operating_point_idc"));
    // Varje bild en gång till i ett lager utanför arbetspunkten: kopiorna försvinner.
    for dropped in [(0, 1), (1, 0), (2, 3)] {
        let packets = rebuilt((0, 0), &[(0, 0), dropped]);
        let read = feed(&mut Parser::new(), &packets);
        assert!(read.tiles == original.tiles && read.headers.len() == original.headers.len(), "{dropped:?}");
        assert_eq!(read.ignored, original.ignored + original.headers.len(), "{dropped:?}");
        for (a, b) in original.headers.iter().zip(&read.headers) {
            assert_eq!((a.frame_type, a.order_hint, a.refresh_frame_flags, a.base_q_idx, a.ref_frame_idx, a.order_hints), (b.frame_type, b.order_hint, b.refresh_frame_flags, b.base_q_idx, b.ref_frame_idx, b.order_hints), "{dropped:?}");
        }
    }
}

#[test]
fn metadata_utfyllnad_och_okanda_obuer() {
    let mut parser = Parser::new();
    let metadata = |parser: &mut Parser, payload: &[u8]| match parser.obu_whole(&make_obu(OBU_METADATA, None, payload)) {
        Ok(Obu::Metadata(metadata)) => Ok(metadata),
        Ok(other) => panic!("metadata blev {other:?}"),
        Err(error) => Err(error),
    };
    // ITU-T T.35: landskoden och allt efter den, utan de avslutande bitarna.
    assert_eq!(metadata(&mut parser, &[4, 0xb5, 0x00, 0x3c, 0x00, 0x01, 0x04, 0x80]), Ok(Metadata::ItutT35([0xb5, 0x00, 0x3c, 0x00, 0x01, 0x04].into())));
    assert_eq!(metadata(&mut parser, &[4, 0xb5, 1, 2, 0x80, 0, 0]), Ok(Metadata::ItutT35([0xb5, 1, 2].into())));
    assert_eq!(metadata(&mut parser, &[4, 0xff, 0x12, 9, 0x80]), Ok(Metadata::ItutT35([0xff, 0x12, 9].into())));
    assert_eq!(metadata(&mut parser, &[4]), Err(Error::Truncated));
    assert_eq!(metadata(&mut parser, &[1, 0x03, 0xe8, 0x01, 0x90, 0x80]), Ok(Metadata::HdrCll { max_cll: 1000, max_fall: 400 }));
    assert_eq!(metadata(&mut parser, &[1, 0x03, 0xe8, 0x01]), Err(Error::Truncated));
    let mut w = BitWriter::default();
    w.f(8, METADATA_TYPE_HDR_MDCV);
    for value in [1u32, 2, 3, 4, 5, 6, 7, 8] {
        w.f(16, value * 1000);
    }
    w.f(32, 0x1234_5678u32);
    w.f(32, 0x0000_0050u32);
    let mdcv = Metadata::HdrMdcv { primary_chromaticity_x: [1000, 3000, 5000], primary_chromaticity_y: [2000, 4000, 6000], white_point_chromaticity_x: 7000, white_point_chromaticity_y: 8000, luminance_max: 0x1234_5678, luminance_min: 0x50 };
    assert_eq!(metadata(&mut parser, &w.trailing()), Ok(mdcv));
    // 5.8.5 och 5.8.6 med alla delar: läses och släpps.
    let mut w = BitWriter::default();
    w.f(8, METADATA_TYPE_SCALABILITY);
    w.f(8, 14u8); // scalability_mode_idc = SCALABILITY_SS
    w.f(2, 1u8); // spatial_layers_cnt_minus_1
    w.f(3, 7u8); // alla tre delarna finns
    w.f(3, 0u8);
    for layer in 0..2u32 {
        w.f(16, 320 * (layer + 1));
        w.f(16, 240 * (layer + 1));
    }
    w.f(8, 0u8); // spatial_layer_ref_id
    w.f(8, 1u8);
    w.f(8, 2u8); // temporal_group_size
    for group in 0..2u8 {
        w.f(3, group); // temporal_group_temporal_id
        w.f(2, 1u8);
        w.f(3, 2u8); // temporal_group_ref_cnt
        w.f(8, 1u8);
        w.f(8, 2u8);
    }
    let scalability = w.trailing();
    assert_eq!(metadata(&mut parser, &scalability), Ok(Metadata::Scalability));
    assert_eq!(metadata(&mut parser, &scalability[..scalability.len() - 3]), Err(Error::Truncated));
    assert_eq!(metadata(&mut parser, &[3, 1, 0x80]), Ok(Metadata::Scalability));
    let mut w = BitWriter::default();
    w.f(8, METADATA_TYPE_TIMECODE);
    w.f(5, 3u8); // counting_type
    w.f(1, true); // full_timestamp_flag
    w.f(2, 0u8);
    w.f(9, 24u8); // n_frames
    w.f(6, 59u8);
    w.f(6, 59u8);
    w.f(5, 23u8);
    w.f(5, 5u8); // time_offset_length
    w.f(5, 17u8);
    let timecode = w.trailing();
    assert_eq!(metadata(&mut parser, &timecode), Ok(Metadata::Timecode));
    assert_eq!(metadata(&mut parser, &timecode[..3]), Err(Error::Truncated));
    // Okända sorter ges vidare med sitt nummer.
    assert_eq!(metadata(&mut parser, &[40, 1, 2, 0x80]), Ok(Metadata::Unknown(40)));
    assert_eq!(metadata(&mut parser, &[0xac, 0x02, 0x80]), Ok(Metadata::Unknown(300)));
    // Utfyllnad, tile list (stora rutor, utanför det vi läser) och reserverade sorter.
    for obu_type in [OBU_PADDING, OBU_TILE_LIST, 0, 9, 14] {
        assert!(matches!(parser.obu_whole(&make_obu(obu_type, None, &[1, 2, 3, 0x80])), Ok(Obu::Ignored)), "sort {obu_type}");
        assert!(matches!(parser.obu_whole(&make_obu(obu_type, Some((3, 1)), &[])), Ok(Obu::Ignored)), "sort {obu_type}");
    }
    // Förbjuden bit och en längd som går utanför.
    assert_eq!(parser.obu_whole(&[0x92, 0]).err(), Some(Error::Invalid("obu_forbidden_bit")));
    assert_eq!(parser.obu(&[0x12, 5, 0]).err(), Some(Error::Truncated));
}

#[test]
fn rutornas_byte_ligger_dar_storleksfalten_sager() {
    for name in ["aom-tile-groups", "aom-tiles", "ffmpeg-aom-tiles", "rav1e-tiles"] {
        let s = stream(name);
        let mut parser = Parser::new();
        let (mut groups, mut next) = (0, 0);
        for unit in s.packets.iter().flat_map(|packet| obu::split(packet)) {
            let open = parser.frame_header().cloned();
            let (h, tg) = match parser.obu_whole(unit).unwrap() {
                Obu::Frame(h, tg) => (h, tg),
                Obu::TileGroup(tg) => (open.expect("en bild som väntar på rutor"), tg),
                _ => continue,
            };
            groups += 1;
            assert_eq!(tg.tg_start, next, "{name}: grupperna kommer i ordning");
            assert_eq!(tg.last, tg.tg_end + 1 == h.num_tiles(), "{name}");
            assert_eq!(parser.frame_header().is_some(), !tg.last, "{name}: bilden är klar efter sista gruppen");
            next = if tg.last { 0 } else { tg.tg_end + 1 };
            // Varje ruta utom gruppens sista har sin storlek minus ett framför
            // sig, minst betydande byte först. Den sista går till OBU:ns slut.
            let base = unit.as_ptr() as usize;
            for (i, tile) in tg.tiles.iter().enumerate() {
                let start = tile.as_ptr() as usize - base;
                if i + 1 == tg.tiles.len() {
                    assert_eq!(start + tile.len(), unit.len(), "{name}");
                    continue;
                }
                let size = unit[start - h.tile_size_bytes..start].iter().rev().fold(0, |size, byte| (size << 8) | usize::from(*byte));
                assert_eq!(size + 1, tile.len(), "{name}: ruta {i}");
                let after = tg.tiles[i + 1].as_ptr() as usize - base;
                assert_eq!(after, start + tile.len() + if i + 2 == tg.tiles.len() { 0 } else { h.tile_size_bytes }, "{name}: ruta {i}");
            }
        }
        assert!(groups >= 4, "{name}");
    }
}

// ---------------------------------------------------------------------------
// Tolkens minne mellan OBU:erna
// ---------------------------------------------------------------------------

#[test]
fn fel_som_beror_pa_det_som_kom_fore() {
    let rt = stream("aom-rt");
    let (first, second) = (units(&rt, 0), units(&rt, 1));
    let (sequence, key, inter) = (&first[1], first.last().unwrap(), second.last().unwrap());
    // Utan sekvenshuvud går ingen bild att läsa.
    assert_eq!(Parser::new().obu_whole(key).err(), Some(Error::NoSequenceHeader));
    // Utan key frame finns inga referenser.
    let mut parser = Parser::new();
    assert!(matches!(parser.obu_whole(sequence), Ok(Obu::SequenceHeader(_, true))));
    assert!(matches!(parser.obu_whole(sequence), Ok(Obu::SequenceHeader(_, false))), "samma huvud igen är ingen ändring");
    assert!(matches!(parser.obu_whole(inter), Err(Error::MissingReference(_))));
    // Referenser med annat bitdjup än bilden.
    let deep = stream("aom-10");
    let mut parser = Parser::new();
    feed(&mut parser, &rt.packets);
    assert!(matches!(parser.obu_whole(&units(&deep, 0)[1]), Ok(Obu::SequenceHeader(_, true))));
    assert!(matches!(parser.obu_whole(&units(&deep, 1)[1]), Err(Error::ReferenceFormat(_))));
    // Referenser som är mer än dubbelt så breda som bilden.
    let mut parser = Parser::new();
    feed(&mut parser, &stream("aom").packets);
    parser.obu_whole(sequence).unwrap();
    assert!(matches!(parser.obu_whole(inter), Err(Error::ReferenceScale(_))));
    // En bild som är större än avkodaren tar emot.
    let Ok(Obu::SequenceHeader(seq, _)) = Parser::new().obu_whole(sequence) else { panic!("sekvenshuvudet") };
    let mut wide = (*seq).clone();
    wide.frame_width_bits_minus_1 = 15;
    wide.max_frame_width_minus_1 = 19_999;
    let mut parser = Parser::new();
    parser.obu_whole(&make_obu(OBU_SEQUENCE_HEADER, None, &write_sequence_header(&wide))).unwrap();
    assert!(matches!(parser.obu_whole(key), Err(Error::Unsupported(_))));
    // reset() glömmer bilderna men behåller sekvenshuvudet.
    let mut parser = Parser::new();
    feed(&mut parser, &rt.packets);
    assert!(parser.refs().iter().all(|r| r.ref_valid));
    parser.reset();
    assert!(parser.sequence_header().is_some() && parser.frame_header().is_none() && parser.refs().iter().all(|r| !r.ref_valid));
    assert!(matches!(parser.obu_whole(inter), Err(Error::MissingReference(_))));
    assert!(matches!(parser.obu_whole(key), Ok(Obu::Frame(..))));
    // obu() ger samma sak som split() och obu_whole(), och längden.
    let data = rt.packets.concat();
    let (mut a, mut b) = (Parser::new(), Parser::new());
    let mut pos = 0;
    for unit in obu::split(&data) {
        let (obu, used) = a.obu(&data[pos..]).unwrap();
        assert_eq!(used, unit.len());
        assert_eq!(format!("{obu:?}"), format!("{:?}", b.obu_whole(unit).unwrap()));
        pos += used;
    }
    assert_eq!(pos, data.len());
    assert_eq!(Parser::new().obu_whole(&data[..first[0].len() + 1]).err(), Some(Error::Invalid("obu_size")));
}

#[test]
fn en_bild_som_inte_blir_hel_lamnar_tomma_platser_om_den_inte_lagas() {
    let s = stream("aom-tile-groups");
    let mut parser = Parser::new();
    feed(&mut parser, &s.packets[..1]);
    let start = parser.clone();
    // Bildhuvudet och den första av bildens tre tile groups.
    let all = units(&s, 1);
    let mut header = None;
    let mut fed = 0;
    for unit in &all {
        fed += 1;
        match parser.obu_whole(unit).unwrap() {
            Obu::FrameHeader(h) => header = Some(h),
            Obu::Frame(h, tg) => {
                assert!(!tg.last);
                header = Some(h);
                break;
            }
            Obu::TileGroup(tg) => {
                assert!(!tg.last);
                break;
            }
            _ => {}
        }
    }
    let h = header.expect("ett bildhuvud");
    assert!(!h.show_existing_frame && h.refresh_frame_flags != 0 && fed < all.len());
    assert!(parser.frame_header().is_some_and(|open| Arc::ptr_eq(open, &h)));
    assert!(parser.refs() == start.refs(), "inget ändras förrän bilden är hel");
    // Bilden blir aldrig hel: nästa temporal unit kommer. Platserna den
    // skulle ha fyllt har ingenting att visa.
    let mut lost = parser.clone();
    assert!(matches!(lost.obu_whole(&all[0]), Ok(Obu::TemporalDelimiter)));
    assert!(lost.frame_header().is_none());
    for (i, r) in lost.refs().iter().enumerate() {
        assert_eq!(r.ref_valid, (h.refresh_frame_flags >> i) & 1 == 0, "plats {i}");
    }
    assert!(!lost.end_frame(&h), "för sent att laga");
    // end_frame() före nästa bild: platserna blir som om bilden vore hel.
    let mut mended = parser.clone();
    assert!(mended.end_frame(&h) && !mended.end_frame(&h) && mended.frame_header().is_none());
    let mut whole = start.clone();
    for unit in &all {
        if matches!(whole.obu_whole(unit).unwrap(), Obu::TileGroup(tg) | Obu::Frame(_, tg) if tg.last) {
            break;
        }
    }
    assert!(mended.refs() == whole.refs());
    // Efter sista tile group är bilden redan klar: end_frame() gör ingenting.
    let done = whole.clone();
    assert!(!whole.end_frame(&h) && whole.refs() == done.refs());
    // Rutorna som ändå kommer efter lagningen hör inte till någon bild.
    let late = all[fed..].iter().take_while(|unit| obu::obu_header(unit).unwrap().obu_type == OBU_TILE_GROUP).count();
    assert!(late > 0);
    for unit in &all[fed..fed + late] {
        assert_eq!(mended.obu_whole(unit).err(), Some(Error::Invalid("tile group utan bildhuvud")));
    }
    // Sedan går resten av strömmen att läsa.
    for unit in &all[fed + late..] {
        mended.obu_whole(unit).unwrap();
    }
    feed(&mut mended, &s.packets[2..]);
    assert!(mended.refs().iter().all(|r| r.ref_valid));
    // Utan lagning saknas referensen för bilderna efter.
    let broken = s.packets[2..].iter().flat_map(|packet| obu::split(packet)).any(|unit| matches!(lost.obu_whole(unit), Err(Error::MissingReference(_))));
    assert!(broken, "någon bild efter borde sakna sin referens");
}

// ---------------------------------------------------------------------------
// Andra förpackningar och en avkodares syn på bilderna
// ---------------------------------------------------------------------------

#[test]
fn bilaga_b_ger_samma_huvuden_och_rutor() {
    let name = "aom-tile-groups";
    let plain = feed(&mut Parser::new(), &stream(name).packets);
    let case = Case { args: &["--tile-columns=2", "--tile-rows=1", "--num-tile-groups=3", "--annexb=1"], ..*CASES.iter().find(|case| case.name == name).unwrap() };
    let packets = ivf_packets(&encode(&case));
    let mut parser = Parser::new();
    let mut read = Parsed::default();
    let mut without_size = 0;
    for packet in &packets {
        // Ett paket är en temporal unit med sin längd framför sig.
        let mut temporal_units = obu::annexb_units(packet);
        let temporal_unit = temporal_units.next().expect("en temporal unit");
        assert!(temporal_units.next().is_none() && temporal_units.remainder().is_empty());
        let mut obus = obu::annexb_obus(temporal_unit);
        for unit in obus.by_ref() {
            without_size += usize::from(!obu::obu_header(unit).unwrap().obu_has_size_field);
            read.add(&parser.obu_whole(unit).unwrap());
        }
        assert!(obus.is_clean());
    }
    assert!(without_size > 0, "ingen OBU utan storleksfält");
    assert!(read.headers.len() == plain.headers.len() && read.headers == plain.headers && read.tiles == plain.tiles);
    // Avklippt: det som går att dela ges, resten blir över.
    let cut = &packets[0][..packets[0].len() - 1];
    let mut temporal_units = obu::annexb_units(cut);
    assert!(temporal_units.next().is_none() && temporal_units.remainder().len() == cut.len());
}

#[test]
fn av1c_ur_en_mp4_fil_ger_sekvenshuvudet() {
    for name in ["aom-422-12", "aom-mono", "rav1e-hdr"] {
        let s = stream(name);
        let args = strings(&["-hide_banner", "-loglevel", "error", "-f", "ivf", "-i", "-", "-c", "copy", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "-"]);
        let (mp4, _) = run("ffmpeg", &args, &ivf_file(&s.packets));
        let at = mp4.windows(4).position(|window| window == b"av1C").expect("av1C i filen");
        let size = u32::from_be_bytes(mp4[at - 4..at].try_into().unwrap()) as usize;
        let record = &mp4[at + 4..at - 4 + size];
        let c = obu::av1c(record).unwrap_or_else(|error| panic!("{name}: {error}"));
        let seq = &s.headers[0].seq;
        assert_eq!((c.version, c.seq_profile, c.seq_level_idx_0, c.seq_tier_0), (1, seq.seq_profile, seq.seq_level_idx[0], seq.seq_tier[0]), "{name}");
        assert_eq!((c.high_bitdepth, c.twelve_bit, c.monochrome, c.chroma_subsampling_x, c.chroma_subsampling_y, c.chroma_sample_position), (seq.high_bitdepth, seq.twelve_bit, seq.mono_chrome, seq.subsampling_x, seq.subsampling_y, seq.chroma_sample_position), "{name}");
        // configOBUs: strömmens eget sekvenshuvud.
        let mut parser = Parser::new();
        let mut units = obu::split(c.config_obus);
        let mut found = false;
        for unit in units.by_ref() {
            if let Obu::SequenceHeader(read, _) = parser.obu_whole(unit).unwrap() {
                assert!(*read == **seq, "{name}");
                found = true;
            }
        }
        assert!(found && units.remainder().is_empty(), "{name}");
        for len in 0..4 {
            assert_eq!(obu::av1c(&record[..len]).err(), Some(Error::Truncated), "{name}");
        }
    }
}

/// Det ffprobe med libdav1d säger om varje bild som visas.
fn probed(packets: &[Vec<u8>]) -> Vec<HashMap<String, String>> {
    let args = strings(&["-hide_banner", "-loglevel", "error", "-threads", "1", "-export_side_data", "film_grain", "-c:v", "libdav1d", "-f", "ivf", "-i", "-", "-show_frames", "-of", "compact"]);
    let (out, _) = run("ffprobe", &args, &ivf_file(packets));
    let fields = |line: &str| line.split('|').filter_map(|field| field.split_once('=')).map(|(key, value)| (key.to_string(), value.to_string())).collect();
    String::from_utf8_lossy(&out).lines().filter(|line| line.starts_with("frame|")).map(fields).collect()
}

/// Storleken på varje bild som visas och filmkornet som ska läggas på den,
/// jämfört med vad en riktig avkodare kom fram till.
#[test]
fn storlek_och_filmkorn_for_varje_visad_bild_stammer_med_dav1d() {
    const NAMES: &[&str] = &["aom-resize", "aom-resize-random", "aom-superres", "aom-superres-random", "aom-sframe", "svt-resize", "svt-superres", "aom-grain1", "aom-grain5", "aom-grain9", "aom-grain16", "aom-denoise", "svt-grain", "rav1e-grain"];
    let (mut sizes, mut grains, mut loaded) = (0, 0, 0);
    for name in NAMES {
        let s = stream(name);
        let frames = probed(&s.packets);
        let shown: Vec<&Arc<FrameHeader>> = s.headers.iter().filter(|h| h.show_frame).collect();
        assert_eq!(frames.len(), shown.len(), "{name}: antal bilder");
        for (n, (h, p)) in shown.iter().zip(&frames).enumerate() {
            let what = format!("{name} bild {n}");
            let number = |key: &str| p.get(key).map(|value| value.parse::<i64>().unwrap_or_else(|_| panic!("{what}: {key} = {value}")));
            let list = |key: &str| -> Vec<i64> { p.get(key).map_or(Vec::new(), |value| value.split_whitespace().map(|n| n.parse().unwrap()).collect()) };
            assert_eq!((number("width"), number("height")), (Some(h.upscaled_width as i64), Some(h.frame_height as i64)), "{what}: storlek");
            sizes += usize::from(h.upscaled_width != h.seq.max_frame_width_minus_1 as usize + 1 || h.use_superres);
            let g = &h.film_grain_params;
            let grain = |key: &str| number(&format!("side_datum/film_grain_parameters:{key}"));
            if !(h.seq.film_grain_params_present && g.apply_grain) {
                assert_eq!(grain("seed"), None, "{what}: inget filmkorn");
                continue;
            }
            grains += 1;
            loaded += usize::from(h.show_existing_frame || h.film_grain_params_ref_idx.is_some());
            let ours = [g.grain_seed.into(), i64::from(g.grain_scaling_minus_8) + 8, g.ar_coeff_lag.into(), i64::from(g.ar_coeff_shift_minus_6) + 6, g.grain_scale_shift.into(), g.overlap_flag.into(), g.clip_to_restricted_range.into(), g.chroma_scaling_from_luma.into()];
            let theirs = ["seed", "scaling_shift", "ar_coeff_lag", "ar_coeff_shift", "grain_scale_shift", "overlap_flag", "limit_output_range", "chroma_scaling_from_luma"].map(grain);
            assert_eq!(theirs, ours.map(Some), "{what}: filmkorn");
            let wide = |values: &[u8]| values.iter().map(|value| i64::from(*value)).collect::<Vec<_>>();
            let coeffs = |values: &[u8]| values.iter().map(|value| i64::from(*value) - 128).collect::<Vec<_>>();
            let points = usize::from(g.num_y_points);
            let luma = 2 * usize::from(g.ar_coeff_lag) * (usize::from(g.ar_coeff_lag) + 1);
            assert_eq!(list("component_entry/y:y_points_value"), wide(&g.point_y_value[..points]), "{what}");
            assert_eq!(list("component_entry/y:y_points_scaling"), wide(&g.point_y_scaling[..points]), "{what}");
            if points > 0 {
                assert_eq!(list("component_entry/y:ar_coeffs_y")[..luma], coeffs(&g.ar_coeffs_y_plus_128[..luma]), "{what}");
            }
            if h.seq.mono_chrome {
                continue;
            }
            let chroma = luma + usize::from(points > 0);
            let planes = [("cb", g.num_cb_points, &g.point_cb_value, &g.point_cb_scaling, &g.ar_coeffs_cb_plus_128, g.cb_mult, g.cb_luma_mult, g.cb_offset), ("cr", g.num_cr_points, &g.point_cr_value, &g.point_cr_scaling, &g.ar_coeffs_cr_plus_128, g.cr_mult, g.cr_luma_mult, g.cr_offset)];
            for (plane, points, value, scaling, ar, mult, luma_mult, offset) in planes {
                let key = |field: &str| format!("component_entry/{plane}:{field}");
                let points = usize::from(points);
                assert_eq!(list(&key("uv_points_value")), wide(&value[..points]), "{what} {plane}");
                assert_eq!(list(&key("uv_points_scaling")), wide(&scaling[..points]), "{what} {plane}");
                if points > 0 || g.chroma_scaling_from_luma {
                    assert_eq!(list(&key("ar_coeffs_uv"))[..chroma], coeffs(&ar[..chroma]), "{what} {plane}");
                }
                if points > 0 {
                    assert_eq!([number(&key("uv_mult")), number(&key("uv_mult_luma")), number(&key("uv_offset"))], [i64::from(mult) - 128, i64::from(luma_mult) - 128, i64::from(offset) - 256].map(Some), "{what} {plane}");
                }
            }
        }
    }
    assert!(sizes >= 10 && grains >= 30 && loaded >= 4, "{sizes} bilder i annan storlek, {grains} med filmkorn, {loaded} med lånade värden");
}
