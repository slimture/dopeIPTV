//! Dold textning som ligger i bilden. Den plockas ur här, innan någon avkodar, och
//! läggs i den ordning bilderna visas. Sedan är den en undertext som alla andra.
use crate::demux::{Codec, Packet, PageKind, TextPage, Track, captions::Carrier};
use crate::net::Listed;
use crate::text::captions::Finder;
use super::{Format, SECOND};
use std::collections::VecDeque;

/// Så många bilder kan som mest ligga före en som ska visas tidigare.
const DEEPEST: usize = 16;
/// Så många bilder räcker för att veta hur djupt det är i den här strömmen.
const SURE: u32 = 120;
/// Så långt kan två bilder ligga från varandra utan att det är en ny klocka.
const JUMP: i64 = 5 * SECOND;

struct Held {
    time: i64,
    packet: Packet,
}

#[derive(Default)]
pub(super) struct Captions {
    /// Det som finns. Ett nummer betyder alltid samma, så det läggs bara till sist.
    services: Vec<(TextPage, Option<String>)>,
    finder: Finder,
    /// Bildens format, och var textningen ligger i det.
    carrier: Option<(Codec, std::sync::Arc<[u8]>, Option<Carrier>)>,
    /// Bilder som väntar på dem som ska visas före, i tidsordning.
    held: VecDeque<Held>,
    /// Tiderna för de senaste bilderna, som de kom.
    recent: VecDeque<i64>,
    seen: u32,
    deepest: usize,
    /// Säger strömmen när bilden ska avkodas? Och har det visat sig vara fel?
    told: bool,
    wrong: bool,
    /// Så långt är utlämnat.
    given: Option<i64>,
    lost: bool,
    /// Har det någonsin kommit något?
    any: bool,
}

impl Captions {
    /// Spåret som alla ligger i, om det finns några.
    pub fn track(&self, id: u32) -> Option<Track> {
        let pages = self.services.iter().map(|s| s.0.clone()).collect();
        (!self.services.is_empty()).then(|| Track { pages, ..Track::new(id, Codec::Cea608) })
    }

    /// Namnet i listan, för sidan med det numret.
    pub fn name(&self, page: usize) -> Option<String> {
        self.services.get(page).map(|(page, name)| name.clone().unwrap_or_else(|| match page.kind {
            PageKind::Caption { digital: true, number } => format!("Service {number}"),
            PageKind::Caption { number, .. } => format!("CC{number}"),
            _ => String::new(),
        }))
    }

    /// Sändningen berättar vad som finns. Sant när något är nytt.
    pub fn describe(&mut self, pages: &[TextPage]) -> bool {
        pages.iter().fold(false, |new, page| new | self.add(page.clone(), None))
    }

    /// Det som står i spellistan.
    pub fn list(&mut self, listed: &[Listed]) -> bool {
        listed.iter().fold(false, |new, l| {
            let Some(number) = l.caption else { return new };
            let kind = PageKind::Caption { digital: l.codec == Codec::Cea708, number };
            let page = TextPage { language: l.info.language.clone(), hearing_impaired: true, kind };
            new | self.add(page, Some(l.info.name.clone()).filter(|n| !n.is_empty()))
        })
    }

    fn add(&mut self, page: TextPage, name: Option<String>) -> bool {
        if let Some((old, called)) = self.services.iter_mut().find(|s| s.0.kind == page.kind) {
            let better = page.language.is_some() && page.language != old.language || name.is_some() && name != *called;
            old.language = page.language.or(old.language.take());
            *called = name.or(called.take());
            return better;
        }
        self.services.push((page, name));
        true
    }

    /// Någon har spolat, eller det som kommer nu hör inte ihop med det förra.
    pub fn seek(&mut self) {
        self.held.clear();
        self.recent.clear();
        self.finder.lost();
        (self.given, self.lost) = (None, true);
    }

