//! MPEG-TS (ISO 13818-1), formatet tv-sändningar kommer i.
use super::keys::{Keys, Secret};
use super::{sample_aes, Codec, AC4, Demuxer, Packet, PageKind, TextPage, Track};
use std::collections::{HashMap, VecDeque};

const PACKET: usize = 188;
const SYNC: u8 = 0x47;
/// Så många gånger får programlistan komma innan vi slutar vänta på första programmet.
const PATIENCE: u32 = 3;
/// En PES utan slut får inte äta minnet.
const MAX_PES: usize = 8 << 20;
/// Alla spår tillsammans. En tabell kan räkna upp hundratals.
const MAX_ALL: usize = 64 << 20;
/// Så många PES i rad ska se ut som AV1 innan privat data utan beskrivning räknas som det.
const SURE: usize = 3;
/// Färre låsta paket än så säger inget.
const SCRAMBLED: u32 = 20;

#[derive(Default)]
struct Pes {
    data: Vec<u8>,
    open: bool,
    lost: bool,
    /// Var i `data` något saknas.
    holes: Vec<usize>,
    /// Paket som väntar på besked om spåret är AV1.
    held: Vec<Packet>,
}

#[derive(Default)]
pub struct TsDemuxer {
    buffer: Vec<u8>,
    synced: bool,
    /// Blu-ray har fyra bytes tid mellan paketen.
    gap: usize,
    /// Så mycket av mellanrummet återstår.
    pass: usize,
    /// Programmens tabeller, i sändningens ordning.
    programs: Vec<u16>,
    /// Det valda programmets tabell: helst det första.
    pmt_pid: Option<u16>,
    /// Ett annat program, om det första aldrig kommer. Inspelningar har ofta
    /// kvar listan över alla program men bara innehållet i ett.
    spare: Option<(u16, Vec<u8>)>,
    lists: u32,
    sections: HashMap<u16, Vec<u8>>,
    counters: HashMap<u16, u8>,
    tracks: Vec<Track>,
    /// Spåren som gäller efter det som redan är läst. Läsaren stannar vid bytet,
    /// så att det gamla hinner hämtas medan de gamla spåren ännu gäller.
    next: Option<Vec<Track>>,
    /// Privat data utan beskrivning: så skriver FFmpeg AV1, och då får innehållet avgöra.
    bare: Vec<u16>,
    pes: HashMap<u16, Pes>,
    out: VecDeque<Packet>,
    secret: Option<Secret>,
    /// Bild eller ljud har kommit öppet, och så många paket som har varit låsta före det.
    clear: bool,
    locked: u32,
    /// Bytes som hoppades över för att hitta takten i strömmen.
    pub skipped: u64,
    /// Hopp i paketens räknare.
    pub losses: u64,
}

impl TsDemuxer {
    pub fn new() -> Self {
        Self::default()
    }

    /// En till som redan känner till tabellerna, för att läsa på en annan plats.
    pub(super) fn fork(&self) -> Self {
        Self {
            programs: self.programs.clone(),
            pmt_pid: self.pmt_pid,
            tracks: self.tracks.clone(),
            secret: self.secret,
            pes: self.pes.keys().map(|pid| (*pid, Pes::default())).collect(),
            ..Self::default()
        }
    }

    fn packet(&mut self, p: &[u8]) {
        let pid = u16::from(p[1] & 0x1f) << 8 | u16::from(p[2]);
        let table = self.pmt_pid.map_or_else(|| self.programs.contains(&pid), |chosen| chosen == pid);
        let wanted = pid == 0 || table || self.pes.contains_key(&pid);
        if !wanted {
            return;
        }
        if p[1] & 0x80 != 0 {
            // Mottagaren har märkt paketet som trasigt.
            self.lose(pid);
            return;
        }
        let start = p[1] & 0x40 != 0;
        let scrambled = p[3] & 0xc0 != 0;
        let has_payload = p[3] & 0x10 != 0;
        let mut at = 4;
        let mut announced = false;
        if p[3] & 0x20 != 0 {
            let length = usize::from(p[4]);
            announced = length > 0 && p[5] & 0x80 != 0;
            at = 5 + length;
        }
        if has_payload && !self.clear && self.shows_or_sounds(pid) {
            (self.clear, self.locked) = (!scrambled, self.locked.saturating_add(1));
        }
        if !has_payload || scrambled || at >= PACKET {
            return;
        }
        let counter = p[3] & 0x0f;
        if let Some(last) = self.counters.insert(pid, counter)
            && !announced
        {
            if counter == last {
                return; // Samma paket en gång till är tillåtet.
            }
            if counter != (last + 1) & 0x0f {
                self.lose(pid);
            }
        }
        let payload = &p[at..];
        if self.pes.contains_key(&pid) {
            self.pes_payload(pid, start, payload);
        } else {
            self.section_payload(pid, start, payload);
        }
    }

    /// Hör paketen till en bild eller ett ljud vi känner igen?
    fn shows_or_sounds(&self, pid: u16) -> bool {
        let text = |codec| matches!(codec, Codec::DvbSubtitle | Codec::Teletext | Codec::Pgs | Codec::Text | Codec::Unknown(_));
        self.tracks.iter().any(|t| t.id == u32::from(pid) && !text(t.codec))
    }

