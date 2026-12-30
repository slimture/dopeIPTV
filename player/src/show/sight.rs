//! Is the window visible? Computed from the system's reports about each surface, since `occlusionState`
//! on a Mac can say that a completely hidden window is visible. Without anything from Apple, so that
//! the rules can be tested everywhere.
//!
//! A surface is ready when the GPU has finished drawing it and its requested time has come. The rest is
//! then up to the display, and a visible window shows something new within a couple of refreshes. If
//! nothing happens for `GAP`, though a surface is ready, nothing of the window is visible. A slow
//! computer hands over the surface late and a slow GPU finishes drawing it late. Neither of them then
//! has any surface that is ready, so they cannot be taken for a hidden window.
//!
//! That a surface was never shown is not enough: that also happens when a newer one gets there first.
use std::collections::VecDeque;
use std::time::{Duration, Instant};

/// How long nothing new is shown in a visible window, though a surface is ready. It is two and a half
/// refreshes on a 10 Hz display, the slowest we count on, and fifteen on a 60 Hz one.
const GAP: Duration = Duration::from_millis(250);
/// A hidden window may still show something now and then. If it is hidden again this soon it was one stretch.
const BETWEEN: Duration = Duration::from_secs(1);
/// If the system has said nothing at all for this long we no longer wait for it. It is longer than
/// `GAP`, because on a busy computer the report itself can be late though the picture was shown in time.
const SILENT: Duration = Duration::from_secs(1);
/// How many surfaces and breaks we remember. The layer has three surfaces, but the reports about them
/// can be late.
const MOST: usize = 64;

struct Surface {
    id: u64,
    /// It is not to be shown before that.
    due: Instant,
    /// The GPU is done, and the surface may be shown.
    ready: Option<Instant>,
    /// The system has said that it is never shown, before we learned that the GPU was done.
    never: bool,
}

#[derive(Default)]
pub(crate) struct Sight {
    count: u64,
    out: VecDeque<Surface>,
    /// The first and the last surface that was ready but never shown, since something was last shown.
    dark: Option<(Instant, Instant)>,
    /// When something was last shown.
    last: Option<Instant>,
    /// When the system last said that something had been shown. Can be long after `last` on a busy computer.
    heard: Option<Instant>,
    /// When the window was not visible, from and to.
    gone: VecDeque<(Instant, Instant)>,
    /// How many pictures were not counted as dropped, because the window was hidden.
    pub(crate) spared: u64,
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
impl Sight {
    /// The window has been replaced. Reports about the surfaces in the previous one do not count.
    pub(super) fn forget(&mut self) {
        *self = Self { count: self.count, spared: self.spared, ..Self::default() };
    }

    /// A surface is handed over at `now`, to be shown at `due` at the earliest. Gives its number.
    pub(super) fn left(&mut self, due: Option<Instant>, now: Instant) -> u64 {
        self.count += 1;
        self.out.push_back(Surface { id: self.count, due: due.map_or(now, |due| due.max(now)), ready: None, never: false });
        if self.out.len() > MOST {
            self.out.pop_front();
        }
        self.count
    }

    /// The GPU finished the surface at `at`. Nothing when it failed: then there is nothing to show.
    pub(super) fn drawn(&mut self, id: u64, at: Option<Instant>) {
        let Some(place) = self.out.iter().position(|s| s.id == id) else { return };
        let surface = &mut self.out[place];
        surface.ready = at.map(|at| at.max(surface.due));
        if (at.is_none() || surface.never) && let Some(surface) = self.out.remove(place) {
            self.unseen(&surface);
        }
    }

