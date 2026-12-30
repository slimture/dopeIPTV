//! SRT, WebVTT and ASS: whole files and in Matroska. FFmpeg converts from one format to the other, and
//! we must read the same thing in both.
use crate::common::{Temp, ffmpeg};
use crate::tools::{Random, decode, text};
use dopeplayer::text::{Align, Content, Cue, Look, Event, Height, Style, Text, Writing, ass, file, srt, tx3g, vtt};

/// Each character with its style: bold, italic, underlined and color.
type Letter = (char, bool, bool, bool, Option<[u8; 3]>);

fn letters(text: &Text, colors: bool) -> Vec<Letter> {
    let mut out = Vec::new();
    for (n, line) in text.lines.iter().enumerate() {
        if n > 0 {
            out.push(('\n', false, false, false, None));
        }
        for span in &line.spans {
            let s = &span.style;
            let color = s.color.filter(|_| colors).map(|c| [c[0], c[1], c[2]]);
            // White is what applies from the start in FFmpeg's ASS style.
            let color = color.filter(|c| *c != [255; 3]);
            // On a space only the underline is visible.
            out.extend(span.text.chars().map(|c| {
                if c == ' ' { (c, false, false, s.underline, None) } else { (c, s.bold, s.italic, s.underline, color) }
            }));
        }
    }
    out
}

const WORDS: [&str; 12] =
    ["Hej", "där", "Åsa", "vad", "gör", "du?", "Ingenting.", "– Nej!", "日本", "Привет", "100", "x-y"];

pub struct Source {
    pub srt: String,
    pub vtt: String,
    pub ass: String,
    times: Vec<(i64, i64)>,
}

fn clock(centi: i64, mark: char, digits: usize) -> String {
    let (s, part) = (centi / 100, centi % 100);
    let part = if digits == 3 { format!("{:03}", part * 10) } else { format!("{part:02}") };
    let hours = if digits == 3 { format!("{:02}", s / 3600) } else { (s / 3600).to_string() };
    format!("{hours}:{:02}:{:02}{mark}{part}", s / 60 % 60, s % 60)
}

/// The same random texts in all three formats.
pub fn source(r: &mut Random, count: usize) -> Source {
    let mut out = Source {
        srt: String::new(),
        vtt: "WEBVTT\n\n".into(),
        ass: "[Script Info]\nScriptType: v4.00+\nPlayResX: 384\nPlayResY: 288\n\n[V4+ Styles]\nFormat: Name, Fontname, \
              Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, \
              ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, \
              Encoding\nStyle: Default,Arial,16,&Hffffff,&Hffffff,&H0,&H0,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1\n\n\
              [Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            .into(),
        times: Vec::new(),
    };
    let mut at = 100;
    for n in 0..count {
        let end = at + 50 + r.below(400) as i64;
        let (mut plain, mut ass) = (String::new(), String::new());
        let mut vtt = String::new();
        for word in 0..2 + r.below(8) {
            if word > 0 {
                let line = r.below(4) == 0;
                plain.push(if line { '\n' } else { ' ' });
                vtt.push(if line { '\n' } else { ' ' });
                ass.push_str(if line { "\\N" } else { " " });
            }
            let text = WORDS[r.below(WORDS.len())];
            match r.below(6) {
                kind @ 0..3 => {
                    let tag = ["b", "i", "u"][kind];
                    let inner = ["i", "u", "b"][kind];
                    plain += &format!("<{tag}>{text}<{inner}>!</{inner}></{tag}>");
                    vtt += &format!("<{tag}>{text}<{inner}>!</{inner}></{tag}>");
                    ass += &format!("{{\\{tag}1}}{text}{{\\{inner}1}}!{{\\{inner}0}}{{\\{tag}0}}");
                }
                3 => {
                    let [a, b, c] = [r.below(256), r.below(256), r.below(256)];
                    plain += &format!("<font color=\"#{a:02x}{b:02x}{c:02x}\">{text}</font>");
                    vtt += text;
                    ass += &format!("{{\\c&H{c:02X}{b:02X}{a:02X}&}}{text}{{\\c}}");
                }
                _ => {
                    plain += text;
                    vtt += text;
                    ass += text;
                }
            }
        }
        let number = n + 1;
        out.srt += &format!("{number}\n{} --> {}\n{plain}\n\n", clock(at, ',', 3), clock(end, ',', 3));
        out.vtt += &format!("{} --> {}\n{vtt}\n\n", clock(at, '.', 3), clock(end, '.', 3));
        out.ass += &format!("Dialogue: 0,{},{},Default,,0,0,0,,{ass}\n", clock(at, '.', 2), clock(end, '.', 2));
        out.times.push((at * 900, end * 900));
        // Sometimes far ahead, but below ten hours, which is the most FFmpeg writes in ASS.
        at = end + if r.below(20) == 0 { 60_000 } else { r.below(200) as i64 };
    }
    out
}