    fn lose(&mut self, pid: u16) {
        self.losses += 1;
        self.sections.remove(&pid);
        // Det som har kommit av en bild är värt att visa, och bilderna efter
        // den behöver den att bygga på.
        let splits = |t: &Track| matches!(t.codec, Codec::H264 | Codec::Hevc | Codec::Mpeg2Video);
        let keep = self.secret.is_none() && self.tracks.iter().any(|t| t.id == pid.into() && splits(t));
        if let Some(pes) = self.pes.get_mut(&pid) {
            if keep && pes.open && !pes.data.is_empty() {
                pes.holes.push(pes.data.len());
                return;
            }
            pes.lost = true;
            pes.open = false;
            pes.data.clear();
            pes.holes.clear();
        }
    }

    fn section_payload(&mut self, pid: u16, start: bool, mut payload: &[u8]) {
        if start {
            let pointer = usize::from(payload[0]);
            let Some(after) = payload.get(1 + pointer..) else { return };
            if let Some(section) = self.sections.get_mut(&pid) {
                section.extend_from_slice(&payload[1..1 + pointer]);
                self.sections_ready(pid);
            }
            self.sections.insert(pid, Vec::new());
            payload = after;
        }
        if let Some(section) = self.sections.get_mut(&pid) {
            section.extend_from_slice(payload);
            self.sections_ready(pid);
        }
    }

    fn sections_ready(&mut self, pid: u16) {
        loop {
            let Some(data) = self.sections.get_mut(&pid) else { return };
            if data.first() == Some(&0xff) {
                self.sections.remove(&pid); // Bara utfyllnad kvar.
                return;
            }
            if data.len() < 3 {
                return;
            }
            let length = 3 + (usize::from(data[1] & 0x0f) << 8 | usize::from(data[2]));
            if data.len() < length {
                return;
            }
            let section: Vec<u8> = data.drain(..length).collect();
            // Kortare än huvud och kontrollsumma, trasig, eller gäller inte än.
            if section.len() < 12 || crc32(&section) != 0 || section[5] & 1 == 0 {
                continue;
            }
            match section[0] {
                0 if pid == 0 => self.pat(&section),
                2 => self.program(pid, section),
                _ => {}
            }
        }
    }

    fn pat(&mut self, s: &[u8]) {
        let programs: Vec<u16> = s[8..s.len() - 4]
            .chunks_exact(4)
            .filter(|e| e[0] != 0 || e[1] != 0)
            .map(|e| u16::from(e[2] & 0x1f) << 8 | u16::from(e[3]))
            .collect();
        if programs.is_empty() {
            return;
        }
        if programs != self.programs {
            self.pmt_pid = self.pmt_pid.filter(|chosen| programs.contains(chosen));
            (self.programs, self.spare, self.lists) = (programs, None, 0);
        }
        self.lists = self.lists.saturating_add(1);
        self.settle();
    }

    fn program(&mut self, pid: u16, section: Vec<u8>) {
        if self.pmt_pid == Some(pid) || self.programs.first() == Some(&pid) {
            self.pmt_pid = Some(pid);
            self.spare = None;
            return self.pmt(&section);
        }
        let place = |pid: u16| self.programs.iter().position(|&p| p == pid);
        if self.spare.as_ref().is_none_or(|(other, _)| place(pid) <= place(*other)) {
            self.spare = Some((pid, section));
        }
        self.settle();
    }

    /// Nöjer sig med ett annat program när det första har dröjt för länge.
    fn settle(&mut self) {
        if self.pmt_pid.is_none()
            && self.lists >= PATIENCE
            && let Some((pid, section)) = self.spare.take()
        {
            self.pmt_pid = Some(pid);
            self.pmt(&section);
        }
    }

    fn pmt(&mut self, s: &[u8]) {
        let end = s.len() - 4;
        let first = 12 + (usize::from(s[10] & 0x0f) << 8 | usize::from(s[11]));
        let mut at = first;
        let bluray = registered(s[12..end].get(..at - 12).unwrap_or(&[]), b"HDMV");
        let mut tracks = Vec::new();
        self.bare.clear();
        while at + 5 <= end {
            let pid = u16::from(s[at + 1] & 0x1f) << 8 | u16::from(s[at + 2]);
            let info = usize::from(s[at + 3] & 0x0f) << 8 | usize::from(s[at + 4]);
            let descriptors = s[at + 5..end].get(..info).unwrap_or(&[]);
            let kind = if self.secret.is_some() { sample_aes::stream_type(s[at]) } else { s[at] };
            let mut track = track(pid, kind, bluray, descriptors);
            if let Codec::Unknown(number) = track.codec && track.codec_id.is_empty() {
                track.codec_id = format!("0x{number:02x}{}", registration(descriptors));
            }
            if track.codec == Codec::Unknown(0x06) && descriptors.is_empty() {
                self.bare.push(pid);
                // Det innehållet redan har visat står sig när tabellen kommer igen.
                if self.tracks.iter().any(|t| t.id == track.id && t.codec == Codec::Av1) {
                    (track.codec, track.codec_id) = (Codec::Av1, String::new());
                }
            }
            tracks.push(track);
            at += 5 + info;
        }
        // Textningen i bilden kan stå bredvid bilden eller före alla spår.
        if let Some(picture) = tracks.iter_mut().find(|t| t.codec.is_video()).filter(|t| t.pages.is_empty()) {
            picture.pages = captions(s[12..end].get(..first - 12).unwrap_or(&[]));
        }
        if tracks == self.tracks {
            return;
        }
        // Det sista i spår som slutar eller byter format hör till det gamla.
        let same = |pid: u16| {
            let find = |tracks: &[Track]| tracks.iter().find(|t| t.id == pid.into()).map(|t| t.codec);
            find(&tracks).is_some_and(|codec| find(&self.tracks) == Some(codec))
        };
        let mut ending: Vec<u16> = self.pes.keys().copied().filter(|p| !same(*p)).collect();
        ending.sort_unstable();
        for pid in ending {
            self.emit(pid);
            self.release(pid, false);
        }
        if self.out.is_empty() { self.turn(tracks) } else { self.next = Some(tracks) }
    }

