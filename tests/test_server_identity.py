"""The home server's identity for its API (core/server_identity.py): the id,
the P-256 key and the self-signed certificate made with ``cryptography``,
the pin of the key, renewal with the same key, the files kept to this user,
and the TLS the API serves."""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import stat
import sys
import threading
from datetime import datetime, timedelta, timezone

import pytest

from dopeiptv.core import backup, cert_pin, sync
from dopeiptv.core import server_identity as si

SID = "3f9c0b5e8d2a41c7b6e0f1a2d3c4b5a6"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


class FakeSettings:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):  # noqa: N802 - QSettings' name
        self.values[key] = value

    def sync(self):
        pass


def _crypto_cert(identity):
    from cryptography import x509
    return x509.load_der_x509_certificate(identity.cert_der)


# -- the id ----------------------------------------------------------------------------------

def test_the_server_id_is_made_once_from_secrets_and_kept():
    s = FakeSettings()
    sid = si.server_id(s)
    assert len(sid) == 32 and int(sid, 16) >= 0
    assert si.server_id(s) == sid and s.values[si.K_ID] == sid
    other = si.server_id(FakeSettings())
    assert other != sid


def test_a_stored_id_that_is_none_is_made_again():
    for bad in ("", "xyz", "3F9C", SID + "0", "g" * 32, None):
        s = FakeSettings({si.K_ID: bad})
        got = si.server_id(s)
        assert len(got) == 32 and got != bad
    assert si.server_id(FakeSettings({si.K_ID: SID.upper()})) == SID


# -- the key and the certificate ---------------------------------------------------------------

def test_the_first_load_makes_a_p256_key_and_a_certificate_kept_to_this_user(tmp_path):
    folder = str(tmp_path / "server-tls")
    ident = si.load(SID, folder, NOW)
    key = os.path.join(folder, si.KEY_FILE)
    assert os.path.exists(key) and os.path.exists(ident.cert_path)
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(key).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(ident.cert_path).st_mode) == 0o600
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtensionOID, NameOID
    cert = _crypto_cert(ident)
    pub = cert.public_key()
    assert isinstance(pub, ec.EllipticCurvePublicKey) and pub.curve.name == "secp256r1"
    cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    assert cn == "dopeIPTV server 3f9c0b5e" and cert.issuer == cert.subject
    san = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
    assert [n.value for n in san] == [SID + ".dopeiptv.invalid"]
    basic = cert.extensions.get_extension_for_oid(ExtensionOID.BASIC_CONSTRAINTS)
    assert basic.critical and basic.value.ca is False
    life = ident.not_after - NOW
    assert timedelta(days=si.VALID_DAYS - 1) <= life <= timedelta(days=si.VALID_DAYS)
    assert cert.version.name == "v3"
    # Nothing else of the folder: no file left half written.
    assert sorted(os.listdir(folder)) == [si.CERT_FILE, si.KEY_FILE]


def test_the_pin_is_sha256_of_the_key_as_the_certificate_writes_it(tmp_path):
    ident = si.load(SID, str(tmp_path / "tls"), NOW)
    from cryptography.hazmat.primitives import serialization
    spki = _crypto_cert(ident).public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    assert cert_pin.spki(ident.cert_der) == spki
    assert ident.pin == hashlib.sha256(spki).digest()
    assert ident.pin_text == "sha256/" + base64.b64encode(ident.pin).decode()
    assert len(ident.pin_text) == len("sha256/") + 44


def test_loading_again_keeps_the_key_and_the_certificate(tmp_path):
    folder = str(tmp_path / "tls")
    first = si.load(SID, folder, NOW)
    key = open(os.path.join(folder, si.KEY_FILE), "rb").read()
    again = si.load(SID, folder, NOW + timedelta(days=100))
    assert again.cert_der == first.cert_der and again.pin == first.pin
    assert open(os.path.join(folder, si.KEY_FILE), "rb").read() == key


def test_the_certificate_is_made_again_with_the_same_key_before_it_ends(tmp_path):
    folder = str(tmp_path / "tls")
    first = si.load(SID, folder, NOW)
    key = open(os.path.join(folder, si.KEY_FILE), "rb").read()
    near_end = NOW + timedelta(days=si.VALID_DAYS - si.RENEW_DAYS + 1)
    assert first.due(near_end) and not first.due(NOW + timedelta(days=30))
    renewed = si.load(SID, folder, near_end)
    assert renewed.cert_der != first.cert_der
    assert renewed.pin == first.pin, "a renewed certificate keeps every pairing"
    assert open(os.path.join(folder, si.KEY_FILE), "rb").read() == key
    assert renewed.not_after - near_end > timedelta(days=si.VALID_DAYS - 2)


