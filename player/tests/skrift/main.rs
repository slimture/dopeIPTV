//! Text in all languages, compared with HarfBuzz, FriBidi and FreeType if they are on the computer.
//! Tests that lack tools or fonts are skipped.
use dopeplayer::draw::font::{Face, Font};
use dopeplayer::draw::fonts::{Fonts, Part, Region};
use dopeplayer::draw::layout::u32_at;
use dopeplayer::draw::script::Flow;
use dopeplayer::draw::{bidi, script, unicode};
use std::io::Write;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

#[path = "../common/tid.rs"]
mod tid;

/// Runs the reference. Nothing if Python or the library is missing.
fn facit(what: &str, input: String) -> Option<Vec<String>> {
    let command = Command::new("python3")
        .args(["-I", "-c", include_str!("facit.py"), what])
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn();
    let Ok(mut child) = command else {
        println!("hoppar över: python3 saknas");
        return None;
    };
    let mut stdin = child.stdin.take().unwrap();
    let writer = std::thread::spawn(move || stdin.write_all(input.as_bytes()));
    let out = child.wait_with_output().unwrap();
    let _ = writer.join();
    if out.status.code() == Some(77) {
        println!("hoppar över: biblioteket för {what} saknas");
        return None;
    }
    assert!(out.status.success(), "facit för {what} gick inte att köra");
    Some(String::from_utf8(out.stdout).unwrap().lines().map(String::from).collect())
}

fn codes(text: &[char]) -> String {
    text.iter().map(|&c| format!("{:x}", c as u32)).collect::<Vec<_>>().join(" ")
}

/// How long a broken font may take.
const SLOWEST: Duration = Duration::from_millis(1500);

struct Random(u32);

impl Random {
    fn next(&mut self, most: usize) -> usize {
        self.0 = self.0.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        (self.0 >> 8) as usize % most
    }
}

/// Language, script, font and how large a part of the texts may differ.
const LANGUAGES: &[(&str, &str, &str, f32)] = &[
    ("sv", "", "noto/NotoSans-Regular.ttf", 0.0),
    ("vi", "", "noto/NotoSans-Regular.ttf", 0.0),
    ("el", "Greek", "noto/NotoSans-Regular.ttf", 0.0),
    ("ru", "Cyrillic", "noto/NotoSans-Regular.ttf", 0.0),
    ("sv", "", "liberation/LiberationSans-Regular.ttf", 0.0),
    ("sv", "", "gsfonts/NimbusSans-Regular.otf", 0.0),
    ("sv", "", "TTF/DejaVuSans.ttf", 0.0),
    ("ar", "Arabic", "noto/NotoSansArabic-Regular.ttf", 0.0),
    ("fa", "Arabic", "noto/NotoSansArabic-Regular.ttf", 0.0),
    ("ar", "Arabic", "noto/NotoNaskhArabic-Regular.ttf", 0.0),
    ("ar", "Arabic", "TTF/DejaVuSans.ttf", 0.0),
    ("ur", "Arabic", "noto/NotoNastaliqUrdu-Regular.ttf", 0.0),
    ("he", "Hebrew", "noto/NotoSansHebrew-Regular.ttf", 0.0),
    ("th", "Thai", "noto/NotoSansThai-Regular.ttf", 0.0),
    ("lo", "Lao", "noto/NotoSansLao-Regular.ttf", 0.0),
    ("hi", "Devanagari", "noto/NotoSansDevanagari-Regular.ttf", 0.0),
    ("mr", "Devanagari", "noto/NotoSansDevanagari-Regular.ttf", 0.0),
    ("ne", "Devanagari", "noto/NotoSansDevanagari-Regular.ttf", 0.0),
    ("bn", "Bengali", "noto/NotoSansBengali-Regular.ttf", 0.0),
    ("pa", "Gurmukhi", "noto/NotoSansGurmukhi-Regular.ttf", 0.0),
    ("gu", "Gujarati", "noto/NotoSansGujarati-Regular.ttf", 0.0),
    ("or", "Oriya", "noto/NotoSansOriya-Regular.ttf", 0.001),
    ("ta", "Tamil", "noto/NotoSansTamil-Regular.ttf", 0.0),
    ("te", "Telugu", "noto/NotoSansTelugu-Regular.ttf", 0.0),
    ("kn", "Kannada", "noto/NotoSansKannada-Regular.ttf", 0.001),
    ("ml", "Malayalam", "noto/NotoSansMalayalam-Regular.ttf", 0.001),
    ("si", "Sinhala", "noto/NotoSansSinhala-Regular.ttf", 0.001),
    ("km", "Khmer", "noto/NotoSansKhmer-Regular.ttf", 0.0),
    ("my", "Myanmar", "noto/NotoSansMyanmar-Regular.ttf", 0.0),
    ("ka", "Georgian", "noto/NotoSansGeorgian-Regular.ttf", 0.0),
    ("am", "Ethiopic", "noto/NotoSansEthiopic-Regular.ttf", 0.0),
    ("bo", "Tibetan", "noto/NotoSerifTibetan-Regular.ttf", 0.0),
    ("ja", "CJK", "noto-cjk/NotoSansCJK-Regular.ttc", 0.0),
];

