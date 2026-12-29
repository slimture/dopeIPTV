//! HTTP/1.1 (RFC 9110 och 9112): hämta, och inget annat. Klienten har högst
//! en förbindelse, för många tv-konton tillåter bara en.
use super::cancel::Cancel;
use super::error::{Cause, Error, Kind};
use super::login::Login;
use super::icy::Icy;
use super::patience::Servers;
use super::simulate::Simulation;
use super::socket::{Socket, Stream};
use super::tls::{self, Tls};
use super::url::Url;
use crate::protect::{Licensing, Vault};
use std::collections::VecDeque;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const MAX_HEAD: usize = 64 << 10;
const MAX_FIELDS: usize = 200;
const MAX_REDIRECTS: usize = 10;
/// Så många servrars sätt att logga in kommer vi ihåg.
const MAX_LOGINS: usize = 8;
const MAX_CHUNK_LINE: usize = 4 << 10;
/// Så länge får sidan som förklarar ett nej ta.
const PAGE_TIME: Duration = Duration::from_millis(300);
const BUFFER: usize = 32 << 10;

/// Hur bild och ljud kommer i RTSP.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Transport {
    /// På samma förbindelse, och med UDP när servern inte kan det.
    #[default]
    Auto,
    Tcp,
    Udp,
}

#[derive(Clone)]
pub struct Options {
    pub user_agent: String,
    /// Egna rader. Inloggning och kakor följer inte med till en annan dator.
    pub headers: Vec<(String, String)>,
    pub connect_timeout: Duration,
    /// Så länge får servern fundera på sitt svar.
    pub response_timeout: Duration,
    /// Så länge får det vara tyst mitt i, innan strömmen räknas som bruten.
    pub silence: Duration,
    /// Väntetiderna mellan försök gånger det här. Bara testerna har skäl att ändra den.
    pub waits: f32,
    /// HLS: ta inte en variant med högre takt än så, i bitar per sekund.
    pub max_bitrate: Option<u64>,
    /// HLS och DASH: ta inte en högre bild än så, om det finns någon annan.
    pub max_height: Option<u32>,
    /// Protokollen som får följas när svaret är en lista som pekar vidare.
    pub follow: Vec<String>,
    /// Av: det första felet sägs direkt, i stället för att vi försöker igen.
    pub reconnect: bool,
    /// HLS och DASH: så många bitar per sekund klarade nätet förra gången, så
    /// att den första varianten blir rätt.
    pub expected: Option<u64>,
    /// Språken på ljudet, i den ordning de önskas, när det ligger för sig.
    pub languages: Vec<String>,
    /// Bilden behövs inte: hämta bara ljudet, när det ligger för sig.
    pub only_sound: bool,
    /// Så många bytes av en sändning sparas, för paus och spolning. Noll är av.
    pub timeshift: usize,
    /// I filer i den mappen i stället för i minnet, och så många sekunder som mest.
    pub timeshift_folder: Option<std::path::PathBuf>,
    pub timeshift_time: Option<f64>,
    pub rtsp: Transport,
    /// Adressen är en server i appen, som själv hämtar från tjänsten.
    pub relay: bool,
    /// Ett dåligt nät på låtsas. Gäller inte `relay`, för då är det appen som hämtar.
    pub simulate: Simulation,
    /// Hur länge servrarna brukar vara tysta. Delas av alla som har samma.
    pub servers: Servers,
    pub tls: Arc<dyn Tls>,
    /// Går allt genom en proxy? Svarar den inte blir det ett fel, aldrig en väg förbi.
    pub proxy: Option<Url>,
    /// Vem som får frågas efter nycklarna till en låst ström.
    pub license: Licensing,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            user_agent: concat!("dopeplayer/", env!("CARGO_PKG_VERSION")).into(),
            headers: Vec::new(),
            connect_timeout: tls::CONNECT,
            response_timeout: Duration::from_secs(10),
            silence: Duration::from_secs(5),
            waits: 1.0,
            max_bitrate: None,
            max_height: None,
            follow: vec!["http".into(), "https".into()],
            reconnect: true,
            expected: None,
            only_sound: false,
            timeshift: 0,
            timeshift_folder: None,
            timeshift_time: None,
            rtsp: Transport::Auto,
            relay: false,
            simulate: Simulation::default(),
            servers: Servers::default(),
            languages: Vec::new(),
            tls: tls::system(),
            proxy: None,
            license: Licensing::default(),
        }
    }
}

/// En bit av en fil: från, och till men inte med.
pub type Range = (u64, Option<u64>);

/// Det i svaret som vi bryr oss om.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Head {
    pub status: u16,
    /// Kroppens längd, om servern sade den.
    pub length: Option<u64>,
    /// Från Content-Range: var biten börjar, och hela filens längd.
    pub range: Option<(u64, Option<u64>)>,
    /// Servern säger att den kan ge delar av filen.
    pub ranges: bool,
    pub content_type: String,
    pub etag: Option<String>,
    /// Webbradio: så många bytes ljud är det mellan titlarna, och stationens namn.
    icy: Option<usize>,
    station: Option<String>,
    date: Option<f64>,
    modified: Option<f64>,
    location: Option<String>,
    retry_after: Option<Duration>,
    chunked: bool,
    encoded: bool,
    close: bool,
    /// Hur servern vill att vi loggar in.
    logins: Vec<String>,
}

