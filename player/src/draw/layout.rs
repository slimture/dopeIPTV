//! The rules in a font for how glyphs are substituted and moved (GSUB and GPOS
//! in OpenType). Everything is read with bounds, so a broken font gives the wrong
//! glyph at worst.
use super::unicode::{self, Bidi, Indic};

pub fn u16_at(d: &[u8], at: usize) -> Option<u16> {
    Some(u16::from_be_bytes(d.get(at..at.checked_add(2)?)?.try_into().ok()?))
}

pub fn i16_at(d: &[u8], at: usize) -> Option<i16> {
    u16_at(d, at).map(|v| v as i16)
}

pub fn u32_at(d: &[u8], at: usize) -> Option<usize> {
    Some(u32::from_be_bytes(d.get(at..at.checked_add(4)?)?.try_into().ok()?) as usize)
}

fn us(d: &[u8], at: usize) -> Option<usize> {
    u16_at(d, at).map(usize::from)
}

/// A position given as an offset from `base`. Zero means that it is missing.
fn link(d: &[u8], base: usize, at: usize) -> Option<usize> {
    us(d, at).filter(|&o| o != 0).map(|o| base + o)
}

const BASE: u8 = 1;
const LIGATURE: u8 = 2;
const MARK: u8 = 3;

/// Which characters a rule applies to and how much it may see.
pub const ALL: u32 = 1;
/// All, and the rule may see outside the syllable.
pub const FREE: u32 = 0x100;
const MAX_DEPTH: u32 = 6;

/// A glyph on its way to being right.
#[derive(Debug, Clone, Copy, Default)]
pub struct Item {
    pub glyph: u16,
    pub c: char,
    /// The first character in the text that the glyph belongs to.
    pub cluster: u32,
    /// Which rules apply to it.
    pub mask: u32,
    pub syllable: u32,
    /// The script's own classification and order.
    pub kind: Indic,
    pub order: u8,
    /// Base, ligature or mark.
    class: u8,
    /// The number of the ligature, and which part of it a mark sits on.
    joined: u32,
    part: u8,
    parts: u8,
    /// One of several glyphs from a single one.
    split: bool,
    pub changed: bool,
    pub x: i32,
    pub y: i32,
    pub advance: i32,
    /// How far away the glyph is that this one sits on.
    onto: i32,
    /// Sits on it because the line continues, not as a mark.
    cursive: bool,
}

impl Item {
    pub fn new(c: char, glyph: u16, cluster: u32) -> Self {
        Self { glyph, c, cluster, mask: ALL | FREE, ..Self::default() }
    }

    pub fn mark(&self) -> bool {
        self.class == MARK
    }

    /// Was merged from several, and is not a split character.
    pub fn ligature(&self) -> bool {
        self.parts > 1
    }
}

/// One step: the rules are taken in numerical order within the step.
pub type Step = &'static [(&'static [u8; 4], u32)];

/// A rule, and which characters it applies to.
pub type Rule = (u16, u32);

/// The classes that the glyphs belong to (GDEF).
#[derive(Default)]
pub struct Groups {
    data: Vec<u8>,
}

impl Groups {
    pub fn new(data: Vec<u8>) -> Self {
        Self { data }
    }

    fn known(&self) -> bool {
        link(&self.data, 0, 4).is_some()
    }

    fn class(&self, glyph: u16) -> u8 {
        link(&self.data, 0, 4).map_or(0, |at| class(&self.data, at, glyph) as u8)
    }

    fn attach(&self, glyph: u16) -> u16 {
        link(&self.data, 0, 10).map_or(0, |at| class(&self.data, at, glyph))
    }

    fn in_set(&self, set: u16, glyph: u16) -> bool {
        let d = &self.data;
        let covers = || {
            let sets = link(d, 0, 12).filter(|_| u16_at(d, 2).is_some_and(|v| v >= 2))?;
            (set < u16_at(d, sets + 2)?).then_some(())?;
            covered(d, sets + u32_at(d, sets + 4 + 4 * usize::from(set))?, glyph)
        };
        covers().is_some()
    }
}

/// Broken fonts may not move glyphs arbitrarily far.
fn near(v: i32) -> i32 {
    v.clamp(-0xff_ffff, 0xff_ffff)
}

/// The position in a sorted list. The rows are `size` bytes.
fn search(d: &[u8], at: usize, count: usize, size: usize, glyph: u16) -> Option<usize> {
    let (mut low, mut high) = (0, count);
    while low < high {
        let middle = low + (high - low) / 2;
        if u16_at(d, at + middle * size)? <= glyph { low = middle + 1 } else { high = middle }
    }
    low.checked_sub(1)
}

