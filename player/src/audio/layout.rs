//! Where the channels belong, and how they become stereo.
use super::aac::Speaker::{self, *};
use super::mix::Place;

/// The order in WAV and FLAC (RFC 9639, 9.1.3), which Matroska also uses.
pub fn wave(channels: usize) -> &'static [Speaker] {
    match channels {
        1 => &[FrontCenter],
        2 => &[FrontLeft, FrontRight],
        3 => &[FrontLeft, FrontRight, FrontCenter],
        4 => &[FrontLeft, FrontRight, BackLeft, BackRight],
        5 => &[FrontLeft, FrontRight, FrontCenter, BackLeft, BackRight],
        6 => &[FrontLeft, FrontRight, FrontCenter, Lfe, BackLeft, BackRight],
        7 => &[FrontLeft, FrontRight, FrontCenter, Lfe, BackCenter, SideLeft, SideRight],
        _ => &[FrontLeft, FrontRight, FrontCenter, Lfe, BackLeft, BackRight, SideLeft, SideRight],
    }
}

/// The order in Vorbis (section 4.3.9), which Opus also uses.
pub fn vorbis(channels: usize) -> &'static [Speaker] {
    match channels {
        1 => &[FrontCenter],
        2 => &[FrontLeft, FrontRight],
        3 => &[FrontLeft, FrontCenter, FrontRight],
        4 => &[FrontLeft, FrontRight, BackLeft, BackRight],
        5 => &[FrontLeft, FrontCenter, FrontRight, BackLeft, BackRight],
        6 => &[FrontLeft, FrontCenter, FrontRight, BackLeft, BackRight, Lfe],
        7 => &[FrontLeft, FrontCenter, FrontRight, SideLeft, SideRight, BackCenter, Lfe],
        _ => &[FrontLeft, FrontCenter, FrontRight, SideLeft, SideRight, BackLeft, BackRight, Lfe],
    }
}

/// Which channel goes where to get the order in WAV.
pub fn order(speakers: &[Speaker]) -> Vec<usize> {
    const ALL: [Speaker; 11] = [
        FrontLeft, FrontRight, FrontCenter, Lfe, BackLeft, BackRight, FrontLeftOfCenter, FrontRightOfCenter,
        BackCenter, SideLeft, SideRight,
    ];
    ALL.iter().flat_map(|wanted| speakers.iter().position(|s| s == wanted)).collect()
}

/// How strong the broadcaster wants the other channels in stereo.
pub type Levels = super::ac3::Mix;

/// When the audio does not say how: center and back are lowered 3 dB and the bass is left out.
const USUAL: Levels = Levels { center: LOW, surround: LOW, lfe: 0.0 };
const LOW: f32 = std::f32::consts::FRAC_1_SQRT_2;

/// How much of each channel goes to left and right. Unless `whole`,
/// everything is lowered equally so that the sum never exceeds one, except for the bass.
pub fn stereo(places: &[Place], levels: Option<Levels>, whole: bool) -> Vec<[f32; 2]> {
    use super::ac3::Speaker as D;
    let alone = !places.iter().any(|p| matches!(p, Place::Known(FrontLeft) | Place::Dolby(D::FrontLeft)));
    let Levels { center, surround, lfe } = levels.unwrap_or(USUAL);
    let mut weights: Vec<[f32; 2]> = places
        .iter()
        .map(|place| match place {
            Place::Unknown => [0.0; 2],
            Place::Known(speaker) => match speaker {
                FrontLeft => [1.0, 0.0],
                FrontRight => [0.0, 1.0],
                FrontCenter if alone => [LOW; 2],
                FrontCenter => [center; 2],
                Lfe => [lfe; 2],
                FrontLeftOfCenter => [LOW, 0.0],
                FrontRightOfCenter => [0.0, LOW],
                BackLeft | SideLeft => [surround, 0.0],
                BackRight | SideRight => [0.0, surround],
                BackCenter => [surround * LOW; 2],
            },
            Place::Dolby(speaker) => match speaker {
                D::FrontLeft => [1.0, 0.0],
                D::FrontRight => [0.0, 1.0],
                D::FrontCenter if alone => [LOW; 2],
                D::FrontCenter => [center; 2],
                D::LowFrequency | D::LowFrequency2 => [lfe; 2],
                D::FrontLeftOfCenter | D::WideLeft | D::TopFrontLeft => [LOW, 0.0],
                D::FrontRightOfCenter | D::WideRight | D::TopFrontRight => [0.0, LOW],
                D::BackLeft | D::SideLeft | D::SurroundDirectLeft | D::TopSideLeft => [surround, 0.0],
                D::BackRight | D::SideRight | D::SurroundDirectRight | D::TopSideRight => [0.0, surround],
                D::BackCenter | D::TopCenter | D::TopFrontCenter => [surround * LOW; 2],
            },
        })
        .collect();
    if !whole {
        let bass = |p: &Place| matches!(p, Place::Known(Lfe) | Place::Dolby(D::LowFrequency | D::LowFrequency2));
        let total = |side: usize| places.iter().zip(&weights).filter(|(p, _)| !bass(p)).map(|(_, w)| w[side]).sum::<f32>();
        let most = total(0).max(total(1)).max(1.0);
        weights.iter_mut().flatten().for_each(|w| *w /= most);
    }
    weights
}

pub fn apply(weights: &[[f32; 2]], pcm: &[f32]) -> Vec<f32> {
    pcm.chunks_exact(weights.len().max(1))
        .flat_map(|frame| [0, 1].map(|side| frame.iter().zip(weights).map(|(v, w)| v * w[side]).sum::<f32>()))
        .collect()
}
