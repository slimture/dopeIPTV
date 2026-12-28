//! TTML (W3C, TTML1 och TTML2) med det som IMSC 1.1 har av text. Bilder i filen
//! (IMSC Image) och rörliga stilar (`set`, `animate`) läses förbi.
//!
//! En fil säger inte var för sig vad som syns, utan bygger upp en skärm: flera stycken kan
//! ligga i samma ruta och ha olika tider. Därför delas tiden upp där något ändras, och varje
//! ruta blir en text för varje sådan del.
use super::xml::{self, Child, Node};
use super::{Align, Content, Cue, Height, Line, Lines, Place, Rgba, SECOND, Style, Text, Writing};
use std::collections::HashMap;

/// Så många bytes text gås igenom sammanlagt när tiden delas upp. En riktig fil behöver några
/// hundra tusen.
const MOST_WORK: usize = 40_000_000;
const MOST_CUES: usize = 200_000;
const MOST_BYTES: usize = 32 << 20;
/// En stil kan peka på en annan, så här många led.
const MOST_LINKS: usize = 16;
const MOST_NAME: usize = 100;
const FOREVER: i64 = i64::MAX;
/// Den vanliga storleken: en ruta av femton på höjden.
const ROWS: f32 = 15.0;
/// Spelarens vanliga storlek, i samma mått som `Style::size`.
const FROM_PART: f32 = 0.86;
const USUAL: f32 = 0.048 / FROM_PART;
/// En ruta som slutar längre ned än så ligger mot bildens nederkant.
const LOW: f32 = 0.75;

pub fn looks_like(text: &str) -> bool {
    xml::root(text) == Some("tt")
}

/// Har den yttersta taggen inte kommit än?
pub fn is_unsure(text: &str) -> bool {
    text.starts_with('<') && xml::root(text).is_none_or(|n| n.starts_with(['!', '?']))
}

/// Hur filen räknar tid och mått.
struct Rules {
    /// Bilder per sekund.
    frames: f64,
    subframes: f64,
    ticks: f64,
    /// Bilderna räknas i 30 men går i 29,97, och några nummer hoppas över.
    dropped: bool,
    cells: (f32, f32),
    /// Bildens storlek i punkter, när den står.
    size: Option<(f32, f32)>,
}

#[derive(Clone, Copy, PartialEq)]
enum Side {
    Start,
    End,
    Left,
    Center,
    Right,
}

#[derive(Clone, Copy, PartialEq)]
enum Size {
    /// Gånger den som gäller utanför.
    Times(f32),
    /// Del av bildens höjd.
    Part(f32),
}

/// Det som en stil säger. Det som saknas kommer någon annanstans ifrån.
#[derive(Clone, Default)]
struct Looks {
    color: Option<Rgba>,
    background: Option<Rgba>,
    outline: Option<Option<Rgba>>,
    bold: Option<bool>,
    italic: Option<bool>,
    underline: Option<bool>,
    strike: Option<bool>,
    font: Option<String>,
    size: Option<Size>,
    align: Option<Side>,
    leftwards: Option<bool>,
    hidden: Option<bool>,
    opacity: Option<f32>,
    // Bara för rutor.
    origin: Option<(f32, f32)>,
    extent: Option<(f32, f32)>,
    position: Option<(f32, f32)>,
    display: Option<Align>,
    writing: Option<Writing>,
    gone: Option<bool>,
}

impl Looks {
    /// Det som `other` säger går före.
    fn with(&mut self, other: &Self) {
        macro_rules! take {
            ($($name:ident),*) => { $(if other.$name.is_some() { self.$name = other.$name.clone(); })* };
        }
        take!(color, background, outline, bold, italic, underline, strike, font, size, align, leftwards, hidden, opacity, origin, extent, position, display, writing, gone);
    }
}

/// Det som har kommit fram till ett ord: ärvt, uträknat och lagt på vartannat.
#[derive(Clone)]
struct Now {
    looks: Looks,
    /// Bakgrunden närmast som syns.
    back: Option<Rgba>,
    size: Option<Size>,
    /// Storleken när inget är sagt.
    usual: f32,
    opacity: f32,
    keep: bool,
    region: usize,
    start: i64,
    end: i64,
}

struct Run {
    start: i64,
    end: i64,
    /// Inget är en ny rad.
    text: Option<String>,
    style: Style,
    keep: bool,
    region: usize,
}

/// Ett stycke, i den ordning de står.
struct Block {
    runs: Vec<Run>,
    align: Option<Side>,
    leftwards: bool,
    region: usize,
    start: i64,
    end: i64,
}

#[derive(Clone, Default)]
struct Region {
    looks: Looks,
    /// Det finns ingen ruta, så platsen är spelarens.
    free: bool,
}

struct Reader<'a> {
    rules: Rules,
    /// Allt som varje stil säger, med det som den pekar på.
    styles: HashMap<&'a str, Looks>,
    regions: Vec<Region>,
    names: HashMap<&'a str, usize>,
    blocks: Vec<Block>,
    bytes: usize,
}

fn number(text: &str) -> Option<f64> {
    let plain = !text.is_empty() && text.bytes().all(|b| b.is_ascii_digit() || matches!(b, b'.' | b'-' | b'+'));
    text.parse().ok().filter(|n: &f64| plain && n.is_finite())
}

fn numbers(text: &str) -> Vec<f64> {
    text.split_whitespace().map_while(number).collect()
}