/// ffmpeg converts to TTML. It loses the styles.
pub fn ttml(source: &Source) -> String {
    let input = Temp::unique(".srt");
    std::fs::write(&input.0, &source.srt).unwrap();
    String::from_utf8(ffmpeg(&["-copyts", "-i", &input.0, "-c:s", "ttml", "-f", "ttml"], &[])).unwrap()
}

/// The same times and words as the SRT file, from ffmpeg's TTML as a file and in MP4.
#[test]
fn samma_texter_i_ttml() {
    let source = source(&mut Random(34), 200);
    let plain = |cues: &[Cue]| -> Vec<_> { cues.iter().map(|c| (c.start, c.end, text(c).plain())).collect() };
    let right = plain(&file(source.srt.as_bytes()));
    assert_eq!(plain(&file(ttml(&source).as_bytes())), right);
    // Everything in MP4 becomes one single sample, and jumps of several minutes ffmpeg cannot write there.
    let clock = |s: usize| format!("00:{:02}:{:02},000", s / 60, s % 60);
    let even: String = (1..100).map(|n| format!("{n}\n{} --> {}\nrad {n}\nåäö\n\n", clock(3 * n), clock(3 * n + 2))).collect();
    let right = plain(&file(even.as_bytes()));
    let (input, film) = (Temp::with("ttml.srt", even.as_bytes()), Temp::new("ttml.mp4"));
    ffmpeg(&["-copyts", "-i", &input.0, "-c:s", "ttml", "-movflags", "faststart", "-y", &film.0, "-c:s", "srt", "-f", "srt"], &[]);
    let cues: Vec<Cue> = decode(&film.read()).into_iter().map(|e| if let Event::Again(cue) = e { cue } else { panic!("{e:?}") }).collect();
    assert_eq!(plain(&cues), right);
}

fn same(name: &str, ours: &[Cue], other: &[Cue], colors: bool) {
    assert_eq!(ours.len(), other.len(), "{name}");
    for (a, b) in ours.iter().zip(other) {
        assert_eq!((a.start, a.end), (b.start, b.end), "{name}");
        assert_eq!(letters(text(a), colors), letters(text(b), colors), "{name}");
    }
}

#[test]
fn tre_format_som_ffmpeg() {
    let mut r = Random(31);
    let source = source(&mut r, 300);
    let files = [("srt", &source.srt), ("webvtt", &source.vtt), ("ass", &source.ass)];
    let parsed: Vec<Vec<Cue>> = files.iter().map(|(_, data)| file(data.as_bytes())).collect();
    for cues in &parsed {
        let times: Vec<_> = cues.iter().map(|c| (c.start, c.end.unwrap())).collect();
        assert_eq!(times, source.times);
    }
    same("srt och ass", &parsed[0], &parsed[2], true);
    same("srt och vtt", &parsed[0], &parsed[1], false);
    for ((from, data), ours) in files.iter().zip(&parsed) {
        let input = Temp::with(&format!("texter.{from}"), data.as_bytes());
        for to in ["srt", "webvtt", "ass"] {
            let changed = ffmpeg(&["-i", &input.0, "-c:s", to, "-f", to], &[]);
            let colors = *from != "webvtt" && to != "webvtt";
            same(&format!("{from} till {to}"), ours, &file(&changed), colors);
        }
    }
}

