//! Scripts where the syllable is the unit: Indic, Khmer, Burmese and others.
//! A vowel can stand before the consonant it belongs to, and consonants merge.
//! Follows Microsoft's public specifications of how the fonts for them are built.
use super::font::Font;
use super::layout::{ALL, Engine, FREE, Item, Rule, Step};
use super::script::{Kind, Plan};
use super::unicode::{self, Indic};
use std::ops::Range;

const REPH: u32 = 2;
const PREF: u32 = 4;
const BELOW: u32 = 8;
const ABOVE: u32 = 16;
const HALF: u32 = 32;
const POST: u32 = 64;
const INIT: u32 = 128;

const LAST: Step = &[
    (b"init", INIT), (b"pres", ALL), (b"abvs", ALL), (b"blws", ALL), (b"psts", ALL), (b"haln", ALL), (b"calt", FREE),
    (b"clig", FREE), (b"liga", FREE), (b"rlig", FREE), (b"rclt", FREE),
];
pub const INDIC: &[Step] = &[
    &[(b"ccmp", ALL), (b"locl", ALL)],
    &[(b"nukt", ALL)],
    &[(b"akhn", ALL)],
    &[(b"rphf", REPH)],
    &[(b"rkrf", ALL)],
    &[(b"pref", PREF)],
    &[(b"blwf", BELOW)],
    &[(b"abvf", ABOVE)],
    &[(b"half", HALF)],
    &[(b"pstf", POST)],
    &[(b"vatu", ALL)],
    &[(b"cjct", ALL)],
    LAST,
];
pub const KHMER: &[Step] = &[
    &[(b"ccmp", ALL), (b"locl", ALL), (b"pref", PREF), (b"blwf", BELOW), (b"abvf", ABOVE), (b"pstf", POST)],
    LAST,
];
pub const MYANMAR: &[Step] =
    &[&[(b"ccmp", ALL), (b"locl", ALL)], &[(b"rphf", ALL)], &[(b"pref", ALL)], &[(b"blwf", ALL)], &[(b"pstf", ALL)], LAST];
pub const STACKED: &[Step] = &[
    &[(b"ccmp", ALL), (b"locl", ALL), (b"nukt", ALL), (b"akhn", ALL)],
    &[(b"rphf", REPH)],
    &[(b"pref", ALL)],
    &[(b"rkrf", ALL), (b"abvf", ALL), (b"blwf", ALL), (b"half", ALL), (b"pstf", ALL), (b"vatu", ALL), (b"cjct", ALL)],
    LAST,
];

// The order within a syllable, from left to right.
const FIRST_RA: u8 = 1;
const PRE_VOWEL: u8 = 2;
const PRE: u8 = 3;
const MAIN: u8 = 4;
const AFTER_MAIN: u8 = 5;
const BEFORE_BELOW: u8 = 7;
const BELOW_MAIN: u8 = 8;
const AFTER_BELOW: u8 = 9;
const POST_MAIN: u8 = 11;
const AFTER_POST: u8 = 12;
const END: u8 = 13;

fn consonant(i: &Item) -> bool {
    matches!(i.kind, Indic::Consonant | Indic::Ra | Indic::Vowel)
}

fn matra(i: &Item) -> bool {
    matches!(i.kind, Indic::Left | Indic::Above | Indic::Below | Indic::Right | Indic::Split)
}

fn joiner(i: &Item) -> bool {
    matches!(i.kind, Indic::Joiner | Indic::Divider)
}

/// A halant that has not merged with a consonant.
fn halant(i: &Item) -> bool {
    i.kind == Indic::Halant && !i.ligature()
}

/// Splits into syllables and numbers them.
fn syllables(items: &mut [Item]) -> Vec<Range<usize>> {
    let mut done = Vec::new();
    let mut start = 0;
    while start < items.len() {
        let mut end = start + 1;
        let mut vowel = false;
        while let Some(item) = items.get(end).filter(|_| items[start].kind != Indic::Other) {
            let before = &items[end - 1];
            let bound = before.kind == Indic::Halant
                || matches!(before.kind, Indic::Joiner) && end >= start + 2 && items[end - 2].kind == Indic::Halant;
            if item.kind == Indic::Other || consonant(item) && (vowel || !bound) {
                break;
            }
            vowel |= matra(item);
            end += 1;
        }
        for item in &mut items[start..end] {
            item.syllable = done.len() as u32 + 1;
        }
        done.push(start..end);
        start = end;
    }
    done
}

