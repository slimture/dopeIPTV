"""The home server's identity for its API (services/server_api.py): an id,
a key and a certificate - docs/design/server-api.md, section 5.

* **The server id** (``server_id``, ``nerd_server_id``): 16 random bytes
  from ``secrets``, made once, kept as 32 hex digits. Not a secret: it names
  the server to its devices and salts its pairing codes (core/server_pair.py).
* **The key**: an ECDSA P-256 key made at the API's first start, in
  ``server-tls/key.pem`` beside the settings (``folder_for``: beside the
  settings file, or the resume file's folder where the settings are a plist
  or the registry - core/rec_claims.py's rule).
* **The certificate**: self-signed X.509 v3 over that key, subject
  ``CN=dopeIPTV server <the id's first 8>``, one name,
  ``DNS:<id>.dopeiptv.invalid``, good for ``VALID_DAYS``; made again with
  the same key ``RENEW_DAYS`` before it ends (``load``, and the API's hourly
  look: ``Identity.due``), or when it no longer names this id or no longer
  goes with the key (``ssl``'s own check of the pair).
* **The pin is the key, not the certificate**: SHA-256 of the certificate's
  SubjectPublicKeyInfo as DER (core/cert_pin.spki), written
  ``sha256/<base64>`` (``pin_text``). A renewed certificate keeps every
  pairing; a new key means every device pairs again.

The key and the certificate are made with PyCA's ``cryptography`` package
(the maintainer's decision 1) and nothing else of it is used: ``_new_key``
and ``_new_certificate`` alone import it, so a build without it runs - its
API alone does not start (``Unavailable``, said in the log). Everything
else - reading the certificate, the pin, the TLS itself - is the standard
library's: Python's ``ssl`` (OpenSSL) serves it (``server_context``: TLS 1.3
preferred, TLS 1.2 with ECDHE and AEAD suites alone, no compression, no
renegotiation, no session tickets).

The folder is 0700 and this user's, each file 0600, written whole through a
file of its own (``O_EXCL``, then moved over the old one), read without
following a link and no further than ``FILE_MAX`` (core/settings_files.py's
way). Never synced, never in a backup (the maintainer's decision 9: a
backup leaves the server's key and its devices out; every device pairs
again after a move): they are files beside the settings, which neither
reads, and ``nerd_server_id`` is among both's exclusions.
"""
from __future__ import annotations

import base64
import errno
import hashlib
import hmac
import os
import re
import secrets
import ssl
import stat
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from . import cert_pin
from .log import log

K_ID = "nerd_server_id"
FOLDER = "server-tls"
KEY_FILE = "key.pem"
CERT_FILE = "cert.pem"
#: The certificate's life, and how long before its end it is made again.
VALID_DAYS = 825
RENEW_DAYS = 30
#: A key or certificate file is never larger than this.
FILE_MAX = 64 * 1024
#: The one name in the certificate: the id under a domain that never
#: resolves (RFC 2606). Clients pin the key and ignore it; dopeiptvctl on
#: this computer checks it (``client_context``).
NAME_SUFFIX = ".dopeiptv.invalid"
_SID = re.compile(r"[0-9a-f]{32}")
#: TLS 1.2's suites: ECDHE and AEAD alone (TLS 1.3's are all AEAD).
CIPHERS = "ECDHE+AESGCM:ECDHE+CHACHA20:!aNULL:!eNULL"


class IdentityError(OSError):
    """The folder, the key or the certificate cannot be had as they must be."""


class Unavailable(IdentityError):
    """No ``cryptography`` package to make a key or a certificate with."""


def server_id(settings: Any) -> str:
    """The server id (32 hex digits), made once from ``secrets`` and kept."""
    sid = str(settings.value(K_ID, "") or "").strip().lower()
    if not _SID.fullmatch(sid):
        sid = secrets.token_hex(16)
        settings.setValue(K_ID, sid)
        try:
            settings.sync()
        except Exception as e:  # a store of a test's has none
            log.debug("server: the id not written at once: %s", e)
    return sid


def server_name(sid: str) -> str:
    """The name in the certificate of server *sid*."""
    return f"{sid}{NAME_SUFFIX}"


def pin_of(cert_der: bytes) -> bytes:
    """The pin of a certificate: SHA-256 of its SubjectPublicKeyInfo (32
    bytes). ValueError for anything that is no certificate."""
    return hashlib.sha256(cert_pin.spki(cert_der)).digest()


def pin_text(pin: bytes) -> str:
    """A pin as it is written: ``sha256/<base64>``."""
    return "sha256/" + base64.b64encode(pin).decode("ascii")


