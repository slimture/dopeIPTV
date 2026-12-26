//! För en kryptering som sköter sig själv på egna trådar, som den i Apples
//! Network.framework: flyttar det krypterade mellan den och vår förbindelse.
//! Så gäller proxy, tidsgränser och avbrott som vanligt.
use crate::net::error::{Error, Kind};
use crate::net::socket::{Socket, Stream};
use crate::net::wait::source;
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Krypteringen. Inget här får vänta: svaren kommer genom `Mail`.
pub trait Machine: Send {
    /// Krypterat från servern. Svaras med `Mail::digested` när det är taget.
    fn feed(&mut self, raw: &[u8]);
    /// Servern har stängt, och allt den skickade är taget.
    fn end(&mut self);
    /// Krypterar. Svaras med `Mail::raw` och sedan `Mail::sealed`.
    fn seal(&mut self, plain: &[u8]);
    /// Ber om högst så mycket av det upplåsta. Svaras en gång när det finns
    /// något, med `Mail::plain`, eller med `Mail::closed` eller `Mail::drained`
    /// när allt är lämnat.
    fn want(&mut self, most: usize);
}

#[derive(Default)]
struct Letters {
    /// Att skicka till servern.
    raw: Vec<u8>,
    plain: Vec<u8>,
    /// Hur mycket av `plain` som är läst.
    read: usize,
    /// Så mycket har krypteringen fått men inte tagit.
    undigested: usize,
    sealing: bool,
    wanting: bool,
    ready: bool,
    closed: bool,
    failed: Option<String>,
    /// Felet var svaret på `want`: allt upplåst före det är lämnat.
    drained: bool,
}

/// Det krypteringen svarar, från vilken tråd som helst.
pub struct Mail {
    letters: Mutex<Letters>,
    bell: UnixStream,
}

impl Mail {
    fn new() -> std::io::Result<(Arc<Self>, UnixStream)> {
        let (bell, heard) = UnixStream::pair()?;
        bell.set_nonblocking(true)?;
        heard.set_nonblocking(true)?;
        Ok((Arc::new(Self { letters: Mutex::default(), bell }), heard))
    }

    fn letters(&self) -> MutexGuard<'_, Letters> {
        self.letters.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn tell(&self, what: impl FnOnce(&mut Letters)) {
        what(&mut self.letters());
        // Är det fullt har den redan ringt.
        let _ = (&self.bell).write(&[1]);
    }

    pub fn raw(&self, data: &[u8]) {
        self.tell(|l| l.raw.extend_from_slice(data));
    }

    pub fn digested(&self, size: usize) {
        self.tell(|l| l.undigested = l.undigested.saturating_sub(size));
    }

    pub fn sealed(&self) {
        self.tell(|l| l.sealing = false);
    }

    pub fn plain(&self, data: &[u8]) {
        self.tell(|l| {
            l.wanting = false;
            l.plain.extend_from_slice(data);
        });
    }

    /// Uppkopplingen är klar och certifikatet godkänt.
    pub fn ready(&self) {
        self.tell(|l| l.ready = true);
    }

    /// Servern har sagt hej då, och allt före det är lämnat.
    pub fn closed(&self) {
        self.tell(|l| l.closed = true);
    }

    /// Som `failed`, men som svar på `want`.
    pub fn drained(&self, why: String) {
        self.tell(|l| {
            l.failed.get_or_insert(why);
            l.drained = true;
        });
    }

    /// Det första felet är det som säger varför. Mer upplåst kan komma efter det.
    pub fn failed(&self, why: String) {
        self.tell(|l| {
            l.failed.get_or_insert(why);
        });
    }
}

pub enum Refused {
    /// Krypteringen kom aldrig i gång. Inget är skickat, så någon annan kan ta över.
    Silent(Socket),
    Failed(Error),
}