#[test]
fn samma_texter_i_matroska() {
    let mut r = Random(32);
    let source = source(&mut r, 100);
    for (kind, data) in [("srt", &source.srt), ("webvtt", &source.vtt), ("ass", &source.ass)] {
        let input = Temp::with(&format!("mkv.{kind}"), data.as_bytes());
        let data_mkv = ffmpeg(&["-copyts", "-i", &input.0, "-c", "copy", "-f", "matroska"], &[]);
        let cues: Vec<Cue> = decode(&data_mkv)
            .into_iter()
            .map(|e| if let Event::Cue(cue) = e { cue } else { panic!("{e:?}") })
            .collect();
        same(kind, &file(data.as_bytes()), &cues, true);
    }
}

/// ffmpeg writes the styles as tx3g has them, and reads them back to SRT itself.
#[test]
fn samma_texter_i_mp4() {
    let mut r = Random(33);
    let source = source(&mut r, 200);
    let input = Temp::with("mp4.srt", source.srt.as_bytes());
    let film = Temp::new("texter.mp4");
    let args = ["-copyts", "-i", &input.0, "-c:s", "mov_text", "-movflags", "faststart", "-y", &film.0];
    ffmpeg(&[&args[..], &["-c:s", "srt", "-f", "srt"]].concat(), &[]);
    let cues: Vec<Cue> = decode(&film.read())
        .into_iter()
        .map(|e| if let Event::Cue(cue) = e { cue } else { panic!("{e:?}") })
        .collect();
    let back = file(&ffmpeg(&["-copyts", "-i", &film.0, "-c:s", "srt", "-f", "srt"], &[]));
    same("tx3g mot ffmpeg", &cues, &back, true);
    // ffmpeg writes no colors, and loses a style inside another. Colors are tested in `tx3g_for_hand`.
    let plain = |cues: &[Cue]| -> Vec<_> { cues.iter().map(|c| (c.start, c.end, text(c).plain())).collect() };
    assert_eq!(plain(&cues), plain(&file(source.srt.as_bytes())));
    // Ordinary subtitle: center, bottom.
    assert!(cues.iter().all(|c| text(c).place == Default::default()));
}

/// What ffmpeg does not write: UTF-16, another place, and a style that applies to everything.
#[test]
fn tx3g_for_hand() {
    // Flags, left, top, background, box, and then the style: italic and yellow.
    let entry = [&[0, 0, 0, 0, 0, 0][..], &[0; 12], &[0, 0, 0, 0, 0, 1, 2, 18, 255, 255, 0, 255]].concat();
    let header = tx3g::Header::new(&entry);
    let words: Vec<u8> = [0xfeff].into_iter().chain("Åh𝄞\nnej".encode_utf16()).flat_map(u16::to_be_bytes).collect();
    // Characters 4 and 5, after the line break, are bold. An unknown box before is to be skipped.
    let styles = [&[0, 0, 0, 9][..], b"hlitx", &[0, 0, 0, 22], b"styl", &[0, 1, 0, 4, 0, 6, 0, 1, 1, 18, 255, 255, 255, 255]].concat();
    let sample = [&(words.len() as u16).to_be_bytes()[..], &words, &styles].concat();
    let t = header.packet(&sample).unwrap();
    assert_eq!(t.plain(), "Åh𝄞\nnej");
    assert_eq!((t.place.horizontal, t.place.vertical, t.place.justify), (Align::Start, Align::Start, Align::Start));
    let yellow = Style { italic: true, color: Some([255, 255, 0, 255]), ..Style::default() };
    assert_eq!((style(&t, "Åh"), style(&t, "j")), (yellow.clone(), yellow));
    assert_eq!(style(&t, "ne"), Style { bold: true, ..Style::default() });
    assert!(header.packet(&[0, 0]).is_none() && header.packet(&[0]).is_none());
}