    /// En bild så som den låg i strömmen. Ger det som nu går att lämna vidare, och om
    /// det har dykt upp en textning som inte var känd.
    pub fn push(&mut self, format: &Format, packet: &Packet, time: Option<i64>, fresh: bool) -> (Vec<(i64, Packet)>, bool) {
        if self.carrier.as_ref().is_none_or(|c| c.0 != format.0 || !std::sync::Arc::ptr_eq(&c.1, &format.1) && c.1 != format.1) {
            self.carrier = Some((format.0, format.1.clone(), Carrier::new(format.0, &format.1)));
        }
        let Some(carrier) = self.carrier.as_ref().and_then(|c| c.2) else { return Default::default() };
        let data = carrier.read(&packet.data);
        let mut out = Vec::new();
        let Some(time) = time else {
            // Andra halvan av en bild har ofta ingen egen tid.
            if let Some(last) = self.recent.back().filter(|_| !data.is_empty()) {
                let at = self.held.iter().rposition(|h| h.time == *last);
                match at {
                    Some(at) => self.held[at].packet.data.extend(data),
                    None => out.push((self.given.unwrap_or(*last).max(*last), Packet { data, ..Packet::default() })),
                }
            }
            return self.told_of(out);
        };
        let far = self.recent.back().is_some_and(|last| (time - last).abs() > JUMP);
        if fresh || far || packet.discontinuity || packet.torn {
            self.lost = true;
        }
        if fresh || far {
            self.release(i64::MAX, 0, &mut out);
            self.recent.clear();
            self.given = None;
        }
        self.told |= packet.ahead.is_some_and(|a| a > 0);
        // Går tiden bakåt förbi det som är utlämnat var löftet om ordningen fel.
        self.wrong |= self.given.is_some_and(|given| time < given);
        self.deepest = self.deepest.max(self.recent.iter().filter(|t| **t > time).count());
        self.recent.push_back(time);
        if self.recent.len() > DEEPEST + 1 {
            self.recent.pop_front();
        }
        self.seen = self.seen.saturating_add(1);
        self.any |= !data.is_empty();
        if !self.any {
            return Default::default();
        }
        let at = self.held.partition_point(|h| h.time <= time);
        let packet = Packet { data, discontinuity: std::mem::take(&mut self.lost), ahead: packet.ahead, ..Packet::default() };
        let decoded = time - packet.ahead.unwrap_or(0) as i64;
        self.held.insert(at, Held { time, packet });
        if self.told && !self.wrong {
            // Allt som kommer sedan avkodas senare än nu, och visas aldrig före det.
            self.release(decoded, 0, &mut out);
        }
        let depth = if self.seen < SURE { DEEPEST } else { (self.deepest + 1).min(DEEPEST) };
        self.release(i64::MAX, depth, &mut out);
        self.told_of(out)
    }

    /// Lämnar ut det som ska visas till och med `until`, men behåller så många.
    fn release(&mut self, until: i64, keep: usize, out: &mut Vec<(i64, Packet)>) {
        while self.held.len() > keep && self.held.front().is_some_and(|h| h.time <= until) {
            let Some(Held { time, packet }) = self.held.pop_front() else { break };
            self.given = self.given.max(Some(time));
            // En bild utan textning säger inget, om den inte också säger att något saknas.
            if !packet.data.is_empty() {
                out.push((time, packet));
            } else if packet.discontinuity {
                match self.held.front_mut() {
                    Some(next) => next.packet.discontinuity = true,
                    None => self.lost = true,
                }
            }
        }
    }

    fn told_of(&mut self, out: Vec<(i64, Packet)>) -> (Vec<(i64, Packet)>, bool) {
        let mut new = false;
        for (_, packet) in &out {
            if packet.discontinuity {
                self.finder.lost();
            }
            for kind in self.finder.look(&packet.data) {
                // Den hör ihop med en som är beskriven, och är då på samma språk.
                let PageKind::Caption { digital, number } = kind else { continue };
                let same = PageKind::Caption { digital: !digital, number: 1 };
                let language = self.services.iter().find(|s| number == 1 && s.0.kind == same).and_then(|s| s.0.language.clone());
                new |= self.add(TextPage { language, hearing_impaired: true, kind }, None);
            }
        }
        (out, new)
    }

