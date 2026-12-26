//! Lyssnarens val för ljudet: equalizer, nattläge, volym och samma styrka på alla
//! låtar. Gäller bara den här spelaren, och även efter byte av låt eller kanal.
use super::{Player, Shared, State};
use crate::audio::effects::{Bands, Wanted};
use std::sync::MutexGuard;

/// Hur mycket ett band går att höja eller sänka, i decibel.
pub const MOST_BAND: f32 = 12.0;
/// Så stark går volymen att ställa. Över ett förstärks ljudet, utan att klippas.
pub const MOST_VOLUME: f32 = 2.0;

/// ReplayGain: ska låtar bli lika starka, eller hela album?
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Even {
    Track,
    Album,
}

impl Shared {
    /// Hålls bara medan några tal läses eller skrivs, så matningen väntar inte.
    fn chosen(&self) -> MutexGuard<'_, Wanted> {
        self.effects.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub(super) fn wanted(&self) -> Wanted {
        *self.chosen()
    }
}

impl State {
    /// Så många gånger starkare ska det som ligger vid `time` bli. Aldrig så att
    /// den starkaste toppen klipps. Säger filen ingen topp höjs inget.
    pub(super) fn evenness(&self, time: i64) -> f32 {
        let Some((even, tags)) = self.set.even.zip(self.songs.at(time as f64)) else { return 1.0 };
        let gains = &tags.gains;
        let (track, album) = ((gains.track, gains.track_peak), (gains.album, gains.album_peak));
        let (first, second) = if even == Even::Track { (track, album) } else { (album, track) };
        let (gain, peak) = if first.0.is_some() { first } else { second };
        let gain = 10f32.powf(gain.unwrap_or(0.0).clamp(-60.0, 60.0) / 20.0);
        gain.min(1.0 / peak.filter(|p| *p > 0.0).unwrap_or(1.0)).max(0.0)
    }
}

impl Player {
    /// Från 0 till `MOST_VOLUME`, där 1 är som inspelat. Örat märker små skillnader
    /// bäst när det är tyst, så ljudet följer kvadraten.
    pub fn set_volume(&self, volume: f32) {
        let volume = if volume.is_nan() { 0.0 } else { volume.clamp(0.0, MOST_VOLUME) };
        self.shared.chosen().volume = volume * volume;
    }

    /// Decibel för varje band i `audio::effects::BANDS`. Bara nollor rör inte ljudet.
    pub fn set_equalizer(&self, bands: Bands) {
        self.shared.chosen().bands = bands.map(|b| if b.is_nan() { 0.0 } else { b.clamp(-MOST_BAND, MOST_BAND) });
    }

    /// Hur det som hörs just nu ser ut, för den som vill rita det. Se `Scope::look`. Volymen
    /// syns inte. Billigt nog att fråga för varje bild som ritas.
    pub fn scope(&self, bands: &mut [f32], wave: &mut [[f32; 2]]) -> u32 {
        self.shared.scope.look(bands, wave)
    }

    /// Sänker det som är starkt, så att det går att lyssna lågt.
    pub fn set_night_mode(&self, on: bool) {
        self.shared.chosen().night = on;
    }

    /// Lika starka låtar eller album, efter det som står i filerna.
    pub fn set_replaygain(&self, even: Option<Even>) {
        self.shared.lock().set.even = even;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::demux::Tags;
    use std::sync::Arc;

    #[test]
    fn styrkan_foljer_taggarna_men_klipper_inte() {
        let mut state = State::default();
        let mut tags = Tags::default();
        (tags.gains.track, tags.gains.album, tags.gains.track_peak) = (Some(6.0), Some(-6.0), Some(0.8));
        state.songs.read(Some(&Arc::new(tags)), None);
        assert_eq!(state.evenness(0), 1.0);
        state.set.even = Some(Even::Track);
        assert_eq!(state.evenness(0), 1.25);
        state.set.even = Some(Even::Album);
        assert!((state.evenness(0) - 0.501).abs() < 0.001);
    }
}