/// The number of the glyph in a coverage list.
fn covered(d: &[u8], at: usize, glyph: u16) -> Option<usize> {
    let count = us(d, at + 2)?;
    match u16_at(d, at)? {
        1 => search(d, at + 4, count, 2, glyph).filter(|n| u16_at(d, at + 4 + 2 * n) == Some(glyph)),
        2 => {
            let row = at + 4 + 6 * search(d, at + 4, count, 6, glyph)?;
            let first = u16_at(d, row)?;
            (glyph <= u16_at(d, row + 2)?).then_some(us(d, row + 4)? + usize::from(glyph - first))
        }
        _ => None,
    }
}

/// The class of the glyph, zero if it is not listed.
fn class(d: &[u8], at: usize, glyph: u16) -> u16 {
    let find = || match u16_at(d, at)? {
        1 => {
            let n = glyph.checked_sub(u16_at(d, at + 2)?)?;
            if n < u16_at(d, at + 4)? { u16_at(d, at + 6 + 2 * usize::from(n)) } else { None }
        }
        2 => {
            let row = at + 4 + 6 * search(d, at + 4, us(d, at + 2)?, 6, glyph)?;
            if glyph <= u16_at(d, row + 2)? { u16_at(d, row + 4) } else { None }
        }
        _ => None,
    };
    find().unwrap_or(0)
}

/// Where the rules of the script and language are, if the font has them.
fn language(d: &[u8], scripts: &[&[u8; 4]], language: Option<[u8; 4]>) -> Option<usize> {
    let list = link(d, 0, 4)?;
    let count = us(d, list)?;
    let find = |tag: &[u8; 4]| {
        let row = (0..count).map(|n| list + 2 + 6 * n).find(|&at| d.get(at..at + 4) == Some(tag))?;
        link(d, list, row + 4)
    };
    let script = scripts.iter().copied().chain([b"DFLT", b"dflt", b"latn"]).find_map(find)?;
    let own = language.and_then(|tag| {
        let row = (0..us(d, script + 2)?).map(|n| script + 4 + 6 * n).find(|&at| d.get(at..at + 4) == Some(&tag))?;
        link(d, script, row + 4)
    });
    own.or_else(|| link(d, script, script))
}

/// The rules for each step.
pub fn rules(d: &[u8], scripts: &[&[u8; 4]], own: Option<[u8; 4]>, steps: &[Step]) -> Vec<Vec<Rule>> {
    let found = || {
        let (language, list) = (language(d, scripts, own)?, link(d, 0, 6)?);
        let needed = us(d, language + 2)?;
        let chosen = (0..us(d, language + 4)?).filter_map(|n| us(d, language + 6 + 2 * n));
        let features: Vec<usize> = chosen.chain((needed != 0xffff).then_some(needed)).take(2000).collect();
        let step = |wanted: Step| {
            let mut all: Vec<Rule> = Vec::new();
            for &feature in &features {
                let row = list + 2 + 6 * feature;
                let Some(&(_, mask)) = wanted.iter().find(|w| d.get(row..row + 4) == Some(w.0)) else { continue };
                let Some(at) = link(d, list, row + 4) else { continue };
                let count = us(d, at + 2).unwrap_or(0).min(1000);
                all.extend((0..count).filter_map(|n| Some((u16_at(d, at + 4 + 2 * n)?, mask))));
            }
            all.sort_unstable();
            all.dedup_by(|b, a| {
                let same = a.0 == b.0;
                a.1 |= if same { b.1 } else { 0 };
                same
            });
            all
        };
        Some(steps.iter().map(|&s| step(s)).collect())
    };
    found().unwrap_or_default()
}

pub struct Engine<'a> {
    d: &'a [u8],
    groups: &'a Groups,
    pub items: Vec<Item>,
    /// Moves glyphs instead of substituting them.
    moves: bool,
    pub rtl: bool,
    /// Rules may not see outside the syllable.
    pub syllables: bool,
    inside: bool,
    /// Invisible joining characters are visible to the rules.
    pub joiners: bool,
    mask: u32,
    flag: u16,
    set: u16,
    /// How much work is left, against rules that never end.
    work: u32,
    most: usize,
    ligatures: u32,
}

#[derive(Clone, Copy)]
enum Want {
    Glyph(u16),
    Class(usize, u16),
    Cover(usize),
}

impl<'a> Engine<'a> {
    pub fn new(groups: &'a Groups, items: Vec<Item>) -> Self {
        let size = items.len();
        let mut engine = Self {
            d: &[],
            groups,
            items,
            moves: false,
            rtl: false,
            syllables: false,
            inside: false,
            joiners: false,
            mask: 0,
            flag: 0,
            set: 0,
            work: 100_000 + 3000 * size.min(100_000) as u32,
            most: size * 8 + 64,
            ligatures: 0,
        };
        for item in &mut engine.items {
            let class = groups.class(item.glyph);
            let guess = if unicode::bidi(item.c) == Bidi::NSM { MARK } else { BASE };
            item.class = if groups.known() { class } else { guess };
        }
        engine
    }