    /// The system says when the surface was shown, or that it never was. True when it is the first
    /// one shown after the window has been hidden. The report came at `now`.
    pub(super) fn back(&mut self, id: u64, seen: Option<Instant>, now: Instant) -> bool {
        let Some(place) = self.out.iter().position(|s| s.id == id) else { return false };
        let Some(seen) = seen else {
            if self.out[place].ready.is_none() {
                self.out[place].never = true;
            } else if let Some(surface) = self.out.remove(place) {
                self.unseen(&surface);
            }
            return false;
        };
        let since = self.since().filter(|&since| seen.saturating_duration_since(since) >= GAP);
        if let Some(mut since) = since {
            since = self.joined(since);
            self.gone.push_back((since, seen));
            if self.gone.len() > MOST {
                self.gone.pop_front();
            }
        }
        self.out.remove(place);
        (self.last, self.heard) = (self.last.max(Some(seen)), Some(now));
        // The older ones never got to be shown because a newer one was.
        self.dark = self.dark.filter(|dark| dark.1 > seen).map(|(first, latest)| (if first > seen { first } else { latest }, latest));
        since.is_some()
    }

    fn unseen(&mut self, surface: &Surface) {
        if let Some(ready) = surface.ready.filter(|&ready| self.last.is_none_or(|last| ready > last)) {
            self.dark = Some(self.dark.map_or((ready, ready), |(first, latest)| (first.min(ready), latest.max(ready))));
        }
    }

    /// Since then something has been ready without anything being shown.
    fn since(&self) -> Option<Instant> {
        let out = self.out.iter().filter_map(|s| s.ready).map(|ready| self.last.map_or(ready, |last| ready.max(last)));
        out.chain(self.dark.map(|dark| dark.0)).min()
    }

    /// The end of the previous break, if the new one that began at `since` belongs to it.
    fn joined(&self, since: Instant) -> Instant {
        self.gone.back().map(|gone| gone.1).filter(|&to| since.saturating_duration_since(to) < BETWEEN).unwrap_or(since)
    }

    /// How long a surface has been ready without anything being shown.
    pub(super) fn quiet(&self, now: Instant) -> Duration {
        self.since().map_or(Duration::ZERO, |since| now.saturating_duration_since(since))
    }