/// Så länge får krypteringen fundera innan den säger sitt första ord.
const SILENCE: Duration = Duration::from_secs(2);
/// Så länge väntar vi på det sista när servern har stängt.
const LAST: Duration = Duration::from_millis(500);
/// Så länge ska den ha varit tyst innan den får veta att servern har stängt.
const QUIET: Duration = Duration::from_millis(50);
/// Så mycket får vänta på att låsas upp.
const UNDIGESTED: usize = 256 << 10;
/// Så mycket läses och låses upp på en gång.
const ROOM: usize = 64 << 10;
/// Så mycket krypteras på en gång.
const PART: usize = 16 << 10;

pub fn open<M: Machine + 'static>(socket: Socket, start: impl FnOnce(Arc<Mail>) -> Option<M>, deadline: Instant) -> Result<Box<dyn Stream>, Refused> {
    let (mail, heard) = match Mail::new() {
        Ok(made) => made,
        Err(e) => return Err(Refused::Failed(Kind::Io(e.kind()).into())),
    };
    let Some(machine) = start(mail.clone()) else { return Err(Refused::Silent(socket)) };
    let mut secure = Secure { machine, mail, heard, socket, buffer: vec![0; ROOM], ended: false, broken: None, told: None };
    let begun = Instant::now();
    loop {
        secure.hush();
        let letters = secure.mail.letters();
        let (spoken, ready, failed) = (!letters.raw.is_empty(), letters.ready, letters.failed.is_some());
        drop(letters);
        if spoken {
            break;
        }
        if ready || failed || begun.elapsed() >= SILENCE {
            return Err(Refused::Silent(secure.socket));
        }
        match secure.turn(false, deadline.min(begun + SILENCE)) {
            Err(e) if e.kind != Kind::Timeout => return Err(Refused::Failed(e)),
            Err(_) if Instant::now() >= deadline => return Err(Refused::Failed(Kind::Timeout.into())),
            _ => {}
        }
    }
    match secure.handshake(deadline) {
        Ok(()) => Ok(Box::new(secure)),
        Err(e) => Err(Refused::Failed(e)),
    }
}

struct Secure<M> {
    machine: M,
    mail: Arc<Mail>,
    heard: UnixStream,
    socket: Socket,
    buffer: Vec<u8>,
    /// Servern har stängt.
    ended: bool,
    /// Så här gick den sönder, om servern inte bara stängde. Det som kom före
    /// det gäller, till exempel varför den inte ville.
    broken: Option<Error>,
    /// Och när krypteringen fick veta det.
    told: Option<Instant>,
}

impl<M: Machine> Secure<M> {
    /// Tystar klockan. Ska göras innan breven läses, annars missas nästa.
    fn hush(&mut self) {
        let mut rings = [0; 64];
        while matches!((&self.heard).read(&mut rings), Ok(count) if count == rings.len()) {}
    }

    /// Skickar det som väntar. Sedan väntar den tills något händer, och tar
    /// emot från servern om `reading`.
    fn turn(&mut self, reading: bool, deadline: Instant) -> Result<(), Error> {
        self.socket.check()?;
        let mut letters = self.mail.letters();
        let (raw, undigested) = (std::mem::take(&mut letters.raw), letters.undigested);
        drop(letters);
        if !raw.is_empty() {
            return match self.socket.write_all(&raw, deadline) {
                // Den kan ha svarat innan den stängde.
                Err(e) if reading && matches!(e.kind, Kind::Io(_)) => {
                    self.broken = Some(e);
                    Ok(())
                }
                result => result,
            };
        }
        // Krypteringen kan ha mer upplåst som den inte har hunnit lämna, och ett
        // slut går före det.
        let ending = self.ended && self.told.is_none() && undigested == 0;
        let limit = if ending { deadline.min(Instant::now() + QUIET) } else { deadline };
        let sources = [source(&self.heard), self.socket.source()];
        let reading = reading && !self.ended && undigested < UNDIGESTED;
        if !self.socket.cancel().wait_any(&sources[..1 + usize::from(reading)], limit)? {
            if !ending || Instant::now() >= deadline {
                return Err(Kind::Timeout.into());
            }
            self.told = Some(Instant::now());
            self.machine.end();
        }
        if reading {
            self.receive();
        }
        Ok(())
    }