/// The syllables again, after glyphs have been merged.
fn again(items: &[Item]) -> Vec<Range<usize>> {
    let mut start = 0;
    let parts = items.chunk_by(|a, b| a.syllable == b.syllable);
    parts
        .map(|part| {
            start += part.len();
            start - part.len()..start
        })
        .collect()
}

/// What has changed places belongs together.
fn together(items: &mut [Item]) {
    let first = items.iter().map(|i| i.cluster).min().unwrap_or(0);
    items.iter_mut().for_each(|i| i.cluster = first);
}

fn matra_place(script: [u8; 4], item: &Item) -> u8 {
    let c = item.c as u32;
    match (item.kind, &script) {
        (Indic::Left, _) => PRE_VOWEL,
        (Indic::Above, b"dev2" | b"gjr2" | b"tml2") | (Indic::Below, b"dev2" | b"bng2" | b"ory2") => AFTER_BELOW,
        (Indic::Above, b"ory2") => AFTER_MAIN,
        (Indic::Above | Indic::Below, b"tel2" | b"knd2") => BEFORE_BELOW,
        (Indic::Above | Indic::Below, _) => AFTER_POST,
        (_, b"dev2") => AFTER_BELOW,
        (_, b"tel2") if c <= 0xc42 => BEFORE_BELOW,
        (_, b"knd2") if !(0xcc3..=0xcd6).contains(&c) => BEFORE_BELOW,
        (_, b"tel2" | b"knd2") => AFTER_BELOW,
        _ => AFTER_POST,
    }
}

pub fn indic(engine: &mut Engine, font: &Font, plan: &Plan, script: [u8; 4]) {
    for item in &mut engine.items {
        item.kind = unicode::indic(item.c);
    }
    let parts = syllables(&mut engine.items);
    engine.syllables = true;
    let none = Vec::new();
    let step = |n: usize| plan.changes.get(n).unwrap_or(&none);
    let virama = char::from_u32((engine.items.iter().map(|i| i.c as u32).find(|c| (0x900..0xe00).contains(c)).unwrap_or(0x900) & !0x7f) + 0x4d);
    let virama = virama.and_then(|c| font.glyph(c)).unwrap_or(0);
    for part in parts {
        first_order(engine, part, script, virama, [step(3), step(5), step(6), step(9), step(10)]);
    }
    engine.joiners = true;
    let count = INDIC.len();
    for n in 0..count - 1 {
        engine.run(step(n));
    }
    for part in again(&engine.items) {
        last_order(engine, part, script, !step(5).is_empty());
    }
    engine.run(step(count - 1));
}