    fn turn(&mut self, tracks: Vec<Track>) {
        self.pes.retain(|pid, _| tracks.iter().any(|t| t.id == u32::from(*pid)));
        for track in &tracks {
            self.pes.entry(track.id as u16).or_default();
        }
        self.tracks = tracks;
    }

    /// Läser det som blev kvar efter ett byte av spår.
    fn catch_up(&mut self) {
        while self.next.is_some() {
            self.push(&[]);
        }
    }

    fn pes_payload(&mut self, pid: u16, start: bool, payload: &[u8]) {
        if start {
            self.emit(pid);
        }
        let Some(pes) = self.pes.get_mut(&pid) else { return };
        if start {
            pes.open = true;
        }
        if !pes.open {
            return;
        }
        let before = pes.data.len() >> 16;
        pes.data.extend_from_slice(payload);
        // Summan räknas bara när ett spår har vuxit en bit.
        let grown = pes.data.len() >> 16 > before;
        let crowded = grown && self.pes.values().map(|p| p.data.len()).sum::<usize>() > MAX_ALL;
        let Some(pes) = self.pes.get_mut(&pid) else { return };
        if pes.data.len() > MAX_PES || crowded {
            pes.data = Vec::new();
            pes.holes.clear();
            pes.open = false;
            pes.lost = true;
            return;
        }
        // Ljud säger hur långt det är: lämna ut det direkt i stället för att
        // vänta på nästa, så att ljudet kommer i gång tidigare.
        if pes.data.len() >= 6 {
            let length = usize::from(pes.data[4]) << 8 | usize::from(pes.data[5]);
            if length > 0 && pes.data.len() >= 6 + length {
                pes.data.truncate(6 + length);
                self.emit(pid);
            }
        }
    }

    fn emit(&mut self, pid: u16) {
        let Some(pes) = self.pes.get_mut(&pid) else { return };
        pes.open = false;
        let mut data = std::mem::take(&mut pes.data);
        let holes = std::mem::take(&mut pes.holes);
        if data.is_empty() {
            return;
        }
        let whole = |header: usize| holes.first().is_none_or(|&hole| hole > header);
        let Some((pts, ahead, header)) = pes_header(&data).filter(|h| whole(h.2)) else {
            pes.lost = true;
            return;
        };
        // FFmpeg ger AV1 samma nummer i PES som annan bild.
        let picture = data[3] & 0xf0 == 0xe0;
        // Efter luckan går inget att tolka förrän nästa enhet börjar.
        for &hole in holes.iter().rev() {
            let next = data[hole..].windows(3).position(|w| w == [0, 0, 1]).map_or(data.len(), |at| hole + at);
            data.drain(hole..next);
        }
        let torn = !holes.is_empty();
        data.drain(..header);
        let discontinuity = std::mem::take(&mut pes.lost);
        let codec = self.tracks.iter().find(|t| t.id == pid.into()).map(|t| t.codec);
        if let Some((secret, codec)) = self.secret.as_ref().zip(codec) {
            sample_aes::open(codec, secret, &mut data);
        }
        // Paketen väntar medan de ser ut som AV1, tills tillräckligt många i rad har gjort det.
        let fits = picture && codec == Some(Codec::Unknown(0x06)) && self.bare.contains(&pid) && like_av1(&data);
        pes.held.push(Packet { track: pid.into(), pts, ahead, discontinuity, torn, data, ..Packet::default() });
        if !fits || pes.held.len() >= SURE {
            self.release(pid, fits);
        }
    }

    /// Lämnar ut paketen som väntade. Med `sure` har de visat att spåret är AV1.
    fn release(&mut self, pid: u16, sure: bool) {
        let Some(pes) = self.pes.get_mut(&pid) else { return };
        // En ensam OBU utan storleksfält säger för lite: något av paketen ska börja med ett.
        let sure = sure && pes.held.iter().any(|p| p.data.first().is_some_and(|b| b & 2 != 0));
        let mut codec = None;
        if let Some(track) = self.tracks.iter_mut().find(|t| t.id == pid.into()) {
            if sure && track.codec == Codec::Unknown(0x06) && self.bare.contains(&pid) {
                (track.codec, track.codec_id) = (Codec::Av1, String::new());
            }
            codec = Some(track.codec);
        }
        for mut packet in pes.held.drain(..) {
            if codec == Some(Codec::Av1) {
                (packet.data, packet.keyframe) = av1(&packet.data);
            }
            self.out.push_back(packet);
        }
    }
}