def test_a_certificate_of_another_id_or_key_is_made_again(tmp_path):
    folder = str(tmp_path / "tls")
    first = si.load(SID, folder, NOW)
    other = "0" * 32
    moved = si.load(other, folder, NOW)
    assert moved.pin == first.pin and moved.cert_der != first.cert_der
    assert cert_pin.parse(moved.cert_der).names == [other + ".dopeiptv.invalid"]
    # A certificate over another key: made again over this one.
    elsewhere = si.load(SID, str(tmp_path / "other"), NOW)
    with open(os.path.join(str(tmp_path / "other"), si.CERT_FILE), "rb") as f:
        foreign = f.read()
    with open(os.path.join(folder, si.CERT_FILE), "wb") as f:
        f.write(foreign)
    fixed = si.load(SID, folder, NOW)
    assert fixed.pin == first.pin != elsewhere.pin


def test_a_key_that_does_not_read_is_never_replaced_unasked(tmp_path):
    folder = str(tmp_path / "tls")
    si.load(SID, folder, NOW)
    key = os.path.join(folder, si.KEY_FILE)
    with open(key, "wb") as f:
        f.write(b"-----BEGIN PRIVATE KEY-----\nbroken\n-----END PRIVATE KEY-----\n")
    os.remove(os.path.join(folder, si.CERT_FILE))
    with pytest.raises(si.IdentityError):
        si.load(SID, folder, NOW)
    assert b"broken" in open(key, "rb").read()