/// Finds the base consonant, puts everything in order around it and says which
/// rules apply where.
fn first_order(engine: &mut Engine, part: Range<usize>, script: [u8; 4], virama: u16, rules: [&Vec<Rule>; 5]) {
    let (start, end) = (part.start, part.end);
    let [reph, pref, below, post, vatu] = rules;
    if !consonant(&engine.items[start]) {
        return;
    }
    engine.joiners = true;
    // Where the font draws the consonant when it is not the base consonant.
    for n in start..end {
        let item = engine.items[n];
        let order = match item.kind {
            Indic::Consonant | Indic::Ra => {
                let both = [[virama, item.glyph], [item.glyph, virama]];
                let mut would = |rules: &[Rule]| both.iter().any(|g| engine.would(rules, g));
                if would(below) || would(vatu) {
                    BELOW_MAIN
                } else if would(post) || would(pref) {
                    POST_MAIN
                } else {
                    MAIN
                }
            }
            Indic::Modifier | Indic::Accent => END,
            _ if matra(&item) => matra_place(script, &item),
            _ => MAIN,
        };
        engine.items[n].order = order;
    }
    let mut first = start;
    let mut has_reph = false;
    if end - start >= 3 && engine.items[start].kind == Indic::Ra && engine.items[start + 1].kind == Indic::Halant {
        let third = engine.items[start + 2].kind;
        let shape = [engine.items[start].glyph, engine.items[start + 1].glyph, engine.items[start + 2].glyph];
        let explicit = script == *b"tel2";
        let right = if explicit { third == Indic::Joiner } else { !matches!(third, Indic::Joiner | Indic::Divider) };
        if right && (engine.would(reph, &shape[..2]) || explicit && engine.would(reph, &shape)) {
            has_reph = true;
            first = start + 2;
            while first < end && joiner(&engine.items[first]) {
                first += 1;
            }
        }
    }
    let items = &mut engine.items;
    let mut base = if has_reph { start } else { end };
    let mut seen_below = false;
    for n in (first..end).rev() {
        let item = items[n];
        if consonant(&item) {
            base = n;
            if item.order != BELOW_MAIN && (item.order != POST_MAIN || seen_below) {
                break;
            }
            seen_below |= item.order == BELOW_MAIN;
        } else if n > start && item.kind == Indic::Joiner && items[n - 1].kind == Indic::Halant {
            break;
        }
    }
    if has_reph && base == start && first - base <= 2 {
        has_reph = false;
    }
    for item in &mut items[start..base] {
        item.order = item.order.min(PRE);
    }
    if base < end {
        items[base].order = MAIN;
    }
    if has_reph {
        items[start].order = FIRST_RA;
    }
    // Dots, halants and invisible characters follow what they stand after.
    let mut old = 0;
    for n in start..end {
        if matches!(items[n].kind, Indic::Joiner | Indic::Divider | Indic::Nukta | Indic::Halant) {
            items[n].order = old;
            if items[n].kind == Indic::Halant && old == PRE_VOWEL {
                let before = items[start..n].iter().rev().find(|i| i.order != PRE_VOWEL).map(|i| i.order);
                items[n].order = before.unwrap_or(old);
            }
        } else if items[n].order != END {
            old = items[n].order;
        }
    }
    // A consonant after the base owns the halant before it.
    let mut last = base;
    for n in base + 1..end {
        if consonant(&items[n]) {
            let order = items[n].order;
            items[last + 1..n].iter_mut().filter(|i| i.order < END).for_each(|i| i.order = order);
            last = n;
        } else if matra(&items[n]) {
            last = n;
        }
    }
    let moved = !items[start..end].is_sorted_by_key(|i| i.order);
    if moved {
        together(&mut items[start..end]);
        items[start..end].sort_by_key(|i| i.order);
    }
    let base = (start..end).find(|&n| items[n].order == MAIN).unwrap_or(end);
    let pre = HALF | if matches!(&script, b"tel2" | b"knd2") { 0 } else { BELOW };
    for (n, item) in items[start..end].iter_mut().enumerate() {
        item.mask |= match (n + start).cmp(&base) {
            _ if item.order == FIRST_RA => REPH,
            std::cmp::Ordering::Less => pre,
            std::cmp::Ordering::Equal => 0,
            std::cmp::Ordering::Greater => BELOW | ABOVE | POST,
        };
    }
    if !pref.is_empty() {
        let pair = |n: usize, e: &Engine| [e.items[n].glyph, e.items[n + 1].glyph];
        let found = (base + 1..end.saturating_sub(1)).find(|&n| engine.would(pref, &pair(n, engine)));
        if let Some(n) = found {
            engine.items[n..n + 2].iter_mut().for_each(|i| i.mask |= PREF);
        }
    }
    let items = &mut engine.items;
    for n in start + 1..end {
        if items[n].kind == Indic::Divider {
            // Keeps apart: the consonant before keeps its full form.
            let from = items[start..n].iter().rposition(consonant).map_or(start, |k| start + k);
            items[from..n].iter_mut().for_each(|i| i.mask &= !HALF);
        }
    }
}

/// Moves a glyph and keeps track of where the base ends up.
fn shift(items: &mut [Item], from: usize, to: usize, base: &mut usize) {
    if from < to {
        items[from..=to].rotate_left(1);
        if from < *base && *base <= to {
            *base -= 1;
        }
    } else {
        items[to..=from].rotate_right(1);
        if to <= *base && *base < from {
            *base += 1;
        }
    }
    together(&mut items[from.min(to)..=from.max(to)]);
}