impl Rules {
    fn of(tt: &Node) -> Self {
        let get = |name| tt.get(name).and_then(number).filter(|n| *n > 0.0);
        let given = get("frameRate");
        let times = tt.get("frameRateMultiplier").map(|m| numbers(&m.replace(':', " ")));
        let times = times.and_then(|m| Some(m.first()? / m.get(1).copied().unwrap_or(1.0))).filter(|t| t.is_finite() && *t > 0.0);
        let frames = given.unwrap_or(30.0) * times.unwrap_or(1.0);
        let subframes = get("subFrameRate").unwrap_or(1.0);
        let cells = tt.get("cellResolution").map(numbers).filter(|c| c.len() == 2 && c.iter().all(|n| *n >= 1.0));
        let size = tt.get("extent").and_then(|e| {
            let mut parts = e.split_whitespace().map(|p| number(p.strip_suffix("px")?));
            Some((parts.next()?? as f32, parts.next()?? as f32)).filter(|s| s.0 >= 1.0 && s.1 >= 1.0)
        });
        Self {
            frames,
            subframes,
            ticks: get("tickRate").unwrap_or(if given.is_some() { frames * subframes } else { 1.0 }),
            dropped: tt.get("dropMode") == Some("dropNTSC"),
            cells: cells.map_or((32.0, ROWS), |c| (c[0] as f32, c[1] as f32)),
            size,
        }
    }

    /// `00:00:01.5`, `00:00:01:12` med bilder, eller `1.5s`, `12f`, `90000t`.
    fn time(&self, text: &str) -> Option<i64> {
        let seconds = if text.contains(':') {
            let parts: Vec<&str> = text.split(':').collect();
            let (&[hours, minutes, seconds], frames) = (parts.first_chunk::<3>()?, parts.get(3));
            let whole = |t: &str| number(t).filter(|n| *n >= 0.0);
            let (hours, minutes, seconds) = (whole(hours)?, whole(minutes)?, whole(seconds)?);
            let clock = (hours * 60.0 + minutes) * 60.0 + seconds;
            let frame = match frames {
                None => 0.0,
                Some(f) => {
                    let (frame, sub) = f.split_once('.').unwrap_or((f, "0"));
                    whole(frame)? + whole(sub)? / self.subframes
                }
            };
            if self.dropped && frames.is_some() {
                let minutes = hours * 60.0 + minutes;
                (clock * self.frames.round() + frame - 2.0 * (minutes - (minutes / 10.0).floor())) / self.frames
            } else {
                clock + frame / self.frames
            }
        } else {
            let end = text.find(|c: char| c.is_ascii_alphabetic())?;
            let count = number(&text[..end])?;
            count * match &text[end..] {
                "h" => 3600.0,
                "m" => 60.0,
                "s" => 1.0,
                "ms" => 0.001,
                "f" => 1.0 / self.frames,
                "t" => 1.0 / self.ticks,
                _ => return None,
            }
        };
        // I en sändning kan de räknas från 1970.
        Some((seconds.clamp(0.0, 1e10) * SECOND as f64).round() as i64)
    }

    /// Ett mått som del av bilden, på bredden eller höjden.
    fn length(&self, text: &str, down: bool) -> Option<f32> {
        let end = text.find(|c: char| c.is_ascii_alphabetic() || c == '%')?;
        let count = number(&text[..end])? as f32;
        let side = |s: (f32, f32)| if down { s.1 } else { s.0 };
        let part = match &text[end..] {
            "%" | "rw" | "rh" | "vw" | "vh" => count / 100.0,
            "c" => count / side(self.cells),
            "px" => count / side(self.size?),
            _ => return None,
        };
        part.is_finite().then_some(part)
    }

    fn pair(&self, text: &str) -> Option<(f32, f32)> {
        let mut parts = text.split_whitespace();
        let near = |v: f32| v.clamp(-1.0, 2.0);
        Some((near(self.length(parts.next()?, false)?), near(self.length(parts.next()?, true)?)))
    }

    /// En ruta på höjden, som är den vanliga storleken. Säger filen inget om rutorna är det
    /// spelarens egen storlek som gäller, för en femtondel är större än andra texter här.
    fn usual(&self) -> f32 {
        if self.cells.1 == ROWS { USUAL } else { 1.0 / self.cells.1 / FROM_PART }
    }

    fn size(&self, text: &str) -> Option<Size> {
        // Två mått är bredden och höjden på en bokstav.
        let last = text.split_whitespace().last()?;
        if let Some(times) = last.strip_suffix('%') {
            return Some(Size::Times((number(times)? as f32 / 100.0).clamp(0.1, 10.0)));
        }
        if let Some(times) = last.strip_suffix("em") {
            return Some(Size::Times((number(times)? as f32).clamp(0.1, 10.0)));
        }
        if let Some(cells) = last.strip_suffix('c') {
            return Some(Size::Part((number(cells)? as f32 * self.usual() * FROM_PART).clamp(0.01, 0.5)));
        }
        Some(Size::Part(self.length(last, true)?.clamp(0.01, 0.5)))
    }

    fn looks(&self, node: &Node) -> Looks {
        let get = |name| node.get(name);
        let decoration = get("textDecoration");
        let word = |yes: &str, no: &str| decoration.and_then(|d| d.split_whitespace().rev().find_map(|w| if w == yes { Some(true) } else if w == no || w == "none" { Some(false) } else { None }));
        Looks {
            color: get("color").and_then(color),
            background: get("backgroundColor").and_then(color),
            outline: get("textOutline").and_then(|o| {
                let first = o.split_whitespace().next()?;
                if first == "none" { Some(None) } else { color(first).map(Some) }
            }),
            bold: get("fontWeight").map(|w| w == "bold"),
            italic: get("fontStyle").map(|s| matches!(s, "italic" | "oblique")),
            underline: word("underline", "noUnderline"),
            strike: word("lineThrough", "noLineThrough"),
            font: get("fontFamily").and_then(|f| f.split(',').map(|n| n.trim().trim_matches(['"', '\''])).find(|n| !n.is_empty() && n.len() <= MOST_NAME)).map(str::to_owned),
            size: get("fontSize").and_then(|s| self.size(s)),
            align: get("textAlign").and_then(|a| Some(match a {
                "start" | "justify" => Side::Start,
                "end" => Side::End,
                "left" => Side::Left,
                "center" => Side::Center,
                "right" => Side::Right,
                _ => return None,
            })),
            leftwards: get("direction").map(|d| d == "rtl"),
            hidden: get("visibility").map(|v| v == "hidden"),
            opacity: get("opacity").and_then(number).map(|o| o.clamp(0.0, 1.0) as f32),
            origin: get("origin").and_then(|o| self.pair(o)),
            extent: get("extent").and_then(|e| self.pair(e)),
            position: get("position").map(|p| self.position(p)),
            display: get("displayAlign").and_then(|a| Some(match a {
                "before" => Align::Start,
                "center" => Align::Center,
                "after" => Align::End,
                _ => return None,
            })),
            writing: get("writingMode").map(|w| match w {
                "tbrl" | "tb" => Writing::VerticalLeft,
                "tblr" => Writing::VerticalRight,
                _ => Writing::Horizontal,
            }),
            gone: get("display").map(|d| d == "none"),
        }
    }

