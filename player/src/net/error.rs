//! Fel från nätet. Adresser innehåller lösenord, så ett fel visar aldrig mer
//! än protokoll och dator.
use crate::protect::Systems;
use std::fmt;
use std::io::ErrorKind;
use std::time::Duration;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Kind {
    Cancelled,
    /// Adressen går inte att förstå.
    Address(&'static str),
    Resolve,
    Io(ErrorKind),
    Timeout,
    /// Säker anslutning gick inte, till exempel för att certifikatet är fel.
    Tls(String),
    Status { code: u16, retry_after: Option<Duration> },
    /// Förbindelsen stängdes innan allt hade kommit.
    Closed,
    Malformed(&'static str),
    TooLarge(&'static str),
    Unsupported(&'static str),
    /// Låst med system som vi inte kan öppna.
    Locked(Systems),
    Redirects,
    /// Listan pekar på en adress med ett protokoll som appen inte tillåter.
    Denied(&'static str),
    /// Listan pekar bara på listor, eller på inget.
    Pointless,
    /// Svaret är något annat än bild och ljud.
    NotMedia,
}

/// Vad felet betyder för den som tittar. Talen är desamma i C och ändras aldrig.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(i32)]
pub enum Cause {
    /// Kontot används redan på så många ställen som det får.
    Full = 1,
    /// Kontot finns inte, har gått ut eller har fel lösenord.
    Login = 2,
    /// Tjänsten nekar just den här kanalen, eller släpper inte in oss alls.
    Blocked = 3,
    /// Kanalen finns inte eller sänder inte.
    Missing = 4,
    /// Servern är trasig eller tar inte emot.
    Down = 5,
    /// Det som kom går inte att spela.
    Format = 6,
    /// Servern svarar, men inget kommer.
    Silent = 7,
    /// Vi når inte servern: fel namn, eller inget nät.
    Unreachable = 8,
    /// Den säkra anslutningen går inte att lita på.
    Insecure = 9,
    /// Spåret går inte att lägga i det valda formatet. Bara när något sparas.
    Container = 10,
    /// Disken är full. Bara när något sparas, som nästa.
    DiskFull = 11,
    /// Det går inte att skriva: ingen mapp, ingen rätt, eller filen finns redan.
    Disk = 12,
    /// Nyckeln till det som är krypterat saknas eller passar inte.
    Key = 13,
    /// Adressen leder till ett protokoll som appen inte tillåter.
    Denied = 14,
    /// En fil som inte finns eller inte får läsas.
    File = 15,
    Other = 100,
}

impl Cause {
    /// Orsaken med det talet, som i C.
    pub fn numbered(number: i32) -> Option<Self> {
        let all = [
            Self::Full, Self::Login, Self::Blocked, Self::Missing, Self::Down, Self::Format, Self::Silent, Self::Unreachable, Self::Insecure, Self::Container, Self::DiskFull,
            Self::Disk, Self::Key, Self::Denied, Self::File, Self::Other,
        ];
        all.into_iter().find(|cause| *cause as i32 == number)
    }

    /// Servrar säger ofta mer i sidan de skickar än i siffran. Orden är
    /// gissade, inte kontrollerade mot riktiga tjänster.
    pub fn from_page(page: &[u8]) -> Option<Self> {
        let page = String::from_utf8_lossy(&page[..page.len().min(4096)]).to_lowercase();
        let any = |words: &[&str]| words.iter().any(|w| page.contains(w));
        if any(&["max connection", "maximum connection", "max_connection", "too many connection", "connection limit", "connections limit", "already in use", "already watching"]) {
            Some(Self::Full)
        } else if any(&["expired", "invalid user", "invalid login", "wrong password", "account disabled", "account is disabled", "banned", "\"auth\":0", "unauthorized", "not authorized"]) {
            Some(Self::Login)
        } else if any(&["your country", "geoblock", "geo-block", "vpn"]) {
            Some(Self::Blocked)
        } else if any(&["stream is offline", "channel is offline", "stream not found", "channel not found"]) {
            Some(Self::Missing)
        } else {
            None
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Error {
    pub kind: Kind,
    /// Det vi vet utöver siffran.
    hint: Option<Cause>,
    /// Protokoll och dator, inget mer.
    place: Option<String>,
}

impl From<Kind> for Error {
    fn from(kind: Kind) -> Self {
        Self { kind, hint: None, place: None }
    }
}

impl Error {
    pub fn at(mut self, url: &super::url::Url) -> Self {
        self.place.get_or_insert_with(|| url.to_string());
        self
    }

    /// Samma fel, utan att säga var.
    pub(super) fn nowhere(self) -> Self {
        Self { place: None, ..self }
    }

    /// Som `at`, för adresser som inte är HTTP. Bara protokoll och dator.
    pub(super) fn from_place(mut self, scheme: &str, host: &str) -> Self {
        self.place.get_or_insert_with(|| format!("{scheme}://{host}"));
        self
    }

    /// Vad det troligen beror på, när siffran själv inte säger det tydligt.
    pub fn because(mut self, cause: Option<Cause>) -> Self {
        self.hint = self.hint.or(cause);
        self
    }

    pub fn cause(&self) -> Cause {
        match &self.kind {
            // 458 och 509 är ingen standard, men sägs användas så.
            Kind::Status { code: 429 | 458 | 509, .. } => Cause::Full,
            Kind::Status { code, .. } => self.hint.unwrap_or(match code {
                401 => Cause::Login,
                403 | 451 => Cause::Blocked,
                // Flera tjänster svarar 407 på en kanal som finns men inte sänder just nu.
                404 | 407 | 410 => Cause::Missing,
                500.. => Cause::Down,
                _ => Cause::Other,
            }),
            Kind::Resolve | Kind::Io(ErrorKind::HostUnreachable | ErrorKind::NetworkUnreachable | ErrorKind::NetworkDown) => Cause::Unreachable,
            Kind::Io(_) => Cause::Down,
            Kind::Timeout => Cause::Silent,
            Kind::Tls(_) => Cause::Insecure,
            Kind::Closed => Cause::Missing,
            Kind::Locked(_) => Cause::Key,
            Kind::Denied(_) => Cause::Denied,
            Kind::Pointless => Cause::Format,
            Kind::NotMedia | Kind::Malformed(_) | Kind::TooLarge(_) | Kind::Unsupported(_) => self.hint.unwrap_or(Cause::Format),
            Kind::Cancelled | Kind::Address(_) | Kind::Redirects => Cause::Other,
        }
    }

    pub fn is_cancelled(&self) -> bool {
        self.kind == Kind::Cancelled
    }

    /// Förbindelsen dog, utan att servern sade varför.
    pub fn is_broken(&self) -> bool {
        matches!(self.kind, Kind::Closed | Kind::Io(ErrorKind::ConnectionReset | ErrorKind::ConnectionAborted | ErrorKind::BrokenPipe))
    }

    /// Blir det inte bättre av att försöka igen?
    pub fn is_final(&self) -> bool {
        matches!(
            self.kind,
            Kind::Cancelled
                | Kind::Address(_)
                | Kind::Tls(_)
                | Kind::Unsupported(_)
                | Kind::Locked(_)
                | Kind::Redirects
                | Kind::Denied(_)
                | Kind::Pointless
                | Kind::Status { code: 404 | 410, .. }
        )
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        if let Some(place) = &self.place {
            write!(f, "{place}: ")?;
        }
        self.kind.fmt(f)
    }
}

/// Felet utan adress, inte ens datorns namn.
impl fmt::Display for Kind {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        match self {
            Kind::Cancelled => write!(f, "avbrutet"),
            Kind::Address(why) => write!(f, "adressen går inte att använda: {why}"),
            Kind::Resolve => write!(f, "datorn finns inte, eller så saknas nät"),
            Kind::Io(ErrorKind::ConnectionRefused) => write!(f, "servern tar inte emot"),
            Kind::Io(ErrorKind::ConnectionReset | ErrorKind::BrokenPipe) => write!(f, "förbindelsen bröts"),
            Kind::Io(ErrorKind::HostUnreachable | ErrorKind::NetworkUnreachable | ErrorKind::NetworkDown) => write!(f, "servern går inte att nå"),
            Kind::Io(kind) => write!(f, "nätet: {kind}"),
            Kind::Timeout => write!(f, "inget svar i tid"),
            Kind::Tls(why) => write!(f, "säker anslutning gick inte: {why}"),
            Kind::Status { code, .. } => write!(f, "servern svarade {code}"),
            Kind::Closed => write!(f, "servern stängde för tidigt"),
            Kind::Malformed(what) => write!(f, "obegripligt svar: {what}"),
            Kind::TooLarge(what) => write!(f, "orimligt stort: {what}"),
            Kind::Unsupported(what) => write!(f, "stöds inte än: {what}"),
            Kind::Locked(systems) => write!(f, "strömmen är låst med {systems}, som inte stöds här"),
            Kind::Redirects => write!(f, "för många omdirigeringar"),
            Kind::Denied(what) => write!(f, "adressen i listan får inte följas: {what}"),
            Kind::Pointless => write!(f, "listan leder bara till andra listor, eller till inget"),
            Kind::NotMedia => write!(f, "svaret är varken bild eller ljud"),
        }
    }
}

impl std::error::Error for Error {}

impl fmt::Display for Cause {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str(match self {
            Self::Full => "kontot används redan",
            Self::Login => "kontot godkänns inte",
            Self::Blocked => "tjänsten nekar kanalen",
            Self::Missing => "kanalen sänder inte",
            Self::Down => "servern fungerar inte",
            Self::Format => "det går inte att spela",
            Self::Silent => "servern är tyst",
            Self::Unreachable => "servern går inte att nå",
            Self::Insecure => "anslutningen är inte säker",
            Self::Container => "ryms inte i formatet",
            Self::DiskFull => "disken är full",
            Self::Disk => "det går inte att skriva",
            Self::Key => "nyckeln saknas eller passar inte",
            Self::Denied => "adressen får inte följas",
            Self::File => "filen finns inte eller får inte läsas",
            Self::Other => "okänd orsak",
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn orsaken_ur_siffra_och_sida() {
        let status = |code| Error::from(Kind::Status { code, retry_after: None });
        for (code, cause) in [(401, Cause::Login), (403, Cause::Blocked), (407, Cause::Missing), (404, Cause::Missing), (429, Cause::Full), (458, Cause::Full), (502, Cause::Down), (418, Cause::Other)] {
            assert_eq!(status(code).cause(), cause, "{code}");
        }
        for (page, cause) in [
            ("<h1>Maximum connections reached</h1>", Some(Cause::Full)), ("Your account has EXPIRED", Some(Cause::Login)),
            ("{\"user_info\":{\"auth\":0}}", Some(Cause::Login)), ("Not available in your country", Some(Cause::Blocked)), ("<html>nginx</html>", None),
        ] {
            assert_eq!(Cause::from_page(page.as_bytes()), cause, "{page}");
            assert_eq!(status(403).because(Cause::from_page(page.as_bytes())).cause(), cause.unwrap_or(Cause::Blocked));
        }
        assert_eq!(Error::from(Kind::Resolve).cause(), Cause::Unreachable);
        assert_eq!((Error::from(Kind::Unsupported("")).because(Some(Cause::Key)).cause(), Cause::numbered(13)), (Cause::Key, Some(Cause::Key)));
        assert_eq!((Cause::numbered(15), Cause::numbered(16)), (Some(Cause::File), None));
    }
}
