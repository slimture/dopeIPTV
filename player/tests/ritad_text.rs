//! The subtitles as they are drawn: place, line breaking, colors, size and time.
use dopeplayer::demux::{Codec, Packet, PageKind, TextPage, Track};
use dopeplayer::draw::font::Fonts;
use dopeplayer::draw::subtitles::Subtitles;
use dopeplayer::text::{Align, Bitmap, Content, Cue, Decoder, Height, Line, Look, Part, Place, Rgba, Span, Style, Text, Timeline, Writing};
use std::time::Instant;

#[allow(dead_code)]
#[path = "common/cc.rs"]
mod cc;
#[path = "common/tid.rs"]
mod tid;

fn plain(text: &str) -> Text {
    let line = |l: &str| Line { spans: vec![Span { text: l.into(), style: Style::default() }], cell: None };
    Text { lines: text.split('\n').map(line).collect(), ..Text::default() }
}

fn placed(text: &str, place: Place) -> Cue {
    cue(Content::Text(Text { place, ..plain(text) }))
}

fn cue(content: Content) -> Cue {
    Cue { start: 0, end: None, content }
}

fn painter() -> Subtitles {
    Subtitles::new(Fonts::system().unwrap())
}

const RED: Rgba = [255, 0, 0, 255];
const YELLOW: Rgba = [255, 255, 0, 255];
const BLACK: Rgba = [0, 0, 0, 255];

fn teletext(rows: &[(u8, u8, &str, Rgba)], tall: bool) -> Cue {
    let line = |&(row, column, text, color): &(u8, u8, &str, Rgba)| {
        let style = Style { color: Some(color), background: Some(BLACK), double_height: tall, ..Style::default() };
        Line { spans: vec![Span { text: text.into(), style }], cell: Some((row, column)) }
    };
    cue(Content::Text(Text { lines: rows.iter().map(line).collect(), ..Text::default() }))
}

