//! Teletext against libzvbi, and handwritten streams for time, gaps and starting midway.
use crate::tools::{Random, text};
use crate::writer::{Flags, Line, enhancement, ham, ham24, header, parity, row, teletext_pes, triplet};
use crate::zvbi::{Cell, Zvbi};
use dopeplayer::text::teletext::Teletext;
use dopeplayer::text::{Event, Text};

const SUBTITLE: Flags = Flags {
    erase: true,
    subtitle: true,
    newsflash: false,
    hide_header: true,
    inhibit: false,
    serial: true,
    option: 2,
    subcode: 0,
};

/// A line in a box, as the broadcasters do it: often double height, color and two box characters.
fn boxed(words: &str) -> Vec<u8> {
    [b"\x0d\x0b\x0b", words.as_bytes(), b"\x0a\x0a"].concat()
}

fn end() -> Line {
    header(1, 0xff, Flags { subcode: 0x3f7e, serial: true, ..Flags::default() }, b"")
}

fn decode(d: &mut Teletext, lines: &[Line], time: i64) -> Vec<Event> {
    d.decode(&teletext_pes(lines), Some(time), false)
}

fn page(events: &[Event]) -> &Text {
    match events {
        [Event::Page(cue)] => text(cue),
        other => panic!("{other:?}"),
    }
}

/// Our lines back to the grid. Empty cells are missing.
fn grid(text: Option<&Text>) -> Vec<Option<(String, [u8; 3], [u8; 3], [bool; 5])>> {
    let mut cells = vec![None; 1000];
    for line in text.iter().flat_map(|t| &t.lines) {
        let (row, mut column) = line.cell.unwrap();
        for span in &line.spans {
            let s = &span.style;
            let rgb = |c: Option<[u8; 4]>| c.unwrap()[..3].try_into().unwrap();
            let mut letters: Vec<String> = Vec::new();
            for c in span.text.chars() {
                if ('\u{300}'..='\u{36f}').contains(&c) {
                    letters.last_mut().unwrap().push(c);
                } else {
                    letters.push(c.into());
                }
            }
            for letter in letters {
                let look = [s.double_height, s.double_width, s.flash, s.bold, s.italic];
                cells[usize::from(row) * 40 + usize::from(column)] =
                    Some((letter, rgb(s.color), rgb(s.background), look));
                column += if s.double_width { 2 } else { 1 };
            }
        }
    }
    cells
}

/// libzvbi has numbers of its own for mosaics and a few other characters.
fn same(ours: &str, theirs: char) -> bool {
    let code = theirs as u32;
    if (0xee00..0xef00).contains(&code) {
        // Contiguous and separated cells, with the character code in the seven lowest bits.
        let code = (code & 0x7f) as u8;
        let pattern = code & 0x1f | code >> 1 & 0x20;
        let want = match pattern {
            0 => ' ',
            21 => '▌',
            42 => '▐',
            63 => '█',
            n => {
                let skipped = u32::from(n > 21) + u32::from(n > 42) + 1;
                char::from_u32(0x1fb00 + u32::from(n) - skipped).unwrap()
            }
        };
        return ours == want.to_string();
    }
    ours.starts_with(theirs) || TWINS.contains(&(ours, theirs)) || theirs == '\u{a0}' && ours == " "
}