    /// Was the window visible at `at`? Nothing when it cannot be told yet. Without reports from the system the
    /// answer is always yes.
    pub(crate) fn saw(&self, at: Instant, now: Instant) -> Option<bool> {
        if self.gone.iter().any(|&(from, to)| (from..=to).contains(&at)) {
            return Some(false);
        }
        // Right after a break the answer has to wait until it is clear whether it was over.
        let near = self.gone.back().is_some_and(|&(_, to)| at > to && at.saturating_duration_since(to) < BETWEEN && now.saturating_duration_since(to) < BETWEEN + GAP);
        let Some(since) = self.since().filter(|&since| since <= at || self.quiet(now) >= GAP && self.joined(since) <= at) else {
            return if near { None } else { Some(true) };
        };
        // What was never shown long ago says nothing about now, as after a pause.
        let out = self.out.iter().any(|s| s.ready.is_some_and(|ready| ready <= at));
        if !out && self.dark.is_some_and(|dark| at.saturating_duration_since(dark.1) > SILENT) {
            return Some(true);
        }
        // If the reports come late but all the time, we just wait for the next one.
        let told = self.dark.is_some_and(|dark| dark.0 <= at);
        let from = self.heard.filter(|_| !told).map_or(since, |heard| heard.max(since));
        (now.saturating_duration_since(from) >= SILENT).then_some(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::c::Undrawn;
    use std::sync::Mutex;

    fn ms(time: u64) -> Duration {
        Duration::from_millis(time)
    }

    /// Hands over a surface at `at`, which the GPU finishes at `drawn`.
    fn give(sight: &mut Sight, start: Instant, at: u64, drawn: u64) -> u64 {
        let id = sight.left(None, start + ms(at));
        sight.drawn(id, Some(start + ms(drawn)));
        id
    }

    #[test]
    fn utan_besked_syns_fonstret_alltid() {
        let (mut sight, start) = (Sight::default(), Instant::now());
        assert_eq!((sight.saw(start, start + ms(5000)), sight.quiet(start)), (Some(true), ms(0)));
        // The GPU is not done, however long it takes.
        let id = sight.left(None, start);
        assert_eq!(sight.saw(start + ms(3000), start + ms(9000)), Some(true));
        sight.drawn(id, None);
        assert_eq!(sight.saw(start + ms(3000), start + ms(9000)), Some(true), "det gick inte att rita");
        // And the requested time has not come.
        let id = sight.left(Some(start + ms(400)), start);
        sight.drawn(id, Some(start + ms(5)));
        assert_eq!((sight.saw(start + ms(399), start + ms(9000)), sight.saw(start + ms(401), start + ms(500))), (Some(true), None));
    }

    #[test]
    fn det_ar_bilden_pa_skarmen_som_avgor() {
        let (mut sight, start) = (Sight::default(), Instant::now());
        let at = |time| start + ms(time);
        let one = give(&mut sight, start, 0, 5);
        assert_eq!(sight.saw(at(100), at(200)), None, "går inte att säga än");
        assert_eq!(sight.saw(at(100), at(1005)), Some(false), "helt tyst");
        // The report came late because the computer was busy, but the picture was shown in time.
        assert!(!sight.back(one, Some(at(16)), at(1006)));
        assert_eq!(sight.saw(at(100), at(1006)), Some(true));
        // Just below the limit, and just above.
        let two = give(&mut sight, start, 1000, 1000);
        assert!(!sight.back(two, Some(at(1249)), at(1249)));
        let three = give(&mut sight, start, 2000, 2000);
        assert!(sight.back(three, Some(at(2250)), at(2250)));
        let saw = |time| sight.saw(at(time), at(2300));
        assert_eq!([1100, 1999, 2000, 2250, 2251].map(saw), [Some(true), Some(true), Some(false), Some(false), None]);
        // It was over, because no new break began.
        assert_eq!(sight.saw(at(2251), at(3500)), Some(true));
        let four = give(&mut sight, start, 3100, 3100);
        assert_eq!((sight.saw(at(2251), at(4000)), sight.saw(at(2251), at(4100))), (None, Some(false)), "eller inte");
        assert!(sight.back(four, Some(at(4200)), at(4200)));
        assert_eq!((sight.saw(at(2251), at(4200)), sight.saw(at(1999), at(4200))), (Some(false), Some(true)));
    }

    #[test]
    fn en_yta_som_aldrig_syntes_kan_ha_blivit_omkord() {
        let (mut sight, start) = (Sight::default(), Instant::now());
        let at = |time| start + ms(time);
        let [one, two] = [0, 4].map(|time| give(&mut sight, start, time, time + 2));
        // In both orders.
        assert!(!sight.back(one, None, at(16)) && !sight.back(two, Some(at(16)), at(16)));
        assert_eq!((sight.quiet(at(900)), sight.saw(at(900), at(3000))), (ms(0), Some(true)));
        let [one, two] = [1000, 1004].map(|time| give(&mut sight, start, time, time + 2));
        assert!(!sight.back(two, Some(at(1016)), at(1016)) && !sight.back(one, None, at(1016)));
        assert_eq!((sight.quiet(at(1900)), sight.saw(at(1900), at(3000))), (ms(0), Some(true)));
        // If none of them is shown it is something else, also when the report comes before the GPU's.
        for time in (2000..3500).step_by(20) {
            let id = sight.left(None, at(time));
            assert!(!sight.back(id, None, at(time)));
            sight.drawn(id, Some(at(time + 1)));
        }
        assert_eq!(sight.saw(at(3000), at(3500)), Some(false));
        // But it says nothing about much later, after a pause.
        assert_eq!(sight.saw(at(9000), at(9100)), Some(true));
        let id = give(&mut sight, start, 9100, 9101);
        assert!(sight.back(id, Some(at(9110)), at(9110)));
        assert_eq!((sight.saw(at(9120), at(10_400)), sight.quiet(at(9900))), (Some(true), ms(0)));
    }

    #[test]
    fn minnet_vaxer_inte_och_ett_nytt_fonster_borjar_om() {
        let (mut sight, start) = (Sight::default(), Instant::now());
        for n in 0..1000 {
            give(&mut sight, start, n * 20, n * 20 + 1);
        }
        assert!(sight.out.len() <= MOST && sight.saw(start + ms(19_500), start + ms(21_000)) == Some(false));
        let old = give(&mut sight, start, 20_000, 20_001);
        sight.forget();
        assert_eq!(sight.saw(start + ms(20_100), start + ms(30_000)), Some(true));
        assert!(!sight.back(old, Some(start + ms(30_000)), start + ms(30_000)));
        assert!(give(&mut sight, start, 30_000, 30_000) > old, "numren används aldrig om");
    }

    /// The display during one part of the film.
    #[derive(Clone)]
    enum Window {
        /// Refreshes this often, in ms, and shows one surface at a time.
        Seen(u64),
        /// Hidden: surfaces are taken care of only at these times, counted from the start of the part.
        Gone(Vec<u64>),
    }

    /// This many times in two seconds, with the longest break being this long, as in the playback log.
    fn logged(longest: u64, count: u64) -> Window {
        let rest = (2000 - longest.min(1999)) / count;
        Window::Gone((0..count).map(|n| longest + n * rest).collect())
    }

    struct Machine {
        /// How many ms a picture takes for the computer, and for the GPU.
        work: u64,
        card: u64,
        /// How late the reports from the system come.
        slow: u64,
    }

    const FAST: Machine = Machine { work: 1, card: 2, slow: 0 };

    /// 50 pictures per second through the same rules as in the display, one ms at a time. Gives how many
    /// count as dropped in each part, without the reports and with them.
    fn play(machine: &Machine, parts: &[(Window, u64)]) -> Vec<[u64; 2]> {
        let start = Instant::now();
        let sight = Mutex::new(Sight::default());
        let mut all = [Undrawn::default(), Undrawn::default()];
        let (mut counts, mut from) = (Vec::new(), 0);
        let total = parts.iter().map(|p| p.1).sum::<u64>() + 4500;
        // The surfaces handed over: number, when the GPU is done, and when they may be shown.
        let (mut out, mut news) = (VecDeque::<(u64, u64, u64)>::new(), Vec::<(u64, u64, Option<u64>, Option<u64>)>::new());
        let (mut waiting, mut busy, mut card, mut left, mut hangs, mut rest) = (None, 0, 0, 0, None, 0);
        for (window, time) in parts.iter().chain([&(Window::Seen(8), 4500)]) {
            let mut count = [0; 2];
            for t in from..from + time {
                let now = start + ms(t);
                if t % 20 == 0 && t < total - 3000 { // At the end, what is waiting for an answer gets its own.
                    all.iter_mut().for_each(|u| u.replaced(now));
                    waiting = Some(t);
                }
                // The display.
                let ready = out.iter().take_while(|s| s.1.max(s.2) <= t).count();
                let taken = match window {
                    Window::Seen(every) => ready.min(usize::from(t % every == 0)),
                    Window::Gone(times) => if times.contains(&(t - from)) { ready } else { 0 },
                };
                for n in 0..taken {
                    let (id, ..) = out.pop_front().unwrap();
                    news.push((t + machine.slow, id, None, (n + 1 == taken).then_some(t)));
                }
                news.sort_by_key(|n| n.0);
                while news.first().is_some_and(|n| n.0 <= t) {
                    let (_, id, drawn, seen) = news.remove(0);
                    let mut sight = sight.lock().unwrap();
                    match drawn {
                        Some(at) => sight.drawn(id, Some(start + ms(at))),
                        None => _ = sight.back(id, seen.map(|at| start + ms(at)), now),
                    }
                }
                // The thread that draws, with the layer giving at most three surfaces.
                let free = out.len() < 3;
                let answer = match hangs {
                    Some(since) if !free && t - since < 1000 => None,
                    Some(_) => {
                        hangs = None;
                        if !free {
                            all.iter_mut().for_each(|u| u.refused(true, now));
                            rest = t + 50;
                        }
                        Some(free)
                    }
                    None => Some(free),
                };
                if let (Some(free), Some(due), true) = (answer, waiting, t >= busy && t >= rest) {
                    if free {
                        all.iter_mut().for_each(|u| u.drawing(now));
                        (busy, left, waiting) = (t + machine.work, t + machine.work, None);
                        card = card.max(busy) + machine.card;
                        let id = sight.lock().unwrap().left(Some(start + ms(due + 25)), start + ms(left));
                        out.push_back((id, card, due + 25));
                        news.push((card + machine.slow, id, Some(card), None));
                    } else if t >= left + 100 {
                        all.iter_mut().for_each(|u| {
                            u.drawing(now);
                            u.refused(false, now);
                        });
                        hangs = Some(t);
                    }
                }
                count[0] += all[0].seen(None, now);
                count[1] += all[1].seen(Some(&sight), now);
            }
            counts.push(count);
            from += time;
        }
        counts
    }

    fn sum(counts: &[[u64; 2]]) -> [u64; 2] {
        counts.iter().fold([0; 2], |all, one| [all[0] + one[0], all[1] + one[1]])
    }

    #[test]
    fn det_gomda_fonstret_i_spelloggen_tappar_nastan_inget() {
        for (longest, count) in [(325, 49), (1808, 2), (1467, 4), (996, 11), (1004, 4), (1999, 1)] {
            let parts: Vec<_> = [(Window::Seen(8), 2000)].into_iter().chain((0..5).map(|_| (logged(longest, count), 2000))).collect();
            let [before, after] = sum(&play(&FAST, &parts));
            println!("glapp {longest} ms, {count} på två sekunder: {before} tappade förut, {after} nu, av 500");
            assert!(after * 4 <= before, "{longest}/{count}: {before} blev {after}");
        }
    }

    #[test]
    fn riktiga_tapp_raknas_precis_som_forut() {
        let machines = [
            ("allt hinner", FAST), ("sen dator", Machine { work: 27, ..FAST }), ("mycket sen dator", Machine { work: 90, ..FAST }), ("långsamt kort", Machine { card: 30, ..FAST }),
            ("mycket långsamt kort", Machine { card: 95, ..FAST }), ("kort som tar en halv sekund", Machine { card: 500, ..FAST }), ("sena besked", Machine { work: 27, slow: 300, ..FAST }),
            ("sena besked och långsamt kort", Machine { card: 45, slow: 700, ..FAST }),
        ];
        for (name, machine) in machines {
            for every in [8, 16, 41, 100] {
                let [before, after] = sum(&play(&machine, &[(Window::Seen(every), 6000)]));
                println!("{name}, byte var {every} ms: {before} och {after} av 300");
                assert_eq!(before, after, "{name}, {every}");
                assert!(machine.work + machine.card < 20 || before > 20, "{name}, {every}: provet säger inget");
            }
        }
    }

    #[test]
    fn gomt_synligt_och_gomt_igen() {
        let slow = Machine { work: 45, ..FAST };
        for (name, machine) in [("snabb", FAST), ("sen", slow)] {
            let gone = |time| (Window::Gone(vec![700, 1900, 2500]), time);
            let seen = |time| (Window::Seen(8), time);
            let all = play(&machine, &[seen(3000), gone(3000), seen(3000), gone(3000), seen(3000)]);
            let shown: u64 = [0, 2, 4].map(|n| all[n][1]).iter().sum();
            let alone = play(&machine, &[seen(9000)])[0][1];
            println!("{name}: {all:?}, och {alone} när det syns hela tiden");
            let hidden = [1, 3].map(|n| all[n][1]).iter().sum::<u64>();
            assert!(hidden <= 8, "{name}: {hidden} i det gömda");
            // What is counted while it is visible is as many as if it had never been hidden.
            assert!(shown.abs_diff(alone) <= 6, "{name}: {shown} mot {alone}");
            assert!(name != "snabb" || shown + hidden == 0 && all[1][0] + all[3][0] > 0, "{all:?}");
        }
    }
}
