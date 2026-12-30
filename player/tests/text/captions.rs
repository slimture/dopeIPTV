//! Closed captions in American TV, from an encoder of our own. FFmpeg is the reference for line 21.
use crate::cc::*;
use crate::common::{Temp, ffmpeg};
use crate::tools::{Random, peak};
use dopeplayer::demux::{Codec, Packet, PageKind, TextPage, Track};
use dopeplayer::text::{Content, Decoder, SECOND, Text, Timeline, captions::Finder};
use std::time::Instant;

/// Pictures of one thirtieth, as in the broadcasts.
const FRAME: i64 = 3000;

fn page(language: Option<&str>, digital: bool, number: u8) -> TextPage {
    TextPage { language: language.map(Into::into), hearing_impaired: true, kind: PageKind::Caption { digital, number } }
}

fn decoder(digital: bool, number: u8) -> Decoder {
    let pages = vec![page(None, digital, number)];
    Decoder::new(&Track { pages, ..Track::new(1, Codec::Cea608) }, 0).unwrap()
}

/// Every time what is visible changes: which picture, and the text.
fn changes(coder: &Coder, mut decoder: Decoder, frames: usize) -> Vec<(usize, Option<Text>)> {
    let (mut line, mut out) = (Timeline::new(), vec![]);
    let mut last = None;
    for frame in 0..frames {
        let time = frame as i64 * FRAME;
        line.extend(decoder.decode(&Packet { data: coder.plain(frame), ..Packet::default() }, Some(time)));
        let seen = line.visible(time);
        assert!(seen.len() < 2);
        let now = seen.first().map(|c| match &c.content {
            Content::Text(t) => t.clone(),
            Content::Bitmap(_) => panic!("a picture"),
        });
        if now != last {
            out.push((frame, now.clone()));
            last = now;
        }
    }
    out
}

fn words(changes: &[(usize, Option<Text>)]) -> Vec<(usize, String)> {
    changes.iter().map(|(n, t)| (*n, t.as_ref().map_or(String::new(), Text::plain))).collect()
}

fn shown(coder: &Coder, number: u8, frames: usize) -> Vec<(usize, String)> {
    words(&changes(coder, decoder(false, number), frames))
}

/// What is visible last.
fn last(coder: &Coder) -> Text {
    changes(coder, decoder(false, 1), 400).pop().unwrap().1.unwrap()
}

fn list(right: &[(usize, &str)]) -> Vec<(usize, String)> {
    right.iter().map(|(n, t)| (*n, t.to_string())).collect()
}

#[test]
fn texten_syns_nar_den_ar_klar_i_alla_fyra_kanalerna() {
    let mut coder = Coder::default();
    coder.pop(40, 1, &[(14, 0, "HELLO"), (15, 5, "THERE")]);
    coder.line(80, 1, &command(1, EDM));
    coder.pop(60, 3, &[(1, 9, "HOLA")]);
    // The channels in the same field take turns.
    coder.pop(140, 2, &[(15, 0, "TWO")]);
    coder.pop(190, 1, &[(15, 0, "ONE")]);
    coder.pop(160, 4, &[(15, 0, "FOUR")]);
    assert_eq!(shown(&coder, 1, 220), list(&[(40, "HELLO\nTHERE"), (80, ""), (190, "ONE")]));
    assert_eq!(shown(&coder, 2, 220), list(&[(140, "TWO")]));
    assert_eq!(shown(&coder, 3, 220), list(&[(60, "HOLA")]));
    assert_eq!(shown(&coder, 4, 220), list(&[(160, "FOUR")]));
    let first = changes(&coder, decoder(false, 1), 50).remove(0).1.unwrap();
    // Rows 14 and 15 of 15 lie far down among 25, and 32 columns in the middle of 40.
    assert_eq!([first.lines[0].cell, first.lines[1].cell], [Some((21, 4)), Some((22, 9))]);
    let mut finder = Finder::default();
    let found: Vec<_> = (0..220).flat_map(|n| finder.look(&coder.plain(n))).collect();
    assert_eq!(found, [1, 3, 2, 4].map(|number| PageKind::Caption { digital: false, number }));
}