/// Writes pictures to look at, if `BILDER` points out a folder.
#[test]
fn bilder() {
    let Ok(folder) = std::env::var("BILDER") else { return };
    let mut s = painter();
    let styled = |text: &str, style: Style| Span { text: text.into(), style };
    let mixed = Text {
        lines: vec![Line {
            spans: vec![
                styled("Vanlig, ", Style::default()),
                styled("kursiv, ", Style { italic: true, ..Style::default() }),
                styled("fet, ", Style { bold: true, color: Some(YELLOW), ..Style::default() }),
                styled("understruken", Style { underline: true, ..Style::default() }),
                styled(" och ", Style::default()),
                styled("struken", Style { strike: true, outline: Some(RED), ..Style::default() }),
                styled(" på grått", Style { background: Some([0, 0, 0, 128]), ..Style::default() }),
            ],
            cell: None,
        }],
        ..Text::default()
    };
    let long = "Det här är en lång undertext som inte får plats på en enda rad, och som därför ska delas i två ungefär lika långa rader.";
    let up = Place { vertical: Align::Start, ..Place::default() };
    let standing = Place { writing: Writing::VerticalLeft, ..Place::default() };
    let at = Place { x: Some(0.2), y: Some(Height::Part(0.5)), horizontal: Align::Start, vertical: Align::Center, justify: Align::Start, ..Place::default() };
    let page: Vec<(u8, u8, &str, Rgba)> = (0..24).map(|n| (n, 0, "P100 TEXT 24 dec 21:30 Åäö \u{1fb00}\u{1fb10}\u{1fb20}\u{1fb3b}▌▐█ 0123", if n % 2 == 0 { YELLOW } else { [255; 4] })).collect();
    let pictures: Vec<(&str, Vec<Cue>)> = vec![
        ("lang", vec![placed(long, Place::default()), placed("- En till, som kom senare.\n- Ja.", Place::default()), placed("Överst", up)]),
        ("stilar", vec![cue(Content::Text(mixed)), placed("Vid en plats\ntill vänster", at), placed("縦書きの、字幕ー。\n「二行目」です…", standing)]),
        ("texttv", vec![teletext(&[(2, 3, "Uppe till vänster", RED)], true), teletext(&[(20, 9, "Jag heter Åsa Öberg.", [255; 4]), (22, 12, "Vem är du då?", YELLOW)], true)]),
        ("sida", vec![teletext(&page, false)]),
        ("vanster", vec![
            placed("- הוא אמר: \"Hello, world!\" ב-1999 (שלום).\n- מה? 50% הנחה!", Place::default()),
            placed("السلام عليكم، لا إله إلا الله. مُحَمَّدٌ (2004) - Netflix 100%\nهذه ترجمة طويلة جدا لا تتسع في سطر واحد ولذلك يجب أن تقسم إلى سطرين متساويين تقريبا قبل الترتيب.", Place { vertical: Align::Start, ..Place::default() }),
            placed("این یک زیرنویس فارسی است؛ می‌خواهم ۱۲۳\nیہ اردو ہے، پاکستان ٹی وی", Place { vertical: Align::Center, ..Place::default() }),
        ]),
        ("asien", vec![
            placed("हिन्दी में उपशीर्षक: क्षत्रिय, र्कि, विश्वविद्यालय\nবাংলা সাবটাইটেল: বিশ্ববিদ্যালয়, ক্ষমা, কর্তৃপক্ষ\nதமிழ் வசன வரிகள்: கொண்டு வந்தேன், ஸ்ரீ\nతెలుగు ఉపశీర్షికలు: క్షేత్రం  ಕನ್ನಡ ಉಪಶೀರ್ಷಿಕೆ\nമലയാളം സബ്ടൈറ്റിലുകൾ: ക്രിക്കറ്റ്  ગુજરાતી ਪੰਜਾਬੀ ଓଡ଼ିଆ\nසිංහල උපසිරැසි: ශ්‍රී ලංකා\nคำบรรยายภาษาไทย: ที่นี่ น้ำ ผู้ใหญ่ ปู่ ฟ้า\nພາສາລາວ: ນ້ຳ ທີ່ນີ້\nភាសាខ្មែរ: ព្រះរាជាណាចក្រកម្ពុជា\nမြန်မာဘာသာ: ကျေးဇူးတင်ပါတယ်\nབོད་སྐད་ ཡིག་གཟུགས་", Place::default()),
        ]),
        ("dense", vec![
            placed("これは日本語の字幕です。「骨、直、今日」— テスト123\n這是繁體中文字幕，讓我們說話。骨、直\n这是简体中文字幕，让我们说话。骨、直\n한국어 자막입니다. 안녕하세요, 뼈 骨", Place::default()),
            placed("Tiếng Việt: Nguyễn, đường phố, ẩm thực. Ελληνικά, Русский, Ћирилица, ქართული, Հայերեն, አማርኛ\na\u{301} e\u{308}\u{301} x\u{304} が ♪ ♫ ★ → € ½ ✓ AVATAR Tolv Yta", Place { vertical: Align::Start, ..Place::default() }),
            cue(Content::Text(Text { lines: vec![Line { spans: vec![
                styled("سلا", Style { color: Some(RED), ..Style::default() }), styled("م عليكم ", Style::default()),
                styled("خط عريض ", Style { bold: true, ..Style::default() }), styled("رمادي", Style { background: Some([0, 0, 0, 128]), underline: true, ..Style::default() }),
                styled(" 粗体 ไทย हिन्दी", Style { bold: true, ..Style::default() }),
            ], cell: None }], place: Place { vertical: Align::Center, ..Place::default() }, ..Text::default() })),
        ]),
    ];
    for (name, cues) in &pictures {
        s.draw(&cues.iter().collect::<Vec<_>>(), 1280, 720);
        let mut out = b"P6 1280 720 255\n".to_vec();
        for p in s.canvas.pixels.chunks_exact(4) {
            let under = [70u32, 110, 140];
            out.extend((0..3).map(|n| (u32::from(p[n]) + under[n] * (255 - u32::from(p[3])) / 255) as u8));
        }
        std::fs::write(format!("{folder}/{name}.ppm"), out).unwrap();
    }
}

/// Left, top, right and bottom of what is visible, in parts of the picture.
fn seen(s: &mut Subtitles, cues: &[&Cue], w: usize, h: usize) -> [f32; 4] {
    s.draw(cues, w, h);
    let mut found = [w, h, 0, 0];
    for (n, p) in s.canvas.pixels.chunks_exact(4).enumerate().filter(|(_, p)| p[3] > 0) {
        assert!(p[..3].iter().all(|&c| c <= p[3]), "förmultiplicerat");
        let (x, y) = (n % w, n / w);
        found = [found[0].min(x), found[1].min(y), found[2].max(x + 1), found[3].max(y + 1)];
    }
    let [a, b, c, d] = s.canvas.painted.expect("något är ritat");
    assert!(a <= found[0] && b <= found[1] && c >= found[2] && d >= found[3], "{:?} täcker inte {found:?}", s.canvas.painted);
    [found[0] as f32 / w as f32, found[1] as f32 / h as f32, found[2] as f32 / w as f32, found[3] as f32 / h as f32]
}