impl Demuxer for TsDemuxer {
    fn push(&mut self, data: &[u8]) {
        self.buffer.extend_from_slice(data);
        if let Some(tracks) = self.next.take() {
            self.turn(tracks);
        }
        let buffer = std::mem::take(&mut self.buffer);
        let mut at = 0;
        while self.next.is_none() {
            let passed = self.pass.min(buffer.len() - at);
            at += passed;
            self.pass -= passed;
            if at + PACKET > buffer.len() {
                break;
            }
            if buffer[at] != SYNC {
                self.synced = false;
            } else if !self.synced {
                // 0x47 finns även inuti data: nästa paket måste stämma också.
                match buffer.get(at + PACKET) {
                    Some(&SYNC) => (self.synced, self.gap) = (true, 0),
                    // Det är ovanligare, så då ska även det tredje stämma.
                    Some(_) => match [1, 2].map(|n| buffer.get(at + n * (PACKET + 4))) {
                        [Some(&SYNC), Some(&SYNC)] => (self.synced, self.gap) = (true, 4),
                        [Some(&SYNC), None] | [None, _] => break,
                        _ => {}
                    },
                    None => break,
                }
            }
            if self.synced {
                self.packet(&buffer[at..at + PACKET]);
                at += PACKET;
                self.pass = self.gap;
            } else {
                self.skipped += 1;
                at += 1;
            }
        }
        self.buffer = buffer[at..].to_vec();
    }

    fn finish(&mut self) {
        self.catch_up();
        let rest = std::mem::take(&mut self.buffer);
        if rest.len() == PACKET && rest[0] == SYNC {
            self.packet(&rest);
        }
        let mut pids: Vec<u16> = self.pes.keys().copied().collect();
        pids.sort_unstable();
        for pid in pids {
            self.emit(pid);
            // Mer kommer inte: det som har sett ut som AV1 hittills får räcka.
            self.release(pid, true);
        }
    }

    fn discontinuity(&mut self) {
        if let Some(tracks) = self.next.take() {
            self.turn(tracks);
        }
        self.buffer.clear();
        self.pass = 0;
        self.synced = false;
        self.sections.clear();
        self.counters.clear();
        for pes in self.pes.values_mut() {
            *pes = Pes { lost: true, ..Pes::default() };
        }
    }

    fn boundary(&mut self) {
        self.catch_up();
        // Räknarna får börja om, men en bild eller ett ljud kan fortsätta.
        let rest = std::mem::take(&mut self.buffer);
        if rest.len() == PACKET && rest[0] == SYNC {
            self.packet(&rest);
        }
        self.pass = 0;
        self.counters.clear();
    }

    fn keys(&mut self, _: &Keys, listed: Option<Secret>) {
        if self.secret != listed {
            // Det som är på väg är låst med den gamla nyckeln.
            let mut pids: Vec<u16> = self.pes.keys().copied().collect();
            pids.sort_unstable();
            pids.into_iter().for_each(|pid| self.emit(pid));
            self.secret = listed;
        }
    }

    fn is_scrambled(&self) -> bool {
        !self.clear && self.locked >= SCRAMBLED
    }

    fn key(&self, _: bool) -> Option<[u8; 16]> {
        self.secret.map(|s| s.key)
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.out.pop_front()
    }

    fn tracks(&self) -> &[Track] {
        &self.tracks
    }
}

/// Står det här namnet bland beskrivningarna?
fn registered(mut descriptors: &[u8], name: &[u8]) -> bool {
    while let [tag, length, rest @ ..] = descriptors {
        let (body, after) = rest.split_at_checked(usize::from(*length)).unwrap_or((rest, &[]));
        if *tag == 5 && body.starts_with(name) {
            return true;
        }
        descriptors = after;
    }
    false
}

/// Registreringens fyra bokstäver, med ett mellanslag före.
fn registration(mut descriptors: &[u8]) -> String {
    while let [tag, length, rest @ ..] = descriptors {
        let (body, after) = rest.split_at_checked(usize::from(*length)).unwrap_or((rest, &[]));
        if let (0x05, Some(name)) = (tag, body.first_chunk::<4>()) {
            return format!(" {}", name.escape_ascii());
        }
        descriptors = after;
    }
    String::new()
}