impl Head {
    /// Så länge sedan ändrades filen, efter serverns egen klocka.
    pub fn age(&self) -> Option<Duration> {
        Duration::try_from_secs_f64((self.date? - self.modified?).max(0.0)).ok()
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Body {
    Done,
    Left(u64),
    /// Bitar: nästa rad säger hur lång nästa är.
    NextChunk,
    /// Så mycket är kvar av den här.
    Chunk(u64),
    /// Radslutet efter en bit.
    ChunkEnd,
    UntilClose,
}

struct Connection {
    stream: Box<dyn Stream>,
    url: Url,
    buffer: Vec<u8>,
    at: usize,
    body: Body,
    keep: bool,
}

/// Varför det står still just nu, om det gör det.
pub type Trouble = Arc<Mutex<Option<Error>>>;

/// Något nätet gjorde på egen hand, värt att berätta.
#[derive(Debug, Clone, PartialEq)]
pub enum Note {
    /// Det gick inte, men vi försöker igen.
    Again(Error),
    /// En bit av en film finns inte på servern, och hoppas över. Sägs en gång per hål.
    Missing(Error),
    /// Tyst i så många sekunder, så vi kopplar om, med så mycket kvar att spela.
    Quiet { silent: f64, left: Option<f64> },
    /// Annan kvalitet: bitar per sekund, höjd om den är känd, och om det är bättre.
    Quality { rate: u64, height: u32, better: bool },
    /// Ljudet från en egen adress gick inte att hämta.
    Apart(Error),
    /// Det går inte att spara på disken, så det sparas mindre.
    Disk(String),
    /// Vad webbradion heter.
    Station(String),
}

/// Det som har hänt sedan någon läste sist.
pub type Notes = Arc<Mutex<VecDeque<(Instant, Note)>>>;
/// Så många mikrosekunder har vi väntat på att servern ska svara, sammanlagt.
pub type Waited = Arc<AtomicU64>;
const NOTES: usize = 50;

/// Så länge får servern på sig att märka att vi har gått mitt i ett svar.
const GOODBYE: Duration = Duration::from_millis(15);
/// Nekas vi så här snart efteråt frågar vi en gång till, efter en paus.
const SOON: Duration = Duration::from_millis(500);
const PAUSE: Duration = Duration::from_millis(120);

/// Det som skickas i stället för en vanlig fråga.
struct Post {
    /// Inget efter en omdirigering som säger att svaret hämtas på vanligt sätt.
    body: Option<Vec<u8>>,
    /// Går före de egna raderna, men bara till datorn som de är till.
    headers: Vec<(String, String)>,
    to: Url,
    /// En omdirigering har lett till en annan server. Då följer inget hemligt med längre, inte
    /// heller om den leder tillbaka.
    astray: bool,
}

impl Post {
    /// Ännu hos servern som frågan var till: samma schema, dator och port.
    fn is_at_home(&self, url: &Url) -> bool {
        !self.astray && self.to.same_place(url)
    }
}

pub struct Client {
    pub options: Options,
    cancel: Cancel,
    trouble: Trouble,
    notes: Notes,
    waited: Waited,
    connection: Option<Connection>,
    /// När vi senast gick mitt i ett svar.
    left: Option<Instant>,
    /// Den första adressen. Inloggning och egna hemliga rader är till den.
    home: Option<Url>,
    /// Servrar som vill ha något annat än Basic.
    logins: Vec<(Url, Login)>,
    /// Fråga efter titlar, och plockar ut dem.
    titles: bool,
    icy: Option<Icy>,
    post: Option<Post>,
    /// Hit men inte längre får det som hämtas ta, hur många steg det än är.
    pub(super) limit: Option<Instant>,
    /// Serverns klocka i det senaste svaret, i sekunder från 1970.
    pub date: Option<(f64, Instant)>,
    /// Hur strömmen är låst. Delas av alla som läser den.
    pub vault: Vault,
}

impl Client {
    pub fn new(options: Options, cancel: Cancel) -> Self {
        let vault = Vault::new(options.license);
        Self { options, cancel, trouble: Trouble::default(), notes: Notes::default(), waited: Waited::default(), connection: None, left: None, home: None, logins: Vec::new(), titles: false, icy: None, post: None, limit: None, date: None, vault }
    }

    /// Lämnar över förbindelsen till en ny, som berättar på samma ställe och
    /// inte sparar något i minnet.
    pub fn split(&mut self) -> Self {
        Self {
            options: Options { timeshift: 0, ..self.options.clone() }, cancel: self.cancel.clone(), trouble: self.trouble.clone(), notes: self.notes.clone(), waited: self.waited.clone(),
            connection: self.connection.take(), left: self.left, home: self.home.clone(), logins: std::mem::take(&mut self.logins), titles: false, icy: self.icy.take(), post: None, limit: None, date: self.date, vault: self.vault.clone(),
        }
    }

    /// Berättar vad som händer på samma ställe som en annan.
    pub fn join_notes(&mut self, other: &Self) {
        self.notes = other.notes.clone();
        self.waited = other.waited.clone();
    }

    pub fn cancel(&self) -> &Cancel {
        &self.cancel
    }

    pub fn trouble(&self) -> &Trouble {
        &self.trouble
    }

    /// Berättar varför det står still, eller att det inte gör det längre.
    pub fn tell(&self, error: Option<Error>) {
        if error.is_some() && self.cancel.is_cancelled() {
            return; // Vi har själva slutat, så det är inget att berätta.
        }
        let mut trouble = self.trouble.lock().unwrap_or_else(|e| e.into_inner());
        // Samma fel flera gånger i rad sägs en gång.
        if let Some(error) = error.as_ref().filter(|e| trouble.as_ref() != Some(e)) {
            self.note(Note::Again(error.clone()));
        }
        *trouble = error;
    }

    /// Gick vi själva nyss mitt i ett svar, så att servern kan räkna den förbindelsen än?
    pub fn just_left(&self) -> bool {
        self.left.is_some_and(|left| left.elapsed() < SOON)
    }

    /// Ska felet sägas genast, i stället för att vi försöker igen?
    pub fn gives_up(&self, error: &Error) -> bool {
        !self.options.reconnect || error.is_cancelled()
    }

    /// Så länge har vi väntat på servern: uppkopplingar, svar och pauser före nya försök.
    pub fn waited(&self) -> Duration {
        Duration::from_micros(self.waited.load(Ordering::Relaxed))
    }

    /// Vilar innan nästa försök.
    pub fn rest_for(&self, time: Duration) -> Result<(), Error> {
        self.wait_for(|| self.cancel.sleep(time))
    }

    fn wait_for<T>(&self, run: impl FnOnce() -> T) -> T {
        let begun = Instant::now();
        let result = run();
        self.waited.fetch_add(begun.elapsed().as_micros() as u64, Ordering::Relaxed);
        result
    }

    pub fn notes(&self) -> &Notes {
        &self.notes
    }

    pub fn note(&self, note: Note) {
        let mut notes = self.notes.lock().unwrap_or_else(|e| e.into_inner());
        if notes.len() >= NOTES {
            notes.pop_front();
        }
        notes.push_back((Instant::now(), note));
    }

    /// Stänger genast, så att kontot är ledigt för nästa.
    pub fn close(&mut self) {
        if self.connection.take().is_some_and(|c| c.body != Body::Done) {
            self.left = Some(Instant::now());
        }
    }

    /// Som `get`, men det kan vara webbradio. Titlarna kommer ur `title`.
    pub fn get_titled(&mut self, url: &Url, range: Option<Range>) -> Result<(Head, Url), Error> {
        self.titles = true;
        let result = self.get(url, range);
        self.titles = false;
        if let Ok((head, _)) = &result {
            self.icy = head.icy.map(Icy::new);
            if let Some(name) = &head.station {
                self.note(Note::Station(name.clone()));
            }
        }
        result
    }

    /// Det som radion spelar från och med nästa `read`, när den har sagt något nytt.
    pub fn title(&mut self) -> Option<String> {
        self.icy.as_mut()?.title()
    }

    pub fn is_titled(&self) -> bool {
        self.icy.is_some()
    }

    /// Hämtar huvudet. Kroppen läses med `read`. Omdirigeringar följs, och
    /// adressen som till slut svarade kommer med.
    pub fn get(&mut self, url: &Url, range: Option<Range>) -> Result<(Head, Url), Error> {
        let begun = Instant::now();
        let result = self.follow(url, range);
        self.waited.fetch_add(begun.elapsed().as_micros() as u64, Ordering::Relaxed);
        result
    }

    fn follow(&mut self, url: &Url, range: Option<Range>) -> Result<(Head, Url), Error> {
        self.icy = None;
        let first = url;
        if self.post.is_none() {
            self.home.get_or_insert_with(|| first.clone());
        }
        let mut url = url.clone();
        for _ in 0..=MAX_REDIRECTS {
            let head = self.ask(&url, range, first).map_err(|e| {
                self.close();
                e.at(&url)
            })?;
            self.date = head.date.map(|d| (d, Instant::now())).or(self.date);
            match head.status {
                301 | 302 | 303 | 307 | 308 => {
                    self.settle();
                    if let Some(post) = self.post.as_mut().filter(|_| head.status == 303) {
                        post.body = None;
                    }
                    let to = head.location.as_deref().ok_or(Kind::Malformed("omdirigering utan mål"));
                    url = to.map_err(Error::from).and_then(|to| url.join(to)).map_err(|e| e.at(&url))?;
                    if let Some(post) = &mut self.post {
                        post.astray = !post.is_at_home(&url);
                    }
                }
                200..=299 => return Ok((head, url)),
                code => {
                    let page = Cause::from_page(&self.page());
                    // Går vi genom en proxy är det den som vill ha inloggning.
                    let cause = if code == 407 && self.options.proxy.is_some() { Some(Cause::Login) } else { page };
                    self.settle();
                    return Err(Error::from(Kind::Status { code, retry_after: head.retry_after }).because(cause).at(&url));
                }
            }
        }
        self.close();
        Err(Error::from(Kind::Redirects).at(first))
    }

    /// Början av sidan som kom, för vad den säger om varför. Den får bara ta en liten stund.
    pub(super) fn page(&mut self) -> Vec<u8> {
        let deadline = Instant::now() + PAGE_TIME;
        let (mut page, mut part) = (Vec::new(), [0; 1024]);
        while page.len() < 4096 {
            let Some(connection) = &mut self.connection else { break };
            match connection.read(&mut part, deadline) {
                Ok(0) => break,
                Ok(count) => page.extend_from_slice(&part[..count]),
                Err(_) => {
                    self.close();
                    break;
                }
            }
        }
        page
    }

    /// Behåller förbindelsen om resten av svaret redan har kommit, annars
    /// är det snabbare att stänga än att läsa ut det.
    fn settle(&mut self) {
        let Some(c) = &mut self.connection else { return };
        let here = (c.buffer.len() - c.at) as u64;
        match c.body {
            Body::Done => {}
            Body::Left(left) if left <= here => {
                c.at += left as usize;
                c.body = Body::Done;
            }
            _ => self.close(),
        }
    }

    /// Inloggningen till en adress: dess egen, eller den som ledde dit om det är samma dator.
    fn auth<'a>(&'a self, url: &'a Url, first: &'a Url) -> Option<&'a Url> {
        let trusted = |from: &&Url| from.auth.is_some() && match &self.post {
            Some(post) => std::ptr::eq(*from, url) || post.is_at_home(url) && from.same_place(url),
            None => from.trusts(url),
        };
        [Some(url), Some(first), self.home.as_ref()].into_iter().flatten().find(trusted)
    }