fn near(a: f32, b: f32, most: f32) -> bool {
    (a - b).abs() <= most
}

#[test]
fn texten_ligger_dar_den_ska_i_alla_storlekar() {
    let mut s = painter();
    let cue = placed("Hej på dig\nmed två rader", Place::default());
    let mut old = None;
    for (w, h) in [(640, 360), (1280, 720), (1920, 1080), (3840, 2160)] {
        let [left, top, right, bottom] = seen(&mut s, &[&cue], w, h);
        assert!(near(left + right, 1.0, 0.01) && bottom < 0.96 && bottom > 0.92 && top > 0.8, "{left} {top} {right} {bottom}");
        let old = *old.get_or_insert([left, top, right, bottom]);
        assert!(near(old[0], left, 0.01) && near(old[1], top, 0.01));
    }
    for (align, x) in [(Align::Start, 0.03), (Align::End, 0.97)] {
        let place = Place { horizontal: align, vertical: Align::Start, ..Place::default() };
        let [left, top, right, _] = seen(&mut s, &[&placed("Hej", place)], 1280, 720);
        assert!(near(if x < 0.5 { left } else { right }, x, 0.01) && near(top, 0.055, 0.02), "{left} {right} {top}");
    }
    let place = Place { x: Some(0.5), y: Some(Height::Part(0.25)), vertical: Align::Center, ..Place::default() };
    let [left, top, right, bottom] = seen(&mut s, &[&placed("Hej", place)], 1280, 720);
    assert!(near(left + right, 1.0, 0.01) && near((top + bottom) / 2.0, 0.25, 0.02));
    let row = |n| Place { y: Some(Height::Row(n)), ..Place::default() };
    let low = seen(&mut s, &[&placed("Hej", row(-1))], 1280, 720);
    let above = seen(&mut s, &[&placed("Hej", row(-3))], 1280, 720);
    assert!(low[3] > 0.97 && near(low[3] - above[3], 0.12, 0.005), "{low:?} {above:?}");
}

#[test]
fn langa_rader_delas_jamnt_och_allt_far_plats() {
    let mut s = painter();
    let long = "En rad som är alldeles för lång för att få plats på bredden i en vanlig bild, och som därför måste delas upp.";
    let [left, top, right, bottom] = seen(&mut s, &[&placed(long, Place::default())], 1280, 720);
    assert!(left > 0.02 && right < 0.98 && right - left < 0.85, "två jämna rader: {left} {right}");
    // Two lines are 0.12 high and three are 0.18.
    assert!((0.1..0.13).contains(&(bottom - top)), "{top} {bottom}");
    // A word without spaces, and very much text.
    for text in ["x".repeat(300), "många ord ".repeat(600), "\n".repeat(3000), "W".repeat(100_000)] {
        let start = Instant::now();
        s.draw(&[&placed(&text, Place::default())], 1280, 720);
        assert!(start.elapsed() < tid::seconds(3.0), "{:?}", start.elapsed());
    }
    let [left, top, right, bottom] = seen(&mut s, &[&placed(&"många ord ".repeat(300), Place::default())], 1280, 720);
    assert!(left >= 0.0 && right <= 1.0 && top >= 0.0 && bottom <= 1.0 && bottom - top > 0.7, "{top} {bottom}");
}

#[test]
fn tva_texter_samtidigt_tacker_inte_varandra() {
    let mut s = painter();
    let (a, b) = (placed("Den första", Place::default()), placed("Den andra\noch mer", Place::default()));
    let one = seen(&mut s, &[&a], 1280, 720);
    let both = seen(&mut s, &[&a, &b], 1280, 720);
    assert!(near(both[3], one[3], 0.001) && near(both[1], one[1] - 0.12, 0.01), "{one:?} {both:?}");
    // The next drawing is empty again.
    s.draw(&[], 1280, 720);
    assert!(s.canvas.painted.is_none() && s.canvas.pixels.iter().all(|&p| p == 0));
}

