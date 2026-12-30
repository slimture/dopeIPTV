//! Errors from the network. Addresses contain passwords, so an error never shows more
//! than protocol and host.
use crate::protect::Systems;
use std::fmt;
use std::io::ErrorKind;
use std::time::Duration;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Kind {
    Cancelled,
    /// The address cannot be understood.
    Address(&'static str),
    Resolve,
    Io(ErrorKind),
    Timeout,
    /// A secure connection was not possible, for example because the certificate is wrong.
    Tls(String),
    Status { code: u16, retry_after: Option<Duration> },
    /// The connection was closed before everything had arrived.
    Closed,
    Malformed(&'static str),
    TooLarge(&'static str),
    Unsupported(&'static str),
    /// Encrypted with systems that we cannot open.
    Locked(Systems),
    Redirects,
    /// The list points to an address with a protocol that the app does not allow.
    Denied(&'static str),
    /// The list only points to lists, or to nothing.
    Pointless,
    /// The response is something other than video and audio.
    NotMedia,
}

/// What the error means for the viewer. The numbers are the same in C and never change.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(i32)]
pub enum Cause {
    /// The account is already used in as many places as it may be.
    Full = 1,
    /// The account does not exist, has expired or has the wrong password.
    Login = 2,
    /// The service denies this particular channel, or does not let us in at all.
    Blocked = 3,
    /// The channel does not exist or is not broadcasting.
    Missing = 4,
    /// The server is broken or does not accept us.
    Down = 5,
    /// What arrived cannot be played.
    Format = 6,
    /// The server answers, but nothing arrives.
    Silent = 7,
    /// We cannot reach the server: wrong name, or no network.
    Unreachable = 8,
    /// The secure connection cannot be trusted.
    Insecure = 9,
    /// The track cannot be put in the chosen format. Only when something is saved.
    Container = 10,
    /// The disk is full. Only when something is saved, like the next one.
    DiskFull = 11,
    /// It is not possible to write: no folder, no permission, or the file already exists.
    Disk = 12,
    /// The key to what is encrypted is missing or does not fit.
    Key = 13,
    /// The address leads to a protocol that the app does not allow.
    Denied = 14,
    /// A file that does not exist or may not be read.
    File = 15,
    /// The file ended before the length that it states itself.
    Cut = 16,
    Other = 100,
}

impl Cause {
    /// The cause with that number, as in C.
    pub fn numbered(number: i32) -> Option<Self> {
        let all = [
            Self::Full, Self::Login, Self::Blocked, Self::Missing, Self::Down, Self::Format, Self::Silent, Self::Unreachable, Self::Insecure, Self::Container, Self::DiskFull,
            Self::Disk, Self::Key, Self::Denied, Self::File, Self::Cut, Self::Other,
        ];
        all.into_iter().find(|cause| *cause as i32 == number)
    }

    /// Servers often say more in the page they send than in the number. The words are
    /// guessed, not checked against real services.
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
    /// What we know besides the number.
    hint: Option<Cause>,
    /// Protocol and host, nothing more.
    place: Option<String>,
    /// The playlist came, but not what it lists.
    piece: bool,
}

impl From<Kind> for Error {
    fn from(kind: Kind) -> Self {
        Self { kind, hint: None, place: None, piece: false }
    }
}

impl Error {
    pub fn at(mut self, url: &super::url::Url) -> Self {
        self.place.get_or_insert_with(|| url.to_string());
        self
    }

    /// The same error, about something that the playlist lists and not the playlist itself.
    pub(super) fn in_piece(self) -> Self {
        Self { piece: true, ..self }
    }

    /// The same error, without saying where.
    pub(super) fn nowhere(self) -> Self {
        Self { place: None, ..self }
    }

    /// Like `at`, for addresses that are not HTTP. Only protocol and host.
    pub(super) fn from_place(mut self, scheme: &str, host: &str) -> Self {
        self.place.get_or_insert_with(|| format!("{scheme}://{host}"));
        self
    }

    /// What the likely reason is, when the number itself does not say it clearly.
    pub fn because(mut self, cause: Option<Cause>) -> Self {
        self.hint = self.hint.or(cause);
        self
    }

    pub fn cause(&self) -> Cause {
        match &self.kind {
            // 458 and 509 are not standard, but are said to be used this way.
            Kind::Status { code: 429 | 458 | 509, .. } => Cause::Full,
            Kind::Status { code, .. } => self.hint.unwrap_or(match code {
                401 => Cause::Login,
                403 | 451 => Cause::Blocked,
                // Several services answer 407 for a channel that exists but is not broadcasting right now.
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

    /// The connection died, without the server saying why.
    pub fn is_broken(&self) -> bool {
        matches!(self.kind, Kind::Closed | Kind::Io(ErrorKind::ConnectionReset | ErrorKind::ConnectionAborted | ErrorKind::BrokenPipe))
    }

    /// Does it not get better by trying again?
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
        match &self.kind {
            Kind::Status { code, .. } if self.piece => write!(f, "the server answered {code} for a piece of the stream"),
            kind => kind.fmt(f),
        }
    }
}

/// The error without an address, not even the name of the host.
impl fmt::Display for Kind {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        match self {
            Kind::Cancelled => write!(f, "cancelled"),
            Kind::Address(why) => write!(f, "the address can't be used: {why}"),
            Kind::Resolve => write!(f, "the host does not exist, or there is no network"),
            Kind::Io(ErrorKind::ConnectionRefused) => write!(f, "the server refuses the connection"),
            Kind::Io(ErrorKind::ConnectionReset | ErrorKind::BrokenPipe) => write!(f, "the connection was lost"),
            Kind::Io(ErrorKind::HostUnreachable | ErrorKind::NetworkUnreachable | ErrorKind::NetworkDown) => write!(f, "the server can't be reached"),
            Kind::Io(kind) => write!(f, "the network: {kind}"),
            Kind::Timeout => write!(f, "no answer in time"),
            Kind::Tls(why) => write!(f, "a secure connection failed: {why}"),
            Kind::Status { code, .. } => write!(f, "the server answered {code}"),
            Kind::Closed => write!(f, "the server closed too early"),
            Kind::Malformed(what) => write!(f, "incomprehensible answer: {what}"),
            Kind::TooLarge(what) => write!(f, "unreasonably large: {what}"),
            Kind::Unsupported(what) => write!(f, "not supported yet: {what}"),
            Kind::Locked(systems) => write!(f, "the stream is locked with {systems}, which is not supported here"),
            Kind::Redirects => write!(f, "too many redirects"),
            Kind::Denied(what) => write!(f, "the address in the playlist must not be followed: {what}"),
            Kind::Pointless => write!(f, "the playlist only leads to other playlists, or to nothing"),
            Kind::NotMedia => write!(f, "the answer is neither picture nor sound"),
        }
    }
}

impl std::error::Error for Error {}

impl fmt::Display for Cause {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str(match self {
            Self::Full => "the account is already in use",
            Self::Login => "the account is not accepted",
            Self::Blocked => "the service refuses the channel",
            Self::Missing => "the channel is not broadcasting",
            Self::Down => "the server is not working",
            Self::Format => "it can't be played",
            Self::Silent => "the server is silent",
            Self::Unreachable => "the server can't be reached",
            Self::Insecure => "the connection is not secure",
            Self::Container => "does not fit in the format",
            Self::DiskFull => "the disk is full",
            Self::Disk => "it can't be written",
            Self::Key => "the key is missing or does not fit",
            Self::Denied => "the address must not be followed",
            Self::File => "the file does not exist or must not be read",
            Self::Cut => "the file ended too early",
            Self::Other => "unknown cause",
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
        assert_eq!((Cause::numbered(16), Cause::numbered(17)), (Some(Cause::Cut), None));
    }
}
