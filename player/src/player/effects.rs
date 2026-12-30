//! The listener's choices for the sound: equalizer, night mode, volume and the same loudness for all
//! songs. Applies only to this player, and also after changing song or channel.
use super::{Player, Shared, State};
use crate::audio::effects::{Bands, Wanted};
use std::sync::MutexGuard;

/// How much a band can be raised or lowered, in decibels.
pub const MOST_BAND: f32 = 12.0;
/// How loud the volume can be set. Above one the sound is amplified, without clipping.
pub const MOST_VOLUME: f32 = 2.0;

/// ReplayGain: should songs be equally loud, or whole albums?
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Even {
    Track,
    Album,
}

impl Shared {
    /// Held only while a few numbers are read or written, so the feeding does not wait.
    fn chosen(&self) -> MutexGuard<'_, Wanted> {
        self.effects.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub(super) fn wanted(&self) -> Wanted {
        *self.chosen()
    }
}

impl State {
    /// How many times louder what is at `time` should be. Never so that the loudest peak is clipped. If
    /// the file states no peak nothing is raised.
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
    /// From 0 to `MOST_VOLUME`, where 1 is as recorded. The ear notices small differences best when it is
    /// quiet, so the sound follows the square.
    pub fn set_volume(&self, volume: f32) {
        let volume = if volume.is_nan() { 0.0 } else { volume.clamp(0.0, MOST_VOLUME) };
        self.shared.chosen().volume = volume * volume;
    }

    /// Decibels for each band in `audio::effects::BANDS`. All zeros leaves the sound untouched.
    pub fn set_equalizer(&self, bands: Bands) {
        self.shared.chosen().bands = bands.map(|b| if b.is_nan() { 0.0 } else { b.clamp(-MOST_BAND, MOST_BAND) });
    }

    /// What the sound heard right now looks like, for anyone who wants to draw it. See `Scope::look`. The
    /// volume does not show. Cheap enough to ask for every picture that is drawn.
    pub fn scope(&self, bands: &mut [f32], wave: &mut [[f32; 2]]) -> u32 {
        self.shared.scope.look(bands, wave)
    }

    /// Lowers what is loud, so that it is possible to listen at a low level.
    pub fn set_night_mode(&self, on: bool) {
        self.shared.chosen().night = on;
    }

    /// Equally loud songs or albums, according to what the files say.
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