#[test]
fn texttv_far_farg_ruta_och_ratt_sida() {
    let mut s = painter();
    let two = teletext(&[(20, 9, "Den översta raden är lång", RED), (22, 15, "Den här kort", YELLOW)], true);
    let [left, top, right, bottom] = seen(&mut s, &[&two], 1920, 1080);
    assert!(near(left + right, 1.0, 0.04) && bottom > 0.93 && bottom <= 0.98 && bottom - top < 0.13, "{left} {top} {right} {bottom}");
    let count = |s: &Subtitles, color: Rgba| s.canvas.pixels.chunks_exact(4).filter(|p| *p == color).count();
    assert!(count(&s, RED) > 1000 && count(&s, YELLOW) > 500 && count(&s, BLACK) > 10_000);
    let left = seen(&mut s, &[&teletext(&[(20, 2, "Kort", RED), (22, 2, "Lite längre rad", RED)], true)], 1920, 1080);
    let right = seen(&mut s, &[&teletext(&[(20, 33, "Kort", RED), (22, 22, "Lite längre rad", RED)], true)], 1920, 1080);
    assert!(left[0] < 0.2 && left[2] < 0.5 && right[0] > 0.5 && right[2] > 0.8, "{left:?} {right:?}");
    let top = seen(&mut s, &[&teletext(&[(1, 5, "Överst", RED)], true)], 1920, 1080);
    assert!(top[3] < 0.15, "{top:?}");
}

/// The horizontal middle of everything with a certain color, and the topmost row.
fn middle(s: &Subtitles, color: Rgba) -> (f32, usize) {
    let w = s.canvas.width;
    let all: Vec<usize> = s.canvas.pixels.chunks_exact(4).enumerate().filter(|(_, p)| *p == color).map(|(n, _)| n).collect();
    assert!(!all.is_empty(), "färgen syns inte");
    (all.iter().map(|n| (n % w) as f32).sum::<f32>() / all.len() as f32 / w as f32, all[0] / w)
}

/// Parts in different colors, in reading order.
fn colored(parts: &[(&str, Rgba)]) -> Cue {
    let span = |&(text, color): &(&str, Rgba)| Span { text: text.into(), style: Style { color: Some(color), ..Style::default() } };
    cue(Content::Text(Text { lines: vec![Line { spans: parts.iter().map(span).collect(), cell: None }], ..Text::default() }))
}

#[test]
fn text_at_vanster_laggs_i_ratt_ordning() {
    let mut s = painter();
    const WHITE: Rgba = [255; 4];
    for (first, last) in [("שלום ", "עולם"), ("مرحبا ", "بالعالم")] {
        s.draw(&[&colored(&[(first, RED), (last, YELLOW)])], 1280, 720);
        assert!(middle(&s, RED).0 > middle(&s, YELLOW).0 + 0.03, "{first}");
        // Digits and Latin inside go to the right.
        s.draw(&[&colored(&[(first, WHITE), ("12", RED), ("34 ", YELLOW), (last, WHITE)])], 1280, 720);
        assert!(middle(&s, RED).0 < middle(&s, YELLOW).0, "{first} med siffror");
        // The line is split first and ordered afterward: the beginning of the text is at the top.
        let long = format!("{first}{last} ").repeat(12);
        s.draw(&[&colored(&[(first, RED), (&long, WHITE), (last, YELLOW)])], 1280, 720);
        assert!(middle(&s, RED).1 + 30 < middle(&s, YELLOW).1 && middle(&s, RED).0 > 0.7, "{first} på två rader");
    }
    // Teletext is sent in the order it is to be seen.
    s.draw(&[&teletext(&[(20, 5, "םולש םלוע", RED)], true)], 1280, 720);
    let sent = s.canvas.pixels.clone();
    s.draw(&[&teletext(&[(20, 5, "\u{202d}םולש םלוע", RED)], true)], 1280, 720);
    assert!(sent == s.canvas.pixels);
}