    /// Frågar, och en gång till när servern vill ha Digest eller tycker att den förra är för gammal.
    fn ask(&mut self, url: &Url, range: Option<Range>, first: &Url) -> Result<Head, Error> {
        let (mut tries, mut patient) = (0, true);
        loop {
            let left = self.left;
            let head = self.ask_once(url, range, first)?;
            // Den förra kan räknas en stund till hos en långsam tjänst. Fråga då en gång till, i tysthet.
            let soon = left.is_some_and(|l| l.elapsed() < SOON) && self.left == left;
            if soon && matches!(head.status, 403 | 429 | 458 | 509) && std::mem::take(&mut patient) {
                self.settle();
                self.close();
                self.cancel.sleep(PAUSE)?;
                continue;
            }
            tries += 1;
            let own = self.options.headers.iter().any(|h| h.0.eq_ignore_ascii_case("Authorization"));
            if head.status != 401 || tries > 2 || own || self.auth(url, first).is_none() {
                return Ok(head);
            }
            let Some(login @ Login::Digest(digest)) = &Login::asked(head.logins.iter().map(String::as_str)) else { return Ok(head) };
            // Nekas en alldeles ny är det lösenordet som är fel.
            if tries > 1 && !digest.stale {
                return Ok(head);
            }
            self.logins.retain(|l| !l.0.same_place(url));
            self.logins.truncate(MAX_LOGINS - 1);
            self.logins.insert(0, (url.clone(), login.clone()));
        }
    }

