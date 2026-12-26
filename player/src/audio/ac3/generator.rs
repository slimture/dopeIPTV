//! Slumpade men giltiga ramar. Kodaren behöver inte veta hur många bitar varje
//! värde får: blocket fylls med slump, och vår läsare säger var det slutar.
//! Räknar den fel blir resten av ramen obegriplig för FFmpeg.
use super::super::frame::probe;
use super::super::Error;
use super::super::header::{Header, Kind};
use super::{BAD, Writer, seal};

/// Tillståndet, och om strömmen just har börjat.
pub struct Random(pub u32, pub bool);

impl Random {
    pub fn next(&mut self) -> u32 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 17;
        self.0 ^= self.0 << 5;
        self.0
    }

    /// Från och med `low` till och med `high`.
    pub fn within(&mut self, low: u32, high: u32) -> u32 {
        low + (self.next() >> 8) % (high - low + 1)
    }

    pub fn chance(&mut self, percent: u32) -> bool {
        self.within(0, 99) < percent
    }
}

#[derive(Debug, Clone, Default)]
pub struct Case {
    pub seed: u32,
    pub mode: u8,
    pub lfe: bool,
    pub rate: usize,
    pub enhanced: bool,
    /// Koden för antal block i E-AC-3.
    pub blocks: u32,
    pub extension: bool,
    pub hybrid: bool,
    /// Hur E-AC-3 skickar kvaliteten; värdena blir desamma.
    pub snr: u32,
    /// Koppling får börja mitt i en ram i E-AC-3. FFmpeg använder då kvaliteten från
    /// den senaste ramen med koppling, så den hålls lika hela tiden.
    pub late: bool,
    pub dither: bool,
    /// Koppling med bara tvåpotenser som mått, vanlig eller förbättrad.
    pub twin: Option<bool>,
    /// Kopplingskanalens ändrade band räknade från noll, som standarden säger.
    pub absolute: bool,
    /// Bara långa block. FFmpeg tappar annars överlappet när delströmmarna växlar.
    pub long: bool,
    /// Kanalkartor för beroende delströmmar, med ljudläge och bas.
    pub parts: Vec<(Option<u32>, u8, bool)>,
}

pub fn program(case: &Case, r: &mut Random) -> Vec<u8> {
    let first = r.1;
    let mut out = frame(case, None, case.mode, case.lfe, r);
    for (id, &(map, mode, lfe)) in case.parts.iter().enumerate() {
        r.1 = first;
        out.extend(frame(case, Some((id as u32, map)), mode, lfe, r));
    }
    out
}

fn frame(case: &Case, part: Option<(u32, Option<u32>)>, mode: u8, lfe: bool, r: &mut Random) -> Vec<u8> {
    // Börja högt och sänk kvaliteten tills ramen får plats.
    let mut quality = if case.late { 16 } else { r.within(14, 40) };
    loop {
        if let Some(frame) = attempt(case, part, mode, lfe, quality, r) {
            r.1 = false;
            return frame;
        }
        quality = quality.saturating_sub(4);
    }
}

fn metadata(w: &mut Writer, r: &mut Random, size: usize) {
    let on = r.chance(40);
    w.put(u32::from(on), 1);
    if on {
        w.put(r.next(), size);
    }
}

struct Frame {
    w: Writer,
    enhanced: bool,
    full: usize,
    /// Kanaler vars bitfördelning är ändrad just nu.
    changed: [bool; 6],
    absolute: bool,
}