fn number(name: &str) -> usize {
    script::SCRIPTS.iter().position(|s| s.name == name).unwrap()
}

fn shaped(font: &Font, text: &[char], number: usize, rtl: bool) -> String {
    let items = script::shape(font, text, &script::forms(text), number, None, if rtl { Flow::Left } else { Flow::Right });
    items.iter().map(|i| format!("{},{},{},{}", i.glyph, i.advance, i.x, i.y)).collect::<Vec<_>>().join(" ")
}

/// Real texts from the translations of programs must get the same glyphs in the same place.
#[test]
fn formerna_ar_de_samma_som_i_harfbuzz() {
    const EACH: usize = 1500;
    let asked: String = LANGUAGES.iter().map(|l| format!("{} {EACH}\n", l.0)).collect();
    let Some(words) = facit("words", asked) else { return };
    let mut input = String::new();
    let mut ours: Vec<Vec<(String, String)>> = Vec::new();
    for (&(language, name, file, _), texts) in LANGUAGES.iter().zip(&words) {
        let (path, number) = (format!("/usr/share/fonts/{file}"), number(name));
        let mut rows = Vec::new();
        if let Some(font) = Font::open(&path, 0) {
            let dense = name == "CJK";
            let rtl = matches!(name, "Arabic" | "Hebrew");
            for text in texts.split('\t') {
                let text: Vec<char> = text.chars().filter(|c| !c.is_control()).collect();
                // One script at a time, as when the line is split up.
                let own = |&c: &char| script::script_of(c).is_none_or(|s| s == number) && c != '\u{640}' || dense;
                let text: Vec<char> = text.into_iter().filter(own).collect();
                let first = text.iter().find_map(|&c| script::script_of(c));
                let number = first.filter(|_| dense).unwrap_or(number);
                if first == Some(number) && text.iter().all(|&c| font.glyph(c).is_some() || unicode::hidden(c)) {
                    input += &format!("{path}\t0\t{}\t\t{}\n", u8::from(rtl), codes(&text));
                    rows.push((text.iter().collect(), shaped(&font, &text, number, rtl)));
                }
            }
        }
        if rows.is_empty() {
            println!("{language} {file}: hoppas över, typsnitt eller texter saknas");
        }
        ours.push(rows);
    }
    let Some(right) = facit("shape", input) else { return };
    let mut right = right.iter();
    let mut bad = Vec::new();
    let show: usize = std::env::var("VISA").ok().and_then(|v| v.parse().ok()).unwrap_or(0);
    for (&(language, _, file, most), rows) in LANGUAGES.iter().zip(&ours) {
        let wrong: Vec<_> = rows.iter().filter_map(|(text, own)| Some((text, own, right.next()?)).filter(|w| w.1 != w.2)).collect();
        if !rows.is_empty() {
            println!("{language} {file}: {} av {} texter skiljer", wrong.len(), rows.len());
        }
        let mut wrong_sorted = wrong.clone();
        wrong_sorted.sort_by_key(|w| w.0.len());
        for (text, own, right) in wrong_sorted.iter().take(show) {
            println!("  {text}  {}\n    vår   {own}\n    facit {right}", codes(&text.chars().collect::<Vec<_>>()));
        }
        if wrong.len() as f32 > most * rows.len() as f32 {
            bad.push(language);
        }
    }
    assert!(bad.is_empty(), "{bad:?}");
}