    /// Switches to another table.
    pub fn table(&mut self, d: &'a [u8], moves: bool) {
        (self.d, self.moves) = (d, moves);
    }

    pub fn run(&mut self, rules: &[Rule]) {
        for &(rule, mask) in rules {
            self.mask = mask;
            self.inside = self.syllables && mask & FREE == 0;
            self.lookup(rule);
        }
    }

    /// Whether the rules would substitute exactly these glyphs, seen on their own.
    pub fn would(&mut self, rules: &[Rule], glyphs: &[u16]) -> bool {
        rules.iter().any(|&(rule, _)| {
            let at = self.rule(rule);
            at.is_some_and(|(at, kind)| {
                (0..us(self.d, at + 4).unwrap_or(0)).any(|n| self.would_one(at, n, kind, glyphs).is_some())
            })
        })
    }

    fn would_one(&mut self, rule: usize, n: usize, kind: u16, glyphs: &[u16]) -> Option<()> {
        let d = self.d;
        self.spend()?;
        let (at, kind) = self.subtable(rule, n, kind)?;
        if matches!(kind, 5 | 6) {
            return self.would_context(at, kind, glyphs);
        }
        let first = covered(d, link(d, at, at + 2)?, glyphs[0])?;
        if kind != 4 {
            return (glyphs.len() == 1).then_some(());
        }
        let set = link(d, at, at + 6 + 2 * first)?;
        (0..us(d, set)?).find_map(|n| {
            self.spend()?;
            let lig = link(d, set, set + 2 + 2 * n)?;
            let same = us(d, lig + 2)? == glyphs.len();
            (same && glyphs[1..].iter().enumerate().all(|(n, &g)| u16_at(d, lig + 4 + 2 * n) == Some(g))).then_some(())
        })
    }

    /// Rules with surroundings do not count, since there are none here.
    fn would_context(&mut self, at: usize, kind: u16, glyphs: &[u16]) -> Option<()> {
        let d = self.d;
        // Where the glyphs in the rule are and how many they are, if it has no surroundings.
        let alone = |at: usize, first: usize| {
            if kind == 5 {
                return Some((us(d, at)?, at + 4));
            }
            let before = us(d, at)?;
            let input = at + 2 + 2 * before;
            let count = us(d, input)?;
            let after = us(d, input + 2 + 2 * count.checked_sub(1 - first)?)?;
            (before + after == 0).then_some((count, input + 2))
        };
        let format = u16_at(d, at)?;
        if format == 3 {
            let (count, from) = alone(at + 2, 1)?;
            let all = || glyphs.iter().enumerate().all(|(n, &g)| link(d, at, from + 2 * n).is_some_and(|c| covered(d, c, g).is_some()));
            return (count == glyphs.len() && all()).then_some(());
        }
        let place = covered(d, link(d, at, at + 2)?, glyphs[0])?;
        let classes = match (format, kind) {
            (1, _) => None,
            (_, 5) => Some(link(d, at, at + 4)?),
            _ => Some(link(d, at, at + 6)?),
        };
        let value = |g: u16| classes.map_or(g, |c| class(d, c, g));
        let which = if classes.is_some() { usize::from(value(glyphs[0])) } else { place };
        let list = at + [4, if kind == 5 { 6 } else { 10 }][usize::from(classes.is_some())];
        (which < us(d, list)?).then_some(())?;
        let set = link(d, at, list + 2 + 2 * which)?;
        (0..us(d, set)?).find_map(|k| {
            self.spend()?;
            let (count, from) = alone(link(d, set, set + 2 + 2 * k)?, 0)?;
            let all = || glyphs[1..].iter().enumerate().all(|(n, &g)| u16_at(d, from + 2 * n) == Some(value(g)));
            (count == glyphs.len() && all()).then_some(())
        })
    }

    /// Sets up the conditions of the rule. Returns where it is and its kind.
    fn rule(&mut self, rule: u16) -> Option<(usize, u16)> {
        let d = self.d;
        let list = link(d, 0, 8)?;
        (rule < u16_at(d, list)?).then_some(())?;
        let at = link(d, list, list + 2 + 2 * usize::from(rule))?;
        self.flag = u16_at(d, at + 2)?;
        self.set = if self.flag & 0x10 != 0 { u16_at(d, at + 6 + 2 * us(d, at + 4)?)? } else { 0 };
        Some((at, u16_at(d, at)?))
    }