fn compare(name: &str, ours: Option<&Text>, theirs: &[Cell], known: &mut Vec<(String, char)>) -> usize {
    let cells = grid(ours);
    let mut compared = 0;
    for (n, (a, b)) in cells.iter().zip(theirs).enumerate() {
        let at = format!("{name}: rad {} kolumn {}: {a:?} mot {b:?}", n / 40, n % 40);
        if b.size > 3 {
            assert!(a.is_none(), "{at}");
            continue;
        }
        let blank = !b.visible || b.c == ' ' || b.concealed || b.c == '\u{ee20}' || b.c == '\u{ee00}';
        match a {
            None => assert!(blank, "{at}"),
            Some((letter, color, background, [tall, wide, flash, bold, italic])) => {
                if !(blank && letter == " ") && !same(letter, b.c) {
                    let pair = (letter.clone(), b.c);
                    if !known.contains(&pair) {
                        known.push(pair);
                    }
                }
                assert!(b.visible, "{at}");
                assert_eq!((*background, *tall), (b.background, b.size & 2 != 0), "{at}");
                assert_eq!((*bold, *italic), (b.bold, b.italic), "{at}");
                if letter != " " {
                    assert_eq!((*color, *flash, *wide), (b.color, b.flash, b.size & 1 != 0), "{at}");
                }
                compared += 1;
            }
        }
    }
    compared
}

/// Languages that give the different groups of character tables, their number in libzvbi, and those C12
/// to C14 that table 32 has something for.
const GROUPS: [(&str, u32, &[u8]); 6] = [
    ("swe", 0, &[0, 1, 2, 3, 4, 5, 6]),
    ("pol", 8, &[0, 1, 2, 3, 4, 6]),
    ("tur", 16, &[0, 1, 2, 3, 4, 5, 6]),
    ("hrv", 24, &[5, 7]),
    ("rus", 32, &[0, 1, 2, 3, 4, 5, 6]),
    ("gre", 48, &[6, 7]),
];

/// The same character in the standard's picture, but with another code in Unicode: accents by
/// themselves, euro, dashes, and letters that libzvbi has given a foreign twin. We have chosen the one
/// the language uses.
const TWINS: [(&str, char); 23] = [
    // Places 2/4 and 2/6 in the Cyrillic supplement: that is what table 41 says.
    ("$", ' '),
    (" ", '#'),
    ("`", 'ˋ'),
    ("´", 'ˊ'),
    ("¯", 'ˉ'),
    ("¸", 'ˏ'),
    ("_", 'ˍ'),
    ("―", '—'),
    ("€", '₠'),
    ("α", 'ɑ'),
    ("Ω", '\u{2126}'),
    ("Đ", 'Ð'),
    ("đ", 'ð'),
    ("Ż", 'Ƶ'),
    ("₺", '\u{e800}'),
    ("Ă", 'Ǎ'),
    ("ă", 'ǎ'),
    ("Î", 'Í'),
    ("ę", 'ȩ'),
    ("ї", 'ï'),
    ("΄", '\u{374}'),
    ("«", '<'),
    ("»", '>'),
];

#[test]
fn alla_tecken_i_alla_lander_som_libzvbi() {
    let zvbi = Zvbi::new("tecken");
    let (mut known, mut compared) = (Vec::new(), 0);
    for (language, region, options) in GROUPS {
        for &option in options {
            let flags = Flags { option, ..SUBTITLE };
            let mut lines = vec![header(1, 0x99, flags, b"")];
            // All characters on the page, then G0 and G2 from packet 26, and all accents.
            for n in 0..3u8 {
                let all: Vec<u8> = (0..32).map(|c| 0x20 + n * 32 + c).collect();
                lines.push(row(1, 1 + n, &[b"\x0b\x0b", &all[..]].concat()));
            }
            let mut extra: Vec<[u8; 3]> = Vec::new();
            // In alphabets other than Latin libzvbi always takes Latin characters for 0x10. The standard says that
            // the chosen alphabet applies, so there 0x09 from level 2.5 is compared, which must give the same
            // characters.
            let latin = !matches!((language, option), ("rus", 0 | 4 | 5) | ("gre", 7));
            let (mode, level) = if latin { (0x10, 1) } else { (0x09, 2) };
            for (line, mode) in [(4u8, 0x0fu32), (7, mode)] {
                for n in 0..3u8 {
                    lines.push(row(1, line + n, &[&b"\x0b\x0b"[..], &[b'-'; 36]].concat()));
                    extra.push(triplet(40 + u32::from(line + n), 4, 0));
                    extra.extend((0..32).map(|c| triplet(3 + c, mode, 0x20 + u32::from(n) * 32 + c)));
                }
            }
            lines.extend(extra.chunks(13).enumerate().map(|(n, t)| enhancement(1, 26, n as u8, t)));
            lines.push(end());
            let mut ours = Teletext::new(Some((1, 0x99)), Some(language));
            let events = decode(&mut ours, &lines, 0);
            let theirs = zvbi.pages(&lines, 0x199, region, level);
            compared += compare(&format!("{language} {option}"), Some(page(&events)), &theirs[0], &mut known);
        }
    }
    assert!(compared > 8000, "{compared}");
    println!("{compared} rutor, andra tecken än libzvbi: {known:?}");
    assert!(known.is_empty());
}