/// Once the glyphs are merged, the pre-base vowel and the sign for r get their places.
fn last_order(engine: &mut Engine, part: Range<usize>, script: [u8; 4], has_pref: bool) {
    let (start, end) = (part.start, part.end);
    let items = &mut engine.items;
    if !items[start..end].iter().any(consonant) {
        return;
    }
    let flat = matches!(&script, b"mlm2" | b"tml2");
    let mut try_pref = has_pref;
    let mut base = (start..end).find(|&n| items[n].order >= MAIN).unwrap_or(end);
    if base < end {
        if has_pref && let Some(n) = (base + 1..end).find(|&n| items[n].mask & PREF != 0) {
            if !items[n].ligature() {
                // No substitution was made: it is the base consonant instead.
                base = n;
                while base < end && halant(&items[base]) {
                    base += 1;
                }
                if base < end {
                    items[base].order = MAIN;
                }
                try_pref = false;
            }
        }
        if base < end && start < base && items[base].order > MAIN {
            base -= 1;
        }
    }
    if base == end && start < base && items[base - 1].kind == Indic::Joiner {
        base -= 1;
    }
    while base < end && start < base && matches!(items[base].kind, Indic::Nukta | Indic::Halant) {
        base -= 1;
    }
    let stop = |i: &Item| matra(i) || i.kind == Indic::Halant;

    // The vowel should stand right after the last visible halant before the base.
    if start + 1 < end && start < base {
        let mut to = if base == end { base.saturating_sub(2).max(start) } else { base - 1 };
        if !flat {
            loop {
                while to > start && !stop(&items[to]) {
                    to -= 1;
                }
                if halant(&items[to]) && items[to].order != PRE_VOWEL {
                    if to + 1 < end && items[to + 1].kind == Indic::Joiner && to > start {
                        to -= 1;
                        continue;
                    }
                } else {
                    to = start;
                }
                break;
            }
        }
        if start < to && items[to].order != PRE_VOWEL {
            for n in (start + 1..=to).rev() {
                if items[n - 1].order == PRE_VOWEL {
                    shift(items, n - 1, to, &mut base);
                    to -= 1;
                }
            }
        }
        if let Some(n) = (start..end.min(base + 1)).find(|&n| items[n].order == PRE_VOWEL) {
            together(&mut items[n..end.min(base + 1)]);
        }
    }

    // The sign for an initial r ends up differently in different scripts.
    if start + 1 < end && items[start].order == FIRST_RA && items[start].ligature() {
        let visible = (start + 1..base).find(|&n| halant(&items[n]));
        let after_halant = visible.map(|n| if n + 1 < base && joiner(&items[n + 1]) { n + 1 } else { n });
        let run = |ok: &dyn Fn(u8) -> bool| {
            let mut n = base;
            while n + 1 < end && ok(items[n + 1].order) {
                n += 1;
            }
            (n < end).then_some(n)
        };
        let to = after_halant
            .or_else(|| match &script {
                b"ory2" | b"mlm2" => run(&|o| o <= AFTER_MAIN),
                b"bng2" => run(&|o| !matches!(o, POST_MAIN | AFTER_POST | END)),
                _ => None,
            })
            .unwrap_or_else(|| {
                let mut n = end - 1;
                while n > start && items[n].order == END {
                    n -= 1;
                }
                if halant(&items[n]) {
                    n -= (base + 1..n).filter(|&k| matra(&items[k])).count().min(n - start);
                }
                n
            });
        shift(items, start, to, &mut base);
    }

    // An r drawn to the left of the base, in Malayalam and Telugu.
    if try_pref
        && base + 1 < end
        && let Some(n) = (base + 1..end).find(|&n| items[n].mask & PREF != 0)
        && items[n].ligature()
    {
        let mut to = base;
        if !flat {
            while to > start && !stop(&items[to - 1]) {
                to -= 1;
            }
        }
        if to > start && halant(&items[to - 1]) && to < end && joiner(&items[to]) {
            to += 1;
        }
        shift(items, n, to, &mut base);
    }

    let alone = start == 0 || !unicode::hidden(items[start - 1].c) && items[start - 1].kind == Indic::Other && !items[start - 1].c.is_alphabetic();
    if items[start].order == PRE_VOWEL && alone {
        items[start].mask |= INIT;
    }
}