    /// Hur stor del av det som blir över som ligger till vänster och ovanför.
    fn position(&self, text: &str) -> (f32, f32) {
        let (mut x, mut y) = (None, None);
        for part in text.split_whitespace() {
            match part {
                "left" => x = Some(0.0),
                "right" => x = Some(1.0),
                "top" => y = Some(0.0),
                "bottom" => y = Some(1.0),
                "center" => {}
                part if x.is_none() => x = self.length(part, false),
                part => y = y.or(self.length(part, true)),
            }
        }
        (x.unwrap_or(0.5).clamp(0.0, 1.0), y.unwrap_or(0.5).clamp(0.0, 1.0))
    }
}

/// `#rrggbb`, `#rrggbbaa`, `rgb(…)`, `rgba(…)` och namnen.
fn color(text: &str) -> Option<Rgba> {
    let text = text.trim();
    if let Some(hex) = text.strip_prefix('#') {
        let value = u32::from_str_radix(hex, 16).ok().filter(|_| hex.is_ascii())?;
        return match hex.len() {
            6 => Some((value << 8 | 255).to_be_bytes()),
            8 => Some(value.to_be_bytes()),
            _ => None,
        };
    }
    if let Some((name, rest)) = text.split_once('(') {
        let mut parts = rest.trim_end_matches(')').split(',').map(|p| number(p.trim()).map(|n| n.clamp(0.0, 255.0) as u8));
        let mut next = || parts.next().flatten();
        let (r, g, b) = (next()?, next()?, next()?);
        return Some([r, g, b, if name.trim() == "rgba" { next()? } else { 255 }]);
    }
    let solid = |rgb: u32| Some((rgb << 8 | 255).to_be_bytes());
    match &text.to_ascii_lowercase()[..] {
        "transparent" => Some([0; 4]),
        "black" => solid(0),
        "silver" => solid(0xc0_c0_c0),
        "gray" => solid(0x80_80_80),
        "white" => solid(0xff_ff_ff),
        "maroon" => solid(0x80_00_00),
        "red" => solid(0xff_00_00),
        "purple" => solid(0x80_00_80),
        "fuchsia" | "magenta" => solid(0xff_00_ff),
        "green" => solid(0x00_80_00),
        "lime" => solid(0x00_ff_00),
        "olive" => solid(0x80_80_00),
        "yellow" => solid(0xff_ff_00),
        "navy" => solid(0x00_00_80),
        "blue" => solid(0x00_00_ff),
        "teal" => solid(0x00_80_80),
        "aqua" | "cyan" => solid(0x00_ff_ff),
        _ => None,
    }
}

impl<'a> Reader<'a> {
    /// Stilarna som taggen pekar på, i tur och ordning, och sedan det som står i den själv.
    fn looks(&self, node: &Node) -> Looks {
        let mut out = Looks::default();
        for style in node.get("style").into_iter().flat_map(str::split_whitespace).take(MOST_LINKS).filter_map(|n| self.styles.get(n)) {
            out.with(style);
        }
        out.with(&self.rules.looks(node));
        out
    }

    /// Räknar ut en stil, och före den alla som den pekar på.
    fn learn(&mut self, name: &'a str, all: &HashMap<&'a str, &'a Node<'a>>, depth: usize) {
        let Some(&node) = all.get(name).filter(|_| !self.styles.contains_key(name)) else { return };
        // Pekar de på varandra är den här redan känd, men tom.
        self.styles.insert(name, Looks::default());
        if depth < MOST_LINKS {
            node.get("style").into_iter().flat_map(str::split_whitespace).take(MOST_LINKS).for_each(|n| self.learn(n, all, depth + 1));
        }
        let looks = self.looks(node);
        self.styles.insert(name, looks);
    }

    fn head(&mut self, tt: &'a Node<'a>) {
        let head = tt.child("head");
        let inside = |name| head.into_iter().flat_map(Node::nodes).filter(move |n| n.name == name).flat_map(Node::nodes);
        let named = || inside("styling").filter(|n| n.name == "style").filter_map(|n| Some((n.get("id")?, n)));
        let all: HashMap<_, _> = named().collect();
        // I filens ordning, så att två som pekar på varandra blir likadana varje gång.
        named().for_each(|(name, _)| self.learn(name, &all, 0));
        let mut usual = Looks::default();
        inside("styling").filter(|n| n.name == "initial").for_each(|n| usual.with(&self.rules.looks(n)));
        self.regions.push(Region { looks: usual.clone(), free: true });
        for region in inside("layout").filter(|n| n.name == "region").take(10_000) {
            let Some(name) = region.get("id") else { continue };
            let looks = self.region(region, &usual);
            self.names.entry(name).or_insert(self.regions.len());
            self.regions.push(Region { looks, free: false });
        }
    }