#[test]
fn slumpade_sidor_som_libzvbi() {
    let zvbi = Zvbi::new("slump");
    let mut r = Random(7);
    let mut known = Vec::new();
    let mut compared = 0;
    for round in 0..150 {
        let boxes = round % 3 != 0;
        let flags = Flags { subtitle: boxes, option: r.below(7) as u8, ..SUBTITLE };
        let mut lines = vec![header(1, 0x99, flags, b"")];
        for number in 1..23 {
            if r.below(3) == 0 {
                continue;
            }
            let mut codes = if boxes { vec![0x0b, 0x0b] } else { Vec::new() };
            while codes.len() < 38 {
                match r.below(4) {
                    // Codes for size, color and the rest.
                    0 => codes.push([0x0c, 0x0d, 0x0e, 0x0f][r.below(4)]),
                    1 => codes.push(r.below(0x20) as u8),
                    _ => codes.extend((0..r.below(6)).map(|_| 0x20 + r.below(0x60) as u8)),
                }
            }
            // The box characters are tested separately, and wide characters may not be last.
            codes.iter_mut().skip(2).filter(|c| matches!(**c, 0x0a | 0x0b | 0x1b)).for_each(|c| *c = b'x');
            // According to the standard the held cell is cleared when the size changes and between letters and
            // mosaics. libzvbi does not do that, so they are not mixed.
            if codes.contains(&0x1e) {
                codes.iter_mut().filter(|c| matches!(**c, 0x0d..=0x0f)).for_each(|c| *c = b'y');
                codes.iter_mut().filter(|c| **c < 8).for_each(|c| *c += 0x10);
            }
            codes.truncate(37);
            lines.push(row(1, number, &codes));
        }
        lines.push(end());
        let mut ours = Teletext::new(Some((1, 0x99)), Some("swe"));
        let events = decode(&mut ours, &lines, 0);
        let theirs = zvbi.pages(&lines, 0x199, 0, 1);
        let ours = match &events[..] {
            [Event::Page(cue)] => Some(text(cue)),
            _ => None,
        };
        compared += compare(&format!("{round}"), ours, &theirs[0], &mut known);
    }
    println!("{compared} rutor, andra tecken än libzvbi: {known:?}");
    assert!(compared > 20_000 && known.is_empty());
}

/// Boxes, with one, two or three characters in a row and text before and after.
#[test]
fn rutorna_som_libzvbi() {
    let zvbi = Zvbi::new("rutor");
    let mut r = Random(3);
    let (mut known, mut compared) = (Vec::new(), 0);
    for round in 0..60 {
        let mut lines = vec![header(1, 0x99, SUBTITLE, b"")];
        for number in 1..23 {
            let mut codes = Vec::new();
            while codes.len() < 40 {
                codes.extend((0..r.below(7)).map(|_| b'a' + r.below(26) as u8));
                codes.extend(std::iter::repeat_n(0x0b, 1 + r.below(3)));
                codes.extend((0..r.below(9)).map(|_| [b'A', b' ', 3, 0x1d][r.below(4)]));
                // The standard requires two only to open. libzvbi wants two to close as well, so a single one is not
                // tested here.
                codes.extend(std::iter::repeat_n(0x0a, [0, 2, 3][r.below(3)]));
            }
            codes.truncate(40);
            lines.push(row(1, number, &codes));
        }
        lines.push(end());
        let events = decode(&mut Teletext::new(Some((1, 0x99)), None), &lines, 0);
        let theirs = zvbi.pages(&lines, 0x199, 0, 1);
        compared += compare(&format!("{round}"), Some(page(&events)), &theirs[0], &mut known);
    }
    println!("{compared} rutor");
    assert!(known.is_empty(), "{known:?}");
}