#[test]
fn riktningen_ar_den_samma_som_i_fribidi() {
    let mut random = Random(5);
    let common: Vec<char> = "abc אבג دخل 123 ٤٥٦ ۷۸ ()[]<>{}«» .,:;!?-+/%$€#\u{5b0}\u{64b}\u{301}\u{300}  \u{200e}\u{200f}\u{61c}\u{200d}\u{2329}\u{3009}".chars().collect();
    let steering: Vec<char> = "\u{202a}\u{202b}\u{202c}\u{202d}\u{202e}\u{2066}\u{2067}\u{2068}\u{2069}\t".chars().collect();
    let mut texts: Vec<Vec<char>> = ["הוא אמר \"Hello, world!\" ב-1999.", "סרט (2004) - חלק 2", "abc (אבג) def", "قال 50% و 3-4", "- שלום!", "", "123", "1+2=3 א"]
        .iter()
        .map(|t| t.chars().collect())
        .filter(|t: &Vec<char>| !t.is_empty())
        .collect();
    for n in 0..20_000 {
        let mut one = |_| {
            if n % 3 == 0 && random.next(4) == 0 { steering[random.next(steering.len())] } else { common[random.next(common.len())] }
        };
        texts.push((0..1 + n % 24).map(&mut one).collect());
    }
    let input: String = texts.iter().map(|t| codes(t) + "\n").collect();
    let Some(right) = facit("bidi", input) else { return };
    let mut wrong = 0;
    for (text, right) in texts.iter().zip(&right) {
        let (whole, levels) = bidi::levels(text);
        let own = format!("{whole} {}", levels.iter().map(u8::to_string).collect::<Vec<_>>().join(" "));
        if own != *right {
            wrong += 1;
            if wrong < 10 {
                println!("{:?}\n  vår   {own}\n  facit {right}", text.iter().collect::<String>());
            }
        }
    }
    println!("{wrong} av {} skiljer", texts.len());
    // The five have a loose mark next to a bracket, which FriBidi then does not see. ICU gives the same
    // answer as we do (tested by hand).
    assert!(wrong <= 5, "{wrong}");
}

/// The outlines, drawn without hinting in both.
#[test]
fn tecknen_ser_ut_som_i_freetype() {
    let files = [
        ("noto-cjk/NotoSansCJK-Regular.ttc", 2, "国語한글，ー、骨"),
        ("noto-cjk/NotoSerifCJK-Bold.ttc", 0, "国語한글鬱"),
        ("gsfonts/NimbusRoman-Italic.otf", 0, "AÅgé8@&ßQ"),
        ("gsfonts/Z003-MediumItalic.otf", 0, "AÅgé8@&ßQ"),
        ("noto/NotoSans-Regular.ttf", 0, "AÅgé8@&ßQ"),
        ("Adwaita/AdwaitaSans-Regular.ttf", 0, "AÅgé8@&ßQ"),
        ("noto/NotoNastaliqUrdu-Regular.ttf", 0, "ابج"),
        ("variabelt", 0, "A"),
    ];
    let made = format!("{}/variabelt.otf", env!("CARGO_TARGET_TMPDIR"));
    std::fs::write(&made, variable()).unwrap();
    let mut random = Random(3);
    let (mut input, mut ours) = (String::new(), Vec::new());
    for (file, face, text) in files {
        let path = if file == "variabelt" { made.clone() } else { format!("/usr/share/fonts/{file}") };
        let Some(font) = Font::open(&path, face) else {
            println!("{file}: hoppas över, saknas");
            continue;
        };
        let known: Vec<u16> = text.chars().filter_map(|c| font.glyph(c)).collect();
        let first = known[0];
        let others: Vec<u16> = (0..if file == "variabelt" { 0 } else { 60 }).map(|_| (random.next(usize::from(first) + 300)) as u16).collect();
        for glyph in known.into_iter().chain(others) {
            for size in [24, 61] {
                input += &format!("{path}\t{face}\t{size}\t{glyph}\n");
                ours.push((file, glyph, size, font.draw(glyph, size as f32, 0.0, 0.0)));
            }
        }
    }
    let Some(right) = facit("glyph", input) else { return };
    let (mut worst, mut count) = (0.0f32, 0);
    for ((file, glyph, size, own), right) in ours.iter().zip(&right) {
        let mut parts = right.split(' ');
        let mut next = || parts.next().unwrap_or("");
        let (left, top, width) = (next().parse::<i32>().unwrap(), next().parse::<i32>().unwrap(), next().parse::<usize>().unwrap());
        let hex = next();
        let cover: Vec<u8> = (0..hex.len() / 2).map(|n| u8::from_str_radix(&hex[2 * n..2 * n + 2], 16).unwrap()).collect();
        let at = |x: i32, y: i32, l: i32, t: i32, w: usize, d: &[u8]| {
            let (x, y) = (x - l, y - t);
            if x < 0 || y < 0 || x as usize >= w { 0 } else { d.get(y as usize * w + x as usize).copied().unwrap_or(0) }
        };
        let (mut off, mut ink) = (0u32, 1u32);
        for y in top.min(own.top) - 1..top + 200 {
            for x in left.min(own.left) - 1..left + 200 {
                let (a, b) = (at(x, y, own.left, own.top, own.width, &own.cover), at(x, y, left, top, width, &cover));
                off += u32::from(a.abs_diff(b));
                ink += u32::from(b);
            }
        }
        assert!(*file != "variabelt" || ink > 20_000, "facit ritade inget");
        let part = off as f32 / ink.max(2000) as f32;
        worst = worst.max(part);
        count += 1;
        assert!(part < 0.06, "{file} form {glyph} i storlek {size}: {:.1} % fel, {} mot {ink}", part * 100.0, own.cover.len());
    }
    println!("{count} former, störst skillnad {:.2} % av täckningen", worst * 100.0);
}