    fn region(&self, node: &Node, usual: &Looks) -> Looks {
        let mut looks = usual.clone();
        // En inbäddad stil går före den som pekas ut, men inte före det som står i rutan.
        let own = self.rules.looks(node);
        looks.with(&self.looks(node));
        node.nodes().filter(|n| n.name == "style").for_each(|n| looks.with(&self.looks(n)));
        looks.with(&own);
        looks
    }

    /// Det som gäller i en tagg, när `outside` gäller utanför. Inget när den aldrig syns.
    fn enter(&mut self, node: &Node, outside: &Now, from: i64) -> Option<Now> {
        let own = self.looks(node);
        if own.gone == Some(true) {
            return None;
        }
        let time = |name| node.get(name).and_then(|t| self.rules.time(t));
        let start = from.saturating_add(time("begin").unwrap_or(0));
        let end = [time("end").map(|e| from.saturating_add(e)), time("dur").map(|d| start.saturating_add(d)), Some(outside.end)];
        let end = end.into_iter().flatten().min().unwrap_or(FOREVER);
        if end <= start {
            return None;
        }
        let mut now = Now { looks: outside.looks.clone(), start, end, ..outside.clone() };
        if let Some(&region) = node.get("region").and_then(|r| self.names.get(r)).filter(|_| outside.region == 0) {
            now = self.inside(region, now);
        } else if let Some(inline) = node.child("region").filter(|_| outside.region == 0 && self.regions.len() < 100_000) {
            // TTML2: rutan kan stå direkt i stycket.
            let looks = self.region(inline, &self.regions[0].looks.clone());
            self.regions.push(Region { looks, free: false });
            now = self.inside(self.regions.len() - 1, now);
        } else if outside.region == 0 && (own.origin.is_some() || own.position.is_some()) && self.regions.len() < 100_000 {
            let mut looks = self.regions[0].looks.clone();
            looks.with(&Looks { origin: own.origin, extent: own.extent, position: own.position, display: own.display, writing: own.writing, ..Looks::default() });
            self.regions.push(Region { looks, free: false });
            now.region = self.regions.len() - 1;
        }
        if self.regions[now.region].looks.gone == Some(true) {
            return None;
        }
        now.size = grow(now.size, own.size);
        now.opacity *= own.opacity.unwrap_or(1.0);
        now.back = own.background.filter(|b| b[3] > 0).or(now.back);
        now.looks.with(&own);
        match node.get("space") {
            Some("preserve") => now.keep = true,
            Some("default") => now.keep = false,
            _ => {}
        }
        Some(now)
    }

    /// Det som står i rutan gäller under det som redan är sagt.
    fn inside(&self, region: usize, now: Now) -> Now {
        let mut looks = self.regions[region].looks.clone();
        let (back, size, opacity) = (looks.background.filter(|b| b[3] > 0), looks.size, looks.opacity.unwrap_or(1.0));
        looks.with(&now.looks);
        Now { looks, back: now.back.or(back), size: grow(size, now.size), opacity: now.opacity * opacity, region, ..now }
    }

    /// `body` och `div`, med stycken i. Ger när det är slut.
    fn flow(&mut self, node: &Node, now: &Now) -> i64 {
        let mut from = now.start;
        let turns = node.get("timeContainer") == Some("seq");
        for child in node.nodes().filter(|n| matches!(n.name, "div" | "p")) {
            let Some(inner) = self.enter(child, now, from) else { continue };
            let end = if child.name == "p" { self.block(child, &inner) } else { self.flow(child, &inner) };
            if turns {
                from = end.min(inner.end);
            }
            if from == FOREVER || self.bytes > MOST_BYTES {
                break;
            }
        }
        if turns { from } else { now.end }
    }

    fn block(&mut self, node: &Node, now: &Now) -> i64 {
        let mut runs = Vec::new();
        let now = &if now.region == 0 { self.inside(0, now.clone()) } else { now.clone() };
        self.words(node, now, &mut runs);
        if runs.iter().any(|r| r.text.as_ref().is_some_and(|t| !t.trim().is_empty())) {
            // Rutan kan stå på orden i stället för på stycket. Då gäller den första.
            let inner = runs.iter().map(|r| r.region).find(|r| *r > 0).filter(|_| now.region == 0);
            let region = inner.unwrap_or(now.region);
            let align = now.looks.align.or(inner.and_then(|r| self.regions[r].looks.align));
            self.blocks.push(Block { runs, align, leftwards: now.looks.leftwards == Some(true), region, start: now.start, end: now.end });
        }
        now.end
    }

    fn words(&mut self, node: &Node, now: &Now, out: &mut Vec<Run>) {
        let mut from = now.start;
        let turns = node.get("timeContainer") == Some("seq");
        for child in &node.children {
            if self.bytes > MOST_BYTES {
                return;
            }
            self.bytes += size_of::<Run>();
            match child {
                // I en följd har ordens egna mellanrum ingen tid.
                Child::Text(text) if !turns => {
                    self.bytes += text.len();
                    let text = if now.looks.hidden == Some(true) { text.chars().map(|c| if c.is_whitespace() { c } else { ' ' }).collect() } else { text.to_string() };
                    out.push(Run { start: now.start, end: now.end, text: Some(text), style: now.style(), keep: now.keep, region: now.region });
                }
                Child::Node(n) if n.name == "br" => out.push(Run { start: now.start, end: now.end, text: None, style: Style::default(), keep: false, region: 0 }),
                // Läsanvisningar över orden får inte plats i raden.
                Child::Node(n) if n.name == "span" && !matches!(n.get("ruby"), Some("text" | "textContainer" | "delimiter")) => {
                    let Some(inner) = self.enter(n, now, from) else { continue };
                    self.words(n, &inner, out);
                    if turns {
                        from = inner.end;
                    }
                }
                _ => {}
            }
        }
    }