/// Packets 28 and 29 choose the character table, and ESC switches to the other.
#[test]
fn valda_teckentabeller() {
    // Group 4 (Russian) for the page, and group 0 Swedish as the second table.
    let one = 4 << 3 << 7 | 2 << 14;
    let choice = |packet, number, magazine| enhancement(magazine, packet, number, &[ham24(one), ham24(0)]);
    let words = row(1, 20, b"\x0b\x0bABC\x1b[\\]\x1bABC\x0a\x0a");
    let flags = Flags { option: 4, ..SUBTITLE };
    let read = |lines: &[Line]| {
        let events = decode(&mut Teletext::new(Some((1, 0x99)), None), lines, 0);
        page(&events).plain()
    };
    let head = header(1, 0x99, flags, b"");
    assert_eq!(read(&[head, words, end()]), "ABC ëêù ABC");
    assert_eq!(read(&[head, choice(28, 0, 1), words, end()]), "АБЦ ÄÖÅ АБЦ");
    assert_eq!(read(&[choice(29, 0, 1), head, words, end()]), "АБЦ ÄÖÅ АБЦ");
    assert_eq!(read(&[choice(29, 4, 1), head, words, end()]), "АБЦ ÄÖÅ АБЦ");
    // Another magazine or another kind of packet changes nothing.
    assert_eq!(read(&[choice(29, 0, 2), head, words, end()]), "ABC ëêù ABC");
    assert_eq!(read(&[head, choice(28, 3, 1), words, end()]), "ABC ëêù ABC");
    // libzvbi reads the same packet at level 2.5.
    let lines = [head, choice(28, 0, 1), words, end()];
    let cells = Zvbi::new("tabeller").pages(&lines, 0x199, 0, 2);
    let theirs: String = cells[0][20 * 40 + 2..20 * 40 + 5].iter().map(|c| c.c).collect();
    assert_eq!(theirs, "АБЦ");
}

#[test]
fn accenter_och_farger_i_en_rad() {
    let lines = [
        header(1, 0x99, SUBTITLE, b""),
        row(1, 20, b"\x0d\x0b\x0b\x03Sm|rg}s\x06b{sta\x0a\x0a"),
        row(1, 22, b"\x0d\x0b\x0b\x03n? * r\x0a\x0a"),
        // Row 22: a with a ring, © from the supplement, @ and r with a caron.
        enhancement(1, 26, 0, &[
            triplet(62, 4, 0),
            triplet(5, 0x1a, 0x61),
            triplet(6, 0x0f, 0x53),
            triplet(7, 0x10, 0x2a),
            triplet(9, 0x1f, 0x72),
        ]),
        end(),
    ];
    let events = decode(&mut Teletext::new(Some((1, 0x99)), Some("swe")), &lines, 9000);
    let text = page(&events);
    assert_eq!(text.plain(), "Smörgås bästa\nnå©@ ř");
    assert_eq!((text.lines[0].cell, text.lines[1].cell), (Some((20, 4)), Some((22, 4))));
    let colors: Vec<_> = text.lines[0].spans.iter().map(|s| (s.text.as_str(), s.style.color.unwrap())).collect();
    assert_eq!(colors, [("Smörgås ", [255, 255, 0, 255]), ("bästa", [0, 255, 255, 255])]);
    assert!(text.lines[0].spans.iter().all(|s| s.style.double_height));
}