fn attempt(
    case: &Case, part: Option<(u32, Option<u32>)>, mode: u8, lfe: bool, quality: u32, r: &mut Random,
) -> Option<Vec<u8>> {
    let e = case.enhanced;
    let full = [2, 1, 2, 3, 3, 4, 4, 5][usize::from(mode)];
    let blocks = if e { [1, 2, 3, 6][case.blocks as usize] } else { 6 };
    let mut f = Frame { w: Writer::default(), enhanced: e, full, changed: [false; 6], absolute: case.absolute };
    let w = &mut f.w;
    w.put(0x0b77, 16);
    if e {
        w.put(u32::from(part.is_some()), 2);
        w.put(part.map_or(0, |p| p.0), 3);
        w.put(2047, 11);
        w.put(case.rate as u32, 2);
        w.put(case.blocks, 2);
        w.put(u32::from(mode), 3);
        w.put(u32::from(lfe), 1);
        w.put(16, 5);
        for _ in 0..if mode == 0 { 2 } else { 1 } {
            w.put(31, 5);
            metadata(w, r, 8);
        }
        if let Some((_, map)) = part {
            w.put(u32::from(map.is_some()), 1);
            if let Some(map) = map {
                w.put(map, 16);
            }
        }
        mixing(w, r, mode, lfe, part.is_none(), blocks);
        information(w, r, mode);
        if part.is_none() && blocks != 6 {
            w.put(1, 1);
        }
    } else {
        let alternate = r.chance(30);
        w.put(0, 16);
        w.put(case.rate as u32, 2);
        w.put(36, 6);
        w.put(if alternate { 6 } else { 8 }, 5);
        w.put(0, 3);
        w.put(u32::from(mode), 3);
        if mode & 1 == 1 && mode != 1 {
            w.put(r.within(0, 3), 2);
        }
        if mode & 4 != 0 {
            w.put(r.within(0, 3), 2);
        }
        if mode == 2 {
            w.put(r.within(0, 2), 2);
        }
        w.put(u32::from(lfe), 1);
        for _ in 0..if mode == 0 { 2 } else { 1 } {
            w.put(31, 5);
            metadata(w, r, 8);
            metadata(w, r, 8);
            metadata(w, r, 7);
        }
        w.put(0, 2);
        metadata(w, r, 14);
        metadata(w, r, 14);
    }
    let extra = r.chance(20);
    w.put(u32::from(extra), 1);
    if extra {
        // Med en enda byte läser FFmpeg ibland en till, i jakt på Atmos-märkning.
        let bytes = r.within(u32::from(e), 5);
        w.put(bytes, 6);
        (0..=bytes).for_each(|_| w.put(r.next(), 8));
    }

    // audfrm
    let per_block = blocks != 6 || !e || r.chance(60) && !case.hybrid;
    let snr_mode = if e { case.snr } else { 2 };
    let fine = if case.late { 7 } else { r.within(0, 15) };
    let flags: [bool; 6] = std::array::from_fn(|_| !e || r.chance(60));
    let [mut short_on, model, mut fast, mut delta_on, skip_on, _] = flags;
    if case.late {
        (fast, delta_on) = (false, false);
    }
    // FFmpeg tappar minnet av de bakre kanalerna första gången blocklängderna
    // skiljer sig (liba52 och vi gör det inte). Låt det ske innan det finns något.
    let mixed = r.1 && full > 1;
    short_on |= mixed;
    let mixed = mixed && !case.long;
    let attenuate = e && case.extension && r.chance(50);
    // I block där något ändras skickas allt på nytt.
    let fresh: Vec<bool> = (0..blocks).map(|b| b == 0 || per_block && r.chance(35)).collect();
    let (mut coupled, mut started) = (false, false);
    let coupling: Vec<bool> = fresh
        .iter()
        .enumerate()
        .map(|(b, &f)| {
            if f {
                let allowed = !e || b == 0 || started || case.late;
                coupled = mode > 1 && (allowed && r.chance(60) || case.late && r.1);
                started |= coupled;
            }
            coupled
        })
        .collect();
    let lfe_new: Vec<bool> = (0..blocks).map(|b| b == 0 || !case.hybrid && r.chance(30)).collect();
    let mut strategies: Vec<[u32; 6]> = (0..blocks)
        .map(|b| std::array::from_fn(|_| if fresh[b] { r.within(1, 3) } else if per_block && r.chance(20) { 2 } else { 0 }))
        .collect();
    if e {
        if blocks == 6 {
            f.w.put(u32::from(per_block), 1);
            f.w.put(u32::from(case.hybrid), 1);
        }
        f.w.put(snr_mode, 2);
        let transient = r.chance(20);
        for bit in [transient, short_on, true, model, fast, delta_on, skip_on, attenuate] {
            f.w.put(u32::from(bit), 1);
        }
        if mode > 1 {
            for b in 0..blocks {
                if b > 0 {
                    f.w.put(u32::from(fresh[b]), 1);
                }
                if fresh[b] {
                    f.w.put(u32::from(coupling[b]), 1);
                }
            }
        }
        let count = coupling.iter().filter(|&&c| c).count();
        if per_block {
            for b in 0..blocks {
                if coupling[b] {
                    f.w.put(strategies[b][5], 2);
                }
                (0..full).for_each(|c| f.w.put(strategies[b][c], 2));
            }
        } else {
            for c in (count > 0).then_some(5).into_iter().chain(0..full) {
                let row = if case.hybrid && r.chance(70) { 0 } else { r.within(0, 31) };
                f.w.put(row, 5);
                for (b, s) in strategies.iter_mut().enumerate() {
                    s[c] = u32::from(super::super::tables::FRAME_STRATEGY[row as usize][b]);
                }
            }
        }
        if lfe {
            lfe_new.iter().for_each(|&n| f.w.put(u32::from(n), 1));
        }
        if part.is_none() {
            if blocks != 6 {
                f.w.put(1, 1);
            }
            f.w.put(r.next(), 5 * full);
        }
        if case.hybrid {
            let once = |c: usize| strategies.iter().filter(|s| s[c] != 0).count() == 1;
            if count == 6 && once(5) {
                f.w.put(u32::from(r.chance(70)), 1);
            }
            for c in 0..full {
                if once(c) {
                    f.w.put(u32::from(r.chance(70)), 1);
                }
            }
            if lfe {
                f.w.put(u32::from(r.chance(70)), 1);
            }
        }
        if snr_mode == 0 {
            f.w.put(quality, 6);
            f.w.put(fine, 4);
        }
        if transient {
            (0..full).for_each(|_| f.w.put(1 << 18 | r.next() >> 14, 19));
        }
        if attenuate {
            (0..full).for_each(|_| f.w.put(32 | r.within(0, 31), 6));
        }
        if blocks > 1 {
            f.w.put(0, 1);
        }
    }

    let mut spx: Option<(usize, Vec<bool>, usize)> = None;
    let mut spx_code = 0;
    let mut extended = false;
    let mut structure = 0u32;
    let mut cpl = (0usize, 0usize, vec![false; 5], false);
    let mut cpl_structure = 0u32;
    let mut first_leak = true;
    let mut first = [true; 5];
    let mut first_spx = [true; 5];
    if e {
        structure = 1 << 8 | 1 << 10 | 1 << 12 | 1 << 14 | 1 << 16;
        cpl_structure = 1 << 8 | 1 << 10 | 1 << 11 | 0x1f << 13;
    }
    for b in 0..blocks {
        let on = coupling[b];
        if short_on {
            (0..full).for_each(|c| f.w.put(u32::from(if mixed && b == 0 && c < 2 { c == 0 } else { !case.long && r.chance(20) }), 1));
        }
        f.w.put(if case.dither { 31 } else { 0 }, full);
        for _ in 0..if mode == 0 { 2 } else { 1 } {
            metadata(&mut f.w, r, 8);
        }
        // Spektral utökning.
        if e {
            if b > 0 {
                f.w.put(u32::from(fresh[b]), 1);
            }
            if fresh[b] {
                let on = case.extension && r.chance(80);
                f.w.put(u32::from(on), 1);
                spx = None;
                if on {
                    let mut members: Vec<bool> = (0..full).map(|_| r.chance(70)).collect();
                    if mode == 1 {
                        members[0] = true;
                    } else {
                        members.iter().for_each(|&m| f.w.put(u32::from(m), 1));
                    }
                    let begin_code = r.within(1, 7);
                    let begin = if begin_code < 6 { begin_code + 2 } else { begin_code * 2 - 3 };
                    let copy = r.within(0, 3.min(begin - 1));
                    let (end_code, end) = loop {
                        let code = r.within(0, 7);
                        let end = if code < 3 { code + 5 } else { code * 2 + 3 };
                        if end > begin + 1 {
                            break (code, end);
                        }
                    };
                    f.w.put(copy, 2);
                    f.w.put(begin_code, 3);
                    f.w.put(end_code, 3);
                    let sent = r.chance(50) || b > 0 && !std::mem::replace(&mut extended, true);
                    extended = true;
                    // Sista bandet får inte vara för smalt: då blir det brus i det.
                    let sent = sent || structure >> (end - 1) & 1 == 0;
                    f.w.put(u32::from(sent), 1);
                    if sent {
                        for sub in begin + 1..end {
                            let joined = sub == end - 1 || r.chance(40);
                            f.w.put(u32::from(joined), 1);
                            structure = structure & !(1 << sub) | u32::from(joined) << sub;
                        }
                    }
                    let bands = 1 + (begin + 1..end).filter(|s| structure >> s & 1 == 0).count();
                    spx = Some((25 + 12 * begin as usize, members, bands));
                    spx_code = begin_code as usize;
                } else {
                    first_spx = [true; 5];
                }
            }
            if let Some((_, members, bands)) = &spx {
                for c in 0..full {
                    if !members[c] {
                        first_spx[c] = true;
                        continue;
                    }
                    let new = std::mem::take(&mut first_spx[c]) || {
                        let new = fresh[b] || r.chance(30);
                        f.w.put(u32::from(new), 1);
                        new
                    };
                    if new {
                        f.w.put(31, 5);
                        f.w.put(r.within(0, 3), 2);
                        for _ in 0..*bands {
                            f.w.put(r.within(3, 15), 4);
                            f.w.put(r.within(0, 3), 2);
                        }
                    }
                }
            }
        }
        // Koppling.
        if !e {
            f.w.put(u32::from(fresh[b]), 1);
            if fresh[b] {
                f.w.put(u32::from(on), 1);
            }
        }
        if fresh[b] && on {
            let fine = case.twin == Some(true);
            if e {
                f.w.put(u32::from(fine), 1);
            }
            let mut members = vec![true; full];
            if mode != 2 {
                for m in members.iter_mut().skip(2) {
                    *m = r.chance(60);
                }
            }
            if !(e && mode == 2) {
                members.iter().for_each(|&m| f.w.put(u32::from(m), 1));
            }
            // FFmpeg låter fasbitarna i en 2/0-del följa med till nästa del.
            let phase = mode == 2 && case.parts.is_empty() && case.twin.is_none() && r.chance(50);
            if mode == 2 && !fine {
                f.w.put(u32::from(phase), 1);
            }
            let end = match (&spx, spx_code) {
                (None, _) => None,
                (Some(_), 0..6) => Some(spx_code + 1),
                _ => Some(spx_code * 2 - 4),
            };
            let most = if case.twin.is_some() { 10 } else { 15 };
            let begin = r.within(0, end.map_or(most, |e| e as u32 - 1)) as usize;
            // Den förbättrade har fyra delband till längst ner.
            f.w.put(if !fine { begin as u32 } else if begin == 0 { 2 } else { begin as u32 + 2 }, 4);
            let end = end.unwrap_or_else(|| {
                let code = r.within((begin as u32).saturating_sub(2), 15);
                f.w.put(code, 4);
                code as usize + 3
            });
            // Börjar kopplingen mitt i ramen har FFmpeg kvar en äldre ram i stället för
            // standardens förval, så skicka banden då.
            let sent = !e || r.chance(50) || b > 0 && !coupling[0] || case.twin.is_some();
            if e {
                f.w.put(u32::from(sent), 1);
            }
            if sent {
                for sub in begin + 1..end {
                    // De nedersta delbanden slås aldrig ihop i den förbättrade.
                    let low = case.twin.is_some() && sub < 5;
                    let joined = r.chance(50) && !low;
                    if !(fine && low) {
                        f.w.put(u32::from(joined), 1);
                    }
                    cpl_structure = cpl_structure & !(1 << sub) | u32::from(joined) << sub;
                }
            }
            members.resize(5, false);
            cpl = (begin, end, members, phase);
        }
        if fresh[b] && !on {
            first = [true; 5];
            first_leak = true;
        }
        let bands = (cpl.0..cpl.1).filter(|&s| s == cpl.0 || cpl_structure >> s & 1 == 0).count();
        if on {
            let mut news = false;
            let mut leader = None;
            let fine = case.twin == Some(true);
            if fine {
                f.w.put(1, 1);
            }
            for c in 0..full {
                if !cpl.2[c] {
                    first[c] = true;
                    continue;
                }
                let is_first = std::mem::take(&mut first[c]);
                let new = is_first || fresh[b] || r.chance(30);
                if !(e && is_first) {
                    f.w.put(u32::from(new), 1);
                }
                let follower = *leader.get_or_insert(c) != c;
                if fine && follower && !is_first {
                    f.w.put(0, 1);
                }
                if new && case.twin.is_some() {
                    if !fine {
                        f.w.put(0, 2);
                    }
                    for _ in 0..bands {
                        let halvings = r.within(0, 7);
                        if fine { f.w.put(4 * halvings, 5) } else { f.w.put((2 + halvings) << 4, 8) }
                    }
                } else if new {
                    news = true;
                    f.w.put(r.within(0, 3), 2);
                    for _ in 0..bands {
                        f.w.put(r.within(0, 15), 4);
                        f.w.put(r.within(0, 15), 4);
                    }
                }
                if fine && follower {
                    (0..if is_first { 9 * (bands - 1) } else { 0 } + 1).for_each(|_| f.w.put(1, 1));
                }
            }
            if cpl.3 && news {
                (0..bands).for_each(|_| f.w.put(r.within(0, 1), 1));
            }
        }
        if mode == 2 {
            let new = fresh[b] || r.chance(30);
            if !(e && b == 0) {
                f.w.put(u32::from(new), 1);
            }
            if new {
                let bands = match (on, &spx) {
                    (true, _) => [2, 3, 3, 4][cpl.0.min(3)],
                    (false, Some(_)) if spx_code < 2 => 3,
                    _ => 4,
                };
                f.w.put(r.next(), bands);
            }
        }
        // Exponenter.
        let strategy = strategies[b];
        if !e {
            if on {
                f.w.put(strategy[5], 2);
            }
            (0..full).for_each(|c| f.w.put(strategy[c], 2));
            if lfe {
                f.w.put(u32::from(lfe_new[b]), 1);
            }
        }
        let mut ends = [0; 5];
        for c in 0..full {
            if strategy[c] != 0 {
                ends[c] = if on && cpl.2[c] {
                    37 + 12 * cpl.0
                } else if let Some((begin, ..)) = spx.as_ref().filter(|s| s.1[c]) {
                    *begin
                } else {
                    let code = r.within(0, 60);
                    f.w.put(code, 6);
                    (code as usize + 12) * 3 + 37
                };
            }
        }
        if on && strategy[5] != 0 {
            f.exponents(12 * (cpl.1 - cpl.0), strategy[5], true, r);
        }
        for c in 0..full {
            if strategy[c] != 0 {
                f.exponents(ends[c] - 1, strategy[c], false, r);
                f.w.put(r.within(0, 3), 2);
            }
        }
        if lfe && lfe_new[b] {
            f.exponents(6, 1, false, r);
        }
        // Bitfördelning.
        if model {
            let new = b == 0 || r.chance(30);
            f.w.put(u32::from(new), 1);
            if new {
                f.w.put(r.next(), 11);
            }
        }
        if snr_mode != 0 {
            let new = b == 0 || if e { b % 2 == 0 || fresh[b] } else { fresh[b] || r.chance(30) };
            if !(e && b == 0) {
                f.w.put(u32::from(new), 1);
            }
            if new {
                f.w.put(quality, 6);
                let codes = if snr_mode == 1 { 1 } else { usize::from(on) + full + usize::from(lfe) };
                (0..codes).for_each(|_| if e { f.w.put(fine, 4) } else { f.w.put(r.next(), 7) });
            }
        }
        if e {
            if fast {
                f.w.put(1, 1);
                (0..usize::from(on) + full + usize::from(lfe)).for_each(|_| f.w.put(r.next(), 3));
            }
            if part.is_none() {
                metadata(&mut f.w, r, 10);
            }
        }
        if on {
            let new = first_leak || fresh[b] || r.chance(30);
            if !(e && first_leak) {
                f.w.put(u32::from(new), 1);
            }
            first_leak = false;
            if new {
                f.w.put(r.next(), 6);
            }
        }
        if delta_on {
            f.delta(on, super::super::alloc::band_of(37 + 12 * cpl.0), b == 0 || fresh[b], r);
        }
        if skip_on {
            let on = r.chance(20);
            f.w.put(u32::from(on), 1);
            if on {
                let bytes = r.within(0, 9);
                f.w.put(bytes, 9);
                (0..bytes).for_each(|_| f.w.put(r.next(), 8));
            }
        }
        f.fill(b, r)?;
    }
    f.finish(case.rate)
}