def folder_for(settings: Any) -> str:
    """Where the key and certificate live for *settings*: ``server-tls``
    beside its file when it is a file (Linux, and any INI file), else -
    a macOS plist, Windows' registry - beside the app's own resume file."""
    try:
        from PyQt6.QtCore import QSettings

        from .. import ORG
        path = str(settings.fileName() or "")
        plain = (settings.format() == QSettings.Format.IniFormat
                 or sys.platform not in ("darwin", "win32"))
        if not (plain and path and os.path.isabs(path)):
            path = str(QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                                 ORG, "resume").fileName())
    except Exception as e:
        raise IdentityError(errno.ENOENT, f"no folder for the server's key ({e})") from None
    if not path or not os.path.isabs(path):
        raise IdentityError(errno.ENOENT, "no folder for the server's key")
    return os.path.join(os.path.dirname(path), FOLDER)


def ensure_folder(folder: str) -> None:
    """*folder* made, this user's alone (0700, no link); IdentityError when
    it cannot be."""
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        st = os.lstat(folder)
        if not stat.S_ISDIR(st.st_mode):
            raise IdentityError(errno.ENOTDIR, f"{folder} is not a folder")
        if os.name == "posix":
            if st.st_uid != os.geteuid():
                raise IdentityError(errno.EPERM, f"{folder} is another account's")
            if stat.S_IMODE(st.st_mode) & 0o077:
                os.chmod(folder, 0o700)
                if stat.S_IMODE(os.lstat(folder).st_mode) & 0o077:
                    raise IdentityError(errno.EPERM, f"{folder} cannot be kept to this user")
    except IdentityError:
        raise
    except OSError as e:
        raise IdentityError(e.errno or errno.EIO, f"{folder}: {e.strerror or e}") from None


def read_private(path: str, most: int = FILE_MAX) -> bytes | None:
    """A file of the folder, read as from outside: no link followed, a
    regular file of this user's, narrowed to 0600 when it was wider, at
    most *most* bytes. None when it is not there; IdentityError for one
    that cannot be read as it must be."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise IdentityError(e.errno or errno.EIO, f"{path}: {e.strerror or e}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise IdentityError(errno.EINVAL, f"{path} is not a file")
        if os.name == "posix":
            if st.st_uid != os.geteuid():
                raise IdentityError(errno.EPERM, f"{path} is another account's")
            if stat.S_IMODE(st.st_mode) & 0o077:
                os.fchmod(fd, 0o600)
                if stat.S_IMODE(os.fstat(fd).st_mode) & 0o077:
                    raise IdentityError(errno.EPERM, f"{path} cannot be kept to this user")
        if st.st_size > most:
            raise IdentityError(errno.EFBIG, f"{path} is larger than it can be")
        data = b""
        while len(data) <= most:
            chunk = os.read(fd, most + 1 - len(data))
            if not chunk:
                break
            data += chunk
        if len(data) > most:
            raise IdentityError(errno.EFBIG, f"{path} is larger than it can be")
        return data
    except IdentityError:
        raise
    except OSError as e:
        raise IdentityError(e.errno or errno.EIO, f"{path}: {e.strerror or e}") from None
    finally:
        os.close(fd)


def write_private(path: str, data: bytes) -> None:
    """*data* as *path*, whole or not at all: a file of its own made 0600
    (``O_EXCL``, no link followed), then moved over the old one."""
    tmp = f"{path}.{secrets.token_hex(4)}.part"
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_BINARY", 0))
    try:
        fd = os.open(tmp, flags, 0o600)
        try:
            view = memoryview(data)
            while view:
                n = os.write(fd, view)
                view = view[n:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise IdentityError(e.errno or errno.EIO, f"{path}: {e.strerror or e}") from None


# -- what cryptography makes ------------------------------------------------------------

def _missing(e: BaseException) -> Unavailable:
    """What an import of cryptography that failed is said as. A broken
    install's Rust bindings raise pyo3's PanicException - a BaseException,
    not an ImportError: it ends the API, never the server."""
    if isinstance(e, (KeyboardInterrupt, SystemExit, GeneratorExit)):
        raise e
    return Unavailable(errno.ENOSYS, f"no cryptography package that loads ({type(e).__name__})")


def _new_key() -> bytes:
    """A new ECDSA P-256 key, PKCS#8 PEM without a password."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except BaseException as e:  # noqa: BLE001 - _missing says which go on
        raise _missing(e) from None
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def _new_certificate(key_pem: bytes, sid: str, now: datetime) -> bytes:
    """A self-signed certificate over the key *key_pem* for server *sid*
    (PEM). IdentityError for a key that is no P-256 key."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    except BaseException as e:  # noqa: BLE001 - _missing says which go on
        raise _missing(e) from None
    try:
        key = serialization.load_pem_private_key(key_pem, password=None)
    except (ValueError, TypeError) as e:
        raise IdentityError(errno.EINVAL, f"the server's key does not read ({e})") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise IdentityError(errno.EINVAL, "the server's key is no P-256 key")
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"dopeIPTV server {sid[:8]}")])
    usage = x509.KeyUsage(digital_signature=True, content_commitment=False,
                          key_encipherment=False, data_encipherment=False, key_agreement=False,
                          key_cert_sign=False, crl_sign=False, encipher_only=False,
                          decipher_only=False)
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=VALID_DAYS))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(server_name(sid))]),
                           critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(usage, critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                           critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                           critical=False)
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)


# -- the identity ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Identity:
    """The server's identity as it is on disk now."""
    sid: str
    folder: str
    cert_der: bytes
    pin: bytes
    not_after: datetime | None

    @property
    def key_path(self) -> str:
        return os.path.join(self.folder, KEY_FILE)

    @property
    def cert_path(self) -> str:
        return os.path.join(self.folder, CERT_FILE)

    @property
    def pin_text(self) -> str:
        return pin_text(self.pin)

    @property
    def cert_pem(self) -> str:
        return ssl.DER_cert_to_PEM_cert(self.cert_der)

    def due(self, now: datetime | None = None) -> bool:
        """Whether the certificate is to be made again (within RENEW_DAYS of
        its end, or with no end it can read)."""
        now = now or datetime.now(timezone.utc)
        return self.not_after is None or self.not_after - now <= timedelta(days=RENEW_DAYS)

    def context(self) -> ssl.SSLContext:
        return server_context(self.cert_path, self.key_path)


