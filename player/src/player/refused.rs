//! The picture has a format that no decoder handles, such as HEVC with separate color planes or
//! MPEG-2 with 4:2:2. The decoders skip such pictures, so it has to be said here. If there
//! is sound it may continue. The same goes for a picture that needs more memory than the decoder
//! is allowed to take.
use super::pulse::Event;
use super::{Format, Shared, State};
use crate::demux::{Codec, Packet};
use crate::net::Cause;
use crate::video::refusal::{self, Verdict};
use std::time::Instant;

/// The decoder must have been given this many packets without a picture after the header. The GPU may
/// handle more than we do, and the header may be broken.
const FEW: usize = 10;

#[derive(Default)]
pub(super) struct Refused {
    why: Option<&'static str>,
    codec: Option<Codec>,
    /// Packets since the header or the latest picture.
    without: usize,
    /// What has already been said.
    told: Option<String>,
    /// Pictures that the decoder has refused for the sake of memory, and how many more they are than those
    /// that have come out lately.
    counted: u64,
    short: usize,
}

impl Refused {
    fn learn(&mut self, codec: Codec, verdict: Option<Verdict>) {
        let Some(verdict) = verdict else { return };
        if self.why != verdict.err() {
            (self.why, self.without) = (verdict.err(), 0);
        }
        self.codec = Some(codec);
    }

    /// The decoder starts with this format.
    pub fn begins(&mut self, format: &Format) {
        (self.why, self.without, self.counted) = (None, 0, 0);
        self.learn(format.0, refusal::described(format.0, &format.1));
    }

    /// After a seek. What has been said about the same film is not said again.
    pub fn restart(&mut self, same: bool) {
        *self = Self { told: self.told.take().filter(|_| same), ..Self::default() };
    }

    /// A packet goes to the decoder. True when it is time to wait for what is in progress.
    pub fn takes(&mut self, packet: &Packet, format: &Format) -> bool {
        if format.0 == Codec::Vp9 && packet.data.first().is_some_and(|b| b >> 6 != 2) {
            // No picture starts like this. If the file is encrypted and the key wrong, this is noise.
            (self.why, self.without) = (None, 0);
        } else {
            self.learn(format.0, refusal::plain(format.0, &format.1, &packet.data));
        }
        self.without += usize::from(self.why.is_some());
        self.is_due(false)
    }

    /// The decoder has refused this many pictures in total because they did not fit in memory.
    pub fn starved(&mut self, total: u64) {
        let new = total.checked_sub(self.counted).unwrap_or(total);
        self.counted = total;
        self.short = self.short.saturating_add(new as usize).min(2 * FEW);
    }

    /// The decoder has delivered a picture. If the format works again, the error is gone when it is shown.
    pub fn picture(&mut self, time: i64, state: &mut State) {
        self.without = 0;
        self.short = self.short.saturating_sub(1);
        if self.why.is_none() && self.short == 0 && let Some(told) = self.told.take() {
            state.mended = Some((time, told));
        }
    }

    fn is_due(&self, over: bool) -> bool {
        let least = if over { 1 } else { FEW };
        self.told.is_none() && (self.why.is_some() && self.without >= least || self.short >= least)
    }

    /// Everything in progress has been waited for. With `over`, nothing more comes. True when
    /// nothing more is to be decoded.
    pub fn judge(&mut self, shared: &Shared, epoch: u64, over: bool) -> bool {
        let Some(codec) = self.codec.filter(|_| self.is_due(over)) else { return false };
        let mut state = shared.lock();
        // If the key is wrong the headers are noise.
        if state.epoch != epoch || state.blind {
            return false;
        }
        let error = format!("the picture can't be shown: {}", refusal::sentence(codec, self.why));
        self.told = Some(error.clone());
        state.without_picture(error, Cause::Format);
        let over = state.locked_out;
        drop(state);
        shared.changed.notify_all();
        over
    }
}

impl State {
    /// The picture at `time` is shown.
    pub(super) fn mend(&mut self, time: i64) {
        if let Some((_, told)) = self.mended.take_if(|m| m.0 <= time)
            && self.error.as_ref() == Some(&told)
        {
            (self.error, self.cause) = (None, None);
        }
    }

    /// The picture never comes. If there is sound that can be heard it may continue. Otherwise
    /// it is over.
    pub(super) fn without_picture(&mut self, error: String, cause: Cause) {
        self.journal.add(Event::Failed(format!("{error} ({cause})")), Instant::now());
        (self.error, self.cause) = (Some(error), Some(cause));
        self.blind = true;
        // If both are encrypted with the same key the sound is noise too.
        let same = cause == Cause::Key && self.locks.1.is_some() && self.locks.0 == self.locks.1;
        if !self.has_audio || self.deaf || same {
            self.give_up();
        }
    }

    /// Nothing more here can be seen or heard.
    pub(super) fn give_up(&mut self) {
        (self.gave_up, self.locked_out, self.read, self.can_seek) = (true, true, true, false);
        self.video.clear();
        self.audio.clear();
        self.pictures.clear();
        (self.video_bytes, self.audio_bytes) = (0, 0);
    }
}