fn mixing(w: &mut Writer, r: &mut Random, mode: u8, lfe: bool, independent: bool, blocks: usize) {
    let on = r.chance(50);
    w.put(u32::from(on), 1);
    if !on {
        return;
    }
    if mode > 2 {
        w.put(0, 2);
    }
    if mode & 1 == 1 && mode > 2 {
        w.put(r.next(), 6);
    }
    if mode & 4 != 0 {
        w.put(r.next(), 6);
    }
    if lfe {
        metadata(w, r, 5);
    }
    if !independent {
        return;
    }
    let programs = if mode == 0 { 2 } else { 1 };
    (0..programs + 1).for_each(|_| metadata(w, r, 6));
    let kind = r.within(0, 3);
    w.put(kind, 2);
    match kind {
        1 => w.put(r.next(), 5),
        2 => w.put(r.next(), 12),
        3 => {
            let size = r.within(0, 31);
            w.put(size, 5);
            (0..size + 2).for_each(|_| w.put(r.next(), 8));
        }
        _ => {}
    }
    if mode < 2 {
        (0..programs).for_each(|_| metadata(w, r, 14));
    }
    let config = r.chance(50);
    w.put(u32::from(config), 1);
    if config && blocks == 1 {
        w.put(r.next(), 5);
    } else if config {
        (0..blocks).for_each(|_| metadata(w, r, 5));
    }
}