    /// Det som har kommit från servern, utan att vänta.
    fn receive(&mut self) {
        match self.socket.read_now(&mut self.buffer) {
            Ok(0) => self.ended = true,
            Ok(count) => {
                self.mail.letters().undigested += count;
                self.machine.feed(&self.buffer[..count]);
            }
            Err(e) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted) => {}
            Err(e) => {
                self.broken.get_or_insert(Kind::Io(e.kind()).into());
                self.ended = true;
            }
        }
    }

    /// Varför det tog slut.
    fn end(&self) -> Error {
        self.broken.clone().unwrap_or(Kind::Closed.into())
    }

    /// Ett fel efter att servern stängt säger bara att den gjorde det.
    fn failure(&self) -> Option<Error> {
        let failed = self.mail.letters().failed.clone()?;
        Some(if self.told.is_some() { self.end() } else { Kind::Tls(failed).into() })
    }

    /// Har servern stängt, och inget mer kommer?
    fn over(&self) -> bool {
        self.told.is_some_and(|told| told.elapsed() >= LAST)
    }

    fn patience(&self, deadline: Instant) -> Instant {
        self.told.map_or(deadline, |told| deadline.min(told + LAST))
    }

    fn handshake(&mut self, deadline: Instant) -> Result<(), Error> {
        loop {
            self.hush();
            if let Some(error) = self.failure() {
                self.farewell();
                return Err(error);
            }
            let (ready, closed) = {
                let letters = self.mail.letters();
                (letters.ready, letters.closed)
            };
            if ready {
                return Ok(());
            }
            if closed || self.over() {
                return Err(self.end());
            }
            match self.turn(true, self.patience(deadline)) {
                Err(e) if e.kind == Kind::Timeout && self.over() => {}
                other => other?,
            }
        }
    }

    /// Det krypteringen vill säga servern innan vi går, till exempel att
    /// certifikatet inte duger.
    fn farewell(&mut self) {
        let raw = std::mem::take(&mut self.mail.letters().raw);
        if !raw.is_empty() {
            self.socket.farewell(&raw);
        }
    }

    fn ask(&mut self) {
        let mut letters = self.mail.letters();
        if !std::mem::replace(&mut letters.wanting, true) {
            drop(letters);
            self.machine.want(ROOM);
        }
    }
}