/// Khmer, Burmese and others: vowels and r that are written after the consonant
/// but stand before it are moved there, and the font takes care of the rest.
pub fn stacked(engine: &mut Engine, font: &Font, plan: &Plan, kind: Kind) {
    let joins = |c: char| match kind {
        Kind::Khmer => c == '\u{17d2}',
        Kind::Myanmar => c == '\u{1039}',
        _ => matches!(c, '\u{dca}' | '\u{1b44}' | '\u{1bab}' | '\u{a9c0}'),
    };
    let left = |c: char| matches!(c, '\u{17c1}'..='\u{17c3}' | '\u{1031}' | '\u{1084}' | '\u{dd9}'..='\u{ddb}' | '\u{1b3e}' | '\u{1b3f}' | '\u{1ba6}' | '\u{a9ba}' | '\u{a9bb}');
    if kind == Kind::Khmer && let Some(glyph) = font.glyph('\u{17c1}') {
        // Vowels on two sides: the left part is a character of its own.
        let mut n = 0;
        while n < engine.items.len() {
            let item = engine.items[n];
            if matches!(item.c, '\u{17be}' | '\u{17bf}' | '\u{17c0}' | '\u{17c4}' | '\u{17c5}') {
                engine.items.insert(n, item);
                (engine.items[n].glyph, engine.items[n].c) = (glyph, '\u{17c1}');
                n += 1;
            }
            n += 1;
        }
    }
    let items = &mut engine.items;
    let letter = |c: char| match kind {
        Kind::Khmer => matches!(c, '\u{1780}'..='\u{17b3}'),
        Kind::Myanmar => matches!(c, '\u{1000}'..='\u{102a}' | '\u{103f}' | '\u{1050}'..='\u{1055}' | '\u{105a}'..='\u{105d}' | '\u{1061}' | '\u{1065}' | '\u{1066}' | '\u{106e}'..='\u{1070}' | '\u{1075}'..='\u{1081}'),
        _ => unicode::bidi(c) != unicode::Bidi::NSM && !joins(c) && !left(c) && !unicode::hidden(c) && !matches!(unicode::indic(c), Indic::Right | Indic::Below | Indic::Above | Indic::Modifier),
    };
    let mut number = 0;
    for n in 0..items.len() {
        let c = items[n].c;
        let bound = match (n.checked_sub(1).map(|k| items[k].c), n.checked_sub(2).map(|k| items[k].c)) {
            (Some('\u{200d}'), Some(b)) => joins(b),
            // In Sinhala only what has an invisible character in between merges.
            (Some(b), _) => joins(b) && b != '\u{dca}',
            _ => false,
        };
        let mark = (kind == Kind::Khmer || kind == Kind::Myanmar) && (0x1000..0x1800).contains(&(c as u32)) && !matches!(c, '\u{1040}'..='\u{104f}' | '\u{17d4}'..='\u{17dc}' | '\u{17e0}'..='\u{17ff}');
        let begins = if mark { letter(c) } else { !unicode::hidden(c) && (letter(c) || !super::script::follows(c) && !left(c) && !joins(c) && unicode::indic(c) == Indic::Other) };
        if n == 0 || begins && !bound {
            number += 1;
        }
        items[n].syllable = number;
    }
    for part in again(items) {
        let (start, mut end) = (part.start, part.end);
        let one = &mut items[start..end];
        if kind == Kind::Myanmar {
            // A small sign on top is written before the letter it sits on.
            let kinzi = end - start > 3 && matches!(one[0].c, '\u{1004}' | '\u{101b}' | '\u{105a}') && one[1].c == '\u{103a}' && one[2].c == '\u{1039}';
            let base = if kinzi { 3 } else { 0 };
            let mut below = false;
            for (n, item) in one.iter_mut().enumerate() {
                item.order = match item.c {
                    c if left(c) => PRE_VOWEL,
                    '\u{103c}' => PRE,
                    _ if n < base => AFTER_MAIN,
                    _ if n == base => MAIN,
                    // The ring on top should come before the vowel below.
                    '\u{1032}' | '\u{1036}' if below => BEFORE_BELOW,
                    _ if below => AFTER_BELOW,
                    '\u{102f}' | '\u{1030}' => BELOW_MAIN,
                    _ => AFTER_MAIN,
                };
                below |= item.order == BELOW_MAIN;
            }
        } else {
            for item in one.iter_mut() {
                item.order = if left(item.c) { PRE_VOWEL } else { MAIN };
            }
            if kind == Kind::Khmer {
                one[1..].iter_mut().for_each(|i| i.mask |= BELOW | ABOVE | POST);
                // An r below a consonant is drawn to the left of it.
                if let Some(n) = one.windows(2).position(|w| w[0].c == '\u{17d2}' && w[1].c == '\u{179a}') {
                    one[n..n + 2].iter_mut().for_each(|i| (i.order, i.mask) = (PRE, ALL | FREE | PREF));
                }
            } else if one.len() > 3 && one[0].c == '\u{dbb}' && one[1].c == '\u{dca}' && one[2].c == '\u{200d}' {
                one[..3].iter_mut().for_each(|i| i.mask |= REPH);
            }
        }
        if !one.is_sorted_by_key(|i| i.order) {
            // Everything written later than what was moved goes along in the same part.
            end = start + one.iter().rposition(|i| i.order < MAIN).map_or(0, |n| n + 1);
            together(&mut items[start..end]);
            items[start..part.end].sort_by_key(|i| i.order);
        }
    }
    engine.syllables = true;
    engine.joiners = true;
    for (n, rules) in plan.changes.iter().enumerate() {
        if n + 1 == plan.changes.len() {
            engine.syllables = false;
        }
        engine.run(rules);
        if kind == Kind::Stacked && n == 1 {
            // The sign for an initial r is drawn after the letter it sits on.
            for part in again(&engine.items) {
                let one = &mut engine.items[part];
                if let Some(at) = one.iter().position(|i| i.mask & REPH != 0 && i.ligature()).filter(|&at| at + 1 < one.len()) {
                    one[at..at + 2].rotate_left(1);
                    together(one);
                }
            }
        }
    }
}