    fn cues(self) -> Vec<Cue> {
        let mut out: Vec<Cue> = Vec::new();
        let mut order: Vec<&Block> = self.blocks.iter().collect();
        order.sort_by_key(|b| b.region);
        let mut work = 0;
        for blocks in order.chunk_by(|a, b| a.region == b.region) {
            let place = |block: &Block| self.regions[block.region].place(block);
            let mut times: Vec<i64> = blocks.iter().flat_map(|b| [b.start, b.end].into_iter().chain(b.runs.iter().flat_map(|r| [r.start, r.end]))).collect();
            times.sort_unstable();
            times.dedup();
            // Styckena är i den ordning de ska stå, så tiderna söks var för sig.
            let mut coming: Vec<usize> = (0..blocks.len()).collect();
            coming.sort_by_key(|&n| std::cmp::Reverse(blocks[n].start));
            let mut here: Vec<usize> = Vec::new();
            let weights: Vec<usize> = blocks.iter().map(|b| b.runs.iter().map(|r| 16 + r.text.as_ref().map_or(0, String::len)).sum()).collect();
            let mut last = None;
            for pair in times.windows(2) {
                let (start, end) = (pair[0], pair[1]);
                here.retain(|&n| blocks[n].end > start);
                while let Some(n) = coming.pop_if(|n| blocks[*n].start <= start) {
                    if blocks[n].end > start {
                        here.insert(here.partition_point(|&h| h < n), n);
                    }
                }
                work += 1 + here.iter().map(|&n| weights[n]).sum::<usize>();
                if work > MOST_WORK || out.len() >= MOST_CUES {
                    break;
                }
                let mut lines: Vec<Line> = Vec::new();
                here.iter().for_each(|&n| lines.extend(blocks[n].lines(start)));
                let Some(&first) = here.iter().find(|_| !lines.is_empty()) else { continue };
                let text = Text { lines, place: place(blocks[first]), ..Text::default() };
                let end = Some(end).filter(|e| *e != FOREVER);
                if let Some(old) = last.and_then(|at: usize| out.get_mut(at)).filter(|c| c.end == Some(start) && matches!(&c.content, Content::Text(t) if *t == text)) {
                    old.end = end;
                    continue;
                }
                last = Some(out.len());
                out.push(Cue { start, end, content: Content::Text(text) });
            }
        }
        out.sort_by_key(|c| c.start);
        out
    }
}

/// Storleken när `new` står innanför `old`.
fn grow(old: Option<Size>, new: Option<Size>) -> Option<Size> {
    match (old, new) {
        (Some(Size::Times(a)), Some(Size::Times(b))) => Some(Size::Times(a * b)),
        (Some(Size::Part(a)), Some(Size::Times(b))) => Some(Size::Part(a * b)),
        (old, new) => new.or(old),
    }
}

impl Now {
    fn style(&self) -> Style {
        let fade = |c: Rgba| [c[0], c[1], c[2], (f32::from(c[3]) * self.opacity).round() as u8];
        let looks = &self.looks;
        let size = match self.size {
            Some(Size::Times(t)) => t * self.usual,
            Some(Size::Part(p)) => p / FROM_PART,
            None => self.usual,
        };
        Style {
            // Vitt är det som spelaren väljer själv.
            color: looks.color.map(fade).filter(|c| *c != [255; 4]).or(Some([255; 4]).map(fade).filter(|_| self.opacity < 1.0)),
            background: self.back.map(fade),
            outline: looks.outline.flatten().map(fade),
            bold: looks.bold == Some(true),
            italic: looks.italic == Some(true),
            underline: looks.underline == Some(true),
            strike: looks.strike == Some(true),
            font: looks.font.clone().filter(|f| !matches!(&f[..], "default" | "sansSerif" | "proportionalSansSerif" | "monospaceSansSerif")),
            size: Some(size).filter(|s| (s / USUAL - 1.0).abs() > 0.01),
            ..Style::default()
        }
    }
}

impl Block {
    /// Raderna som syns vid `time`.
    fn lines(&self, time: i64) -> Vec<Line> {
        let mut lines = Lines::default();
        // Ett mellanrum väntar tills det kommer något efter det, så att raden slutar rätt.
        let (mut space, mut begun) = (None, false);
        for run in self.runs.iter().filter(|r| r.start <= time && time < r.end) {
            let Some(text) = &run.text else {
                lines.new_line();
                (space, begun) = (None, false);
                continue;
            };
            for c in text.chars() {
                if run.keep {
                    match c {
                        '\n' => {
                            lines.new_line();
                            (space, begun) = (None, false);
                        }
                        '\r' => {}
                        c => {
                            lines.push(if c == '\t' { ' ' } else { c }, &run.style);
                            begun = true;
                        }
                    }
                } else if matches!(c, ' ' | '\t' | '\n' | '\r') {
                    space = space.or(Some(&run.style)).filter(|_| begun);
                } else {
                    if let Some(style) = space.take() {
                        lines.push(' ', style);
                    }
                    lines.push(c, &run.style);
                    begun = true;
                }
            }
        }
        lines.finish()
    }
}