/// På Blu-ray betyder en del nummer något annat.
pub(super) fn track(pid: u16, stream_type: u8, bluray: bool, mut descriptors: &[u8]) -> Track {
    let codec = match stream_type {
        0x01 | 0x02 => Codec::Mpeg2Video,
        0x03 | 0x04 => Codec::MpegAudio,
        0x0f => Codec::Aac,
        0x10 => Codec::Mpeg4,
        0x11 => Codec::AacLatm,
        0x1b => Codec::H264,
        0x24 => Codec::Hevc,
        // SMPTE RP 227.
        0xea => Codec::Vc1,
        0x80 if bluray => Codec::Pcm { big_endian: true, float: false },
        0x81 => Codec::Ac3,
        // Blu-ray, där vanlig AC-3 ligger inblandad.
        0x83 => Codec::TrueHd,
        0x87 => Codec::Eac3,
        0x85 | 0x86 if bluray => Codec::Dts,
        // Även FFmpeg skriver 0x82 i filer som inte är från Blu-ray.
        0x82 | 0x8a => Codec::Dts,
        other => Codec::Unknown(other),
    };
    let mut track = Track::new(pid.into(), codec);
    let mut left = descriptors;
    let mut enhances = false;
    while let [tag, length, rest @ ..] = left {
        let (body, after) = rest.split_at_checked(usize::from(*length)).unwrap_or((rest, &[]));
        match (tag, body) {
            // ISO 13818-1, 2.6.18: språk, och 3 för syntolkning.
            (0x0a, [_, _, _, kind, ..]) => {
                track.language = track.language.or(language(body));
                track.described |= *kind == 3;
            }
            // EN 300 468, 6.4.11: extra ljud, och 1 för syntolkning.
            (0x7f, [0x06, what, ..]) => track.described |= what >> 2 & 0x1f == 1,
            // Dolby, "Dolby Vision streams within the MPEG-2 transport stream format", 3.
            (0xb0, config) if codec == Codec::Hevc => enhances |= super::only_enhances(config),
            _ => {}
        }
        left = after;
    }
    if enhances {
        track.enhance();
        return track;
    }
    if codec.is_video() {
        track.pages = captions(descriptors);
    }
    if let Codec::Pcm { .. } = codec {
        track.private = crate::audio::pcm::BLURAY.to_vec();
    }
    if stream_type != 0x06 {
        return track;
    }
    let dovi = registered(descriptors, b"DOVI");
    // Europeisk tv lägger Dolby och text som privat data med en beskrivning.
    while let [tag, length, rest @ ..] = descriptors {
        let (body, after) = rest.split_at_checked(usize::from(*length)).unwrap_or((rest, &[]));
        let found = match tag {
            // AOMedia, "Carriage of AV1 in MPEG-2 TS", 2.1 och 2.2.
            0x05 if body.starts_with(b"AV01") => Codec::Av1,
            0x80 if track.codec == Codec::Av1 => Codec::Av1,
            // Bild som bara går att visa som Dolby Vision. Profilen är de sju första bitarna efter versionen.
            0xb0 if dovi && matches!(body, [_, _, profile, ..] if matches!(profile >> 1, 4 | 5 | 7 | 8)) => Codec::Hevc,
            0x05 if body.starts_with(b"Opus") => Codec::Opus,
            0x05 if matches!(body, [b'D', b'T', b'S', b'1'..=b'3', ..]) => Codec::Dts,
            0x7b => Codec::Dts,
            0x6a => Codec::Ac3,
            0x7a => Codec::Eac3,
            // ATSC A/342-2 och EN 300 468, bilaga D.7: registreringen, eller en beskrivning i tillägget.
            // Vi kan inte spela det, men den som tittar ska få veta vad det är.
            0x05 if body.starts_with(b"AC-4") => {
                track.codec_id = AC4.into();
                Codec::Unknown(stream_type)
            }
            0x7f if body.first() == Some(&0x15) => {
                track.codec_id = AC4.into();
                Codec::Unknown(stream_type)
            }
            0x56 => Codec::Teletext,
            0x59 => Codec::DvbSubtitle,
            0x7f if track.codec == Codec::Opus => Codec::Opus,
            _ => Codec::Unknown(stream_type),
        };
        if track.codec == Codec::Unknown(stream_type) {
            track.codec = found;
        }
        if track.codec == found {
            match tag {
                0x56 => track.pages.extend(body.chunks_exact(5).map(teletext_page)),
                0x59 => track.pages.extend(body.chunks_exact(8).map(dvb_page)),
                // En utökad beskrivning, som för Opus säger hur kanalerna ligger.
                0x7f if body.first() == Some(&0x80) => track.private = body[1..].to_vec(),
                // Samma fyra byte som början av av1C i MP4, utom två bitar om HDR som är lediga där.
                0x80 if found == Codec::Av1 && matches!(body, [0x81, _, _, _, ..]) => {
                    track.private = vec![body[0], body[1], body[2], body[3] & 0x1f];
                }
                _ => {}
            }
        }
        descriptors = after;
    }
    if track.codec == Codec::Opus && track.private.is_empty() {
        track.private = vec![2];
    }
    track.language = track.pages.iter().find_map(|p| p.language.clone()).or(track.language);
    track
}

/// Vilka textningar som finns i bilden: caption_service_descriptor, ATSC A/65, 6.9.2.
fn captions(mut descriptors: &[u8]) -> Vec<TextPage> {
    let mut pages: Vec<TextPage> = Vec::new();
    while let [tag, length, rest @ ..] = descriptors {
        let (body, after) = rest.split_at_checked(usize::from(*length)).unwrap_or((rest, &[]));
        if let (0x86, Some((count, body))) = (tag, body.split_first()) {
            for d in body.chunks_exact(6).take(usize::from(count & 0x1f)) {
                let digital = d[3] & 0x80 != 0;
                // Rad 21 säger bara vilket fält det är.
                let number = if digital { d[3] & 0x3f } else { 1 + 2 * (d[3] & 1) };
                let kind = PageKind::Caption { digital, number };
                if number > 0 && !pages.iter().any(|p| p.kind == kind) {
                    pages.push(TextPage { language: language(d), hearing_impaired: true, kind });
                }
            }
        }
        descriptors = after;
    }
    pages
}

/// EN 300 468, 6.2.43.
fn teletext_page(d: &[u8]) -> TextPage {
    let magazine = if d[3] & 7 == 0 { 8 } else { d[3] & 7 };
    let kind = d[3] >> 3;
    TextPage {
        language: language(d),
        hearing_impaired: kind == 5,
        kind: PageKind::Teletext { magazine, page: d[4], subtitle: matches!(kind, 2 | 5) },
    }
}

/// EN 300 468, 6.2.41.
fn dvb_page(d: &[u8]) -> TextPage {
    let id = |at: usize| u16::from_be_bytes([d[at], d[at + 1]]);
    TextPage {
        language: language(d),
        hearing_impaired: d[3] & 0xf0 == 0x20,
        kind: PageKind::Dvb { composition: id(4), ancillary: id(6) },
    }
}

fn language(d: &[u8]) -> Option<String> {
    let text: String = d[..3].iter().map(|&b| char::from(b.to_ascii_lowercase())).collect();
    (text.bytes().all(|b| b.is_ascii_lowercase()) && text != "und").then_some(text)
}