impl<M: Machine> Stream for Secure<M> {
    fn read(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error> {
        if out.is_empty() {
            return Ok(0);
        }
        loop {
            self.socket.check()?;
            self.hush();
            let mut letters = self.mail.letters();
            let waiting = &letters.plain[letters.read..];
            if !waiting.is_empty() {
                let count = waiting.len().min(out.len());
                out[..count].copy_from_slice(&waiting[..count]);
                letters.read += count;
                if letters.read == letters.plain.len() {
                    letters.plain.clear();
                    letters.read = 0;
                }
                // Så länge något kommer är det inte slut.
                self.told = self.told.map(|_| Instant::now());
                return Ok(count);
            }
            let (closed, drained) = (letters.closed, letters.drained);
            drop(letters);
            if closed {
                return Ok(0);
            }
            // Många servrar stänger utan att säga hej då. HTTP vet själv om allt kom.
            // Ett fel då får vänta tills det som är upplåst är hämtat.
            if self.told.is_none() {
                if let Some(error) = self.failure() {
                    return Err(error);
                }
            } else if drained || self.over() {
                return self.broken.clone().map_or(Ok(0), Err);
            }
            self.ask();
            match self.turn(true, self.patience(deadline)) {
                Err(e) if e.kind == Kind::Timeout && self.over() => {}
                other => other?,
            }
        }
    }

    fn write_all(&mut self, data: &[u8], deadline: Instant) -> Result<(), Error> {
        for part in data.chunks(PART) {
            self.mail.letters().sealing = true;
            self.machine.seal(part);
            loop {
                self.hush();
                if let Some(error) = self.failure() {
                    return Err(error);
                }
                let letters = self.mail.letters();
                let (sent, closed) = (!letters.sealing && letters.raw.is_empty(), letters.closed);
                drop(letters);
                if sent {
                    break;
                }
                if closed {
                    return Err(Kind::Closed.into());
                }
                self.turn(false, deadline)?;
            }
        }
        Ok(())
    }

    fn is_idle(&mut self) -> bool {
        // Biljetter efter uppkopplingen ser ut som ett svar tills de är upplåsta.
        self.receive();
        if self.ended {
            return false;
        }
        self.ask();
        let soon = Instant::now() + Duration::from_millis(100);
        loop {
            self.hush();
            let letters = self.mail.letters();
            if letters.closed || letters.failed.is_some() || letters.read < letters.plain.len() {
                return false;
            }
            let settled = letters.undigested == 0;
            drop(letters);
            if settled {
                return true;
            }
            if self.turn(false, soon).is_err() {
                return false;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::net::cancel::Cancel;
    use std::net::{TcpListener, TcpStream};
    use std::sync::mpsc::{Sender, channel};

    /// En låtsaskryptering i en egen tråd. Först säger båda ett ord, sedan
    /// kommer poster: två byte längd och innehållet omvänt. Längden noll är hej då.
    struct Fake(Sender<Job>);

    enum Job {
        Feed(Vec<u8>),
        End,
        Seal(Vec<u8>),
        Want(usize),
    }

    const HELLO: &[u8] = b"hej!";

    fn record(plain: &[u8]) -> Vec<u8> {
        let mut out = (plain.len() as u16).to_be_bytes().to_vec();
        out.extend(plain.iter().map(|b| !b));
        out
    }

    impl Fake {
        fn start(mail: Arc<Mail>) -> Option<Self> {
            Self::slow(mail, Duration::ZERO)
        }

        /// Så lång tid tar det att lämna ut något upplåst.
        fn slow(mail: Arc<Mail>, slow: Duration) -> Option<Self> {
            let (send, jobs) = channel();
            std::thread::spawn(move || {
                let (mut raw, mut plain, mut want, mut greeted, mut bye, mut ended) = (Vec::new(), Vec::new(), 0, false, false, false);
                std::thread::sleep(Duration::from_millis(5));
                mail.raw(HELLO);
                for job in jobs {
                    let mut size = 0;
                    match job {
                        Job::Feed(data) => {
                            size = data.len();
                            raw.extend(data);
                        }
                        // Felet syns före det sista upplåsta.
                        Job::End => {
                            ended = true;
                            mail.failed("slut".into());
                        }
                        Job::Seal(data) => {
                            for part in data.chunks(1000) {
                                mail.raw(&record(part));
                            }
                            mail.sealed();
                        }
                        Job::Want(most) => want = most,
                    }
                    if !greeted && raw.len() >= HELLO.len() {
                        greeted = true;
                        match raw.drain(..HELLO.len()).eq(HELLO.iter().copied()) {
                            true => mail.ready(),
                            false => mail.failed("fel hälsning".into()),
                        }
                    }
                    while greeted && raw.len() >= 2 {
                        let length = usize::from(u16::from_be_bytes([raw[0], raw[1]]));
                        if raw.len() < 2 + length {
                            break;
                        }
                        plain.extend(raw.drain(..2 + length).skip(2).map(|b| !b));
                        bye |= length == 0;
                    }
                    if want > 0 && !plain.is_empty() {
                        std::thread::sleep(slow);
                        let count = want.min(plain.len());
                        mail.plain(&plain.drain(..count).collect::<Vec<_>>());
                        want = 0;
                    } else if want > 0 && bye {
                        mail.closed();
                    } else if want > 0 && ended {
                        mail.drained("slut".into());
                    }
                    if size > 0 {
                        mail.digested(size);
                    }
                }
            });
            Some(Self(send))
        }

        fn job(&self, job: Job) {
            let _ = self.0.send(job);
        }
    }

    impl Machine for Fake {
        fn feed(&mut self, raw: &[u8]) {
            self.job(Job::Feed(raw.to_vec()));
        }
        fn end(&mut self) {
            self.job(Job::End);
        }
        fn seal(&mut self, plain: &[u8]) {
            self.job(Job::Seal(plain.to_vec()));
        }
        fn want(&mut self, most: usize) {
            self.job(Job::Want(most));
        }
    }

    fn soon(ms: u64) -> Instant {
        Instant::now() + Duration::from_millis(ms)
    }

    fn pair(server: impl FnOnce(TcpStream) + Send + 'static) -> (Socket, Cancel) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || server(listener.accept().unwrap().0));
        let cancel = Cancel::new().unwrap();
        (Socket::connect("127.0.0.1", port, &cancel, soon(2000)).unwrap(), cancel)
    }

    fn greet(stream: &mut TcpStream) {
        let mut hello = [0; HELLO.len()];
        stream.read_exact(&mut hello).unwrap();
        assert_eq!(hello, HELLO);
        stream.write_all(HELLO).unwrap();
    }

    fn connect(server: impl FnOnce(TcpStream) + Send + 'static) -> (Box<dyn Stream>, Cancel) {
        let (socket, cancel) = pair(server);
        match open(socket, Fake::start, soon(2000)) {
            Ok(stream) => (stream, cancel),
            Err(Refused::Silent(_)) => panic!("tyst"),
            Err(Refused::Failed(e)) => panic!("{e}"),
        }
    }

    fn failure(server: impl FnOnce(TcpStream) + Send + 'static, ms: u64) -> Error {
        match open(pair(server).0, Fake::start, soon(ms)) {
            Err(Refused::Failed(e)) => e,
            Err(Refused::Silent(_)) => panic!("tyst"),
            Ok(_) => panic!("det gick"),
        }
    }

    #[test]
    fn mycket_at_bada_hall_i_sma_bitar() {
        let body: Vec<u8> = (0..3_000_000u32).map(|n| (n * 7 >> 3) as u8).collect();
        let expected = body.clone();
        let (mut stream, _) = connect(move |mut s| {
            greet(&mut s);
            let mut question = vec![0; 100_208];
            s.read_exact(&mut question).unwrap();
            assert!(question[..2] == [3, 232] && question[2..1002].iter().all(|&b| b == !9) && question[100_207] == !9);
            let all: Vec<u8> = body.chunks(16_000).flat_map(record).collect();
            for part in all.chunks(7001) {
                s.write_all(part).unwrap();
            }
        });
        assert!(stream.is_idle());
        stream.write_all(&vec![9; 100_000], soon(2000)).ok();
        let (mut got, mut buffer) = (Vec::<u8>::new(), vec![0; 10_007]);
        loop {
            match stream.read(&mut buffer, soon(2000)).unwrap() {
                0 => break,
                count => got.extend(&buffer[..count]),
            }
        }
        assert!(got == expected, "{} byte", got.len());
        assert!(!stream.is_idle(), "stängd");
        assert_eq!(stream.read(&mut buffer, soon(2000)), Ok(0), "fortfarande slut");
    }

    /// En svältad dator: servern har stängt långt innan allt är hämtat.
    #[test]
    fn allt_kommer_fram_fast_servern_har_stangt() {
        let (socket, _cancel) = pair(|mut s| {
            greet(&mut s);
            (0..12).for_each(|_| s.write_all(&record(&[7; 16_000])).unwrap());
        });
        let Ok(mut stream) = open(socket, |mail| Fake::slow(mail, Duration::from_millis(200)), soon(2000)) else { panic!() };
        let (mut got, mut buffer) = (0, vec![0; 100_000]);
        while let count @ 1.. = stream.read(&mut buffer, soon(2000)).unwrap() {
            got += count;
        }
        assert_eq!(got, 12 * 16_000);
    }

    #[test]
    fn hej_da_och_tystnad() {
        let (mut stream, _) = connect(|mut s| {
            greet(&mut s);
            s.write_all(&record(b"klart")).unwrap();
            std::thread::sleep(Duration::from_millis(200));
            s.write_all(&record(b"")).unwrap();
            std::thread::sleep(Duration::from_millis(500));
        });
        let mut buffer = [0; 100];
        assert_eq!(stream.read(&mut buffer, soon(1000)), Ok(5));
        let start = Instant::now();
        assert_eq!(stream.read(&mut buffer, soon(50)).unwrap_err().kind, Kind::Timeout);
        assert!(start.elapsed() < Duration::from_millis(150));
        assert_eq!(stream.read(&mut buffer, soon(1000)), Ok(0));
        assert!(!stream.is_idle());
    }

    #[test]
    fn fel_i_uppkopplingen() {
        let wrong = failure(|mut s| { let _ = s.write_all(b"nej!"); std::thread::sleep(Duration::from_millis(300)) }, 2000);
        assert_eq!(wrong.kind, Kind::Tls("fel hälsning".into()));
        // Svaret och slutet kommer på en gång: då är det svaret som gäller.
        assert_eq!(failure(|mut s| s.write_all(b"nej!").unwrap(), 2000).kind, Kind::Tls("fel hälsning".into()));
        // Också när servern stänger utan att läsa vår hälsning.
        let unread = failure(|mut s| { std::thread::sleep(Duration::from_millis(50)); s.write_all(b"nej!").unwrap() }, 2000);
        assert_eq!(unread.kind, Kind::Tls("fel hälsning".into()));
        let closed = failure(|mut s| { let _ = s.read(&mut [0; 4]); }, 2000);
        assert_eq!(closed.kind, Kind::Closed, "går att försöka igen");
        let slow = failure(|s| { std::thread::sleep(Duration::from_millis(400)); drop(s) }, 100);
        assert_eq!(slow.kind, Kind::Timeout);
    }

    #[test]
    fn avbryts_genast() {
        let (mut stream, cancel) = connect(|mut s| { greet(&mut s); std::thread::sleep(Duration::from_secs(1)) });
        std::thread::spawn(move || { std::thread::sleep(Duration::from_millis(50)); cancel.cancel() });
        let start = Instant::now();
        assert!(stream.read(&mut [0; 9], soon(5000)).unwrap_err().is_cancelled());
        assert!(start.elapsed() < Duration::from_millis(300));
    }

    #[test]
    fn en_som_aldrig_kommer_i_gang_lamnar_forbindelsen_orord() {
        struct Mute;
        impl Machine for Mute {
            fn feed(&mut self, _: &[u8]) {}
            fn end(&mut self) {}
            fn seal(&mut self, _: &[u8]) {}
            fn want(&mut self, _: usize) {}
        }
        let (send, heard) = channel();
        let server = move |mut s: TcpStream| { let mut all = Vec::new(); s.read_to_end(&mut all).unwrap(); send.send(all).unwrap() };
        let Err(Refused::Silent(socket)) = open(pair(server).0, |_| Some(Mute), soon(5000)) else { panic!() };
        let Err(Refused::Silent(mut socket)) = open(socket, |mail| { mail.failed("nej".into()); Some(Mute) }, soon(5000)) else { panic!() };
        socket.write_all(b"en annan", soon(1000)).unwrap();
        drop(socket);
        assert_eq!(heard.recv().unwrap(), b"en annan");
        assert!(matches!(open(pair(drop).0, |_| None::<Mute>, soon(100)), Err(Refused::Silent(_))));
    }
}