#[test]
fn skrifter_utan_mellanrum_delas_och_far_plats() {
    let mut s = painter();
    for text in [
        "นี่คือคำบรรยายภาษาไทยที่ยาวมากและไม่มีช่องว่างระหว่างคำเพราะภาษาไทยเขียนติดกันเสมอจนกว่าจะจบประโยคและเริ่มประโยคใหม่อีกครั้งหนึ่ง",
        "これは改行しなければならないほど長い日本語の字幕で、単語の間に空白がないので、どこで切ってもよいことになっています。はい。",
        "នេះជាចំណងជើងរងភាសាខ្មែរដែលវែងណាស់ហើយគ្មានចន្លោះរវាងពាក្យទេព្រោះភាសាខ្មែរសរសេរជាប់គ្នាជានិច្ចរហូតដល់ចប់ប្រយោគមួយ",
    ] {
        let [left, top, right, bottom] = seen(&mut s, &[&placed(text, Place::default())], 1280, 720);
        assert!(left > 0.02 && right < 0.98 && bottom - top > 0.09 && bottom - top < 0.2, "{left} {top} {right} {bottom}");
    }
}

fn bitmap(canvas: (u32, u32), x: i32, y: i32, width: u32, height: u32, pixels: Vec<u8>) -> Cue {
    let palette = vec![[0; 4], RED, [0, 0, 255, 128]];
    cue(Content::Bitmap(Bitmap { canvas, forced: false, parts: vec![Part { x, y, width, height, pixels, palette }] }))
}

#[test]
fn bilder_hamnar_ratt_och_behaller_farg_och_tackning() {
    let mut s = painter();
    let dvb = bitmap((720, 576), 180, 432, 360, 72, vec![1; 360 * 72]);
    for (w, h) in [(640, 360), (1920, 1080), (3840, 2160)] {
        let found = seen(&mut s, &[&dvb], w, h);
        assert!(found.iter().zip([0.25, 0.75, 0.75, 0.875]).all(|(a, b)| near(*a, b, 0.002)), "{found:?}");
        assert_eq!(s.canvas.pixels[(h * 8 / 10 * w + w / 2) * 4..][..4], RED);
    }
    // Half coverage becomes premultiplied.
    let half = bitmap((720, 576), 0, 0, 720, 576, vec![2; 720 * 576]);
    s.draw(&[&half], 1280, 720);
    assert_eq!(s.canvas.pixels[..4], [0, 0, 128, 128]);
    // A film that is cropped to 2.4:1. The text was in the black and is moved in.
    let pgs = bitmap((1920, 1080), 480, 1000, 960, 60, vec![1; 960 * 60]);
    let found = seen(&mut s, &[&pgs], 1920, 800);
    assert!(near(found[3], 1.0, 0.002) && near(found[1], 1.0 - 60.0 / 800.0, 0.002) && near(found[0], 0.25, 0.002), "{found:?}");
    // Thin lines remain when the picture is scaled down a lot.
    let thin = bitmap((1920, 1080), 0, 0, 1920, 1080, (0..1920 * 1080).map(|n| u8::from(n % 1920 % 8 == 0)).collect());
    s.draw(&[&thin], 480, 270);
    let sum: u64 = s.canvas.pixels.chunks_exact(4).map(|p| u64::from(p[3])).sum();
    assert!((sum as f32 / (480.0 * 270.0 * 255.0) - 0.125).abs() < 0.01, "{sum}");
}

#[test]
fn konstiga_varden_kraschar_inte() {
    let mut s = painter();
    let odd = [f32::NAN, f32::INFINITY, -1e30, 1e30, 0.0, -0.5, 2.0];
    for &v in &odd {
        for writing in [Writing::Horizontal, Writing::VerticalLeft, Writing::VerticalRight] {
            let place = Place { x: Some(v), y: Some(Height::Part(v)), width: Some(v), margins: (v, v, v), writing, ..Place::default() };
            let style = Style { size: Some(v), bold: true, italic: true, underline: true, ..Style::default() };
            let line = Line { spans: vec![Span { text: "Hej \u{0}\u{301}hopp".into(), style }], cell: None };
            s.draw(&[&cue(Content::Text(Text { lines: vec![line, Line::default()], place, ..Text::default() }))], 320, 180);
        }
    }
    for n in [i32::MIN, i32::MAX, 0] {
        s.draw(&[&placed("Hej", Place { y: Some(Height::Row(n)), ..Place::default() })], 320, 180);
        s.draw(&[&bitmap((1, 1), n, n, 30_000, 1, vec![1; 30_000]), &bitmap((0, 0), n, n, 0, 5, vec![])], 320, 180);
        s.draw(&[&bitmap((1920, 1080), n, n, 7, 5, vec![1; 35])], 320, 180);
    }
    s.draw(&[&teletext(&[(255, 255, "Hej", RED), (0, 0, "\u{301}", RED)], true)], 320, 180);
    s.draw(&[&placed("Hej", Place::default())], 1, 1);
    s.draw(&[&placed("Hej", Place::default())], 0, 0);
}