#[test]
fn rullande_text() {
    let mut coder = Coder::default();
    let mut at = 10;
    for text in ["ONE", "TWO", "SIX", "TEN"] {
        at = coder.line(at, 1, &[command(1, RU2), command(1, CR), place(1, 15, 0), letters(text)].concat()) + 10;
    }
    let got = shown(&coder, 1, at);
    let ends: Vec<&str> = got.iter().map(|g| g.1.as_str()).filter(|t| t.len() == 3 || t.len() == 7).collect();
    assert_eq!(ends, ["ONE", "ONE", "ONE\nTWO", "TWO", "TWO\nSIX", "SIX", "SIX\nTEN"], "den första flyttar upp");
    // The whole box moves along when the row is changed, and fewer rows remove the topmost.
    at = coder.line(at, 1, &place(1, 5, 0));
    let moved = changes(&coder, decoder(false, 1), at).pop().unwrap().1.unwrap();
    assert_eq!((moved.plain().as_str(), moved.lines[0].cell.unwrap().0, moved.lines[1].cell.unwrap().0), ("SIX\nTEN", 6, 8));
    at = coder.line(at, 1, &[command(1, RU3), command(1, CR), letters("AB"), command(1, RU2)].concat());
    assert_eq!(shown(&coder, 1, at + 1).pop().unwrap().1, "TEN\nAB");
    // A finished text removes the rolling one.
    coder.pop(at + 40, 1, &[(1, 0, "NEW")]);
    assert_eq!(shown(&coder, 1, at + 50).pop().unwrap(), (at + 40, "NEW".into()));
}

#[test]
fn direkt_pa_skarmen_och_rattningar() {
    let mut coder = Coder::default();
    let at = coder.line(0, 1, &[command(1, RDC), place(1, 2, 0), letters("ABCD")].concat());
    assert_eq!(shown(&coder, 1, at), list(&[(4, "AB"), (5, "ABCD")]));
    let at = coder.line(at, 1, &command(1, 0x21)); // One step back, once although it is sent twice.
    let at = coder.line(at, 1, &[letters("XY"), place(1, 2, 0), control(1, 0x17, 0x22), command(1, 0x24)].concat());
    assert_eq!(shown(&coder, 1, at + 1).pop().unwrap().1, "AB");
    // After column 32 the last letter is replaced.
    let long = "abcdefghijklmnopqrstuvwxyz0123456789";
    coder.line(at, 1, &[place(1, 4, 0), letters(long)].concat());
    let text = last(&coder);
    assert_eq!(text.lines[1].plain(), "abcdefghijklmnopqrstuvwxyz012349");
}

#[test]
fn farger_och_stilar() {
    let mut coder = Coder::default();
    let red = control(1, 0x14, 0x60 | 4 << 1 | 1); // Row 15, red and underlined.
    let pairs = [
        command(1, RDC), red, letters("AB"), control(1, 0x11, 0x2e), letters("CD"), control(1, 0x11, 0x22), letters("EF"),
        command(1, 0x28), letters("GH "), control(1, 0x10, 0x2a), letters("IJ"), control(1, 0x17, 0x2e), letters("KL"),
    ];
    coder.line(0, 1, &pairs.concat());
    let text = last(&coder);
    assert_eq!(text.plain(), "AB CD EF GH IJ KL");
    let style = |word: &str| text.lines[0].spans.iter().find(|s| s.text.contains(word)).unwrap().style.clone();
    let (red, green, yellow) = (Some([255, 0, 0, 255]), Some([0, 255, 0, 255]), Some([255, 255, 0, 255]));
    let seen = |w: &str| (style(w).color, style(w).italic, style(w).underline, style(w).flash, style(w).background);
    assert_eq!(seen("AB"), (red, false, true, false, None));
    assert_eq!(seen("CD"), (red, true, false, false, None));
    assert_eq!(seen("EF"), (green, false, false, false, None));
    assert_eq!(seen("GH"), (green, false, false, true, None));
    assert_eq!(seen("IJ"), (green, false, false, true, yellow));
    assert_eq!(seen("KL"), (Some([0, 0, 0, 255]), false, false, true, yellow));
}