#[test]
fn webvtt_placeringen_foljer_med_i_matroska_och_webm() {
    let data = "WEBVTT\n\n1\n00:01.000 --> 00:02.000 line:0 align:start\nÖverst\n\n\
                00:03.000 --> 00:04.000 position:20%,line-left line:50% size:40%\nMitten\n\n\
                00:05.000 --> 00:06.000\nVanlig\n";
    let input = Temp::with("plats.vtt", data.as_bytes());
    let whole = file(data.as_bytes());
    assert_eq!(whole.len(), 3);
    for format in ["matroska", "webm"] {
        let out = ffmpeg(&["-copyts", "-i", &input.0, "-c", "copy", "-f", format], &[]);
        let events = decode(&out);
        assert_eq!(events, whole.iter().cloned().map(Event::Cue).collect::<Vec<_>>(), "{format}");
    }
}

fn style(text: &Text, word: &str) -> Style {
    let spans = text.lines.iter().flat_map(|l| &l.spans);
    spans.clone().find(|s| s.text.contains(word)).unwrap_or_else(|| panic!("{word} saknas")).style.clone()
}

#[test]
fn webvtt_plats_och_taggar() {
    let read = |body: &str, settings: &str| vtt::body(body, settings).unwrap();
    let p = read("x", "line:-1 position:10% align:right").place;
    assert_eq!((p.y, p.vertical), (Some(Height::Row(-1)), Align::End));
    assert_eq!((p.x, p.horizontal, p.justify), (Some(0.1), Align::End, Align::End));
    let p = read("x", "vertical:rl line:25%,center size:50% position:30%,line-left align:end").place;
    assert_eq!((p.writing, p.y, p.vertical), (Writing::VerticalLeft, Some(Height::Part(0.25)), Align::Center));
    assert_eq!((p.x, p.width, p.horizontal, p.justify), (Some(0.3), Some(0.5), Align::Start, Align::End));
    // An error in one setting does not touch the others.
    let p = read("x", "line:abc size:200% position: align:start hej").place;
    assert_eq!((p.y, p.x, p.width, p.justify), (None, None, None, Align::Start));

    let t = read("<v.loud Åsa>Hej &amp; <c.yellow.bg_blue>gul</c> &lt;b&gt; 1 < 2</v>", "");
    assert_eq!(t.plain(), "Hej & gul <b> 1 ");
    assert_eq!(style(&t, "gul").color, Some([255, 255, 0, 255]));
    assert_eq!(style(&t, "gul").background, Some([0, 0, 255, 255]));
    assert_eq!(style(&t, "Hej"), Style::default());
    let t = read("<00:01.000>a<i>b</b>c</i>d &#229;&nbsp;&okänd;", "");
    assert_eq!(t.plain(), "abcd å\u{a0}&okänd;");
    assert!(style(&t, "bc").italic && !style(&t, "d").italic);
}

#[test]
fn webvtt_filer_med_annat_i() {
    let data = "\u{feff}WEBVTT - titel\nX-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:0\n\nSTYLE\n::cue { color: red }\n\n\
                NOTE\n00:00:09.000 --> är inte en tid\n\nREGION\nid:a\n\nnamnet\n01:02:03.004 --> 01:02:04.000\nEtt\n- två\n\n\n\
                00:05.000 --> 00:04.000\nbaklänges\n\n00:01.000 --> 00:02.000\nFörst";
    for data in [data.to_string(), data.replace('\n', "\r\n")] {
        let cues = file(data.as_bytes());
        let list: Vec<_> = cues.iter().map(|c| (c.start, text(c).plain())).collect();
        assert_eq!(list, [(90_000, "Först".to_string()), (335_070_360, "Ett\n- två".to_string())]);
    }
}

