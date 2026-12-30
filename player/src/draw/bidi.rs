//! The order when right-to-left text is mixed with digits and Latin words
//! (Unicode Annex 9). Every character gets a level: even is rightward, odd is leftward.
use super::unicode::{Bidi, bidi, bracket};
use Bidi::*;

const DEEPEST: u8 = 125;

fn way(level: u8) -> Bidi {
    if level & 1 == 0 { L } else { R }
}

/// The direction of the paragraph, from the first letter that has one.
fn first(kinds: &[Bidi], inside: bool) -> Option<u8> {
    let mut depth = 0u32;
    for kind in kinds {
        match kind {
            LRI | RLI | FSI => depth += 1,
            PDI if depth == 0 && inside => return None,
            PDI => depth = depth.saturating_sub(1),
            L if depth == 0 => return Some(0),
            R | AL if depth == 0 => return Some(1),
            _ => {}
        }
    }
    None
}

/// The level of the whole line and of each character.
pub fn levels(text: &[char]) -> (u8, Vec<u8>) {
    let original: Vec<Bidi> = text.iter().map(|&c| bidi(c)).collect();
    // Ordinary left-to-right text, which is almost everything.
    if original.iter().all(|k| matches!(k, L | EN | ES | ET | CS | NSM | BN | WS | ON | S | B)) {
        return (0, vec![0; text.len()]);
    }
    let whole = first(&original, false).unwrap_or(0);
    let mut kinds = original.clone();
    let given = explicit(&mut kinds, whole);
    let mut levels = given.clone();
    let removed = |n: usize| matches!(original[n], LRE | RLE | LRO | RLO | PDF | BN);
    for run in runs(&original, &given, removed) {
        resolve(text, &original, &mut kinds, &given, &mut levels, &run, whole);
    }
    // Removed characters follow what comes before them, and spaces at the end of the line
    // belong to the paragraph.
    for n in (0..text.len()).filter(|&n| removed(n)) {
        levels[n] = if n > 0 { levels[n - 1] } else { whole };
    }
    let mut end = true;
    for n in (0..text.len()).rev() {
        end = matches!(original[n], S | B) || end && (removed(n) || matches!(original[n], WS | FSI | LRI | RLI | PDI));
        if end {
            levels[n] = whole;
        }
    }
    (whole, levels)
}

/// Control characters that say which direction the following text runs (X1–X8).
fn explicit(kinds: &mut [Bidi], whole: u8) -> Vec<u8> {
    let mut levels = vec![whole; kinds.len()];
    // Level, forced direction, and whether it is an isolate.
    let mut stack = vec![(whole, None, false)];
    let (mut lost, mut lost_isolates, mut isolates) = (0u32, 0u32, 0u32);
    for n in 0..kinds.len() {
        let kind = kinds[n];
        let (level, forced, _) = stack[stack.len() - 1];
        let next = |right: bool| if right { (level + 1) | 1 } else { (level + 2) & !1 };
        match kind {
            LRE | RLE | LRO | RLO => {
                levels[n] = level;
                let deeper = next(matches!(kind, RLE | RLO));
                if deeper <= DEEPEST && lost == 0 && lost_isolates == 0 {
                    stack.push((deeper, match kind { LRO => Some(L), RLO => Some(R), _ => None }, false));
                } else if lost_isolates == 0 {
                    lost += 1;
                }
            }
            LRI | RLI | FSI => {
                levels[n] = level;
                let right = kind == RLI || kind == FSI && first(&kinds[n + 1..], true) == Some(1);
                kinds[n] = forced.unwrap_or(kind);
                let deeper = next(right);
                if deeper <= DEEPEST && lost == 0 && lost_isolates == 0 {
                    isolates += 1;
                    stack.push((deeper, None, true));
                } else {
                    lost_isolates += 1;
                }
            }
            PDI => {
                if lost_isolates > 0 {
                    lost_isolates -= 1;
                } else if isolates > 0 {
                    lost = 0;
                    while !stack.pop().is_none_or(|s| s.2) {}
                    isolates -= 1;
                }
                let (level, forced, _) = stack[stack.len() - 1];
                levels[n] = level;
                kinds[n] = forced.unwrap_or(kind);
            }
            PDF => {
                levels[n] = level;
                if lost_isolates == 0 && lost > 0 {
                    lost -= 1;
                } else if lost_isolates == 0 && stack.len() > 1 && !stack[stack.len() - 1].2 {
                    stack.pop();
                }
            }
            B => levels[n] = whole,
            BN => levels[n] = level,
            _ => {
                levels[n] = level;
                kinds[n] = forced.unwrap_or(kind);
            }
        }
    }
    levels
}

/// Runs on the same level. An isolate is skipped by the text around it.
fn runs(original: &[Bidi], levels: &[u8], removed: impl Fn(usize) -> bool) -> Vec<Vec<usize>> {
    let mut done: Vec<Vec<usize>> = Vec::new();
    let mut waiting: Vec<usize> = Vec::new();
    let mut last: Option<usize> = None;
    let mut current = 0;
    for n in (0..levels.len()).filter(|&n| !removed(n)) {
        let start = last.is_none_or(|l| levels[l] != levels[n] || matches!(original[l], LRI | RLI | FSI));
        if original[n] == PDI && let Some(run) = waiting.pop() {
            current = run;
        } else if start {
            done.push(Vec::new());
            current = done.len() - 1;
        }
        done[current].push(n);
        if matches!(original[n], LRI | RLI | FSI) {
            waiting.push(current);
        }
        last = Some(n);
    }
    done
}