def test_a_key_of_another_curve_is_refused(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    other = ec.generate_private_key(ec.SECP384R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())
    with pytest.raises(si.IdentityError):
        si.load(SID, str(tmp_path / "tls"), NOW, make_key=lambda: other)


@pytest.mark.skipif(os.name != "posix", reason="links and modes")
def test_a_link_in_place_of_a_file_is_refused_and_a_wide_file_narrowed(tmp_path):
    folder = str(tmp_path / "tls")
    si.load(SID, folder, NOW)
    key = os.path.join(folder, si.KEY_FILE)
    os.chmod(key, 0o644)
    si.load(SID, folder, NOW)
    assert stat.S_IMODE(os.stat(key).st_mode) == 0o600
    target = str(tmp_path / "planted.pem")
    os.rename(key, target)
    os.symlink(target, key)
    with pytest.raises(si.IdentityError):
        si.load(SID, folder, NOW)
    os.chmod(folder, 0o755)
    os.remove(key)
    os.rename(target, key)
    si.load(SID, folder, NOW)
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700


def test_a_file_too_large_is_refused(tmp_path):
    folder = str(tmp_path / "tls")
    si.load(SID, folder, NOW)
    with open(os.path.join(folder, si.CERT_FILE), "wb") as f:
        f.write(b"x" * (si.FILE_MAX + 1))
    with pytest.raises(si.IdentityError):
        si.load(SID, folder, NOW)


def test_no_cryptography_package_is_said_and_starts_nothing(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "cryptography", None)
    monkeypatch.setitem(sys.modules, "cryptography.hazmat", None)
    monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives", None)
    with pytest.raises(si.Unavailable):
        si.load(SID, str(tmp_path / "tls"), NOW)


def test_no_id_no_identity(tmp_path):
    with pytest.raises(si.IdentityError):
        si.load("", str(tmp_path / "tls"), NOW)


def test_cryptography_makes_the_key_and_certificate_alone():
    """Rule 9: the package is imported where the key and the certificate
    are made, nowhere else in the app."""
    import ast
    from pathlib import Path
    pkg = Path(si.__file__).resolve().parent.parent
    found = set()
    for path in pkg.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(n.split(".")[0] == "cryptography" for n in names):
                fn = next((f.name for f in ast.walk(tree)
                           if isinstance(f, ast.FunctionDef) and f.lineno <= node.lineno
                           <= (f.end_lineno or f.lineno)), "")
                found.add((path.relative_to(pkg).as_posix(), fn))
    assert found == {("core/server_identity.py", "_new_key"),
                     ("core/server_identity.py", "_new_certificate")}, found


# -- the pin's reader ----------------------------------------------------------------------

def test_spki_refuses_what_is_no_certificate(tmp_path):
    ident = si.load(SID, str(tmp_path / "tls"), NOW)
    der = ident.cert_der
    for bad in (b"", b"\x30", b"\x31\x00", der[:40], der[:-1] + b"", b"\x30\x80" + der[2:],
                b"\x30\x03\x30\x01\x00"):
        with pytest.raises(ValueError):
            cert_pin.spki(bad)
    with pytest.raises(ValueError):
        si.pin_of(b"not a certificate")


# -- TLS ---------------------------------------------------------------------------------------

def _serve_once(ctx, results):
    ls = socket.socket()
    ls.bind(("127.0.0.1", 0))
    ls.listen(4)

    def run():
        for _ in range(4):
            try:
                c, _a = ls.accept()
            except OSError:
                return
            try:
                t = ctx.wrap_socket(c, server_side=True, do_handshake_on_connect=False)
                t.settimeout(5)
                t.do_handshake()
                results.append((t.version(), t.cipher()[0], t.compression()))
                t.sendall(b"ok")
                t.close()
            except (ssl.SSLError, OSError) as e:
                results.append(("refused", type(e).__name__, None))
                c.close()
    threading.Thread(target=run, daemon=True).start()
    return ls


def test_the_api_s_tls_prefers_1_3_and_takes_1_2_with_ecdhe_and_aead_alone(tmp_path):
    ident = si.load(SID, str(tmp_path / "tls"), NOW)
    ctx = ident.context()
    assert ctx.options & ssl.OP_NO_TICKET and ctx.options & ssl.OP_NO_COMPRESSION
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2
    results: list = []
    ls = _serve_once(ctx, results)
    port = ls.getsockname()[1]
    name = si.server_name(SID)

    def connect(**limits):
        c = si.client_context(ident.cert_pem)
        for k, v in limits.items():
            setattr(c, k, v) if k != "ciphers" else c.set_ciphers(v)
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            with c.wrap_socket(raw, server_hostname=name) as s:
                assert si.pinned(s, ident.pin)
                assert not si.pinned(s, b"\0" * 32)
                return s.version(), s.recv(2)

    assert connect() == ("TLSv1.3", b"ok")
    assert connect(maximum_version=ssl.TLSVersion.TLSv1_2)[0] == "TLSv1.2"
    with pytest.raises(ssl.SSLError):
        connect(maximum_version=ssl.TLSVersion.TLSv1_2, ciphers="AES128-SHA:AES256-GCM-SHA384")
    ls.close()
    v12 = [r for r in results if r[0] == "TLSv1.2"]
    assert v12 and all(r[1].startswith("ECDHE-ECDSA-") and ("GCM" in r[1] or "CHACHA" in r[1])
                       for r in v12)
    assert all(r[2] is None for r in results if r[0] != "refused")


def test_dopeiptvctl_s_client_checks_the_name_and_the_certificate(tmp_path):
    ident = si.load(SID, str(tmp_path / "tls"), NOW)
    other = si.load(SID, str(tmp_path / "another"), NOW)
    results: list = []
    ls = _serve_once(ident.context(), results)
    port = ls.getsockname()[1]
    with pytest.raises(ssl.SSLCertVerificationError):
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            si.client_context(other.cert_pem).wrap_socket(raw, server_hostname=si.server_name(SID))
    with pytest.raises(ssl.SSLCertVerificationError):
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            si.client_context(ident.cert_pem).wrap_socket(raw, server_hostname="0" * 32 + ".x")
    ls.close()


# -- never synced, never in a backup -----------------------------------------------------------

def test_the_server_s_id_and_devices_are_never_synced_nor_in_a_backup():
    for key in ("nerd_server_id", "nerd_server_devices"):
        assert backup.left_out(key), key
        assert not backup.covered("main", key), key
        assert not sync.syncable(key), key
        assert key in sync.SETTINGS_DENY, key


def test_a_cryptography_that_does_not_load_ends_the_api_never_the_server(tmp_path, monkeypatch):
    """A broken install's Rust bindings raise pyo3's PanicException - a
    BaseException - as it is imported: said as no package, nothing more."""
    import builtins

    class Panic(BaseException):
        pass
    real = builtins.__import__

    def imp(name, *a, **k):
        if name.startswith("cryptography"):
            raise Panic("Python API call failed")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", imp)
    with pytest.raises(si.Unavailable):
        si.load(SID, str(tmp_path / "tls"), NOW)

    def interrupted(name, *a, **k):
        if name.startswith("cryptography"):
            raise KeyboardInterrupt
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", interrupted)
    with pytest.raises(KeyboardInterrupt):
        si.load(SID, str(tmp_path / "tls2"), NOW)