def _pair_ok(cert_path: str, key_path: str) -> bool:
    """Whether the certificate goes with the key - OpenSSL's own check."""
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert_path, key_path)
        return True
    except (ssl.SSLError, OSError, ValueError):
        return False


def load(sid: str, folder: str, now: datetime | None = None,
         make_key: Callable[[], bytes] = _new_key,
         make_cert: Callable[[bytes, str, datetime], bytes] = _new_certificate) -> Identity:
    """The identity in *folder* for server *sid*: a key made the first
    time, a certificate made again when there is none, it is due, it names
    another id or it does not go with the key. IdentityError (Unavailable
    without the cryptography package) when it cannot be had - never a new
    key over one that does not read: that would end every pairing unasked."""
    if not _SID.fullmatch(sid or ""):
        raise IdentityError(errno.EINVAL, "no server id")
    now = now or datetime.now(timezone.utc)
    ensure_folder(folder)
    key_path, cert_path = os.path.join(folder, KEY_FILE), os.path.join(folder, CERT_FILE)
    key = read_private(key_path)
    fresh = key is None
    if key is None:
        key = make_key()
        write_private(key_path, key)
        log.info("server: a new key for its API - devices pair with it from now on")
    why = "none yet" if fresh else ""
    info = None
    if not why:
        pem = read_private(cert_path)
        if pem is None:
            why = "none yet"
        else:
            try:
                der = ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))
                info = cert_pin.parse(der)
                pin_of(der)
            except (ValueError, UnicodeDecodeError, IndexError):
                why = "it does not read"
    if not why and info is not None:
        if info.names != [server_name(sid)]:
            why = "it names another server id"
        elif info.not_after is None or info.not_after - now <= timedelta(days=RENEW_DAYS):
            why = "it ends soon"
        elif not _pair_ok(cert_path, key_path):
            why = "it does not go with the key"
    if why:
        pem_new = make_cert(key, sid, now)
        write_private(cert_path, pem_new)
        if not _pair_ok(cert_path, key_path):
            raise IdentityError(errno.EINVAL, "the certificate made does not go with the key")
        if why != "none yet":
            log.info("server: its API's certificate made again (%s) - with the same key, "
                     "every pairing kept", why)
        info = cert_pin.parse(ssl.PEM_cert_to_DER_cert(pem_new.decode("ascii")))
    assert info is not None
    return Identity(sid=sid, folder=folder, cert_der=info.der, pin=pin_of(info.der),
                    not_after=info.not_after)


# -- TLS ------------------------------------------------------------------------------------

def server_context(cert_path: str, key_path: str) -> ssl.SSLContext:
    """The API's TLS: TLS 1.3 preferred (OpenSSL takes the highest both
    speak), TLS 1.2 with ECDHE and AEAD suites alone, no compression, no
    renegotiation, no session tickets."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers(CIPHERS)
    ctx.options |= (ssl.OP_NO_COMPRESSION | ssl.OP_CIPHER_SERVER_PREFERENCE | ssl.OP_NO_TICKET
                    | getattr(ssl, "OP_NO_RENEGOTIATION", 0))
    ctx.load_cert_chain(cert_path, key_path)
    try:
        ctx.set_alpn_protocols(["http/1.1"])
    except (NotImplementedError, ssl.SSLError):
        pass
    return ctx


def client_context(cert_pem: str) -> ssl.SSLContext:
    """A client's TLS to this computer's own server, trusting its very
    certificate (read from its folder) and checking the name in it -
    dopeiptvctl's. Its pin is compared after the handshake too (``pinned``)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cadata=cert_pem)
    return ctx


def pinned(sock: ssl.SSLSocket, pin: bytes) -> bool:
    """Whether the server on *sock* shows the key *pin*."""
    der = sock.getpeercert(binary_form=True)
    if not der:
        return False
    try:
        return hmac.compare_digest(pin_of(der), pin)
    except ValueError:
        return False
