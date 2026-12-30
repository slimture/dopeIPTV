//! The user's own subtitle files, the second subtitle and how the text looks.
use super::{Id, Look, Player, Reader, SECOND, Shared, State};
use crate::net::cancel::Cancel;
use crate::net::http::{Client, Options};
use crate::net::url::Url;
use crate::text;
use std::io::Read;
use std::path::PathBuf;
use std::time::{Duration, Instant};

/// A file larger than this is not a subtitle.
const MOST: usize = 20 << 20;

/// Where a subtitle of the user's own is found.
pub enum TextFrom {
    File(PathBuf),
    /// Fetched over a connection of its own, while the film continues on its own.
    Net(Box<Url>, Options),
}

impl TextFrom {
    fn read(self, cancel: Option<Cancel>) -> Result<Vec<u8>, String> {
        match self {
            Self::File(path) => {
                let mut data = Vec::new();
                let file = std::fs::File::open(path).map_err(|e| e.to_string())?;
                file.take(MOST as u64 + 1).read_to_end(&mut data).map_err(|e| e.to_string())?;
                if data.len() > MOST { Err("the file is too large".into()) } else { Ok(data) }
            }
            Self::Net(url, options) => {
                let mut client = Client::new(options, cancel.ok_or("could not be started")?);
                client.small(&url, MOST, "the subtitle").map(|r| r.0).map_err(|e| e.to_string())
            }
        }
    }
}

/// A subtitle that counts in pictures waits this long to learn the frame rate of the film.
const RATE_PATIENCE: Duration = Duration::from_secs(10);
/// This many packets are needed to measure it.
const MEASURED: usize = 24;
/// Those that exist, in pictures per second.
const RATES: [(u32, u32); 8] = [(24_000, 1001), (24, 1), (25, 1), (30_000, 1001), (30, 1), (50, 1), (60_000, 1001), (60, 1)];

impl State {
    /// Pictures per second, measured on what has been read and said by the decoder. Not all streams
    /// state it, and then what the decoder says is only a guess.
    fn frame_rate(&self) -> Option<f64> {
        let near = |a: f64, b: f64| (a / b - 1.0).abs() < 0.004;
        let said = self.said_rate.filter(|r| r.0 > 0 && r.1 > 0).map(|r| f64::from(r.0) / f64::from(r.1));
        let mut times: Vec<i64> = self.video.iter().filter_map(|p| p.time).filter(|t| *t != super::HIDDEN as i64).collect();
        times.sort_unstable();
        times.dedup();
        let (first, last) = (*times.first()?, *times.last()?);
        if times.len() < MEASURED && !self.read {
            return None;
        }
        let seen = (times.len() - 1) as f64 * SECOND as f64 / (last - first).max(1) as f64;
        // The times in MKV are rounded, so what the decoder says is more exact if it agrees.
        let known = RATES.iter().map(|r| f64::from(r.0) / f64::from(r.1)).filter(|r| near(*r, seen));
        let closest = known.min_by(|a, b| (a - seen).abs().total_cmp(&(b - seen).abs()));
        if times.len() < MEASURED { said } else { said.filter(|s| near(*s, seen)).or(closest).or(Some(seen)) }
    }
}

impl Shared {
    /// Waits until it is known, if the source is still `number`.
    fn frame_rate(&self, number: u64) -> Option<f64> {
        let begun = Instant::now();
        let mut state = self.lock();
        while !state.quit && state.input == number {
            // The decoder should have had its say, if it knows anything.
            let ready = state.said_rate.is_some() || begun.elapsed() > RATE_PATIENCE / 4;
            if let Some(rate) = state.frame_rate().filter(|_| ready) {
                return Some(rate);
            }
            if begun.elapsed() > RATE_PATIENCE {
                break;
            }
            state = self.wait_for(state, Duration::from_millis(50));
        }
        state.said_rate.filter(|r| r.0 > 0 && r.1 > 0).map(|r| f64::from(r.0) / f64::from(r.1))
    }
}

impl Player {
    /// Adds a subtitle from a file to what is playing. It can be chosen
    /// at once, and is shown when it has been read. If that fails it disappears, and the error
    /// is in `error`.
    pub fn add_text(&self, from: TextFrom, language: Option<String>, name: Option<String>) -> Id {
        let mut state = self.shared.lock();
        let (id, number) = (state.texts.add(language.clone(), name), state.input);
        drop(state);
        self.select_again();
        let cancel = if let TextFrom::Net(..) = from { Cancel::new().ok() } else { None };
        let (shared, given) = (self.shared.clone(), cancel.clone());
        let thread = std::thread::spawn(move || {
            let cues = from.read(given).map(|data| text::file_at(&data, None, language.as_deref(), || shared.frame_rate(number)));
            let mut state = shared.lock();
            if state.quit || state.input != number {
                return;
            }
            let error = match &cues {
                Err(error) => Some(error.as_str()),
                Ok(cues) => cues.is_empty().then_some("there are no subtitles in the file"),
            };
            if let Some(error) = error {
                state.error = Some(format!("Subtitle: {error}"));
            }
            state.texts.loaded(id, cues.unwrap_or_default());
            let wishes = shared.wishes.lock().unwrap_or_else(|e| e.into_inner()).clone();
            state.select(&wishes);
            drop(state);
            shared.changed.notify_all();
            shared.wake();
        });
        let mut fetches = self.fetches.lock().unwrap_or_else(|e| e.into_inner());
        fetches.retain(|f| !f.0.is_finished());
        fetches.push(Reader(thread, cancel));
        id
    }

    /// Aborts what is being fetched. The connections are closed when the threads are done.
    pub(super) fn stop_fetching(&self) -> Vec<Reader> {
        let fetches = std::mem::take(&mut *self.fetches.lock().unwrap_or_else(|e| e.into_inner()));
        fetches.iter().filter_map(|f| f.1.as_ref()).for_each(Cancel::cancel);
        fetches
    }

    /// One more subtitle, shown at the top at the same time as the usual one. False if it
    /// does not exist, is already shown, or if both have to be fetched separately, as in HLS.
    pub fn choose_second_text(&self, id: Option<Id>) -> bool {
        self.shared.lock().second_pick = id;
        self.select_again();
        let mut state = self.shared.lock();
        let done = state.texts.id(true) == id;
        if !done {
            state.second_pick = None;
        }
        done
    }

    /// By itself only what is marked as forced is chosen, such as signs and foreign
    /// speech. A track chosen by hand is shown in full. Applies at once, and after a channel change.
    pub fn only_forced_text(&self, on: bool) {
        self.shared.lock().set.only_forced = on;
        self.select_again();
    }

    /// Applies at once, and after a channel change.
    pub fn set_text_look(&self, look: Look) {
        self.shared.lock().texts.set_look(look);
    }

    fn select_again(&self) {
        let mut state = self.shared.lock();
        let wishes = self.shared.wishes.lock().unwrap_or_else(|e| e.into_inner()).clone();
        state.select(&wishes);
        drop(state);
        self.shared.changed.notify_all();
    }
}
