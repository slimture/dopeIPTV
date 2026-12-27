//! Egna undertextfiler, den andra undertexten och hur texten ser ut.
use super::{Id, Look, Player, Reader, SECOND, Shared, State};
use crate::net::cancel::Cancel;
use crate::net::http::{Client, Options};
use crate::net::url::Url;
use crate::text;
use std::io::Read;
use std::path::PathBuf;
use std::time::{Duration, Instant};

/// Större än så är en fil ingen undertext.
const MOST: usize = 20 << 20;

/// Var en egen undertext finns.
pub enum TextFrom {
    File(PathBuf),
    /// Hämtas över en egen förbindelse, medan filmen fortsätter på sin.
    Net(Box<Url>, Options),
}

impl TextFrom {
    fn read(self, cancel: Option<Cancel>) -> Result<Vec<u8>, String> {
        match self {
            Self::File(path) => {
                let mut data = Vec::new();
                let file = std::fs::File::open(path).map_err(|e| e.to_string())?;
                file.take(MOST as u64 + 1).read_to_end(&mut data).map_err(|e| e.to_string())?;
                if data.len() > MOST { Err("filen är för stor".into()) } else { Ok(data) }
            }
            Self::Net(url, options) => {
                let mut client = Client::new(options, cancel.ok_or("gick inte att starta")?);
                client.small(&url, MOST, "undertexten").map(|r| r.0).map_err(|e| e.to_string())
            }
        }
    }
}

/// Så länge väntar en undertext som räknas i bilder på att få veta filmens takt.
const RATE_PATIENCE: Duration = Duration::from_secs(10);
/// Så många paket behövs för att mäta den.
const MEASURED: usize = 24;
/// De som finns, i bilder per sekund.
const RATES: [(u32, u32); 8] = [(24_000, 1001), (24, 1), (25, 1), (30_000, 1001), (30, 1), (50, 1), (60_000, 1001), (60, 1)];

impl State {
    /// Bilder per sekund, mätt på det som är läst och sagt av avkodaren. Alla strömmar
    /// säger det inte, och då är det avkodaren säger bara en gissning.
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
        // Tiderna i MKV är avrundade, så det avkodaren säger är exaktare om det stämmer.
        let known = RATES.iter().map(|r| f64::from(r.0) / f64::from(r.1)).filter(|r| near(*r, seen));
        let closest = known.min_by(|a, b| (a - seen).abs().total_cmp(&(b - seen).abs()));
        if times.len() < MEASURED { said } else { said.filter(|s| near(*s, seen)).or(closest).or(Some(seen)) }
    }
}

impl Shared {
    /// Väntar tills den är känd, om källan fortfarande är `number`.
    fn frame_rate(&self, number: u64) -> Option<f64> {
        let begun = Instant::now();
        let mut state = self.lock();
        while !state.quit && state.input == number {
            // Avkodaren ska ha sagt sitt, om den kan något.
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
    /// Lägger till en undertext från en fil, till det som spelas. Den går att välja
    /// genast, och syns när den är läst. Går det inte försvinner den, och felet
    /// står i `error`.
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
                Ok(cues) => cues.is_empty().then_some("det finns inga texter i filen"),
            };
            if let Some(error) = error {
                state.error = Some(format!("Undertexten: {error}"));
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

    /// Avbryter det som hämtas. Förbindelserna är stängda när trådarna är klara.
    pub(super) fn stop_fetching(&self) -> Vec<Reader> {
        let fetches = std::mem::take(&mut *self.fetches.lock().unwrap_or_else(|e| e.into_inner()));
        fetches.iter().filter_map(|f| f.1.as_ref()).for_each(Cancel::cancel);
        fetches
    }

    /// En undertext till, som visas upptill samtidigt som den vanliga. Falskt om den
    /// inte finns, redan visas, eller om båda måste hämtas för sig, som i HLS.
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

    /// Av sig själv väljs bara det som är märkt som tvingat, som skyltar och främmande
    /// tal. Ett spår som väljs för hand visas helt. Gäller genast, och efter kanalbyte.
    pub fn only_forced_text(&self, on: bool) {
        self.shared.lock().set.only_forced = on;
        self.select_again();
    }

    /// Gäller genast, och efter kanalbyte.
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