#[test]
fn srt_filer_med_fel() {
    let data = "1\n00:00:01,000 --> 00:00:02,000 X1:10 X2:20\nEtt\n2\n0:0:3.5 --> 0:0:4,25\n1984\n\nrad två\n\n\
                3\n00:00:05,000 --> 00:00:06,000\n\n00:00:07,000 --> 00:00:08,000\n<i>Fyra < fem</b> <x>";
    let cues = file(data.as_bytes());
    let list: Vec<_> = cues.iter().map(|c| (c.start / 90, c.end.unwrap() / 90, text(c).plain())).collect();
    assert_eq!(
        list,
        [
            (1000, 2000, "Ett".into()),
            (3500, 4250, "1984\n\nrad två".into()),
            (7000, 8000, "Fyra < fem <x>".to_string()),
        ]
    );
    let t = srt::body("{\\an8}<font color=red face='Arial'>Upp<b>e</font>fet</b> slut").unwrap();
    assert_eq!((t.place.vertical, t.place.horizontal), (Align::Start, Align::Center));
    assert_eq!(style(&t, "Upp").color, Some([255, 0, 0, 255]));
    assert_eq!(style(&t, "Upp").font.as_deref(), Some("Arial"));
    assert!(style(&t, "fet").bold && style(&t, "fet").color.is_none());
    assert_eq!(style(&t, "slut"), Style::default());
}

#[test]
fn teckenkodningar() {
    let srt = "1\n00:00:01,000 --> 00:00:02,000\nÅsa är på ön – ”ja”\n";
    let wide = |order: fn(u16) -> [u8; 2]| srt.encode_utf16().flat_map(order).collect::<Vec<u8>>();
    let old: Vec<u8> = srt
        .chars()
        .map(|c| match c {
            '–' => 0x96,
            '”' => 0x94,
            c => c as u8,
        })
        .collect();
    let files = [
        srt.as_bytes().to_vec(),
        [&[0xef, 0xbb, 0xbf], srt.as_bytes()].concat(),
        [&[0xff, 0xfe][..], &wide(u16::to_le_bytes)].concat(),
        [&[0xfe, 0xff][..], &wide(u16::to_be_bytes)].concat(),
        old,
    ];
    for (n, data) in files.iter().enumerate() {
        let cues = file(data);
        assert_eq!(cues.len(), 1, "{n}");
        assert_eq!(text(&cues[0]).plain(), "Åsa är på ön – ”ja”", "{n}");
    }
}

const ASS: &str = "[Script Info]\nPlayResX: 1000\nPlayResY: 500\n[V4+ Styles]\n\
    Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, Bold, Italic, BorderStyle, Alignment, MarginL, MarginR, MarginV\n\
    Style: Default,Arial,50,&H00FFFFFF,&H00000000,0,0,1,2,10,20,25\n\
    Style: Skylt,Verdana,25,&H800000FF,&H0000FF00,-1,-1,3,7,0,0,0\n[Events]\n\
    Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n\
    Comment: 0,0:00:00.00,0:00:09.00,Default,,0,0,0,,syns inte\n";

fn line(body: &str) -> Text {
    let cues = ass::file(&format!("{ASS}Dialogue: 3,0:00:01.00,0:00:02.00,{body}\n"));
    assert_eq!(cues.len(), 1, "{body}");
    text(&cues[0]).clone()
}

