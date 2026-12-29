//! Delar upp en ström i bild, ljud och text.
pub mod annexb;
pub mod asf;
pub mod auto;
pub mod avi;
pub mod bare;
pub mod captions;
pub mod chapters;
mod colour;
pub mod flv;
pub mod inflate;
pub mod keys;
mod leaps;
pub mod mkv;
pub mod mp4;
pub mod music;
mod order;
pub mod ps;
mod sample_aes;
pub mod scrambled;
pub mod ts;
pub mod ts_file;
pub mod ts_write;
pub mod ttml;
mod vtt;
pub(crate) mod windows;

use crate::protect::widevine::Seal;
use keys::{Keys, Secret};
use std::sync::Arc;

pub use chapters::Chapter;
pub use music::tags::Tags;

pub use colour::{ColourInfo, Mastering};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Codec {
    Mpeg2Video,
    H264,
    Hevc,
    Mpeg4,
    /// Varje bild är en JPEG.
    Mjpeg,
    /// Microsofts egna varianter av MPEG-4, version 1 till 3. Den tredje är DivX 3.
    MsMpeg4(u8),
    /// Windows Media Video 7 och 8, som version 1 och 2.
    Wmv(u8),
    /// Windows Media Video 9: VC-1 Simple och Main, utan startkoder.
    Wmv3,
    /// VC-1 Advanced.
    Vc1,
    Vp8,
    Vp9,
    Av1,
    /// MPEG-ljud, lager 1 till 3.
    MpegAudio,
    /// AAC i ADTS.
    Aac,
    /// AAC i LATM.
    AacLatm,
    Ac3,
    Eac3,
    Dts,
    TrueHd,
    Opus,
    Vorbis,
    Flac,
    Alac,
    /// Windows Media Audio, version 1 och 2, och tre för Professional, fyra för
    /// Lossless och fem för Voice.
    Wma(u8),
    Pcm { big_endian: bool, float: bool },
    /// Ren text, som i SRT-filer. Tiderna ligger i paketen.
    Text,
    Ass,
    WebVtt,
    /// Undertexter i MP4: text med stilen i siffror efteråt.
    Tx3g,
    /// Undertexter som XML.
    Ttml,
    /// Bildtexter från Blu-ray.
    Pgs,
    /// Bildtexter från DVD.
    VobSub,
    /// Bildtexter i DivX-filer.
    Xsub,
    DvbSubtitle,
    /// Text-tv. Sidorna med undertexter står i `Track::pages`.
    Teletext,
    /// Dold textning i bilden, i amerikansk och kanadensisk tv: den gamla på rad 21
    /// och den digitala. Vilken av dem står i `Track::pages`.
    Cea608,
    Cea708,
    /// En typ vi inte känner igen, med strömmens eget nummer.
    Unknown(u8),
}