impl Region {
    fn place(&self, block: &Block) -> Place {
        let looks = &self.looks;
        let (start, end) = if block.leftwards { (Align::End, Align::Start) } else { (Align::Start, Align::End) };
        let side = block.align.map(|a| match a {
            Side::Start => start,
            Side::End => end,
            Side::Left => Align::Start,
            Side::Center => Align::Center,
            Side::Right => Align::End,
        });
        if self.free {
            // Utan ruta är det spelaren som vet var texter ska ligga.
            let side = side.unwrap_or(Align::Center);
            return Place { horizontal: side, justify: side, ..Place::default() };
        }
        let side = side.unwrap_or(start);
        let (w, h) = looks.extent.unwrap_or((1.0, 1.0));
        let (w, h) = (w.clamp(0.0, 1.0), h.clamp(0.0, 1.0));
        let (x, y) = looks.origin.or(looks.position.map(|(x, y)| (x * (1.0 - w), y * (1.0 - h)))).unwrap_or((0.0, 0.0));
        let along = |from: f32, length: f32, align: Align| from + length * match align { Align::Start => 0.0, Align::Center => 0.5, Align::End => 1.0 };
        let down = looks.display.unwrap_or(Align::Start);
        match looks.writing.unwrap_or_default() {
            Writing::Horizontal => {
                let bottom = y + h;
                // Mot nederkanten får tittarens egen höjd gälla, och två rutor där krockar inte.
                let low = down == Align::End && bottom >= LOW;
                Place {
                    horizontal: side,
                    vertical: down,
                    justify: side,
                    x: Some(along(x, w, side)),
                    y: (!low).then(|| Height::Part(along(y, h, down))),
                    width: Some(w).filter(|w| *w > 0.0),
                    margins: (0.0, 0.0, if low { (1.0 - bottom).max(0.0) } else { 0.0 }),
                    writing: Writing::Horizontal,
                }
            }
            writing => {
                // Raderna börjar till höger när nästa ligger till vänster.
                let down = match (writing, down) {
                    (Writing::VerticalLeft, Align::Start) => Align::End,
                    (Writing::VerticalLeft, Align::End) => Align::Start,
                    (_, same) => same,
                };
                Place { horizontal: side, vertical: down, justify: side, x: Some(along(y, h, side)), y: Some(Height::Part(along(x, w, down))), width: Some(h).filter(|h| *h > 0.0), margins: (0.0, 0.0, 0.0), writing }
            }
        }
    }
}

/// Allt i en fil, i ordning efter tiden. En text utan slut syns tills något annat säger stopp.
pub fn file(text: &str) -> Vec<Cue> {
    let Some(tt) = xml::parse(text).filter(|n| n.name == "tt") else { return Vec::new() };
    let mut reader = Reader { rules: Rules::of(&tt), styles: HashMap::new(), regions: Vec::new(), names: HashMap::new(), blocks: Vec::new(), bytes: 0 };
    reader.head(&tt);
    let outside = Now {
        looks: Looks::default(), back: None, size: None, usual: reader.rules.usual(), opacity: 1.0, keep: tt.get("space") == Some("preserve"), region: 0, start: 0, end: FOREVER,
    };
    if let Some(body) = tt.child("body")
        && let Some(now) = reader.enter(body, &outside, 0)
    {
        reader.flow(body, &now);
    }
    reader.cues()
}