#[test]
fn ass_stilar_och_koder() {
    let t = line("Default,,0,0,0,,Hej, du\\Noch {\\i1}du{\\i0}\\hdär{en kommentar}");
    assert_eq!(t.plain(), "Hej, du\noch du\u{a0}där");
    assert_eq!((t.layer, t.place.margins), (3, (0.01, 0.02, 0.05)));
    assert_eq!((t.place.horizontal, t.place.vertical), (Align::Center, Align::End));
    assert_eq!(style(&t, "Hej").size, Some(0.1));
    assert_eq!(t.lines[1].spans[1].text, "du");
    assert!(t.lines[1].spans[1].style.italic);

    let t = line("Skylt,,100,0,50,,ett{\\b0\\c&H00FF00&}två{\\r}tre{\\rDefault}fyra{\\fs100\\fnTimes}fem");
    let first = style(&t, "ett");
    assert_eq!((first.color, first.background, first.outline), (Some([255, 0, 0, 127]), Some([0, 255, 0, 255]), None));
    assert!(first.bold && first.italic && first.font.as_deref() == Some("Verdana"));
    assert_eq!((style(&t, "två").color, style(&t, "två").bold), (Some([0, 255, 0, 127]), false));
    assert_eq!(style(&t, "tre"), first);
    assert_eq!(style(&t, "fyra").color, Some([255; 4]));
    assert_eq!((style(&t, "fem").size, style(&t, "fem").font.as_deref()), (Some(0.2), Some("Times")));
    assert_eq!((t.place.horizontal, t.place.vertical, t.place.margins), (Align::Start, Align::Start, (0.1, 0.0, 0.1)));

    let t = line("Default,,0,0,0,,{\\an9\\pos(500,125)\\fad(100,200)\\t(0,1,\\fs5\\c&HFF&)\\clip(m 0 0 l 1 1)\\bord2\\blur1}Plats");
    assert_eq!((t.place.x, t.place.y), (Some(0.5), Some(Height::Part(0.25))));
    assert_eq!((t.place.horizontal, t.place.vertical), (Align::End, Align::Start));
    assert_eq!(style(&t, "Plats"), style(&line("Default,,0,0,0,,Plats"), "Plats"));

    let t = line("Default,,0,0,0,,{\\p1}m 0 0 l 100 0 100 100{\\p0}Kvar{\\k20}ao{\\move(100,50,9,9)}ke");
    assert_eq!((t.plain().as_str(), t.place.x), ("Kvaraoke", Some(0.1)));
    let only = format!("{ASS}Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{{\\p1}}m 0 0 l 100 0\n");
    assert!(ass::file(&only).is_empty());
}

#[test]
fn gamla_ssa_filer() {
    let data = "[Script Info]\nScriptType: v4.00\n[V4 Styles]\n\
        Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, TertiaryColour, BackColour, Bold, Italic, \
        BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, AlphaLevel, Encoding\n\
        Style: Default,Arial,28,65535,0,255,0,-1,0,1,2,0,6,0,0,0,0,0\n[Events]\n\
        Format: Marked, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n\
        Dialogue: Marked=0,0:00:01.50,0:00:02.00,*Default,,0,0,0,,Uppe{\\a10}\n\
        Dialogue: Marked=0,0:00:03.50,0:00:04.00,Default,,0,0,0,,Uppe\n";
    let cues = file(data.as_bytes());
    assert_eq!((cues.len(), cues[0].start), (2, 135_000));
    let place = |n: usize| (text(&cues[n]).place.horizontal, text(&cues[n]).place.vertical);
    assert_eq!((place(0), place(1)), ((Align::Center, Align::Center), (Align::Center, Align::Start)));
    let s = style(text(&cues[0]), "Uppe");
    assert_eq!((s.color, s.outline, s.bold), (Some([255, 255, 0, 255]), Some([255, 0, 0, 255]), true));
}

/// MicroDVD as FFmpeg reads it: times, style, lines and place.
#[test]
fn microdvd_som_ffmpeg() {
    let source = "{1}{1}25\n{25}{50}{P:0}Topp\n{75}{100}{P:1}Botten\n{125}{150}{y:i}Rad ett|rad två\n{175}{200}{Y:b}Rad ett|rad två\n\
        {225}{250}{c:$0000ff}Röd|vit\n{275}{300}/Lutar|rak\n{425}{450}{Y:b,u}{c:$102030}Allt|möjligt\n";
    let file_ = Temp::with("facit.sub", source.as_bytes());
    let theirs = ass::file(&String::from_utf8(ffmpeg(&["-f", "microdvd", "-i", &file_.0, "-f", "ass"], &[])).unwrap());
    let ours = file(source.as_bytes());
    assert_eq!((ours.len(), theirs.len()), (7, 7));
    for (a, b) in ours.iter().zip(&theirs) {
        assert_eq!((a.start, a.end), (b.start, b.end));
        assert_eq!(letters(text(a), true), letters(text(b), true));
        assert_eq!(text(a).place.vertical, text(b).place.vertical);
    }
}