fn resolve(text: &[char], original: &[Bidi], kinds: &mut [Bidi], given: &[u8], levels: &mut [u8], run: &[usize], whole: u8) {
    let level = given[run[0]];
    let removed = |k: Bidi| matches!(k, LRE | RLE | LRO | RLO | PDF | BN);
    let (first, last) = (run[0], run[run.len() - 1]);
    let before = (0..first).rev().find(|&n| !removed(original[n])).map_or(whole, |n| given[n]);
    let open = matches!(original[last], LRI | RLI | FSI);
    let after = (last + 1..text.len()).find(|&n| !removed(original[n])).filter(|_| !open).map_or(whole, |n| given[n]);
    let (start, end) = (way(level.max(before)), way(level.max(after)));
    let mut k: Vec<Bidi> = run.iter().map(|&n| kinds[n]).collect();
    let count = k.len();

    // Marks, digits and the characters between them (W1–W7).
    let mut old = start;
    for kind in &mut k {
        if *kind == NSM {
            *kind = if matches!(old, LRI | RLI | FSI | PDI) { ON } else { old };
        }
        old = *kind;
    }
    let mut strong = start;
    for kind in &mut k {
        match kind {
            L | R | AL => strong = *kind,
            EN if strong == AL => *kind = AN,
            _ => {}
        }
    }
    for n in 0..count {
        if k[n] == AL {
            k[n] = R;
        }
        if n > 0 && n + 1 < count {
            let (a, b) = (k[n - 1], if k[n + 1] == AL { R } else { k[n + 1] });
            if a == b && (a == EN && matches!(k[n], ES | CS) || a == AN && k[n] == CS) {
                k[n] = a;
            }
        }
    }
    let mut n = 0;
    while n < count {
        let same = k[n..].iter().take_while(|&&kind| kind == ET).count();
        if same > 0 && (n > 0 && k[n - 1] == EN || k.get(n + same) == Some(&EN)) {
            k[n..n + same].fill(EN);
        }
        n += same.max(1);
    }
    let mut strong = start;
    for kind in &mut k {
        match kind {
            ES | ET | CS => *kind = ON,
            L | R => strong = *kind,
            EN if strong == L => *kind = L,
            _ => {}
        }
    }

    // Brackets follow what they enclose (N0), and the rest their neighbors (N1–N2).
    let strong = |kind: Bidi| match kind {
        L => Some(L),
        R | EN | AN => Some(R),
        _ => None,
    };
    let own = way(level);
    for (open, close) in pairs(text, run, &k) {
        let inside = |wanted: Bidi| k[open + 1..close].iter().any(|&kind| strong(kind) == Some(wanted));
        let other = if own == L { R } else { L };
        let new = if inside(own) {
            own
        } else if inside(other) {
            let context = k[..open].iter().rev().find_map(|&kind| strong(kind)).unwrap_or(start);
            if context == other { other } else { own }
        } else {
            continue;
        };
        for at in [open, close] {
            k[at] = new;
            let marks = run[at + 1..].iter().take_while(|&&n| original[n] == NSM).count();
            k[at + 1..at + 1 + marks].fill(new);
        }
    }
    let mut n = 0;
    while n < count {
        let same = k[n..].iter().take_while(|&&kind| strong(kind).is_none()).count();
        if same > 0 {
            let a = if n == 0 { start } else { strong(k[n - 1]).unwrap_or(start) };
            let b = k.get(n + same).map_or(end, |&kind| strong(kind).unwrap_or(end));
            k[n..n + same].fill(if a == b { a } else { own });
        }
        n += same.max(1);
    }
    for (&n, kind) in run.iter().zip(k) {
        levels[n] = level
            + match (level & 1, kind) {
                (0, R) | (1, L | EN | AN) => 1,
                (0, EN | AN) => 2,
                _ => 0,
            };
        kinds[n] = kind;
    }
}

/// Brackets that belong together, in the order they open.
fn pairs(text: &[char], run: &[usize], kinds: &[Bidi]) -> Vec<(usize, usize)> {
    // Two kinds of angle brackets count as the same character.
    let same = |c: char| match c {
        '\u{2329}' => '\u{3008}',
        '\u{232a}' => '\u{3009}',
        _ => c,
    };
    let (mut open, mut found): (Vec<(char, usize)>, Vec<(usize, usize)>) = (Vec::new(), Vec::new());
    for (n, &at) in run.iter().enumerate().filter(|(n, _)| kinds[*n] == ON) {
        let c = same(text[at]);
        match bracket(c) {
            Some((_, true)) if open.len() == 63 => break,
            Some((other, true)) => open.push((other, n)),
            Some((_, false)) => {
                if let Some(k) = open.iter().rposition(|o| o.0 == c) {
                    found.push((open[k].1, n));
                    open.truncate(k);
                }
            }
            None => {}
        }
    }
    found.sort_unstable();
    found
}

/// The order in which the parts go from the left, given these levels.
pub fn order(levels: &[u8]) -> Vec<usize> {
    let mut order: Vec<usize> = (0..levels.len()).collect();
    let most = levels.iter().copied().max().unwrap_or(0);
    let least = levels.iter().copied().filter(|l| l & 1 == 1).min().unwrap_or(most + 1);
    for level in (least..=most).rev() {
        let mut n = 0;
        while n < order.len() {
            let same = order[n..].iter().take_while(|&&k| levels[k] >= level).count();
            order[n..n + same].reverse();
            n += same.max(1);
        }
    }
    order
}