/// Tiden, hur långt före den som biten ska avkodas, och var innehållet börjar.
pub(super) type PesHead = (Option<u64>, Option<u64>, usize);

/// En tid på 33 bitar, med en etta efter varje del.
pub(super) fn time(d: &[u8]) -> u64 {
    u64::from(d[0] >> 1 & 7) << 30 | u64::from(d[1]) << 22 | u64::from(d[2] >> 1) << 15 | u64::from(d[3]) << 7 | u64::from(d[4] >> 1)
}

pub(super) fn pes_header(d: &[u8]) -> Option<PesHead> {
    if d.len() < 9 || d[..3] != [0, 0, 1] || d[6] & 0xc0 != 0x80 {
        return None;
    }
    let header = 9 + usize::from(d[8]);
    if d.len() < header {
        return None;
    }
    let pts = (d[7] & 0x80 != 0 && header >= 14).then(|| time(&d[9..]));
    // Längre än så är tiden trasig.
    let ahead = pts.filter(|_| d[7] & 0xc0 == 0xc0 && header >= 19).map(|pts| pts.wrapping_sub(time(&d[14..])) % (1 << 33));
    Some((pts, ahead.filter(|&a| a < 10 * 90_000), header))
}

/// En OBU i början av `data` (AV1, 5.3): sorten, var innehållet börjar och var den
/// slutar. Utan storleksfält räcker den till slutet.
fn obu(data: &[u8]) -> Option<(u8, usize, usize)> {
    let first = *data.first()?;
    // Efter den första byten kan en om lager följa.
    let mut at = 1 + usize::from(first >> 2 & 1);
    let mut size = data.len().checked_sub(at)? as u64;
    if first & 2 != 0 {
        size = 0;
        // leb128 (4.10.5): sju bitar i taget, högst åtta byte.
        for shift in (0..56).step_by(7) {
            let byte = *data.get(at)?;
            at += 1;
            size |= u64::from(byte & 0x7f) << shift;
            if byte < 0x80 {
                break;
            }
        }
    }
    let end = at.checked_add(usize::try_from(size).ok()?)?;
    // Den första biten är förbjuden.
    (first < 0x80 && end <= data.len()).then_some((first >> 3, at, end))
}

/// Ser innehållet i en PES ut som AV1 från FFmpeg? Då är det hela OBU:er och
/// inget annat, med minst ett bildhuvud. Kommer bilden från kodaren står en
/// temporal delimiter först. Ur MP4 och Matroska står ingen, och där får den
/// sista OBU:n sakna storleksfält.
fn like_av1(mut data: &[u8]) -> bool {
    let (mut first, mut picture) = (true, false);
    while let Some((kind, _, end)) = obu(data) {
        let known = match kind {
            2 => first && end == 2,
            1 | 3..=7 | 15 => true,
            _ => false,
        };
        // Den lediga biten ska vara noll.
        if !known || data[0] & 1 != 0 {
            return false;
        }
        picture |= matches!(kind, 3 | 6);
        (first, data) = (false, &data[end..]);
    }
    picture && data.is_empty()
}

/// AV1 ur en PES som OBU:er med storleksfält, och om ett sekvenshuvud är med: där
/// kan en avkodare börja. Enligt AOMedias "Carriage of AV1 in MPEG-2 TS" (3.2)
/// står 00 00 01 före varje OBU, och efter två nollor inuti den är en trea
/// inskjuten. FFmpeg skriver OBU:erna som de är.
fn av1(data: &[u8]) -> (Vec<u8>, bool) {
    let mut out = Vec::with_capacity(data.len());
    let zeros = data.iter().take_while(|&&b| b == 0).count();
    if zeros < 2 || data.get(zeros) != Some(&1) {
        let key = obus(data, &mut out);
        return (out, key);
    }
    let (mut unit, mut zeros, mut key) = (Vec::new(), 0, false);
    for &byte in data {
        if zeros >= 2 && byte == 1 {
            // De två sista nollorna hörde till startkoden.
            unit.truncate(unit.len() - 2);
            key |= obus(&unit, &mut out);
            unit.clear();
        } else if zeros < 2 || byte != 3 {
            unit.push(byte);
        }
        zeros = if byte == 0 { zeros + 1 } else { 0 };
    }
    key |= obus(&unit, &mut out);
    (out, key)
}

/// Lägger OBU:erna i `unit` sist i `out`, alla med storleksfält. Sant om ett
/// sekvenshuvud är med.
fn obus(mut unit: &[u8], out: &mut Vec<u8>) -> bool {
    let mut key = false;
    // En nolla där en OBU skulle börja är utfyllnad.
    while let Some((kind, at, end)) = obu(unit).filter(|_| unit[0] != 0) {
        key |= kind == 1;
        out.push(unit[0] | 2);
        out.extend_from_slice(&unit[1..at]);
        if unit[0] & 2 == 0 {
            let mut size = end - at;
            while size > 0x7f {
                out.push(size as u8 | 0x80);
                size >>= 7;
            }
            out.push(size as u8);
        }
        out.extend_from_slice(&unit[at..end]);
        unit = &unit[end..];
    }
    key
}