/// A small font of our own in CFF2, with numbers for two variants of each glyph. Such fonts are not on
/// all computers.
fn variable() -> Vec<u8> {
    let long = |n: usize| [&[29], &(n as u32).to_be_bytes()[..]].concat();
    let list = |parts: &[&[u8]]| {
        let mut out = (parts.len() as u32).to_be_bytes().to_vec();
        out.push(1);
        let ends = parts.iter().scan(1, |at, p| Some(std::mem::replace(at, *at + p.len() as u8)));
        out.extend(ends.chain([1 + parts.iter().map(|p| p.len()).sum::<usize>() as u8]));
        out.extend(parts.concat());
        out
    };
    let n = |v: i32| if v.abs() <= 107 { vec![(v + 139) as u8] } else { [&[28], &(v as i16).to_be_bytes()[..]].concat() };
    let code = |parts: &[(&[i32], u8)]| parts.iter().flat_map(|(v, op)| v.iter().flat_map(|&v| n(v)).chain([*op]).collect::<Vec<_>>()).collect::<Vec<u8>>();
    // Start point with differences, a curve, a piece as several parts and a straight line.
    let shape = code(&[
        (&[100, 50, 9, 80, -70, 30, 2], 16), (&[], 21), (&[300, 0, 40, 90, 1], 16), (&[], 6),
        (&[0, 200, 100, 200, -150, 100], 8), (&[-107], 10), (&[-150, -40, -30, -60], 5),
    ]);
    let glyphs = list(&[&[], &shape]);
    let shared = list(&[&code(&[(&[-60, 50, -60, 20, -80, -100], 8), (&[-40, 20, -20, -30], 26)])]);
    let store = [
        &[0, 1, 0, 0, 0, 12, 0, 1, 0, 0, 0, 28][..], &[0, 1, 0, 2, 0, 0, 64, 0, 64, 0, 192, 0, 192, 0, 0, 0],
        &[0, 0, 0, 0, 0, 2, 0, 0, 0, 1],
    ].concat();
    let head = [&[2, 0, 5, 0, 19][..]].concat();
    let start = head.len() + 19 + 4;
    let store = [&(store.len() as u16).to_be_bytes()[..], &store].concat();
    let glyphs_at = start + store.len();
    let private_at = glyphs_at + glyphs.len();
    let private = [long(6), vec![19]].concat();
    let groups_at = private_at + private.len() + shared.len();
    let groups = list(&[&[long(private.len()), long(private_at), vec![18]].concat()]);
    let top = [long(glyphs_at), vec![17], long(groups_at), vec![12, 36], long(start), vec![24]].concat();
    let cff = [head, top, vec![0; 4], store, glyphs, private, shared, groups].concat();
    let words = |v: &[u16]| v.iter().flat_map(|v| v.to_be_bytes()).collect::<Vec<u8>>();
    let tables: [(&[u8; 4], Vec<u8>); 6] = [
        (b"CFF2", cff),
        (b"cmap", words(&[0, 1, 3, 10, 0, 12, 12, 0, 0, 28, 0, 0, 0, 1, 0, 65, 0, 65, 0, 1])),
        (b"head", words(&[1, 0, 1, 0, 0, 0, 0x5f0f, 0x3cf5, 0, 1000, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1000, 1000, 0, 8, 2, 0, 0])),
        (b"hhea", words(&[1, 0, 800, 0xff38, 0, 600, 0, 0, 600, 1, 0, 0, 0, 0, 0, 0, 0, 1])),
        (b"hmtx", words(&[600, 0, 0])),
        (b"maxp", words(&[0, 0x5000, 2])),
    ];
    let mut out = [&b"OTTO"[..], &words(&[6, 64, 2, 32])].concat();
    let mut at = 12 + 16 * tables.len();
    for (name, data) in &tables {
        out.extend([&name[..], &[0; 4], &(at as u32).to_be_bytes(), &(data.len() as u32).to_be_bytes()].concat());
        at += data.len().next_multiple_of(4);
    }
    for (_, data) in tables {
        out.extend(&data);
        out.resize(out.len().next_multiple_of(4), 0);
    }
    out
}