    fn subtable(&self, rule: usize, n: usize, kind: u16) -> Option<(usize, u16)> {
        let d = self.d;
        let at = link(d, rule, rule + 6 + 2 * n)?;
        // An extension only points onward, for large tables.
        if kind == if self.moves { 9 } else { 7 } {
            return Some((at.checked_add(u32_at(d, at + 4)?)?, u16_at(d, at + 2)?));
        }
        Some((at, kind))
    }

    fn lookup(&mut self, rule: u16) {
        let Some((at, kind)) = self.rule(rule) else { return };
        let first = self.subtable(at, 0, kind).map_or(kind, |s| s.1);
        if !self.moves && first == 8 {
            for n in (0..self.items.len()).rev() {
                if self.allowed(n) {
                    self.apply(at, kind, n, 0);
                }
            }
            return;
        }
        let mut n = 0;
        while n < self.items.len() && self.work > 0 {
            let next = if self.allowed(n) { self.apply(at, kind, n, 0) } else { None };
            n = next.unwrap_or(n + 1).max(n + usize::from(next.is_none()));
        }
    }

    /// Uses up some of the work that is left. Nothing when it has run out.
    fn spend(&mut self) -> Option<()> {
        self.work = self.work.checked_sub(1)?;
        Some(())
    }

    fn allowed(&self, n: usize) -> bool {
        self.items[n].mask & self.mask != 0 && !self.skipped(&self.items[n])
    }

    /// Whether the rule should pretend that the glyph does not exist.
    fn skipped(&self, item: &Item) -> bool {
        let flag = self.flag;
        match item.class {
            BASE => flag & 2 != 0,
            LIGATURE => flag & 4 != 0,
            MARK if flag & 8 != 0 => true,
            MARK if flag & 0x10 != 0 => !self.groups.in_set(self.set, item.glyph),
            MARK if flag >> 8 != 0 => self.groups.attach(item.glyph) != flag >> 8,
            _ => false,
        }
    }

    /// An invisible character may be skipped if it does not match.
    fn invisible(&self, item: &Item, around: bool) -> bool {
        !item.changed
            && unicode::hidden(item.c)
            && match item.c {
                '\u{200c}' => self.moves || around && !self.joiners,
                '\u{200d}' => around || !self.joiners,
                _ => true,
            }
    }

    fn fits(&self, want: Want, glyph: u16) -> bool {
        match want {
            Want::Glyph(g) => g == glyph,
            Want::Class(at, c) => class(self.d, at, glyph) == c,
            Want::Cover(at) => covered(self.d, at, glyph).is_some(),
        }
    }

    /// The next glyph in one direction that the rule sees, if it matches.
    fn next(&mut self, from: usize, back: bool, around: bool, syllable: u32, want: Want) -> Option<usize> {
        let mut n = from;
        loop {
            n = if back { n.checked_sub(1)? } else { n + 1 };
            let item = *self.items.get(n)?;
            self.spend()?;
            if self.skipped(&item) {
                continue;
            }
            let near = !self.inside || item.syllable == syllable;
            if near && (around || item.mask & self.mask != 0) && self.fits(want, item.glyph) {
                return Some(n);
            }
            if !self.invisible(&item, around) {
                return None;
            }
        }
    }

    /// Tries the parts of the rule until one matches. Returns where the next glyph to try is.
    fn apply(&mut self, rule: usize, kind: u16, n: usize, depth: u32) -> Option<usize> {
        for part in 0..us(self.d, rule + 4)? {
            self.spend()?;
            let Some((at, kind)) = self.subtable(rule, part, kind) else { continue };
            let done = match (self.moves, kind) {
                (false, 1) => self.single(at, n),
                (false, 2) => self.multiple(at, n),
                (false, 3) => self.alternate(at, n),
                (false, 4) => self.ligate(at, n),
                (false, 8) => self.reverse(at, n),
                (true, 1) => self.adjust(at, n),
                (true, 2) => self.pair(at, n),
                (true, 3) => self.connect(at, n),
                (true, 4..=6) => self.attach(at, n, kind),
                (false, 5 | 6) | (true, 7 | 8) => self.context(at, n, kind == 6 || kind == 8, depth),
                _ => None,
            };
            if done.is_some() {
                return done;
            }
        }
        None
    }

    fn change(&mut self, n: usize, glyph: u16) {
        let class = self.groups.class(glyph);
        let item = &mut self.items[n];
        (item.glyph, item.changed) = (glyph, true);
        if self.groups.known() {
            item.class = class;
        }
    }

    fn cover(&self, at: usize, n: usize) -> Option<usize> {
        covered(self.d, link(self.d, at, at + 2)?, self.items[n].glyph)
    }

