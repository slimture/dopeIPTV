//! Högsta bildhöjd när huvudlistan inte säger hur hög bilden är. Då syns det först i
//! början av bitarna, och är den för hög tas en annan variant innan något har lämnats.
use super::{Chunk, Client, Hls, Variant, is_over, rank, worth};
use crate::demux::keys::{Keys, Secret};
use crate::demux::{Demuxer, auto::Auto};
use crate::record::Peek;

/// Så mycket av en bit läses för att hitta höjden, först och som mest.
pub(super) const LOOK: usize = 32 << 10;
pub(super) const MOST_LOOK: usize = 512 << 10;
/// Så många bitar per punkt i bredbild har en variant som mest, ungefär. En gissning,
/// som bara avgör var letandet börjar.
const PER_POINT: u64 = 6;

/// Höjden på bilden, ur huvudet eller början av en bit.
pub(super) fn of(data: &[u8], secret: Option<Secret>) -> Option<u32> {
    let mut demuxer = Auto::new(None, Keys::default());
    demuxer.unlock(secret);
    demuxer.push(data);
    demuxer.finish();
    let tracks = demuxer.tracks().to_vec();
    let known = |height: u32| (height > 0).then_some(height);
    let mut pictures = tracks.iter().filter(|t| t.codec.is_video());
    if let Some(height) = pictures.clone().find_map(|t| known(t.video?.height)) {
        return Some(height);
    }
    let track = pictures.next()?;
    let mut peek = Peek::new(track)?;
    while let Some(packet) = demuxer.next_packet() {
        if packet.track == track.id {
            peek.take(packet);
            if let Some(height) = peek.video.and_then(|v| known(v.height)) {
                return Some(height);
            }
        }
    }
    None
}

/// Den tyngsta varianten som troligen är låg nog, bland dem som inte säger det själva.
pub(super) fn guess(variants: &[&Variant], most: u32) -> usize {
    let most = u64::from(most);
    let fits = |v: &&Variant| v.height > 0 || rank(v) <= most * most * 16 / 9 * PER_POINT;
    variants.iter().position(fits).unwrap_or(variants.len().saturating_sub(1))
}

impl Hls {
    /// Måste höjden sökas i biten som ska hämtas nu?
    pub(super) fn must_look(&self, client: &Client) -> bool {
        let options = &client.options;
        self.at == 0 && self.lanes[0].given == 0 && options.max_height.is_some() && !options.only_sound
            && self.variants.get(self.variant).is_some_and(|v| v.height == 0 && !self.seen.contains(&v.uri))
    }

    /// Så hög är varianten vi läser, om det gick att se. Sant när en annan ska hämtas i stället.
    pub(super) fn is_turned_down(&mut self, client: &mut Client, height: Option<u32>) -> bool {
        let now = self.variant;
        self.seen.push(self.variants[now].uri.clone());
        let Some(height) = height else { return false };
        self.variants[now].height = height;
        if !is_over(&client.options, &self.variants[now]) {
            return false;
        }
        // De tyngre är minst lika höga.
        let rate = self.variants[now].bandwidth;
        self.variants.iter_mut().filter(|v| v.height == 0 && v.bandwidth >= rate).for_each(|v| v.height = height);
        let this = &self.variants[now];
        let all = || self.variants.iter().enumerate().filter(|(at, v)| *at != now && worth(v) >= worth(this) && self.heard(*at));
        let best = all().filter(|(_, v)| !is_over(&client.options, v)).max_by_key(|(_, v)| rank(v));
        let lightest = || all().filter(|(_, v)| v.bandwidth < rate).min_by_key(|(_, v)| v.bandwidth);
        let Some((to, _)) = best.or_else(lightest) else { return false };
        client.close();
        self.open = None;
        if self.say.contains(&Chunk::New) {
            self.say.retain(|c| *c != Chunk::New);
            self.parts.pop();
        }
        self.change(client, to);
        self.quality.renew = self.begun;
        true
    }
}