/// Damages the tables that control everything, and leaves the rest alone. Nothing may crash, hang or
/// take much memory.
#[test]
fn trasiga_typsnitt_kraschar_inte() {
    let files = [
        ("noto/NotoSans-Regular.ttf", "AÅgé8@fi a\u{301}VA", 0),
        ("noto/NotoSansArabic-Regular.ttf", "السلام عليكم لا إله مُحَمَّد", 5),
        ("noto/NotoNastaliqUrdu-Regular.ttf", "السلام علیکم پاکستان", 5),
        ("noto/NotoSansDevanagari-Regular.ttf", "हिन्दी र्कि क्षत्रिय श्रृंखला", 9),
        ("noto/NotoSansMalayalam-Regular.ttf", "മലയാളം പ്രായ്രി ക്രി", 17),
        ("noto/NotoSansMyanmar-Regular.ttf", "မြန်မာ င်္ကြေး", 22),
        ("noto/NotoSansThai-Regular.ttf", "น้ำ ที่นี่ ผู้", 19),
        ("gsfonts/NimbusSans-Regular.otf", "AÅgé8@fi VA", 0),
        ("gsfonts/Z003-MediumItalic.otf", "AÅgé8@fi VA", 0),
        ("variabelt", "AAA", 0),
        ("noto-cjk/NotoSansCJK-Regular.ttc", "国語、한글ab", 39),
    ];
    // More rounds if needed: VARV=20000 cargo test --test skrift trasiga
    let times = std::env::var("VARV").ok().and_then(|v| v.parse().ok()).unwrap_or(400);
    let rounds = move |file: &str| if file.contains("CJK") { times / 10 } else { times };
    let threads: Vec<_> = files.into_iter().map(|file| std::thread::spawn(move || damage(file, rounds(file.0)))).collect();
    let slowest = threads.into_iter().map(|t| t.join().unwrap()).max().unwrap();
    println!("långsammast {slowest:?}");
    assert!(slowest < SLOWEST.mul_f64(tid::times()), "{slowest:?}");
}