    fn single(&mut self, at: usize, n: usize) -> Option<usize> {
        let place = self.cover(at, n)?;
        let glyph = match u16_at(self.d, at)? {
            1 => self.items[n].glyph.wrapping_add(u16_at(self.d, at + 4)?),
            2 if place < us(self.d, at + 4)? => u16_at(self.d, at + 6 + 2 * place)?,
            _ => return None,
        };
        self.change(n, glyph);
        Some(n + 1)
    }

    fn alternate(&mut self, at: usize, n: usize) -> Option<usize> {
        let set = link(self.d, at, at + 6 + 2 * self.cover(at, n)?)?;
        (us(self.d, set)? > 0).then_some(())?;
        self.change(n, u16_at(self.d, set + 2)?);
        Some(n + 1)
    }

    fn multiple(&mut self, at: usize, n: usize) -> Option<usize> {
        let d = self.d;
        let set = link(d, at, at + 6 + 2 * self.cover(at, n)?)?;
        let glyphs: Vec<u16> = (0..us(d, set)?).map(|n| u16_at(d, set + 2 + 2 * n)).collect::<Option<_>>()?;
        if self.items.len() + glyphs.len() > self.most {
            return None;
        }
        self.work = self.work.saturating_sub((self.items.len() - n) as u32 / 16);
        let old = self.items[n];
        self.items.splice(n..=n, glyphs.iter().map(|_| old));
        for (part, &glyph) in glyphs.iter().enumerate() {
            self.change(n + part, glyph);
            if glyphs.len() > 1 {
                (self.items[n + part].split, self.items[n + part].part) = (true, part.min(255) as u8);
            }
        }
        Some(n + glyphs.len())
    }

    fn ligate(&mut self, at: usize, n: usize) -> Option<usize> {
        let d = self.d;
        let set = link(d, at, at + 6 + 2 * self.cover(at, n)?)?;
        (0..us(d, set)?).find_map(|k| {
            self.spend()?;
            let lig = link(d, set, set + 2 + 2 * k)?;
            let count = us(d, lig + 2)?;
            let mut places = vec![n];
            for k in 1..count {
                let want = Want::Glyph(u16_at(d, lig + 2 + 2 * k)?);
                places.push(self.next(places[k - 1], false, false, self.items[n].syllable, want)?);
            }
            self.merge(&places, u16_at(d, lig)?);
            Some(n + 1)
        })
    }

    /// Merges glyphs into one. Marks in between remain and remember their part.
    fn merge(&mut self, places: &[usize], glyph: u16) {
        let first = places[0];
        if places.len() == 1 {
            return self.change(first, glyph);
        }
        let marks = places.iter().all(|&p| self.items[p].mark());
        let after_base = marks || self.items[first].class == BASE && places[1..].iter().all(|&p| self.items[p].mark());
        let own = |i: &Item| if i.joined != 0 && i.class == LIGATURE { i.parts.max(1) } else { 1 };
        let last = places[places.len() - 1];
        let cluster = self.items[first..=last].iter().map(|i| i.cluster).min().unwrap_or(0);
        self.ligatures += 1;
        let joined = self.ligatures;
        let (mut so_far, mut before, mut old) = (0u8, 0u8, 0u32);
        for n in first..self.items.len() {
            let item = self.items[n];
            if places.contains(&n) {
                old = item.joined;
                before = so_far;
                so_far = so_far.saturating_add(own(&item));
                continue;
            }
            let inside = n < last;
            if !inside && (!item.mark() || old == 0 || item.joined != old) || after_base {
                break;
            }
            // The mark sat on a part of the previous ligature, or on the whole of it.
            let part = if item.part == 0 { so_far - before } else { item.part.min(so_far - before) };
            (self.items[n].joined, self.items[n].part) = (joined, before + part);
        }
        for item in &mut self.items[first..=last] {
            item.cluster = cluster;
        }
        self.change(first, glyph);
        let item = &mut self.items[first];
        item.split = false;
        if !after_base {
            (item.joined, item.parts, item.part) = (joined, so_far, 0);
            if !self.groups.known() {
                item.class = LIGATURE;
            }
        } else {
            item.parts = item.parts.max(2);
        }
        self.work = self.work.saturating_sub((self.items.len() - first) as u32 / 16);
        for &p in places[1..].iter().rev() {
            self.items.remove(p);
        }
    }

    fn reverse(&mut self, at: usize, n: usize) -> Option<usize> {
        let d = self.d;
        let place = self.cover(at, n)?;
        let before = us(d, at + 4)?;
        let after = us(d, at + 6 + 2 * before)?;
        let covers = |from: usize, count: usize| (0..count).map(move |n| Some(Want::Cover(link(d, at, from + 2 * n)?)));
        self.around(n, true, covers(at + 6, before))?;
        self.around(n, false, covers(at + 8 + 2 * before, after))?;
        let list = at + 8 + 2 * (before + after);
        (place < us(d, list)?).then_some(())?;
        self.change(n, u16_at(d, list + 2 + 2 * place)?);
        Some(n + 1)
    }

