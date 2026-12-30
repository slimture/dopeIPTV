//! From characters to glyphs: the scripts, and what is special about each one.
use super::font::Font;
use super::indic;
use super::layout::{self, ALL, Engine, FREE, Item, Rule, Step};
use super::unicode::{self, Bidi, Joining};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Plain,
    /// The letters connect to their neighbors.
    Joined,
    /// Vowels and tones are stacked around the letter. Thai and Lao.
    Thai,
    Indic,
    Khmer,
    Myanmar,
    /// Others where a vowel can stand before its consonant.
    Stacked,
    /// Chinese, Japanese and Korean, which have large fonts of their own.
    Dense,
}

pub struct Script {
    /// As the Noto fonts are named.
    pub name: &'static str,
    pub kind: Kind,
    tags: &'static [&'static [u8; 4]],
    blocks: &'static [(u32, u32)],
}

const fn script(name: &'static str, kind: Kind, tags: &'static [&'static [u8; 4]], blocks: &'static [(u32, u32)]) -> Script {
    Script { name, kind, tags, blocks }
}

/// Newer tags first. Whatever is not listed here counts as Latin.
pub const SCRIPTS: &[Script] = &[
    script("", Kind::Plain, &[b"latn"], &[]),
    script("Greek", Kind::Plain, &[b"grek"], &[(0x370, 0x3ff), (0x1f00, 0x1fff)]),
    script("Cyrillic", Kind::Plain, &[b"cyrl"], &[(0x400, 0x52f), (0x1c80, 0x1c8f), (0x2de0, 0x2dff), (0xa640, 0xa69f)]),
    script("Armenian", Kind::Plain, &[b"armn"], &[(0x530, 0x58f), (0xfb13, 0xfb17)]),
    script("Hebrew", Kind::Plain, &[b"hebr"], &[(0x590, 0x5ff), (0xfb1d, 0xfb4f)]),
    script("Arabic", Kind::Joined, &[b"arab"], &[(0x600, 0x6ff), (0x750, 0x77f), (0x870, 0x8ff), (0xfb50, 0xfdff), (0xfe70, 0xfefe)]),
    script("Syriac", Kind::Joined, &[b"syrc"], &[(0x700, 0x74f), (0x860, 0x86f)]),
    script("Thaana", Kind::Plain, &[b"thaa"], &[(0x780, 0x7bf)]),
    script("NKo", Kind::Joined, &[b"nko "], &[(0x7c0, 0x7ff)]),
    script("Devanagari", Kind::Indic, &[b"dev2", b"deva"], &[(0x900, 0x97f), (0x1cd0, 0x1cff), (0xa8e0, 0xa8ff)]),
    script("Bengali", Kind::Indic, &[b"bng2", b"beng"], &[(0x980, 0x9ff)]),
    script("Gurmukhi", Kind::Indic, &[b"gur2", b"guru"], &[(0xa00, 0xa7f)]),
    script("Gujarati", Kind::Indic, &[b"gjr2", b"gujr"], &[(0xa80, 0xaff)]),
    script("Oriya", Kind::Indic, &[b"ory2", b"orya"], &[(0xb00, 0xb7f)]),
    script("Tamil", Kind::Indic, &[b"tml2", b"taml"], &[(0xb80, 0xbff)]),
    script("Telugu", Kind::Indic, &[b"tel2", b"telu"], &[(0xc00, 0xc7f)]),
    script("Kannada", Kind::Indic, &[b"knd2", b"knda"], &[(0xc80, 0xcff)]),
    script("Malayalam", Kind::Indic, &[b"mlm2", b"mlym"], &[(0xd00, 0xd7f)]),
    script("Sinhala", Kind::Stacked, &[b"sinh"], &[(0xd80, 0xdff)]),
    script("Thai", Kind::Thai, &[b"thai"], &[(0xe00, 0xe7f)]),
    script("Lao", Kind::Thai, &[b"lao "], &[(0xe80, 0xeff)]),
    script("Tibetan", Kind::Stacked, &[b"tibt"], &[(0xf00, 0xfff)]),
    script("Myanmar", Kind::Myanmar, &[b"mym2"], &[(0x1000, 0x109f), (0xa9e0, 0xa9ff), (0xaa60, 0xaa7f)]),
    script("Georgian", Kind::Plain, &[b"geor"], &[(0x10a0, 0x10ff), (0x1c90, 0x1cbf), (0x2d00, 0x2d2f)]),
    script("Ethiopic", Kind::Plain, &[b"ethi"], &[(0x1200, 0x139f), (0x2d80, 0x2ddf), (0xab00, 0xab2f)]),
    script("Cherokee", Kind::Plain, &[b"cher"], &[(0x13a0, 0x13ff), (0xab70, 0xabbf)]),
    script("CanadianAboriginal", Kind::Plain, &[b"cans"], &[(0x1400, 0x167f), (0x18b0, 0x18ff)]),
    script("Khmer", Kind::Khmer, &[b"khmr"], &[(0x1780, 0x17ff), (0x19e0, 0x19ff)]),
    script("Mongolian", Kind::Joined, &[b"mong"], &[(0x1800, 0x18af)]),
    script("Balinese", Kind::Stacked, &[b"bali"], &[(0x1b00, 0x1b7f)]),
    script("Sundanese", Kind::Stacked, &[b"sund"], &[(0x1b80, 0x1bbf)]),
    script("OlChiki", Kind::Plain, &[b"olck"], &[(0x1c50, 0x1c7f)]),
    script("Tifinagh", Kind::Plain, &[b"tfng"], &[(0x2d30, 0x2d7f)]),
    script("Yi", Kind::Plain, &[b"yi  "], &[(0xa000, 0xa4cf)]),
    script("Javanese", Kind::Stacked, &[b"java"], &[(0xa980, 0xa9df)]),
    script("Adlam", Kind::Joined, &[b"adlm"], &[(0x1e900, 0x1e95f)]),
    script("HanifiRohingya", Kind::Joined, &[b"rohg"], &[(0x10d00, 0x10d3f)]),
    script("CJK", Kind::Dense, &[b"hang"], &[(0x1100, 0x11ff), (0x3130, 0x318f), (0xa960, 0xa97f), (0xac00, 0xd7ff)]),
    script("CJK", Kind::Dense, &[b"kana"], &[(0x3040, 0x30ff), (0x31f0, 0x31ff), (0xff66, 0xff9f), (0x1b000, 0x1b16f)]),
    script(
        "CJK",
        Kind::Dense,
        &[b"hani"],
        &[(0x2e80, 0x2fff), (0x3005, 0x3007), (0x3100, 0x312f), (0x31a0, 0x31ef), (0x3400, 0x4dbf), (0x4e00, 0x9fff), (0xf900, 0xfaff), (0x20000, 0x3ffff)],
    ),
];

/// The number of the script in `SCRIPTS`. Nothing for digits, punctuation and marks,
/// which belong to what surrounds them.
pub fn script_of(c: char) -> Option<usize> {
    let n = c as u32;
    if n < 0x250 {
        return c.is_alphabetic().then_some(0);
    }
    if matches!(n, 0x300..=0x36f | 0x589 | 0x60c | 0x61b | 0x61f | 0x640 | 0x964 | 0x965) || unicode::hidden(c) {
        return None;
    }
    let own = SCRIPTS.iter().position(|s| s.blocks.iter().any(|&(a, b)| (a..=b).contains(&n)));
    own.or_else(|| c.is_alphabetic().then_some(0))
}

const ISOL: u32 = 2;
const FINA: u32 = 4;
const MEDI: u32 = 8;
const INIT: u32 = 16;

/// How each letter connects to its neighbors, for `shape`. Computed for the
/// whole line, so that a word stays connected even though it changes color.
pub fn forms(text: &[char]) -> Vec<u32> {
    let mut forms = vec![ALL; text.len()];
    let mut before: Option<(usize, bool)> = None;
    for (n, &c) in text.iter().enumerate() {
        if (c as u32) < 0x600 {
            before = None;
            continue;
        }
        let kind = unicode::joining(c);
        if kind == Joining::Transparent {
            continue;
        }
        let joins = matches!(kind, Joining::Dual | Joining::Right | Joining::Causing) && before.is_some_and(|b| b.1);
        if let Some((old, _)) = before.filter(|_| joins) {
            forms[old] = ALL | if forms[old] & FINA != 0 { MEDI } else { INIT };
        }
        let letter = matches!(kind, Joining::Dual | Joining::Right | Joining::Left);
        forms[n] = ALL | if joins { FINA } else if letter { ISOL } else { 0 };
        before = Some((n, matches!(kind, Joining::Dual | Joining::Left | Joining::Causing)));
    }
    forms
}

const USUAL: Step = &[(b"ccmp", ALL), (b"locl", ALL), (b"rlig", ALL), (b"calt", ALL), (b"clig", ALL), (b"liga", ALL), (b"rclt", ALL)];
const JOINED: &[Step] = &[
    &[(b"ccmp", ALL), (b"locl", ALL)],
    &[(b"isol", ISOL)],
    &[(b"fina", FINA)],
    &[(b"medi", MEDI)],
    &[(b"init", INIT)],
    &[(b"rlig", ALL)],
    &[(b"calt", ALL)],
    &[(b"clig", ALL), (b"liga", ALL), (b"mset", ALL), (b"rclt", ALL)],
];
const PLACES: Step =
    &[(b"abvm", ALL), (b"blwm", ALL), (b"mark", ALL), (b"mkmk", ALL), (b"curs", ALL), (b"dist", ALL), (b"kern", ALL)];

/// The rules in a font for one script and one language.
pub struct Plan {
    pub changes: Vec<Vec<Rule>>,
    places: Vec<Rule>,
    /// Punctuation for vertical lines.
    standing: Vec<Rule>,
}

impl Plan {
    pub fn new(font: &Font, script: usize, language: Option<[u8; 4]>) -> Self {
        let Script { kind, tags, .. } = SCRIPTS[script];
        let steps: &[Step] = match kind {
            Kind::Plain | Kind::Thai | Kind::Dense => &[USUAL],
            Kind::Joined => JOINED,
            Kind::Indic => indic::INDIC,
            Kind::Khmer => indic::KHMER,
            Kind::Myanmar => indic::MYANMAR,
            Kind::Stacked => indic::STACKED,
        };
        let places = layout::rules(font.gpos(), tags, language, &[PLACES]).pop().unwrap_or_default();
        let standing = layout::rules(font.gsub(), tags, language, &[&[(b"vert", ALL)]]).pop().unwrap_or_default();
        Self { changes: layout::rules(font.gsub(), tags, language, steps), places, standing }
    }
}

/// The marks in the order that the fonts expect, which is not always Unicode's.
fn place(c: char) -> u8 {
    match unicode::class(c) {
        // Hebrew: the dots inside the letter before the vowels below.
        n @ 10..=26 => [22, 15, 16, 17, 23, 18, 19, 20, 21, 14, 24, 12, 25, 13, 10, 11, 26][usize::from(n) - 10],
        // Arabic: the doubling sign innermost.
        33 => 27,
        n @ 27..=32 => n + 1,
        84 | 91 => 0,
        103 => 3,
        130 => 132,
        132 => 131,
        n => n,
    }
}

/// A character that belongs with the one before, and may never be separated from it.
pub fn follows(c: char) -> bool {
    let n = c as u32;
    n >= 0x300 && (unicode::bidi(c) == Bidi::NSM || matches!(n, 0x200c | 0x200d | 0xfe00..=0xfe0f | 0x1f3fb..=0x1f3ff) || unicode::class(c) != 0)
}

/// The same text with the marks in order, merged with their letter if the font
/// has it, or apart if it only has the parts.
fn normal(font: &Font, text: &[char], forms: &[u32], kind: Kind, rtl: bool) -> Vec<Item> {
    let has = |c: char| font.glyph(c).is_some();
    let mut out: Vec<(char, u32, u32)> = Vec::with_capacity(text.len());
    let mut cluster = 0;
    for (n, &c) in text.iter().enumerate() {
        if !follows(c) {
            cluster = n as u32;
        }
        let mask = forms.get(n).copied().unwrap_or(ALL);
        let c = if rtl && has(unicode::mirror(c)) { unicode::mirror(c) } else { c };
        if (c as u32) < 0x300 && has(c) {
            out.push((c, cluster, mask));
            continue;
        }
        let am = matches!(c, '\u{e33}' | '\u{eb3}');
        if kind == Kind::Thai && am {
            // The ring goes in under the tone, which has already been written.
            let lao = c as u32 & 0x80;
            let part = |n: u32| char::from_u32(n | lao).unwrap_or(c);
            let tone = |c: char| matches!(c as u32 & !0x80, 0xe31 | 0xe34..=0xe37 | 0xe47..=0xe4e);
            let tones = out.iter().rev().take_while(|o| tone(o.0)).count();
            let at = out.len() - tones;
            // The whole syllable is kept together.
            cluster = out.last().map_or(cluster, |o| o.1);
            out.insert(at, (part(0xe4d), cluster, mask));
            out.push((part(0xe32), cluster, mask));
            continue;
        }
        let split = matches!(kind, Kind::Indic | Kind::Stacked) && unicode::indic(c) == unicode::Indic::Split;
        if split || !has(c) {
            let mut parts = vec![c];
            while let Some((a, b)) = unicode::decompose(parts[0])
                && parts.len() < 6
            {
                parts.splice(..1, [a, b]);
            }
            if parts.iter().all(|&c| has(c)) {
                out.extend(parts.iter().map(|&c| (c, cluster, mask)));
                continue;
            }
        }
        out.push((c, cluster, mask));
    }
    // Marks in a row are sorted separately.
    let mut n = 0;
    while n < out.len() {
        let same = out[n..].iter().take_while(|o| place(o.0) != 0).count();
        if same > 1 {
            out[n..n + same].sort_by_key(|o| place(o.0));
        }
        n += same.max(1);
    }
    let mut done: Vec<(char, u32, u32)> = Vec::with_capacity(out.len());
    let mut base = None;
    for (n, &(c, cluster, mask)) in out.iter().enumerate() {
        let blocked = n > 0 && done.last().is_some_and(|l| place(l.0) != 0 && place(l.0) >= place(c)) && base != done.len().checked_sub(1);
        let vowel = matches!(c, '\u{1161}'..='\u{11c2}' | '\u{102e}');
        if let Some(at) = base.filter(|_| (follows(c) || vowel) && !blocked && c != '\u{200c}' && c != '\u{200d}')
            && !matches!(unicode::indic(done[at].0), unicode::Indic::Left | unicode::Indic::Above | unicode::Indic::Right)
            && let Some(one) = unicode::compose(done[at].0, c).filter(|&one| has(one))
        {
            done[at].0 = one;
            continue;
        }
        if !follows(c) {
            base = Some(done.len());
        }
        done.push((c, cluster, mask));
    }
    let item = |&(c, cluster, mask): &(char, u32, u32)| {
        let glyph = font.glyph(c).or_else(|| font.glyph(like(c)?));
        let mut item = Item::new(c, glyph.unwrap_or(0), cluster);
        item.mask |= mask;
        item
    };
    done.iter().map(item).collect()
}

/// A character that looks the same, for fonts that lack it.
pub fn like(c: char) -> Option<char> {
    match c {
        '\u{a0}' | '\u{2000}'..='\u{200a}' | '\u{202f}' | '\u{205f}' | '\u{3000}' => Some(' '),
        '\u{2010}' | '\u{2011}' => Some('-'),
        '\u{2015}' => Some('\u{2014}'),
        _ if unicode::hidden(c) => Some(' '),
        _ => None,
    }
}

/// Which direction a piece of text is written in.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Flow {
    Right,
    Left,
    Down,
}