impl Codec {
    pub fn is_video(self) -> bool {
        matches!(self, Self::Mpeg2Video | Self::H264 | Self::Hevc | Self::Mpeg4 | Self::Mjpeg | Self::MsMpeg4(_) | Self::Wmv(_) | Self::Wmv3 | Self::Vc1 | Self::Vp8 | Self::Vp9 | Self::Av1)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Track {
    pub id: u32,
    pub codec: Codec,
    /// Formatets namn i filen, för formaten vi inte känner igen. I TS strömtypen
    /// och registreringen, till exempel "0x06 HEVC".
    pub codec_id: String,
    /// Det avkodaren behöver veta före första paketet, så som det låg i filen.
    pub private: Vec<u8>,
    /// Till exempel "swe" eller "sv-SE". Saknas när språket är okänt.
    pub language: Option<String>,
    pub name: Option<String>,
    pub default: bool,
    pub forced: bool,
    /// Ljud med en röst som berättar vad som syns.
    pub described: bool,
    /// Ljud med objekt (Atmos), när filen eller listan säger det. Ljudet självt kan också göra det.
    pub atmos: bool,
    pub video: Option<VideoInfo>,
    /// Färger och HDR, när filen berättar om dem.
    pub colour: Option<ColourInfo>,
    pub audio: Option<AudioInfo>,
    /// Hur lång en ram är, i nanosekunder.
    pub frame_duration: Option<u64>,
    /// Så mycket ljud måste avkodas före det ställe man hoppar till, i nanosekunder.
    pub seek_pre_roll: u64,
    /// Undertexterna i ett spår från TS: samma spår kan bära flera. För en bild är det
    /// den dolda textningen i den.
    pub pages: Vec<TextPage>,
    /// Så många kvarts varv medurs ska bilden vridas när den visas.
    pub turn: u8,
}

/// En undertext eller text-tv-sida som sändningen berättar om.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TextPage {
    pub language: Option<String>,
    /// Gjord för hörselskadade.
    pub hearing_impaired: bool,
    pub kind: PageKind,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PageKind {
    /// Magasin 1 till 8 och sida 0x00 till 0xff: sida 199 är 1 och 0x99.
    /// `subtitle` är falskt för startsidan, tv-tablån och liknande.
    Teletext { magazine: u8, page: u8, subtitle: bool },
    Dvb { composition: u16, ancillary: u16 },
    /// Dold textning i bilden: CC1 till CC4 på rad 21, eller en digital tjänst från 1 till 63.
    Caption { digital: bool, number: u8 },
}

/// Namnet på ett spår med ljudet AC-4, som känns igen men inte spelas.
pub const AC4: &str = "AC-4";

/// Namnet på ett spår som bara är lagret ovanpå bilden i Dolby Vision profil 7.
pub const ENHANCEMENT: &str = "Dolby Vision, extra lager";

/// Är spåret bara ett lager ovanpå en bild som ligger för sig? `config` är beskrivningen
/// (DOVIDecoderConfigurationRecord), som ser likadan ut i MP4, Matroska och TS.
pub fn only_enhances(config: &[u8]) -> bool {
    // Efter versionen: profil (7 bitar), nivå (6), RPU, lager ovanpå och bas.
    matches!(config, [_, _, _, flags, ..] if flags & 3 == 2)
}

impl Track {
    /// Ingen ska välja det som en bild.
    pub fn enhance(&mut self) {
        (self.codec, self.codec_id, self.video) = (Codec::Unknown(0), ENHANCEMENT.into(), None);
    }

    pub fn new(id: u32, codec: Codec) -> Self {
        Self {
            id,
            codec,
            codec_id: String::new(),
            private: Vec::new(),
            language: None,
            name: None,
            default: false,
            forced: false,
            described: false,
            atmos: false,
            video: None,
            colour: None,
            audio: None,
            frame_duration: None,
            seek_pre_roll: 0,
            pages: Vec::new(),
            turn: 0,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VideoInfo {
    pub width: u32,
    pub height: u32,
    /// Formen bilden ska visas i, som bredd och höjd.
    pub display: (u32, u32),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AudioInfo {
    pub rate: u32,
    pub channels: u32,
    /// Bitar per punkt, noll när filen inte säger det.
    pub bits: u32,
}

/// För okomprimerat ljud är det här allt avkodaren behöver veta, och läggs då i
/// `Track::private` när filen inte har något där.
impl AudioInfo {
    pub fn to_bytes(self) -> Vec<u8> {
        [self.rate, self.channels, self.bits].into_iter().flat_map(u32::to_be_bytes).collect()
    }

    pub fn from_bytes(data: &[u8]) -> Option<Self> {
        let data: &[u8; 12] = data.try_into().ok()?;
        let number = |at: usize| u32::from_be_bytes([data[at], data[at + 1], data[at + 2], data[at + 3]]);
        Some(Self { rate: number(0), channels: number(4), bits: number(8) })
    }
}

/// Vilken nyckel som gäller, när filen är låst.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Lock {
    /// Samma som förut, eller ingen.
    #[default]
    Same,
    /// En annan än till biten före.
    New,
    /// En som vi inte har. Då är `data` tom, men tiden finns.
    Shut,
}

/// En bit av ett spår, så som den låg i strömmen.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Packet {
    pub track: u32,
    /// När den ska visas, i 90 kHz. Räknaren i TS slår runt efter 26,5 timmar.
    pub pts: Option<u64>,
    /// Så långt före `pts` ska den avkodas, i 90 kHz. Det säger bara TS.
    pub ahead: Option<u64>,
    /// `pts` är tiden i filmen, vad de andra spåren än har för klocka.
    pub placed: bool,
    /// Hur länge, i 90 kHz, när strömmen säger det.
    pub duration: Option<u64>,
    /// Filen säger att det går att börja avkoda här. TS säger det bara för AV1.
    pub keyframe: bool,
    /// Så mycket i början ska avkodas men inte spelas, i nanosekunder.
    /// `pts` gäller det första som spelas. Är det längre än paketet ska
    /// resten tas från de följande.
    pub trim_start: u64,
    /// Samma sak i slutet.
    pub trim_end: u64,
    /// Något gick förlorat före den här biten.
    pub discontinuity: bool,
    /// Något inuti den här biten gick förlorat. Det som är kvar är klippt så
    /// att varje enhet är hel, eller slutar där luckan började.
    pub torn: bool,
    pub lock: Lock,
    pub data: Vec<u8>,
    /// Placeringen av en text i WebVTT. Tom för allt annat.
    pub settings: Vec<u8>,
    /// Innehållet är låst ännu, och bara systemet kan öppna det.
    pub seal: Option<Arc<Seal>>,
}

/// Det som alla läsare har gemensamt. Data matas in i den takt den kommer,
/// så att nät och fil fungerar likadant.
pub trait Demuxer {
    fn push(&mut self, data: &[u8]);
    /// Strömmen är slut: lämna ut det som ligger kvar.
    fn finish(&mut self);
    fn next_packet(&mut self) -> Option<Packet>;
    fn tracks(&self) -> &[Track];

    /// Det som kommer nu hänger inte ihop med det förra: kasta det halva.
    fn discontinuity(&mut self) {}
    /// Här skarvas två filer som hör ihop, som i HLS.
    fn boundary(&mut self) {}

    /// Nycklar till det som är låst: de som är givna, och den som spellistan
    /// har till biten som kommer nu.
    fn keys(&mut self, _given: &Keys, _listed: Option<Secret>) {}

    /// Hela längden i 90 kHz, om den är känd.
    fn duration(&self) -> Option<u64> {
        None
    }
    /// Allt som kom är läst, och `last` är den sista tiden i det. Säger filen själv att den
    /// innehåller mer ger det här tiden där något började saknas, och hela längden om den är känd,
    /// i 90 kHz.
    fn breaks_off(&self, _last: u64) -> Option<(u64, Option<u64>)> {
        None
    }
    /// Kapitlen, så långt de är lästa.
    fn chapters(&self) -> &[Chapter] {
        &[]
    }
    /// Vad låten heter, när filen säger det. En ny `Arc` när något har ändrats.
    fn tags(&self) -> Option<&Arc<Tags>> {
        None
    }
    /// Varför filen, eller en del av den, inte går att spela.
    fn error(&self) -> Option<&str> {
        None
    }
    /// Filen har bytt till en nyckel som saknas. Det går över om den byter tillbaka.
    fn shut_out(&self) -> Option<&str> {
        None
    }
    /// Beror `error` eller `shut_out` på att en nyckel saknas?
    fn lacks_key(&self) -> bool {
        false
    }
    /// Har all bild och allt ljud hittills varit låst för den som inte har kort i mottagaren?
    /// Det kan gå över.
    fn is_scrambled(&self) -> bool {
        false
    }
    /// Vilken nyckel bilden, eller annars ljudet, är upplåst med: namnet, eller nyckeln själv
    /// när den inte har något. Bara för att jämföra.
    fn key(&self, _video: bool) -> Option<[u8; 16]> {
        None
    }
    fn can_seek(&self) -> bool {
        false
    }
    /// Går vidare från sista nyckelbilden före `time`, i 90 kHz. `length` är
    /// filens längd i bytes.
    fn seek(&mut self, _time: u64, _length: Option<u64>) {}
    /// Som `seek`, för den som ska spara allt från nyckelbilden: ljudet börjar där
    /// bilden börjar, och inte först vid `time`.
    fn seek_whole(&mut self, time: u64, length: Option<u64>) {
        self.seek(time, length);
    }
    /// Är det ett format där filen kan spelas medan den skrivs, och kan den bli längre än nu?
    fn may_grow(&self) -> bool {
        false
    }
    /// Det finns inget mer att läsa just nu. Sant när det går att fortsätta här om filen
    /// växer, och falskt när slutet behövs för något annat.
    fn rests(&mut self) -> bool {
        false
    }
    /// Ingen väntar på data just nu. Sant medan något behöver läsas på en annan plats
    /// för att längden ska bli rätt.
    fn look_around(&mut self) -> bool {
        false
    }
    /// Filen är större nu, och slutar så här. Sant när det räckte för att veta hur lång den är.
    fn grown(&mut self, _length: u64, _tail: &[u8]) -> bool {
        false
    }
    /// Var nästa `push` ska börja, om det inte är där den förra slutade.
    fn jump(&mut self) -> Option<u64> {
        None
    }
}
