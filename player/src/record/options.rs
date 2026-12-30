//! What is to be recorded, how, and where to.
use super::container::Format;
use super::remake::Pictures;

/// Receives what is finished. With several files the name is given, and no content when
/// the file is to be removed. False when it wants no more.
pub type Taker = Box<dyn FnMut(Option<&str>, Option<&[u8]>) -> bool + Send>;

pub enum Goal {
    File(String),
    /// Continuously to the receiver, without anything being written to disk.
    Flow(Taker),
}

/// How the sound is to be in the file.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Sound {
    /// Untouched. What does not fit in the format is not included.
    Same,
    /// What does not fit in the format is converted to AAC.
    Fit,
    /// Everything that is not already AAC in mono or stereo is converted to it.
    Aac,
    /// Everything that is not already AC-3 is converted to it, in stereo or 5.1.
    Ac3,
    /// Everything that is not already AC-3 or E-AC-3 is converted to E-AC-3.
    Eac3,
}

#[derive(Debug, Clone)]
pub struct Options {
    /// Otherwise the name of the file decides, and continuously it becomes TS.
    pub format: Option<Format>,
    /// Otherwise untouched, except in HLS where what does not fit is converted.
    pub sound: Option<Sound>,
    /// Bits per second for sound that is converted. Otherwise what suits the format and the channels.
    pub bitrate: Option<u32>,
    /// Segments in HLS are this long, in seconds. They start at a key frame and can become longer.
    pub segment: f64,
    /// No segment in HLS may become longer than this. Then not all start at a key frame.
    pub most: Option<f64>,
    /// This many segments remain in the playlist. With zero all remain.
    pub window: usize,
    /// It starts this many seconds into the film, if seeking works.
    pub start: f64,
    /// Which track of text is to go out in VTT, counted from zero.
    pub text: usize,
    /// The languages of the sound, the most important first, when only one is to be included.
    pub languages: Vec<String>,
    /// Whether the picture is to be transcoded, and to what.
    pub pictures: Pictures,
    /// The sound tracks to be included, counted from zero among all that can be decoded. Empty is all.
    pub sounds: Vec<usize>,
}

impl Default for Options {
    fn default() -> Self {
        Self { format: None, sound: None, bitrate: None, segment: 6.0, most: None, window: 0, start: 0.0, text: 0, languages: Vec::new(), sounds: Vec::new(), pictures: Pictures::default() }
    }
}

impl Goal {
    /// The name of the file, without folder. Empty when it goes to a receiver.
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
