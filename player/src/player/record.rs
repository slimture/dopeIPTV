//! Inspelning av det som spelas, från samma förbindelse.
use super::{HIDDEN, MOST, Player, SECOND, Source, State, Timed, pulse::Event};
use crate::demux::Packet;
use crate::record::{Done, Fail, Goal, Options, Phase, Recording, Status, Tap, start_with};
use std::collections::VecDeque;
use std::sync::Arc;
use std::time::Instant;

impl State {
    /// Säger något till inspelningen, om det finns en. Den släpps när den är slut.
    pub(super) fn tapped(&mut self, tell: impl FnOnce(&Tap) -> bool) {
        if self.tap.as_ref().is_some_and(|tap| !tell(tap)) {
            self.untap(None);
        }
    }

    pub(super) fn untap(&mut self, error: Option<Fail>) {
        if let (Some(tap), Some(error)) = (self.tap.take(), error) {
            tap.fail(error);
        }
    }

    /// En sändning väntar inte. Den som spelar in måste läsa också under en paus.
    pub(super) fn must_record(&self) -> bool {
        self.tap.is_some() && self.live
    }

    /// Ryms inte mer hos spelaren? Då får det som kommer bara gå till filen, tills
    /// det mesta av förrådet är spelat.
    pub(super) fn passes_by(&mut self) -> bool {
        let bytes = self.queued();
        self.passing = self.must_record() && if self.passing { self.full() } else { bytes > MOST };
        self.passing
    }

    /// Det som är läst men inte spelat, så att inspelningen börjar där tittaren är.
    fn catch_up(&self, tap: &Tap) {
        tap.tracks(&self.tracks);
        let mut all: Vec<(i64, bool, &Packet)> = Vec::new();
        // Ljudet avkodas före bilden. Bilderna vars ljud redan är taget ur kön är för tidiga.
        let front = |queue: &VecDeque<Timed<Packet>>| queue.iter().filter_map(|p| p.time).find(|&t| t != HIDDEN as i64);
        let taken = self.fronts[1].filter(|_| self.has_audio).map(|t| t + 1);
        let sound = front(&self.audio).or(taken).zip(front(&self.video)).filter(|(a, v)| a - v < 3 * SECOND).map(|(a, _)| a);
        for queue in [&self.video, &self.audio] {
            let known = queue.iter().filter_map(|p| p.time).filter(|&t| t != HIDDEN as i64);
            let mut time = known.min().unwrap_or(0);
            for packet in queue {
                // Bilderna ska ligga kvar i den ordning de avkodas.
                time = packet.time.filter(|&t| t != HIDDEN as i64).map_or(time, |t| t.max(time));
                if sound.is_none_or(|sound| time >= sound) {
                    all.push((time, packet.fresh, &packet.item));
                }
            }
        }
        if let Some(from) = all.iter().map(|a| a.0).min() {
            let spare = self.spare.iter().filter_map(|(_, p)| Some((p.time?, p.fresh, &p.item)));
            all.extend(spare.chain(self.texts.read()).filter(|p| p.0 >= from));
        }
        all.sort_by_key(|a| a.0);
        let picture = self.video.front().map(|p| p.item.track);
        for (time, fresh, packet) in all {
            // Ett avbrott syns på alla spår, men ska bara sägas en gång.
            if fresh && picture.is_none_or(|p| p == packet.track) {
                tap.hole();
            }
            if !tap.is_placed() && packet.pts.is_some() {
                tap.landed(Some(time));
            }
            tap.packet(packet.clone());
        }
    }
}

impl Player {
    /// Sparar det som spelas i en ny fil, utan en förbindelse till. Börjar på första
    /// nyckelbilden efter den som syns. Sparas sändningen i minnet börjar det i stället
    /// strax före bilden, och då stör varken paus eller spolning. Slutar vid nästa
    /// `change`, och bara en i taget.
    pub fn record(&self, path: &str) -> Result<(), String> {
        self.record_from(path, None)
    }

    /// Som `record`, men från en tid i `window` när sändningen sparas i minnet. Det som
    /// inte finns kvar är inte med.
    pub fn record_from(&self, path: &str, from: Option<f64>) -> Result<(), String> {
        self.record_as(Goal::File(path.into()), Options::default(), from).map_err(|e| e.text)
    }

    /// Som `record_from`, i vilken form som helst och till vem som helst.
    pub fn record_as(&self, goal: Goal, options: Options, from: Option<f64>) -> Result<(), Fail> {
        let mut recording = self.recording.lock().unwrap_or_else(|e| e.into_inner());
        if recording.as_ref().is_some_and(|r| !r.is_over()) {
            return Err("det spelas redan in".into());
        }
        let state = self.shared.lock();
        if state.vault.is_sealed() {
            return Err(Fail::new(crate::net::Cause::Key, super::sealed::SEALED));
        }
        if state.started.is_none() || state.gave_up || state.read && state.video.is_empty() && state.audio.is_empty() {
            return Err("det finns inget att spela in".into());
        }
        if state.kept && state.tracks.is_empty() {
            return Err("strömmen har inte kommit i gång än".into()); // Först då syns om den sparas.
        }
        let now = state.clock.now(Instant::now()).map(|t| t as i64);
        let from = from.map(|f| (f * SECOND as f64) as i64).or(now);
        let kept = state.tail.as_ref().and_then(|tail| tail.follow(from));
        let net = state.net;
        drop(state); // Disken kan vara långsam, och det som spelas ska inte vänta på den.
        if let Some((feed, trouble)) = kept {
            let keys = self.shared.keys.lock().unwrap_or_else(|e| e.into_inner()).own_only();
            let new = start_with(vec![Source::Net(Box::new(feed))], goal, keys, options, Some(trouble), Some(self.told()))?;
            *recording = Some(new);
            return Ok(());
        }
        let (new, tap) = Recording::new(goal, options, false, net, Some(self.told()))?;
        // Den förra skriver i loggen, så den får inte tas bort medan vi håller i den.
        *recording = Some(new);
        let mut state = self.shared.lock();
        state.catch_up(&tap);
        // Är allt redan läst blir det inget mer.
        state.tap = (!state.read && !state.gave_up).then_some(tap);
        drop(state);
        self.shared.changed.notify_all();
        Ok(())
    }

    /// Skriver i loggen när en inspelning är klar.
    pub(crate) fn told(&self) -> Done {
        let shared = Arc::downgrade(&self.shared);
        Box::new(move |status| {
            if let Some(shared) = shared.upgrade() {
                let event = Event::Recorded { bytes: status.bytes, seconds: status.seconds, error: status.error.clone() };
                shared.lock().journal.add(event, Instant::now());
            }
        })
    }

    /// Det som är läst skrivs klart, och `recording` säger när.
    pub fn stop_recording(&self) {
        self.recording.lock().unwrap_or_else(|e| e.into_inner()).iter().for_each(Recording::stop);
        self.shared.lock().tap = None;
    }

    /// Någon annan tar hand om den, för att spelaren ska bort.
    pub(crate) fn take_recording(&self) -> Option<Recording> {
        self.recording.lock().unwrap_or_else(|e| e.into_inner()).take()
    }

    /// Hur det går, eller hur det gick.
    pub fn recording(&self) -> Option<Status> {
        self.recording.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(Recording::status)
    }

    /// Så många bytes är inspelade, om det spelas in just nu.
    pub fn recorded(&self) -> Option<u64> {
        self.recording().filter(|r| !matches!(r.phase, Phase::Done | Phase::Failed)).map(|r| r.bytes)
    }
}