#[test]
fn trasiga_bytes_och_det_som_inte_ar_textning() {
    let mut coder = Coder::default();
    let mut pairs = [command(1, RDC), place(1, 15, 0), letters("ABCDEF")].concat();
    pairs[5][0] ^= 0x80; // C becomes a box.
    pairs[0][1] ^= 0x80; // The first RDC is lost, but the second is enough.
    let at = coder.line(0, 1, &pairs);
    assert_eq!(last(&coder).plain(), "AB█DEF");
    // A repetition with an error in the first is still a repetition.
    let mut back = command(1, 0x21);
    back[1][0] ^= 0x80;
    let at = coder.line(at, 1, &back);
    assert_eq!(last(&coder).plain(), "AB█DE");
    // In text mode it is not captions.
    let at = coder.line(at, 1, &[command(1, 0x2a), letters("TABLES"), command(1, RDC), letters("F")].concat());
    assert_eq!(last(&coder).plain(), "AB█DEF");
    // Data about the program in the other field, in the middle of a text.
    let xds: Vec<[u8; 2]> = [[1, 3], [b'N', b'A'], [b'M', b'E'], [0x0f, 0x1d]].iter().map(|p| [odd(p[0]), odd(p[1])]).collect();
    coder.line(at, 3, &[command(3, RDC), letters("HO"), xds, command(3, RDC), letters("LA")].concat());
    assert_eq!(shown(&coder, 3, 300).pop().unwrap().1, "HOLA");
}

#[test]
fn gammal_text_forsvinner() {
    let mut coder = Coder::default();
    coder.pop(40, 1, &[(15, 0, "STUCK")]);
    // Padding does not count as the channel being alive.
    (100..3000).for_each(|n| { coder.line(n, 1, &[[0x80, 0x80]]); });
    let got = shown(&coder, 1, 3000);
    assert_eq!((got.len(), &got[1].1[..]), (2, ""));
    assert!((40 + 16 * 30..=41 + 20 * 30).contains(&got[1].0), "{got:?}");
    // It shows as long as the channel does something, also when that is hidden.
    (60..3000).step_by(300).for_each(|n| { coder.line(n, 1, &command(1, RCL)); });
    assert_eq!(shown(&coder, 1, 3000), list(&[(40, "STUCK")]));
    // The digital one has an end too.
    let mut coder = Coder::default();
    coder.service(5, 1, &[window(0, 1, 20), b"STUCK".to_vec()].concat());
    let got = words(&changes(&coder, decoder(true, 1), 3000));
    assert_eq!((got[0].clone(), got[1].1.as_str()), ((5, "STUCK".into()), ""));
}

/// A visible window at the bottom center, with this many rows and columns.
fn window(id: u8, rows: u8, columns: u8) -> Vec<u8> {
    // The point at the bottom center, at 74 of 75 and 105 of 210.
    vec![0x98 | id, 0x20, 74, 105, 7 << 4 | (rows - 1), columns - 1, 1 << 3 | 1]
}

#[test]
fn digitala_fonster_och_pennor() {
    let mut coder = Coder::default();
    coder.service(10, 1, &[window(0, 2, 32), b"One\rTwo".to_vec()].concat());
    // Rolls, removes a character and changes color.
    coder.service(20, 1, b"\rThreX\x08e\x91\x30\x00\x00!\x90\x05\xc0?");
    // A hidden window is filled and then shown, instead of the first.
    let mut hidden = window(3, 1, 32);
    hidden[1] = 0;
    coder.service(30, 1, &[hidden, b"\x10\x34\x7f\xe9\x18\x20\xac\x10\x79".to_vec()].concat());
    coder.service(40, 1, &[0x8b, 0b1001]);
    coder.service(50, 1, &[0x88, 0b1000]);
    coder.service(60, 1, &[0x8c, 0xff]);
    let all = changes(&coder, decoder(true, 1), 100);
    assert_eq!(words(&all), list(&[(10, "One\nTwo"), (20, "Two\nThree!?"), (40, "”♪é€⅞"), (50, "")]));
    let cells = |n: usize| all[n].1.as_ref().unwrap().lines.iter().map(|l| l.cell.unwrap()).collect::<Vec<_>>();
    assert_eq!((cells(0), cells(2)), (vec![(20, 4), (22, 4)], vec![(22, 4)]));
    let spans = &all[1].1.as_ref().unwrap().lines[1].spans;
    assert_eq!((spans[1].text.as_str(), spans[1].style.color), ("!", Some([255, 0, 0, 255])));
    assert!(spans[2].style.italic && spans[2].style.underline && spans[2].style.size.is_none());
}

