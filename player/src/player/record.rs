//! Recording of what is playing, from the same connection.
use super::{HIDDEN, MOST, Player, SECOND, Source, State, Timed, pulse::Event};
use crate::demux::Packet;
use crate::record::{Done, Fail, Goal, Options, Phase, Recording, Status, Tap, start_with};
use std::collections::VecDeque;
use std::sync::Arc;
use std::time::Instant;

impl State {
    /// Tells the recording something, if there is one. It is dropped when it is over.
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

    /// A live stream does not wait. Whoever records must read also during a pause.
    pub(super) fn must_record(&self) -> bool {
        self.tap.is_some() && self.live
    }

    /// Does no more fit in the player? Then what comes may only go to the file, until most of the buffer
    /// has been played.
    pub(super) fn passes_by(&mut self) -> bool {
        let bytes = self.queued();
        self.passing = self.must_record() && if self.passing { self.full() } else { bytes > MOST };
        self.passing
    }

    /// What has been read but not played, so that the recording starts where the viewer is.
    fn catch_up(&self, tap: &Tap) {
        tap.tracks(&self.tracks);
        let mut all: Vec<(i64, bool, &Packet)> = Vec::new();
        // The sound is decoded before the picture. The pictures whose sound has already been taken from the
        // queue are too early.
        let front = |queue: &VecDeque<Timed<Packet>>| queue.iter().filter_map(|p| p.time).find(|&t| t != HIDDEN as i64);
        let taken = self.fronts[1].filter(|_| self.has_audio).map(|t| t + 1);
        let sound = front(&self.audio).or(taken).zip(front(&self.video)).filter(|(a, v)| a - v < 3 * SECOND).map(|(a, _)| a);
        for queue in [&self.video, &self.audio] {
            let known = queue.iter().filter_map(|p| p.time).filter(|&t| t != HIDDEN as i64);
            let mut time = known.min().unwrap_or(0);
            for packet in queue {
                // The pictures must stay in the order they are decoded.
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
            // An interruption shows on all tracks, but should only be reported once.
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
    /// Saves what is playing in a new file, without another connection. Starts at the first key frame
    /// after the one that is visible. If the live stream is saved in memory it starts just before the
    /// picture instead, and then neither pause nor seeking disturbs it. Stops at the next `change`, and
    /// only one at a time.
    pub fn record(&self, path: &str) -> Result<(), String> {
        self.record_from(path, None)
    }

    /// Like `record`, but from a time in `window` when the live stream is saved in memory. What is no
    /// longer there is not included.
    pub fn record_from(&self, path: &str, from: Option<f64>) -> Result<(), String> {
        self.record_as(Goal::File(path.into()), Options::default(), from).map_err(|e| e.text)
    }

    /// Like `record_from`, in any form and to anyone.
    pub fn record_as(&self, goal: Goal, options: Options, from: Option<f64>) -> Result<(), Fail> {
        let mut recording = self.recording.lock().unwrap_or_else(|e| e.into_inner());
        if recording.as_ref().is_some_and(|r| !r.is_over()) {
            return Err("a recording is already in progress".into());
        }
        let state = self.shared.lock();
        if state.vault.is_sealed() {
            return Err(Fail::new(crate::net::Cause::Key, super::sealed::SEALED));
        }
        if state.started.is_none() || state.gave_up || state.read && state.video.is_empty() && state.audio.is_empty() {
            return Err("there is nothing to record".into());
        }
        if state.kept && state.tracks.is_empty() {
            return Err("the stream has not started yet".into()); // Only then does it show whether it is saved.
        }
        let now = state.clock.now(Instant::now()).map(|t| t as i64);
        let from = from.map(|f| (f * SECOND as f64) as i64).or(now);
        let kept = state.tail.as_ref().and_then(|tail| tail.follow(from));
        let net = state.net;
        drop(state); // The disk can be slow, and what is playing should not wait for it.
        if let Some((feed, trouble)) = kept {
            let keys = self.shared.keys.lock().unwrap_or_else(|e| e.into_inner()).own_only();
            let new = start_with(vec![Source::Net(Box::new(feed))], goal, keys, options, Some(trouble), Some(self.told()))?;
            *recording = Some(new);
            return Ok(());
        }
        let (new, tap) = Recording::new(goal, options, false, net, Some(self.told()))?;
        // The previous one writes to the log, so it must not be removed while we hold it.
        *recording = Some(new);
        let mut state = self.shared.lock();
        state.catch_up(&tap);
        // If everything has already been read there will be nothing more.
        state.tap = (!state.read && !state.gave_up).then_some(tap);
        drop(state);
        self.shared.changed.notify_all();
        Ok(())
    }

    /// Writes to the log when a recording is finished.
    pub(crate) fn told(&self) -> Done {
        let shared = Arc::downgrade(&self.shared);
        Box::new(move |status| {
            if let Some(shared) = shared.upgrade() {
                let event = Event::Recorded { bytes: status.bytes, seconds: status.seconds, error: status.error.clone() };
                shared.lock().journal.add(event, Instant::now());
            }
        })
    }

    /// What has been read is written to the end, and `recording` says when.
    pub fn stop_recording(&self) {
        self.recording.lock().unwrap_or_else(|e| e.into_inner()).iter().for_each(Recording::stop);
        self.shared.lock().tap = None;
    }

    /// Someone else takes care of it, because the player is going away.
    pub(crate) fn take_recording(&self) -> Option<Recording> {
        self.recording.lock().unwrap_or_else(|e| e.into_inner()).take()
    }

    /// How it is going, or how it went.
    pub fn recording(&self) -> Option<Status> {
        self.recording.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(Recording::status)
    }

    /// How many bytes have been recorded, if a recording is in progress right now.
    pub fn recorded(&self) -> Option<u64> {
        self.recording().filter(|r| !matches!(r.phase, Phase::Done | Phase::Failed)).map(|r| r.bytes)
    }
}