    /// Allt är läst.
    pub fn finish(&mut self) -> (Vec<(i64, Packet)>, bool) {
        let mut out = Vec::new();
        self.release(i64::MAX, 0, &mut out);
        self.told_of(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// En bild i MPEG-2 med ett par tecken på rad 21.
    fn picture(mark: u8) -> Vec<u8> {
        let mut data = vec![0, 0, 1, 0, 0, 0, 0, 0, 1, 0xb2];
        data.extend(b"GA94\x03\x41\xff");
        data.extend([0xfc, mark, mark, 0xff, 0, 0, 1, 1, 7, 7]);
        data
    }

    fn run(order: &[(i64, Option<u64>)]) -> (Vec<i64>, usize) {
        let format: Format = (Codec::Mpeg2Video, [].into(), None);
        let (mut captions, mut all, mut most) = (Captions::default(), Vec::new(), 0);
        for (time, ahead) in order {
            let packet = Packet { data: picture(0x20), ahead: ahead.map(|a| a * 3600), ..Packet::default() };
            all.extend(captions.push(&format, &packet, Some(time * 3600), false).0);
            most = most.max(captions.held.len());
        }
        all.extend(captions.finish().0);
        (all.iter().map(|p| p.0 / 3600).collect(), most)
    }

    #[test]
    fn i_den_ordning_bilderna_visas() {
        // I P B B P B B, och hur långt före varje ska avkodas.
        let group = |n: i64| [(3 * n + 3, Some(3)), (3 * n + 1, None), (3 * n + 2, None)];
        let told: Vec<_> = (0..100).flat_map(group).collect();
        let right: Vec<i64> = (1..=300).collect();
        let (got, most) = run(&told);
        assert!(got == right && most <= 2, "{most}");
        // Utan tiderna för avkodningen räknas bilderna i stället.
        let silent: Vec<_> = told.iter().map(|p| (p.0, None)).collect();
        assert_eq!(run(&silent), (right.clone(), DEEPEST));
        // Lögn: allt sägs avkodas när det visas, utom en bild. Då blir det fel en gång.
        let mut lie = silent.clone();
        lie[0].1 = Some(1);
        let got = run(&lie).0;
        assert!(got.len() == 300 && got[6..] == right[6..], "{got:?}");
    }

    #[test]
    fn en_ny_klocka_blandas_inte_med_den_gamla() {
        let old = (0..50).map(|n| (n + 1_000_000, None));
        let new = (0..50).map(|n| (n, None));
        let right: Vec<i64> = old.clone().chain(new.clone()).map(|p| p.0).collect();
        assert_eq!(run(&old.chain(new).collect::<Vec<_>>()).0, right);
    }

    #[test]
    fn beskrivningen_och_det_som_hittas_blir_samma_spar() {
        let page = |language: Option<&str>, digital, number| TextPage {
            language: language.map(Into::into), hearing_impaired: true, kind: PageKind::Caption { digital, number },
        };
        let mut captions = Captions::default();
        assert!(captions.track(9).is_none());
        assert!(captions.describe(&[page(Some("eng"), true, 1)]) && !captions.describe(&[page(Some("eng"), true, 1)]));
        let format: Format = (Codec::Mpeg2Video, [].into(), None);
        let mut time = 0;
        // Rullande text med två rader i CC1, med udda paritet.
        let send = |captions: &mut Captions, time: &mut i64, a: u8, b: u8| {
            let mut data = picture(0);
            (data[18], data[19]) = (a, b);
            *time += 3600;
            captions.push(&format, &Packet { data, ahead: Some(1), ..Packet::default() }, Some(*time), false).1
        };
        assert!(!send(&mut captions, &mut time, 0x94, 0x25));
        send(&mut captions, &mut time, 0xc1, 0xc2);
        assert!(captions.finish().1 || captions.services.len() == 2);
        assert_eq!(captions.track(9).unwrap().pages, [page(Some("eng"), true, 1), page(Some("eng"), false, 1)]);
        assert_eq!((captions.name(0).unwrap(), captions.name(1).unwrap()), ("Service 1".into(), "CC1".into()));
        assert!(captions.describe(&[page(Some("spa"), false, 3)]) && captions.name(2).unwrap() == "CC3");
    }
}