fn information(w: &mut Writer, r: &mut Random, mode: u8) {
    let on = r.chance(50);
    w.put(u32::from(on), 1);
    if !on {
        return;
    }
    w.put(0, 5);
    if mode == 2 {
        w.put(0, 4);
    }
    if mode >= 6 {
        w.put(0, 2);
    }
    (0..if mode == 0 { 2 } else { 1 }).for_each(|_| metadata(w, r, 8));
    w.put(0, 1);
}

impl Frame {
    fn exponents(&mut self, count: usize, strategy: u32, coupling: bool, r: &mut Random) {
        let repeat = 1 << (strategy - 1);
        let mut value = r.within(2, 7) as i32;
        self.w.put(value as u32, 4);
        if coupling {
            value *= 2;
        }
        for _ in 0..count.div_ceil(3 * repeat) {
            let mut code = 0;
            for _ in 0..3 {
                let change = r.within(0, 4) as i32 - 2;
                let change = if (1..=20).contains(&(value + change)) { change } else { 0 };
                value += change;
                code = code * 5 + (change + 2) as u32;
            }
            self.w.put(code, 7);
        }
    }

    fn delta(&mut self, coupling: bool, first: usize, fresh: bool, r: &mut Random) {
        // När kopplingen börjar mitt i en ram utan besked tar FFmpeg ändringen från
        // en äldre ram, trots att standarden nollar den. Säg därför alltid till då.
        let on = r.chance(40) || coupling && fresh;
        self.w.put(u32::from(on), 1);
        if !on {
            return;
        }
        let count = usize::from(coupling) + self.full;
        let kinds: Vec<u32> = (0..count)
            .map(|i| {
                let slot = if coupling { (i + 5) % 6 } else { i };
                // Att ärva "ingen ändring" tolkar FFmpeg annorlunda än standarden.
                let kind = if fresh || !self.changed[slot] { r.within(1, 2) } else { r.within(0, 1) };
                let kind = if slot == 5 && first > 46 { 2 } else { kind };
                self.changed[slot] = kind != 2;
                kind
            })
            .collect();
        kinds.iter().for_each(|&k| self.w.put(k, 2));
        for (i, _) in kinds.iter().enumerate().filter(|(_, k)| **k == 1) {
            let segments = r.within(0, 4);
            self.w.put(segments, 3);
            let coupled = coupling && i == 0;
            // Banden får inte ta slut.
            let mut room = 49 - if coupled { first as u32 } else { 0 };
            for n in 0..=segments {
                let lead = coupled && n == 0;
                let skip = if lead { 0 } else { r.within(0, room.min(4)) };
                room -= skip;
                let length = r.within(0, room.min(3)).min(if lead { 46 - first as u32 } else { 15 });
                room -= length;
                // Band före kopplingen påverkar inget, så båda sätten ger samma ljud.
                let (skip, more) = if lead && self.absolute { (31, first as u32 - 31) } else { (skip, 0) };
                self.w.put(skip, 5);
                self.w.put(length + more, 4);
                self.w.put(r.within(0, 7), 3);
            }
        }
    }

