//! Bilden har ett format som ingen avkodare klarar, som HEVC med skilda färgplan eller
//! MPEG-2 med 4:2:2. Avkodarna hoppar över sådana bilder, så det måste sägas här. Finns
//! det ljud får det fortsätta. Detsamma gäller en bild som kräver mer minne än avkodaren
//! får ta.
use super::pulse::Event;
use super::{Format, Shared, State};
use crate::demux::{Codec, Packet};
use crate::net::Cause;
use crate::video::refusal::{self, Verdict};
use std::time::Instant;

/// Så många paket utan bild ska avkodaren ha fått efter huvudet. Grafikkortet kan klara
/// mer än vi, och huvudet kan vara trasigt.
const FEW: usize = 10;

#[derive(Default)]
pub(super) struct Refused {
    why: Option<&'static str>,
    codec: Option<Codec>,
    /// Paket sedan huvudet eller den senaste bilden.
    without: usize,
    /// Det som redan är sagt.
    told: Option<String>,
    /// Bilder som avkodaren har nekat för minnets skull, och hur många fler det är än de
    /// som har kommit ut på sistone.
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

    /// Avkodaren börjar med det här formatet.
    pub fn begins(&mut self, format: &Format) {
        (self.why, self.without, self.counted) = (None, 0, 0);
        self.learn(format.0, refusal::described(format.0, &format.1));
    }

    /// Efter ett hopp. Det som är sagt om samma film sägs inte igen.
    pub fn restart(&mut self, same: bool) {
        *self = Self { told: self.told.take().filter(|_| same), ..Self::default() };
    }

    /// Ett paket går till avkodaren. Sant när det är dags att vänta in det som är på gång.
    pub fn takes(&mut self, packet: &Packet, format: &Format) -> bool {
        if format.0 == Codec::Vp9 && packet.data.first().is_some_and(|b| b >> 6 != 2) {
            // Så börjar ingen bild. Är filen låst och nyckeln fel är det här brus.
            (self.why, self.without) = (None, 0);
        } else {
            self.learn(format.0, refusal::plain(format.0, &format.1, &packet.data));
        }
        self.without += usize::from(self.why.is_some());
        self.is_due(false)
    }

    /// Så många bilder har avkodaren nekat i allt för att de inte fick plats i minnet.
    pub fn starved(&mut self, total: u64) {
        let new = total.checked_sub(self.counted).unwrap_or(total);
        self.counted = total;
        self.short = self.short.saturating_add(new as usize).min(2 * FEW);
    }

    /// Avkodaren har lämnat en bild. Går formatet igen är felet borta när den syns.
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

    /// Allt som var på gång är inväntat. Med `over` kommer det inget mer. Sant när
    /// inget mer ska avkodas.
    pub fn judge(&mut self, shared: &Shared, epoch: u64, over: bool) -> bool {
        let Some(codec) = self.codec.filter(|_| self.is_due(over)) else { return false };
        let mut state = shared.lock();
        // Är nyckeln fel är huvudena brus.
        if state.epoch != epoch || state.blind {
            return false;
        }
        let error = format!("bilden går inte att visa: {}", refusal::sentence(codec, self.why));
        self.told = Some(error.clone());
        state.without_picture(error, Cause::Format);
        let over = state.locked_out;
        drop(state);
        shared.changed.notify_all();
        over
    }
}

impl State {
    /// Bilden vid `time` visas.
    pub(super) fn mend(&mut self, time: i64) {
        if let Some((_, told)) = self.mended.take_if(|m| m.0 <= time)
            && self.error.as_ref() == Some(&told)
        {
            (self.error, self.cause) = (None, None);
        }
    }

    /// Bilden kommer aldrig. Finns det ljud som går att höra får det fortsätta. Annars
    /// är det slut.
    pub(super) fn without_picture(&mut self, error: String, cause: Cause) {
        self.journal.add(Event::Failed(format!("{error} ({cause})")), Instant::now());
        (self.error, self.cause) = (Some(error), Some(cause));
        self.blind = true;
        // Är båda låsta med samma nyckel är ljudet också brus.
        let same = cause == Cause::Key && self.locks.1.is_some() && self.locks.0 == self.locks.1;
        if !self.has_audio || self.deaf || same {
            self.give_up();
        }
    }

    /// Inget mer här går att se eller höra.
    pub(super) fn give_up(&mut self) {
        (self.gave_up, self.locked_out, self.read, self.can_seek) = (true, true, true, false);
        self.video.clear();
        self.audio.clear();
        self.pictures.clear();
        (self.video_bytes, self.audio_bytes) = (0, 0);
    }
}