    /// Whether the surroundings in one direction match.
    fn around(&mut self, from: usize, back: bool, wants: impl Iterator<Item = Option<Want>>) -> Option<()> {
        let syllable = self.items[from].syllable;
        let mut n = from;
        for want in wants {
            n = self.next(n, back, true, syllable, want?)?;
        }
        Some(())
    }

    /// Other rules that only apply in a certain context.
    fn context(&mut self, at: usize, n: usize, chain: bool, depth: u32) -> Option<usize> {
        let d = self.d;
        let format = u16_at(d, at)?;
        if format == 3 {
            let cover = |from: usize| move |n: usize| Some(Want::Cover(link(d, at, from + 2 * n)?));
            if !chain {
                let count = us(d, at + 2)?;
                let first = link(d, at, at + 6)?;
                covered(d, first, self.items[n].glyph)?;
                let records = (at + 6 + 2 * count, us(d, at + 4)?);
                return self.matched(n, count, cover(at + 6), (0, 0), cover(0), cover(0), records, depth);
            }
            let before = us(d, at + 2)?;
            let input = at + 4 + 2 * before;
            let count = us(d, input)?;
            covered(d, link(d, at, input + 2)?, self.items[n].glyph)?;
            let after = input + 2 + 2 * count;
            let end = after + 2 + 2 * us(d, after)?;
            let around = (before, us(d, after)?);
            return self.matched(n, count, cover(input + 2), around, cover(at + 4), cover(after + 2), (end + 2, us(d, end)?), depth);
        }
        let place = self.cover(at, n)?;
        let (list, classes) = match (format, chain) {
            (1, _) => (at + 4, None),
            (2, false) => (at + 6, Some([0, link(d, at, at + 4)?, 0])),
            (2, true) => (at + 10, Some([4, 6, 8].map(|o| link(d, at, at + o).unwrap_or(usize::MAX - 9)))),
            _ => return None,
        };
        let which = classes.map_or(place, |c| usize::from(class(d, c[1], self.items[n].glyph)));
        (which < us(d, list)?).then_some(())?;
        let set = link(d, at, list + 2 + 2 * which)?;
        let want = |side: usize, from: usize| {
            move |n: usize| {
                let value = u16_at(d, from + 2 * n)?;
                Some(classes.map_or(Want::Glyph(value), |c| Want::Class(c[side], value)))
            }
        };
        (0..us(d, set)?).find_map(|k| {
            self.spend()?;
            let row = link(d, set, set + 2 + 2 * k)?;
            if !chain {
                let count = us(d, row)?;
                let records = (row + 2 + 2 * count, us(d, row + 2)?);
                return self.matched(n, count, want(1, row + 2), (0, 0), want(0, 0), want(0, 0), records, depth);
            }
            let before = us(d, row)?;
            let input = row + 2 + 2 * before;
            let count = us(d, input)?;
            let after = input + 2 * count.max(1);
            let end = after + 2 + 2 * us(d, after)?;
            let around = (before, us(d, after)?);
            self.matched(n, count, want(1, input), around, want(0, row + 2), want(2, after + 2), (end + 2, us(d, end)?), depth)
        })
    }

    /// Tries a sequence of glyphs with surroundings, and runs the rules it points out.
    #[allow(clippy::too_many_arguments)]
    fn matched(
        &mut self,
        n: usize,
        count: usize,
        input: impl Fn(usize) -> Option<Want>,
        around: (usize, usize),
        before: impl Fn(usize) -> Option<Want>,
        after: impl Fn(usize) -> Option<Want>,
        records: (usize, usize),
        depth: u32,
    ) -> Option<usize> {
        if count == 0 || count > 64 {
            return None;
        }
        let syllable = self.items[n].syllable;
        let mut places = vec![n];
        for k in 1..count {
            places.push(self.next(places[k - 1], false, false, syllable, input(k)?)?);
        }
        let last = places[count - 1];
        self.around(n, true, (0..around.0).map(before))?;
        self.around(last, false, (0..around.1).map(after))?;
        let mut end = last + 1;
        let (flag, set) = (self.flag, self.set);
        for k in 0..records.1 {
            let row = records.0 + 4 * k;
            let (Some(which), Some(rule)) = (us(self.d, row), u16_at(self.d, row + 2)) else { break };
            let Some(&place) = places.get(which) else { continue };
            if depth >= MAX_DEPTH || self.work == 0 || place >= self.items.len() {
                break;
            }
            let old = self.items.len();
            if let Some((at, kind)) = self.rule(rule)
                && !self.skipped(&self.items[place])
            {
                self.apply(at, kind, place, depth + 1);
            }
            (self.flag, self.set) = (flag, set);
            // The rest have moved if the glyphs became more or fewer.
            let new = self.items.len();
            if new > old {
                places.splice(which + 1..which + 1, (1..=new - old).map(|n| place + n));
            } else {
                let gone = (old - new).min(places.len() - which - 1);
                places.drain(which + 1..which + 1 + gone);
            }
            let kept = which + 1 + new.saturating_sub(old);
            for p in places.iter_mut().skip(kept) {
                *p = (*p + new).saturating_sub(old).max(place);
            }
            end = (end + new).saturating_sub(old).max(n);
        }
        Some(end.max(n + usize::from(end == n && self.moves)))
    }