/// The glyphs for a piece of text in a single font and one script, from left
/// to right, with positions in the units of the font.
pub fn shape(font: &Font, text: &[char], forms: &[u32], script: usize, language: Option<[u8; 4]>, flow: Flow) -> Vec<Item> {
    let rtl = flow == Flow::Left;
    let kind = SCRIPTS[script].kind;
    let plan = font.plan(script, language);
    let mut engine = Engine::new(font.groups(), normal(font, text, forms, kind, rtl));
    engine.rtl = rtl;
    engine.table(font.gsub(), false);
    match kind {
        Kind::Indic => indic::indic(&mut engine, font, &plan, *SCRIPTS[script].tags[0]),
        Kind::Khmer | Kind::Myanmar | Kind::Stacked => indic::stacked(&mut engine, font, &plan, kind),
        _ => plan.changes.iter().enumerate().for_each(|(n, rules)| {
            // Joining characters are only visible to the rules that compose glyphs.
            engine.joiners = kind == Kind::Joined && n < 7;
            engine.run(rules);
        }),
    }
    if flow == Flow::Down {
        engine.run(&plan.standing);
    }
    engine.joiners = false;
    engine.syllables = false;
    // In some scripts the rules themselves have accounted for marks taking no space.
    let early = matches!(kind, Kind::Stacked | Kind::Myanmar);
    for item in &mut engine.items {
        item.mask = ALL | FREE;
        item.advance = font.advance(item.glyph) as i32;
        if unicode::hidden(item.c) && !item.changed || early && item.mark() {
            item.advance = 0;
        }
    }
    if plan.places.is_empty() {
        for n in 1..engine.items.len() {
            let more = font.kern(engine.items[n - 1].glyph, engine.items[n].glyph);
            engine.items[n - 1].advance += more;
        }
    } else {
        engine.table(font.gpos(), true);
        engine.run(&plan.places);
    }
    if !early && !matches!(kind, Kind::Indic | Kind::Khmer) {
        // A loose mark takes no space. Without rules it is placed over the letter.
        for item in engine.items.iter_mut().filter(|i| i.mark()) {
            if plan.places.is_empty() {
                item.x -= item.advance;
            }
            item.advance = 0;
        }
    }
    engine.settle();
    let mut items = engine.items;
    items.retain(|i| !unicode::hidden(i.c) || i.changed);
    // What has changed places belongs together.
    for n in (1..items.len()).rev() {
        items[n - 1].cluster = items[n - 1].cluster.min(items[n].cluster);
    }
    if rtl {
        items.reverse();
    }
    items
}