#[test]
fn digital_radbrytning_justering_och_platser() {
    let text = |data: &[&[u8]]| {
        let mut coder = Coder::default();
        data.iter().enumerate().for_each(|(n, d)| coder.service(n, 1, d));
        changes(&coder, decoder(true, 1), 100).pop().unwrap().1.unwrap()
    };
    let mut wraps = window(0, 3, 10);
    wraps[6] = 4 << 3 | 1;
    assert_eq!(text(&[&wraps, b"The quick brown fox"]).plain(), "The quick\nbrown fox");
    assert_eq!(text(&[&window(0, 3, 10), b"The quick brown fox"]).plain(), "The quick \nbrown fox".replace(" \n", "\n"));
    let mut right = window(0, 1, 32);
    right[6] = 1 << 3 | 1;
    let set = |justify: u8| [&right[..], &[0x97, 0, 0, justify, 0], b"abcd"].concat();
    assert_eq!([0, 1, 2].map(|j| text(&[&set(j)]).lines[0].cell.unwrap()), [(22, 4), (22, 32), (22, 18)]);
    // Percent instead of the grid, and place 2,4 for the pen.
    let top = [0x98, 0x20, 0x80, 0, 3, 31, 9, 0x92, 2, 4, b'x'];
    assert_eq!(text(&[&top]).lines[0].cell, Some((5, 4)));
    // Two windows at the same time become lines in the same text, from top to bottom.
    let two = text(&[&[&window(0, 1, 32)[..], b"down"].concat(), &[0x99, 0x20, 0, 105, 1 << 4, 31, 9, b'u', b'p']]);
    assert_eq!(two.plain(), "up\ndown");
}

#[test]
fn digital_paus_och_tappade_paket() {
    let run = |coder: &Coder| words(&changes(coder, decoder(true, 1), 200));
    let mut coder = Coder::default();
    coder.service(10, 1, &[window(0, 1, 32), b"now".to_vec()].concat());
    coder.service(20, 1, b"\x8d\x0a\x0clater"); // One second.
    coder.service(25, 1, b"!");
    // Something happens in every picture, but not for the service.
    (0..200).for_each(|n| { coder.line(n, 1, &[[0x80, 0x80]]); });
    assert_eq!(run(&coder), list(&[(10, "now"), (50, "later!")]));
    let mut undone = coder.clone();
    undone.service(30, 1, &[0x8e]);
    assert_eq!(run(&undone), list(&[(10, "now"), (30, "later!")]));
    let mut full = coder.clone();
    (0..5).for_each(|n| full.service(30 + n, 1, &[b'.'; 30]));
    assert_eq!(run(&full)[1].0, 34, "mer än 128 bytes får inte vänta");
    let mut reset = coder;
    reset.service(30, 1, &[0x8f]);
    assert_eq!(run(&reset), list(&[(10, "now"), (30, "")]));
    // A code split between two blocks is whole, but not if something in between was lost.
    let mut split = Coder::default();
    split.service(1, 1, &[window(0, 1, 32), b"a\x91\x30".to_vec()].concat());
    split.service(2, 2, b"other");
    split.service(3, 1, b"\x00\x00b");
    assert_eq!(run(&split).pop().unwrap().1, "ab");
    split.frames.remove(&2);
    assert_eq!(run(&split).pop().unwrap().1, "ab");
    // A shorter packet than it says: the blocks that are whole apply.
    let mut short = Coder::default();
    let body = [&[1 << 5 | 9][..], &window(0, 1, 32), b"ok", &[1 << 5 | 20]].concat();
    short.packet(3, &body);
    short.frames.get_mut(&3).unwrap()[0][1] |= 0x3f;
    short.service(5, 1, b"!");
    assert_eq!(run(&short), list(&[(5, "ok!")]));
}

#[test]
fn utokade_tjanster_och_vad_som_finns() {
    let mut coder = Coder::default();
    coder.service(1, 9, &[window(0, 1, 32), b"nine".to_vec()].concat());
    coder.service(2, 6, b"utan");
    coder.service(3, 6, &window(0, 1, 32));
    coder.service(4, 6, b"six");
    assert_eq!(words(&changes(&coder, decoder(true, 9), 10)), list(&[(1, "nine")]));
    let mut finder = Finder::default();
    let found: Vec<_> = (0..9).flat_map(|n| finder.look(&coder.plain(n)).into_iter().map(move |k| (n, k))).collect();
    assert_eq!(found, [(1, PageKind::Caption { digital: true, number: 9 }), (4, PageKind::Caption { digital: true, number: 6 })]);
}