fn damage((file, text, script): (&str, &str, usize), times: usize) -> Duration {
    let read = if file == "variabelt" { Ok(variable()) } else { std::fs::read(format!("/usr/share/fonts/{file}")) };
    let Ok(whole) = read else {
        println!("{file}: hoppas över, saknas");
        return Duration::ZERO;
    };
    let text: Vec<char> = text.chars().collect();
    let base = if whole.starts_with(b"ttcf") { u32_at(&whole, 12).unwrap() } else { 0 };
    let count = usize::from(whole[base + 5]);
    let table = |n: usize| (u32_at(&whole, base + 12 + 16 * n + 8).unwrap(), u32_at(&whole, base + 12 + 16 * n + 12).unwrap());
    let mut random = Random(7);
    let mut slowest = Duration::ZERO;
    for round in 0..times {
        let mut data = whole.clone();
        for _ in 0..1 + random.next(if round % 2 == 0 { 8 } else { 200 }) {
            let (at, size) = if random.next(20) == 0 { (base, 12 + 16 * count) } else { table(random.next(count)) };
            // Mostly in the beginning of the table, where everything else is pointed out.
            let at = at + if random.next(2) == 0 { random.next(size.min(300)) } else { random.next(size) };
            data[at] = [0, 1, 255, random.next(256) as u8][random.next(4)];
        }
        data.truncate(if random.next(6) == 0 { random.next(whole.len()) } else { whole.len() });
        let start = Instant::now();
        if let Some(font) = Font::new(data) {
            for item in script::shape(&font, &text, &script::forms(&text), script, None, if script == 5 { Flow::Left } else { Flow::Right }) {
                font.draw(item.glyph, 30.0, 0.0, 0.0);
            }
        }
        slowest = slowest.max(start.elapsed());
        if start.elapsed() > SLOWEST / 8 {
            println!("{file}, varv {round}: {:?}", start.elapsed());
        }
    }
    slowest
}

/// Random characters from all scripts: nothing crashes, and each character belongs to exactly one
/// group, in order.
#[test]
fn varje_tecken_hamnar_i_en_grupp() {
    let mut fonts = Fonts::system().unwrap();
    let mut random = Random(11);
    let starts = [0x20, 0x300, 0x590, 0x600, 0x640, 0x700, 0x900, 0x980, 0xa00, 0xb00, 0xb80, 0xc00, 0xc80, 0xd00, 0xd80, 0xe00, 0xe80, 0xf00, 0x1000, 0x1100, 0x1780, 0x1800, 0x2000, 0x2060, 0x3040, 0x4e00, 0xac00, 0xfe00, 0x1f300];
    let start = Instant::now();
    for _ in 0..4000 {
        let block = starts[random.next(starts.len())];
        let one = |random: &mut Random| {
            let from = if random.next(8) == 0 { starts[random.next(starts.len())] } else { block };
            char::from_u32((from + random.next(0x80)) as u32).filter(|c| !c.is_control()).unwrap_or(' ')
        };
        let text: Vec<char> = (0..1 + random.next(30)).map(|_| one(&mut random)).collect();
        let half = random.next(text.len());
        let face = Face { bold: random.next(4) == 0, italic: false };
        let parts = [Part { end: half, size: 20.0, face }, Part { end: text.len(), size: 30.0, face: Face::default() }];
        let mut pieces = Vec::new();
        let (_, clusters) = fonts.line(&text, &parts, None, &mut pieces);
        let mut at = 0;
        for c in &clusters {
            // Only characters that are never visible may drop out.
            let gone = text[at..c.text.start.max(at)].iter().all(|&c| unicode::hidden(c));
            assert!(gone && c.text.start >= at && c.text.end > c.text.start && c.advance.is_finite(), "{:?} {clusters:?}", text.iter().collect::<String>());
            at = c.text.end;
        }
        let hidden = text[at..].iter().all(|&c| unicode::hidden(c));
        assert!(hidden, "{:?} {clusters:?}", text.iter().collect::<String>());
    }
    println!("{:?}", start.elapsed());
}

#[test]
fn landet_syns_pa_sprak_och_text() {
    let mut fonts = Fonts::system().unwrap();
    let mut seen = |text: &str| {
        fonts.width(text, 20.0);
        fonts.region()
    };
    assert_eq!(seen("今日は"), Region::Japan);
    // A line without a clue changes nothing.
    assert_eq!(seen("今日"), Region::Japan);
    assert_eq!(seen("안녕"), Region::Korea);
    assert_eq!(seen("让我们说话"), Region::China);
    assert_eq!(seen("讓我們說話"), Region::Taiwan);
    fonts.language(Some("jpn"));
    fonts.width("让我们说话", 20.0);
    assert_eq!(fonts.region(), Region::Japan);
    fonts.language(Some("zh-Hant"));
    assert_eq!(fonts.region(), Region::Taiwan);
    fonts.language(Some("sv"));
    fonts.width("让我们说话", 20.0);
    assert_eq!(fonts.region(), Region::China);
}