/// Noll när summan sist i `data` stämmer.
pub(crate) fn crc32(data: &[u8]) -> u32 {
    data.iter().fold(0xffff_ffff, |crc, &byte| {
        (0..8).fold(crc ^ u32::from(byte) << 24, |c, _| {
            if c & 0x8000_0000 != 0 { c << 1 ^ 0x04c1_1db7 } else { c << 1 }
        })
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn table(pid: u16, counter: u8, id: u8, body: &[u8]) -> Vec<u8> {
        let length = body.len() + 9;
        let mut section = vec![id, 0xb0, length as u8, 0, 1, 0xc1, 0, 0];
        section.extend_from_slice(body);
        section.extend(crc32(&section).to_be_bytes());
        let mut packet = vec![SYNC, 0x40 | (pid >> 8) as u8, pid as u8, 0x10 | counter & 0x0f, 0];
        packet.extend(section);
        packet.resize(PACKET, 0xff);
        packet
    }

    fn pat(counter: u8) -> Vec<u8> {
        table(0, counter, 0, &[0, 1, 0xe1, 0, 0, 2, 0xe2, 0, 0, 3, 0xe3, 0])
    }

    /// Ett program med ett enda ljudspår.
    fn pmt(pid: u16, counter: u8, track: u8) -> Vec<u8> {
        table(pid, counter, 2, &[0xe0, track, 0xf0, 0, 0x03, 0xe0, track, 0xf0, 0])
    }

    fn tracks(packets: &[Vec<u8>]) -> Vec<u32> {
        let mut demuxer = TsDemuxer::new();
        packets.iter().for_each(|p| demuxer.push(p));
        demuxer.finish();
        demuxer.tracks().iter().map(|t| t.id).collect()
    }

    /// En bild utan längd, som i sändningar: den slutar när nästa börjar.
    fn picture(counter: u8, byte: u8) -> Vec<u8> {
        let mut packet = vec![SYNC, 0x41, 0, 0x10 | counter, 0, 0, 1, 0xe0, 0, 0, 0x80, 0, 0];
        packet.resize(PACKET, byte);
        packet
    }

    #[test]
    fn det_sista_fore_ett_byte_hor_till_det_gamla() {
        let list = table(0, 0, 0, &[0, 1, 0xe1, 1]);
        let kind = |counter, kind| table(0x101, counter, 2, &[0xe1, 0, 0xf0, 0, kind, 0xe1, 0, 0xf0, 0]);
        let all = [list, kind(0, 2), picture(0, 1), picture(1, 2), kind(1, 0x1b), picture(2, 3), picture(3, 4), kind(2, 0x24), picture(4, 5)].concat();
        // Hur mycket som än kommer på en gång har varje bild sitt eget format.
        for size in [1, 188, 1000, all.len()] {
            let mut demuxer = TsDemuxer::new();
            let mut seen = Vec::new();
            let mut take = |d: &mut TsDemuxer| while let Some(p) = d.next_packet() { seen.push((d.tracks()[0].codec, p.data[0])) };
            for part in all.chunks(size) {
                demuxer.push(part);
                take(&mut demuxer);
            }
            for _ in 0..2 {
                demuxer.push(&[]);
                take(&mut demuxer);
            }
            demuxer.finish();
            take(&mut demuxer);
            let [a, b, c] = [Codec::Mpeg2Video, Codec::H264, Codec::Hevc];
            assert_eq!(seen, [(a, 1), (a, 2), (b, 3), (b, 4), (c, 5)], "{size}");
        }
    }

    #[test]
    fn helt_last_ar_inte_samma_som_last_ibland() {
        let list = table(0, 0, 0, &[0, 1, 0xe1, 1]);
        // Bild, ljud och text på 0x100, 0x102 och 0x103.
        let map = table(0x101, 0, 2, &[0xe1, 0, 0xf0, 0, 0x1b, 0xe1, 0, 0xf0, 0, 0x03, 0xe1, 2, 0xf0, 0, 0x06, 0xe1, 3, 0xf0, 2, 0x56, 0]);
        let packet = |pid: u8, counter: usize, locked: bool| {
            let mut packet = picture(counter as u8 & 15, 7);
            (packet[2], packet[3]) = (pid, packet[3] | if locked { 0x80 } else { 0 });
            packet
        };
        let ends = |open: &dyn Fn(u8, usize) -> bool| {
            let mut demuxer = TsDemuxer::new();
            demuxer.push(&[list.clone(), map.clone()].concat());
            for n in 0..40 {
                [0, 2, 3].iter().for_each(|pid| demuxer.push(&packet(*pid, n, !open(*pid, n))));
            }
            demuxer.is_scrambled()
        };
        assert!(ends(&|_, _| false));
        assert!(ends(&|pid, _| pid == 3), "öppen text räcker inte");
        assert!(!ends(&|pid, _| pid == 2), "ljudet är öppet");
        assert!(!ends(&|_, n| n > 30), "låst bara i början");
        assert!(!ends(&|_, n| n < 2), "låst efter ett tag");
        assert!(!TsDemuxer::new().is_scrambled());
    }

    #[test]
    fn sprak_och_syntolkning() {
        let get = |stream_type, d: &[u8]| {
            let t = track(100, stream_type, false, d);
            (t.codec, t.language, t.described)
        };
        let swe = Some("swe".to_string());
        assert_eq!(get(3, &[0x52, 1, 7, 0x0a, 4, b's', b'w', b'e', 0]), (Codec::MpegAudio, swe.clone(), false));
        assert_eq!(get(6, &[0x0a, 4, b's', b'w', b'e', 3, 0x6a, 1, 0]), (Codec::Ac3, swe.clone(), true));
        assert_eq!(get(0x0f, &[0x7f, 5, 6, 0b1000_0101, b's', b'w', b'e', 0x0a, 4, b's', b'w', b'e', 0]), (Codec::Aac, swe, true));
        assert_eq!(get(3, &[0x0a, 200, 1]), (Codec::MpegAudio, None, false));
    }

    #[test]
    fn textningen_i_bilden_star_i_tabellen() {
        let d = [0x86, 19, 0xe3, b's', b'p', b'a', 0x7f, 0x3f, 0xff, b'e', b'n', b'g', 0xc1, 0x3f, 0xff, b'e', b'n', b'g', 0x7e, 0x3f, 0xff];
        let page = |language: &str, digital, number| TextPage {
            language: Some(language.into()), hearing_impaired: true, kind: PageKind::Caption { digital, number },
        };
        let right = [page("spa", false, 3), page("eng", true, 1), page("eng", false, 1)];
        assert_eq!(track(100, 0x1b, false, &d).pages, right);
        assert_eq!(track(100, 0x81, false, &d).pages, [], "bara för bild");
        assert!((0..d.len()).all(|end| track(100, 0x1b, false, &d[..end]).pages.len() <= 3));
        // Före alla spår i tabellen, som en del sändare gör.
        let mut body = vec![0xe0, 0x21, 0xf0, 21];
        body.extend(d);
        body.extend([0x1b, 0xe0, 0x21, 0xf0, 0]);
        let mut demuxer = TsDemuxer::new();
        [pat(0), table(0x100, 0, 2, &body)].iter().for_each(|p| demuxer.push(p));
        demuxer.finish();
        assert_eq!(demuxer.tracks()[0].pages, right);
    }

    #[test]
    fn dolby_vision_i_tabellen() {
        // Version 1.0, sedan profil, nivå 6, RPU, lager ovanpå och bas. Utan bas står också var den finns.
        let about = |profile: u8, flags: u8| [&[0xb0, 7, 1, 0, profile << 1, 6 << 3 | flags][..], &[0x20, 0, 0x60]].concat();
        let get = |kind, d: &[u8]| {
            let t = track(100, kind, false, d);
            (t.codec, t.codec_id)
        };
        let shown = (Codec::Hevc, String::new());
        assert_eq!(get(0x24, &about(8, 5)), shown);
        assert_eq!(get(0x24, &about(7, 7)), shown, "båda lagren i samma spår");
        assert_eq!(get(0x24, &about(7, 6)), (Codec::Unknown(0), crate::demux::ENHANCEMENT.into()));
        // Bara som Dolby Vision: privat data med Dolbys namn.
        let named = [&[0x05, 4, b'D', b'O', b'V', b'I'][..], &about(5, 5)].concat();
        assert_eq!(get(6, &named), shown);
        assert_eq!(get(6, &about(5, 5)).0, Codec::Unknown(6), "utan namnet kan det vara vad som helst");
        assert!((0..named.len()).all(|end| matches!(get(6, &named[..end]).0, Codec::Hevc | Codec::Unknown(6))));
    }

    #[test]
    fn registreringen_hittas_bland_beskrivningarna() {
        assert_eq!(registration(&[0x52, 1, 7, 0x05, 4, b'H', b'E', b'V', b'X']), " HEVX");
        assert_eq!(registration(&[0x05, 2, b'H', b'E']), "");
        assert_eq!(registration(&[0x05, 200, b'V', b'C', b'-', b'1']), " VC-1");
    }

    #[test]
    fn forsta_programmet_som_finns_valjs() {
        // Det första vinner även när ett annat hinner före.
        assert_eq!(tracks(&[pat(0), pmt(0x200, 0, 0x22), pat(1), pmt(0x100, 0, 0x21), pat(2), pat(3)]), [0x21]);
        // Finns det inte duger nästa i listan, men först efter en stund.
        let mut packets = vec![pat(0), pmt(0x300, 0, 0x23), pat(1), pmt(0x200, 0, 0x22)];
        assert_eq!(tracks(&packets), []);
        packets.push(pat(2));
        assert_eq!(tracks(&packets), [0x22]);
        // Sedan byts det inte, för då skulle bilden hoppa.
        packets.extend([pmt(0x100, 0, 0x21), pmt(0x300, 1, 0x23), pat(3)]);
        assert_eq!(tracks(&packets), [0x22]);
    }

    /// Tv lägger AC-4 som privat data med en av två beskrivningar.
    #[test]
    fn ac4_ur_beskrivningen() {
        let list = table(0, 0, 0, &[0, 1, 0xe1, 1]);
        let codec = |kind: u8, words: &[u8]| {
            let head = [0xe1, 0, 0xf0, 0, kind, 0xe1, 2, 0xf0, words.len() as u8];
            let mut demuxer = TsDemuxer::new();
            demuxer.push(&[list.clone(), table(0x101, 0, 2, &[&head, words].concat())].concat());
            (demuxer.tracks()[0].codec, demuxer.tracks()[0].codec_id.clone(), demuxer.tracks()[0].language.clone())
        };
        let swedish = Some("swe".to_owned());
        assert_eq!(codec(6, &[5, 4, b'A', b'C', b'-', b'4']), (Codec::Unknown(6), AC4.to_owned(), None));
        assert_eq!(codec(6, &[0x0a, 4, b's', b'w', b'e', 0, 0x7f, 2, 0x15, 0]), (Codec::Unknown(6), AC4.to_owned(), swedish));
        assert_ne!(codec(6, &[0x7f, 2, 0x14, 0]).1, AC4);
    }
}