#[test]
fn den_ena_sorten_tar_over_nar_den_andra_saknas() {
    let run = |coder: &Coder, pages: Vec<TextPage>| {
        let decoder = Decoder::new(&Track { pages, ..Track::new(1, Codec::Cea608) }, 0).unwrap();
        words(&changes(coder, decoder, 4000))
    };
    let mut line = Coder::default();
    line.pop(40, 1, &[(15, 0, "OLD")]);
    let mut digital = Coder::default();
    digital.service(40, 1, &[window(0, 1, 32), b"new".to_vec()].concat());
    assert_eq!(run(&line, vec![page(None, true, 1)])[0], (40, "OLD".into()));
    assert_eq!(run(&digital, vec![page(None, false, 1)])[0], (40, "new".into()));
    // The languages in the table differ: then they are not the same captions.
    let apart = vec![page(Some("eng"), true, 1), page(Some("spa"), false, 1)];
    assert_eq!(run(&line, apart), []);
    // If both exist the chosen one applies, even if the other gets there first.
    let mut both = line.clone();
    both.service(45, 1, &[window(0, 1, 32), b"new".to_vec()].concat());
    assert_eq!(run(&both, vec![page(None, true, 1)])[..2], list(&[(40, "OLD"), (45, "new")]));
    assert_eq!(run(&both, vec![page(None, false, 1)])[0], (40, "OLD".into()));
    both.pop(3000, 1, &[(15, 0, "AGAIN")]);
    assert!(run(&both, vec![page(None, true, 1)]).contains(&(3000, "AGAIN".into())), "den digitala har tystnat");
}

#[test]
fn slumpad_data() {
    let mut r = Random(608);
    let start = Instant::now();
    for round in 0..300 {
        let mut decoders = [decoder(false, 1), decoder(false, 4), decoder(true, 1), decoder(true, 6)];
        let mut finder = Finder::default();
        let mut line = Timeline::new();
        let (mut time, mut latest) = (0i64, 0);
        let most = peak(|| {
            for _ in 0..400 {
                let mut data = Vec::new();
                for _ in 0..r.below(31) {
                    let kind = r.below(4) as u8;
                    let pair = [r.next() as u8, r.next() as u8];
                    // Usually real codes, otherwise it rarely gets further than the parity.
                    data.extend(match (kind, r.below(4)) {
                        (0 | 1, 0..=2) => [kind, odd(0x10 | pair[0] & 0xf), odd(0x20 | pair[1])],
                        (0 | 1, _) => [kind, odd(pair[0]), odd(pair[1])],
                        (3, 0..=2) => [3, pair[0] & 0xc7, 1 << 5 | pair[1] & 0x1f],
                        (2, 0) => [2, 0x80 | pair[0] & 0x1f, pair[1]],
                        _ => [kind, pair[0], pair[1]],
                    });
                }
                if r.below(20) == 0 {
                    data.truncate(r.below(data.len() + 1));
                }
                time = if r.below(100) == 0 { (r.next() as i64) << r.below(20) } else { time + FRAME };
                latest = latest.max(time);
                finder.look(&data);
                let packet = Packet { data, discontinuity: r.below(50) == 0, ..Packet::default() };
                for decoder in &mut decoders {
                    line.extend(decoder.decode(&packet, Some(time)));
                }
                for cue in line.visible(time) {
                    let Content::Text(text) = &cue.content else { panic!("a picture") };
                    assert!(cue.end.is_some_and(|e| e <= latest.saturating_add(40 * SECOND)));
                    assert!(text.lines.iter().all(|l| l.cell.is_some_and(|c| c.0 < 25 && c.1 < 40)));
                }
            }
        });
        assert!(most < 30.0, "{most} MB i varv {round}");
        // A whole text afterward comes out right, after a jump.
        let mut coder = Coder::default();
        coder.pop(40, 1, &[(15, 0, "CLEAN")]);
        decoders[0].reset();
        let [first, ..] = decoders;
        assert_eq!(words(&changes(&coder, first, 60)), list(&[(40, "CLEAN")]));
    }
    println!("120 000 bilder med fyra avkodare på {:?}", start.elapsed());
}