    /// Adds a movement. Returns how many bytes it took.
    fn value(&mut self, at: usize, format: u16, n: usize) -> Option<()> {
        let mut at = at;
        for bit in 0..4 {
            if format >> bit & 1 != 0 {
                let v = i32::from(i16_at(self.d, at)?);
                at += 2;
                let item = &mut self.items[n];
                match bit {
                    0 => item.x = near(item.x + v),
                    1 => item.y = near(item.y + v),
                    2 => item.advance = near(item.advance + v),
                    _ => {}
                }
            }
        }
        Some(())
    }

    fn adjust(&mut self, at: usize, n: usize) -> Option<usize> {
        let place = self.cover(at, n)?;
        let format = u16_at(self.d, at + 4)?;
        let row = match u16_at(self.d, at)? {
            1 => at + 6,
            2 if place < us(self.d, at + 6)? => at + 8 + place * 2 * format.count_ones() as usize,
            _ => return None,
        };
        self.value(row, format, n)?;
        Some(n + 1)
    }

    fn pair(&mut self, at: usize, n: usize) -> Option<usize> {
        let d = self.d;
        let place = self.cover(at, n)?;
        // Just the next glyph that the rule sees, whichever it is.
        let second = {
            let mut k = n;
            loop {
                k += 1;
                let item = *self.items.get(k)?;
                self.spend()?;
                if !self.skipped(&item) && !self.invisible(&item, false) {
                    break k;
                }
            }
        };
        let (one, two) = (u16_at(d, at + 4)?, u16_at(d, at + 6)?);
        let (size_one, size_two) = (2 * one.count_ones() as usize, 2 * two.count_ones() as usize);
        let glyph = self.items[second].glyph;
        let row = match u16_at(d, at)? {
            1 => {
                (place < us(d, at + 8)?).then_some(())?;
                let set = link(d, at, at + 10 + 2 * place)?;
                let size = 2 + size_one + size_two;
                let row = set + 2 + size * search(d, set + 2, us(d, set)?, size, glyph)?;
                (u16_at(d, row)? == glyph).then_some(row + 2)?
            }
            2 => {
                let first = usize::from(class(d, link(d, at, at + 8)?, self.items[n].glyph));
                let next = usize::from(class(d, link(d, at, at + 10)?, glyph));
                let (firsts, nexts) = (us(d, at + 12)?, us(d, at + 14)?);
                (first < firsts && next < nexts).then_some(at + 16 + (first * nexts + next) * (size_one + size_two))?
            }
            _ => return None,
        };
        self.value(row, one, n)?;
        self.value(row + size_one, two, second)?;
        Some(if two != 0 { second + 1 } else { second })
    }

    fn anchor(&self, at: usize) -> Option<(i32, i32)> {
        Some((i32::from(i16_at(self.d, at + 2)?), i32::from(i16_at(self.d, at + 4)?)))
    }

    /// Script where each letter continues where the previous one ended.
    fn connect(&mut self, at: usize, n: usize) -> Option<usize> {
        let d = self.d;
        let place = self.cover(at, n)?;
        let entry = self.anchor(link(d, at, at + 6 + 4 * place)?)?;
        let cover = link(d, at, at + 2)?;
        let mut before = n;
        let place = loop {
            before = before.checked_sub(1)?;
            let item = self.items[before];
            self.spend()?;
            if !self.skipped(&item) && !self.invisible(&item, false) {
                break covered(d, cover, item.glyph)?;
            }
        };
        let exit = self.anchor(link(d, at, at + 8 + 4 * place)?)?;
        let (i, j) = (before, n);
        // The pen stops where one goes out and starts where the other goes in.
        let (whole, cut) = if self.rtl { ((j, entry.0), (i, exit.0)) } else { ((i, exit.0), (j, entry.0)) };
        self.items[whole.0].advance = near(whole.1 + self.items[whole.0].x);
        let item = &mut self.items[cut.0];
        let more = cut.1 + item.x;
        (item.advance, item.x) = (near(item.advance - more), near(item.x - more));
        let (child, parent, y) = if self.flag & 1 != 0 { (i, j, entry.1 - exit.1) } else { (j, i, exit.1 - entry.1) };
        // A chain that already goes the other way is reversed, so that it does not loop.
        let mut from = child;
        let (mut onto, mut lift) = (parent as i32 - child as i32, y);
        for _ in 0..self.items.len() {
            let item = &mut self.items[from];
            let old = (item.onto, item.y, item.cursive);
            (item.onto, item.y, item.cursive) = (onto, lift, true);
            if old.0 == 0 || !old.2 {
                break;
            }
            let next = (from as i32 + old.0) as usize;
            if next == parent {
                self.items[from].onto = onto;
                break;
            }
            (onto, lift, from) = (-old.0, -old.1, next);
        }
        let item = self.items[parent];
        if item.cursive && parent as i32 + item.onto == child as i32 {
            (self.items[parent].onto, self.items[parent].y, self.items[parent].cursive) = (0, 0, false);
        }
        Some(n + 1)
    }

