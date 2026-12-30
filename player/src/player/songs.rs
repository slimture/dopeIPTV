//! What the song is called, from when it is heard and not from when it is read.
use super::{Player, SECOND};
use crate::demux::Tags;
use std::collections::VecDeque;
use std::sync::Arc;
use std::time::Instant;

/// This many changes can wait. Radio changes song a few times an hour.
const MOST: usize = 100;

#[derive(Default)]
pub struct Songs {
    /// From which time it applies. The first may already have started.
    list: VecDeque<(i64, Arc<Tags>)>,
    /// What the file or the stream itself says.
    own: Option<Arc<Tags>>,
    station: Option<String>,
}

impl Songs {
    /// This applies from `time`, or at once if nothing has come yet.
    fn add(&mut self, time: Option<i64>, tags: Arc<Tags>) {
        let time = time.filter(|_| !self.list.is_empty()).unwrap_or(i64::MIN);
        // After a seek backwards, what lay ahead is no longer true.
        self.list.retain(|l| l.0 < time);
        if self.list.len() >= MOST {
            self.list.pop_front();
        }
        self.list.push_back((time, tags));
    }

    /// What the reader has right now. False when it is nothing new.
    pub fn read(&mut self, tags: Option<&Arc<Tags>>, time: Option<i64>) -> bool {
        let same = match (tags, &self.own) {
            (Some(a), Some(b)) => Arc::ptr_eq(a, b),
            (a, b) => a.is_none() && b.is_none(),
        };
        if !same {
            self.own = tags.cloned();
            let tags = tags.cloned().unwrap_or_default();
            self.add(time, match &self.station {
                Some(name) => Arc::new(tags.with("station", name)),
                None => tags,
            });
        }
        !same
    }

    /// The radio station says what is playing.
    pub fn title(&mut self, title: &str, time: Option<i64>) {
        let old = self.list.back().map(|l| l.1.clone()).unwrap_or_default();
        if old.get("title").unwrap_or("") != title {
            self.add(time, Arc::new(old.with("title", title)));
        }
    }

    pub fn station(&mut self, name: String) {
        let old = self.list.back().map(|l| l.1.clone()).unwrap_or_default();
        let new = Arc::new(old.with("station", &name));
        self.station = Some(name);
        match self.list.back_mut() {
            Some(last) => last.1 = new,
            None => self.add(None, new),
        }
    }

    /// A new song is read from `time`. Returns what applied to the previous one.
    pub fn next(&mut self, time: i64) -> Self {
        let old = Self { list: self.list.clone(), own: self.own.take(), station: self.station.take() };
        self.add(Some(time), Arc::default());
        old
    }

    /// The times are recalculated so that `base` becomes zero.
    pub fn shift(&mut self, base: i64) {
        self.list.iter_mut().for_each(|l| l.0 = l.0.saturating_sub(base));
    }

    pub fn at(&self, time: f64) -> Option<&Arc<Tags>> {
        self.list.iter().rev().find(|l| l.0 as f64 <= time).or(self.list.front()).map(|l| &l.1)
    }
}

impl Player {
    /// Title, artist, cover and more about what is heard now. The same `Arc` as
    /// long as nothing changes.
    pub fn tags(&self) -> Option<Arc<Tags>> {
        let state = self.shared.lock();
        let time = state.time(Instant::now()).map_or(f64::MIN, |t| t + 0.1 * SECOND as f64);
        // Everything about the next song changes at the same time, when it is heard.
        let time = state.crossing().map_or(time, |to| time.min(to as f64 - 1.0));
        state.songs.at(time).filter(|t| !t.is_empty()).cloned()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn titeln_byts_nar_den_hors() {
        let mut songs = Songs::default();
        songs.station("P9".into());
        songs.title("Ett", Some(500));
        songs.title("Två", Some(9000));
        songs.title("Två", Some(9500));
        let title = |songs: &Songs, time: f64| songs.at(time).and_then(|t| t.get("title").map(String::from));
        assert_eq!((title(&songs, 0.0), title(&songs, 600.0), title(&songs, 9400.0)), (None, Some("Ett".into()), Some("Två".into())));
        assert_eq!(songs.at(9400.0).unwrap().get("station"), Some("P9"));
        let own = Arc::new(Tags::default().with("title", "Tre"));
        assert!(songs.read(Some(&own), Some(12_000)) && !songs.read(Some(&own), Some(13_000)));
        assert_eq!((title(&songs, 11_000.0), title(&songs, 12_000.0)), (Some("Två".into()), Some("Tre".into())));
        assert_eq!(songs.at(12_000.0).unwrap().get("station"), Some("P9"));
    }
}