/// The texts that FFmpeg finds in the stream: the start in hundredths, and the words.
fn facit(ts: &[u8]) -> Vec<(i64, String)> {
    let file = Temp::unique("-cc.ts");
    std::fs::write(&file.0, ts).unwrap();
    let source = format!("movie={}[out0+subcc]", file.0);
    let out = ffmpeg(&["-f", "lavfi", "-i", &source, "-map", "0:s", "-c:s", "ass", "-f", "ass"], &[]);
    let text = String::from_utf8(out).unwrap();
    let hundredths = |t: &str| {
        let part: Vec<i64> = t.split([':', '.']).map(|p| p.parse().unwrap()).collect();
        ((part[0] * 60 + part[1]) * 60 + part[2]) * 100 + part[3]
    };
    let lines = text.lines().filter_map(|l| l.strip_prefix("Dialogue: "));
    lines.map(|l| {
        let part: Vec<&str> = l.splitn(10, ',').collect();
        // The brace without a backslash is style, and a space at the end is not visible.
        let (mut words, mut inside) = (String::new(), false);
        for c in part[9].replace("\\N", "\n").replace("\\h", " ").chars() {
            match c {
                '{' if !inside => inside = true,
                '}' if inside => inside = false,
                c if !inside => words.push(c),
                _ => {}
            }
        }
        (hundredths(part[1]), words.lines().map(str::trim).collect::<Vec<_>>().join("\n"))
    }).collect()
}

#[test]
fn rad_21_som_ffmpeg() {
    let mut r = Random(21);
    let (mut coder, mut frame, mut right) = (Coder::default(), 0, Vec::new());
    for n in 0..150 {
        let count = 1 + r.below(3);
        let first = 1 + r.below(16 - count) as u8;
        let mut pairs = [command(1, ENM), command(1, RCL)].concat();
        for row in 0..count as u8 {
            pairs.extend(place(1, first + row, r.below(20) as u8));
            let mut words = String::from("a");
            let mut before = Vec::new();
            for _ in 0..r.below(9) {
                // Ordinary, special and extended characters, and styles in the middle.
                let code = match r.below(6) {
                    0 => control(1, 0x11, 0x30 + [0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15][r.below(15)]),
                    1 => control(1, 0x12 + r.below(2) as u8, 0x20 + r.below(32) as u8),
                    2 => control(1, 0x11, 0x20 + r.below(16) as u8),
                    _ => {
                        words.push((b'!' + r.below(94) as u8) as char);
                        before.clear();
                        continue;
                    }
                };
                // Braces cannot be told from the style in the reference. The same character twice in a row is four
                // identical codes: two characters, but one in FFmpeg.
                let brace = [0x29, 0x2a].iter().any(|b| code == control(1, 0x13, *b));
                if brace || code == before {
                    continue;
                }
                if code[0][0] & 0x7f != 0x11 {
                    words.push('x'); // What the extended one replaces.
                }
                pairs.extend(flush(&mut words, code.clone()));
                before = code;
            }
            words.push('z');
            pairs.extend(flush(&mut words, Vec::new()));
        }
        frame = coder.line(frame, 1, &pairs);
        coder.line(frame, 1, &command(1, EOC));
        frame += 20;
        if n % 3 == 0 {
            frame = coder.line(frame, 1, &command(1, EDM)) + 5;
        }
    }
    let film = ffmpeg(
        &["-f", "lavfi", "-i", &format!("color=gray:s=64x64:r=30:d={}", frame / 30 + 1), "-c:v", "mpeg2video", "-g", "15", "-bf", "2",
          "-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts"],
        &[],
    );
    let theirs = facit(&with_captions(&film, &[], &coder));
    for (at, text) in shown(&coder, 1, frame) {
        if !text.is_empty() {
            let text = text.lines().map(str::trim).collect::<Vec<_>>().join("\n");
            right.push((at as i64, text));
        }
    }
    assert_eq!(theirs.len(), right.len());
    let zero = theirs[0].0 * 3 - right[0].0 * 10;
    let mut other = 0;
    for ((time, theirs), (at, ours)) in theirs.iter().zip(&right) {
        assert!((time * 3 - zero - at * 10).abs() <= 10, "bild {at}: {time}");
        // Some characters exist in several forms in Unicode, and there they have chosen another.
        let same = |c| match c {
            '—' => '-',
            '•' => '·',
            '│' | '¦' => '|',
            '´' | '‘' | '’' | '\'' => '\'',
            c => c,
        };
        let plain = |s: &str| s.chars().map(same).collect::<String>();
        if plain(theirs) != plain(ours) {
            println!("bild {at}: {theirs:?} men vi {ours:?}");
            other += 1;
        }
    }
    println!("{} texter, {other} olika", right.len());
    assert_eq!(other, 0);
}

/// The letters that are waiting, and then the code.
fn flush(words: &mut String, code: Vec<[u8; 2]>) -> Vec<[u8; 2]> {
    [letters(&std::mem::take(words)), code].concat()
}