    /// Puts a mark on a letter, a ligature or another mark.
    fn attach(&mut self, at: usize, n: usize, kind: u16) -> Option<usize> {
        let d = self.d;
        let mark = self.cover(at, n)?;
        let bases = link(d, at, at + 4)?;
        let this = self.items[n];
        let whole = |i: &Item| i.joined != 0 && i.part == 0;
        let mut base = n;
        let place = loop {
            base = base.checked_sub(1)?;
            let item = self.items[base];
            self.spend()?;
            if kind == 6 {
                if self.skipped(&item) || self.invisible(&item, false) {
                    continue;
                }
                let near = item.mark()
                    && if this.joined == item.joined { this.joined == 0 || this.part == item.part } else { whole(&this) || whole(&item) };
                break near.then(|| covered(d, bases, item.glyph))??;
            }
            // Marks and invisible characters are skipped, whatever the rule says.
            if item.mark() || self.invisible(&item, false) {
                continue;
            }
            // Only the first glyph of a split character, if it can be used.
            let first = !item.split || item.part == 0 || base == 0 || {
                let before = self.items[base - 1];
                before.mark() || !before.split || before.cluster != item.cluster || before.part + 1 != item.part
            };
            if kind == 4 && !first && covered(d, bases, item.glyph).is_none() {
                continue;
            }
            break covered(d, bases, item.glyph)?;
        };
        let classes = us(d, at + 6)?;
        let marks = link(d, at, at + 8)?;
        (mark < us(d, marks)?).then_some(())?;
        let class = us(d, marks + 2 + 4 * mark)?;
        (class < classes).then_some(())?;
        let own = self.anchor(link(d, marks, marks + 4 + 4 * mark)?)?;
        let list = link(d, at, at + 10)?;
        (place < us(d, list)?).then_some(())?;
        let (table, row) = if kind == 5 {
            let table = link(d, list, list + 2 + 2 * place)?;
            let count = us(d, table)?;
            let on = self.items[base];
            let same = on.joined != 0 && on.joined == this.joined && this.part > 0;
            let part = if same { count.min(this.part.into()) } else { count };
            (table, part.checked_sub(1)?)
        } else {
            (list, place)
        };
        let to = self.anchor(link(d, table, table + 2 + 2 * (row * classes + class))?)?;
        let item = &mut self.items[n];
        (item.x, item.y) = (to.0 - own.0, to.1 - own.1);
        (item.onto, item.cursive) = (base as i32 - n as i32, false);
        Some(n + 1)
    }

    /// Converts the positions of the marks to distances from the pen.
    pub fn settle(&mut self) {
        // Things that sit on something that in turn sits on something are taken from the inside out.
        for n in 0..self.items.len() {
            let mut chain = vec![n];
            while let Some(&at) = chain.last()
                && self.items[at].onto != 0
                && chain.len() <= self.items.len()
            {
                chain.push((at as i32 + self.items[at].onto) as usize);
            }
            for pair in chain.windows(2).rev() {
                let (at, on) = (pair[0], pair[1]);
                let (item, base) = (self.items[at], self.items[on]);
                self.items[at].onto = 0;
                self.items[at].y = near(item.y + base.y);
                if item.cursive {
                    continue;
                }
                let steps = |from: usize, to: usize| self.items[from..to].iter().fold(0, |sum, i| near(sum + i.advance));
                let gap = match (on < at, self.rtl) {
                    (true, false) => -steps(on, at),
                    (true, true) => steps(on + 1, at + 1),
                    (false, false) => steps(at, on),
                    (false, true) => -steps(at + 1, on + 1),
                };
                self.items[at].x = near(item.x + base.x + gap);
            }
        }
    }
}