/// Without erasing old lines remain, with erasing they disappear.
#[test]
fn radera_och_lagga_till() {
    let mut d = Teletext::new(Some((1, 0x99)), Some("swe"));
    let head = |erase| header(1, 0x99, Flags { erase, ..SUBTITLE }, b"");
    let a = decode(&mut d, &[head(true), row(1, 20, &boxed("Ett")), end()], 0);
    assert_eq!(page(&a).plain(), "Ett");
    let b = decode(&mut d, &[head(false), row(1, 22, &boxed("Tv}")), end()], 1000);
    assert_eq!(page(&b).plain(), "Ett\nTvå");
    let c = decode(&mut d, &[head(true), end()], 2000);
    assert_eq!(c, [Event::Clear(2000)]);
    let inhibit = header(1, 0x99, Flags { inhibit: true, ..SUBTITLE }, b"");
    assert_eq!(decode(&mut d, &[inhibit, row(1, 20, &boxed("x")), end()], 3000), [Event::Clear(3000)]);
    // Another subpage is another page.
    decode(&mut d, &[head(true), row(1, 20, &boxed("Ett")), end()], 4000);
    let other = header(1, 0x99, Flags { erase: false, subcode: 2, ..SUBTITLE }, b"");
    let e = decode(&mut d, &[other, row(1, 21, &boxed("Tre")), end()], 5000);
    assert_eq!(page(&e).plain(), "Tre");
}

/// In parallel transmission the magazines are mixed, in serial the next header takes over.
#[test]
fn magasin_blandas() {
    let parallel = Flags { serial: false, ..SUBTITLE };
    let mut d = Teletext::new(Some((8, 0x88)), Some("swe"));
    let lines = [
        header(8, 0x88, parallel, b""),
        header(2, 0x00, parallel, b""),
        row(2, 20, &boxed("fel magasin")),
        row(8, 20, &boxed("r{tt")),
        header(3, 0x01, parallel, b""),
    ];
    assert_eq!(decode(&mut d, &lines, 0), []);
    let events = decode(&mut d, &[row(8, 22, &boxed("mer")), header(8, 0x89, parallel, b"")], 900);
    assert_eq!(page(&events).plain(), "rätt\nmer");
    let [Event::Page(cue)] = &events[..] else { panic!() };
    assert_eq!(cue.start, 0, "tiden är sidans början");
    // The lines after the header of the next page belong to it.
    assert_eq!(decode(&mut d, &[row(8, 23, &boxed("annan sida"))], 1000), []);

    let mut d = Teletext::new(Some((8, 0x88)), Some("swe"));
    let lines = [header(8, 0x88, SUBTITLE, b""), row(8, 20, &boxed("ett")), header(2, 0, SUBTITLE, b"")];
    assert_eq!(page(&decode(&mut d, &lines, 0)).plain(), "ett");
}

#[test]
fn borjar_mitt_i_och_tal_hal() {
    let mut d = Teletext::new(Some((1, 0x99)), Some("swe"));
    let tail = [row(1, 22, &boxed("slutet av n}got")), end()];
    assert_eq!(decode(&mut d, &tail, 0), []);
    let whole = [header(1, 0x99, SUBTITLE, b""), row(1, 20, &boxed("hel")), end()];
    assert_eq!(page(&decode(&mut d, &whole, 100)).plain(), "hel");
    // A gap: the header of the next page may have been there, so the lines after do not apply.
    decode(&mut d, &[header(1, 0x99, SUBTITLE, b""), row(1, 20, &boxed("f|re"))], 200);
    let after = d.decode(&teletext_pes(&[row(1, 21, &boxed("fr{mmande")), end()]), Some(300), true);
    assert_eq!(page(&after).plain(), "före");
    // No wanted page: the first with a subtitle mark is taken.
    let mut d = Teletext::new(None, Some("swe"));
    let plain = Flags { subtitle: false, ..SUBTITLE };
    let lines = [header(1, 0, plain, b"Nyheter"), row(1, 1, b"nej"), whole[0], whole[1], whole[2]];
    assert_eq!(page(&decode(&mut d, &lines, 0)).plain(), "hel");
}