/// Ett prov i MP4 (ISO 14496-30): en hel fil, som gäller så länge provet varar. Tiderna i den
/// räknas från spårets början, och `at` är provets egen plats där. `start` och `end` är samma
/// stund i spelarens tid.
pub fn sample(text: &str, at: i64, start: i64, end: Option<i64>) -> Vec<Cue> {
    let cues = file(text);
    let length = end.map_or(FOREVER, |e| e.saturating_sub(start));
    let meets = |by: i64| {
        let (from, to) = (at.saturating_sub(by), at.saturating_sub(by).saturating_add(length));
        cues.iter().any(|c| c.start < to && c.end.is_none_or(|e| e > from))
    };
    // Några skriver i stället tiderna från provets egen början.
    let zero = if !cues.is_empty() && !meets(0) && meets(at) { start } else { start.saturating_sub(at) };
    let clip = |mut cue: Cue| {
        cue.start = cue.start.saturating_add(zero).max(start);
        cue.end = [cue.end.map(|e| e.saturating_add(zero)), end].into_iter().flatten().min();
        cue.end.is_none_or(|e| e > cue.start).then_some(cue)
    };
    cues.into_iter().filter_map(clip).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    const NAMES: &str = "xmlns=\"http://www.w3.org/ns/ttml\" xmlns:tts=\"http://www.w3.org/ns/ttml#styling\" xmlns:ttp=\"http://www.w3.org/ns/ttml#parameter\"";

    fn all(more: &str, head: &str, body: &str) -> Vec<Cue> {
        file(&format!("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<!-- en -->\n<tt {NAMES} {more}><head>{head}</head><body>{body}</body></tt>"))
    }

    fn text(cue: &Cue) -> &Text {
        let Content::Text(text) = &cue.content else { panic!("ingen text") };
        text
    }

    /// Början och slut i millisekunder, och raderna.
    fn rows(cues: &[Cue]) -> Vec<(i64, i64, String)> {
        let ms = |t: i64| (t + 45).div_euclid(90);
        cues.iter().map(|c| (ms(c.start), c.end.map_or(-1, ms), text(c).lines.iter().map(|l| l.plain()).collect::<Vec<_>>().join("|"))).collect()
    }

    fn row(start: i64, end: i64, text: &str) -> (i64, i64, String) {
        (start, end, text.into())
    }

    #[test]
    fn tider_i_alla_former() {
        let one = |more: &str, begin: &str| rows(&all(more, "", &format!("<div><p begin=\"{begin}\" dur=\"1s\">x</p></div>")))[0].0;
        let rates = "ttp:frameRate=\"25\" ttp:tickRate=\"10000000\"";
        for (more, begin, ms) in [
            ("", "00:01:02.500", 62_500), ("", "100:00:00", 360_000_000), ("", "1.5h", 5_400_000), ("", "2m", 120_000), ("", "1.25s", 1250), ("", "40ms", 40),
            (rates, "00:00:01:05", 1200), (rates, "50f", 2000), (rates, "15000000t", 1500),
            // Utan något sagt är det 30 bilder, och ett steg är en sekund.
            ("", "00:00:01:15", 1500), ("", "45f", 1500), ("", "3t", 3000),
            ("ttp:frameRate=\"30\"", "45t", 1500),
            ("ttp:frameRate=\"30\" ttp:subFrameRate=\"2\"", "00:00:01:15.1", 1517),
            // 24 bilder som går i 23,976: en timme blir 3,6 s längre.
            ("ttp:frameRate=\"24\" ttp:frameRateMultiplier=\"1000 1001\"", "86400f", 3_603_600),
            // Bilderna räknas i 30 men två nummer hoppas över varje minut, utom var tionde.
            ("ttp:frameRate=\"30\" ttp:frameRateMultiplier=\"1000 1001\" ttp:dropMode=\"dropNTSC\"", "01:00:00:00", 3_599_996),
        ] {
            assert_eq!(one(more, begin), ms, "{more} {begin}");
        }
        // Det som inte är en tid räknas som ingen.
        for wrong in ["x", "-3s", "1:2", "00:00:nan", "1e9s", "::", "5", "1.5parsec"] {
            assert_eq!(one("", wrong), 0, "{wrong}");
        }
        assert!(one("", "999999999999999999h") > 0);
    }

    #[test]
    fn tider_innanfor_varandra() {
        let body = "<div begin=\"10s\" end=\"20s\"><p begin=\"1s\" end=\"3s\">a</p><p begin=\"5s\" dur=\"60s\">b<span begin=\"1s\" end=\"2s\">!</span></p><p begin=\"11s\">aldrig</p></div>";
        assert_eq!(rows(&all("", "", body)), [row(11_000, 13_000, "a"), row(15_000, 16_000, "b"), row(16_000, 17_000, "b!"), row(17_000, 20_000, "b")]);
        // Efter varandra, och en utan slut.
        let body = "<div timeContainer=\"seq\"><p dur=\"1s\">a</p><p begin=\"1s\" dur=\"2s\">b</p><p>c</p><p>d</p></div>";
        assert_eq!(rows(&all("", "", body)), [row(0, 1000, "a"), row(2000, 4000, "b"), row(4000, -1, "c")]);
        // Två samtidigt i samma ruta står under varandra, i filens ordning.
        let body = "<div><p begin=\"2s\" end=\"4s\">a</p><p begin=\"1s\" end=\"3s\">b</p></div>";
        assert_eq!(rows(&all("", "", body)), [row(1000, 2000, "b"), row(2000, 3000, "a|b"), row(3000, 4000, "a")]);
    }

    #[test]
    fn mellanrum_och_rader() {
        let one = |more: &str, inside: &str| rows(&all(more, "", &format!("<div><p begin=\"0s\" end=\"1s\"{inside}</p></div>")))[0].2.clone();
        assert_eq!(one("", ">\n   Hej\t du \n  <br/>  <span> och </span>  <span>hej</span>\n "), "Hej du|och hej");
        assert_eq!(one("", " xml:space=\"preserve\"> a  b\n c"), " a  b| c");
        assert_eq!(one("xml:space=\"preserve\"", " xml:space=\"default\"> a  b "), "a b");
        assert_eq!(one("", ">&lt;i&gt; &amp;amp; &#229;&#xE4;<![CDATA[<&]]><!-- nej --><metadata>nej</metadata>"), "<i> &amp; åä<&");
    }

    #[test]
    fn stilar_arvs_och_laggs_pa_varandra() {
        let head = "<styling><initial tts:color=\"yellow\"/><style xml:id=\"grund\" tts:fontStyle=\"italic\" tts:color=\"#ff000080\"/><style xml:id=\"mer\" style=\"grund\" tts:fontWeight=\"bold\"/>\
            <style xml:id=\"a\" style=\"b\"/><style xml:id=\"b\" style=\"a\" tts:textDecoration=\"underline\"/></styling>";
        let body = "<div style=\"mer\"><p begin=\"0s\" end=\"1s\">x<span tts:color=\"rgb(0,255,0)\" tts:fontStyle=\"normal\" tts:backgroundColor=\"black\">y</span><span style=\"a\" tts:textOutline=\"blue 2px\">z</span></p></div><div><p begin=\"2s\" end=\"3s\">v</p></div>";
        let cues = all("", head, body);
        let styles: Vec<_> = cues.iter().flat_map(|c| &text(c).lines[0].spans).map(|s| (&s.text[..], s.style.clone())).collect();
        let usual = Style { color: Some([255, 0, 0, 128]), bold: true, italic: true, ..Style::default() };
        assert_eq!(styles[0], ("x", usual.clone()));
        assert_eq!(styles[1], ("y", Style { color: Some([0, 255, 0, 255]), italic: false, background: Some([0, 0, 0, 255]), ..usual.clone() }));
        assert_eq!(styles[2], ("z", Style { underline: true, outline: Some([0, 0, 255, 255]), ..usual }));
        assert_eq!(styles[3].1.color, Some([255, 255, 0, 255]), "det som gäller när inget är sagt");
        // Storlekar räknas på varandra: halva av det dubbla är det vanliga.
        let size = |p: &str, span: &str| text(&all("", "", &format!("<div><p begin=\"0s\" end=\"1s\" tts:fontSize=\"{p}\"><span tts:fontSize=\"{span}\">x</span></p></div>"))[0]).lines[0].spans[0].style.size;
        assert_eq!((size("200%", "50%"), size("1c", "100%")), (None, None));
        assert!((size("200%", "100%").unwrap() / USUAL - 2.0).abs() < 0.01);
    }

    #[test]
    fn rutor() {
        let head = "<layout><region xml:id=\"ner\" tts:origin=\"10% 80%\" tts:extent=\"80% 15%\" tts:displayAlign=\"after\" tts:textAlign=\"center\"/>\
            <region xml:id=\"upp\"><style tts:origin=\"320px 72px\" tts:extent=\"640px 144px\" tts:textAlign=\"left\"/></region>\
            <region xml:id=\"rutor\" tts:origin=\"16c 3c\" tts:extent=\"8c 3c\" tts:displayAlign=\"center\" tts:textAlign=\"end\"/><region xml:id=\"borta\" tts:display=\"none\"/></layout>";
        let p = |region: &str| format!("<p begin=\"0s\" end=\"1s\" region=\"{region}\">{region}</p>");
        let cues = all("tts:extent=\"1280px 720px\"", head, &format!("<div>{}</div>", ["ner", "upp", "rutor", "borta", "okänd"].map(p).concat()));
        let find = |name: &str| cues.iter().find(|c| text(c).lines[0].plain() == name).map(|c| text(c).place);
        let near = |a: Option<f32>, b: f32| a.is_some_and(|a| (a - b).abs() < 0.001);
        let part = |p: &Place| if let Some(Height::Part(y)) = p.y { Some(y) } else { None };
        let ner = find("ner").unwrap();
        assert!(near(ner.x, 0.5) && ner.y.is_none() && (ner.margins.2 - 0.05).abs() < 0.001 && ner.horizontal == Align::Center && ner.vertical == Align::End, "{ner:?}");
        let upp = find("upp").unwrap();
        assert!(near(upp.x, 0.25) && near(part(&upp), 0.1) && near(upp.width, 0.5) && (upp.horizontal, upp.vertical) == (Align::Start, Align::Start), "{upp:?}");
        let rutor = find("rutor").unwrap();
        assert!(near(rutor.x, 0.75) && near(part(&rutor), 0.3) && (rutor.horizontal, rutor.vertical) == (Align::End, Align::Center), "{rutor:?}");
        assert!(find("borta").is_none());
        assert!(find("okänd").unwrap().y.is_none());
    }

    #[test]
    fn delar_av_en_film() {
        let doc = |body: &str| format!("<tt {NAMES}><body><div>{body}</div></body></tt>");
        let long = doc("<p begin=\"9s\" end=\"13s\">x</p><p begin=\"30s\" end=\"31s\">annan</p>");
        let s = SECOND;
        // Tiderna räknas från spårets början, och spelarens klocka visar tre sekunder mer.
        assert_eq!(rows(&sample(&long, 10 * s, 13 * s, Some(15 * s))), [row(13_000, 15_000, "x")]);
        assert_eq!(rows(&sample(&long, 8 * s, 8 * s, None)), [row(9000, 13_000, "x"), row(30_000, 31_000, "annan")]);
        assert!(sample(&long, 14 * s, 14 * s, Some(16 * s)).is_empty());
        // Räknade från provets egen början.
        let own = doc("<p begin=\"0.5s\" end=\"1s\">x</p>");
        assert_eq!(rows(&sample(&own, 100 * s, 103 * s, Some(105 * s))), [row(103_500, 104_000, "x")]);
        // Sedan 1970, som i en sändning.
        let since = doc("<p begin=\"497222:13:20.000\" end=\"497222:13:21.000\">x</p>");
        assert_eq!(rows(&sample(&since, 1_790_000_000 * s, 7 * s, Some(9 * s))), [row(7000, 8000, "x")]);
        // Utan tider gäller det så länge provet varar.
        assert_eq!(rows(&sample(&doc("<p>x</p>"), 100 * s, 5 * s, Some(7 * s))), [row(5000, 7000, "x")]);
    }

    #[test]
    fn skadat_och_elakt_tar_slut() {
        let good = format!("<tt {NAMES}><head><styling><style xml:id=\"a\" style=\"a a a\" tts:color=\"red\"/></styling></head><body><div><p begin=\"0s\" end=\"1s\" style=\"a\">Hej <span>då</span></p></div></body></tt>");
        assert_eq!(file(&good).len(), 1);
        for end in (0..good.len()).filter(|&n| good.is_char_boundary(n)) {
            let _ = file(&good[..end]);
        }
        let mut seed = 7u32;
        for _ in 0..3000 {
            let mut data = good.clone().into_bytes();
            for _ in 0..4 {
                seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                let at = (seed >> 8) as usize % data.len();
                data[at] = b"<>/=\"'& :a0%#;\xff"[(seed >> 4) as usize % 15];
            }
            let _ = file(&String::from_utf8_lossy(&data));
        }
        let begun = std::time::Instant::now();
        // Entiteter som blir många: de byts aldrig ut.
        let laughs = "<!DOCTYPE tt [<!ENTITY a \"hahahaha\"><!ENTITY b \"&a;&a;&a;&a;&a;&a;&a;&a;\">]>";
        assert_eq!(rows(&file(&format!("{laughs}<tt><body><div><p begin=\"0s\" end=\"1s\">&b;x</p></div></body></tt>"))).len(), 1);
        // Djupt, många som pekar på varandra, många samtidigt och många tider i en rad.
        let _ = file(&format!("<tt><body>{}", "<div>".repeat(2_000_000)));
        let styles: String = (0..3000).map(|n| format!("<style xml:id=\"{n}\" style=\"{} {} {}\"/>", n + 1, n + 2, n + 3)).collect();
        let _ = all("", &format!("<styling>{styles}</styling>"), "<div><p style=\"0\" begin=\"0s\" end=\"1s\">x</p></div>");
        let stairs: String = (0..60_000).map(|n| format!("<p begin=\"{n}ms\" end=\"100000s\">x</p>")).collect();
        let _ = all("", "", &format!("<div>{stairs}</div>"));
        let spans: String = (0..60_000).map(|n| format!("<span begin=\"{n}ms\">x</span>")).collect();
        let _ = all("", "", &format!("<div><p>{spans}</p></div>"));
        println!("elakt: {:?}", begun.elapsed());
        assert!(begun.elapsed().as_secs() < 20, "{:?}", begun.elapsed());
    }
}