    fn ask_once(&mut self, url: &Url, range: Option<Range>, first: &Url) -> Result<Head, Error> {
        self.settle();
        let request = self.request(url, range, first)?;
        let deadline = self.within(self.options.response_timeout);
        if let Some(c) = &mut self.connection {
            let usable = c.keep && c.body == Body::Done && c.at == c.buffer.len() && c.url.same_place(url);
            if usable && c.stream.is_idle() {
                match c.exchange(&request, deadline) {
                    // Servern hann stänga: samma fråga på en ny förbindelse.
                    Err((error, false)) if !error.is_cancelled() && error.kind != Kind::Timeout => {}
                    result => return result.map_err(|e| e.0),
                }
            }
            self.close();
        }
        // Servern ska hinna se att vi har gått, för ett konto kan vara bara en förbindelse.
        if let Some(rest) = self.left.and_then(|l| GOODBYE.checked_sub(l.elapsed())) {
            self.cancel.sleep(rest)?;
        }
        let deadline = self.within(self.options.connect_timeout);
        let way = self.options.proxy.as_ref().unwrap_or(url);
        if !self.options.relay {
            self.options.simulate.connect(url.https, &self.cancel, deadline)?;
        }
        let mut socket = Socket::connect(&way.host, way.port, &self.cancel, deadline)?;
        if let Some(proxy) = &self.options.proxy && url.https {
            tunnel(&mut socket, proxy, url, deadline)?;
        }
        let stream = if url.https { self.options.tls.connect(socket, &url.host, deadline)? } else { Box::new(socket) };
        let stream = if self.options.relay { stream } else { self.options.simulate.wrap(stream, &self.cancel) };
        let new = Connection { stream, url: url.clone(), buffer: Vec::new(), at: 0, body: Body::Done, keep: true };
        let deadline = self.within(self.options.response_timeout);
        self.connection.insert(new).exchange(&request, deadline).map_err(|e| e.0)
    }

    /// Så lång tid härifrån, men aldrig förbi `limit`.
    fn within(&self, time: Duration) -> Instant {
        let end = Instant::now() + time;
        self.limit.map_or(end, |limit| limit.min(end))
    }