/// The last page must not wait for the next indefinitely, and not without a time.
#[test]
fn vantar_inte_for_lange() {
    let mut d = Teletext::new(Some((1, 0x99)), Some("swe"));
    assert_eq!(decode(&mut d, &[header(1, 0x99, SUBTITLE, b""), row(1, 20, &boxed("hej"))], 0), []);
    assert_eq!(decode(&mut d, &[], 20_000), []);
    let events = decode(&mut d, &[], 45_000);
    assert_eq!(page(&events).plain(), "hej");
    // A line that comes late changes the same page.
    assert_eq!(page(&decode(&mut d, &[row(1, 22, &boxed("sen"))], 46_000)).plain(), "hej\nsen");
    assert_eq!(d.finish(), []);
    decode(&mut d, &[header(1, 0x99, SUBTITLE, b""), row(1, 20, &boxed("sist"))], 90_000);
    assert_eq!(page(&d.finish()).plain(), "sist");

    // Packets without a time of their own get the latest known.
    let mut d = Teletext::new(Some((1, 0x99)), Some("swe"));
    let pes = teletext_pes(&[header(1, 0x99, SUBTITLE, b""), row(1, 20, &boxed("hej")), end()]);
    assert_eq!(d.decode(&pes, None, false), [], "ingen tid är känd");
    d.decode(&[], Some(5000), false);
    let [Event::Page(cue)] = &d.decode(&pes, None, false)[..] else { panic!() };
    assert_eq!(cue.start, 5000);
}

/// One bit error per byte in addresses is corrected. In text the character becomes the old one.
#[test]
fn enstaka_bitfel() {
    let flip = |line: Line, r: &mut Random, count: usize| {
        let mut line = line;
        line[..count].iter_mut().for_each(|b| *b ^= 1 << r.below(8));
        line
    };
    let mut r = Random(9);
    for _ in 0..200 {
        let mut d = Teletext::new(Some((1, 0x99)), Some("swe"));
        let mut words = flip(row(1, 20, &boxed("hej d{r")), &mut r, 2);
        let lines = [flip(header(1, 0x99, SUBTITLE, b""), &mut r, 10), words, flip(end(), &mut r, 10)];
        assert_eq!(page(&decode(&mut d, &lines, 0)).plain(), "hej där");
        // The transmission is repeated with a broken character: the old one remains.
        words[2 + 4] ^= 0x10;
        let again = header(1, 0x99, Flags { erase: false, ..SUBTITLE }, b"");
        assert_eq!(page(&decode(&mut d, &[again, words, end()], 1000)).plain(), "hej där");
    }
    assert_eq!((ham(9) ^ 2, parity(b'A')), (0xc5, 0xc1));
    // A broken box character still opens the box.
    let mut line = row(1, 20, &boxed("hej"));
    line[2 + 1] ^= 1;
    let mut d = Teletext::new(Some((1, 0x99)), Some("swe"));
    let events = decode(&mut d, &[header(1, 0x99, SUBTITLE, b""), line, end()], 0);
    assert_eq!(page(&events).plain(), "hej");
}

/// If a triplet cannot be read we do not know which row the next applies to.
#[test]
fn trasig_triplet_flyttar_inga_tecken() {
    let mut extra = enhancement(1, 26, 0, &[
        triplet(60, 4, 0),
        triplet(5, 0x12, 0x65),
        triplet(62, 4, 0),
        triplet(6, 0x12, 0x65),
    ]);
    extra[3 + 6] ^= 0x11;
    let line = row(1, 20, &boxed("eeee"));
    let lines = [header(1, 0x99, SUBTITLE, b""), line, row(1, 22, &boxed("eeee")), extra, end()];
    let events = decode(&mut Teletext::new(Some((1, 0x99)), Some("swe")), &lines, 0);
    assert_eq!(page(&events).plain(), "eeée\neeee");
}