/// Run by itself, for the time: cargo test --release --test ritad_text -- --ignored --nocapture
#[test]
#[ignore]
fn fart() {
    let memory = || {
        let status = std::fs::read_to_string("/proc/self/status").unwrap_or_default();
        let find = |l: &str| l.strip_prefix("VmRSS:")?.trim().split(' ').next()?.parse::<f64>().ok();
        status.lines().find_map(find).unwrap_or(0.0) / 1024.0
    };
    let mut s = painter();
    let text = placed("- Det här är en vanlig undertext på två rader,\n- med ungefär så många tecken som brukar finnas.", Place::default());
    let pgs = bitmap((1920, 1080), 400, 900, 1100, 140, vec![1; 1100 * 140]);
    let japanese = placed("これは二行の普通の字幕です、\nだいたいこのくらいの長さが多いです。", Place::default());
    let arabic = placed("- هذه ترجمة عادية من سطرين،\n- بعدد الحروف المعتاد تقريبا.", Place::default());
    let hindi = placed("- यह दो पंक्तियों का एक सामान्य उपशीर्षक है,\n- जिसमें लगभग सामान्य संख्या में अक्षर हैं।", Place::default());
    let missing = placed("\u{1f3b5}", Place::default());
    let all = [("latin", &text), ("japanska", &japanese), ("arabiska", &arabic), ("hindi", &hindi), ("saknas", &missing), ("bild", &pgs)];
    for (w, h) in [(1920, 1080), (3840, 2160)] {
        for (name, cue) in all {
            for again in ["första", "igen"] {
                let (start, before) = (Instant::now(), memory());
                s.draw(&[cue], w, h);
                println!("{w}x{h} {name}, {again}: {:.1} ms, minne +{:.1} MB", start.elapsed().as_secs_f64() * 1000.0, memory() - before);
            }
        }
    }
}

#[test]
fn tittaren_valjer_storlek_plats_och_farg() {
    let mut s = painter();
    let mut show = |look: Look, cues: &[(&Cue, bool)]| {
        let cues: Vec<Cue> = cues.iter().map(|(c, second)| look.apply(c, None, *second)).collect();
        let place = seen(&mut s, &cues.iter().collect::<Vec<_>>(), 1280, 720);
        let count = |color: Rgba| s.canvas.pixels.chunks_exact(4).filter(|p| *p == color).count();
        (place, count(YELLOW), count(RED))
    };
    let usual = Look::default();
    let hello = placed("Hej på dig", Place::default());
    let (old, ..) = show(usual, &[(&hello, false)]);
    for scale in [0.75, 1.5, 2.0] {
        let (new, ..) = show(Look { scale, ..usual }, &[(&hello, false)]);
        assert!(near((new[2] - new[0]) / (old[2] - old[0]), scale, 0.03), "{scale}: {new:?} {old:?}");
        assert!(near(new[3], old[3], 0.02), "underkanten är kvar");
    }
    let (new, ..) = show(Look { position: 0.7, ..usual }, &[(&hello, false)]);
    assert!(near(old[3] - new[3], 0.3, 0.01), "{new:?}");
    let (new, ..) = show(Look { position: 0.0, ..usual }, &[(&hello, false)]);
    assert!(new[1] < 0.1, "{new:?}");
    let up = placed("Uppe", Place { vertical: Align::Start, ..Place::default() });
    assert_eq!(show(Look { position: 0.5, ..usual }, &[(&up, false)]), show(usual, &[(&up, false)]), "det som redan är uppe");

    // A color of our own and a background of our own on what has none.
    let yellow = Look { color: Some(YELLOW), background: Some(RED), ..usual };
    let (_, letters, back) = show(yellow, &[(&hello, false)]);
    assert!(letters > 500 && back > 5000, "{letters} {back}");
    let low = teletext(&[(20, 9, "Den här har egna", [255; 4])], true);
    let (at, letters, back) = show(yellow, &[(&low, false)]);
    assert!(letters == 0 && back == 0, "text-tv behåller sina färger");
    let (new, ..) = show(Look { position: 0.6, scale: 1.5, ..usual }, &[(&low, false)]);
    assert!(near(at[3] - new[3], 0.38, 0.03) && new[3] - new[1] > 1.3 * (at[3] - at[1]), "{at:?} {new:?}");

    // Two at the same time: the other one is at the top, wherever it was before.
    let part = |y| Part { x: 100, y, width: 20, height: 10, pixels: vec![0; 200], palette: vec![RED] };
    let picture = cue(Content::Bitmap(Bitmap { canvas: (720, 576), parts: vec![part(500), part(520)], forced: false }));
    for second in [&hello, &low, &picture] {
        let (alone, ..) = show(usual, &[(second, true)]);
        assert!(alone[1] < 0.1 && alone[3] < 0.2, "{alone:?}");
        let (both, ..) = show(usual, &[(&hello, false), (second, true)]);
        assert!(both[1] < 0.1 && near(both[3], old[3], 0.01), "{both:?}");
    }
    let (new, ..) = show(Look { position: 0.5, ..usual }, &[(&picture, false)]);
    assert!(near(new[1], 500.0 / 576.0 - 0.5, 0.01) && near(new[3], 530.0 / 576.0 - 0.5, 0.01), "{new:?}");
}