    fn request(&mut self, url: &Url, range: Option<Range>, first: &Url) -> Result<Vec<u8>, Error> {
        let host = url.host_line();
        let method = if self.post.as_ref().is_some_and(|p| p.body.is_some()) { "POST" } else { "GET" };
        let mut text = match self.options.proxy.as_ref().filter(|_| !url.https) {
            Some(proxy) => format!("{method} http://{host}{} HTTP/1.1\r\nHost: {host}\r\n{}", url.target, login(proxy)),
            None => format!("{method} {} HTTP/1.1\r\nHost: {host}\r\n", url.target),
        };
        let mut add = |name: &str, value: &str| {
            let token = |b: u8| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b);
            if name.is_empty() || !name.bytes().all(token) || value.bytes().any(|b| b < 32 && b != 9 || b == 127) {
                return Err(Error::from(Kind::Malformed("en egen rad i begäran")));
            }
            text.push_str(&format!("{name}: {value}\r\n"));
            Ok(())
        };
        // De rader vi själva räknar ut går inte att ange.
        let fixed = |name: &str| ["Host", "Content-Length", "Transfer-Encoding", "Connection", "Accept-Encoding"].iter().any(|f| f.eq_ignore_ascii_case(name));
        let extra: Vec<_> = self.post.iter().filter(|p| p.is_at_home(url)).flat_map(|p| &p.headers).filter(|h| !fixed(&h.0)).collect();
        let sent = |name: &str| extra.iter().any(|h| h.0.eq_ignore_ascii_case(name));
        let home = match (&self.home, &self.post) {
            (Some(home), Some(post)) => post.is_at_home(url) && home.same_place(url),
            (home, post) => home.as_ref().map_or(post.is_none(), |h| h.trusts(url)),
        };
        // Strömmens egna rader kan ha kontots nyckel, vad de än heter. En licensserver någon annanstans
        // får bara veta vilken spelare det är.
        let carried = |name: &str| {
            let is = |names: &[&str]| names.iter().any(|n| n.eq_ignore_ascii_case(name));
            home || if self.post.is_some() { is(&["User-Agent"]) } else { !is(&["Authorization", "Cookie"]) }
        };
        let given = |name: &str| self.options.headers.iter().any(|h| h.0.eq_ignore_ascii_case(name));
        let own = |name: &str| sent(name) || given(name) && carried(name);
        if !own("User-Agent") {
            add("User-Agent", &self.options.user_agent)?;
        }
        if !own("Accept") {
            add("Accept", "*/*")?;
        }
        add("Accept-Encoding", "identity")?;
        if self.titles && !own("Icy-MetaData") {
            add("Icy-MetaData", "1")?;
        }
        for (name, value) in &extra {
            add(name, value)?;
        }
        if let Some(body) = self.post.as_ref().and_then(|p| p.body.as_ref()) {
            if !own("Content-Type") {
                add("Content-Type", "application/json")?;
            }
            add("Content-Length", &body.len().to_string())?;
        }
        for (name, value) in self.options.headers.iter().filter(|h| !sent(&h.0) && carried(&h.0)) {
            add(name, value)?;
        }
        if let Some(from) = self.auth(url, first).filter(|_| !own("Authorization") && (self.post.is_some() || !given("Authorization"))) {
            let (user, basic) = (from.user(), from.auth.as_ref().map(|a| format!("Basic {a}")));
            let login = self.logins.iter_mut().find(|l| l.0.same_place(url));
            let digest = login.zip(user).map(|(l, (name, password))| l.1.line(&name, &password, method, &url.target));
            add("Authorization", &digest.or(basic).unwrap_or_default())?;
        }
        match range {
            Some((from, Some(to))) => add("Range", &format!("bytes={from}-{}", to.saturating_sub(1)))?,
            Some((from, None)) => add("Range", &format!("bytes={from}-"))?,
            None => {}
        }
        text.push_str("\r\n");
        let mut request = text.into_bytes();
        request.extend(self.post.iter().filter_map(|p| p.body.as_ref()).flatten());
        Ok(request)
    }

    /// Nästa bit av kroppen. Noll betyder att allt har kommit.
    /// `None` när tiden är ute och `more` säger att vi väntar vidare.
    pub fn read_until(&mut self, out: &mut [u8], deadline: Instant, more: bool) -> Result<Option<usize>, Error> {
        match self.next(out, deadline) {
            Err(error) if more && error.kind == Kind::Timeout => Ok(None),
            result => self.settled(result).map(Some),
        }
    }

    pub fn read(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error> {
        let result = self.next(out, deadline);
        self.settled(result)
    }

    /// Efter ett fel går förbindelsen inte att använda.
    fn settled(&mut self, result: Result<usize, Error>) -> Result<usize, Error> {
        if result.is_err() {
            self.close();
        }
        result
    }

    fn next(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error> {
        loop {
            let Some(c) = &mut self.connection else { return Err(Kind::Closed.into()) };
            let waiting = self.icy.as_mut().map_or(0, |icy| icy.waiting(out));
            let count = if waiting > 0 { waiting } else { c.read(out, deadline)? };
            let Some(icy) = self.icy.as_mut().filter(|_| count > 0) else { return Ok(count) };
            let count = icy.strip(&mut out[..count]);
            if count > 0 {
                return Ok(count);
            }
        }
    }

    /// En liten fil i ett stycke, inom en gemensam tidsgräns.
    pub fn small(&mut self, url: &Url, most: usize, what: &'static str) -> Result<(Vec<u8>, Url), Error> {
        let (head, url) = self.get(url, None)?;
        let data = self.rest(&head, Vec::new(), most, what).map_err(|e| e.at(&url))?;
        Ok((data, url))
    }

    /// Skickar något, och får ett litet svar i ett stycke. `headers` är bara till datorn i `url`.
    /// Felet säger inte vart det gick.
    pub fn post(&mut self, url: &Url, body: &[u8], headers: &[(String, String)], most: usize, what: &'static str) -> Result<Vec<u8>, Error> {
        let date = self.date;
        self.post = Some(Post { body: Some(body.to_vec()), headers: headers.to_vec(), to: url.clone(), astray: false });
        let result = self.small(url, most, what);
        self.post = None;
        self.date = date; // Klockan är sändningens, inte licensserverns.
        result.map(|r| r.0).map_err(Error::nowhere)
    }

    /// Resten av kroppen, efter det som redan är läst.
    pub fn rest(
        &mut self, head: &Head, mut data: Vec<u8>, most: usize, what: &'static str,
    ) -> Result<Vec<u8>, Error> {
        let deadline = self.within(self.options.response_timeout);
        let mut part = vec![0; BUFFER];
        if head.length.is_some_and(|l| l > most as u64) {
            self.close();
            return Err(Kind::TooLarge(what).into());
        }
        loop {
            let count = self.read(&mut part, deadline)?;
            if count == 0 {
                return Ok(data);
            }
            data.extend_from_slice(&part[..count]);
            if data.len() > most {
                self.close();
                return Err(Kind::TooLarge(what).into());
            }
        }
    }
}

fn login(proxy: &Url) -> String {
    proxy.auth.as_ref().map(|a| format!("Proxy-Authorization: Basic {a}\r\n")).unwrap_or_default()
}

/// Ber proxyn om en öppen väg till `url`. Servern ser inget av det.
pub(super) fn tunnel(socket: &mut Socket, proxy: &Url, url: &Url, deadline: Instant) -> Result<(), Error> {
    let to = url.with_port();
    let ask = format!("CONNECT {to} HTTP/1.1\r\nHost: {to}\r\n{}\r\n", login(proxy));
    socket.write_all(ask.as_bytes(), deadline)?;
    let mut answer = Vec::new();
    let mut part = [0; 1024];
    let end = loop {
        if let Some(end) = head_end(&answer) {
            break end;
        }
        if answer.len() > MAX_HEAD {
            return Err(Kind::TooLarge("proxyns svar").into());
        }
        match socket.read(&mut part, deadline)? {
            0 => return Err(Kind::Closed.into()),
            count => answer.extend_from_slice(&part[..count]),
        }
    };
    let head = parse_head(&answer[..end])?;
    match head.status {
        // Servern säger inget först i TLS, så mer än svaret är fel.
        200..=299 if end == answer.len() => Ok(()),
        200..=299 => Err(Kind::Malformed("proxyns svar").into()),
        code => {
            let cause = (code == 407).then_some(Cause::Login);
            Err(Error::from(Kind::Status { code, retry_after: head.retry_after }).because(cause))
        }
    }
}

impl Connection {
    /// Felet säger också om något svar hade börjat komma.
    fn exchange(&mut self, request: &[u8], deadline: Instant) -> Result<Head, (Error, bool)> {
        self.stream.write_all(request, deadline).map_err(|e| (e, false))?;
        self.buffer.clear();
        self.at = 0;
        let mut informal = 0;
        loop {
            let end = loop {
                if let Some(end) = head_end(&self.buffer[self.at..]) {
                    break self.at + end;
                }
                if self.buffer.len() - self.at > MAX_HEAD {
                    return Err((Kind::TooLarge("svarets huvud").into(), true));
                }
                let begun = !self.buffer.is_empty();
                match self.fill(deadline) {
                    Ok(0) => return Err((Kind::Closed.into(), begun)),
                    Ok(_) => {}
                    Err(error) => return Err((error, begun)),
                }
            };
            let head = parse_head(&self.buffer[self.at..end]).map_err(|e| (e, true))?;
            self.at = end;
            // 100 till 199 är besked på vägen, det riktiga svaret kommer sedan.
            if (100..200).contains(&head.status) {
                informal += 1;
                if head.status == 101 || informal > 8 {
                    return Err((Kind::Malformed("oväntat besked").into(), true));
                }
                continue;
            }
            self.keep = !head.close;
            self.body = match head.status {
                204 | 304 => Body::Done,
                _ if head.chunked => Body::NextChunk,
                _ => match head.length {
                    Some(0) => Body::Done,
                    Some(length) => Body::Left(length),
                    None => Body::UntilClose,
                },
            };
            if self.body == Body::UntilClose {
                self.keep = false;
            }
            if head.encoded && (200..300).contains(&head.status) {
                return Err((Kind::Unsupported("packade svar").into(), true));
            }
            return Ok(head);
        }
    }

    /// Hämtar mer till bufferten.
    fn fill(&mut self, deadline: Instant) -> Result<usize, Error> {
        if self.at == self.buffer.len() {
            self.buffer.clear();
            self.at = 0;
        }
        let old = self.buffer.len();
        self.buffer.resize(old + BUFFER, 0);
        let result = self.stream.read(&mut self.buffer[old..], deadline);
        self.buffer.truncate(old + *result.as_ref().unwrap_or(&0));
        result
    }

    /// Bytes av kroppen, högst `most`, direkt ur bufferten eller från nätet.
    fn take(&mut self, out: &mut [u8], most: u64, deadline: Instant) -> Result<usize, Error> {
        let room = out.len().min(usize::try_from(most).unwrap_or(usize::MAX));
        if self.at == self.buffer.len() {
            if room >= BUFFER {
                return self.stream.read(&mut out[..room], deadline);
            }
            if self.fill(deadline)? == 0 {
                return Ok(0);
            }
        }
        let count = room.min(self.buffer.len() - self.at);
        out[..count].copy_from_slice(&self.buffer[self.at..self.at + count]);
        self.at += count;
        Ok(count)
    }

    fn read(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error> {
        if out.is_empty() {
            return Ok(0);
        }
        loop {
            match self.body {
                Body::Done => return Ok(0),
                Body::UntilClose => {
                    let count = self.take(out, u64::MAX, deadline)?;
                    if count == 0 {
                        self.body = Body::Done;
                    }
                    return Ok(count);
                }
                Body::Left(left) => {
                    let count = self.take(out, left, deadline)?;
                    if count == 0 {
                        return Err(Kind::Closed.into());
                    }
                    let left = left - count as u64;
                    self.body = if left == 0 { Body::Done } else { Body::Left(left) };
                    return Ok(count);
                }
                Body::ChunkEnd => {
                    if !self.line(deadline)?.is_empty() {
                        return Err(Kind::Malformed("bitarnas längd").into());
                    }
                    self.body = Body::NextChunk;
                }
                Body::NextChunk => {
                    let line = self.line(deadline)?;
                    let size = chunk_size(&line).ok_or(Kind::Malformed("bitarnas längd"))?;
                    if size > 0 {
                        self.body = Body::Chunk(size);
                        continue;
                    }
                    // Efter den sista biten kan det komma fler rader.
                    for _ in 0..MAX_FIELDS {
                        if self.line(deadline)?.is_empty() {
                            self.body = Body::Done;
                            return Ok(0);
                        }
                    }
                    return Err(Kind::TooLarge("raderna efter kroppen").into());
                }
                Body::Chunk(left) => {
                    let count = self.take(out, left, deadline)?;
                    if count == 0 {
                        return Err(Kind::Closed.into());
                    }
                    let left = left - count as u64;
                    self.body = if left == 0 { Body::ChunkEnd } else { Body::Chunk(left) };
                    return Ok(count);
                }
            }
        }
    }

    fn line(&mut self, deadline: Instant) -> Result<Vec<u8>, Error> {
        let mut line = Vec::new();
        loop {
            if self.at == self.buffer.len() && self.fill(deadline)? == 0 {
                return Err(Kind::Closed.into());
            }
            let byte = self.buffer[self.at];
            self.at += 1;
            if byte == b'\n' {
                if line.last() == Some(&b'\r') {
                    line.pop();
                }
                return Ok(line);
            }
            line.push(byte);
            if line.len() > MAX_CHUNK_LINE {
                return Err(Kind::TooLarge("en rad i svaret").into());
            }
        }
    }
}

/// Var huvudet slutar. Några servrar skriver bara radbrytning, utan CR.
fn head_end(data: &[u8]) -> Option<usize> {
    let mut at = 0;
    while let Some(next) = data[at..].iter().position(|b| *b == b'\n') {
        at += next + 1;
        match data[at..] {
            [b'\n', ..] => return Some(at + 1),
            [b'\r', b'\n', ..] => return Some(at + 2),
            _ => {}
        }
    }
    None
}

fn digits(text: &str) -> Option<u64> {
    // `parse` tar annars emot ett plustecken.
    if text.bytes().all(|b| b.is_ascii_digit()) { text.parse().ok() } else { None }
}

/// `Sun, 06 Nov 1994 08:49:37 GMT` (RFC 9110, 5.6.7).
fn date(text: &str) -> Option<f64> {
    let words: Vec<&str> = text.split_whitespace().collect();
    let [_, day, month, year, time, _] = words[..] else { return None };
    let names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    let month = names.iter().position(|n| *n == month)? + 1;
    super::hls::playlist::date(&format!("{year}-{month:02}-{day}T{time}Z"))
}

fn chunk_size(line: &[u8]) -> Option<u64> {
    let text = std::str::from_utf8(line).ok()?.split(';').next()?.trim();
    let ok = (1..=16).contains(&text.len()) && text.bytes().all(|b| b.is_ascii_hexdigit());
    if ok { u64::from_str_radix(text, 16).ok() } else { None }
}

fn parse_head(data: &[u8]) -> Result<Head, Error> {
    let bad = |what| Error::from(Kind::Malformed(what));
    let text = String::from_utf8_lossy(data);
    let mut lines = text.split('\n').map(|l| l.strip_suffix('\r').unwrap_or(l));
    let status = lines.next().unwrap_or_default();
    let mut words = status.splitn(3, ' ');
    let version = words.next().unwrap_or_default();
    // De äldsta radioservrarna har ett eget namn.
    if !version.starts_with("HTTP/1.") && version != "ICY" {
        return Err(bad("inte HTTP"));
    }
    let code = words.next().filter(|c| c.len() == 3).and_then(digits).filter(|c| (100..600).contains(c));
    let mut head = Head { status: code.ok_or(bad("statusraden"))? as u16, ..Head::default() };
    head.close = matches!(version, "HTTP/1.0" | "ICY");
    for (count, line) in lines.take_while(|l| !l.is_empty()).enumerate() {
        if count >= MAX_FIELDS {
            return Err(Kind::TooLarge("svarets huvud").into());
        }
        // Rader som inte går att förstå hoppas över.
        let Some((name, value)) = line.split_once(':') else { continue };
        let value = value.trim();
        match name.to_ascii_lowercase().as_str() {
            "content-length" => {
                for part in value.split(',') {
                    let length = digits(part.trim()).filter(|_| !part.trim().is_empty()).ok_or(bad("längden"))?;
                    if head.length.is_some_and(|l| l != length) {
                        return Err(bad("två olika längder"));
                    }
                    head.length = Some(length);
                }
            }
            "transfer-encoding" => {
                let last = value.rsplit(',').next().unwrap_or_default().trim().to_ascii_lowercase();
                match last.as_str() {
                    "chunked" => head.chunked = true,
                    "identity" | "" => {}
                    _ => return Err(Kind::Unsupported("packade svar").into()),
                }
            }
            "content-encoding" => head.encoded = !value.is_empty() && !value.eq_ignore_ascii_case("identity"),
            "content-range" => head.range = content_range(value),
            "accept-ranges" => head.ranges = value.eq_ignore_ascii_case("bytes"),
            "content-type" => {
                head.content_type = value.split(';').next().unwrap_or_default().trim().to_ascii_lowercase();
            }
            "connection" => {
                for word in value.split(',').map(str::trim) {
                    if word.eq_ignore_ascii_case("close") {
                        head.close = true;
                    } else if word.eq_ignore_ascii_case("keep-alive") && version == "HTTP/1.0" {
                        head.close = false;
                    }
                }
            }
            "etag" => head.etag = Some(value.into()),
            "icy-metaint" => head.icy = digits(value).map(|n| n as usize).filter(|n| (1..1 << 24).contains(n)),
            "icy-name" => head.station = Some(value.into()).filter(|v: &String| !v.is_empty()),
            "date" => head.date = date(value),
            "last-modified" => head.modified = date(value),
            "location" => head.location = Some(value.into()),
            "www-authenticate" => head.logins.push(value.into()),
            "retry-after" => head.retry_after = digits(value).map(Duration::from_secs),
            _ => {}
        }
    }
    if head.chunked && head.length.take().is_some() {
        // Bitarna gäller (RFC 9112, 6.3), men lita inte på förbindelsen sedan.
        head.close = true;
    }
    Ok(head)
}

fn content_range(value: &str) -> Option<(u64, Option<u64>)> {
    let (range, total) = value.strip_prefix("bytes")?.trim().split_once('/')?;
    let (from, to) = range.split_once('-')?;
    let (from, to) = (digits(from)?, digits(to)?);
    (from <= to).then_some((from, digits(total).filter(|t| *t > to)))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Portarna 80 och 443 går inte att prova mot en egen server.
    #[test]
    fn det_som_skickas_haller_sig_till_en_och_samma_server() {
        let url = |text: &str| Url::parse(text).unwrap();
        let options = Options { headers: vec![("Authorization".into(), "strom".into()), ("X-Sida".into(), "ja".into()), ("User-Agent".into(), "Tv/1".into())], ..Options::default() };
        for (stream, first, to, row, streams) in [
            ("http://a/", "http://a/l", "http://a/l", true, true),
            ("http://a/", "https://a/l", "https://a/l", true, false), // Ett annat schema är en annan server.
            ("http://a/", "http://a/l", "https://a/l", false, false),
            ("https://a/", "https://a/l", "http://a/l", false, false),
            ("http://a/", "http://a:81/l", "http://a:81/l", true, false),
            ("http://a/", "http://b/l", "http://a/l", false, false),
        ] {
            let mut client = Client::new(options.clone(), Cancel::new().unwrap());
            client.home = Some(url(stream));
            client.post = Some(Post { body: Some(Vec::new()), headers: vec![("X-Rad".into(), "ja".into())], to: url(first), astray: false });
            let text = String::from_utf8(client.request(&url(to), None, &url(first)).unwrap()).unwrap();
            assert_eq!((text.contains("X-Rad"), text.contains("Authorization"), text.contains("X-Sida")), (row, streams, streams), "{stream} {first} {to}");
            assert_eq!(text.matches("User-Agent: Tv/1\r\n").count(), 1);
        }
    }
}