    /// Slumpade värden för blocket, där de omöjliga rättas.
    fn fill(&mut self, block: usize, r: &mut Random) -> Option<()> {
        let start = self.w.bits.len();
        while self.w.bits.len() < start + 30_000 {
            self.w.put(r.next(), 32);
        }
        loop {
            let data = self.w.bytes();
            let mut header = Header::parse(&data).unwrap();
            if self.enhanced {
                // Storleken styr bara hur långt en senare tabell är; se E.1.3.2.27.
                header.size = data.len();
            }
            BAD.set(Some(Vec::new()));
            let end = probe(&header, &data, block);
            let bad = BAD.take().unwrap();
            if matches!(end, Err(Error::Damaged("ramen tog slut"))) {
                return None;
            }
            let end = end.unwrap_or_else(|e| panic!("block {block}: {e}"));
            if bad.is_empty() {
                self.w.bits.truncate(end);
                return (end < 32_000).then_some(());
            }
            bad.into_iter().for_each(|at| self.w.bits[at] = false);
        }
    }

    fn finish(mut self, rate: usize) -> Option<Vec<u8>> {
        let needed = self.w.bits.len() + 18;
        if self.enhanced {
            self.w.bits.resize(needed.div_ceil(16) * 16, false);
            let words = self.w.bits.len() as u32 / 16 - 1;
            (0..11).for_each(|i| self.w.bits[21 + i] = words >> (10 - i) & 1 == 1);
        } else {
            let mut data = self.w.bytes();
            let (code, size) = (0..38).find_map(|code| {
                data[4] = (rate as u8) << 6 | code;
                let h = Header::parse(&data).filter(|h| h.kind == Kind::Ac3)?;
                (h.size * 8 >= needed).then_some((code, h.size))
            })?;
            (0..6).for_each(|i| self.w.bits[34 + i] = code >> (5 - i) & 1 == 1);
            self.w.bits.resize(size * 8, false);
        }
        let mut data = self.w.bytes();
        seal(&mut data);
        Some(data)
    }
}
