//! Vad som ska spelas in, hur, och vart.
use super::container::Format;
use super::remake::Pictures;

/// Tar emot det som är klart. För flera filer sägs namnet, och inget innehåll när
/// filen ska bort. Falskt när den inte vill ha mer.
pub type Taker = Box<dyn FnMut(Option<&str>, Option<&[u8]>) -> bool + Send>;

pub enum Goal {
    File(String),
    /// Löpande till den som tar emot, utan att något skrivs på disken.
    Flow(Taker),
}

/// Hur ljudet ska vara i filen.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Sound {
    /// Orört. Det som inte ryms i formatet är inte med.
    Same,
    /// Det som inte ryms i formatet görs om till AAC.
    Fit,
    /// Allt som inte redan är AAC i mono eller stereo görs om till det.
    Aac,
    /// Allt som inte redan är AC-3 görs om till det, i stereo eller 5.1.
    Ac3,
    /// Allt som inte redan är AC-3 eller E-AC-3 görs om till E-AC-3.
    Eac3,
}

#[derive(Debug, Clone)]
pub struct Options {
    /// Annars avgör filens namn, och löpande blir det TS.
    pub format: Option<Format>,
    /// Annars orört, utom i HLS där det som inte ryms görs om.
    pub sound: Option<Sound>,
    /// Bitar i sekunden för ljud som görs om. Annars det som passar formatet och kanalerna.
    pub bitrate: Option<u32>,
    /// Så långa bitar i HLS, i sekunder. De börjar på en nyckelbild och kan bli längre.
    pub segment: f64,
    /// Längre än så får ingen bit i HLS bli. Då börjar inte alla på en nyckelbild.
    pub most: Option<f64>,
    /// Så många bitar står kvar i listan. Med noll står alla kvar.
    pub window: usize,
    /// Så många sekunder in i filmen börjar det, om det går att spola.
    pub start: f64,
    /// Vilket spår med text som ska ut i VTT, räknat från noll.
    pub text: usize,
    /// Språken på ljudet, det viktigaste först, när bara ett ska med.
    pub languages: Vec<String>,
    /// Om bilden ska göras om, och till vad.
    pub pictures: Pictures,
    /// Ljudspåren som ska med, räknade från noll bland alla som går att avkoda. Tomt är alla.
    pub sounds: Vec<usize>,
}

impl Default for Options {
    fn default() -> Self {
        Self { format: None, sound: None, bitrate: None, segment: 6.0, most: None, window: 0, start: 0.0, text: 0, languages: Vec::new(), sounds: Vec::new(), pictures: Pictures::default() }
    }
}

impl Goal {
    /// Filens namn, utan mapp. Tomt när det går till en mottagare.
    pub(super) fn name(&self) -> String {
        let Self::File(path) = self else { return String::new() };
        std::path::Path::new(path).file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default()
    }

    pub(super) fn format(&self, options: &Options) -> Format {
        match self {
            Self::File(path) => options.format.unwrap_or_else(|| Format::of(path)),
            Self::Flow(_) => options.format.unwrap_or(Format::Ts).flowing(),
        }
    }
}