/// From the codes on line 21 to what is visible, with the viewer's size, place and color.
#[test]
fn dold_textning_ritas_med_tittarens_stil() {
    let mut coder = cc::Coder::default();
    coder.pop(40, 1, &[(14, 8, "Hello there"), (15, 8, "my friend")]);
    coder.pop(80, 1, &[(1, 8, "On the top")]);
    let pages = vec![TextPage { language: None, hearing_impaired: true, kind: PageKind::Caption { digital: false, number: 1 } }];
    let mut decoder = Decoder::new(&Track { pages, ..Track::new(1, Codec::Cea608) }, 0).unwrap();
    let mut line = Timeline::new();
    for n in 0..90 {
        line.extend(decoder.decode(&Packet { data: coder.plain(n), ..Packet::default() }, Some(n as i64 * 3000)));
    }
    let (low, high) = (line.visible(50 * 3000)[0].clone(), line.visible(85 * 3000)[0].clone());
    let mut s = painter();
    let mut show = |look: Look, cue: &Cue, second| {
        let place = seen(&mut s, &[&look.apply(cue, None, second)], 1280, 720);
        (place, s.canvas.pixels.chunks_exact(4).filter(|p| **p == YELLOW).count())
    };
    let usual = Look::default();
    let (old, yellow) = show(usual, &low, false);
    println!("{old:.3?}");
    assert!(old[1] > 0.75 && old[3] < 0.97 && old[0] > 0.2 && old[2] < 0.8 && yellow == 0, "{old:?}");
    let (large, _) = show(Look { scale: 1.5, ..usual }, &low, false);
    assert!(near((large[2] - large[0]) / (old[2] - old[0]), 1.5, 0.05), "{old:?} {large:?}");
    let (raised, _) = show(Look { position: 0.6, ..usual }, &low, false);
    assert!(near(old[3] - raised[3], 0.36, 0.05), "{old:?} {raised:?}");
    assert!(show(Look { color: Some(YELLOW), ..usual }, &low, false).1 > 500);
    assert!(show(usual, &low, true).0[3] < 0.25 && show(usual, &high, false).0[3] < 0.2);
}

/// Direction characters in Swedish text are drawn as if they did not exist, not as boxes or reordered.
#[test]
fn riktningstecken_syns_inte() {
    let mut s = painter();
    let mut drawn = |text: &str| {
        let cue = Look::default().apply(&placed(text, Place::default()), Some(&"swe".into()), false);
        seen(&mut s, &[&cue], 1280, 720);
        s.canvas.pixels.clone()
    };
    let right = drawn("- Vad gör du?");
    for text in ["\u{202b}- Vad gör du?\u{202c}", "\u{200f}- Vad gör du?", "- Vad gör du?\u{200f}", "\u{2067}- Vad gör du?\u{2069}"] {
        assert!(drawn(text) == right, "{text:?}");
    }
}