#[test]
fn microdvd_bildfrekvens_och_konstiga_rader() {
    let at = |source: &str, rate: Option<f64>| dopeplayer::text::file_at(source.as_bytes(), None, None, || rate);
    let times = |cues: &[Cue]| cues.iter().map(|c| (c.start, c.end.unwrap())).collect::<Vec<_>>();
    let plain = "{240}{480}Hej\n{720}{}Utan slut\n{960}{1200}|\n{1200}{1100}Baklänges\n{1440}{}Sist{hej}\n";
    assert_eq!(times(&at(plain, Some(24.0))), [(900_000, 1_800_000), (2_700_000, 3_150_000), (5_400_000, 5_850_000)]);
    assert_eq!(at(plain, None)[0].start, 900_900, "23,976 när inget är känt");
    assert_eq!(text(&at(plain, None)[2]).plain(), "Sist{hej}");
    // What the file says goes before the film, and is not a text.
    for head in ["{1}{1}24.000", "{0}{0}24", "{1}{1}24,0 "] {
        assert_eq!(times(&at(&format!("\u{feff}{head}\r\n{plain}"), Some(50.0)))[0], (900_000, 1_800_000), "{head}");
    }
    let styled = at("{DEFAULT}{}{Y:i}{c:$00ffff}\n{0}{25}Gul|{c:$zz}text\n{30}{55}{c:$ff0000}Blå", Some(25.0));
    let style = |cue: &Cue, line: usize| (text(cue).lines[line].spans[0].style.italic, text(cue).lines[line].spans[0].style.color.unwrap());
    assert_eq!([style(&styled[0], 0), style(&styled[0], 1), style(&styled[1], 0)], [(true, [255, 255, 0, 255]), (true, [255, 255, 0, 255]), (true, [0, 0, 255, 255])]);
    // None of this is MicroDVD, or can be read.
    for other in ["{a}{b}c", "{1}2", "", "{", "1\n00:00:01,000 --> 00:00:02,000\n{1}Hej\n"] {
        assert!(!dopeplayer::text::microdvd::is(other), "{other}");
    }
    let mut r = Random(77);
    for _ in 0..2000 {
        let odd: String = (0..60).map(|_| ["{", "}", "1", "9", ":", "y", "|", "/", "\n", "$", "å", "{0}{9}"][r.below(12)]).collect();
        at(&odd, Some(25.0));
    }
}

/// Direction characters in a Swedish text do nothing, but in Hebrew they are needed.
#[test]
fn riktningstecken_i_svensk_text() {
    let shown = |source: &str, language: Option<&str>| {
        let cue = Cue { start: 0, end: None, content: Content::Text(srt::body(source).unwrap()) };
        text(&Look::default().apply(&cue, language.map(std::sync::Arc::from).as_ref(), false)).plain()
    };
    let turned = "\u{202b}- Vad gör du?\u{202c}\n\u{200f}<i>Ingenting!\u{200e}</i>\u{2067}\u{61c}";
    for language in [Some("swe"), Some("en"), None] {
        assert_eq!(shown(turned, language), "- Vad gör du?\nIngenting!");
    }
    assert!(shown(turned, Some("heb")).contains('\u{202b}') && shown("\u{200f}2024!", Some("ar-EG")).contains('\u{200f}'));
    let mixed = "\u{200f}שלום 5!";
    assert_eq!(shown(mixed, Some("swe")), mixed, "här finns bokstäver åt vänster");
    // And other invisible characters are not touched.
    assert_eq!(shown("sam\u{ad}tal \u{200b}nu", Some("swe")), "sam\u{ad}tal \u{200b}nu");
}
