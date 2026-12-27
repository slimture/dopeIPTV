//! Avkodaren så som spelaren använder den: paket in, och ut den bild som
//! alla avkodare lämnar ifrån sig.
use std::collections::VecDeque;
use std::sync::Arc;

use super::Decoder;
use crate::demux::{ColourInfo, Packet};
use crate::video::card::{self, Hybrid};
use crate::video::Picture;
use crate::video::hold::{Hold, Holding};

/// Vilka bilder som visas följer samma regler som för H.264, se
/// `crate::video::Decoder`. Skadad är här en bild som strömtolkningen
/// kallar `Broken`, eller där avkodaren själv fann fel.
pub struct Playback {
    decoder: Hybrid<card::Hevc>,
    /// Matroska och MP4 lagrar NAL-enheterna med längd i stället för
    /// startkod.
    lengths: bool,
    /// Varje paket har hittills börjat på en ny åtkomstenhet, så att
    /// bilden är hel när paketet är slut.
    aligned: bool,
    holding: Holding,
    /// Tiden för nästa bild när strömmen inte säger den.
    next: Option<u64>,
    /// Det första fältet av två, och om det är det övre, när strömmen
    /// lagrar fälten var för sig.
    field: Option<(bool, Picture)>,
    /// Bilder som är färdiga att lämna ut.
    out: VecDeque<Picture>,
    /// Strömmen är slut: inget mer kommer.
    ended: bool,
}

/// Bildens format när ett fält har blivit en hel bild: dubbla höjden och
/// hälften så många i sekunden. Bildpunkternas form i strömmen gäller
/// den hela bilden, inte fältet.
fn tall(picture: &mut Picture) {
    let format = &mut picture.format;
    format.height *= 2;
    let (a, b) = format.aspect;
    format.aspect = if a % 2 == 0 { (a / 2, b) } else { (a, b.saturating_mul(2)) };
    format.rate.1 = format.rate.1.saturating_mul(2);
}

/// Två fält flätas ihop till en bild med radsprång. `first` visas först.
fn weave(mut first: Picture, top_first: bool, second: &Picture) -> Picture {
    first.pixels = if top_first { first.weave(second) } else { second.weave(&first) };
    tall(&mut first);
    first.progressive = false;
    first.top_first = top_first;
    first.damaged |= second.damaged;
    first
}

/// Ett fält utan par visas med varje rad två gånger. Formatet är
/// detsamma som för de hela bilderna, så att det inte byts mitt i.
fn double(mut lone: Picture) -> Picture {
    lone.pixels = lone.weave(&lone);
    tall(&mut lone);
    lone
}

impl Playback {
    /// Så många trådar avkodar som mest. Med fler kommer bilderna senare
    /// utan att det går mycket fortare.
    pub const THREADS: usize = 8;

    /// `private` är spårets beskrivning (hvcC) i Matroska och MP4, och
    /// tom för en byteström.
    pub fn new(private: &[u8], threads: usize) -> Self {
        let mut decoder = Decoder::new();
        decoder.set_threads(threads);
        // Kontrollsummorna kostar tid, och sänds sällan.
        decoder.verify_hash = false;
        // Hellre en skadad bild än ingen bild alls efter den.
        decoder.survive = true;
        // En beskrivning som inte är en byteström betyder längder, också
        // när den inte går att läsa: parametrarna kan stå i strömmen med.
        let stream = private.starts_with(&[0, 0, 1]) || private.starts_with(&[0, 0, 0, 1]);
        let lengths = !private.is_empty() && !stream;
        if !private.is_empty() {
            decoder.configure(private);
        }
        let decoder = Hybrid::new(decoder);
        Self { decoder, lengths, aligned: true, holding: Holding::default(), next: None, field: None, out: VecDeque::new(), ended: false }
    }

    pub fn use_card(&mut self, choice: &card::Choice) {
        self.decoder.use_card(choice);
    }

    pub fn news(&mut self) -> Option<card::Route> {
        self.decoder.news()
    }

    pub fn lost(&self) -> Option<card::Fault> {
        self.decoder.lost.clone()
    }

    /// Det filen säger om färgerna.
    pub fn describe(&mut self, colour: Option<ColourInfo>) {
        self.decoder.described = colour;
    }

    /// Anropas från en annan tråd när en bild har blivit färdig.
    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        self.decoder.set_waker(waker);
    }

    pub fn push(&mut self, packet: &Packet) {
        self.ended = false;
        if self.lengths {
            // Ett paket i Matroska och MP4 är en hel åtkomstenhet.
            self.decoder.feed(|front| {
                if packet.discontinuity {
                    front.discontinuity();
                }
                front.push_sample(&packet.data, packet.pts);
            });
            return;
        }
        // I en transportström brukar varje PES-paket hålla en hel
        // åtkomstenhet och börja med dess avgränsare. Så länge det
        // stämmer är bilden hel när paketet är slut, och behöver inte
        // vänta på nästa paket för att bli avkodad.
        let zeros = packet.data.iter().take_while(|&&b| b == 0).count();
        let delimiter = zeros >= 2 && packet.data.get(zeros) == Some(&1) && packet.data.get(zeros + 1).is_some_and(|b| b >> 1 & 63 == 35);
        self.aligned &= delimiter;
        let aligned = self.aligned;
        self.decoder.feed(|front| {
            front.push(packet);
            if aligned {
                front.end_of_access_unit();
            }
        });
    }

    pub fn finish(&mut self) {
        self.decoder.finish(|front| front.finish());
        self.ended = true;
    }

    pub fn useless(&self) -> bool {
        self.holding.useless()
    }

    /// Finns en bild att hämta utan att vänta?
    pub fn ready(&self) -> bool {
        !self.out.is_empty() || self.decoder.ready()
    }

    /// Programvaran under, för den som vill veta mer än bilderna säger.
    pub fn decoder(&mut self) -> &mut Decoder {
        &mut self.decoder.soft
    }

    /// Nästa bild i visningsordning. Med `wait` väntar den på bilder
    /// som är på gång, annars ger den bara dem som är färdiga.
    pub fn next_picture(&mut self, wait: bool) -> Option<Arc<Picture>> {
        loop {
            if let Some(picture) = self.out.pop_front() {
                return Some(Arc::new(picture));
            }
            let Some(frame) = self.decoder.next(wait) else {
                // Efter slutet får fältet aldrig sitt par.
                let lone = if self.ended { self.field.take() } else { None };
                return lone.map(|(_, lone)| Arc::new(double(lone)));
            };
            // Tiden räknas vidare också över bilder som inte visas.
            let (count, per) = frame.rate;
            let length = 90_000 * u64::from(per) / u64::from(count.max(1));
            let time = frame.time.or(self.next);
            self.next = time.map(|t| t.saturating_add(length));
            if self.decoder.moved() {
                self.holding.cut();
            }
            match self.holding.next(time, frame.broken, frame.torn) {
                Hold::Show => {}
                Hold::Wait => continue,
                Hold::Late if self.decoder.give_up() => continue,
                Hold::Late => {}
            }
            let Some(picture) = frame.picture else { continue };
            let fits = |lone: &Picture| lone.format == picture.format;
            match (frame.field, self.field.take()) {
                (Some(top), Some((first, lone))) if first != top && fits(&lone) => self.out.push_back(weave(lone, first, &picture)),
                (field, lone) => {
                    self.out.extend(lone.map(|(_, lone)| double(lone)));
                    match field {
                        Some(top) => self.field = Some((top, picture)),
                        None => self.out.push_back(picture),
                    }
                }
            }
        }
    }
}
